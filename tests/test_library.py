import json
import threading

import pytest

from desk.contracts import FieldKind, Library, RecordStatus, RecordVersion
from desk.library import AppendOnlyLibrary, LibraryError, merge_drafts
from desk.policy import DeskPolicy, PolicyBlocked

RID = "agw:deadline:submission-deadline"


def draft(value, quote, run="run1", status=RecordStatus.VERIFIED, speaker=None, rid=RID):
    return RecordVersion(rid, FieldKind.DEADLINE, "submission deadline", value, quote,
                         rid.split(":")[0], status, "exact", run, "2026-11-28T10:00:00Z",
                         speaker=speaker)


@pytest.fixture
def lib(tmp_path):
    return AppendOnlyLibrary(tmp_path / "library" / "library.jsonl")


def test_implements_protocol(lib):
    assert isinstance(lib, Library)


def test_changed_deadline_keeps_both_versions(lib, tmp_path):
    v1 = lib.append(draft("2026-11-30T18:00:00Z", "Code freeze: Nov 30, 18:00 UTC", run="run1"))
    v2 = lib.append(draft("2026-12-02T18:00:00Z", "Code freeze moved to Dec 2, 18:00 UTC", run="run2"))

    assert (v1.version, v1.prev_version) == (1, None)
    assert (v2.version, v2.prev_version) == (2, 1)
    hist = lib.history(RID)
    assert [v.value for v in hist] == ["2026-11-30T18:00:00Z", "2026-12-02T18:00:00Z"]
    assert lib.latest(RID) == v2

    # The brief can show the change: old -> new for run2.
    (old, new), = lib.changes("run2")
    assert old.value == "2026-11-30T18:00:00Z" and new.value == "2026-12-02T18:00:00Z"
    (none, first), = lib.changes("run1")
    assert none is None and first == v1

    # On disk: two lines, the first one unchanged.
    lines = (tmp_path / "library" / "library.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert RecordVersion.from_dict(json.loads(lines[0])) == v1


def test_reload_from_disk(lib):
    lib.append(draft("2026-11-30", "Nov 30"))
    lib.append(draft("2026-12-02", "Dec 2", run="run2"))
    again = AppendOnlyLibrary(lib.path)
    assert [v.version for v in again.history(RID)] == [1, 2]
    assert len(again.records()) == 1 and again.records()[0].latest.value == "2026-12-02"


def test_same_fact_is_not_stored_twice(lib):
    v1 = lib.append(draft("2026-11-30", "Nov 30"))
    assert lib.append(draft("2026-11-30", "Nov 30", run="run2")) == v1
    assert len(lib) == 1


def test_draft_with_version_is_refused(lib):
    v1 = lib.append(draft("2026-11-30", "Nov 30"))
    with pytest.raises(LibraryError):
        lib.append(v1)


def test_no_method_rewrites_or_removes(lib):
    for name in ("delete", "remove", "update", "overwrite", "set", "replace", "clear", "pop"):
        assert not hasattr(lib, name)


def test_file_is_only_appended(lib):
    lib.append(draft("2026-11-30", "Nov 30"))
    before = lib.path.read_bytes()
    lib.append(draft("2026-12-01", "Dec 1", run="run2"))
    assert lib.path.read_bytes().startswith(before)


def test_broken_line_is_skipped_not_repaired(tmp_path):
    p = tmp_path / "library.jsonl"
    good = draft("2026-11-30", "Nov 30")
    lib = AppendOnlyLibrary(p)
    lib.append(good)
    with p.open("a", encoding="utf-8") as fh:
        fh.write('{"record_id": "trunc')  # torn write, no newline
    lib2 = AppendOnlyLibrary(p)
    assert lib2.problems and len(lib2) == 1
    lib2.append(draft("2026-12-01", "Dec 1", run="run2"))
    text = p.read_text(encoding="utf-8")
    assert '{"record_id": "trunc' in text  # never removed
    assert [v.version for v in AppendOnlyLibrary(p).history(RID)] == [1, 2]


def test_policy_gate(tmp_path):
    pol = DeskPolicy(sandbox=tmp_path / "sb", owner="owner@example.org")
    ok = AppendOnlyLibrary(pol.library_path, policy=pol)
    assert ok.append(draft("2026-11-30", "Nov 30")).version == 1
    bad = AppendOnlyLibrary(tmp_path / "elsewhere.jsonl", policy=pol)
    with pytest.raises(PolicyBlocked):
        bad.append(draft("2026-11-30", "Nov 30"))
    assert not (tmp_path / "elsewhere.jsonl").exists()


def test_concurrent_appends_get_unique_versions(lib):
    def work(i):
        lib.append(draft(f"2026-12-{i + 1:02d}", f"Dec {i + 1}", run=f"run{i}"))
    threads = [threading.Thread(target=work, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    hist = AppendOnlyLibrary(lib.path).history(RID)
    assert [v.version for v in hist] == list(range(1, 21))
    assert [v.prev_version for v in hist] == [None] + list(range(1, 20))


# ---------------------------------------------------------- disputes with N candidates


def test_three_candidates_become_one_disputed_version(lib):
    # Seminar recording: lecture, assistant and slide each give a different date.
    drafts = [
        draft("2026-12-04T12:00", "Friday 4 December, noon", speaker="Lecturer"),
        draft("2026-12-07", "Monday 7 December", speaker="Assistant"),
        draft("2026-12-09T17:00", "Wednesday 9 December 2026, 17:00", speaker="Slide"),
    ]
    merged = merge_drafts(drafts)
    assert merged.status is RecordStatus.DISPUTED
    assert len(merged.alternatives) == 3
    assert [a.speaker for a in merged.alternatives] == ["Lecturer", "Assistant", "Slide"]
    assert "3 candidates" in merged.reason
    stored = lib.append(merged)
    assert stored.version == 1 and len(stored.alternatives) == 3
    assert AppendOnlyLibrary(lib.path).latest(RID).alternatives == stored.alternatives


def test_n_candidates_any_length():
    drafts = [draft(f"2026-12-{d:02d}", f"Dec {d}") for d in range(1, 8)]
    merged = merge_drafts(drafts)
    assert merged.status is RecordStatus.DISPUTED and len(merged.alternatives) == 7


def test_agreeing_candidates_are_not_a_dispute():
    a = draft("2026-12-04", "Friday 4 December", status=RecordStatus.UNVERIFIED)
    b = draft("2026-12-04", "4 December")
    merged = merge_drafts([a, b])
    assert merged.status is RecordStatus.VERIFIED and merged.quote == "4 December"


def test_merge_refuses_mixed_records():
    with pytest.raises(LibraryError):
        merge_drafts([draft("a", "a"), draft("b", "b", rid="x:deadline:other")])
    with pytest.raises(LibraryError):
        merge_drafts([])
