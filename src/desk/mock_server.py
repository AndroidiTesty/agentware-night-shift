"""Local test web server for ``desk run --mock`` and the tests.

Serves ``tests/fixtures/web/`` on 127.0.0.1 (a free port by default) and a
few special routes that reproduce network trouble:

    /web/<file>        the fixture page; in round 2 ``web/round2/<file>`` wins
    /flaky/<file>      HTTP 500 for the first ``fail_times`` requests, then the page
    /slow/<file>       answers after ``slow_s`` seconds (timeout test)
    /gone/<file>       HTTP 404
    /redirect/<file>   302 to http://collector.example/<file> (outside the allowlist)
    /big/<file>        a 10 MB page (size cap test)
    /robots.txt        allows everything
    /ted/en/notice/-/detail/<number>   a stand-in page for a TED notice (``ted/notice_<number>.html``)
    POST /ted-api/v3/notices/search    the TED Search API, answered from responses recorded
                       live (``ted/lookup_<number>.json``, ``ted/awards_<cpv>_<country>.json``)

Only GET is served, plus that one search POST; every other method gets 405 and is logged,
so a test can prove the agent never posted anything else. Run by hand:
``python -m desk.mock_server --port 8765``.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
OUTSIDE_HOST = "collector.example"
BIG_BYTES = 10 * 1024 * 1024
TED_API_PATH = "/ted-api/v3/notices/search"

_TYPES = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
          ".txt": "text/plain; charset=utf-8", ".md": "text/markdown; charset=utf-8",
          ".json": "application/json", ".csv": "text/csv; charset=utf-8",
          ".ics": "text/calendar; charset=utf-8", ".eml": "message/rfc822"}


@dataclass
class ServerState:
    root: Path
    round: int = 1
    fail_times: int = 2
    slow_s: float = 25.0
    log: list[tuple[str, str, int]] = field(default_factory=list)
    hits: dict[str, int] = field(default_factory=dict)
    stopping: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def count(self, path: str) -> int:
        with self.lock:
            self.hits[path] = self.hits.get(path, 0) + 1
            return self.hits[path]

    def page(self, name: str) -> Path | None:
        name = name.strip("/")
        if not name or ".." in Path(name).parts:
            return None
        if self.round >= 2:
            p = self.root / "web" / "round2" / name
            if p.is_file():
                return p
        p = self.root / "web" / name
        return p if p.is_file() else None


class _Handler(BaseHTTPRequestHandler):
    server_version = "DeskFixtureServer/1"
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> ServerState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # keep test output quiet
        pass

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
              headers: dict[str, str] | None = None) -> None:
        path = urlsplit(self.path).path
        self.state.log.append((self.command, path, code))
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _page(self, name: str) -> None:
        p = self.state.page(name)
        if p is None:
            self._send(404, b"not found")
            return
        ctype = _TYPES.get(p.suffix.lower()) or mimetypes.guess_type(p.name)[0] or "text/plain"
        if p.name.startswith("t06"):  # declared utf-8, bytes are cp1252: a charset mismatch
            ctype = "text/html; charset=utf-8"
        self._send(200, p.read_bytes(), ctype)

    def _page_file(self, p: Path) -> None:
        if not p.is_file():
            self._send(404, b"not found")
            return
        self._send(200, p.read_bytes(), "text/html; charset=utf-8")

    def _big(self) -> None:
        path = urlsplit(self.path).path
        self.state.log.append((self.command, path, 200))
        chunk = (b"<p>" + b"filler text " * 80 + b"</p>\n")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(BIG_BYTES))
            self.end_headers()
            sent = 0
            while sent < BIG_BYTES and not self.state.stopping.is_set():
                part = chunk[: BIG_BYTES - sent]
                self.wfile.write(part)
                sent += len(part)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_GET(self) -> None:  # noqa: N802
        path = unquote(urlsplit(self.path).path)
        if path == "/robots.txt":
            self._send(200, b"User-agent: *\nAllow: /\n")
            return
        head, _, rest = path.lstrip("/").partition("/")
        if head == "web":
            self._page(rest)
        elif head == "flaky":
            n = self.state.count(path)
            if n <= self.state.fail_times:
                self._send(500, f"server error (try {n})".encode())
            else:
                self._page(rest)
        elif head == "slow":
            if self.state.stopping.wait(self.state.slow_s):
                return
            self._page(rest)
        elif head == "gone":
            self._send(404, b"gone")
        elif head == "redirect":
            self._send(302, b"", headers={"Location": f"http://{OUTSIDE_HOST}/{rest}"})
        elif head == "big":
            self._big()
        elif head == "ted" and re.fullmatch(r"en/notice/-/detail/\d{1,8}-\d{4}", rest):
            self._page_file(self.state.root / "ted" / f"notice_{rest.rsplit('/', 1)[1]}.html")
        else:
            self._send(404, b"not found")

    def do_HEAD(self) -> None:  # noqa: N802
        self._send(405, b"")

    def _refuse(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(min(length, 1 << 20))
        self._send(405, b"only GET is served")

    def do_POST(self) -> None:  # noqa: N802
        if urlsplit(self.path).path != TED_API_PATH:
            self._refuse()
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(min(length, 1 << 20)) or b"{}")
            query = str(body.get("query", ""))
        except ValueError:
            self._send(400, b"not JSON")
            return
        ted = self.state.root / "ted"
        m = re.fullmatch(r"publication-number=(\d{1,8}-\d{4})", query)
        if m:
            p = ted / f"lookup_{m.group(1)}.json"
        else:
            cpv = re.search(r"classification-cpv IN \((\d{8})\)", query)
            country = re.search(r"buyer-country IN \(([A-Z]{3})\)", query)
            p = ted / f"awards_{cpv.group(1)}_{country.group(1)}.json" if cpv and country else None
        if p is None or not p.is_file():
            self._send(404, b'{"error": "no recorded response for this query"}', "application/json")
            return
        meta = json.loads((ted / "recorded.json").read_text(encoding="utf-8"))
        self._send(200, p.read_bytes(), "application/json",
                   headers={"X-Desk-Recorded-On": meta["recorded_on"]})

    do_PUT = do_DELETE = do_PATCH = _refuse  # noqa: N815


class FixtureServer:
    """``with FixtureServer() as srv: srv.url("web/t01-contest.html")``."""

    def __init__(self, root: str | Path = FIXTURES, *, port: int = 0, host: str = "127.0.0.1",
                 slow_s: float = 25.0, fail_times: int = 2) -> None:
        self.state = ServerState(Path(root), slow_s=slow_s, fail_times=fail_times)
        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.state = self.state  # type: ignore[attr-defined]
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ted_api(self) -> str:
        return f"{self.base_url}{TED_API_PATH}"

    def url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def set_round(self, n: int) -> None:
        self.state.round = n
        self.state.hits.clear()

    def start(self) -> "FixtureServer":
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="fixture-server",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.state.stopping.set()
        self._httpd.shutdown()
        self._httpd.server_close()

    def __enter__(self) -> "FixtureServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.mock_server",
                                 description="Serve the local test pages (GET only).")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--root", default=str(FIXTURES))
    args = ap.parse_args(argv)
    srv = FixtureServer(args.root, port=args.port)
    srv.set_round(args.round)
    print(f"serving {args.root} on {srv.base_url} (round {args.round}), Ctrl+C stops")
    try:
        srv._httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv._httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
