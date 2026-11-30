"""Time zones in one place: one table of zone names, one of cities, the regexes that find them.

``regional`` (does a value's time match the zone its quote names?) and ``checks``
(do the zones a source states agree with each other?) both read these tables.
Summer time is computed here for the US and EU rules only, on purpose: ``zoneinfo``
needs the ``tzdata`` package on Windows, and a zone with another rule is not judged.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

# UTC offsets in hours a city's zone can have (standard, summer). A small table, so the
# checks need no tz database; a zone not in it is not judged.
CITY: dict[str, tuple[float, ...]] = {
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


# name -> (standard offset, summer offset or None, rule)
ZONES: dict[str, tuple[float, float | None, str]] = {
    "PT": (-8, -7, "us"), "PST": (-8, None, ""), "PDT": (-7, None, ""),
    "MT": (-7, -6, "us"), "MST": (-7, None, ""), "MDT": (-6, None, ""),
    "CT": (-6, -5, "us"), "CDT": (-5, None, ""),
    "ET": (-5, -4, "us"), "EST": (-5, None, ""), "EDT": (-4, None, ""),
    "UTC": (0, None, ""), "GMT": (0, None, ""), "Z": (0, None, ""),
    "BST": (1, None, ""), "WET": (0, 1, "eu"), "WEST": (1, None, ""),
    "CET": (1, None, ""), "CEST": (2, None, ""), "EET": (2, None, ""), "EEST": (3, None, ""),
    "JST": (9, None, ""), "KST": (9, None, ""), "SGT": (8, None, ""), "HKT": (8, None, ""),
    "AEST": (10, None, ""), "AEDT": (11, None, ""), "NZST": (12, None, ""), "NZDT": (13, None, ""),
    # "Anywhere on Earth": the last place on Earth where the day has not ended (UTC-12),
    # the usual zone of calls for papers and many grant calls
    "AoE": (-12, None, ""), "AOE": (-12, None, ""),
    # German names of Central European time, as German calls and tenders write them
    "MEZ": (1, None, ""), "MESZ": (2, None, ""),
    # UK local time (GMT in winter, BST in summer); reached only through the long names
    # below, never as a bare "UK", which is far more often the country than a zone
    "UK": (0, 1, "eu"),
}
# Zone names that are only read through LONG, never on their own.
NOT_BARE = {"Z", "UK"}
LONG = {
    "pacific time": "PT", "pacific standard time": "PST", "pacific daylight time": "PDT",
    "mountain time": "MT", "mountain standard time": "MST", "mountain daylight time": "MDT",
    "central time": "CT", "central daylight time": "CDT",
    "eastern time": "ET", "eastern standard time": "EST", "eastern daylight time": "EDT",
    "central european time": "CET", "central european summer time": "CEST",
    "coordinated universal time": "UTC", "greenwich mean time": "GMT",
    "anywhere on earth": "AoE", "anywhere-on-earth": "AoE",
    "central european standard time": "CET", "eastern european time": "EET",
    "mitteleuropäische zeit": "MEZ", "mitteleuropäische sommerzeit": "MESZ",
    "uk time": "UK", "uk local time": "UK", "british time": "UK",
}

# The abbreviations ``checks`` reads next to a clock time ("10:00 PST"). CST and IST are
# left out: each names more than one zone. Offsets come from ZONES.
CHECK_ABBR: dict[str, tuple[float, ...]] = {
    a: (ZONES[a][0],) if ZONES[a][1] is None else (ZONES[a][0], ZONES[a][1])
    for a in ("UTC", "GMT", "BST", "CET", "CEST", "MEZ", "MESZ", "EET", "EEST", "EST", "EDT", "ET",
              "CDT", "MST", "MDT", "PST", "PDT", "PT", "JST", "AEST", "AEDT")
}

ZONE_RE = re.compile(r"(?<![\w+-])(" + "|".join(sorted((z for z in ZONES if z not in NOT_BARE), key=len, reverse=True))
                     + r")(?![\w])")
LONG_RE = re.compile(r"\b(" + "|".join(sorted(LONG, key=len, reverse=True)) + r")\b", re.I)
CITY_TIME_RE = re.compile(r"\b(" + "|".join(sorted(CITY, key=len, reverse=True)) + r")\s+time\b", re.I)
OFFSET_RE = re.compile(r"\b(?:UTC|GMT)\s?([+-−])\s?(\d{1,2})(?::?(\d{2}))?\b")


def offsets(name: str) -> tuple[float, ...]:
    """The offsets a ZONES name can have: (standard,) or (standard, summer)."""
    std, dst, _ = ZONES[name]
    return (std,) if dst is None else (std, dst)


def city_rule(offs: tuple[float, ...]) -> str:
    """Summer-time rule of a city zone: "us" west of UTC, "eu" for Europe, "" for a fixed offset."""
    return "" if len(offs) == 1 else ("us" if offs[0] < 0 else "eu" if offs[0] <= 3 else "")


def _nth_sunday(year: int, month: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_sunday(year: int, month: int) -> date:
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def us_dst(local: datetime) -> bool:
    """US daylight saving: second Sunday of March 02:00 to first Sunday of November 02:00."""
    start = datetime.combine(_nth_sunday(local.year, 3, 2), datetime.min.time()).replace(hour=2)
    end = datetime.combine(_nth_sunday(local.year, 11, 1), datetime.min.time()).replace(hour=2)
    return start <= local.replace(tzinfo=None) < end


def eu_dst(local: datetime, std: float) -> bool:
    """EU summer time: last Sunday of March to last Sunday of October, 01:00 UTC."""
    utc = local.replace(tzinfo=None) - timedelta(hours=std)
    start = datetime.combine(_last_sunday(local.year, 3), datetime.min.time()).replace(hour=1)
    end = datetime.combine(_last_sunday(local.year, 10), datetime.min.time()).replace(hour=1)
    return start <= utc < end


def fmt_offset(h: float) -> str:
    """An offset in hours as text: ``UTC`` for zero, else ``UTC+2``, ``UTC-5``, ``UTC+5.5``."""
    return "UTC" if h == 0 else f"UTC{h:+g}"


def fmt_offsets(offs: tuple) -> str:
    """A zone's offsets as text, ``UTC+1/UTC+2`` with a summer offset; zero is ``UTC+0``."""
    return "/".join(f"UTC{o:+g}" for o in offs)
