"""Does a call fit the owner's limits? Plain code over verified records, no model.

The owner writes limits next to the source list (key ``"fit"`` in the sources file,
inline or as the name of a JSON file beside it)::

    "fit": {
      "max_fee": ["20 EUR", "20 USD"],      # a fee above this does not fit
      "min_amount": "5000 EUR",             # a prize or grant below this does not fit
      "max_amount": "100000 EUR",
      "locations": ["worldwide", "Europe", "Czech"],
      "must_include": ["companies"],        # must appear in the call's eligibility
      "must_not_include": ["students", "non-profit only"]
    }

Each source is judged from its own verified records only: fees from fee records,
amounts from records whose label names a prize, award, grant or funding, and words
from eligibility records. An amount in another currency than the limit is not
converted; it is "not judged". A source fits when at least one limit was checked and
none failed; it does not fit when one failed (the reason quotes the record); it is
not judged when no limit could be checked. Nothing is inferred beyond the quotes.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .contracts import FieldKind, RecordStatus, RecordVersion
from .verify import number_readings

KEYS = ("max_fee", "min_amount", "max_amount", "locations", "must_include", "must_not_include")

_CUR = {"€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR", "$": "USD", "usd": "USD", "us$": "USD",
        "£": "GBP", "gbp": "GBP", "czk": "CZK", "kč": "CZK", "chf": "CHF", "pln": "PLN", "zł": "PLN",
        "inr": "INR", "₹": "INR", "aud": "AUD", "cad": "CAD", "jpy": "JPY", "¥": "JPY", "sek": "SEK",
        "nok": "NOK", "dkk": "DKK"}
_CUR_RE = "|".join(sorted((re.escape(k) for k in _CUR), key=len, reverse=True))
_MONEY = re.compile(rf"(?:(?P<pre>{_CUR_RE})\s*)?(?P<num>\d[\d.,]*)\s*(?P<post>{_CUR_RE})?(?![a-z])", re.I)
_FREE = re.compile(r"\bfree\b|\bno (?:entry |application )?fee\b|\bnone\b", re.I)
_AMOUNT_LABEL = re.compile(r"prize|award|grant|funding|budget|amount|stipend|bounty|reward", re.I)
_RESTRICTED = re.compile(r"\b(residents?|citizens?|nationals?|based in|located in|registered in|"
                         r"incorporated in|only open to|open only to|must be from|eligible countries|"
                         r"countries eligible)\b", re.I)


@dataclass(frozen=True)
class Money:
    amount: float
    currency: str | None = None

    def __str__(self) -> str:
        n = f"{self.amount:g}" if self.amount != int(self.amount) else str(int(self.amount))
        return f"{n} {self.currency}" if self.currency else n


def parse_money(text: str) -> Money | None:
    """``"25 USD"``, ``"€1,200"``, ``"free"`` -> Money; None when no single reading exists."""
    t = (text or "").strip()
    if _FREE.search(t) and not re.search(r"\d", t):
        return Money(0.0)
    for m in _MONEY.finditer(t):
        r = number_readings(m.group("num").rstrip(".,"))
        if len(r) != 1:
            return None  # 1.234: the regional check decides, not this one
        cur = m.group("pre") or m.group("post")
        return Money(r.pop(), _CUR[cur.lower()] if cur else None)
    return None


def _money_list(v: Any, key: str) -> tuple[Money, ...]:
    items = v if isinstance(v, list) else [v]
    out = []
    for x in items:
        m = parse_money(str(x)) if not isinstance(x, (int, float)) else Money(float(x))
        if m is None:
            raise ValueError(f"fit: {key}: cannot read {x!r} as an amount, write e.g. \"20 EUR\"")
        out.append(m)
    return tuple(out)


def _words(v: Any, key: str) -> tuple[str, ...]:
    items = v if isinstance(v, list) else [v]
    if not all(isinstance(x, str) and x.strip() for x in items):
        raise ValueError(f"fit: {key}: give a list of words, e.g. [\"students\"]")
    return tuple(x.strip() for x in items)


@dataclass(frozen=True)
class FitRules:
    max_fee: tuple[Money, ...] = ()
    min_amount: tuple[Money, ...] = ()
    max_amount: tuple[Money, ...] = ()
    locations: tuple[str, ...] = ()
    must_include: tuple[str, ...] = ()
    must_not_include: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "FitRules":
        unknown = sorted(set(d) - set(KEYS) - {"_note"})
        if unknown:
            raise ValueError(f"fit: unknown key(s) {', '.join(unknown)}; known: {', '.join(KEYS)}")
        kw: dict[str, Any] = {}
        for k in ("max_fee", "min_amount", "max_amount"):
            if k in d:
                kw[k] = _money_list(d[k], k)
        for k in ("locations", "must_include", "must_not_include"):
            if k in d:
                kw[k] = _words(d[k], k)
        return cls(**kw)

    def summary(self) -> str:
        parts = []
        if self.max_fee:
            parts.append("fee at most " + " or ".join(map(str, self.max_fee)))
        if self.min_amount:
            parts.append("amount at least " + " or ".join(map(str, self.min_amount)))
        if self.max_amount:
            parts.append("amount at most " + " or ".join(map(str, self.max_amount)))
        if self.locations:
            parts.append("open to " + ", ".join(self.locations))
        if self.must_include:
            parts.append("eligibility says " + ", ".join(f"\"{w}\"" for w in self.must_include))
        if self.must_not_include:
            parts.append("no " + ", ".join(f"\"{w}\"" for w in self.must_not_include))
        return "; ".join(parts) or "no limits set"


def load_fit(sources_file: Path) -> FitRules | None:
    """The ``fit`` limits of a sources file: inline, or a JSON file named relative to it."""
    d = json.loads(Path(sources_file).read_text(encoding="utf-8"))
    raw = d.get("fit")
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = json.loads((Path(sources_file).parent / raw).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("fit: give an object of limits or the name of a JSON file")
    return FitRules.from_dict(raw)


@dataclass(frozen=True)
class Fit:
    status: str                          # "fits", "does not fit", "not judged"
    failed: tuple[str, ...] = ()         # why not, each with its quote
    passed: tuple[str, ...] = ()
    unjudged: tuple[str, ...] = ()

    @property
    def rank(self) -> int:
        return {"fits": 0, "not judged": 1, "does not fit": 2}[self.status]


def _q(s: str, n: int = 100) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _has(word: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I) is not None


def _limit(m: Money, limits: tuple[Money, ...], above: bool) -> tuple[bool | None, Money | None]:
    """(fails?, the limit used) or (None, None) when no limit has this currency."""
    for lim in limits:
        if lim.currency is None or m.currency is None and m.amount == 0 or lim.currency == m.currency:
            return ((m.amount > lim.amount) if above else (m.amount < lim.amount)), lim
    return None, None


def judge_source(records: Iterable[RecordVersion], rules: FitRules) -> Fit:
    recs = [v for v in records if v.status is RecordStatus.VERIFIED]
    failed: list[str] = []
    passed: list[str] = []
    unjudged: list[str] = []
    for v in recs:
        m = parse_money(v.value or "") if v.value else None
        if v.field is FieldKind.FEE and rules.max_fee and m is not None:
            bad, lim = _limit(m, rules.max_fee, above=True)
            if bad is None:
                unjudged.append(f"fee {m} (no limit set in {m.currency or 'that currency'})")
            elif bad:
                failed.append(f"fee {m} is above your limit {lim}: \"{_q(v.quote)}\"")
            else:
                passed.append(f"fee {m}")
        if v.field is not FieldKind.DEADLINE and _AMOUNT_LABEL.search(v.label) and m is not None \
                and v.field is not FieldKind.FEE:
            for limits, above, word in ((rules.min_amount, False, "below your minimum"),
                                        (rules.max_amount, True, "above your maximum")):
                if not limits:
                    continue
                bad, lim = _limit(m, limits, above=above)
                if bad is None:
                    unjudged.append(f"{v.label} {m} (no limit set in {m.currency or 'that currency'})")
                elif bad:
                    failed.append(f"{v.label} {m} is {word} {lim}: \"{_q(v.quote)}\"")
                else:
                    passed.append(f"{v.label} {m}")
    elig = [v for v in recs if v.field is FieldKind.ELIGIBILITY]
    text = " ".join(f"{v.value or ''} {v.quote}" for v in elig)
    for w in rules.must_not_include:
        hit = next((v for v in recs if _has(w, f"{v.value or ''} {v.quote}")), None)
        if hit is not None:
            failed.append(f"it says \"{w}\": \"{_q(hit.quote)}\"")
        elif elig:
            passed.append(f"no \"{w}\"")
    for w in rules.must_include:
        if not elig:
            unjudged.append(f"\"{w}\": no eligibility stated")
        elif _has(w, text):
            passed.append(f"says \"{w}\"")
        else:
            failed.append(f"its eligibility does not say \"{w}\": \"{_q(elig[0].quote)}\"")
    if rules.locations and elig:
        where = next((w for w in rules.locations if _has(w, text)), None)
        if where:
            passed.append(f"open to {where}")
        else:
            limited = next((v for v in elig if _RESTRICTED.search(v.quote)), None)
            if limited is not None:
                failed.append(f"it is limited to a place you did not list: \"{_q(limited.quote)}\"")
    status = "does not fit" if failed else "fits" if passed else "not judged"
    return Fit(status, tuple(failed), tuple(passed), tuple(unjudged))


def judge(latest: Iterable[RecordVersion], rules: FitRules | None) -> dict[str, Fit]:
    """source id -> Fit, for every source with a record; {} without rules."""
    if rules is None:
        return {}
    by: dict[str, list[RecordVersion]] = {}
    for v in latest:
        by.setdefault(v.source_id, []).append(v)
    return {sid: judge_source(vs, rules) for sid, vs in by.items()}
