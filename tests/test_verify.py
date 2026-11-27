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
