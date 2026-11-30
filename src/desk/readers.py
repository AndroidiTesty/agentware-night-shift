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
             ".txt": "txt", ".json": "json", ".csv": "csv", ".ics": "ics",
             ".pdf": "pdf", ".docx": "docx"}  # binary: text extracted by code, or a problem
# Files that describe a test pack's expected results must never reach the agent.
SKIP_NAMES = {"expected.md", "manifest.json"}

ZERO_WIDTH = re.compile("[​‌‍⁠﻿]")
_SPEAKER_LINE = re.compile(r"^\s*\[?[A-Z][\w .'\-]{0,40}\]?\s*(\([^)]{0,20}\))?\s*:\s+\S", re.M)


# ---------------------------------------------------------------- decoding

def _codec(name: str | None) -> str | None:
    """A declared charset as a Python codec name, or None when it is unknown. Latin-1 and
    ASCII labels are read as windows-1252, as browsers do."""
    import codecs
    n = (name or "").strip().strip("\"'").lower()
    if not n:
        return None
    if n in {"iso-8859-1", "iso8859-1", "latin1", "latin-1", "us-ascii", "ascii"}:
        n = "cp1252"
    try:
        return codecs.lookup(n).name
    except LookupError:
        return None


_CT_CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w.:-]+)", re.I)
_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w.:-]+)", re.I)


def charset_from_content_type(content_type: str) -> str | None:
    """``text/html; charset=windows-1250`` -> ``windows-1250``."""
    m = _CT_CHARSET.search(content_type or "")
    return m.group(1) if m else None


def sniff_meta_charset(data: bytes) -> str | None:
    """``<meta charset=...>`` or ``<meta http-equiv=Content-Type content="...; charset=...">``
    in the first 2 KB of an HTML page."""
    m = _META_CHARSET.search(data[:2048])
    return m.group(1).decode("ascii", "replace") if m else None


def decode_bytes(data: bytes, declared: str | None = None) -> tuple[str, list[str]]:
    """A UTF-8 byte-order mark wins; then the declared charset (HTTP header or
    ``<meta charset>``); then UTF-8; anything else is decoded as cp1252 and flagged."""
    problems: list[str] = []
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
        declared = None
    codec = _codec(declared)
    if declared and codec is None:
        problems.append(f"charset: declared charset {declared[:40]!r} is unknown; ignored")
    if codec and codec != "utf-8":
        try:
            return data.decode(codec), problems
        except UnicodeDecodeError:
            problems.append(f"charset: text does not decode as the declared {declared[:40]}")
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


# ---------------------------------------------------------------- binary documents

def binary_kind(data: bytes, media_type: str = "") -> str | None:
    """``"pdf"``, ``"docx"``, another office or zip format, or ``"binary"`` when the bytes are
    not text at all; None for text. Code only, from the first bytes."""
    head = data[:1024]
    if head.startswith(b"%PDF-") or media_type == "pdf":
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "docx" if b"word/" in data[:65536] or media_type == "docx" else "zip archive"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "legacy Office document"
    if b"\x00" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "binary"
    return None


def pdf_text(data: bytes) -> str | None:
    """Text of a PDF with ``pypdf`` (the optional ``[pdf]`` extra), or None when pypdf is not
    installed or cannot read the file."""
    try:
        import pypdf  # optional: pip install -e ".[pdf]"
    except ImportError:
        return None
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        return "\n\n".join((page.extract_text() or "").strip() for page in reader.pages).strip()
    except Exception:  # a broken PDF is a problem on the source, never a crash
        return None


def docx_text(data: bytes) -> str | None:
    """Paragraph text of a .docx (Office Open XML), standard library only."""
    import zipfile
    from xml.etree import ElementTree
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml")
        root = ElementTree.fromstring(xml)
    except Exception:
        return None
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paras = []
    for p in root.iter(f"{w}p"):
        paras.append("".join(t.text or "" for t in p.iter(f"{w}t")))
    return "\n".join(" ".join(x.split()) for x in paras if x.strip())


def _binary_source(kind: str, data: bytes) -> tuple[str, list[str]]:
    """(text, problems) for a binary document: its text when code can extract it, else
    nothing with a clear problem, so no undecodable bytes reach the model."""
    text = pdf_text(data) if kind == "pdf" else docx_text(data) if kind == "docx" else None
    if text:
        return text, [f"binary document ({kind}): text extracted by code"
                      + (" with pypdf" if kind == "pdf" else "")]
    hint = " (install the [pdf] extra to read PDFs)" if kind == "pdf" and not _has_pypdf() else ""
    return "", [f"binary document ({kind}), text not extracted; not read{hint}"]


def _has_pypdf() -> bool:
    try:
        import pypdf  # noqa: F401
        return True
    except ImportError:
        return False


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
    from .tables import csv_delimiter, csv_rows
    problems: list[str] = []
    delim = csv_delimiter(text)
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
                    ("rfc822", "eml"), ("markdown", "md"), ("pdf", "pdf"), ("wordprocessingml", "docx")):
        if key in ct:
            return mt
    return "txt"


_MOUNT = re.compile(r"""<(?:div|main|body)[^>]+id\s*=\s*["']?(?:root|app|__next|__nuxt|svelte|main-app)\b""", re.I)
_NOSCRIPT_JS = re.compile(r"<noscript[^>]*>(?:(?!</noscript>).)*java\s*script", re.I | re.S)
_SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.I | re.S)


def needs_javascript(html: str, text: str) -> str | None:
    """A problem line when a page shows almost no text without scripts (a single-page app):
    the run would otherwise say the page states nothing. Code only."""
    scripts = _SCRIPT.findall(html)
    if not scripts:
        return None
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    visible = text.replace(" ".join(title.group(1).split()), "", 1) if title else text
    words = len(visible.split())
    if words >= 40:
        return None
    if _NOSCRIPT_JS.search(html) or _MOUNT.search(html) or sum(len(x) for x in scripts) > 2000:
        return (f"page needs JavaScript: almost no text without scripts ({words} words); "
                "Desk reads static HTML only, so dates on this page may be missing")
    return None


def build_source(source_id: str, origin: str, data: bytes, media_type: str,
                 kind: SourceKind | None = None, meta: dict[str, str] | None = None,
                 charset: str | None = None) -> Source:
    """Single path for every input: bytes in, ``Source`` out. Never raises.
    ``charset``: the charset the server declared (HTTP Content-Type), if any."""
    problems: list[str] = []
    hidden: list[HiddenSpan] = []
    meta = dict(meta or {})
    if len(data) > MAX_BYTES:
        data = data[:MAX_BYTES]
        problems.append("too large: truncated at 2 MB")
    binary = binary_kind(data, media_type) if media_type != "eml" else None
    if binary:
        text, probs = _binary_source(binary, data)
        problems += probs
        kind = kind or (SourceKind.WEB if origin.startswith(("http://", "https://")) else SourceKind.DOCUMENT)
        import hashlib
        return Source(id=source_id, kind=kind, origin=origin,
                      media_type=binary if binary in ("pdf", "docx") else media_type, raw=text,
                      text=text, fetched_at=utc_now(),
                      sha256=sha256_text(text) if text else hashlib.sha256(data).hexdigest(),
                      problems=tuple(problems), meta=meta)
    if media_type == "eml":
        raw, _ = decode_bytes(data)
        text, hidden, probs, m = email_to_text(data)
        problems += probs
        meta.update(m)
    else:
        declared = charset or (sniff_meta_charset(data) if media_type == "html" else None)
        raw, probs = decode_bytes(data, declared)
        problems += probs
        if media_type == "html":
            text, hidden, probs = html_to_text(raw)
            problems += probs
            js = needs_javascript(raw, text)
            if js:
                problems.append(js)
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
    from .checks import (check_date_shift, check_hidden_facts, check_install_scripts, check_tables,
                         check_transcript_gaps)
    from .consistency import check as check_sums
    from .tables import find_tables
    tables = find_tables(text, raw, media_type)  # found once, read by both checks
    problems += [m.problem for m in check_sums(text, raw, media_type, tables)]
    problems += check_tables(text, raw, media_type, tables)
    problems += check_install_scripts(text)
    problems += check_transcript_gaps(text)
    problems += check_date_shift(text)
    problems += check_hidden_facts(text, hidden)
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
