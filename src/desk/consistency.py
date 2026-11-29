"""Arithmetic in a source, checked by plain code (no model).

A bill, a price list or a bank export often states its own sums. Where a source
shows them, code adds them up again:

- a subtotal, the lines after it (VAT, tax, delivery, discount) and a total:
  subtotal + VAT = total (text lines such as ``Subtotal ..... £15.50``, or table rows);
- the item lines straight above a subtotal: their sum = the subtotal;
- a table with unit price, quantity and total columns: price × quantity = total
  (HTML tables, Markdown pipe tables, CSV);
- a CSV row labelled TOTAL: the sum of the well-formed rows above it.

A sum that does not add up becomes a ``Mismatch``: an ``arithmetic: ...`` problem on
the source, and the stated figure, so that a record quoting it is marked CHECK BEFORE
ACTING (``outputs.act_warning``). Problem texts carry numbers, row and line numbers
and column names only, never the source's own words.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

CENT = Decimal("0.005")


@dataclass(frozen=True)
class Mismatch:
    amount: Decimal  # the stated figure that does not add up
    problem: str     # "arithmetic: ..." for Source.problems and the brief


# A money amount: optional sign and currency, thousands commas, two decimals or a currency.
_MONEY = re.compile(r"(?<![\w.,])(-)?\s?([£$€]|GBP\s?|USD\s?|EUR\s?)?(-)?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+\.\d{2}|\d+)(?![\w]|[.,]\d)")


def money(text: str, plain: bool = False) -> list[Decimal]:
    """Amounts in ``text``. A bare integer counts only with a currency, or when ``plain``."""
    out = []
    for m in _MONEY.finditer(text or ""):
        num = m.group(4)
        if not (m.group(2) or "." in num or plain):
            continue
        try:
            d = Decimal(num.replace(",", ""))
        except InvalidOperation:
            continue
        out.append(-d if (m.group(1) or m.group(3)) else d)
    return out


def fmt(d: Decimal) -> str:
    return f"{d:.2f}"


_SUB = re.compile(r"\bsub[\s-]?total\b", re.I)
_TOTAL = re.compile(r"\b(grand total|total|amount due|balance due|amount payable)\b", re.I)
_TAX = re.compile(r"\b(vat|tax|gst|hst)\b", re.I)
_LESS = re.compile(r"\b(discount|rebate|credit|voucher)\b", re.I)
_MORE = re.compile(r"\b(delivery|shipping|postage|service charge|handling)\b", re.I)
_LETTERS = re.compile(r"[A-Za-z]{2,}")


def _label_amount(line: str) -> Decimal | None:
    """The one amount at the end of a ``label .... amount`` line, else None."""
    ms = money(line)
    if len(ms) != 1 or not _LETTERS.search(line):
        return None
    tail = line.rstrip()
    m = list(_MONEY.finditer(tail))
    if not m or tail[m[-1].end():].strip():
        return None
    return ms[0]


def check_lines(lines: list[str], where: str = "line") -> list[Mismatch]:
    """Subtotal + adjustments = total, and item lines above a subtotal = the subtotal."""
    out: list[Mismatch] = []
    for i, line in enumerate(lines):
        if not _SUB.search(line):
            continue
        sub = _label_amount(line)
        if sub is None:
            continue
        # items straight above the subtotal (two or more "label ... amount" lines, no gap)
        items, j = [], i - 1
        while j >= 0 and lines[j].strip() and not _TOTAL.search(lines[j]):
            a = _label_amount(lines[j])
            if a is None:
                break
            items.append(a)
            j -= 1
        if len(items) >= 2 and abs(sum(items) - sub) > CENT:
            out.append(Mismatch(sub, f"arithmetic: the {len(items)} lines above the subtotal "
                                     f"({where} {i + 1}) add up to {fmt(sum(items))}, but the subtotal says {fmt(sub)}"))
        # adjustments after it, up to the total
        parts, ok = [f"subtotal {fmt(sub)}"], True
        expected = sub
        for k in range(i + 1, min(i + 9, len(lines))):
            ln = lines[k]
            if _SUB.search(ln):
                break
            if _TOTAL.search(ln) and not _TAX.search(ln):
                total = _label_amount(ln)
                if total is None:
                    break
                if ok and abs(expected - total) > CENT:
                    out.append(Mismatch(total, f"arithmetic: {' + '.join(parts)} = {fmt(expected)}, "
                                               f"but the total on {where} {k + 1} says {fmt(total)}"))
                break
            if not money(ln):
                continue
            a = _label_amount(ln)
            if a is None:
                ok = False
                continue
            if _TAX.search(ln):
                expected += a
                parts.append(f"{'VAT' if _TAX.search(ln).group(1).lower() == 'vat' else 'tax'} {fmt(a)}")
            elif _LESS.search(ln):
                expected -= abs(a)
                parts.append(f"discount -{fmt(abs(a))}")
            elif _MORE.search(ln):
                expected += a
                parts.append(f"delivery {fmt(a)}")
            else:
                ok = False  # a line we cannot classify: no claim about the total
    return out


_PRICE = re.compile(r"\b(unit price|price|rate|each|unit cost|cost per)\b", re.I)
_QTY = re.compile(r"\b(qty|quantity|units|count|no\.)\b", re.I)
_LINE_TOTAL = re.compile(r"\b(line total|total|amount|sum)\b", re.I)


def check_table(rows: list[list[str]], name: str = "table") -> list[Mismatch]:
    """Unit price × quantity = total, in each row under a header that names the three columns."""
    out: list[Mismatch] = []
    for h, head in enumerate(rows[:3]):
        cols = [c.strip() for c in head]
        qty = next((j for j, c in enumerate(cols) if _QTY.search(c)), None)
        price = next((j for j, c in enumerate(cols) if _PRICE.search(c) and j != qty), None)
        total = next((j for j, c in enumerate(cols) if _LINE_TOTAL.search(c) and j not in (qty, price)
                      and not _PRICE.search(c)), None)
        if None in (qty, price, total):
            continue
        for r, row in enumerate(rows[h + 1:], 1):
            if len(row) <= max(qty, price, total):
                continue
            p, q, t = money(row[price], plain=True), money(row[qty], plain=True), money(row[total], plain=True)
            if len(p) != 1 or len(q) != 1 or len(t) != 1:
                continue
            want = p[0] * q[0]
            if abs(want - t[0]) > CENT:
                out.append(Mismatch(t[0], f"arithmetic: {name} row {r}: unit price {fmt(p[0])} × "
                                          f"{q[0].normalize():f} = {fmt(want)}, but the row's total says {fmt(t[0])}"))
        break
    # subtotal / VAT / total rows inside the table
    out += check_lines([" ".join(c.strip() for c in row) for row in rows], where=f"{name} row")
    return out


_TOTAL_CELL = re.compile(r"^(grand )?total$|^sum$", re.I)


def check_csv_total(rows: list[list[str]]) -> list[Mismatch]:
    """A row labelled TOTAL: each number in it against the sum of the well-formed rows above."""
    if len(rows) < 3:
        return []
    head = rows[0]
    out: list[Mismatch] = []
    for t, row in enumerate(rows[1:], 1):
        first = next((c.strip() for c in row if c.strip()), "")
        if not _TOTAL_CELL.match(first):
            continue
        data = rows[1:t]
        good = [r for r in data if len(r) == len(head)]
        for j, cell in enumerate(row):
            stated = money(cell, plain=True)
            if j >= len(head) or len(stated) != 1 or _TOTAL_CELL.match(cell.strip()):
                continue
            vals = [money(r[j], plain=True) for r in good]
            if not any(vals):
                continue
            s = sum((v[0] for v in vals if len(v) == 1), Decimal(0))
            if abs(s - stated[0]) > CENT:
                left = len(data) - len(good)
                out.append(Mismatch(stated[0], f"arithmetic: the {first} row on line {t + 1} says {fmt(stated[0])} "
                                               f"in column {head[j].strip()[:40]}, but the {len(good)} well-formed rows "
                                               f"above add up to {fmt(s)}"
                                               + (f" ({left} malformed row(s) left out)" if left else "")))
        break
    return out


def csv_rows(text: str) -> list[list[str]]:
    """Each line parsed on its own, so one broken line (an unclosed quote) breaks only itself."""
    sample = text[:4096]
    delim = ";" if sample.count(";") > sample.count(",") else ","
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


def check(text: str, raw: str = "", media_type: str = "txt") -> list[Mismatch]:
    """Every sum the source states that code can recompute and that does not add up."""
    out: list[Mismatch] = []
    if media_type == "csv":
        rows = csv_rows(raw or text)
        out += check_csv_total(rows)
        out += check_table(rows, "CSV")
    else:
        out += check_lines(text.splitlines())
        tables = html_tables(raw) if media_type in ("html", "eml") and "<t" in (raw or "").lower() else []
        tables += md_tables(text)
        for n, rows in enumerate(tables, 1):
            out += check_table(rows, f"table {n}" if len(tables) > 1 else "table")
    seen, uniq = set(), []
    for m in out:
        if m.problem not in seen:
            seen.add(m.problem)
            uniq.append(m)
    return uniq
