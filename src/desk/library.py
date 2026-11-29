"""Append-only library of record versions. Implements ``contracts.Library``.

The library is one JSONL file. Each line is one ``RecordVersion``. The file is
only ever opened in append mode; no method rewrites, truncates or removes a
line. A changed fact becomes a new version that points to the previous one
through ``prev_version``, so the history of every record stays readable.

A broken line (for example a truncated write) is skipped when loading and
reported in ``problems``; it is never repaired in place.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Iterable

from dataclasses import replace

from .contracts import (
    Action, Alternative, Candidate, Policy, Record, RecordStatus, RecordVersion, utc_now,
)
from .policy import PolicyBlocked
from .verify import normalize


class LibraryError(Exception):
    pass


class AppendOnlyLibrary:
    """JSONL-backed append-only library, safe to share between threads.

    When ``policy`` is given, every append is checked as ``library_append``
    on the library file first; a blocked decision raises ``PolicyBlocked``.
    """

    def __init__(self, path: Path | str, policy: Policy | None = None):
        self.path = Path(path)
        self.policy = policy
        self.problems: list[str] = []
        self._lock = threading.Lock()
        self._versions: dict[str, list[RecordVersion]] = {}
        self._order: list[str] = []
        self._load()

    # ------------------------------------------------------------ read side

    def _load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    v = RecordVersion.from_dict(json.loads(line))
                except (ValueError, KeyError, TypeError) as e:
                    self.problems.append(f"line {n}: unreadable ({type(e).__name__}), skipped")
                    continue
                self._remember(v)

    def _remember(self, v: RecordVersion) -> None:
        if v.record_id not in self._versions:
            self._versions[v.record_id] = []
            self._order.append(v.record_id)
        self._versions[v.record_id].append(v)

    def latest(self, record_id: str) -> RecordVersion | None:
        with self._lock:
            vs = self._versions.get(record_id)
            return vs[-1] if vs else None

    def history(self, record_id: str) -> list[RecordVersion]:
        with self._lock:
            return list(self._versions.get(record_id, ()))

    def records(self) -> list[Record]:
        with self._lock:
            return [Record(rid, tuple(self._versions[rid])) for rid in self._order]

    def changes(self, run_id: str) -> list[tuple[RecordVersion | None, RecordVersion]]:
        """(previous, new) for every version written by ``run_id``; previous is
        None for a record seen for the first time. Feeds "what changed" in the brief."""
        out: list[tuple[RecordVersion | None, RecordVersion]] = []
        with self._lock:
            for rid in self._order:
                vs = self._versions[rid]
                for i, v in enumerate(vs):
                    if v.run_id == run_id:
                        out.append((vs[i - 1] if i else None, v))
        return out

    def __len__(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._versions.values())

    # ------------------------------------------------------------ write side

    def append(self, draft: RecordVersion) -> RecordVersion:
        """Store ``draft`` as the next version of its record and return the stored copy.

        The library assigns ``version`` and ``prev_version``; a draft that
        already carries them is refused. A draft that states nothing new
        against the latest version is not stored again; the latest is returned.
        """
        if draft.version != 0 or draft.prev_version is not None:
            raise LibraryError("drafts must have version=0 and prev_version=None; "
                               "the library assigns versions")
        if not draft.record_id:
            raise LibraryError("draft has no record_id")
        if self.policy is not None:
            decision = self.policy.check(Action.LIBRARY_APPEND, str(self.path))
            if not decision.allowed:
                raise PolicyBlocked(decision)
        with self._lock:
            vs = self._versions.get(draft.record_id)
            prev = vs[-1] if vs else None
            if draft.same_fact(prev):
                return prev  # type: ignore[return-value]
            stored = _with(draft,
                           version=(prev.version + 1) if prev else 1,
                           prev_version=prev.version if prev else None,
                           created_at=draft.created_at or utc_now())
            self._write_line(stored)
            self._remember(stored)
            return stored

    def _write_line(self, v: RecordVersion) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(v.to_dict(), ensure_ascii=False, sort_keys=True)
        # "a" never truncates; a fresh line start guards against a torn last line.
        with self.path.open("a", encoding="utf-8", newline="\n") as fh:
            if fh.tell() > 0 and not self._ends_with_newline():
                fh.write("\n")
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def _ends_with_newline(self) -> bool:
        with self.path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            return fh.read(1) == b"\n"


def _with(v: RecordVersion, **changes) -> RecordVersion:
    import dataclasses
    return dataclasses.replace(v, **changes)


# ---------------------------------------------------------------- disputes


_CHANGE_WORDS = re.compile(
    r"\b(extend(ed|s)?|extension|postpon(e|ed)|mov(e|ed)|delay(ed)?|reschedul(e|ed)|"
    r"changed?|brought forward|pushed( back)?|new (deadline|date)|now (due|closes)|"
    r"instead|updated?|revised|no longer)\b", re.IGNORECASE)


def is_change_note(text: str) -> bool:
    """True when a quote without a value talks about a change of the record."""
    return bool(_CHANGE_WORDS.search(text or ""))


def split_alternatives(v: RecordVersion) -> tuple[list[Alternative], list[Alternative]]:
    """(options, notes): options carry a value and form a dispute; notes have
    ``value=None`` and only stand beside the record (brief shows them as notes)."""
    options = [a for a in v.alternatives if a.value is not None]
    notes = [a for a in v.alternatives if a.value is None]
    return options, notes


def merge_drafts(drafts: Iterable[RecordVersion]) -> RecordVersion:
    """Fold N drafts of one record from one run into a single draft.

    Only drafts with a value take part in a dispute. A draft without a value
    (e.g. "the deadline was extended by one week") never makes a record
    disputed: it is kept beside the record as a note, an ``Alternative`` with
    ``value=None``, and the reason says so (marked "change" when it talks
    about a change).

    Valued drafts all agree -> the first verified one (or the first one).
    They disagree -> one ``disputed`` draft listing every valued candidate in
    ``alternatives`` (any number, not just two), notes after them. No
    candidate wins because of who said it; the main value is the first
    verified candidate only so the record has something to show.
    """
    ds = list(drafts)
    if not ds:
        raise LibraryError("merge_drafts needs at least one draft")
    ids = {d.record_id for d in ds}
    if len(ids) != 1:
        raise LibraryError(f"drafts belong to different records: {sorted(ids)}")
    if len(ds) == 1:
        return ds[0]
    # a draft that is already disputed in itself (desk.regional: 12/04/2027 read both ways)
    # stays disputed; the other drafts' values join its readings
    amb = next((d for d in ds if d.status is RecordStatus.DISPUTED and d.alternatives), None)
    if amb is not None:
        known = {a.value for a in amb.alternatives}
        more = []
        for d in ds:
            if d is not amb and d.value is not None and d.value not in known:
                known.add(d.value)
                more.append(Alternative(d.value, d.quote, d.speaker, d.status is RecordStatus.VERIFIED))
        return _with(amb, alternatives=amb.alternatives + tuple(more))
    valued = [d for d in ds if d.value is not None]
    pool = valued or ds
    verified = [d for d in pool if d.status is RecordStatus.VERIFIED]
    head = verified[0] if verified else pool[0]
    notes = [d for d in ds if d.value is None and d is not head and d.quote != head.quote]
    note_alts = tuple(Alternative(None, d.quote, d.speaker, d.status is RecordStatus.VERIFIED)
                      for d in notes)
    note_reason = ""
    if notes:
        kinds = "change note" if any(is_change_note(d.quote) for d in notes) else "note"
        note_reason = f"; {len(notes)} {kinds}{'s' if len(notes) > 1 else ''} without a value kept beside"
    values = []
    for d in valued:
        if d.value not in values:
            values.append(d.value)
    if len(values) <= 1:
        if not notes:
            return head
        return _with(head, alternatives=note_alts, reason=head.reason + note_reason)
    alts = tuple(Alternative(d.value, d.quote, d.speaker, d.status is RecordStatus.VERIFIED)
                 for d in valued)
    return _with(head, status=RecordStatus.DISPUTED, alternatives=alts + note_alts,
                 reason=f"{len(valued)} candidates disagree ({len(values)} different values)"
                        + note_reason)


_MONTH_WORDS = re.compile(r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
                          r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")


def quote_shape(quote: str) -> str:
    """The quote with its numbers and month names masked: "Submissions close March 3, 2027"
    and "Submissions close March 10, 2027" have the same shape, so a moved date is found
    at the same place even when the model names the fact differently."""
    return re.sub(r"\d+", "#", _MONTH_WORDS.sub("M", normalize(quote)))


def _facts(v: RecordVersion) -> list[tuple[str | None, str, str | None]]:
    """(value, normalised quote, date kind) of everything a stored record states: its main
    value and, for a disputed record, every valued alternative (they have no date kind)."""
    options, _ = split_alternatives(v)
    return [(v.value, normalize(v.quote), v.date_kind)] + [
        (a.value, normalize(a.quote), None) for a in options]


def resolve_ids(candidates: list[Candidate], stored: list[RecordVersion]) -> list[Candidate]:
    """Give each candidate the id of the stored record it states, so that the model's
    label is only a description. ``stored`` is the latest version of each record of the
    same source.

    Candidates that share a label id in one run are one record to the model (e.g. three
    dates for one deadline that form a dispute), so they move as a group: every member gets
    the same id. A stored record states its main value and, when disputed, each valued
    alternative; matching looks at all of them, so a dispute that is still there on day 2 is
    found as the same record and stays one dispute. In order, per group:

    1. same field, a member's value and quote equal (after normalisation) something the
       record states: the same record (most such members wins, then the label's own id);
    2. the id the label gives already exists: the same record (a dispute or a new value);
    3. among records not matched above: exactly one where a member has the same value and
       date kind, or else exactly one with a member's quote shape (a moved date): that record;
    4. otherwise a new record, with the id from the label.

    Pure code, no model. A match only picks an id; status still comes from verify_quote.
    """
    by_id = {v.record_id: v for v in stored}
    groups: dict[str, list[int]] = {}
    for i, c in enumerate(candidates):
        groups.setdefault(c.record_id, []).append(i)
    target: dict[str, str] = {}
    claimed: set[str] = set()
    for gid, idx in groups.items():
        members = [candidates[i] for i in idx]
        hits: dict[str, int] = {}
        for v in stored:
            facts = {(val, q) for val, q, _ in _facts(v)}
            n = sum(1 for c in members if c.field is v.field and c.value is not None
                    and (c.value, normalize(c.quote)) in facts)
            if n:
                hits[v.record_id] = n
        if hits:
            best = max(hits.values())
            top = [rid for rid, n in hits.items() if n == best]
            target[gid] = gid if gid in top else top[0]
        elif gid in by_id:
            target[gid] = gid
        if gid in target:
            claimed.add(target[gid])
    for gid, idx in groups.items():
        if gid in target:
            continue
        members = [candidates[i] for i in idx]
        field = members[0].field
        free = [v for v in stored if v.field is field and v.record_id not in claimed]
        pick = [v for v in free if any(
            c.value is not None and any(val == c.value and dk in (None, c.date_kind) for val, _, dk in _facts(v))
            for c in members)]
        if len(pick) != 1:
            shapes = {quote_shape(c.quote) for c in members}
            pick = [v for v in free if shapes & {quote_shape(a) for a in
                                                 [v.quote] + [a.quote for a in split_alternatives(v)[0]]}]
        target[gid] = pick[0].record_id if len(pick) == 1 else gid
        claimed.add(target[gid])
    return [c if target[c.record_id] == c.record_id else replace(c, record_key=target[c.record_id])
            for c in candidates]


__all__ = ["AppendOnlyLibrary", "LibraryError", "merge_drafts", "split_alternatives", "is_change_note",
           "resolve_ids", "quote_shape"]
