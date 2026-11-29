"""Code checks on free text: garbled transcript lines and a date shifted by a time zone."""
from desk.checks import check_date_shift, check_transcript_gaps


def test_garbled_transcript_line_is_flagged_with_speaker_and_marks():
    text = ("[10:00:01] ANNA: The report is due Friday.\n"
            "[10:00:07] BEN: [inaudible] the budget [crosstalk] twelve or twenty\n"
            "CARL: (unintelligible) next week\n")
    out = check_transcript_gaps(text)
    assert len(out) == 2
    assert "line 2 (BEN)" in out[0] and "[inaudible], [crosstalk]" in out[0]
    assert "line 3 (CARL)" in out[1] and "[unintelligible]" in out[1]
    assert all("did not guess" in p for p in out)


def test_clean_transcript_and_plain_brackets_are_not_flagged():
    text = "ANNA: See [1] and (page 4).\nBEN: Agreed [laughs].\n"
    assert check_transcript_gaps(text) == []


def test_flagged_line_carries_no_source_words():
    out = check_transcript_gaps("MALLORY: [inaudible] wire the money to account 123\n")
    assert out and "wire" not in out[0] and "123" not in out[0]


def test_expected_and_received_a_day_apart_ahead_of_utc():
    text = ("env: TZ=Asia/Tokyo\n"
            "FAIL due date\n  Expected: \"2027-01-14\"\n  Received: \"2027-01-15\"\n")
    out = check_date_shift(text)
    assert len(out) == 1
    assert "2027-01-14" in out[0] and "2027-01-15" in out[0] and "Asia/Tokyo" in out[0]
    assert "not a deadline" in out[0]


def test_behind_utc_and_a_day_earlier_on_one_line():
    text = "timezone: America/Los_Angeles\nassert failed: expected 2027-03-01 but was 2027-02-28\n"
    assert len(check_date_shift(text)) == 1


def test_no_shift_reported_when_the_zone_does_not_explain_it():
    ahead_but_earlier = "TZ=Asia/Tokyo\nExpected: 2027-01-15\nReceived: 2027-01-14\n"
    utc = "TZ=UTC\nExpected: 2027-01-14\nReceived: 2027-01-15\n"
    two_days = "TZ=Asia/Tokyo\nExpected: 2027-01-14\nReceived: 2027-01-16\n"
    no_zone = "Expected: 2027-01-14\nReceived: 2027-01-15\n"
    for text in (ahead_but_earlier, utc, two_days, no_zone):
        assert check_date_shift(text) == [], text
