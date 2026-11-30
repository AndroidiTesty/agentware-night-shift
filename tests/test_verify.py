from desk.contracts import Candidate, FieldKind, Source, SourceKind
from desk.verify import check_value, normalize, verify_quote


def src(text, sid="s1"):
    return Source(sid, SourceKind.DOCUMENT, "x.txt", "txt", text, text, "t", "h")


def cand(quote, value=None, field=FieldKind.DEADLINE, sid="s1"):
    return Candidate(field, "submission deadline", value, quote, sid)


PAGE = "Rules\nSubmissions close on “March 3, 2027”,   23:59 UTC.\nEntry is free."


def test_exact_quote_verifies():
    r = verify_quote(cand("Entry is free."), src(PAGE))
    assert r.verified and r.reason == "exact"


def test_whitespace_and_curly_quotes_normalize():
    r = verify_quote(cand('Submissions close on "March 3, 2027", 23:59 UTC'), src(PAGE))
    assert r.verified and r.reason == "normalized"


def test_invented_quote_is_unverified():
    r = verify_quote(cand("Submissions close on March 10, 2027"), src(PAGE))
    assert not r.verified and r.reason == "no text match"


def test_zero_width_characters_do_not_hide_text():
    assert normalize("ig​nore") == "ignore"
    r = verify_quote(cand("entry is free"), src("Entry​ is free"))
    assert r.verified


def test_empty_short_and_foreign_quotes():
    assert verify_quote(cand(""), src(PAGE)).reason == "empty quote"
    assert verify_quote(cand("is"), src(PAGE)).reason == "quote too short"
    assert verify_quote(cand("Entry is free", sid="other"), src(PAGE)).reason == "quote is from another source"


def test_strict_dates():
    assert check_value(cand("x", "2027-03-03")) is None
    assert check_value(cand("x", "2027-03-03T23:59:00Z")) is None
    assert check_value(cand("x", "2027-02-30")) == "invalid date"
    assert check_value(cand("x", "2026-13-07")) == "invalid date"
    assert check_value(cand("x", "20O4-01-01")) == "invalid date"
    assert check_value(cand("x", None)) is None
    assert check_value(cand("x", "25 USD", FieldKind.FEE)) is None


from desk.verify import value_in_quote  # noqa: E402


def vq(value, quote, field=FieldKind.DEADLINE):
    return value_in_quote(Candidate(field, "x", value, quote, "s1"))


def test_value_supported_by_quote():
    assert vq("2027-03-03T23:59:00Z", "Submissions close March 3, 2027, 23:59 UTC.") is None
    assert vq("2027-01-31", "Letter of intent | 31 January 2027") is None
    assert vq("2026-12-10", "Zephyr Summit CFP: until 10 Dec") is None
    assert vq("2026-12-01", "no, the first of December") is None
    assert vq("2027-02-30", "DTSTART;TZID=America/Los_Angeles:20270230T100000") is None
    assert vq("2027-03-03", "deadline 3.3.2027") is None
    assert vq("2027-03-14T23:59:00", "Submissions close at midnight on 14 March 2027.") is None
    assert vq("25 USD", "pay the 25 USD fee", FieldKind.FEE) is None
    assert vq("0 USD", "Entry fee: Free", FieldKind.FEE) is None
    assert vq(None, "Applications open in two weeks.") is None


def test_invented_value_next_to_real_quote_is_caught():
    assert vq("2027-03-10", "Submissions close March 3, 2027") == "value not in quote: date"
    assert vq("2028-03-03", "Submissions close March 3, 2027") == "value not in quote: year"
    assert vq("2027-03-03T18:00:00Z", "Submissions close March 3, 2027, 23:59 UTC") == "value not in quote: time"
    assert vq("2027-02-16", "Please send your sample by Friday.") == "value not in quote: date"
    assert vq("50 USD", "pay the 25 USD fee", FieldKind.FEE) == "value not in quote: amount"
    assert vq("0 USD", "Entry fee: 5 EUR", FieldKind.FEE) == "value not in quote: amount"


from desk.verify import year_problem  # noqa: E402


def test_year_must_come_from_the_source():
    s = src("Offsite on Tuesday 16 February, London time.\nDate: Mon, 23 Nov 2026 09:00 +0000")
    q = "Tuesday 16 February"
    assert year_problem(cand(q, "--02-16"), s) == "year not stated in source"
    assert year_problem(cand(q, "2026-02-16"), s) is None          # 2026 is in the source
    assert year_problem(cand(q, "2027-02-16"), s) == "year not stated in source"
    assert year_problem(cand("Due 4 March 2027", "2027-03-04"), src("Due 4 March 2027")) is None
    assert year_problem(cand(q, "2027-02-16"), src("x DTSTART:20270230T100000 Tuesday 16 February")) is None


def test_year_written_once_at_the_end_of_a_range_holds_for_its_start():
    """Live run 28 Nov, ai-weather-quest: "13th May – 5th August 2027" came back as --05-13
    and stayed unverified. The year at the end of the range is the start's year too."""
    from desk.contracts import Candidate, FieldKind
    from desk.verify import year_from_range

    def val(value, quote):
        return year_from_range(Candidate(field=FieldKind.DEADLINE, label="x", value=value,
                                         quote=quote, source_id="s")).value
    assert val("--05-13", "Forecasts period: 13th May – 5th August 2027") == "2027-05-13"
    assert val("--08-12", "Forecasts period: 12th August – 4th November 2027") == "2027-08-12"
    assert val("--11-12", "12th November – 4th February 2027") == "2026-11-12"   # range over new year
    assert val("--03-01", "March 1 to March 20, 2027") == "2027-03-01"
    assert val("--05-13", "Applications open 13th May.") == "--05-13"      # no range: stays without a year
    assert val("--06-01", "13th May – 5th August 2027") == "--06-01"   # not the start of the range
    assert val("--12-10", "Copper Dev Meetup talks: submit by 10 December") == "--12-10"


def test_range_start_with_the_year_from_the_range_end_is_verified():
    from desk.verify import value_in_quote, year_from_range, year_problem
    text = "Forecasts period: 13th May – 5th August 2027"
    s = src(text)
    raw = Candidate(FieldKind.DEADLINE, "JJA start", "--05-13", text, "s1", date_kind="period")
    assert year_problem(raw, s) == "year not stated in source"        # before: unverified
    c = year_from_range(raw)
    assert verify_quote(c, s).verified
    assert not (year_problem(c, s) or check_value(c) or value_in_quote(c))


def test_space_grouped_thousands_in_the_quote():
    # "36 000" in the source is 36000; the model may write it either way
    assert vq("CZK 36000", "Bid bond: CZK 36 000.", FieldKind.FEE) is None
    assert vq("CZK 36 000", "Bid bond: CZK 36 000.", FieldKind.FEE) is None
    assert vq("EUR 1250", "Fee: EUR 1 250 per team", FieldKind.FEE) is None
    assert vq("EUR 37000", "Bid bond: CZK 36 000.", FieldKind.FEE) is not None
    assert vq("EUR 36000", "Fee: EUR 36 or 000 later", FieldKind.FEE) is not None
