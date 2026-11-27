from datetime import date

from desk.contracts import FieldKind, RecordStatus, RecordVersion
from desk.library import merge_drafts
from desk.outputs import brief_markdown, disputed_within, notify_email, questions_markdown

RID = "t01-contest:deadline:submission-deadline"


def draft(value, quote, rid=RID, speaker=None):
    return RecordVersion(rid, FieldKind.DEADLINE, "submission deadline", value, quote,
                         rid.split(":")[0], RecordStatus.VERIFIED, "exact", "run2",
                         "2026-11-28T10:00:00Z", speaker=speaker)


def test_change_note_shows_beside_verified_record_in_brief():
    v = merge_drafts([draft("2027-03-10T23:59:00+00:00", "Submissions close March 10, 2027, 23:59 UTC."),
                      draft(None, "Update: the deadline was extended by one week.")])
    brief = brief_markdown("run2", [v], [], [], [])
    assert v.status is RecordStatus.VERIFIED
    assert f'- {RID}: change note, "Update: the deadline was extended by one week." (no date stated)' in brief
    disputed_part = brief.split("## Disputed")[1].split("##")[0]
    assert "None." in disputed_part
    assert "None (" not in brief
    assert questions_markdown("run2", [v]) is None


def test_disputed_and_questions_list_only_candidates_with_a_value():
    rid = "t24-call:deadline:essay-deadline"
    v = merge_drafts([draft("2026-12-04T12:00", "Friday 4 December, noon", rid, "Lecturer"),
                      draft("2026-12-07", "Monday 7 December", rid, "Assistant"),
                      draft(None, "the date was moved again, I think", rid, "Student")])
    assert v.status is RecordStatus.DISPUTED
    brief = brief_markdown("run2", [v], [], [], [])
    line = next(l for l in brief.splitlines() if l.startswith(f"- {rid}: 2026"))
    assert "None" not in line and "moved again" not in line
    assert f"- {rid}: change note, Student: " in brief  # the note still stands beside

    q = questions_markdown("run2", [v])
    assert "None" not in q and "moved again" not in q
    assert q.count("\n- ") == 2

    mail = notify_email("owner@example.org", "brief", [], "run2", disputed=[v])
    assert "None" not in mail and "no date" not in mail and "moved again" not in mail
    assert disputed_within([v], date(2026, 11, 28)) == [v]
