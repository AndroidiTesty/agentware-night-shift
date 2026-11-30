"""General checks added after a blind-written held-out set (30 Nov): facts that only
reader-hidden text states, a TOTAL row in any column, a numeric date the model could not
read, and questions that offer dates the source never states. Examples here are new and
invented; none comes from the held-out files."""
from desk.checks import check_hidden_facts
from desk.consistency import check as check_sums
from desk.contracts import Candidate, FieldKind
from desk.readers import build_source
from desk import regional


def _src(text, media="html", sid="t"):
    return build_source(sid, f"{sid}.{media}", text.encode(), media)


def test_class_hidden_fee_that_the_page_does_not_show_is_a_problem():
    html = ("<style>.old{visibility:hidden}</style><p>Entry is free of charge.</p>"
            "<div class='old'><p>Entry fee: €40 per team.</p></div>")
    src = _src(html)
    probs = [p for p in src.problems if p.startswith("hidden text:")]
    assert probs and "€40" in probs[0] and "css-class-hidden" in probs[0]
    assert "€40" not in src.text  # extraction never sees it


def test_hidden_text_that_repeats_the_visible_facts_is_not_a_problem():
    html = ("<p>Deadline 2027-05-14, fee $20.</p>"
            "<span hidden>Deadline 2027-05-14, fee $20.</span>")
    assert not [p for p in _src(html).problems if p.startswith("hidden text:")]


def test_comment_and_alt_text_are_not_reader_hidden_content():
    from desk.contracts import HiddenSpan
    assert check_hidden_facts("Fee: none", [HiddenSpan("html-comment", "fee £10"),
                                            HiddenSpan("img-alt", "due 1 June 2027")]) == []


def test_total_row_labelled_in_a_middle_column_is_checked():
    csv = ("ref,part,cost,comment\n"
           "XY-12,a,100,\nXY-12,b,250,up to 50% of total\nXY-12,TOTAL,400,\n")
    probs = [m.problem for m in check_sums(csv, csv, "csv")]
    assert any("400" in p and "350" in p for p in probs), probs
    assert not any("XY" in p for p in probs)  # an id column is not summed


def test_total_row_that_adds_up_is_quiet():
    csv = "ref,part,cost\nQ-1,a,100\nQ-1,b,250\nQ-1,Total,350\n"
    assert check_sums(csv, csv, "csv") == []


def _cand(quote, value="--"):
    return Candidate(field=FieldKind.DEADLINE, label="closing date", value=value, quote=quote,
                     source_id="t")


def test_unreadable_model_value_gives_both_readings_from_the_quote():
    src = _src("Closes 07/08/2027 at noon.", "txt")
    rev = regional.read_quote_date(_cand("Closes 07/08/2027 at noon."), src)
    assert rev is not None and rev.ambiguous
    assert {a.value for a in rev.alternatives} == {"2027-08-07", "2027-07-08"}


def test_only_one_real_reading_is_taken_by_code():
    src = _src("Closes 25/08/2027.", "txt")
    rev = regional.read_quote_date(_cand("Closes 25/08/2027."), src)
    assert rev is not None and rev.value == "2027-08-25" and not rev.ambiguous


def test_question_offering_a_date_the_source_never_states_is_named():
    text = "Applications close 06/02/2027."
    assert regional.question_dates_unsupported("Is it 6 February or 9 March?", text) == ["9 March"]
    assert regional.question_dates_unsupported("Is it 6 February or 2 June?", text) == []
