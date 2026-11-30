"""Deterministic quote verification. No LLM anywhere in this file.

A candidate fact may only become ``verified`` when its quote is found in the
visible text of the source after a fixed normalisation. The normalisation
only removes differences a human reader would not see (Unicode forms,
zero-width characters, curly vs straight quotes, dash variants, whitespace,
letter case). It never removes or adds words.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from datetime import date, datetime

from .contracts import Candidate, FieldKind, QuoteCheck, Source

# Zero-width and invisible format characters that hide text from humans.
INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­᠎"), None)

_TRANSLATE = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
    "«": '"', "»": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
    "―": "-", "−": "-",
    "…": "...",
})
_WS = re.compile(r"\s+")

MIN_QUOTE_CHARS = 4
MAX_QUOTE_CHARS = 600


def normalize(text: str) -> str:
    """Canonical form used on both sides of the comparison."""
    t = unicodedata.normalize("NFKC", text or "")
    t = t.translate(INVISIBLE).translate(_TRANSLATE)
    t = _WS.sub(" ", t)
    return t.strip().casefold()


def _strip_edges(q: str) -> str:
    # Models often wrap quotes in quote marks or end them with a period the page lacks.
    return q.strip().strip("\"'").strip().rstrip(".,;:").strip()


def quote_in_text(quote: str, text: str) -> bool:
    """The quote check's own matching, for a stored quote against a source read again."""
    if not (quote or "").strip():
        return False
    if quote in text:
        return True
    nq = normalize(_strip_edges(quote))
    return len(nq) >= MIN_QUOTE_CHARS and nq in normalize(text)


def verify_quote(candidate: Candidate, source: Source) -> QuoteCheck:
    """Is ``candidate.quote`` present in ``source.text``?

    Returns ``exact`` when the raw quote occurs as-is, ``normalized`` when it
    occurs after normalisation, otherwise a reason why not.
    """
    if candidate.source_id != source.id:
        return QuoteCheck(False, "quote is from another source")
    quote = candidate.quote or ""
    if not quote.strip():
        return QuoteCheck(False, "empty quote")
    if len(quote) > MAX_QUOTE_CHARS:
        return QuoteCheck(False, "quote too long")
    idx = source.text.find(quote)
    if idx >= 0 and len(quote.strip()) >= MIN_QUOTE_CHARS:
        return QuoteCheck(True, "exact", idx, idx + len(quote))
    nq = normalize(_strip_edges(quote))
    if len(nq) < MIN_QUOTE_CHARS:
        return QuoteCheck(False, "quote too short")
    hay = normalize(source.text)
    pos = hay.find(nq)
    if pos >= 0:
        return QuoteCheck(True, "normalized", pos, pos + len(nq))
    return QuoteCheck(False, "no text match")


def check_value(candidate: Candidate) -> str | None:
    """Strict validation of the normalised value. Returns a problem or None.

    Deadlines must be real calendar dates (no 30 February, no month 13): we
    never roll an invalid date over into a valid one.
    """
    if candidate.value is None:
        return None
    if candidate.field is not FieldKind.DEADLINE:
        return None if candidate.value.strip() else "empty value"
    return parse_deadline(candidate.value)[1]


def parse_deadline(value: str) -> tuple[datetime | date | None, str | None]:
    v = value.strip()
    try:
        if len(v) == 10:
            return date.fromisoformat(v), None
        return datetime.fromisoformat(v), None
    except ValueError:
        return None, "invalid date"


# ---------------------------------------------------------------- value in quote

_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december"]
_ORDINALS = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
             "ninth", "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth",
             "sixteenth", "seventeenth", "eighteenth", "nineteenth", "twentieth",
             "twenty-first", "twenty-second", "twenty-third", "twenty-fourth", "twenty-fifth",
             "twenty-sixth", "twenty-seventh", "twenty-eighth", "twenty-ninth", "thirtieth",
             "thirty-first"]
_YEAR = re.compile(r"(?<!\d)(19|20)\d\d(?!\d)")
_HHMM = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.h]([0-5]\d)(?!\d)")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SPACE_GROUPED = re.compile(r"(?<![\d.,])\d{1,3}(?: \d{3})+(?!\d|[.,]\d)")


def number_readings(token: str) -> set[float]:
    """The values a written number can have: ``12.50`` -> {12.5}, ``1,234.56`` -> {1234.56},
    ``1.234.567`` -> {1234567}, and the ambiguous ``1.234`` / ``1,234`` -> {1.234, 1234}."""
    t = token.strip()
    seps = re.findall(r"[.,]", t)
    if not seps:
        return {float(t)}
    if len(set(seps)) == 2:  # both marks: the last one is the decimal mark
        dec = seps[-1]
        grp = "," if dec == "." else "."
        if t.count(dec) == 1:
            return {float(t.replace(grp, "").replace(dec, "."))}
        return {float(re.sub(r"[.,]", "", t))}
    sep = seps[0]
    parts = t.split(sep)
    if len(parts) > 2:  # 1.234.567: groups of thousands
        if all(len(p) == 3 for p in parts[1:]):
            return {float("".join(parts))}
        return {float(f"{parts[0]}.{parts[1]}")}
    if len(parts[1]) == 3 and 1 <= len(parts[0]) <= 3 and parts[0] != "0":
        return {float(f"{parts[0]}.{parts[1]}"), float(parts[0] + parts[1])}
    return {float(f"{parts[0]}.{parts[1]}")}


def _date_in_quote(d: date, q: str) -> bool:
    compact = f"{d.year:04d}{d.month:02d}{d.day:02d}"
    if compact in re.sub(r"\D", "", q) and re.search(rf"(?<!\d){compact}(?!\d)", q):
        return True
    if d.isoformat() in q:
        return True
    # numeric forms: 3.3.2027, 03/03/2027, 3/3
    for m in re.finditer(r"(?<!\d)(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?!\d)", q):
        a, b, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if {(a, b), (b, a)} & {(d.day, d.month)} and (not y or int(y[-2:]) == d.year % 100):
            return True
    mon = _MONTHS[d.month - 1]
    month_ok = re.search(rf"\b{mon[:3]}(?:{mon[3:]}|\.)?\b", q) is not None
    day_ok = (re.search(rf"(?<!\d)0?{d.day}(?:st|nd|rd|th)?(?!\d)", q) is not None
              or re.search(rf"\b{_ORDINALS[d.day - 1]}\b", q) is not None)
    return month_ok and day_ok


def value_in_quote(candidate: Candidate) -> str | None:
    """Deterministic: does the quote actually state the normalised value?

    Returns a problem string, or None when the value is supported (or there
    is nothing to check). A real quote next to an invented date is caught here.
    """
    if candidate.value is None:
        return None
    q = normalize(candidate.quote)
    if candidate.field is FieldKind.DEADLINE:
        when, err = parse_deadline(candidate.value)
        if err or when is None:
            return None  # check_value reports invalid dates
        d = when.date() if isinstance(when, datetime) else when
        if not _date_in_quote(d, q):
            return "value not in quote: date"
        years = {int(m.group(0)) for m in _YEAR.finditer(q)}
        if years and d.year not in years and d.strftime("%Y%m%d") not in q.replace("-", ""):
            return "value not in quote: year"
        if isinstance(when, datetime):
            times = {(int(h), int(m)) for h, m in _HHMM.findall(q)}
            if times and (when.hour, when.minute) not in times:
                # allow 12-hour forms like "5 pm" only via the explicit HH:MM check
                return "value not in quote: time"
        return None
    if candidate.field is FieldKind.FEE:
        v = normalize(candidate.value)
        nums = [number_readings(n) for n in _NUMBER.findall(v)]
        if not nums:
            return None
        if all(r == {0.0} for r in nums):
            return None if re.search(r"\bfree\b|\bno (?:entry )?fee\b|(?<!\d)0(?:[.,]0+)?(?!\d)", q) \
                else "value not in quote: amount"
        qnums = set().union(set(), *(number_readings(n) for n in _NUMBER.findall(q)))
        # thousands grouped with a space, as many languages write them: "36 000" is 36000
        qnums |= {float(m.group(0).replace(" ", "")) for m in _SPACE_GROUPED.finditer(q)}
        # "1.234" or "1,234" may be read either way here; which reading the source means
        # is decided by desk.regional from the source's own conventions
        return None if all(r & qnums for r in nums) else "value not in quote: amount"
    return None


_NO_YEAR = re.compile(r"^--(\d\d)-(\d\d)")

_MON = r"(jan(?:uary|\.)?|feb(?:ruary|\.)?|mar(?:ch|\.)?|apr(?:il|\.)?|may|june?|july?|aug(?:ust|\.)?" \
       r"|sep(?:t(?:ember)?|\.)?|oct(?:ober|\.)?|nov(?:ember|\.)?|dec(?:ember|\.)?)"
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
_DM = rf"(?:{_DAY}\s+(?:of\s+)?{_MON}|{_MON}\s+{_DAY})"
_RANGE = re.compile(rf"(?<![\w]){_DM}\s*(?:-|\u2013|\u2014|to|until|through)\s*{_DM},?\s+((?:19|20)\d\d)(?!\d)")


def _month_no(name: str) -> int:
    return next(i + 1 for i, m in enumerate(_MONTHS) if name.rstrip(".").startswith(m[:3]))


def year_from_range(candidate: Candidate) -> Candidate:
    """A range like "13th May – 5th August 2027" writes the year once, at its end; it
    holds for the start too. When the value is ``--MM-DD`` and the quote has such a
    range whose start is that day, the year is taken from the end of the range (the
    year before when the start month comes after the end month: "12 Nov – 4 Feb 2027").
    Code only, from the quote; anything else is returned unchanged."""
    if candidate.field is not FieldKind.DEADLINE or not candidate.value:
        return candidate
    m = _NO_YEAR.match(candidate.value.strip())
    if not m or len(candidate.value.strip()) != 7:
        return candidate
    month, day = int(m.group(1)), int(m.group(2))
    for r in _RANGE.finditer(normalize(candidate.quote)):
        g = r.groups()
        d1, m1 = (int(g[0]), g[1]) if g[0] else (int(g[3]), g[2])
        m2 = g[5] if g[4] else g[6]
        year = int(g[8])
        if (_month_no(m1), d1) != (month, day):
            continue
        if _month_no(m1) > _month_no(m2):
            year -= 1
        try:
            value = date(year, month, day).isoformat()
        except ValueError:
            return candidate
        return replace(candidate, value=value)
    return candidate


def year_problem(candidate: Candidate, source: Source) -> str | None:
    """A deadline without a year is not a deadline we can date.

    ``--MM-DD`` (the model found no year anywhere) is unverified. A full date
    whose quote has no year is accepted only when that year is written
    somewhere in the same source, so the year cannot come from the model's
    own guess or from today's date.
    """
    if candidate.field is not FieldKind.DEADLINE or candidate.value is None:
        return None
    if _NO_YEAR.match(candidate.value.strip()):
        return "year not stated in source"
    when, err = parse_deadline(candidate.value)
    if err or when is None:
        return None
    if _YEAR.search(normalize(candidate.quote)):
        return None
    if str(when.year) not in normalize(source.text) and \
            not re.search(rf"(?<!\d){when.year}\d{{4}}", source.text):
        return "year not stated in source"
    return None
