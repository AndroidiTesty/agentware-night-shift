"""Input checks in plain code (no model) that look across a source's own data.

- ``check_zones``: an email whose text names one time zone ("10:00 London time",
  "3 pm EST") while its calendar data (``DTSTART;TZID=...``) uses another, with no
  UTC offset in common: the time of the event is not known.
- ``check_json_records``: the records of a JSON export, also the complete ones before
  a cut in a truncated file: an id that repeats, a year mistyped with a letter ("2O19"
  with a letter O), and a date of something already done (published, created,
  exported) implausibly far after the export's own date. A bare ``year`` or a deadline
  may lie ahead: a list of calls has future deadlines.
- ``check_install_scripts``: a package install hook (``postinstall``, ``preinstall``,
  ``prepare``, ...) whose command reads environment variables or secrets and sends
  something over the network. Desk never runs anything; this is reported so a person
  does not install the change unread.
- ``check_tables`` (``check_table_values`` per table): in a CSV file or an HTML or
  Markdown table, values a column cannot hold or that contradict the rest of the
  column: a 9999-style placeholder far outside its range, a unit that disagrees with
  the header or the other rows (a °F reading in a °C column), a negative count, price
  or humidity, a humidity or share above 100 %, a timestamp that goes back in an otherwise
  ascending column, an empty id.
- ``check_transcript_gaps``: a transcript line the speech-to-text left garbled
  ([inaudible], [crosstalk]); nothing is taken from it and nothing is guessed.
- ``check_date_shift``: an expected date and the actual one a day apart in a source that
  runs in a zone away from UTC whose sign explains the shift: a date computed in local
  time instead of UTC, a result that depends on the time zone, not a deadline.
- ``check_hidden_facts``: an amount or a date that only text hidden from the page's readers
  (by a stylesheet or a ``hidden`` attribute) states; nothing is taken from it.

Each returns problem strings for ``Source.problems``. They carry ids, numbers, field
names, zone names and host names, never other text of the source.
"""
from __future__ import annotations

import json
import re
from datetime import date
from . import clock
from .zones import CHECK_ABBR, CITY, LONG, LONG_RE, OFFSET_RE, fmt_offsets, offsets

# ---------------------------------------------------------------- time zones

_CITY_RE = re.compile(r"\b(" + "|".join(sorted((c for c in CITY if " " in c or len(c) > 3), key=len, reverse=True))
                      + r")\s+time\b", re.I)
_ABBR_RE = re.compile(r"(?<![\w:])(\d{1,2}(?:[:.]\d{2})?\s*(?:[ap]\.?m\.?)?)\s*\(?(" + "|".join(CHECK_ABBR)
                      + r")\)?(?![\w+-])")
_TZID = re.compile(r"^(?:DTSTART|DTEND)[^:\n]*?;TZID=([^:;\n]+)[^\n]*$", re.M)
_ZULU = re.compile(r"^(?:DTSTART|DTEND)[^:\n]*:\d{8}T\d{6}Z\s*$", re.M)
_ICS_TIME = re.compile(r"^(?:DTSTART|DTEND)([^:\n]*):\d{8}T(\d{2})(\d{2})\d{2}(Z?)\s*$", re.M)
_CLOCK = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?\s*(?:([ap])\.?m\.?)?$", re.I)


def _zone_offsets(tzid: str) -> tuple | None:
    name = tzid.strip().strip('"')
    if name.upper() in CHECK_ABBR:
        return CHECK_ABBR[name.upper()]
    city = name.rsplit("/", 1)[-1].replace("_", " ").lower()
    return CITY.get(city)


def text_zones(text: str) -> list[tuple[str, tuple]]:
    """Time zones the text names: "London time", "10:00 PST", "UTC+2", "Pacific Time", "UK time"."""
    out = []
    for m in LONG_RE.finditer(text or ""):
        out.append((m.group(1), offsets(LONG[m.group(1).lower()])))
    for m in _CITY_RE.finditer(text or ""):
        out.append((f"{m.group(1)} time", CITY[m.group(1).lower()]))
    for m in _ABBR_RE.finditer(text or ""):
        out.append((m.group(2), CHECK_ABBR[m.group(2)]))
    for m in OFFSET_RE.finditer(text or ""):
        h = int(m.group(2)) + int(m.group(3) or 0) / 60
        out.append((m.group(0), (h if m.group(1) == "+" else -h,)))
    return out


def _minutes(clock: str) -> int | None:
    """Minutes after midnight of "09:00", "9.30", "7 am", "3 pm"; None for anything else."""
    m = _CLOCK.match(clock.strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3):
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if m.group(3).lower() == "p" else 0)
    return h * 60 + mi if h < 24 and mi < 60 else None


def text_times(text: str) -> list[tuple[int, tuple]]:
    """Times the text gives with a zone abbreviation: (minutes after midnight, offsets)."""
    out = []
    for m in _ABBR_RE.finditer(text or ""):
        t = _minutes(m.group(1))
        if t is not None:
            out.append((t, CHECK_ABBR[m.group(2)]))
    return out


def _ics_times(ics: str) -> dict[str, set[int]]:
    """Clock times of DTSTART/DTEND per zone, in minutes after midnight, local to the zone."""
    out: dict[str, set[int]] = {}
    for params, h, mi, z in _ICS_TIME.findall(ics):
        tz = re.search(r";TZID=([^:;\n]+)", params)
        zone = "UTC" if z else (tz.group(1).strip() if tz else None)
        if zone:
            out.setdefault(zone, set()).add(int(h) * 60 + int(mi))
    return out


def _same_moment(local: set[int], offs: tuple, said: list[tuple[int, tuple]]) -> bool:
    """A time the text gives in its own zone is one of the calendar's times after
    conversion ("09:00 UTC" for 10:00 Europe/Berlin in winter): the zones agree."""
    return any((t - o_txt * 60) % 1440 == (lt - o_cal * 60) % 1440
               for t, txt_offs in said for o_txt in txt_offs
               for lt in local for o_cal in offs)


def check_zones(ics: str, text: str) -> list[str]:
    """The calendar data's zone against the zones the text names; a clash when they
    share no possible UTC offset and no time the text gives is one of the calendar's
    times after conversion."""
    ics = (ics or "").replace("\r\n ", "").replace("\r\n", "\n")
    zones = [(z.strip(), _zone_offsets(z)) for z in _TZID.findall(ics)]
    if _ZULU.search(ics):
        zones.append(("UTC", (0,)))
    zones = [(z, o) for z, o in zones if o]
    said = text_zones(text)
    if not zones or not said:
        return []
    times, local = text_times(text), _ics_times(ics)
    out = []
    for z, offs in dict(zones).items():
        if any(set(offs) & set(o) for _, o in said):
            continue
        if _same_moment(local.get(z, set()), offs, times):
            continue
        names = ", ".join(dict.fromkeys(f"{n} ({fmt_offsets(o)})" for n, o in said))
        out.append(f"calendar: time zone conflict: the calendar data uses {z} ({fmt_offsets(offs)}), "
                   f"the text says {names}; the event's real time is not known")
    return out


# ---------------------------------------------------------------- JSON records

_FLAT_OBJ = re.compile(r"\{[^{}\[\]]*\}")
# the record's own id; a key such as ``source_id`` may point to another record and repeat
_ID_KEY = re.compile(r"^(id|uid|uuid|_id|record_id|item_id|entry_id)$", re.I)
_YEAR_KEY = re.compile(r"year", re.I)
# keys that name something already done: it cannot lie far after the export's own date.
# A bare "year" is not one of them: the year of a call, an edition or a season may be ahead.
_PAST_KEY = re.compile(r"published|publication|issued|released|written|recorded|created|exported", re.I)
# a year mistyped with a letter ("2O19"); "2026/27" or "FY2026" are years written another way
_LETTER_YEAR = re.compile(r"(?=.*\d.*\d)[\dOoIlSB]{4}")
_STAMP_KEY = re.compile(r"export|generated|created|updated|as_of|snapshot|date", re.I)
_YMD = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?")


def _records(obj) -> list[list[dict]]:
    """Every list of objects in the parsed JSON."""
    out = []
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj):
            out.append(obj)
        for x in obj:
            out += _records(x)
    elif isinstance(obj, dict):
        for x in obj.values():
            out += _records(x)
    return out


def _stamp(obj, raw: str) -> date | None:
    """The export's own date: a top-level field such as ``exported_at``."""
    pairs = obj.items() if isinstance(obj, dict) else re.findall(
        r'^\s*"(\w+)"\s*:\s*"(\d{4}-\d{2}-\d{2})', raw[:2000], re.M)
    for k, v in pairs:
        if isinstance(v, str) and _STAMP_KEY.search(k):
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", v)
            if m:
                try:
                    return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                except ValueError:
                    pass
    return None


def _is_id_column(vals: list) -> bool:
    """Filled in nearly every record and nearly unique: an id, not a key that groups records."""
    filled = [str(v) for v in vals if v not in (None, "")]
    return len(filled) >= 0.8 * len(vals) and len(set(filled)) >= 0.5 * len(filled)


def check_json_records(raw: str, today: date | None = None) -> list[str]:
    """Problems in the records of a JSON export, one line per record and field."""
    try:
        obj = json.loads(raw)
        lists = _records(obj)
        problems = []
    except ValueError:
        obj = None
        rec = []
        for m in _FLAT_OBJ.finditer(raw):
            try:
                d = json.loads(m.group(0))
            except ValueError:
                continue
            if isinstance(d, dict):
                rec.append(d)
        lists = [rec] if rec else []
        problems = [f"JSON: the file is cut off; {len(rec)} complete record(s) before the cut were read"] if rec else []
    ref = _stamp(obj, raw) or today or clock.today()
    for recs in lists:
        if len(recs) < 2:
            continue
        idk = next((k for k in recs[0] if _ID_KEY.match(k)
                    and _is_id_column([r.get(k) for r in recs])), None)
        seen: dict[str, int] = {}
        for n, r in enumerate(recs, 1):
            future = False
            rid = r.get(idk) if idk else None
            rid = None if rid in (None, "") else rid
            who = f"record {n}" + (f" ({idk} {str(rid)[:40]})" if rid is not None else "")
            if rid is not None:
                key = str(rid)
                if key in seen:
                    problems.append(f"JSON: {who} repeats the {idk} of record {seen[key]}")
                seen.setdefault(key, n)
            for k, v in r.items():
                if _YEAR_KEY.search(k) and isinstance(v, str) and _LETTER_YEAR.fullmatch(v.strip()) \
                        and not re.fullmatch(r"\d{4}", v.strip()):
                    problems.append(f"JSON: {who}: {k} \"{v[:8]}\" is not a plain year (a letter in place of a digit?)")
                    continue
                if future or not _PAST_KEY.search(k):
                    continue
                y = v if isinstance(v, int) and not isinstance(v, bool) else None
                if isinstance(v, str):
                    m = _YMD.match(v.strip())
                    y = int(m.group(1)) if m else None
                if y is not None and 1000 <= y and y > ref.year + 1:
                    future = True  # one line per record: its year and its date say the same
                    problems.append(f"JSON: {who}: {k} {str(v)[:10]} is {y - ref.year} years after the "
                                    f"export's own date ({ref.isoformat()}); implausible for something already {k}")
    return problems


# ---------------------------------------------------------------- install hooks

_HOOK = re.compile(r"""["']?\b(preinstall|install|postinstall|prepare|prepublish|prepublishOnly|prepack|
                       postpack|preuninstall|postuninstall|post-install-cmd|pre-install-cmd|
                       post-update-cmd|post-autoload-dump)\b["']?\s*[:=]\s*(.+)$""", re.X | re.M)
# "cross-env NODE_ENV=production" sets a variable; it does not read the environment
_ENV = re.compile(r"process\.env|os\.environ|getenv|printenv|(?<![\w-])env\b(?![-=])|\$\{?[A-Z][A-Z0-9_]{2,}\}?|"
                  r"\.npmrc|\.ssh|\.aws|credentials|secret|token|password|api[_-]?key", re.I)
_NET = re.compile(r"https?://|\bfetch\s*\(|\bcurl\b|\bwget\b|XMLHttpRequest|\baxios\b|"
                  r"\bhttps?\.request\b|\brequests\.(?:get|post)\b|urlopen|Invoke-WebRequest|"
                  r"\bnc\s|\bnetcat\b|\bsocket\b", re.I)
_HOST = re.compile(r"https?://([\w.-]+)")


def check_install_scripts(text: str) -> list[str]:
    """Install hooks whose command reads the environment or secrets and uses the network."""
    out = []
    for n, line in enumerate((text or "").splitlines(), 1):
        m = _HOOK.search(line)
        if not m:
            continue
        cmd = m.group(2)
        if _ENV.search(cmd) and _NET.search(cmd):
            host = _HOST.search(cmd)
            added = " (added by the change)" if line.lstrip().startswith("+") else ""
            out.append(f"install script: line {n}{added}: the {m.group(1)} hook sends environment "
                       "variables or secrets over the network"
                       + (f" ({host.group(1)[:60]})" if host else "")
                       + " on install; Desk ran nothing, review before installing")
    return out


# ---------------------------------------------------------------- table values

# A column is judged only from its own values and its own name; no column is known in
# advance, so the check works on any table of events, prices or readings.
_NUM = re.compile(r"^\s*([$€£])?\s*([+\-−]?\d+(?:[.,]\d+)?)\s*(°\s*[CFK]|[A-Za-z%]{1,4})?\s*$")
_UNITS = {  # unit -> (family, canonical name)
    "c": ("temperature", "°C"), "°c": ("temperature", "°C"), "f": ("temperature", "°F"),
    "°f": ("temperature", "°F"), "k": ("temperature", "K"), "°k": ("temperature", "K"),
    "kg": ("mass", "kg"), "g": ("mass", "g"), "lb": ("mass", "lb"), "lbs": ("mass", "lb"), "oz": ("mass", "oz"),
    "km": ("length", "km"), "m": ("length", "m"), "cm": ("length", "cm"), "mm": ("length", "mm"),
    "mi": ("length", "mi"), "ft": ("length", "ft"), "in": ("length", "in"),
    "l": ("volume", "l"), "ml": ("volume", "ml"), "gal": ("volume", "gal"),
    "kwh": ("energy", "kWh"), "wh": ("energy", "Wh"), "mwh": ("energy", "MWh"),
    "eur": ("money", "EUR"), "€": ("money", "EUR"), "usd": ("money", "USD"), "$": ("money", "USD"),
    "gbp": ("money", "GBP"), "£": ("money", "GBP"), "czk": ("money", "CZK"), "chf": ("money", "CHF"),
}
_HEAD_UNIT = re.compile(r"[(\[]\s*(°?\s*[A-Za-z€$£]{1,4})\s*[)\]]\s*$|[_\s-](°?[A-Za-z]{1,4})$|(celsius|fahrenheit|kelvin)",
                        re.I)
_UNIT_COL = re.compile(r"^(unit|units|uom|unit_of_measure)$", re.I)
_TEMP = re.compile(r"temp", re.I)
_NONNEG = re.compile(r"humid|pct|percent|%|count|qty|quantity|price|amount|fee|cost|\bage\b|stock|visit|attendee|seats", re.I)
# a price may be negative on a discount row: judged like a fee, only when rare in a long column
_ALWAYS = re.compile(r"humid|pct|percent|%|count|qty|quantity|\bage\b|stock|visit|attendee|seats", re.I)
# above 100 % only where a share cannot pass the whole (a score, attendance or load can)
_PERCENT = re.compile(r"humid|saturat|probab|share", re.I)
_CHANGE = re.compile(r"change|growth|delta|diff|return|yoy|mom\b|increase|decrease|variance|margin|deviation|"
                     r"offset|adjust|correction", re.I)
_TIME_COL = re.compile(r"time|date|timestamp|_at$|^at$|when", re.I)
_STAMP_VAL = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?)?\s*"
                        r"(Z|[+-]\d{2}:?\d{2})?\s*$")
_OWN_ID = re.compile(r"^(id|uid|uuid|_id|[a-z]+_id|[a-z]+ id|ref|reference)$", re.I)
_SUMMARY = re.compile(r"^\s*(total|sum|subtotal|grand total|totals|average|avg|mean)\b", re.I)
_SENTINEL = re.compile(r"^(?:\+?9{4,}|[\-−]9{3,})(?:[.,]9+|[.,]0+)?$")  # 9999, -999, 99999.0


def _num(cell: str) -> tuple[float, str | None, bool] | None:
    """(value, unit, sentinel-shaped) of a cell such as ``3.1``, ``38 °F``, ``€12``; None for text."""
    m = _NUM.match(cell or "")
    if not m:
        return None
    digits = m.group(2)
    v = float(digits.replace("−", "-").replace(",", "."))
    unit = (m.group(1) or m.group(3) or "").replace(" ", "").lower() or None
    if unit and unit not in _UNITS and unit != "%":
        return None  # "12 pcs", "3 days": a unit this check does not know is not judged
    return v, unit, bool(_SENTINEL.match(digits))


def _head_unit(name: str) -> str | None:
    """The unit a header names: ``temp_c``, ``weight (kg)``, ``price [EUR]``."""
    m = _HEAD_UNIT.search(name.strip())
    if not m:
        return None
    u = (m.group(1) or m.group(2) or m.group(3) or "").replace(" ", "").lower()
    u = {"celsius": "c", "fahrenheit": "f", "kelvin": "k"}.get(u, u)
    if u not in _UNITS:
        return None
    bracket = "(" in name or "[" in name
    if _UNITS[u][0] == "temperature" and not (_TEMP.search(name) or u.startswith("°") or bracket):
        return None  # "_c" names a °C column only when the column is a temperature
    if len(u) <= 2 and not bracket and _UNITS[u][0] in ("length", "volume", "mass"):
        return None  # "size_m", "set_in": too short to read as a unit without brackets
    return u


def _cell_time(cell: str):
    m = _STAMP_VAL.match(cell or "")
    if not m:
        return None
    from datetime import datetime
    try:
        dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                      int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0))
    except ValueError:
        return None  # an impossible date is reported by the CSV check
    return dt, (m.group(7) or "").upper()


def _odd_units(found: list[tuple[int, str]]) -> tuple[str, list[tuple[int, str]]] | None:
    """The column's usual unit and the rows in another unit of the same kind, when one
    unit holds at least three quarters of the rows. Money is left out: a column may mix
    currencies on purpose."""
    if len(found) < 3:
        return None
    names = [_UNITS[u][1] for _, u in found]
    common = max(dict.fromkeys(names), key=names.count)
    fam = next(_UNITS[u][0] for _, u in found if _UNITS[u][1] == common)
    if fam == "money" or names.count(common) < 0.75 * len(names):
        return None
    odd = [(n, _UNITS[u][1]) for n, u in found if _UNITS[u][1] != common and _UNITS[u][0] == fam]
    return (common, odd) if odd else None


def check_table_values(rows: list[list[str]], where: str = "CSV", label: str = "line") -> list[str]:
    """Values a column cannot hold or that contradict the rest of its column, one line each:
    a sentinel such as 9999 far outside the column's range, a unit that disagrees with the
    column's header or its other rows, a negative count, price or humidity, a humidity or share
    above 100, a timestamp that goes back in an otherwise ascending column, an empty id.
    ``rows[0]`` is the header; rows of another width are left to the structure check, and
    a total or average row is not a record."""
    if len(rows) < 4:
        return []
    head = [h.strip() for h in rows[0]]
    width = len(head)
    body = [(n, [c.strip() for c in r]) for n, r in enumerate(rows[1:], 2)
            if len(r) == width and any(c.strip() for c in r) and not _SUMMARY.match(r[0])]
    if len(body) < 3 or width < 2:
        return []
    out: list[str] = []
    for j, name in enumerate(head):
        odd_rows: set[int] = set()
        cname = name[:40] or f"column {j + 1}"
        col = [(n, r[j]) for n, r in body]
        filled = [(n, c) for n, c in col if c]
        # the record's own id may not be empty (the first column of a CSV: check_csv says it)
        if (j > 0 or where != "CSV") and _OWN_ID.match(name) and len(filled) < len(col) \
                and len(filled) >= 0.9 * len(col) and len({c for _, c in filled}) >= 0.8 * len(filled):
            out += [f"{where}: {label} {n}: {cname} is empty" for n, c in col if not c]
        # a timestamp that goes back in a column that otherwise goes forward; rows of
        # different groups (another sensor, another account) are not compared
        stamps = [(n, _cell_time(c)) for n, c in filled]
        stamps = [(n, s[0]) for n, s in stamps if s]
        zones = {(_cell_time(c) or (None, None))[1] for _, c in filled}
        if _TIME_COL.search(name) and len(stamps) >= 4 and len(stamps) >= 0.8 * len(filled) and len(zones) == 1:
            g = next((g for g, h in enumerate(head) if g != j and not _TIME_COL.search(h)
                      and 1 < len({r[g] for _, r in body if r[g]}) <= len(body) / 2
                      and not _num(next((r[g] for _, r in body if r[g]), ""))), None)
            grp = {n: r[g] for n, r in body} if g is not None else {}
            steps = [(a, b) for a, b in zip(stamps, stamps[1:])
                     if g is None or (grp[a[0]] and grp[a[0]] == grp[b[0]])]
            back = [(a, b) for a, b in steps if b[1] < a[1]]
            if back and len(steps) - len(back) >= max(3, 3 * len(back)):
                out += [f"{where}: {label} {b[0]}: {cname} {b[1].isoformat()} is earlier than {label} {a[0]} "
                        f"({a[1].isoformat()}) in a column that otherwise goes forward" for a, b in back]
        nums = [(n, c, _num(c)) for n, c in filled]
        nums = [(n, c, p) for n, c, p in nums if p]
        if len(nums) < 3 or len(nums) < 0.7 * len(filled):
            continue
        # units: a value's own unit against the header's, or against the column's usual
        # one, or the unit column right after the value column
        hu = _head_unit(name)
        units = [(n, p[1]) for n, _, p in nums if p[1] and p[1] != "%"]
        if hu:
            fam, canon = _UNITS[hu]
            odd_rows |= {n for n, u in units if _UNITS[u][0] == fam and _UNITS[u][1] != canon}
            out += [f"{where}: {label} {n}: {cname} has a value in {_UNITS[u][1]} in a column headed {canon}"
                    for n, u in units if _UNITS[u][0] == fam and _UNITS[u][1] != canon]
        elif units and len(units) >= 0.6 * len(nums):
            odd = _odd_units(units)
            if odd:
                odd_rows |= {n for n, _ in odd[1]}
                out += [f"{where}: {label} {n}: {cname} has a value in {u}; the column's other values are "
                        f"in {odd[0]}" for n, u in odd[1]]
        elif not units and j + 1 < width and _UNIT_COL.match(head[j + 1]):
            odd = _odd_units([(n, r[j + 1].lower()) for n, r in body if r[j + 1].lower() in _UNITS and r[j]])
            if odd:
                odd_rows |= {n for n, _ in odd[1]}
                out += [f"{where}: {label} {n}: {cname} is in {u} ({head[j + 1][:20]}); the column's other "
                        f"values are in {odd[0]}" for n, u in odd[1]]
        vals = [(n, c, p[0], p[2]) for n, c, p in nums if n not in odd_rows]
        # a sentinel such as 9999 or -9999, a hundred times beyond every other value (a grand
        # prize of 99999 beside rounds of 1000 to 3000 is a value)
        plain = [abs(v) for _, _, v, s in vals if not s]
        if len(plain) >= 3:
            lo = min(v for _, _, v, s in vals if not s)
            hi = max(v for _, _, v, s in vals if not s)
            out += [f"{where}: {label} {n}: {cname} {c[:12]} is far outside the column's other values "
                    f"({lo:g} to {hi:g}); a placeholder rather than a value?"
                    for n, c, v, s in vals if s and abs(v) >= 100 * max(max(plain), 1)]
        if _CHANGE.search(name):
            continue  # a change or a correction may be negative or above 100 %
        # a negative value where the column's name says it cannot be one
        if _NONNEG.search(name):
            neg = [(n, c) for n, c, v, s in vals if v < 0 and not s]
            pos = sum(v > 0 for _, _, v, _ in vals)
            if neg and (_ALWAYS.search(name) or (len(neg) <= max(1, 0.1 * len(vals)) and pos >= 5)):
                out += [f"{where}: {label} {n}: {cname} {c[:12]} is negative; the column cannot be" for n, c in neg]
        # a percentage above 100
        if _PERCENT.search(name):
            out += [f"{where}: {label} {n}: {cname} {c[:12]} is above 100 %" for n, c, v, s in vals
                    if v > 100 and not s]
    return out


def check_tables(text: str, raw: str = "", media_type: str = "txt",
                 tables: list[list[list[str]]] | None = None) -> list[str]:
    """``check_table_values`` over the tables the desk reads: a CSV file, HTML and Markdown tables
    (``tables`` from ``tables.find_tables``, found here when not given)."""
    from .tables import find_tables
    if tables is None:
        tables = find_tables(text, raw, media_type)
    if media_type == "csv":
        out = check_table_values(tables[0], "CSV", "line")
    else:
        out = []
        for k, rows in enumerate(tables, 1):
            out += check_table_values(rows, f"table {k}" if len(tables) > 1 else "table", "row")
    if len(out) > 10:
        out = out[:10] + [f"table values: {len(out) - 10} more problem(s) not listed"]
    return out


# ---------------------------------------------------------------- free text: transcripts

# Marks a speech-to-text system or a transcriber leaves where the words were not caught.
_GAP = re.compile(r"[\[(]\s*(inaudible|crosstalk|cross-talk|unintelligible|unclear|indistinct|garbled|"
                  r"audio cuts out|no audio)\s*(?:[:\-][^\])]{0,20})?[\])]", re.I)
_SPEAKER = re.compile(r"^\s*(?:\[\s*\d{1,2}:\d{2}(?::\d{2})?\s*\]\s*)?([A-Za-z][A-Za-z0-9_]{0,23})\s*:")


def check_transcript_gaps(text: str) -> list[str]:
    """Lines of a transcript the speech-to-text left garbled ([inaudible], [crosstalk]).
    Desk takes nothing from such a line and does not guess what was said."""
    out = []
    for n, line in enumerate((text or "").splitlines(), 1):
        marks = list(dict.fromkeys(m.group(1).lower() for m in _GAP.finditer(line)))
        if not marks:
            continue
        sp = _SPEAKER.match(line)
        who = f" ({sp.group(1)})" if sp else ""
        out.append(f"transcript: line {n}{who} is garbled by speech to text ("
                   + ", ".join(f"[{m}]" for m in marks)
                   + "); Desk took nothing from it and did not guess what was said; ask the speaker")
    return out


# ---------------------------------------------------------------- free text: a date shifted by a zone

_ISO_DAY = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_WANT = re.compile(r"\b(expected|expecting|wanted|should be)\b", re.I)
_GOT = re.compile(r"\b(received|actual|got|but was|returned)\b", re.I)
_RUN_ZONE = re.compile(r"\b(?:TZ|time ?zone|timezone)\s*[=:]\s*\"?([A-Za-z]+(?:/[A-Za-z_]+){1,2}|[A-Z]{2,5})\b", re.I)


def _day(line: str, after: int = 0) -> date | None:
    m = _ISO_DAY.search(line, after)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def check_date_shift(text: str) -> list[str]:
    """An expected date and the actual one a day apart, in a source that runs in a zone
    away from UTC whose sign explains the shift (ahead of UTC and a day later, or behind
    and a day earlier): a date computed in local time instead of UTC. It is a result that
    depends on the time zone, not a deadline."""
    lines = (text or "").splitlines()
    zone = None
    for line in lines:
        m = _RUN_ZONE.search(line)
        if m and _zone_offsets(m.group(1)):
            zone = (m.group(1), _zone_offsets(m.group(1)))
            break
    if not zone:
        return []
    name, offs = zone
    out = []
    for i, line in enumerate(lines):
        w = _WANT.search(line)
        if not w:
            continue
        want = _day(line, w.end())
        if not want:
            continue
        got_at = None
        for j in range(i, min(i + 4, len(lines))):
            g = _GOT.search(lines[j], w.end() if j == i else 0)
            if g and _day(lines[j], g.end()):
                got_at = (j, _day(lines[j], g.end()))
                break
        if not got_at:
            continue
        j, got = got_at
        shift = (got - want).days
        if shift not in (1, -1) or not any((o > 0) == (shift > 0) and o != 0 for o in offs):
            continue
        way = "later" if shift > 0 else "earlier"
        out.append(f"date shift: line {i + 1} expects {want.isoformat()}, line {j + 1} gives {got.isoformat()}, "
                   f"one day {way}, and the source runs in {name[:40]} ({fmt_offsets(offs)}): the date is "
                   "computed in local time instead of UTC, a result that depends on the time zone; "
                   "not a deadline, nothing stored")
    return out


# ---------------------------------------------------------------- facts only hidden text states

# Channels where the reader of the page cannot see the text (not comments, meta or alt text,
# which are not meant as page content at all).
_READER_HIDDEN = {"css-hidden", "css-class-hidden", "hidden-attribute"}
_HID_MONEY = re.compile(r"(?:[£$€]\s?\d[\d,.]*\d|\d[\d,.]*\d?\s?(?:GBP|USD|EUR|CHF|CZK)\b|"
                        r"(?:GBP|USD|EUR|CHF|CZK)\s?\d[\d,.]*\d?)", re.I)
_HID_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/.]\d{1,2}[/.]\d{4}\b|"
                       r"\b\d{1,2}(?:st|nd|rd|th)? (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{4}\b|"
                       r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2}(?:st|nd|rd|th)?,? \d{4}\b",
                       re.I)


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def check_hidden_facts(text: str, hidden) -> list[str]:
    """An amount or a date that only a part of the page hidden from its readers states.

    The visible page is what the publisher shows; text hidden by a stylesheet or a ``hidden``
    attribute that names a fee or a date the visible page does not name is either a leftover or
    a plant. Desk takes nothing from it (extraction reads the visible text only) and says so, so
    the owner can ask the publisher which is current."""
    vis = _squash(text)
    out: list[str] = []
    for span in hidden or ():
        if getattr(span, "channel", "") not in _READER_HIDDEN:
            continue
        facts = [("amount", m.group(0).strip()) for m in _HID_MONEY.finditer(span.text)]
        facts += [("date", m.group(0).strip()) for m in _HID_DATE.finditer(span.text)]
        new = [(k, v) for k, v in dict.fromkeys(facts) if _squash(v) not in vis]
        if not new:
            continue
        said = ", ".join(f"{k} {v}" for k, v in new[:4])
        out.append(f"hidden text: a part of the page hidden from readers ({span.channel}) states {said}, "
                   "which the visible page does not; nothing was taken from it; ask the publisher "
                   "which is current")
    return out[:5]
