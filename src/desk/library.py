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
import threading
from pathlib import Path
from typing import Iterable

from .contracts import (
    Action, Alternative, Policy, Record, RecordStatus, RecordVersion, utc_now,
)
from .policy import PolicyBlocked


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


def merge_drafts(drafts: Iterable[RecordVersion]) -> RecordVersion:
    """Fold N drafts of one record from one run into a single draft.

    All agree on the value -> the first verified draft (or the first one).
    They disagree -> one ``disputed`` draft listing every candidate in
    ``alternatives`` (any number, not just two). No candidate wins because of
    who said it; the main value is left to the first verified candidate only
    so the record has something to show, and the reason says how many disagree.
    """
    ds = list(drafts)
    if not ds:
        raise LibraryError("merge_drafts needs at least one draft")
    ids = {d.record_id for d in ds}
    if len(ids) != 1:
        raise LibraryError(f"drafts belong to different records: {sorted(ids)}")
    if len(ds) == 1:
        return ds[0]
    values = []
    for d in ds:
        if d.value not in values:
            values.append(d.value)
    verified = [d for d in ds if d.status is RecordStatus.VERIFIED]
    head = verified[0] if verified else ds[0]
    if len(values) == 1:
        return head
    alts = tuple(Alternative(d.value, d.quote, d.speaker, d.status is RecordStatus.VERIFIED)
                 for d in ds)
    return _with(head, status=RecordStatus.DISPUTED, alternatives=alts,
                 reason=f"{len(ds)} candidates disagree ({len(values)} different values)")


__all__ = ["AppendOnlyLibrary", "LibraryError", "merge_drafts"]
