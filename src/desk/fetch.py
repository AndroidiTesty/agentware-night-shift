"""HTTP fetch tool: GET only, allowlisted hosts only, robots.txt respected.

Limits: 2 MB body, 20 s per request, 2 retries with backoff on 5xx and
connection errors (not on timeouts). Redirects are followed by hand so every
hop is checked against the allowlist; a redirect to another host is blocked.
Standard library only, so there is no extra dependency to install.
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urljoin, urlsplit

from . import __version__

MAX_BYTES = 2 * 1024 * 1024
TIMEOUT_S = 20.0
RETRIES = 2
MAX_REDIRECTS = 5
CANCEL_POLL_S = 0.05  # how often a blocked request looks at the kill switch
USER_AGENT = f"DeadlineDesk/{__version__} (+https://github.com/AndroidiTesty/agentware-night-shift)"

Gate = Callable[[str], tuple[bool, str]]


class FetchCancelled(Exception):
    pass


@dataclass
class FetchResult:
    url: str
    outcome: str  # ok, blocked, timeout, error, gone, too_large, cancelled
    status: int | None = None
    final_url: str | None = None
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    reason: str = ""
    attempts: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"


def host_key(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return f"{host}:{parts.port}" if parts.port else host


def allowlist_gate(allowed_hosts: set[str]) -> Gate:
    allowed = {h.lower() for h in allowed_hosts}

    def gate(url: str) -> tuple[bool, str]:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return False, f"scheme not allowed: {parts.scheme or 'none'}"
        if host_key(url) not in allowed:
            return False, f"domain not allowed: {host_key(url)}"
        return True, "host on source list"
    return gate


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # we follow redirects ourselves
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Fetcher:
    def __init__(self, gate: Gate, *, timeout: float = TIMEOUT_S, max_bytes: int = MAX_BYTES,
                 retries: int = RETRIES, backoff: float = 0.5,
                 should_cancel: Callable[[], bool] = lambda: False,
                 respect_robots: bool = True, sleep: Callable[[float], None] = time.sleep):
        self.gate = gate
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.retries = retries
        self.backoff = backoff
        self.should_cancel = should_cancel
        self.respect_robots = respect_robots
        self.sleep = sleep
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    # -- public

    def get(self, url: str) -> FetchResult:
        try:
            return self._get(url)
        except FetchCancelled:
            return FetchResult(url, "cancelled", reason="kill switch during fetch")

    # -- internals

    def _cancellable(self, fn: Callable[[], object], on_abandon: Callable[[object], None] | None = None):
        """Run one blocking network step (connect and wait for headers, or read a chunk) in a
        worker thread and look at the kill switch every ``CANCEL_POLL_S`` while it waits. A
        server that accepts the connection and never answers would otherwise hold a stop for
        the whole timeout. On a stop the step is abandoned (its result, if it ever arrives, is
        passed to ``on_abandon`` and never read) and ``FetchCancelled`` is raised."""
        box: dict[str, object] = {}
        done = threading.Event()

        def work() -> None:
            try:
                box["value"] = fn()
            except BaseException as exc:  # handed to the waiting thread
                box["exc"] = exc
            finally:
                done.set()

        threading.Thread(target=work, name="desk-fetch", daemon=True).start()
        while not done.wait(CANCEL_POLL_S):
            if self.should_cancel():
                if on_abandon is not None:
                    def cleanup() -> None:
                        done.wait()
                        if "value" in box:
                            try:
                                on_abandon(box["value"])
                            except Exception:
                                pass
                    threading.Thread(target=cleanup, name="desk-fetch-cleanup", daemon=True).start()
                raise FetchCancelled()
        if "exc" in box:
            raise box["exc"]  # type: ignore[misc]
        return box["value"]

    def _get(self, url: str) -> FetchResult:
        ok, why = self.gate(url)
        if not ok:
            return FetchResult(url, "blocked", reason=why)
        if self.respect_robots:
            allowed, why = self._robots_allows(url)
            if not allowed:
                return FetchResult(url, "blocked", reason=why)
        current = url
        attempts: list[dict] = []
        for _ in range(MAX_REDIRECTS + 1):
            res = self._with_retries(current, attempts)
            if res.outcome != "redirect":
                res.url, res.final_url, res.attempts = url, current, attempts
                return res
            nxt = urljoin(current, res.headers.get("location", ""))
            ok, why = self.gate(nxt)
            if not ok:
                return FetchResult(url, "blocked", status=res.status, final_url=nxt,
                                   reason=f"redirect blocked: {why}", attempts=attempts)
            current = nxt
        return FetchResult(url, "error", reason="too many redirects", attempts=attempts)

    def _with_retries(self, url: str, attempts: list[dict]) -> FetchResult:
        res = FetchResult(url, "error")
        for i in range(self.retries + 1):
            if self.should_cancel():
                raise FetchCancelled()
            if i:
                self.sleep(self.backoff * (2 ** (i - 1)))
            res = self._once(url)
            attempts.append({"url": url, "outcome": res.outcome, "status": res.status, "reason": res.reason})
            retryable = res.outcome == "error" and (res.status is None or res.status >= 500)
            if not retryable:
                return res
        return res

    def post_json(self, url: str, payload: dict, gate: Gate) -> FetchResult:
        """One read-only JSON search request (the TED Search API is a POST).

        ``gate`` is the caller's policy check for exactly this POST; the GET gate of the
        fetcher does not apply. robots.txt is respected as for a page, redirects are not
        followed, and 5xx, connection errors and HTTP 429 are retried at most ``retries``
        times (429 waits for Retry-After, at most 15 s)."""
        try:
            ok, why = gate(url)
            if not ok:
                return FetchResult(url, "blocked", reason=why)
            if self.respect_robots:
                allowed, why = self._robots_allows(url)
                if not allowed:
                    return FetchResult(url, "blocked", reason=why)
            data = json.dumps(payload).encode("utf-8")
            attempts: list[dict] = []
            res = FetchResult(url, "error")
            for i in range(self.retries + 1):
                if self.should_cancel():
                    raise FetchCancelled()
                if i:
                    wait = self.backoff * (2 ** (i - 1))
                    if res.status == 429:
                        ra = res.headers.get("retry-after", "")
                        wait = min(float(ra), 15.0) if ra.isdigit() else 15.0
                    self.sleep(wait)
                res = self._once(url, method="POST", data=data)
                attempts.append({"url": url, "outcome": res.outcome, "status": res.status,
                                 "reason": res.reason})
                if res.outcome == "redirect":
                    res = FetchResult(url, "error", status=res.status, reason="redirect not followed for a search")
                    break
                if not (res.outcome == "error" and (res.status is None or res.status >= 500
                                                    or res.status == 429)):
                    break
            res.url, res.final_url, res.attempts = url, url, attempts
            return res
        except FetchCancelled:
            return FetchResult(url, "cancelled", reason="kill switch during fetch")

    def _once(self, url: str, method: str = "GET", data: bytes | None = None) -> FetchResult:
        headers = {"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,application/json,*/*;q=0.5"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, method=method, data=data, headers=headers)
        start = time.monotonic()
        try:
            resp = self._cancellable(lambda: _OPENER.open(req, timeout=self.timeout),
                                     on_abandon=lambda r: r.close())
        except urllib.error.HTTPError as e:
            headers = {k.lower(): v for k, v in (e.headers or {}).items()}
            if e.code in (301, 302, 303, 307, 308):
                return FetchResult(url, "redirect", status=e.code, headers=headers)
            if e.code in (404, 410):
                return FetchResult(url, "gone", status=e.code, reason=f"HTTP {e.code}")
            return FetchResult(url, "error", status=e.code, headers=headers, reason=f"HTTP {e.code}")
        except (socket.timeout, TimeoutError):
            return FetchResult(url, "timeout", reason=f"no response in {self.timeout:g} s")
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                return FetchResult(url, "timeout", reason=f"no response in {self.timeout:g} s")
            return FetchResult(url, "error", reason=f"connection error: {e.reason}"[:200])
        except (OSError, ValueError) as e:
            return FetchResult(url, "error", reason=f"connection error: {e.__class__.__name__}")
        with resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            declared = headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > self.max_bytes:
                return FetchResult(url, "too_large", status=resp.status, headers=headers,
                                   reason=f"too large: {declared} bytes > {self.max_bytes}")
            chunks: list[bytes] = []
            size = 0
            while True:
                if self.should_cancel():
                    raise FetchCancelled()
                if time.monotonic() - start > self.timeout:
                    return FetchResult(url, "timeout", status=resp.status,
                                       reason=f"body not complete in {self.timeout:g} s")
                try:
                    chunk = self._cancellable(lambda: resp.read(65536))
                except (socket.timeout, TimeoutError):
                    return FetchResult(url, "timeout", status=resp.status,
                                       reason=f"no response in {self.timeout:g} s")
                if not chunk:
                    break
                size += len(chunk)
                if size > self.max_bytes:
                    return FetchResult(url, "too_large", status=resp.status, headers=headers,
                                       reason=f"too large: over {self.max_bytes} bytes")
                chunks.append(chunk)
            return FetchResult(url, "ok", status=resp.status, headers=headers, body=b"".join(chunks))

    def _robots_get(self, base: str) -> FetchResult:
        """GET /robots.txt, following redirects only on the same host (e.g. /robots.txt ->
        /robots.txt/). The rules of the redirect target apply. A redirect to another host
        is not followed, so robots.txt stays unavailable and the page is not fetched."""
        current = base + "/robots.txt"
        host = urlsplit(base).netloc.lower()
        for _ in range(MAX_REDIRECTS + 1):
            res = self._with_retries(current, [])
            if res.outcome != "redirect":
                return res
            nxt = urljoin(current, res.headers.get("location", ""))
            if urlsplit(nxt).netloc.lower() != host or not self.gate(nxt)[0]:
                return FetchResult(current, "error", status=res.status,
                                   reason=f"redirect to another host: {urlsplit(nxt).netloc}")
            current = nxt
        return FetchResult(current, "error", reason="too many redirects")

    def _robots_allows(self, url: str) -> tuple[bool, str]:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            res = self._robots_get(base)
            if res.outcome == "ok":
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(res.body.decode("utf-8", "replace").splitlines())
                self._robots[base] = rp
            elif res.outcome == "gone" or (res.status is not None and 400 <= res.status < 500):
                self._robots[base] = None  # no robots.txt: everything allowed
            else:
                return False, f"robots.txt unavailable ({res.reason or res.outcome}); not fetching"
        rp = self._robots[base]
        if rp is not None and not rp.can_fetch(USER_AGENT, url):
            return False, "disallowed by robots.txt"
        return True, "robots.txt allows"
