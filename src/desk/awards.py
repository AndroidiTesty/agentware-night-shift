"""Past awards for similar contracts, from the TED Search API. Plain code, no model.

When a source on the list is a TED notice (``ted.europa.eu/.../notice/-/detail/<number>-<year>``),
the runner asks the TED Search API (``POST https://api.ted.europa.eu/v3/notices/search``,
public, no key) for two things: the notice's own CPV code and buyer country (one request),
then the award notices of the last 24 months with that CPV code and buyer country (one
request, at most ``LIMIT`` notices). This module builds those requests, counts what the
award notices state and writes the brief's block. Every count carries its denominator:
how many notices state the field at all. A missing field is never filled in.

"Similar" means only: same CPV code (the API matches it hierarchically, so 73200000 also
finds 73210000) and same buyer country. No single "chance" figure is computed.
"""
from __future__ import annotations

import re
import statistics
from datetime import date, timedelta
from typing import Any, Iterable
from urllib.parse import urlsplit

TED_SEARCH_URL = "https://api.ted.europa.eu/v3/notices/search"
TED_HOSTS = frozenset({"ted.europa.eu"})
AWARD_TYPES = ("can-standard", "can-social")
WINDOW_DAYS = 730  # 24 months
LIMIT = 250        # one page; the API allows up to 250 per page
SMALL_SAMPLE = 10
SME_SIZES = frozenset({"micro", "small", "medium", "sme"})
SEARCH_FIELDS = ["publication-number", "publication-date", "notice-type", "buyer-country",
                 "winner-country", "winner-size", "received-submissions-type-code",
                 "received-submissions-type-val"]
LOOKUP_FIELDS = ["publication-number", "notice-type", "classification-cpv", "buyer-country"]

_NOTICE = re.compile(r"/notice/(?:-/detail/)?(\d{1,8}-\d{4})(?:/|$)")
_PUB = re.compile(r"^\d{1,8}-\d{4}$")


def notice_id(url: str, hosts: Iterable[str] = TED_HOSTS) -> str | None:
    """The TED publication number in a notice URL on one of ``hosts``, else None."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if parts.port:
        host = f"{host}:{parts.port}"
    if host not in {h.lower() for h in hosts}:
        return None
    m = _NOTICE.search(parts.path)
    return m.group(1) if m else None


def notice_link(pub: str) -> str:
    return f"https://ted.europa.eu/en/notice/-/detail/{pub}"


def lookup_body(pub: str) -> dict[str, Any]:
    if not _PUB.match(pub):
        raise ValueError(f"not a TED publication number: {pub!r}")
    return {"query": f"publication-number={pub}", "fields": LOOKUP_FIELDS,
            "page": 1, "limit": 1, "scope": "ALL"}


def window(today: date) -> tuple[date, date]:
    return today - timedelta(days=WINDOW_DAYS), today


def search_body(cpv: str, country: str, today: date) -> dict[str, Any]:
    if not re.fullmatch(r"\d{8}", cpv) or not re.fullmatch(r"[A-Z]{3}", country):
        raise ValueError(f"bad CPV code or country: {cpv!r} {country!r}")
    since = window(today)[0].strftime("%Y%m%d")
    return {"query": (f"classification-cpv IN ({cpv}) AND buyer-country IN ({country}) "
                      f"AND notice-type IN ({' '.join(AWARD_TYPES)}) AND publication-date >= {since}"),
            "fields": SEARCH_FIELDS, "page": 1, "limit": LIMIT, "scope": "ALL"}


def _first(v: Any) -> str | None:
    if isinstance(v, list):
        return str(v[0]) if v else None
    return str(v) if v else None


def subject(lookup_response: dict[str, Any], pub: str) -> tuple[str | None, str | None]:
    """(CPV code, buyer country) of the notice: the first code TED lists (its main one)."""
    for n in lookup_response.get("notices") or []:
        if n.get("publication-number") == pub:
            return _first(n.get("classification-cpv")), _first(n.get("buyer-country"))
    return None, None


def strip_links(response: dict[str, Any]) -> dict[str, Any]:
    """The response without each notice's ``links`` (rebuilt from the publication number);
    what the trace keeps. The run folder keeps the response as received."""
    out = dict(response)
    out["notices"] = [{k: v for k, v in n.items() if k != "links"}
                      for n in response.get("notices") or []]
    return out


def _count(v: Any) -> int | None:
    """A whole, non-negative count as TED states it: 3, "3", 1.0 or "1.0"; anything else None."""
    if isinstance(v, bool):
        return None
    try:
        f = float(str(v).strip())
    except ValueError:
        return None
    return int(f) if f.is_integer() and f >= 0 else None


def award_stats(notices: list[dict[str, Any]], buyer_country: str,
                exclude: str | None = None) -> dict[str, Any]:
    """Counts from what the notices state. Each count names the notices it is made of.

    - tenders received: the value paired with code ``tenders`` (codes and values are parallel
      lists); a notice with one such value counts, one with several (several lots) is left out;
    - winner size: a notice whose winners state exactly one size counts;
    - winner country: a notice counts when it states a winner country; it has a winner from
      another country when any stated winner country differs from the buyer's.
    """
    rows = [n for n in notices if n.get("publication-number") and n.get("publication-number") != exclude]
    tenders: dict[str, int] = {}
    several_lots: list[str] = []
    sizes: dict[str, str] = {}
    mixed_sizes: list[str] = []
    countries: dict[str, list[str]] = {}
    for n in rows:
        pub = n["publication-number"]
        codes = n.get("received-submissions-type-code") or []
        vals = n.get("received-submissions-type-val") or []
        if len(codes) == len(vals):
            t = [v for c, v in zip(codes, vals) if c == "tenders"]
            if len(t) == 1 and _count(t[0]) is not None:
                tenders[pub] = _count(t[0])
            elif len(t) > 1:
                several_lots.append(pub)
        s = {str(x).lower() for x in n.get("winner-size") or []}
        if len(s) == 1:
            sizes[pub] = s.pop()
        elif len(s) > 1:
            mixed_sizes.append(pub)
        c = sorted({str(x).upper() for x in n.get("winner-country") or []})
        if c:
            countries[pub] = c
    by_size: dict[str, int] = {}
    for v in sizes.values():
        by_size[v] = by_size.get(v, 0) + 1
    single = sorted(p for p, v in tenders.items() if v == 1)
    foreign = sorted(p for p, c in countries.items() if any(x != buyer_country for x in c))
    return {
        "buyer_country": buyer_country,
        "notices": len(rows),
        "publication_numbers": [n["publication-number"] for n in rows],
        "tenders": {"stated": len(tenders), "of": len(rows),
                    "median": statistics.median(tenders.values()) if tenders else None,
                    "values": tenders, "several_lots": sorted(several_lots)},
        "single_tender": {"count": len(single), "of": len(tenders), "notices": single},
        "winner_size": {"stated": len(sizes), "of": len(rows),
                        "sme": sum(v for k, v in by_size.items() if k in SME_SIZES),
                        "large": by_size.get("large", 0), "by_value": dict(sorted(by_size.items())),
                        "values": sizes, "several_sizes": sorted(mixed_sizes)},
        "foreign_winner": {"count": len(foreign), "of": len(countries), "notices": foreign},
    }


def _num(x: float | int | None) -> str:
    if x is None:
        return "n/a"
    return str(int(x)) if float(x).is_integer() else f"{x:.1f}"


def _links(pubs: list[str], n: int = 5) -> str:
    shown = ", ".join(f"[{p}]({notice_link(p)})" for p in pubs[:n])
    return shown + (f" and {len(pubs) - n} more" if len(pubs) > n else "")


def block_lines(item: dict[str, Any]) -> list[str]:
    """Brief lines for one TED source. ``item`` is what the runner stored (see Runner._past_awards)."""
    sid, pub = item["source_id"], item["notice"]
    head = f"### {sid} (TED notice [{pub}]({notice_link(pub)}))"
    if item.get("error"):
        return [head, "", f"No past awards shown: {item['error']}", ""]
    st = item["counts"]
    cpv, country = item["cpv"], item["country"]
    start, end = item["window"]
    total = item.get("total")
    got = st["notices"]
    where = (f"recorded TED response of {item['recorded_on']}, served by the local fixture server"
             if item.get("recorded_on") else f"TED Search API, fetched {item['fetched_on']}")
    lines = [head, "",
             f"Award notices with CPV {cpv} (or a narrower code) and buyer country {country}, "
             f"published {start} to {end}: {total} found, {got} counted"
             + (f" (the first {got} the API returned)" if total is not None and total > got else "")
             + f". Source: {where}; raw response `{item['file']}`, trace line {item.get('seq', '?')}.", ""]
    if got == 0:
        return lines + ["No award notices to count.", ""]
    t, one, ws, fw = st["tenders"], st["single_tender"], st["winner_size"], st["foreign_winner"]
    lines += [
        f"- Tenders received: median {_num(t['median'])}, in the {t['stated']} of {t['of']} notices "
        f"that state one count (code \"tenders\")"
        + (f"; {len(t['several_lots'])} notices with a count per lot left out" if t["several_lots"] else "") + ".",
        f"- A single tender: {one['count']} of the {one['of']} notices that state the count"
        + (f" ({_links(one['notices'])})" if one["notices"] else "") + ".",
        f"- Winner size: SME (micro, small, medium or \"sme\") {ws['sme']}, large {ws['large']}, "
        f"in the {ws['stated']} of {ws['of']} notices that state one size "
        f"(as stated: {', '.join(f'{k} {v}' for k, v in ws['by_value'].items()) or 'none'})"
        + (f"; {len(ws['several_sizes'])} with winners of different sizes left out" if ws["several_sizes"] else "") + ".",
        f"- A winner from another country than {country}: {fw['count']} of the {fw['of']} notices "
        f"that state a winner country" + (f" ({_links(fw['notices'])})" if fw["notices"] else "") + ".",
        f"- Notices counted: {_links(st['publication_numbers'], 8)}; every id per count is in the raw file.",
    ]
    if got < SMALL_SAMPLE:
        lines.append(f"- Small sample: {got} notices. Read the notices, not the counts.")
    return lines + [""]


def brief_section(items: list[dict[str, Any]]) -> list[str]:
    if not items:
        return []
    out = ["## Past awards for similar contracts", "",
           "Counted by code from TED award notices, no model. \"Similar\" means the same CPV code "
           "and buyer country, nothing more. Each count says how many notices state the field; "
           "a notice that does not state it is not counted. This is history, not a chance of winning.", ""]
    for item in items:
        out += block_lines(item)
    return out


__all__ = ["TED_SEARCH_URL", "TED_HOSTS", "notice_id", "notice_link", "lookup_body", "search_body",
           "subject", "strip_links", "award_stats", "block_lines", "brief_section", "window"]
