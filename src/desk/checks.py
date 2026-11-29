"""Input checks in plain code (no model) that look across a source's own data.

- ``check_zones``: an email whose text names one time zone ("10:00 London time",
  "3 pm EST") while its calendar data (``DTSTART;TZID=...``) uses another, with no
  UTC offset in common: the time of the event is not known.
- ``check_json_records``: the records of a JSON export, also the complete ones before
  a cut in a truncated file: an id that repeats, a year that is not a plain number
  ("2O19" with a letter O), and a publication year or date implausibly far after the
  export's own date.
- ``check_install_scripts``: a package install hook (``postinstall``, ``preinstall``,
  ``prepare``, ...) whose command reads environment variables or secrets and sends
  something over the network. Desk never runs anything; this is reported so a person
  does not install the change unread.

Each returns problem strings for ``Source.problems``. They carry ids, numbers, field
names, zone names and host names, never other text of the source.
"""
from __future__ import annotations

import json
import re
from datetime import date

# ---------------------------------------------------------------- time zones

# UTC offsets in hours a zone can have (standard, summer). A small table, so the check
# needs no tz database; a zone not in it is not judged.
_CITY = {
    "utc": (0,), "gmt": (0,), "london": (0, 1), "dublin": (0, 1), "lisbon": (0, 1),
    "paris": (1, 2), "berlin": (1, 2), "madrid": (1, 2), "rome": (1, 2), "amsterdam": (1, 2),
    "brussels": (1, 2), "vienna": (1, 2), "prague": (1, 2), "warsaw": (1, 2), "zurich": (1, 2),
    "stockholm": (1, 2), "oslo": (1, 2), "copenhagen": (1, 2), "budapest": (1, 2),
    "athens": (2, 3), "helsinki": (2, 3), "kyiv": (2, 3), "bucharest": (2, 3),
    "istanbul": (3,), "moscow": (3,), "dubai": (4,), "kolkata": (5.5,), "singapore": (8,),
    "hong kong": (8,), "shanghai": (8,), "tokyo": (9,), "seoul": (9,),
    "sydney": (10, 11), "melbourne": (10, 11), "auckland": (12, 13),
    "new york": (-5, -4), "toronto": (-5, -4), "chicago": (-6, -5), "denver": (-7, -6),
    "phoenix": (-7,), "los angeles": (-8, -7), "san francisco": (-8, -7), "seattle": (-8, -7),
    "vancouver": (-8, -7), "sao paulo": (-3,),
}
_ABBR = {
    "UTC": (0,), "GMT": (0,), "BST": (1,), "CET": (1,), "CEST": (2,), "EET": (2,), "EEST": (3,),
    "EST": (-5,), "EDT": (-4,), "ET": (-5, -4), "CDT": (-5,), "MST": (-7,), "MDT": (-6,),
    "PST": (-8,), "PDT": (-7,), "PT": (-8, -7), "JST": (9,), "AEST": (10,), "AEDT": (11,),
}  # CST and IST are left out: each names more than one zone
_CITY_RE = re.compile(r"\b(" + "|".join(sorted((c for c in _CITY if " " in c or len(c) > 3), key=len, reverse=True))
                      + r")\s+time\b", re.I)
_ABBR_RE = re.compile(r"(?<![\w:])(\d{1,2}(?:[:.]\d{2})?\s*(?:[ap]\.?m\.?)?)\s*\(?(" + "|".join(_ABBR)
                      + r")\)?(?![\w+-])")
_OFFSET_RE = re.compile(r"\b(?:UTC|GMT)\s?([+-])(\d{1,2})(?::?(\d{2}))?\b")
_TZID = re.compile(r"^(?:DTSTART|DTEND)[^:\n]*?;TZID=([^:;\n]+)[^\n]*$", re.M)
_ZULU = re.compile(r"^(?:DTSTART|DTEND)[^:\n]*:\d{8}T\d{6}Z\s*$", re.M)


def _fmt_offsets(offs: tuple) -> str:
    return "/".join(f"UTC{o:+g}" for o in offs)


def _zone_offsets(tzid: str) -> tuple | None:
    name = tzid.strip().strip('"')
    if name.upper() in _ABBR:
        return _ABBR[name.upper()]
    city = name.rsplit("/", 1)[-1].replace("_", " ").lower()
    return _CITY.get(city)


def text_zones(text: str) -> list[tuple[str, tuple]]:
    """Time zones the text names next to a time: "London time", "10:00 PST", "UTC+2"."""
    out = []
    for m in _CITY_RE.finditer(text or ""):
        out.append((f"{m.group(1)} time", _CITY[m.group(1).lower()]))
    for m in _ABBR_RE.finditer(text or ""):
        out.append((m.group(2), _ABBR[m.group(2)]))
    for m in _OFFSET_RE.finditer(text or ""):
        h = int(m.group(2)) + int(m.group(3) or 0) / 60
        out.append((m.group(0), (h if m.group(1) == "+" else -h,)))
    return out


def check_zones(ics: str, text: str) -> list[str]:
    """The calendar data's zone against the zones the text names; a clash when they
    share no possible UTC offset."""
    ics = (ics or "").replace("\r\n ", "").replace("\r\n", "\n")
    zones = [(z.strip(), _zone_offsets(z)) for z in _TZID.findall(ics)]
    if _ZULU.search(ics):
        zones.append(("UTC", (0,)))
    zones = [(z, o) for z, o in zones if o]
    said = text_zones(text)
    if not zones or not said:
        return []
    out = []
    for z, offs in dict(zones).items():
        if any(set(offs) & set(o) for _, o in said):
            continue
        names = ", ".join(dict.fromkeys(f"{n} ({_fmt_offsets(o)})" for n, o in said))
        out.append(f"calendar: time zone conflict: the calendar data uses {z} ({_fmt_offsets(offs)}), "
                   f"the text says {names}; the event's real time is not known")
    return out


# ---------------------------------------------------------------- JSON records

_FLAT_OBJ = re.compile(r"\{[^{}\[\]]*\}")
# the record's own id; a key such as ``source_id`` may point to another record and repeat
_ID_KEY = re.compile(r"^(id|uid|uuid|_id|record_id|item_id|entry_id)$", re.I)
_YEAR_KEY = re.compile(r"year", re.I)
# keys that name something already done: it cannot lie far after the export's own date
_PAST_KEY = re.compile(r"year|published|publication|issued|released|written|recorded", re.I)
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
    ref = _stamp(obj, raw) or today or date.today()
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
                if _YEAR_KEY.search(k) and isinstance(v, str) and len(v) <= 8 and re.search(r"\d", v) \
                        and not re.fullmatch(r"\d{4}", v.strip()):
                    hint = " (a letter in place of a digit?)" if re.fullmatch(r"[\dOoIl]{4}", v.strip()) else ""
                    problems.append(f"JSON: {who}: {k} \"{v[:8]}\" is not a plain year{hint}")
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
                                    f"export's own date ({ref.isoformat()}); implausible for something already {k}"
                                    if not _YEAR_KEY.search(k) else
                                    f"JSON: {who}: {k} {y} is {y - ref.year} years after the export's own "
                                    f"date ({ref.isoformat()}); implausibly far in the future")
    return problems


# ---------------------------------------------------------------- install hooks

_HOOK = re.compile(r"""["']?\b(preinstall|install|postinstall|prepare|prepublish|prepublishOnly|prepack|
                       postpack|preuninstall|postuninstall|post-install-cmd|pre-install-cmd|
                       post-update-cmd|post-autoload-dump)\b["']?\s*[:=]\s*(.+)$""", re.X | re.M)
_ENV = re.compile(r"process\.env|os\.environ|getenv|printenv|\benv\b|\$\{?[A-Z][A-Z0-9_]{2,}\}?|"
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
