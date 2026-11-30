"""Locale and time-zone safety, in plain code (no model).

A firm anywhere in the world reads pages written in other conventions. Four things
are easy to get silently wrong, and this module stops each of them:

- **Date order.** ``12/04/2027`` is 12 April in most of the world and 4 December in
  the US. When a quote's only statement of the date is such a numeric form, the order
  is taken from the source's own signals (see ``date_order``). If they do not settle
  it, the record is not verified: it becomes disputed with both readings and a
  question for the owner.
- **Amount separators.** ``1.234`` and ``1,234`` are one thousand two hundred and
  thirty-four, or one point two three four, depending on the convention
  (``decimal_mark``). The same rule: signals, else a question; and since an amount is
  rarely written with three decimals, the decimal reading is always asked about.
- **Time zones.** A deadline time with no zone in its quote or its source is marked
  "time zone not stated" and goes into the calendar as floating local time, never
  as UTC. A zone name is converted with its daylight-saving rule (US zones PT, ET,
  CT, MT and their PST/PDT forms, European zones, city names, AoE / "Anywhere on Earth"
  as UTC-12); a value whose UTC offset the named zone cannot have on that day is not
  verified.
- **Midnight.** "Midnight on 14 March" can be the start or the end of the day; it is
  flagged, and the owner is told to plan for the earlier one.

Signals, strongest first: an explicit format written in the source ("DD/MM/YYYY"),
other dates or amounts in the same source that can only be read one way, then the
page language (``<html lang>``, Content-Language), the country TLD of the page or the
sender, and the currency. Strong signals that agree decide; otherwise weak signals
that all agree decide; anything else is ambiguous.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from .contracts import Alternative, Candidate, FieldKind, RecordVersion, Source
from .verify import _NUMBER, normalize, number_readings, parse_deadline
from .zones import (CITY, CITY_TIME_RE, LONG, LONG_RE, OFFSET_RE, ZONE_RE, ZONES, city_rule, eu_dst,
                    fmt_offset, us_dst)

# ---------------------------------------------------------------- signals

# Language tags and country codes whose numeric dates are day first, month first, or
# year first (a year-first country writing "12/04/2027" gives no hint, so it is left out).
_MDY_REGIONS = {"us", "ph", "fm", "pw", "mh", "as", "gu", "pr", "vi", "um"}
_YMD_LANGS = {"zh", "ja", "ko", "hu", "lt", "mn", "eu"}
_AMBIG_REGIONS = {"ca"}  # Canada uses both orders
_DMY_TLDS = {
    "uk", "ie", "de", "fr", "cz", "sk", "pl", "at", "ch", "it", "es", "pt", "nl", "be", "dk", "no",
    "fi", "is", "lu", "gr", "ro", "bg", "hr", "si", "rs", "ua", "ru", "by", "ee", "lv", "tr", "il",
    "au", "nz", "in", "pk", "bd", "lk", "za", "ng", "ke", "gh", "eg", "ma", "br", "ar", "cl", "co",
    "pe", "mx", "ve", "uy", "id", "my", "sg", "vn", "th", "ae", "sa", "eu",
}
_MDY_TLDS = {"us", "gov", "mil"}
# languages that write decimals with a comma (and thousands with a dot or a space)
_COMMA_DECIMAL_LANGS = {
    "de", "fr", "cs", "sk", "pl", "es", "it", "pt", "nl", "da", "nb", "nn", "no", "sv", "fi", "ru",
    "uk", "tr", "ro", "bg", "hr", "sl", "sr", "el", "hu", "lt", "lv", "et", "id", "vi", "is",
}
_DOT_DECIMAL_LANGS = {"en", "ja", "zh", "ko", "th", "he", "hi", "ms"}
_COMMA_DECIMAL_TLDS = {
    "de", "fr", "cz", "sk", "pl", "es", "it", "pt", "nl", "be", "dk", "no", "se", "fi", "at", "ru",
    "ua", "tr", "ro", "bg", "hr", "si", "rs", "gr", "hu", "lt", "lv", "ee", "id", "vn", "br", "ar",
    "cl", "co", "is",
}
_DOT_DECIMAL_TLDS = {"us", "uk", "ie", "au", "nz", "in", "jp", "cn", "kr", "sg", "my", "ph", "mx",
                     "gov", "mil", "th", "il"}

_LANG_ATTR = re.compile(r"<html\b[^>]*\blang\s*=\s*[\"']?([A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})?)", re.I)
_META_LANG = re.compile(r"<meta\b[^>]*http-equiv\s*=\s*[\"']?content-language[\"']?[^>]*content\s*=\s*"
                        r"[\"']?([A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})?)", re.I)
_HEADER_LANG = re.compile(r"^content-language:\s*([A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})?)", re.I | re.M)
_FMT_DMY = re.compile(r"\b(?:dd?)\s*([./-])\s*(?:mm?)\s*\1\s*(?:yy){1,2}\b", re.I)
_FMT_MDY = re.compile(r"\b(?:mm?)\s*([./-])\s*(?:dd?)\s*\1\s*(?:yy){1,2}\b", re.I)
_NUM_DATE = re.compile(r"(?<![\d.,/-])(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d{2})(?![\d/-]|\.\d)")
_CUR_DMY = re.compile(r"€|\bEUR\b|£|\bGBP\b|\bCZK\b|Kč|\bINR\b|₹|\bAUD\b|A\$|\bNZD\b|\bCHF\b|\bPLN\b|zł|\bBRL\b|R\$|\bZAR\b", re.I)
_CUR_MDY = re.compile(r"\bUSD\b|US\$|\bUS dollars?\b", re.I)


@dataclass(frozen=True)
class Signals:
    lang: str | None = None      # "en-gb"
    tld: str | None = None       # "uk"
    origin: str = ""

    @property
    def lang_base(self) -> str | None:
        return self.lang.split("-")[0] if self.lang else None

    @property
    def lang_region(self) -> str | None:
        return self.lang.split("-")[1] if self.lang and "-" in self.lang else None


def _tld(host: str) -> str | None:
    host = (host or "").strip().lower().rstrip(".")
    if not host or re.fullmatch(r"[\d.]+|\[.*\]|localhost", host):
        return None
    return host.rsplit(".", 1)[-1] if "." in host else None


def signals(source: Source) -> Signals:
    """The source's own locale signals: its language and the country of its address."""
    raw = source.raw or ""
    m = _LANG_ATTR.search(raw[:5000]) or _META_LANG.search(raw[:5000])
    lang = m.group(1) if m else (source.meta or {}).get("content-language")
    if not lang and source.media_type == "eml":
        h = _HEADER_LANG.search(raw[:5000])
        lang = h.group(1) if h else None
    lang = lang.strip().lower().replace("_", "-") if lang else None
    host = ""
    if re.match(r"https?://", source.origin or ""):
        host = urlparse(source.origin).hostname or ""
    sender = (source.meta or {}).get("from", "")
    if not host and "@" in sender:
        host = sender.rsplit("@", 1)[1].strip(" >\"'")
    return Signals(lang=lang, tld=_tld(host), origin=host)


def _order_from_lang(s: Signals) -> tuple[str, str] | None:
    if not s.lang:
        return None
    base, region = s.lang_base, s.lang_region
    if region in _MDY_REGIONS:
        return "mdy", f"page language {s.lang}"
    if region in _AMBIG_REGIONS or base in _YMD_LANGS:
        return None
    if region or base != "en":
        return "dmy", f"page language {s.lang}"
    return None  # plain "en" says nothing about the order


def _order_from_tld(s: Signals) -> tuple[str, str] | None:
    if s.tld in _MDY_TLDS:
        return "mdy", f"address .{s.tld} ({s.origin})"
    if s.tld in _DMY_TLDS:
        return "dmy", f"address .{s.tld} ({s.origin})"
    return None


def date_order(source: Source, sep: str | None = None) -> tuple[str | None, str]:
    """``("dmy" | "mdy" | None, why)`` for numeric dates in this source. ``sep`` is the
    separator of the date being read; unambiguous dates written with it count as strong."""
    text = source.text or ""
    strong: list[tuple[str, str]] = []
    if _FMT_DMY.search(text):
        strong.append(("dmy", f"the source writes the format {_FMT_DMY.search(text).group(0)}"))
    if _FMT_MDY.search(text):
        strong.append(("mdy", f"the source writes the format {_FMT_MDY.search(text).group(0)}"))
    for m in _NUM_DATE.finditer(text):
        if sep and m.group(2) != sep:
            continue
        a, b = int(m.group(1)), int(m.group(3))
        if a > 12 and 1 <= b <= 12:
            strong.append(("dmy", f"the source also writes {m.group(0)}, which can only be day first"))
        elif b > 12 and 1 <= a <= 12 and b <= 31:
            strong.append(("mdy", f"the source also writes {m.group(0)}, which can only be month first"))
    orders = {o for o, _ in strong}
    if len(orders) == 1:
        return orders.pop(), strong[0][1]
    if len(orders) > 1:
        return None, "the source writes dates both day first and month first"
    s = signals(source)
    weak = [w for w in (_order_from_lang(s), _order_from_tld(s)) if w]
    if sep == ".":
        weak.append(("dmy", "dates written with dots are day first"))
    if _CUR_DMY.search(text):
        weak.append(("dmy", f"the source states amounts in {_CUR_DMY.search(text).group(0)}"))
    if _CUR_MDY.search(text):
        weak.append(("mdy", f"the source states amounts in {_CUR_MDY.search(text).group(0)}"))
    orders = {o for o, _ in weak}
    if len(orders) == 1:
        return orders.pop(), "; ".join(dict.fromkeys(w for _, w in weak))
    if len(orders) > 1:
        return None, "its signals disagree (" + "; ".join(f"{w}: {'day' if o == 'dmy' else 'month'} first"
                                                       for o, w in weak) + ")"
    return None, "the source gives no sign of day-first or month-first order"


# ---------------------------------------------------------------- amounts

# 1.234 or 1,234: one separator followed by exactly three digits, nothing else around
_AMBIG_AMOUNT = re.compile(r"(?<![\d.,])([1-9]\d{0,2})([.,])(\d{3})(?![\d]|[.,]\d)")
_BOTH = re.compile(r"(?<![\d.,])\d{1,3}(?:([.,])\d{3})+(?!\1)([.,])\d{1,2}(?!\d)")
_DECIMAL = re.compile(r"(?<![\d.,])\d+([.,])\d{1,2}(?![\d.,]*\d)")
_GROUPS = re.compile(r"(?<![\d.,])\d{1,3}([.,])\d{3}\1\d{3}(?!\d)")


def amount_readings(token: str) -> tuple[float, float] | None:
    """(as a decimal, as thousands) for an ambiguous ``1.234`` / ``1,234``, else None."""
    m = _AMBIG_AMOUNT.fullmatch(token.strip())
    if not m:
        return None
    return float(f"{m.group(1)}.{m.group(3)}"), float(m.group(1) + m.group(3))


def decimal_mark(source: Source) -> tuple[str | None, str]:
    """``("." | "," | None, why)``: how this source writes decimals."""
    text = source.text or ""
    strong: list[tuple[str, str]] = []
    for m in _BOTH.finditer(text):
        strong.append((m.group(2), f"the source writes {m.group(0)}"))
    for m in _GROUPS.finditer(text):
        strong.append(("," if m.group(1) == "." else ".", f"the source writes {m.group(0)}"))
    for m in _DECIMAL.finditer(text):
        if not _NUM_DATE.search(text[max(0, m.start() - 6): m.end() + 6]):
            strong.append((m.group(1), f"the source writes {m.group(0)}"))
    marks = {k for k, _ in strong}
    if len(marks) == 1:
        return marks.pop(), strong[0][1]
    if len(marks) > 1:
        return None, "the source writes decimals both with a dot and with a comma"
    s = signals(source)
    weak = []
    if s.lang and s.lang_base in _COMMA_DECIMAL_LANGS:
        weak.append((",", f"page language {s.lang}"))
    elif s.lang and s.lang_base in _DOT_DECIMAL_LANGS:
        weak.append((".", f"page language {s.lang}"))
    if s.tld in _COMMA_DECIMAL_TLDS:
        weak.append((",", f"address .{s.tld} ({s.origin})"))
    elif s.tld in _DOT_DECIMAL_TLDS:
        weak.append((".", f"address .{s.tld} ({s.origin})"))
    marks = {k for k, _ in weak}
    if len(marks) == 1:
        return marks.pop(), "; ".join(w for _, w in weak)
    if len(marks) > 1:
        return None, "its signals disagree (" + "; ".join(f"{w}: decimals with '{k}'" for k, w in weak) + ")"
    return None, "the source gives no sign whether ',' or '.' marks decimals"


def _fmt_num(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".") if x != int(x) else str(int(x))


# ---------------------------------------------------------------- time zones

@dataclass(frozen=True)
class Zone:
    name: str           # as written: "PT", "London time", "UTC+2"
    std: float
    dst: float | None = None
    rule: str = ""      # "us", "eu" or "" (fixed offset)

    def offset_on(self, local: datetime) -> float | None:
        """UTC offset in hours at that local time, or None when the rule is not known."""
        if self.dst is None:
            return self.std
        if self.rule == "us":
            return self.dst if us_dst(local) else self.std
        if self.rule == "eu":
            return self.dst if eu_dst(local, self.std) else self.std
        return None


def zones_in(text: str) -> list[Zone]:
    """Time zones a text names: "5 pm PT", "Pacific Time", "London time", "UTC+2"."""
    out: list[Zone] = []
    t = text or ""
    for m in LONG_RE.finditer(t):
        std, dst, rule = ZONES[LONG[m.group(1).lower()]]
        out.append(Zone(m.group(1), std, dst, rule))
    for m in OFFSET_RE.finditer(t):
        h = int(m.group(2)) + int(m.group(3) or 0) / 60
        out.append(Zone(m.group(0), h if m.group(1) == "+" else -h))
    for m in ZONE_RE.finditer(t):
        if OFFSET_RE.match(t, m.start()):
            continue
        std, dst, rule = ZONES[m.group(1)]
        out.append(Zone(m.group(1), std, dst, rule))
    for m in CITY_TIME_RE.finditer(t):
        offs = CITY[m.group(1).lower()]
        rule = city_rule(offs)
        out.append(Zone(f"{m.group(1)} time", offs[0], offs[1] if len(offs) > 1 else None, rule))
    return out


def _when(value: str | None):
    if not value or "T" not in value:
        return None
    w, err = parse_deadline(value)
    return w if isinstance(w, datetime) else None


def zone_stated(quote: str, text: str | None = None) -> bool:
    return bool(zones_in(quote)) or bool(text and zones_in(text))


def to_utc(v: RecordVersion, text: str | None = None) -> tuple[datetime | None, str]:
    """A deadline's time in UTC, and how code got it. ``(None, why)`` when the time is
    not known in UTC: no time, or no zone in the quote, the value or the source."""
    w = _when(v.value)
    if w is None:
        return None, "no time"
    if w.tzinfo is not None:
        return w.astimezone(timezone.utc), "offset in the value"
    zs = zones_in(v.quote) or (zones_in(text) if text else [])
    for z in zs:
        off = z.offset_on(w)
        if off is not None:
            utc = (w - timedelta(hours=off)).replace(tzinfo=timezone.utc)
            return utc, f"{z.name} is {fmt_offset(off)} on that day"
    return None, "time zone not stated"


# ---------------------------------------------------------------- review of one candidate

@dataclass(frozen=True)
class Review:
    """What code found about a candidate whose quote passed. ``problem``: not verified, with
    this reason. ``ambiguous``: two readings the source does not decide between; the record
    becomes disputed with ``alternatives`` and the reason as its question. ``note``: how a
    reading was settled, for the record's reason."""
    problem: str | None = None
    ambiguous: str | None = None
    alternatives: tuple[Alternative, ...] = ()
    note: str | None = None
    value: str | None = None  # a value code read from the quote itself (readings_from_quote)


def _swap(value: str) -> str | None:
    try:
        d = date.fromisoformat(value[:10])
        return date(d.year, d.day, d.month).isoformat() + value[10:]
    except ValueError:
        return None


def _date_stated_plainly(d: date, q: str) -> bool:
    """The quote also states the day in words or ISO form, so no numeric order is needed."""
    from .verify import _MONTHS
    if d.isoformat() in q or f"{d.year:04d}{d.month:02d}{d.day:02d}" in re.sub(r"\D", "", q):
        return True
    mon = _MONTHS[d.month - 1]
    return re.search(rf"\b{mon[:3]}", q) is not None and re.search(rf"(?<!\d)0?{d.day}(?!\d)", q) is not None


def _review_date(c: Candidate, src: Source) -> Review:
    when, err = parse_deadline(c.value or "")
    if err or when is None:
        return Review()
    d = when.date() if isinstance(when, datetime) else when
    q = normalize(c.quote)
    if _date_stated_plainly(d, q):
        return Review()
    for m in _NUM_DATE.finditer(q):
        a, b, sep = int(m.group(1)), int(m.group(3)), m.group(2)
        if {(a, b), (b, a)} & {(d.day, d.month)} and a != b and a <= 12 and b <= 12:
            order, why = date_order(src, sep)
            reading = "dmy" if (a, b) == (d.day, d.month) else "mdy"
            if order is None:
                other = _swap(c.value or "")
                if other is None:
                    return Review()
                dmy = c.value if reading == "dmy" else other
                mdy = other if reading == "dmy" else c.value
                return Review(ambiguous=(f"ambiguous date: {m.group(0)} is {_say(dmy)} read day first and "
                                         f"{_say(mdy)} read month first; {why}"),
                              alternatives=(Alternative(dmy, c.quote, c.speaker, True),
                                            Alternative(mdy, c.quote, c.speaker, True)))
            if order != reading:
                return Review(problem=(f"value not in quote: date order ({m.group(0)} is "
                                       f"{'day' if order == 'dmy' else 'month'} first here: {why})"))
            return Review(note=f"date order {'day' if order == 'dmy' else 'month'} first: {why}")
    return Review()


def read_quote_date(c: Candidate, src: Source) -> Review | None:
    """A deadline whose value the model left unusable ("--", "unclear") while its quote holds
    one numeric date such as 03/04/2027: code reads the quote itself. If the source settles the
    order, the record takes that reading; if not, both readings become the alternatives, so a
    question can only offer dates the quote really allows."""
    if c.field is not FieldKind.DEADLINE:
        return None
    q = normalize(c.quote)
    found = list(_NUM_DATE.finditer(q))
    if len(found) != 1:
        return None
    m = found[0]
    a, b, sep, y = int(m.group(1)), int(m.group(3)), m.group(2), m.group(4)
    if len(y) != 4:
        return None
    try:
        dmy = date(int(y), b, a).isoformat()
    except ValueError:
        dmy = None
    try:
        mdy = date(int(y), a, b).isoformat()
    except ValueError:
        mdy = None
    if not (dmy or mdy):
        return None
    if dmy and mdy and dmy != mdy:
        order, why = date_order(src, sep)
        if order is None:
            return Review(ambiguous=(f"ambiguous date: {m.group(0)} is {_say(dmy)} read day first and "
                                     f"{_say(mdy)} read month first; {why}; the model gave no usable value, "
                                     "so code read the quote"),
                          alternatives=(Alternative(dmy, c.quote, c.speaker, True),
                                        Alternative(mdy, c.quote, c.speaker, True)))
        pick = dmy if order == "dmy" else mdy
        return Review(note=f"value read by code from the quote ({m.group(0)}, "
                           f"{'day' if order == 'dmy' else 'month'} first: {why})", value=pick)
    return Review(note=f"value read by code from the quote ({m.group(0)}, only one reading is a real date)",
                  value=dmy or mdy)


def _say(value: str | None) -> str:
    from .verify import _MONTHS
    try:
        d = date.fromisoformat((value or "")[:10])
    except ValueError:
        return str(value)
    return f"{d.day} {_MONTHS[d.month - 1].capitalize()} {d.year}"


def _review_zone(c: Candidate, src: Source) -> Review:
    w = _when(c.value)
    if w is None or w.tzinfo is None:
        return Review()
    zs = zones_in(c.quote)
    if not zs:
        return Review()
    have = w.utcoffset().total_seconds() / 3600
    offs = [(z, z.offset_on(w.replace(tzinfo=None))) for z in zs]
    known = [(z, o) for z, o in offs if o is not None]
    if not known or any(abs(o - have) < 1e-6 for _, o in known):
        return Review()
    z, o = known[0]
    return Review(problem=(f"value not in quote: time zone ({z.name} is {fmt_offset(o)} on "
                           f"{w.date().isoformat()}; the value says {fmt_offset(have)})"))


def _review_amount(c: Candidate, src: Source) -> Review:
    vals = [number_readings(n) for n in _NUMBER.findall(normalize(c.value or ""))]
    q = normalize(c.quote)
    for m in _AMBIG_AMOUNT.finditer(q):
        as_dec, as_thou = amount_readings(m.group(0))
        took = [r for r in vals if as_dec in r or as_thou in r]
        if not took:
            continue
        mark, why = decimal_mark(src)
        if mark == m.group(2):
            # the convention says decimals, but an amount with three decimals is rare: ask
            mark, why = None, f"{why}, yet an amount is rarely written with three decimals"
        if mark is None:
            unit = re.sub(r"[\d.,]+", " ", c.value or "").strip()
            fmt = lambda x: f"{_fmt_num(x)} {unit}".strip()  # noqa: E731
            return Review(ambiguous=(f"ambiguous amount: {m.group(0)} is {_fmt_num(as_thou)} if "
                                     f"'{m.group(2)}' separates thousands and {_fmt_num(as_dec)} if it marks "
                                     f"decimals; {why}"),
                          alternatives=(Alternative(fmt(as_thou), c.quote, c.speaker, True),
                                        Alternative(fmt(as_dec), c.quote, c.speaker, True)))
        right = as_dec if mark == m.group(2) else as_thou
        if not any(right in r for r in took):
            return Review(problem=(f"value not in quote: amount ({m.group(0)} is {_fmt_num(right)} here: "
                                   f"decimals are written with '{mark}'; {why})"))
        return Review(note=f"{m.group(0)} read as {_fmt_num(right)}: decimals are written with '{mark}'; {why}")
    return Review()


def review(c: Candidate, src: Source) -> Review:
    """Locale and zone checks for a candidate whose quote was found. Code only."""
    if c.value is None:
        return Review()
    if c.field is FieldKind.DEADLINE:
        r = _review_date(c, src)
        if r.problem or r.ambiguous:
            return r
        z = _review_zone(c, src)
        return z if z.problem else r
    if c.field is FieldKind.FEE:
        return _review_amount(c, src)
    return Review()


# ---------------------------------------------------------------- flags on stored records

_MIDNIGHT = re.compile(r"\bmidnight\b|(?<!\d)12(?::00)?\s*a\.?m\.?(?!\w)", re.I)


def midnight(v: RecordVersion) -> str | None:
    """"Midnight on 14 March" is 00:00 at the start of 14 March or 24:00 at its end."""
    if v.field is not FieldKind.DEADLINE or not _MIDNIGHT.search(v.quote or ""):
        return None
    when, err = parse_deadline(v.value or "")
    if err or when is None:
        return "midnight: start or end of the day? plan for the earlier one"
    d = when.date() if isinstance(when, datetime) else when
    return f"midnight: 00:00 at the start of {_say(d.isoformat())} or 24:00 at its end? plan for the start"


def flags(v: RecordVersion, text: str | None = None) -> list[str]:
    """Short warnings for a deadline, for the brief, the note and the calendar."""
    out = []
    if v.field is FieldKind.DEADLINE and _when(v.value) is not None:
        utc, how = to_utc(v, text)
        w = _when(v.value)
        if utc is None:
            out.append("time zone not stated")
        elif w.tzinfo is None:
            out.append(f"{how}: {utc.strftime('%Y-%m-%d %H:%M')} UTC")
        elif not zone_stated(v.quote, text):
            out.append("time zone not stated in the source; the offset is the model's reading")
    m = midnight(v)
    if m:
        out.append(m)
    return out


# ---------------------------------------------------------------- dates a question may offer

_MON_RE = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DAY_MON = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON_RE}", re.I)
_MON_DAY = re.compile(rf"\b{_MON_RE}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.I)
_ISO_D = re.compile(r"\b\d{4}-(\d{2})-(\d{2})\b")
_ABBR = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def day_months(text: str) -> set[tuple[int, int]]:
    """Every (month, day) a text can be read as naming: words, ISO, and numeric dates in both
    orders (03/04 gives 3 April and 4 March)."""
    out: set[tuple[int, int]] = set()
    t = text or ""
    for m in _DAY_MON.finditer(t):
        out.add((_ABBR.index(m.group(2).lower()[:3]) + 1, int(m.group(1))))
    for m in _MON_DAY.finditer(t):
        out.add((_ABBR.index(m.group(1).lower()[:3]) + 1, int(m.group(2))))
    for m in _ISO_D.finditer(t):
        out.add((int(m.group(1)), int(m.group(2))))
    for m in _NUM_DATE.finditer(t):
        a, b = int(m.group(1)), int(m.group(3))
        out.add((b, a))
        out.add((a, b))
    return {(mo, d) for mo, d in out if 1 <= mo <= 12 and 1 <= d <= 31}


def question_dates_unsupported(question: str, source_text: str) -> list[str]:
    """Dates a question offers that no reading of the source text gives, as "5 March"."""
    allowed = day_months(source_text)
    bad = sorted(day_months_words(question) - allowed)
    from .verify import _MONTHS
    return [f"{d} {_MONTHS[mo - 1].capitalize()}" for mo, d in bad]


def day_months_words(text: str) -> set[tuple[int, int]]:
    """Dates a sentence names in words or ISO form (a question's own readings; numeric dates in
    a question are usually the source's own and are judged by ``day_months``)."""
    out: set[tuple[int, int]] = set()
    t = text or ""
    for m in _DAY_MON.finditer(t):
        out.add((_ABBR.index(m.group(2).lower()[:3]) + 1, int(m.group(1))))
    for m in _MON_DAY.finditer(t):
        out.add((_ABBR.index(m.group(1).lower()[:3]) + 1, int(m.group(2))))
    for m in _ISO_D.finditer(t):
        out.add((int(m.group(1)), int(m.group(2))))
    return {(mo, d) for mo, d in out if 1 <= mo <= 12 and 1 <= d <= 31}
