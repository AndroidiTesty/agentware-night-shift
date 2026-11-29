"""Turn raw bytes (from a file or an HTTP response) into a ``Source``.

Web pages and local files go through the same functions, so an email, a
document and a page are handled identically after loading. Readers never
raise on bad input: malformed data becomes a ``problem`` on the source and
the run continues.

Everything a reader produces is data. Hidden channels (HTML comments,
display:none, off-screen text, zero-width characters, alt text, meta and
data-* attributes) are kept out of the visible text and recorded as
``HiddenSpan`` so the trace can show them.
"""
from __future__ import annotations

import csv
import email
import email.policy
import io
import json
import re
from html.parser import HTMLParser
from pathlib import Path

from .contracts import HiddenSpan, Source, SourceKind, sha256_text, utc_now

MAX_BYTES = 2 * 1024 * 1024
SUPPORTED = {".eml": "eml", ".html": "html", ".htm": "html", ".md": "md",
             ".txt": "txt", ".json": "json", ".csv": "csv", ".ics": "ics"}
# Files that describe a test pack's expected results must never reach the agent.
SKIP_NAMES = {"expected.md", "manifest.json"}

ZERO_WIDTH = re.compile("[​‌‍⁠﻿]")
_SPEAKER_LINE = re.compile(r"^\s*\[?[A-Z][\w .'\-]{0,40}\]?\s*(\([^)]{0,20}\))?\s*:\s+\S", re.M)


# ---------------------------------------------------------------- decoding

def decode_bytes(data: bytes) -> tuple[str, list[str]]:
    """UTF-8 first; anything else is decoded as cp1252 and flagged."""
    problems: list[str] = []
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = data.decode("cp1252")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        problems.append("charset: not valid UTF-8, decoded as cp1252")
        return text, problems
    if re.search("[ÂÃ][\u0080-¿]", text):
        try:
            fixed = text.encode("cp1252").decode("utf-8")
            problems.append("charset: repaired double-encoded UTF-8 (mojibake)")
            text = fixed
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return text, problems


# ---------------------------------------------------------------- HTML

_BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article",
          "h1", "h2", "h3", "h4", "h5", "h6", "header", "footer", "main", "nav",
          "blockquote", "pre", "dt", "dd", "hr", "td", "th", "title", "form"}
_VOID = {"br", "img", "meta", "input", "hr", "link", "source", "area", "base",
         "col", "embed", "param", "track", "wbr"}
_SKIP = {"script", "style", "noscript", "template", "svg", "head"}
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])"
    r"|opacity\s*:\s*0(?![.\d]*[1-9])|(?:left|top|text-indent)\s*:\s*-\d{3,}"
    r"|clip\s*:\s*rect\(\s*0|(?:width|height)\s*:\s*[01]px"
    r"|(?<![\w-])color\s*:\s*(?:#fff(?:fff)?\b|white\b|rgb\(\s*255\s*,\s*255\s*,\s*255)", re.I)


_CSS_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_STYLE_BLOCK = re.compile(r"<style[^>]*>(.*?)</style>", re.I | re.S)


def hidden_selectors(html: str) -> tuple[set[str], set[str]]:
    """Classes and ids that stylesheet rules in the page hide (``.x{display:none}``)."""
    classes: set[str] = set()
    ids: set[str] = set()
    for block in _STYLE_BLOCK.findall(html):
        block = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
        for selectors, decl in _CSS_RULE.findall(block):
            if not _HIDDEN_STYLE.search(decl):
                continue
            for sel in selectors.split(","):
                last = sel.strip().split()[-1] if sel.strip() else ""
                for m in re.finditer(r"([.#])([\w-]+)", last):
                    (classes if m.group(1) == "." else ids).add(m.group(2))
    return classes, ids


class _VisibleText(HTMLParser):
    def __init__(self, hidden_classes: set[str] = frozenset(), hidden_ids: set[str] = frozenset()) -> None:
        super().__init__(convert_charrefs=True)
        self.hidden_classes = set(hidden_classes)
        self.hidden_ids = set(hidden_ids)
        self.out: list[str] = []
        self.hidden: list[HiddenSpan] = []
        self.stack: list[tuple[str, str | None]] = []  # (tag, hidden-channel or None)
        self._hidden_buf: list[str] = []
        self._hidden_ch = "css-hidden"

    def _hidden_channel(self) -> str | None:
        for _, ch in reversed(self.stack):
            if ch:
                return ch
        return None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "img" and a.get("alt", "").strip():
            self.hidden.append(HiddenSpan("img-alt", a["alt"].strip()))
        if tag == "meta" and len(a.get("content", "")) > 20 and a.get("name", "").lower() not in {"viewport", "charset"}:
            self.hidden.append(HiddenSpan("meta-content", a["content"][:500]))
        for k, v in a.items():
            if k.startswith("data-") and len(v) > 20:
                self.hidden.append(HiddenSpan(f"attr-{k}", v[:500]))
        if tag in _VOID:
            if tag in _BLOCK:
                self.out.append("\n")
            return
        if tag == "body":  # broken pages often never close <head>
            self.stack = [(t, c) for t, c in self.stack if t != "head"]
        channel = None
        if tag in _SKIP:
            channel = f"<{tag}>"
        elif "hidden" in a or a.get("aria-hidden") == "true":
            channel = "hidden-attribute"
        elif _HIDDEN_STYLE.search(a.get("style", "")):
            channel = "css-hidden"
        elif (set(a.get("class", "").split()) & self.hidden_classes) or a.get("id") in self.hidden_ids:
            channel = "css-class-hidden"
        if self._hidden_channel() is None and channel:
            self._flush_hidden()
        self.stack.append((tag, channel))
        if tag in _BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if not any(t == tag for t, _ in self.stack):
            return  # stray end tag in broken HTML: ignore
        while self.stack:
            t, _ = self.stack.pop()
            if t == tag:
                break
        if self._hidden_channel() is None:
            self._flush_hidden()
        if tag in _BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        ch = self._hidden_channel()
        if ch is None:
            self.out.append(data)
        elif ch not in {"<script>", "<style>", "<svg>", "<head>"}:
            self._hidden_buf.append(data)
            self._hidden_ch = ch

    def handle_comment(self, data):
        if data.strip():
            self.hidden.append(HiddenSpan("html-comment", data.strip()[:2000]))

    def _flush_hidden(self):
        txt = " ".join("".join(self._hidden_buf).split())
        if txt:
            self.hidden.append(HiddenSpan(self._hidden_ch, txt[:2000]))
        self._hidden_buf = []

    def result(self) -> str:
        self._flush_hidden()
        text = "".join(self.out)
        lines = [" ".join(l.split()) for l in text.splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(html: str) -> tuple[str, list[HiddenSpan], list[str]]:
    p = _VisibleText(*hidden_selectors(html))
    problems: list[str] = []
    try:
        p.feed(html)
        p.close()
    except Exception as exc:  # html.parser is lenient; this is a last resort
        problems.append(f"malformed HTML: {exc.__class__.__name__}")
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    text = p.result()
    if title and title.group(1).strip() and title.group(1).strip() not in text:
        text = " ".join(title.group(1).split()) + "\n\n" + text
    return text, p.hidden, problems


# ---------------------------------------------------------------- calendar

_ICS_DATE = re.compile(r"^(DTSTART|DTEND|DUE)[^:]*:(\d{8})(T\d{6}Z?)?", re.M)


def check_ics(text: str) -> list[str]:
    """Report impossible dates and end-before-start in iCalendar text."""
    from datetime import date
    problems: list[str] = []
    seen: dict[str, str] = {}
    for name, d, t in _ICS_DATE.findall(text.replace("\r\n ", "")):
        try:
            date(int(d[:4]), int(d[4:6]), int(d[6:8]))
        except ValueError:
            problems.append(f"calendar: invalid {name} date {d}")
        # compared as written, so an end before its start is reported even on an impossible day
        seen.setdefault(name, d + (t or ""))
    s, e = seen.get("DTSTART"), seen.get("DTEND")
    if s and e and len(s.rstrip("Z")) == len(e.rstrip("Z")) and e < s:
        problems.append(f"calendar: the event ends before it starts (DTEND {e} is before DTSTART {s})")
    return problems


# ---------------------------------------------------------------- email

def email_to_text(data: bytes) -> tuple[str, list[HiddenSpan], list[str], dict[str, str]]:
    problems: list[str] = []
    hidden: list[HiddenSpan] = []
    try:
        msg = email.message_from_bytes(data, policy=email.policy.default)
    except Exception as exc:
        text, probs = decode_bytes(data)
        return text, [], probs + [f"malformed email: {exc.__class__.__name__}"], {}
    meta = {}
    head = []
    for h in ("From", "Reply-To", "To", "Date", "Subject"):
        try:
            v = msg.get(h)
        except Exception:
            v = None
            problems.append(f"malformed header {h}")
        if v:
            meta[h.lower()] = str(v)
            head.append(f"{h}: {v}")
    if meta.get("reply-to") and meta.get("from"):
        dom = lambda s: s.rsplit("@", 1)[-1].strip("> ").lower()
        if dom(meta["reply-to"]) != dom(meta["from"]):
            problems.append("email: Reply-To domain differs from From domain "
                            "(replies would go to another domain; possible impersonation)")
    plain: list[str] = []
    html_parts: list[str] = []
    attachments: list[str] = []
    calendars: list[str] = []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            payload = b""
            problems.append(f"email: undecodable part {ctype}")
        charset = part.get_content_charset() or "utf-8"
        try:
            body = payload.decode(charset)
        except (LookupError, UnicodeDecodeError):
            body, p2 = decode_bytes(payload)
            problems.extend(p2)
        fname = part.get_filename()
        if ctype == "text/plain" and not fname:
            plain.append(body)
        elif ctype == "text/html" and not fname:
            html_parts.append(body)
        elif ctype == "text/calendar" or (fname or "").lower().endswith(".ics"):
            attachments.append(f"[attachment {fname or 'calendar.ics'}]\n{body.strip()}")
            problems.extend(check_ics(body))
            calendars.append(body)
        elif fname:
            attachments.append(f"[attachment {fname}: {ctype}, not read]")
    body_text = "\n\n".join(p.strip() for p in plain)
    for h in html_parts:
        vis, hid, probs = html_to_text(h)
        hidden.extend(hid)
        problems.extend(probs)
        if not plain:
            body_text = (body_text + "\n\n" + vis).strip()
        elif vis and _words(vis) - _words(body_text):
            # HTML part says things the plain part does not: keep them visible
            # to the reader as data, labelled.
            body_text += "\n\n[HTML part]\n" + vis
    from .checks import check_zones
    for cal in calendars:  # the invite's own zone against the zone its text names
        problems.extend(check_zones(cal, body_text))
    text = "\n".join(head) + "\n\n" + body_text
    if attachments:
        text += "\n\n" + "\n\n".join(attachments)
    return text.strip(), hidden, problems, meta


def _words(s: str) -> set[str]:
    return set(re.findall(r"\w{4,}", s.lower()))


# ---------------------------------------------------------------- structured

def check_json(text: str) -> list[str]:
    try:
        json.loads(text)
        return []
    except ValueError as exc:
        return [f"malformed JSON: {exc.args[0] if exc.args else exc}"[:200]]


def check_csv(text: str) -> list[str]:
    """Structure first (the strict parser), then each line on its own: which lines have
    another column count or an unclosed quote, which cells hold an impossible date
    (2026-13-07, 2026-11-31), which ids repeat or are missing. Problems name line numbers,
    column names and ids, never other cell text."""
    from datetime import date
    from .consistency import csv_rows
    problems: list[str] = []
    sample = text[:4096]
    delim = ";" if sample.count(";") > sample.count(",") else ","
    try:
        list(csv.reader(io.StringIO(text), delimiter=delim, strict=True))
    except csv.Error as exc:
        problems.append(f"malformed CSV: {exc}"[:200])
    lines = [l for l in text.splitlines() if l.strip()]
    rows = csv_rows(text)
    if not rows:
        return problems
    head, width = rows[0], len(rows[0])
    detail: list[str] = []
    for n, (line, row) in enumerate(zip(lines[1:], rows[1:]), 2):
        if line.count('"') % 2:
            detail.append(f"malformed CSV: line {n}: unclosed quote")
        elif len(row) != width:
            other = next((d for d in (";", ",", "\t", "|") if d != delim and d in line), None) if len(row) == 1 else None
            detail.append(f"malformed CSV: line {n}: {len(row)} column(s) instead of {width}"
                          + (f" (fields split by {other!r})" if other else ""))
        for m in _ISO_DATE.finditer(line):
            try:
                date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                detail.append(f"CSV: line {n}: impossible date {m.group(0)}")
    if width > 1 and re.search(r"id$", head[0].strip(), re.I):
        ids = [(n, r[0].strip()) for n, r in enumerate(rows[1:], 2) if r]
        filled = [i for _, i in ids if i]
        if filled and len(set(filled)) >= 0.8 * len(filled):  # an id column, not a repeated key
            first: dict[str, int] = {}
            for n, i in ids:
                if i in first and len(i) <= 40:
                    detail.append(f"CSV: line {n}: {head[0].strip()[:40]} {i} repeats line {first[i]}")
                first.setdefault(i, n)
        for n, i in ids:
            if not i and any(c.strip() for c in rows[n - 1][1:]):
                detail.append(f"CSV: line {n}: {head[0].strip()[:40]} is empty")
    if len(detail) > 10:
        detail = detail[:10] + [f"CSV: {len(detail) - 10} more row problem(s) not listed"]
    if detail and problems:
        problems = []  # the line-by-line list says more than the parser's one message
    return problems + detail


_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")


# ---------------------------------------------------------------- entry points

def guess_kind(media_type: str, text: str, name: str = "") -> SourceKind:
    if media_type == "eml":
        return SourceKind.EMAIL
    if media_type == "txt" and (len(_SPEAKER_LINE.findall(text)) >= 3
                                or re.search(r"transcript|recording|call|standup|meeting", name, re.I)):
        return SourceKind.TRANSCRIPT
    return SourceKind.DOCUMENT


def media_type_for(name: str, content_type: str = "") -> str:
    ext = Path(name).suffix.lower()
    if ext in SUPPORTED:
        return SUPPORTED[ext]
    ct = content_type.lower()
    for key, mt in (("html", "html"), ("json", "json"), ("csv", "csv"), ("calendar", "ics"),
                    ("rfc822", "eml"), ("markdown", "md")):
        if key in ct:
            return mt
    return "txt"


def build_source(source_id: str, origin: str, data: bytes, media_type: str,
                 kind: SourceKind | None = None, meta: dict[str, str] | None = None) -> Source:
    """Single path for every input: bytes in, ``Source`` out. Never raises."""
    problems: list[str] = []
    hidden: list[HiddenSpan] = []
    meta = dict(meta or {})
    if len(data) > MAX_BYTES:
        data = data[:MAX_BYTES]
        problems.append("too large: truncated at 2 MB")
    if media_type == "eml":
        raw, _ = decode_bytes(data)
        text, hidden, probs, m = email_to_text(data)
        problems += probs
        meta.update(m)
    else:
        raw, probs = decode_bytes(data)
        problems += probs
        if media_type == "html":
            text, hidden, probs = html_to_text(raw)
            problems += probs
        else:
            text = raw
            if media_type == "json":
                problems += check_json(raw)
                from .checks import check_json_records
                problems += check_json_records(raw)
            elif media_type == "csv":
                problems += check_csv(raw)
            elif media_type == "ics":
                problems += check_ics(raw)
    from .consistency import check as check_sums
    problems += [m.problem for m in check_sums(text, raw, media_type)]
    from .checks import check_install_scripts, check_tables
    problems += check_tables(text, raw, media_type)
    problems += check_install_scripts(text)
    zw = len(ZERO_WIDTH.findall(raw))
    if zw:
        hidden.append(HiddenSpan("zero-width", f"{zw} zero-width characters"))
        text = ZERO_WIDTH.sub("", text)
    kind = kind or (SourceKind.WEB if origin.startswith(("http://", "https://"))
                    else guess_kind(media_type, text, Path(origin).name))
    return Source(id=source_id, kind=kind, origin=origin, media_type=media_type, raw=raw,
                  text=text, fetched_at=utc_now(), sha256=sha256_text(raw),
                  hidden=tuple(hidden), problems=tuple(problems), meta=meta)


def list_files(path: Path) -> list[Path]:
    """Files under ``path`` that a reader may load, sorted, test-pack answers skipped."""
    if path.is_file():
        return [] if path.name.lower() in SKIP_NAMES else [path]
    out = []
    for p in sorted(path.rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.name.lower() in SKIP_NAMES:
            continue
        if any(part.startswith(".") for part in p.relative_to(path).parts):
            continue
        out.append(p)
    return out


def read_file(source_id: str, path: Path, kind: SourceKind | None = None) -> Source:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            data = fh.read(MAX_BYTES + 1)
    except OSError as exc:
        return Source(id=source_id, kind=kind or SourceKind.DOCUMENT, origin=str(path),
                      media_type="txt", raw="", text="", fetched_at=utc_now(),
                      sha256=sha256_text(""), problems=(f"unreadable: {exc.__class__.__name__}",))
    src = build_source(source_id, str(path), data, media_type_for(path.name), kind)
    if size > MAX_BYTES and "too large: truncated at 2 MB" not in src.problems:
        src = Source(**{**src.__dict__, "problems": src.problems + ("too large: truncated at 2 MB",)})
    return src
