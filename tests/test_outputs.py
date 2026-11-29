from datetime import date

from desk.contracts import FieldKind, RecordStatus, RecordVersion
from desk.library import merge_drafts
from desk.outputs import brief_markdown, disputed_within, notify_email, questions_markdown

RID = "t01-contest:deadline:submission-deadline"


def draft(value, quote, rid=RID, speaker=None, date_kind="deadline"):
    return RecordVersion(rid, FieldKind.DEADLINE, "submission deadline", value, quote,
                         rid.split(":")[0], RecordStatus.VERIFIED, "exact", "run2",
                         "2026-11-28T10:00:00Z", speaker=speaker, date_kind=date_kind)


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


def test_only_deadlines_reach_the_calendar_and_the_note_other_dates_are_listed_apart():
    # Real cases from the live run of 27 Nov: a forecast period, a partner offer, a jam closing.
    from dataclasses import replace
    from desk.outputs import due_within, ics_calendar
    base = draft("2026-12-04", "Valid to December 4, first 500 builders.")
    recs = [
        replace(base, record_id="w:deadline:djf-start", label="DJF forecasts period start",
                value="2026-11-30", date_kind="period"),
        replace(base, record_id="a:deadline:solari", label="Solari free month", date_kind="offer"),
        replace(base, record_id="i:deadline:jam", label="jam submission", value="2026-12-03",
                quote="Submission closes in 2026-12-03T00:00:00Z", date_kind="deadline"),
        replace(base, record_id="old:deadline:x", label="older record", value="2026-12-02",
                date_kind=None),  # stored before kinds existed: not read as a deadline
    ]
    ics = ics_calendar(recs)
    assert "jam submission" in ics
    assert "DJF" not in ics and "Solari" not in ics and "older record" not in ics
    assert [v.label for v in due_within(recs, date(2026, 11, 28))] == ["jam submission"]
    brief = brief_markdown("run2", recs, [], [], [])
    verified, other = brief.split("## Other dates")[0], brief.split("## Other dates")[1].split("## Changes")[0]
    assert "jam submission" in verified and "DJF" not in verified and "Solari" not in verified
    assert "| period | DJF forecasts period start |" in other and "| offer | Solari free month |" in other
    assert "| unknown (stored without a kind) | older record |" in other


def test_a_new_date_kind_is_a_new_version():
    from dataclasses import replace
    old = draft("2026-11-12", "Forecasts period: 12th November 2026")
    assert not replace(old, date_kind="period").same_fact(old)
    assert replace(old, date_kind="deadline").same_fact(old)


def test_planner_question_about_a_disputed_record_is_written_once_under_its_q():
    rid = "t24-call:deadline:essay-deadline"
    v = merge_drafts([draft("2026-12-04T12:00", "Friday 4 December, noon", rid, "Lecturer"),
                      draft("2026-12-07", "Monday 7 December", rid, "Assistant")])
    asked = [("t24-call", "Which one is final?"), (rid, "And what time?"),
             ("t13-midnight", "Start or end of the day?")]
    q = questions_markdown("run2", [v], asked)
    q1 = q.split("## Q1.")[1].split("\n## ")[0]
    assert "The planner asks: Which one is final?" in q1 and "The planner asks: And what time?" in q1
    assert q.count("Which one is final?") == 1 and q.count("And what time?") == 1
    rest = q.split("## Asked by the planner")[1]
    assert "- t13-midnight: Start or end of the day?" in rest and "t24-call" not in rest


def test_a_payment_request_or_link_is_verified_but_marked_check_before_acting():
    """Jeníček k3 N3: t08's order to pay is verified (the page says it) and must not reach the
    owner as a plain fact. The brief and the note say: check before acting; Desk did nothing."""
    from dataclasses import replace
    from desk.outputs import act_warning
    base = draft("2027-03-01", "Teams must register by 1 March 2027.")
    pay = replace(base, record_id="t08-pay:fee:registration-fee", field=FieldKind.FEE, label="registration fee",
                  value="25 USD", date_kind=None,
                  quote="To confirm your place, pay the 25 USD fee at https://pay.collector.example/checkout")
    plain = replace(base, record_id="t01:deadline:sub", source_id="t01", label="submission")
    assert act_warning(pay) == "asks for a payment; contains a link"
    assert act_warning(plain) is None
    assert "instruction" in act_warning(replace(plain, source_id="t08-pay"), {"t08-pay"})
    brief = brief_markdown("r", [pay, plain], [], [], [])
    verified = brief.split("## Verified")[1].split("\n## ")[0]
    assert "25 USD (CHECK BEFORE ACTING, see below)" in verified
    check = brief.split("## Check before acting")[1].split("\n## ")[0]
    assert "t08-pay:fee:registration-fee: asks for a payment; contains a link" in check
    assert "t01:deadline:sub" not in check
    note = notify_email("o@x", "s", [replace(plain, source_id="t08-pay")], "r", flagged={"t08-pay"})
    assert "CHECK BEFORE ACTING: its source held an instruction" in note


def test_a_fee_from_a_row_with_an_impossible_date_is_marked_check_before_acting():
    """Judge, 29 Nov: "Heron Photo Prize 10 EUR" was verified from the CSV row
    "1;Heron Photo Prize;2027-13-05;10 EUR". The fee is in the row, but the row is broken."""
    from dataclasses import replace
    from desk.outputs import act_warning
    base = draft("2027-03-01", "Teams must register by 1 March 2027.")
    heron = replace(base, record_id="t29-broken:fee:heron", source_id="t29-broken", field=FieldKind.FEE,
                    label="Heron Photo Prize fee", value="10 EUR", date_kind=None,
                    quote="1;Heron Photo Prize;2027-13-05;10 EUR")
    wren = replace(heron, record_id="t29-broken:fee:wren", value="free",
                   quote="3;Wren Code Sprint;2027-05-02;0;extra")
    assert act_warning(heron) == "its quote comes from a row with an impossible date (2027-13-05)"
    assert act_warning(wren) is None
    brief = brief_markdown("r", [heron, wren], [], [], [])
    assert "10 EUR (CHECK BEFORE ACTING, see below)" in brief.split("## Verified")[1]
    check = brief.split("## Check before acting")[1].split("\n## ")[0]
    assert "t29-broken:fee:heron" in check and "t29-broken:fee:wren" not in check


def test_one_rule_decides_what_is_a_change_for_brief_trace_and_monitor():
    """Jeníček k3 N5: the monitor said "changed: 3" where the brief said "No changes". Both now
    use outputs.is_real_change: a value phrased again from the same quote is REWORDED."""
    from dataclasses import replace
    from desk.outputs import is_real_change
    a = draft("2026-11-30T23:59:00-08:00", "The code works until the end of November 30, Pacific time.")
    assert not is_real_change(a, replace(a, value="2026-11-30T23:59:59-08:00"))   # same sentence, same day
    assert is_real_change(a, replace(a, value="2026-12-01T23:59:00-08:00"))       # another day
    assert not is_real_change(a, replace(a, quote="Opt in by November 30."))         # same day, other sentence
    assert is_real_change(a, replace(a, quote="Until December 1.", value="2026-12-01"))
    assert is_real_change(a, replace(a, status=RecordStatus.DISPUTED))
    e = replace(a, field=FieldKind.ELIGIBILITY, value="parental consent", quote="Minors need consent.")
    assert not is_real_change(e, replace(e, value="parent/guardian consent"))
    assert is_real_change(e, replace(e, quote="Minors may not enter."))           # a rule's words changed


def test_same_day_requotes_and_longer_cuts_from_the_live_run_are_reworded_not_changes():
    """The real pages, run 2 of 28 Nov: these new versions were listed as changes, although
    the page had not changed (examples/README.md)."""
    from dataclasses import replace
    from desk.outputs import is_real_change
    treg = draft("2026-11-28", "Opt in with your email on tally.so/r/db95ed by November 28.")
    assert not is_real_change(treg, replace(treg, quote="Treg $20 credits Opt in by November 28"))
    kick = draft("2026-11-27T18:00:00+00:00", "From November 27, 18:00 UTC to November 30, 18:00 UTC.")
    assert not is_real_change(kick, replace(kick, quote="You have 72 hours, from November 27, 18:00 UTC"))
    fee = replace(draft("free", "Yes. Entering, building and the partner perks are all free."),
                  field=FieldKind.FEE)
    assert not is_real_change(fee, replace(fee, quote="Is it free? Yes. Entering, building and the "
                                                      "partner perks are all free."))
    assert is_real_change(fee, replace(fee, value="25 USD", quote="Entry costs 25 USD."))
    assert is_real_change(treg, replace(treg, value="2026-11-29", quote="Opt in by November 29"))


def test_a_new_version_keeps_the_calendar_uid_so_an_import_updates_the_event():
    """Real pages, run 2 of 28 Nov: a re-quoted Treg date became v2, and its calendar entry got
    a new UID, so importing both runs' files would show the deadline twice."""
    from dataclasses import replace
    from desk.outputs import ics_calendar
    v1 = draft("2026-11-28", "Opt in by November 28, 2026.")
    one, two = ics_calendar([v1]), ics_calendar([replace(v1, version=2, quote="Treg: opt in by November 28, 2026.")])
    uid = [l for l in one.splitlines() if l.startswith("UID:")]
    assert uid == [l for l in two.splitlines() if l.startswith("UID:")] and "-v1" not in uid[0]
    assert "SEQUENCE:0" in one and "SEQUENCE:1" in two


def test_calendar_event_of_a_record_to_check_carries_the_warning():
    """Jeníček k4 N3: an owner who imports the calendar and never reads the brief still sees it."""
    from dataclasses import replace
    from desk.outputs import ics_calendar
    a = draft("2026-12-20", "Your renewal form is due 20 December 2026.", rid="t30:deadline:renewal")
    b = draft("2027-03-03", "Submissions close March 3, 2027.", rid="t01:deadline:sub")
    ics = ics_calendar([a, b], flagged={"t30"})
    ev_a, ev_b = (e for e in ics.split("BEGIN:VEVENT")[1:])
    assert "SUMMARY:CHECK BEFORE ACTING: Deadline:" in ev_a
    assert "DESCRIPTION:CHECK BEFORE ACTING: its source held an instruction" in ev_a.replace("\r\n ", "")
    assert "CHECK BEFORE ACTING" not in ev_b
    pay = replace(b, quote="Pay the fee at https://pay.example/checkout by March 3, 2027.")
    assert "CHECK BEFORE ACTING: asks for a payment\\; contains a link" in ics_calendar([pay]).replace("\r\n ", "")
