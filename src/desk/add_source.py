"""``desk add <url> [--label ...]``: put a web page on the owner's source list.

Plain file work, nothing is fetched: the address is checked for its form only (http or
https, a host, no password or key in it), refused when the list already holds the same
page, and appended with an id made from the label or the address. The rest of the file
(owner, fit limits, other sources) is kept as it was; the new file replaces the old one
in one step, so a crash leaves either the old or the new list.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from .contracts import slug

_SECRET_PARAM = re.compile(r"^(?:api[_-]?key|apikey|key|token|access[_-]?token|auth|secret|password|pass|pwd|"
                           r"sig|signature|session|sessionid)$", re.I)
CHECKS = ("daily", "weekly", "monthly")


class AddError(Exception):
    """The address or the list cannot be used; the message says why, for the owner."""


@dataclass(frozen=True)
class Added:
    id: str
    url: str
    path: Path
    created: bool


def check_url(url: str) -> str:
    """The address as it will be stored, or AddError with the reason."""
    u = (url or "").strip()
    if not u or any(c.isspace() for c in u):
        raise AddError(f"not a web address: {url!r} (it is empty or has spaces)")
    if len(u) > 2000:
        raise AddError("the address is longer than 2000 characters")
    parts = urlsplit(u)
    if parts.scheme.lower() not in ("http", "https"):
        raise AddError(f"not a web address: {u} (it must start with https:// or http://)")
    if not parts.hostname or "." not in parts.hostname and parts.hostname != "localhost":
        raise AddError(f"not a web address: {u} (no host name)")
    if parts.username or parts.password:
        raise AddError("the address holds a user name or password; Desk never stores those. "
                       "Give the public address of the page")
    bad = [k for k, _ in parse_qsl(parts.query, keep_blank_values=True) if _SECRET_PARAM.match(k)]
    if bad:
        raise AddError(f"the address carries what looks like a key ({', '.join(bad)}=...); "
                       "Desk never stores keys. Give the public address of the page")
    return u


def same_page(url: str) -> str:
    """The address compared for duplicates: case of scheme and host, default port, a
    trailing slash and the #fragment do not make another page."""
    p = urlsplit(url.strip())
    host = (p.hostname or "").lower()
    port = p.port
    if port and not ((p.scheme.lower() == "http" and port == 80) or (p.scheme.lower() == "https" and port == 443)):
        host = f"{host}:{port}"
    path = p.path.rstrip("/") or "/"
    return urlunsplit(("https" if p.scheme.lower() in ("http", "https") else p.scheme.lower(), host, path, p.query, ""))


def _new_id(label: str | None, url: str, taken: set[str]) -> str:
    p = urlsplit(url)
    base = slug(label) if label else slug(f"{(p.hostname or '').removeprefix('www.')} {p.path}")
    base = base[:60].strip("-") or "source"
    sid, n = base, 2
    while sid in taken:
        sid, n = f"{base}-{n}", n + 1
    return sid


def add_source(sources_file: Path, url: str, label: str | None = None, check: str = "weekly") -> Added:
    """Append a web source to ``sources_file`` (created when missing). Never fetches."""
    url = check_url(url)
    if check not in CHECKS:
        raise AddError(f"--check must be one of {', '.join(CHECKS)}")
    path = Path(sources_file)
    created = not path.exists()
    if created:
        data: dict = {"sources": []}
    else:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise AddError(f"{path} is not valid JSON ({exc}); fix it or give another --sources file") from exc
        if not isinstance(data, dict) or not isinstance(data.get("sources", []), list):
            raise AddError(f"{path} has no \"sources\" list")
        data.setdefault("sources", [])
    want = same_page(url)
    for s in data["sources"]:
        if isinstance(s, dict) and s.get("url") and same_page(str(s["url"])) == want:
            raise AddError(f"already on the list as {s.get('id', '?')}: {s['url']}")
    taken = {str(s.get("id")) for s in data["sources"] if isinstance(s, dict)}
    entry = {"id": _new_id(label, url, taken), "url": url, "check": check}
    if label:
        entry["label"] = label.strip()
    data["sources"].append(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return Added(entry["id"], url, path, created)
