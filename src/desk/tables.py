"""The tables a source holds, found once per source: a CSV file, HTML tables, Markdown pipe tables.

``find_tables`` is what ``readers.build_source`` calls; the arithmetic check
(``consistency.check``) and the value check (``checks.check_tables``) both read its rows.
"""
from __future__ import annotations

import csv
import io
import re
from html.parser import HTMLParser


def csv_delimiter(text: str) -> str:
    """``;`` when the start of the file has more semicolons than commas, else ``,``."""
    sample = text[:4096]
    return ";" if sample.count(";") > sample.count(",") else ","


def csv_rows(text: str) -> list[list[str]]:
    """Each line parsed on its own, so one broken line (an unclosed quote) breaks only itself."""
    delim = csv_delimiter(text)
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(next(csv.reader(io.StringIO(line), delimiter=delim)))
        except (csv.Error, StopIteration):
            rows.append([line])
    return rows


class _Tables(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._stack: list[list[list[str]]] = []
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append([])
        elif tag == "tr" and self._stack:
            self._stack[-1].append([])
        elif tag in ("td", "th") and self._stack:
            if not self._stack[-1]:
                self._stack[-1].append([])
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._stack:
            self._stack[-1][-1].append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def html_tables(html: str) -> list[list[list[str]]]:
    p = _Tables()
    try:
        p.feed(html)
        p.close()
    except Exception:
        pass
    return p.tables + p._stack


def md_tables(text: str) -> list[list[list[str]]]:
    tables, cur = [], []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("|") and s.count("|") >= 3:
            if re.fullmatch(r"\|[\s:|-]+\|?", s):
                continue  # |---|---|
            cur.append([c for c in s.strip("|").split("|")])
        elif cur:
            tables.append(cur)
            cur = []
    if cur:
        tables.append(cur)
    return tables


def find_tables(text: str, raw: str = "", media_type: str = "txt") -> list[list[list[str]]]:
    """Rows of every table in the source. A CSV file is one table (each line parsed on its own);
    otherwise HTML tables in the raw page (html, eml) and Markdown pipe tables in the text."""
    if media_type == "csv":
        return [csv_rows(raw or text)]
    tables = html_tables(raw) if media_type in ("html", "eml") and "<t" in (raw or "").lower() else []
    return tables + md_tables(text)
