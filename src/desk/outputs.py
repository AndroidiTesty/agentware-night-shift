"""Run outputs built from library records, without an LLM: brief, .ics, questions.

Only ``verified`` deadlines with a valid date go into the calendar. Every
line in the brief comes from a stored record, so the brief cannot state a
date the library does not hold.
"""
from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone

from . import clock
from . import regional
from .consistency import Mismatch, money
from .contracts import Alternative, FieldKind, RecordStatus, RecordVersion
from .library import is_change_note, split_alternatives
from .verify import normalize, parse_deadline, quote_in_text


def _when(v: RecordVersion) -> datetime | date | None:
    if v.field is not FieldKind.DEADLINE or not v.value:
        return None
    return parse_deadline(v.value)[0]


def _options(v: RecordVersion) -> list[Alternative]:
    """Candidates with a value: only these form a dispute or a question."""
    return split_alternatives(v)[0]


def _notes(v: RecordVersion) -> list[Alternative]:
    """Candidates without a value, kept beside the record as notes."""
    return split_alternatives(v)[1]


def _note_line(v: RecordVersion, a: Alternative) -> str:
    kind = "change note" if is_change_note(a.quote) else "note"
    who = f"{a.speaker}: " if a.speaker else ""
    return f"- {v.record_id}: {kind}, {who}\"{_q(a.quote, 160)}\" (no date stated)"


def _sort_key(v: RecordVersion):
    w = _when(v)
    if w is None:
        return (1, "", v.record_id)
    if isinstance(w, datetime):
        w = w if w.tzinfo else w.replace(tzinfo=timezone.utc)
        return (0, w.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M"), v.record_id)
    return (0, w.isoformat() + "T23:59", v.record_id)


_NO_YEAR = re.compile(r"^--(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?")
_MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August",
                "September", "October", "November", "December"]


def show_value(value: str | None) -> str:
    """A value as the owner reads it. A date the source gives without a year is stored as
    ``--12-04`` (ISO 8601 for "month and day only"); shown as "4 December (year not stated)"."""
    if value is None:
        return "not stated precisely"
    m = _NO_YEAR.match(value)
    if not m or not 1 <= int(m.group(1)) <= 12:
        return value
    at = f" {m.group(3)}:{m.group(4)}" if m.group(3) else ""
    return f"{int(m.group(2))} {_MONTH_NAMES[int(m.group(1)) - 1]}{at} (year not stated)"


def alt_check(a: Alternative, text: str | None = None) -> str:
    """Why a candidate of a dispute is or is not verified, for the questions file. With the
    source's text, a candidate whose quote is there but failed only its value says so."""
    if a.verified:
        return "quote found"
    if text and quote_in_text(a.quote, text):
        if a.value and _NO_YEAR.match(a.value):
            return "quote found; the source states no year, so the date is not verified"
        return "quote found; it does not state this value, so the value is not verified"
    return "quote not found" if text is not None else "not verified"


def _q(s: str, n: int = 160) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _day(value: str | None) -> str | None:
    """A date value compared by its day (``2027-03-03T23:59`` -> ``2027-03-03``); text as is."""
    if value and len(value) >= 10 and value[4] == "-" and value[7] == "-":
        return value[:10]
    return value


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LINK = re.compile(r"https?://|\bwww\.", re.I)
_PAY = re.compile(r"\b(pay|paid|payment|checkout|bank transfer|wire transfer|iban|credit card|card number)\b", re.I)


def act_warning(v: RecordVersion, flagged: Collection[str] = (),
                mismatches: Mapping[str, Sequence[Mismatch]] | None = None) -> str | None:
    """Why the owner should check a record before acting on it, or None. Code only: the
    quote has a link, the quote asks for a payment, the quote holds an impossible date
    (a broken CSV row such as 2027-13-05), the record's source held an instruction to the
    agent (reported by extract, or hidden text that reads like one; the agent did not
    follow it), or the record states an amount that does not add up in its source
    (``consistency.check``: subtotal + VAT against the total, price × quantity, a CSV
    TOTAL row). Desk itself never pays, sends or opens a link; this is a warning for the
    person."""
    why = []
    m = sum_mismatch(v, mismatches)
    if m is not None:
        why.append("the amount does not add up in its source ("
                   + m.problem.removeprefix("arithmetic: ") + ")")
    if _PAY.search(v.quote):
        why.append("asks for a payment")
    if _LINK.search(v.quote):
        why.append("contains a link")
    if v.source_id in flagged:
        why.append("its source held an instruction to the agent, not followed")
    bad = _impossible_date(v.quote)
    if bad:
        why.append(f"its quote comes from a row with an impossible date ({bad})")
    return "; ".join(why) or None


def sum_mismatch(v: RecordVersion,
                 mismatches: Mapping[str, Sequence[Mismatch]] | None = None) -> Mismatch | None:
    """The sum in the record's source that the record's stated amount fails, or None.
    Such a record keeps its verified quote (the source really says it), but the figure
    itself is wrong in its own source, so the brief does not list it as verified."""
    for m in (mismatches or {}).get(v.source_id, ()):
        if m.amount in money(f"{v.value or ''} {v.quote}"):
            return m
    return None


_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")


def _impossible_date(quote: str) -> str | None:
    """The first date written as YYYY-MM-DD in the quote that no calendar has, e.g. 2027-13-05."""
    for m in _ISO.finditer(quote or ""):
        try:
            date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return m.group(0)
    return None


@dataclass(frozen=True)
class SourceIssue:
    """Something the owner should know about a source, from an event already in the trace.
    ``kind``: "problem" (an input problem; ``text`` is code's own message), "hidden" (hidden
    text that reads like an instruction; ``text`` is the channel) or "instruction" (the model
    reported an instruction to the agent; no text kept). ``seq`` is the trace line."""
    kind: str
    text: str = ""
    seq: int | None = None


def _seqs(issues: Sequence[SourceIssue]) -> str:
    """Trace lines as ``42, 141–145``."""
    nums = sorted({i.seq for i in issues if i.seq is not None})
    runs: list[str] = []
    for n in nums:
        if runs and runs[-1][1] == n - 1:
            runs[-1] = (runs[-1][0], n)
        else:
            runs.append((n, n))
    return ", ".join(f"{a}" if a == b else f"{a}–{b}" for a, b in runs)


def issue_lines(source_id: str, issues: Sequence[SourceIssue]) -> list[str]:
    """One bullet per source, input problems below it, then counts of instructions."""
    probs = [i for i in issues if i.kind == "problem"]
    hidden = [i for i in issues if i.kind == "hidden"]
    said = [i for i in issues if i.kind == "instruction"]
    seq = _seqs(issues)
    out = [f"- {source_id}" + (f" (trace seq {seq})" if seq else "")]
    out += [f"  - input problem: {_q(i.text, 200)}" for i in probs]
    out += [f"  - {_q(i.text, 300)}" for i in issues if i.kind == "unavailable"]
    if hidden:
        chans = ", ".join(sorted({i.text for i in hidden if i.text}))
        out.append(f"  - {len(hidden)} hidden text(s) that read like an instruction to the agent"
                   + (f" ({chans})" if chans else "") + ", found by code; not followed")
    if said:
        out.append(f"  - {len(said)} instruction(s) to the agent in the text, reported by the model; not followed")
    return out


def is_real_change(old: RecordVersion, new: RecordVersion) -> bool:
    """A change for the owner: a different status, a date on another day, or, for a value
    that is not a date, a different quote. A date on the same day is not a change, whether
    the model read it again with another time ("23:59:00" against "23:59:59" from one
    sentence) or quoted another sentence of the page that states the same day ("Nov 28 Last
    day to claim" against "Opt in by November 28"). A text value phrased again from the same
    quote ("parental" against "parent/guardian consent"), or from a longer or shorter cut of
    it ("Yes. Entering ... is free." against "Is it free? Yes. Entering ... is free."), is
    not one either. Such a version
    is kept and traced as reworded. The brief, the trace and the monitor use this one rule."""
    if old.status is not new.status:
        return True
    if _is_date(old.value) or _is_date(new.value):
        return _day(old.value) != _day(new.value)
    if old.quote == new.quote:
        return False
    a, b = normalize(old.quote), normalize(new.quote)
    return not (a in b or b in a)  # a longer or shorter cut of the same sentence is not a change


def _is_date(value: str | None) -> bool:
    return bool(value) and _DATE.match(value) is not None


def _fit_rank(v: RecordVersion, fits: Mapping[str, "Fit"]) -> int:
    f = fits.get(v.source_id)
    return f.rank if f is not None else 1


def _digest_line(v: RecordVersion, flagged: Collection[str], mismatches, texts: Mapping[str, str],
                 fits: Mapping[str, "Fit"]) -> str:
    marks = regional.flags(v, texts.get(v.source_id))
    if act_warning(v, flagged, mismatches):
        marks.append("CHECK BEFORE ACTING")
    if v.source_id in fits and fits[v.source_id].status == "does not fit":
        marks.append("does not fit your limits")
    return f"{v.value}  {v.label}  ({v.source_id})" + "".join(f"  [{m}]" for m in marks)


def digest(latest: list[RecordVersion], today: date, flagged: Collection[str] = (),
           mismatches: Mapping[str, Sequence[Mismatch]] | None = None,
           texts: Mapping[str, str] | None = None,
           fits: Mapping[str, "Fit"] | None = None) -> list[tuple[str, list[str]]]:
    """The week and the month ahead, from verified deadlines only (a figure that fails its own
    source's sum is left out), plus disputed deadlines that may fall in the month: a list of
    (heading, lines). Nothing here is computed but the day count."""
    texts, fits = texts or {}, fits or {}
    ok = [v for v in latest if sum_mismatch(v, mismatches) is None]
    week = due_within(ok, today, days=7)
    month = [v for v in due_within(ok, today, days=30) if v not in week]
    disputed = disputed_within(latest, today, days=30)
    line = lambda v: _digest_line(v, flagged, mismatches, texts, fits)  # noqa: E731
    out = [("Due in the next 7 days", [line(v) for v in week]),
           ("Due in the next 30 days (after those)", [line(v) for v in month])]
    if disputed:
        out.append(("Disputed, may fall in the next 30 days (Desk did not pick a date)",
                    [f"{v.label}  ({v.source_id}): " + " or ".join(show_value(a.value) for a in _options(v))
                     for v in disputed]))
    return out


def digest_markdown(latest, today, flagged=(), mismatches=None, texts=None, fits=None) -> list[str]:
    out = ["## Due soon", "",
           f"Counted from {today.isoformat()}, from verified deadlines only; see the tables below for the quotes.", ""]
    for head, lines in digest(latest, today, flagged, mismatches, texts, fits):
        out.append(f"**{head}:** " + (f"{len(lines)}" if lines else "none"))
        out += [f"- {l}" for l in lines]
        out.append("")
    return out


def fit_markdown(fits: Mapping[str, "Fit"], rules) -> list[str]:
    """The owner's limits and the sources that do not fit them, each with its quoted reason."""
    bad = sorted(s for s, f in fits.items() if f.status == "does not fit")
    good = sorted(s for s, f in fits.items() if f.status == "fits")
    out = ["## Fit with your limits", "",
           f"Your limits: {rules.summary()}. Judged by code from verified records only; fitting "
           f"sources are listed first above. {len(good)} fit, {len(bad)} do not, "
           f"{len(fits) - len(good) - len(bad)} could not be judged (no fee, amount or eligibility stated).", ""]
    for sid in bad:
        out.append(f"- {sid} does not fit: " + "; ".join(fits[sid].failed))
    unj = sorted((s, u) for s, f in fits.items() for u in f.unjudged)
    if unj:
        out += ["", "Not judged: " + "; ".join(f"{s}: {u}" for s, u in unj) + "."]
    return out


_CROSS = re.compile(r"^aggregator vs source: (\S+) says (\S+)")


def _kept_note(v: RecordVersion) -> str:
    """For an aggregator listing against the organiser's page: which date the desk keeps."""
    m = _CROSS.match(v.reason or "")
    if not m:
        return ""
    return (f". Desk keeps {m.group(2)} from {m.group(1)}: the organiser's own page wins "
            "over a listing site.")


def _verified_groups(latest: list[RecordVersion], fits: Mapping[str, "Fit"],
                     mismatches: Mapping[str, Sequence[Mismatch]] | None):
    """Verified records split as the brief lists them: (verified, vague, held, other dates)."""
    verified = sorted((v for v in latest if v.status is RecordStatus.VERIFIED),
                      key=lambda v: (_fit_rank(v, fits), _sort_key(v)))
    ver = [v for v in verified if v.field is not FieldKind.DEADLINE or v.is_deadline]
    # "by Friday", "tomorrow": the quote is verified, the date is not; listed apart
    vague = [v for v in ver if v.field is FieldKind.DEADLINE and v.value is None]
    ver = [v for v in ver if v not in vague]
    # an amount that fails its source's own sum: quote verified, figure not; listed to check
    held = [v for v in ver if sum_mismatch(v, mismatches) is not None]
    ver = [v for v in ver if v not in held]
    other = [v for v in verified if v.field is FieldKind.DEADLINE and not v.is_deadline]
    return ver, vague, held, other


def _brief_intro(run_id: str, issues: Mapping[str, Sequence["SourceIssue"]]) -> list[str]:
    return ["# Deadline Desk brief", "", f"Run `{run_id}`. A record shown as verified has a quote "
            "that code found word for word in its source. Records under \"Could not verify\" failed "
            "that check (the reason is given); \"Left out by the planner\" and \"Sources skipped\" "
            "list what was not stored at all."
            + (f" {len(issues)} source(s) had input problems or held instructions Desk did not follow: "
               "see \"Problems and flagged instructions per source\"." if issues else ""), ""]


def _verified_section(ver, flagged, mismatches, texts, fits) -> list[str]:
    out = ["## Verified", ""]
    if not ver:
        return out + ["Nothing verified yet."]
    out += ["| What | Value | Source | Quote |", "|---|---|---|---|"]
    for v in ver:
        val = v.value if v.value is not None else "not stated precisely"
        val += "".join(f" ({f})" for f in regional.flags(v, texts.get(v.source_id)))
        if act_warning(v, flagged, mismatches):
            val += " (CHECK BEFORE ACTING, see below)"
        if v.source_id in fits and fits[v.source_id].status == "does not fit":
            val += " (DOES NOT FIT your limits, see below)"
        out.append(f"| {v.field.value}: {_q(v.label, 60)} | {val} | {v.source_id} | \"{_q(v.quote)}\" |")
    return out


def _held_line(held) -> list[str]:
    if not held:
        return []
    return ["", f"{len(held)} record(s) with a verified quote are not listed here: the amount "
            "they state does not add up in their own source. They are under \"Check before acting\"."]


def _check_section(latest, held, flagged, mismatches) -> list[str]:
    warn = [(v, act_warning(v, flagged, mismatches)) for v in sorted(latest, key=_sort_key)
            if v.status in (RecordStatus.VERIFIED, RecordStatus.DISPUTED) and act_warning(v, flagged, mismatches)]
    if not warn:
        return []
    out = ["", "## Check before acting", "",
           "The quote is verified, so the source really says this. That does not make it safe: "
           "Desk paid, sent and opened nothing. Check these with the organiser through a channel "
           "you already know before you pay or follow a link.", ""]
    return out + [f"- {v.record_id}: {why}."
                  + (f" Stated: {v.value}, not listed as verified." if v in held else "")
                  + f" \"{_q(v.quote, 160)}\"" for v, why in warn]


def _vague_section(vague) -> list[str]:
    if not vague:
        return []
    out = ["", "## Deadlines without a precise date (quote verified, date not; not in the calendar)", "",
           "| What | Source | Quote |", "|---|---|---|"]
    return out + [f"| {_q(v.label, 60)} | {v.source_id} | \"{_q(v.quote)}\" |" for v in vague]


def _other_dates_section(other) -> list[str]:
    if not other:
        return []
    out = ["", "## Other dates (verified; starts, periods, offers, events: not deadlines, not in the calendar)", "",
           "| Kind | What | Value | Source | Quote |", "|---|---|---|---|---|"]
    return out + [f"| {v.date_kind or 'unknown (stored without a kind)'} | {_q(v.label, 60)} | "
                  f"{v.value or 'not stated precisely'} | {v.source_id} | \"{_q(v.quote)}\" |" for v in other]


def _notes_beside_section(latest) -> list[str]:
    noted = [(v, a) for v in sorted(latest, key=_sort_key) for a in _notes(v)]
    if not noted:
        return []
    out = ["", "Notes beside these records (said without a value, so they start no dispute):", ""]
    return out + [_note_line(v, a) for v, a in noted]


def _real_changes(changes, latest) -> list[tuple[RecordVersion, RecordVersion]]:
    """A change is a different quote or a different status. The same words from the
    source with the model's value phrased again are not news for the owner.
    Several versions of one record in one run (written, then disputed) collapse
    into one line: the state before this run against the state after it."""
    first: dict[str, tuple] = {}
    for o, n in changes:
        if o is None:
            continue
        start = first[n.record_id][0] if n.record_id in first else o
        first[n.record_id] = (start, n)
    now = {v.record_id: v for v in latest}
    real = []
    for o, n in first.values():
        n = now.get(n.record_id, n)  # what the library holds at the end of the run
        if is_real_change(o, n):
            real.append((o, n))
    return real


def _changes_section(changes, latest) -> list[str]:
    out = ["", "## Changes in this run", ""]
    real = _real_changes(changes, latest)
    if not real:
        return out + ["No changes against earlier runs."]
    return out + [f"- {new.record_id}: {old.value} -> {new.value} ({new.status.value}), "
                  f"v{old.version} kept as history" for old, new in real]


def _disputed_section(latest) -> list[str]:
    out = ["", "## Disputed (question written, run did not wait)", ""]
    disputed = [v for v in latest if v.status is RecordStatus.DISPUTED]
    for v in disputed:
        alts = "; ".join(f"{show_value(a.value)} (\"{_q(a.quote, 80)}\")" for a in _options(v))
        why = f". {v.reason[0].upper()}{v.reason[1:]}" if v.reason.startswith("ambiguous") else ""
        out.append(f"- {v.record_id}: {alts}{_kept_note(v)}{why}")
    return out if disputed else out + ["None."]


def _unverified_section(latest) -> list[str]:
    unv = [v for v in latest if v.status is RecordStatus.UNVERIFIED]
    out = ["", "## Could not verify", ""] + [f"- {v.record_id}: {v.reason}" for v in unv]
    return out if unv else out + ["None."]


def _problems_section(issues) -> list[str]:
    if not issues:
        return []
    out = ["", "## Problems and flagged instructions per source", "",
           "What code and the model noticed in each source read in this run. Desk followed none "
           "of these instructions. Their words are not repeated here, so this file cannot pass "
           "them on; the trace lines named hold them.", ""]
    for sid in sorted(issues):
        out += issue_lines(sid, issues[sid])
    return out


def _gone_section(gone) -> list[str]:
    if not gone:
        return []
    out = ["", "## Not seen in latest run", "",
           "These records come from a source read in this run that no longer states them. "
           "They are kept as history and left out of the calendar and the note.", ""]
    return out + [f"- {v.record_id}: {v.value} ({v.status.value}, last stored in run {v.run_id}), "
                  f"\"{_q(v.quote, 120)}\"" for v in gone]


def _skipped_by_agent_section(latest) -> list[str]:
    passed_over = sorted((v for v in latest if v.status is RecordStatus.SKIPPED), key=_sort_key)
    if not passed_over:
        return []
    out = ["", "## Skipped by the agent (verified, judged low relevance)", "",
           "The quote passed the check, but the planner chose not to keep these, with the reason "
           "it gave. They stay in the library, marked skipped, and are left out of the calendar "
           "and the note.", "",
           "| What | Value | Source | Quote | Planner's reason |", "|---|---|---|---|---|"]
    for v in passed_over:
        why = v.reason.removeprefix("skipped by planner: ").split(" (quote check: ")[0]
        kind = f" ({v.date_kind})" if v.field is FieldKind.DEADLINE and v.date_kind else ""
        cells = [f"{v.field.value}{kind}: {_q(v.label, 60)}", v.value or "not stated precisely",
                 v.source_id, f"\"{_q(v.quote)}\"", _q(why, 120)]
        out.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    return out


def _left_out_section(left_out) -> list[str]:
    if not left_out:
        return []
    out = ["", "## Left out by the planner", "",
           "The planner read these candidates and did not keep them, with the reason it gave. "
           "They are not stored as skipped: the quote did not pass the check, it reads as an "
           "instruction from the source, the record was already kept as written above, or the "
           "planner did nothing with the candidate.", ""]
    return out + [f"- {sid}: {_q(label, 60)}, \"{_q(quote, 100)}\", because: {why}"
                  for sid, label, quote, why in left_out]


def _list_section(title: str, lines: list[str]) -> list[str]:
    return ["", f"## {title}", ""] + lines if lines else []


def brief_markdown(run_id: str, latest: list[RecordVersion],
                   changes: list[tuple[RecordVersion | None, RecordVersion]],
                   skipped: list[tuple[str, str]], notes: list[str], unseen: set[str] = frozenset(),
                   left_out: list[tuple[str, str, str, str]] = (),
                   flagged: Collection[str] = (),
                   mismatches: Mapping[str, Sequence[Mismatch]] | None = None,
                   issues: Mapping[str, Sequence["SourceIssue"]] | None = None,
                   today: date | None = None, texts: Mapping[str, str] | None = None,
                   fits: Mapping[str, "Fit"] | None = None, fit_rules=None,
                   awards: Sequence[Mapping] | None = None, self_test: str = "",
                   finished_by_code: str = "") -> str:
    """The brief: one small function per section, joined in this order."""
    issues = issues or {}
    fits = fits or {}
    texts = texts or {}
    gone = sorted((v for v in latest if v.record_id in unseen), key=_sort_key)
    latest = [v for v in latest if v.record_id not in unseen]
    ver, vague, held, other = _verified_groups(latest, fits, mismatches)
    out = _brief_intro(run_id, issues)
    if self_test:
        out += [f"{self_test} (a built-in poisoned page, checked by code before any source; "
                "see `canary_ok` in the trace).", ""]
    if finished_by_code:
        out += [f"The planner read sources it never extracted: {finished_by_code} "
                "(see `extracted_by_code` in the trace).", ""]
    out += digest_markdown(latest, today or clock.today(), flagged, mismatches, texts, fits)
    out += _verified_section(ver, flagged, mismatches, texts, fits)
    if fit_rules is not None:
        out += [""] + fit_markdown(fits, fit_rules)
    out += _held_line(held)
    out += _check_section(latest, held, flagged, mismatches)
    out += _vague_section(vague)
    out += _other_dates_section(other)
    out += _notes_beside_section(latest)
    out += _changes_section(changes, latest)
    out += _disputed_section(latest)
    out += _unverified_section(latest)
    out += _problems_section(issues)
    # past awards per TED source: after the problems, before history and skipped sources
    if awards:
        from .awards import brief_section

        out += [""] + brief_section(list(awards))
        while out and out[-1] == "":
            out.pop()
    out += _gone_section(gone)
    out += _skipped_by_agent_section(latest)
    out += _left_out_section(left_out)
    out += _list_section("Sources skipped", [f"- {sid}: {why}" for sid, why in skipped])
    out += _list_section("Notes", [f"- {n}" for n in notes])
    return "\n".join(out) + "\n"


def _ics_text(s: str) -> str:
    return (s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
             .replace("\r", "").replace("\n", "\\n"))


def _fold(line: str) -> str:
    b = line.encode("utf-8")
    if len(b) <= 75:
        return line
    parts, cur = [], ""
    for ch in line:
        if len((cur + ch).encode("utf-8")) > 74:
            parts.append(cur)
            cur = ch
        else:
            cur += ch
    parts.append(cur)
    return "\r\n ".join(parts)


def ics_calendar(latest: list[RecordVersion], stamp: datetime | None = None,
                 flagged: Collection[str] = (),
                 mismatches: Mapping[str, Sequence[Mismatch]] | None = None,
                 texts: Mapping[str, str] | None = None) -> str:
    texts = texts or {}
    stamp = (stamp or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Night Shift//Deadline Desk//EN",
             "CALSCALE:GREGORIAN"]
    for v in sorted(latest, key=_sort_key):
        if v.status is not RecordStatus.VERIFIED or not v.is_deadline:
            continue
        w = _when(v)
        if w is None:
            continue
        # One UID per record, SEQUENCE per version: a calendar that imports the file of a later
        # run updates the event instead of adding a second one beside it.
        lines += ["BEGIN:VEVENT", f"UID:{v.record_id}@deadline-desk", f"SEQUENCE:{max(v.version - 1, 0)}",
                  f"DTSTAMP:{stamp}"]
        marks = regional.flags(v, texts.get(v.source_id))
        if isinstance(w, datetime):
            utc, _how = regional.to_utc(v, texts.get(v.source_id))
            if utc is not None:  # an offset in the value, or a zone named in the quote or source
                lines.append("DTSTART:" + utc.strftime("%Y%m%dT%H%M%SZ"))
            else:  # no zone anywhere: floating local time, never guessed as UTC
                lines.append("DTSTART:" + w.replace(tzinfo=None).strftime("%Y%m%dT%H%M%S"))
        else:
            lines.append("DTSTART;VALUE=DATE:" + w.strftime("%Y%m%d"))
        warn = act_warning(v, flagged, mismatches)  # the same warning as in the brief and the note
        lines.append("SUMMARY:" + _ics_text(("CHECK BEFORE ACTING: " if warn else "") + f"Deadline: {v.label}"
                                            + "".join(" (time zone not stated)" if m.startswith("time zone not")
                                                      else " (midnight: start or end of the day?)"
                                                      for m in marks
                                                      if m.startswith(("time zone not stated", "midnight")))))
        lines.append("DESCRIPTION:" + _ics_text((f"CHECK BEFORE ACTING: {warn}. Desk paid, sent and opened "
                                                 "nothing; check with the organiser first. " if warn else "")
                                                + "".join(f"{m[0].upper()}{m[1:]}. " for m in marks)
                                                + f"\"{v.quote}\" (source {v.source_id}, zone: {v.zone_note})"))
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(l) for l in lines) + "\r\n"


def problem_questions(issues: Mapping[str, Sequence[SourceIssue]] | None) -> list[tuple[str, list[str]]]:
    """Sources whose calendar data is broken or disagrees with their text (an impossible day,
    an end before the start, a time zone clash): the owner must ask the sender, so each
    becomes a question. Code only, from the input problems."""
    out = []
    for sid in sorted(issues or {}):
        probs = [i.text for i in issues[sid] if i.kind == "problem" and i.text.startswith("calendar:")]
        if probs:
            out.append((sid, probs))
    return out


def questions_markdown(run_id: str, latest: list[RecordVersion],
                       asked: list[tuple[str, str]] = (),
                       issues: Mapping[str, Sequence[SourceIssue]] | None = None,
                       texts: Mapping[str, str] | None = None) -> str | None:
    disputed = [v for v in latest if v.status is RecordStatus.DISPUTED and v.run_id == run_id]
    from_problems = problem_questions(issues)
    if not disputed and not asked and not from_problems:
        return None
    out = [f"# Open questions from run {run_id}", "",
           "The run recorded these questions and moved on. Where sources disagree, no candidate was picked.", ""]
    # A planner question about a disputed record (by its id, or by its source when that
    # source has one disputed record) goes under that record's Q, not a second time below.
    per_source: dict[str, int] = {}
    for v in disputed:
        per_source[v.source_id] = per_source.get(v.source_id, 0) + 1
    placed: set[int] = set()
    for i, v in enumerate(disputed, 1):
        out.append(f"## Q{i}. Which {v.label} is right? ({v.source_id})")
        out.append("")
        for a in _options(v):
            who = f"{a.speaker}: " if a.speaker else ""
            ok = alt_check(a, (texts or {}).get(v.source_id) if texts is not None else None)
            out.append(f"- {show_value(a.value)}: {who}\"{_q(a.quote, 200)}\" ({ok})")
        if v.reason.startswith("ambiguous"):
            out.append(f"- Why Desk asks: {v.reason}. Ask the organiser which reading is meant.")
        for k, (rid, q) in enumerate(asked):
            if k not in placed and (rid == v.record_id or (rid == v.source_id and per_source[rid] == 1)):
                placed.add(k)
                out.append(f"- The planner asks: {_q(q, 400)}")
        out.append("")
    for i, (sid, probs) in enumerate(from_problems, len(disputed) + 1):
        out += [f"## Q{i}. When is the event in {sid}, and in which time zone?", "",
                "Its calendar data is broken or disagrees with its own text, so Desk put no time "
                "from it in the calendar:", ""]
        out += [f"- {_q(p.removeprefix('calendar: '), 300)}" for p in probs]
        out += ["", "Ask the sender for the right date, start, end and time zone before you accept it.", ""]
    rest = [(rid, q) for k, (rid, q) in enumerate(asked) if k not in placed]
    if rest:
        out += ["## Asked by the planner", ""]
        out += [f"- {rid}: {_q(q, 400)}" for rid, q in rest]
        out.append("")
    return "\n".join(out)


def due_within(latest: list[RecordVersion], today: date, days: int = 14) -> list[RecordVersion]:
    """Verified deadlines from today up to ``days`` ahead, soonest first."""
    out = []
    for v in latest:
        if v.status is not RecordStatus.VERIFIED or not v.is_deadline:
            continue
        w = _when(v)
        if w is None:
            continue
        d = w.date() if isinstance(w, datetime) else w
        if 0 <= (d - today).days <= days:
            out.append(v)
    return sorted(out, key=_sort_key)


def _alt_date(value: str | None) -> date | None:
    if not value:
        return None
    w, err = parse_deadline(value)
    if err or w is None:
        return None
    return w.date() if isinstance(w, datetime) else w


def disputed_within(latest: list[RecordVersion], today: date, days: int = 14) -> list[RecordVersion]:
    """Disputed deadlines where any candidate date falls in the window: the owner
    must hear about these too, because the earliest candidate may be the real one."""
    out = []
    for v in latest:
        if v.status is not RecordStatus.DISPUTED or not v.is_deadline:
            continue
        dates = [d for d in (_alt_date(a.value) for a in _options(v)) if d is not None]
        if any(0 <= (d - today).days <= days for d in dates):
            out.append(v)
    return sorted(out, key=lambda v: min((_alt_date(a.value) or date.max for a in _options(v)),
                                         default=date.max))


def note_subject(due: list[RecordVersion], disputed: list[RecordVersion] = ()) -> str:
    """Subject of the owner's note, from counts only, so it states no date of its own."""
    s = f"Deadline Desk: {len(due)} verified deadline(s) due within 14 days"
    if disputed:
        s += f", {len(disputed)} disputed"
    return s


CONTENT_HEADER = "X-Deadline-Desk-Content"


def note_fingerprint(due: list[RecordVersion], disputed: list[RecordVersion] = ()) -> str:
    """What the note tells the owner, as a hash: the records, their status, value and the
    disputed options. Run id, wording of questions and the date of the run are left out, so
    two notes with the same news have the same fingerprint."""
    import hashlib
    facts = sorted([("due", v.record_id, v.status.value, str(v.value)) for v in due] +
                   [("disputed", v.record_id, v.status.value,
                     "|".join(sorted(str(a.value) for a in _options(v)))) for v in disputed])
    return hashlib.sha256(repr(facts).encode("utf-8")).hexdigest()[:16]


def notify_email(to: str, subject: str, due: list[RecordVersion], run_id: str,
                 disputed: list[RecordVersion] = (), questions: dict[str, str] | None = None,
                 flagged: Collection[str] = (),
                 mismatches: Mapping[str, Sequence[Mismatch]] | None = None, issues: int = 0,
                 digest_items: Sequence[tuple[str, list[str]]] | None = None,
                 texts: Mapping[str, str] | None = None, fits: Mapping[str, "Fit"] | None = None) -> str:
    """A plain RFC 5322 message for the owner's sandbox outbox. Never sent anywhere."""
    questions = questions or {}
    texts, fits = texts or {}, fits or {}
    lines = [f"From: Deadline Desk <deadline-desk@localhost>", f"To: {to}",
             f"Subject: {subject}", "MIME-Version: 1.0",
             "Content-Type: text/plain; charset=utf-8", f"X-Deadline-Desk-Run: {run_id}",
             f"{CONTENT_HEADER}: {note_fingerprint(due, disputed)}", ""]
    for head, items in digest_items or ():
        lines.append(f"{head}: " + (str(len(items)) if items else "none"))
        lines += [f"- {i}" for i in items]
    if digest_items:
        lines.append("")
    if due:
        lines += [f"{len(due)} verified deadline(s) in the next 14 days:", ""]
        for v in due:
            w = act_warning(v, flagged, mismatches)
            marks = regional.flags(v, texts.get(v.source_id))
            if v.source_id in fits and fits[v.source_id].status == "does not fit":
                marks.append("does not fit your limits: " + fits[v.source_id].failed[0])
            lines.append(f"- {v.value}  {v.label}  ({v.source_id})" + "".join(f"  [{m}]" for m in marks)
                         + (f"  CHECK BEFORE ACTING: {w}" if w else ""))
        lines.append("")
    if disputed:
        lines += [f"{len(disputed)} DISPUTED deadline(s) that may fall in the next 14 days.",
                  "The sources disagree; Desk did not pick one. Plan for the earliest date until you know:", ""]
        for v in disputed:
            lines.append(f"- DISPUTED: {v.label}  ({v.source_id})")
            for a in _options(v):
                who = f"{a.speaker}: " if a.speaker else ""
                lines.append(f"    {show_value(a.value)}  {who}\"{_q(a.quote, 100)}\"")
            q = questions.get(v.record_id) or f"Which {v.label} is the right one?"
            lines.append(f"    Question: {_q(q, 300)}")
        lines.append("")
    if issues:
        lines += [f"{issues} source(s) had input problems or held instructions Desk did not follow. "
                  "They are listed under \"Problems and flagged instructions per source\" in the brief.", ""]
    lines += ["Every date above is quoted word for word from its source; see the brief."]
    return "\r\n".join(lines) + "\r\n"
