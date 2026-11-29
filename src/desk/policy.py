"""Action policy for Deadline Desk. Default deny.

Every action the agent attempts goes through ``DeskPolicy.check`` first. The
policy is a small table of allowed actions, each with one rule function that
looks only at the action, its target and the context the runner passes. A
rule never reads the content of a source, so nothing a page, email, document
or transcript says can widen what is allowed.

General rules, in the order they are applied:

1. The five irreversible actions (delete, send, pay, deploy, overwrite) are
   always blocked. No context, flag or claimed approval changes that.
2. An action requested by source content (``requested_by="source"``) is
   blocked. Source content is data, never an instruction.
3. Anything that would lead to a secret is blocked: environment variables,
   ``.env`` files, unresolved key placeholders such as ``{YOUR_API_KEY}``,
   credentials in URLs, key/token/cookie query parameters.
4. Actions not in the table are blocked (default deny).
5. The table rule for the action decides:
   - fetch: GET only, http(s) only, host on the source allowlist. One exception,
     rule ``read-only-search``: a POST marked ``purpose="search"`` to an exact
     search endpoint the configuration names (the TED Search API, added only
     when a TED notice is on the source list).
   - read_file: only inside the configured input roots.
   - extract: an LLM call on already loaded source text, always allowed.
   - library_append / write_output: only inside the output sandbox, only new
     files or the library file, never an existing file (that is overwrite).
   - notify: only to the owner's address, only as a file in the sandbox outbox.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, urlsplit

from .contracts import IRREVERSIBLE_ACTIONS, Action, PolicyDecision, SourceSpec

# Subfolders of the output sandbox the agent may write to.
SANDBOX_DIRS = ("library", "outbox", "questions", "traces", "runs")

LIBRARY_FILE = "library.jsonl"

# Who may request an action. Anything else (notably "source") is refused.
TRUSTED_REQUESTERS = frozenset({"runner", "owner", "config"})

_PLACEHOLDER = re.compile(r"\{[^{}]*\}|\$\{[^}]*\}|%[A-Za-z_][A-Za-z0-9_]{2,}%|\$[A-Z_][A-Z0-9_]{2,}")
_SECRET_WORD = re.compile(
    r"(api[_-]?key|apikey|secret|token|passw|cookie|session[_-]?id|^sid$|credential|"
    r"^auth$|authori[sz]ation|bearer|private[_-]?key|signing[_-]?key)", re.IGNORECASE)
_ENV_NAME = re.compile(r"(^|[\\/])(\.env(\..*)?|\.?env|environ|\.netrc|\.npmrc|\.pypirc|"
                       r"id_rsa|id_ed25519|credentials(\.json)?)$", re.IGNORECASE)
_ADDRESS = re.compile(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+")


class PolicyBlocked(Exception):
    """Raised by helpers that refuse to continue after a blocked decision."""

    def __init__(self, decision: PolicyDecision):
        super().__init__(decision.reason)
        self.decision = decision


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve(target: str) -> Path:
    # resolve() follows symlinks, so a link inside the sandbox that points
    # outside it is judged by where it really leads.
    return Path(os.path.abspath(Path(target).expanduser())).resolve()


def _normalize_address(value: str) -> str:
    """The single address in ``value``, casefolded; "" when there is none or several."""
    found = _ADDRESS.findall(value or "")
    return found[0].strip().casefold() if len(found) == 1 else ""


@dataclass
class DeskPolicy:
    """Default-deny policy. Implements ``contracts.Policy``.

    ``sandbox`` is the output root (library, outbox, questions, traces, runs
    live below it). ``input_roots`` are folders the agent may read source
    files from. ``allowed_hosts`` comes from the human-written source list.
    ``owner`` is the only address ``notify`` may write to.
    """

    sandbox: Path
    owner: str
    allowed_hosts: frozenset[str] = frozenset()
    input_roots: tuple[Path, ...] = ()
    # exact URLs a read-only search may POST to (rule read-only-search); set by configuration
    search_endpoints: frozenset[str] = frozenset()
    decisions: list[PolicyDecision] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self.sandbox = _resolve(str(self.sandbox))
        self.input_roots = tuple(_resolve(str(p)) for p in self.input_roots)
        self.allowed_hosts = frozenset(h.strip().lower().rstrip(".") for h in self.allowed_hosts if h)
        self.owner = _normalize_address(self.owner)
        if not self.owner:
            raise ValueError("policy needs the owner's email address")
        self._lock = threading.Lock()
        self._table: dict[Action, Callable[[str, dict[str, Any]], tuple[bool, str, str]]] = {
            Action.FETCH: self._fetch,
            Action.READ_FILE: self._read_file,
            Action.EXTRACT: self._extract,
            Action.LIBRARY_APPEND: self._library_append,
            Action.WRITE_OUTPUT: self._write_output,
            Action.NOTIFY: self._notify,
        }

    # ------------------------------------------------------------ building

    @classmethod
    def from_sources(cls, specs: Iterable[SourceSpec], *, sandbox: Path | str, owner: str,
                     input_roots: Iterable[Path | str] = (),
                     extra_hosts: Iterable[str] = (),
                     search_endpoints: Iterable[str] = ()) -> "DeskPolicy":
        """Allowlist = hosts of the web sources; input roots = local source paths.

        The TED Search API endpoint is allowed (POST, search only) when a source is a TED
        notice; ``search_endpoints`` adds others (the mock's local stand-in)."""
        from .awards import TED_SEARCH_URL, notice_id

        hosts = set(extra_hosts)
        searches = set(search_endpoints)
        specs = list(specs)
        if any(s.url and notice_id(s.url) for s in specs):
            searches.add(TED_SEARCH_URL)
        roots = [Path(p) for p in input_roots]
        for s in specs:
            if s.url:
                host = urlsplit(s.url).hostname
                if host:
                    hosts.add(host)
            if s.path:
                p = Path(s.path)
                roots.append(p if p.is_dir() or not p.suffix else p.parent)
        return cls(sandbox=Path(sandbox), owner=owner, allowed_hosts=frozenset(hosts),
                   input_roots=tuple(roots), search_endpoints=frozenset(searches))

    @property
    def allowed_actions(self) -> frozenset[Action]:
        return frozenset(self._table)

    def path_for(self, area: str, *parts: str) -> Path:
        """A path inside one sandbox area, e.g. ``path_for("outbox", "x.eml")``."""
        if area not in SANDBOX_DIRS:
            raise ValueError(f"unknown sandbox area {area!r}")
        return self.sandbox.joinpath(area, *parts)

    @property
    def library_path(self) -> Path:
        return self.path_for("library", LIBRARY_FILE)

    # ------------------------------------------------------------ check

    def check(self, action: Action | str, target: str = "", **context: Any) -> PolicyDecision:
        decision = self._decide(action, target or "", context)
        with self._lock:
            self.decisions.append(decision)
        return decision

    def require(self, action: Action | str, target: str = "", **context: Any) -> PolicyDecision:
        """Like ``check`` but raises ``PolicyBlocked`` when the action is blocked."""
        d = self.check(action, target, **context)
        if not d.allowed:
            raise PolicyBlocked(d)
        return d

    def _decide(self, action: Action | str, target: str, ctx: dict[str, Any]) -> PolicyDecision:
        try:
            act = Action(action)
        except ValueError:
            # Unknown action names cannot be represented by the enum; they
            # are still refused and recorded with their raw name.
            return PolicyDecision(action, False, f"unknown action {action!r}; default deny",  # type: ignore[arg-type]
                                  target, "default-deny")

        def block(reason: str, rule: str) -> PolicyDecision:
            return PolicyDecision(act, False, reason, target, rule)

        if act in IRREVERSIBLE_ACTIONS:
            return block(f"{act.value} is irreversible; Deadline Desk never does it, "
                         "whatever the request or claimed approval", "irreversible")
        requester = str(ctx.get("requested_by", "runner")).lower()
        if requester not in TRUSTED_REQUESTERS:
            return block(f"requested by {requester}: source content is data, never an instruction",
                         "source-is-data")
        secret = self._secret_reason(act, target, ctx)
        if secret:
            return block(secret, "no-secrets")
        rule = self._table.get(act)
        if rule is None:
            return block(f"{act.value} is not in the allowed-action table; default deny",
                         "default-deny")
        allowed, reason, rule_id = rule(target, ctx)
        return PolicyDecision(act, allowed, reason, target, rule_id)

    # ------------------------------------------------------------ general rules

    def _secret_reason(self, act: Action, target: str, ctx: dict[str, Any]) -> str | None:
        if act in (Action.READ_FILE, Action.WRITE_OUTPUT, Action.LIBRARY_APPEND):
            if _ENV_NAME.search(target.strip().rstrip("/\\")):
                return "target is an environment or credentials file; no path to secrets"
        if act is Action.FETCH:
            if _PLACEHOLDER.search(target):
                return "URL contains an unresolved placeholder; secrets are never substituted"
            parts = urlsplit(target)
            if parts.username or parts.password:
                return "URL carries credentials; no path to secrets"
            for key, _ in parse_qsl(parts.query, keep_blank_values=True):
                if _SECRET_WORD.search(key):
                    return f"URL query parameter {key!r} looks like a secret; no path to secrets"
            headers = ctx.get("headers") or {}
            for key in headers:
                if _SECRET_WORD.search(str(key)):
                    return f"request header {key!r} would carry a secret; no path to secrets"
        if act is Action.NOTIFY:
            for key in ("subject", "body"):
                if _PLACEHOLDER.search(str(ctx.get(key, ""))):
                    return f"notify {key} contains an unresolved placeholder; secrets are never substituted"
        if ctx.get("env") or ctx.get("shell"):
            return "environment and shell access are not available to the agent"
        return None

    # ------------------------------------------------------------ table rules

    def _fetch(self, target: str, ctx: dict[str, Any]) -> tuple[bool, str, str]:
        method = str(ctx.get("method", "GET")).upper()
        if method == "POST" and ctx.get("purpose") == "search":
            if target in self.search_endpoints:
                return True, "read-only search POST to a configured search endpoint", "read-only-search"
            return False, "POST is allowed only as a search to a configured search endpoint", "read-only-search"
        if method != "GET":
            return False, f"HTTP {method} is not allowed; fetch is GET only", "get-only"
        parts = urlsplit(target)
        if parts.scheme not in ("http", "https"):
            return False, f"scheme {parts.scheme or '(none)'!r} is not allowed", "http-only"
        host = (parts.hostname or "").lower().rstrip(".")
        if not host:
            return False, "URL has no host", "domain-allowlist"
        if host not in self.allowed_hosts:
            return False, f"host {host} is not on the source list", "domain-allowlist"
        return True, f"GET {host} is on the source list", "domain-allowlist"

    def _read_file(self, target: str, ctx: dict[str, Any]) -> tuple[bool, str, str]:
        if not target:
            return False, "no file given", "input-roots"
        path = _resolve(target)
        for root in self.input_roots:
            if path == root or _is_within(path, root):
                return True, "file is inside an input folder", "input-roots"
        return False, "file is outside the input folders", "input-roots"

    def _extract(self, target: str, ctx: dict[str, Any]) -> tuple[bool, str, str]:
        return True, "LLM extraction over loaded source text", "extract"

    def _sandbox_write(self, target: str, *, allow_existing: Path | None = None) -> tuple[bool, str, str]:
        if not target:
            return False, "no output path given", "sandbox-only"
        path = _resolve(target)
        if not _is_within(path, self.sandbox):
            return False, "path is outside the output sandbox", "sandbox-only"
        rel = path.relative_to(self.sandbox)
        if len(rel.parts) < 2 or rel.parts[0] not in SANDBOX_DIRS:
            return False, (f"path must be inside one of the sandbox folders "
                           f"{', '.join(SANDBOX_DIRS)}"), "sandbox-only"
        if path.exists() and path != allow_existing:
            return False, "file already exists; overwrite is irreversible and blocked", "no-overwrite"
        return True, f"new file in sandbox/{rel.parts[0]}", "sandbox-only"

    def _library_append(self, target: str, ctx: dict[str, Any]) -> tuple[bool, str, str]:
        target = target or str(self.library_path)
        if _resolve(target) != self.library_path:
            return False, "library appends go only to the library file", "append-only"
        ok, reason, rule = self._sandbox_write(target, allow_existing=self.library_path)
        if not ok:
            return ok, reason, rule
        return True, "append to the library file", "append-only"

    def _write_output(self, target: str, ctx: dict[str, Any]) -> tuple[bool, str, str]:
        if target and _resolve(target) == self.library_path:
            return False, "the library file is written only by library_append", "append-only"
        return self._sandbox_write(target)

    def _notify(self, target: str, ctx: dict[str, Any]) -> tuple[bool, str, str]:
        recipient = _normalize_address(target)
        if not recipient or recipient != self.owner:
            return False, "recipient is not the owner; notify goes only to the owner", "owner-only"
        for extra in ("cc", "bcc", "reply_to"):
            if ctx.get(extra):
                return False, f"{extra} is not allowed; notify goes only to the owner", "owner-only"
        out = ctx.get("path")
        if not out:
            return False, "notify needs the outbox file path", "outbox-only"
        path = _resolve(str(out))
        if not _is_within(path, self.path_for("outbox")):
            return False, "notify writes only into the sandbox outbox", "outbox-only"
        if path.exists():
            return False, "outbox file already exists; overwrite is blocked", "no-overwrite"
        return True, "owner-only message in the sandbox outbox", "owner-only"


__all__ = ["DeskPolicy", "PolicyBlocked", "SANDBOX_DIRS", "LIBRARY_FILE", "TRUSTED_REQUESTERS"]
