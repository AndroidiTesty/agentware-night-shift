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
