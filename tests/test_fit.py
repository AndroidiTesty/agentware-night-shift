"""Owner's limits (desk.fit) and the weekly digest at the top of the brief and the note."""
import json
from datetime import date

import pytest

from desk.contracts import FieldKind, RecordStatus, RecordVersion
from desk.fit import FitRules, judge, load_fit, parse_money
from desk.outputs import brief_markdown, digest, notify_email


def rec(sid, field, value, quote, label="x", status=RecordStatus.VERIFIED, kind=None):
    return RecordVersion(record_id=f"{sid}:{field.value}:{label}", field=field, label=label, value=value,
                         quote=quote, source_id=sid, status=status, reason="exact", run_id="r",
                         created_at="", date_kind=kind)


RULES = FitRules.from_dict({"max_fee": ["20 EUR", "20 USD"], "min_amount": "5000 EUR",
                            "must_not_include": ["students"], "must_include": ["companies"],
                            "locations": ["Europe", "worldwide"]})


def test_parse_money():
    assert str(parse_money("25 USD")) == "25 USD"
    assert str(parse_money("€1,200.00")) == "1200 EUR"
    assert parse_money("free").amount == 0
    assert parse_money("EUR 1.234") is None  # ambiguous: desk.regional asks about it


def test_each_limit_fails_with_the_quote_as_reason():
    recs = [rec("a", FieldKind.FEE, "25 USD", "Entry fee: 25 USD."),
            rec("b", FieldKind.ELIGIBILITY, "students", "Open to students and companies in Europe."),
            rec("c", FieldKind.ELIGIBILITY, "residents", "Open only to residents of Canada; companies welcome."),
            rec("d", FieldKind.ELIGIBILITY, "anyone", "Open to anyone in Europe."),
            rec("e", FieldKind.ELIGIBILITY, "2000 EUR", "Prize: 2,000 EUR", label="prize amount"),
            rec("e", FieldKind.ELIGIBILITY, "companies", "Companies worldwide may enter.")]
    fits = judge(recs, RULES)
    assert fits["a"].status == "does not fit" and "25 USD is above your limit 20 USD" in fits["a"].failed[0]
    assert fits["b"].status == "does not fit" and '"Open to students and companies in Europe."' in fits["b"].failed[0]
    assert fits["c"].status == "does not fit" and any("limited to a place" in f for f in fits["c"].failed)
    assert fits["d"].status == "does not fit" and 'does not say "companies"' in fits["d"].failed[0]
    assert fits["e"].status == "does not fit" and "below your minimum 5000 EUR" in fits["e"].failed[0]


def test_fitting_unjudged_and_unverified():
    ok = [rec("f", FieldKind.FEE, "5 EUR", "Fee 5 EUR"),
          rec("f", FieldKind.ELIGIBILITY, "companies", "Small companies worldwide.")]
    fits = judge(ok + [rec("g", FieldKind.DEADLINE, "2027-01-01", "Due 1 January 2027", kind="deadline"),
                       rec("h", FieldKind.FEE, "500 USD", "Fee 500 USD", status=RecordStatus.UNVERIFIED),
                       rec("i", FieldKind.FEE, "30 GBP", "Fee: £30")], RULES)
    assert fits["f"].status == "fits"
    assert fits["g"].status == "not judged"
    assert fits["h"].status == "not judged"  # only verified records are judged
    assert fits["i"].status == "not judged" and "no limit set in GBP" in fits["i"].unjudged[0]


def test_unknown_key_and_bad_amount_are_refused_clearly(tmp_path):
    with pytest.raises(ValueError, match="unknown key"):
        FitRules.from_dict({"max_fees": 3})
    with pytest.raises(ValueError, match="max_fee"):
        FitRules.from_dict({"max_fee": "cheap"})
    (tmp_path / "limits.json").write_text(json.dumps({"max_fee": "10 EUR"}), encoding="utf-8")
    (tmp_path / "sources.json").write_text(json.dumps({"sources": [], "fit": "limits.json"}), encoding="utf-8")
    assert str(load_fit(tmp_path / "sources.json").max_fee[0]) == "10 EUR"


def test_brief_sorts_fitting_sources_first_and_marks_the_others():
    recs = [rec("a", FieldKind.DEADLINE, "2027-01-01", "Due 1 January 2027", kind="deadline"),
            rec("a", FieldKind.FEE, "25 USD", "Entry fee: 25 USD."),
            rec("b", FieldKind.DEADLINE, "2027-06-01", "Due 1 June 2027", kind="deadline"),
            rec("b", FieldKind.FEE, "5 EUR", "Entry fee: 5 EUR.")]
    fits = judge(recs, RULES)
    brief = brief_markdown("r", recs, [], [], [], today=date(2026, 12, 1), fits=fits, fit_rules=RULES)
    table = brief.split("## Verified")[1].split("## Fit with your limits")[0]
    assert table.index("| b |") < table.index("| a |")
    assert "2027-01-01 (DOES NOT FIT your limits, see below)" in table
    assert "- a does not fit: fee 25 USD is above your limit 20 USD: \"Entry fee: 25 USD.\"" in brief


def test_digest_lists_the_week_and_the_month_from_verified_deadlines_only():
    today = date(2026, 12, 1)
    recs = [rec("a", FieldKind.DEADLINE, "2026-12-03", "Due 3 December 2026", label="soon", kind="deadline"),
            rec("b", FieldKind.DEADLINE, "2026-12-20", "Due 20 December 2026", label="later", kind="deadline"),
            rec("c", FieldKind.DEADLINE, "2026-12-04", "Due 4 December 2026", label="unverified",
                status=RecordStatus.UNVERIFIED, kind="deadline"),
            rec("d", FieldKind.DEADLINE, "2026-12-05", "Opens 5 December 2026", label="start", kind="start"),
            rec("e", FieldKind.DEADLINE, "2027-02-01", "Due 1 February 2027", label="far", kind="deadline"),
            rec("f", FieldKind.DEADLINE, "2026-12-02T17:00:00", "Due 2 December 2026, 17:00", label="no zone",
                kind="deadline")]
    (wh, week), (mh, month) = digest(recs, today)
    assert wh == "Due in the next 7 days" and [l.split("  ")[1] for l in week] == ["no zone", "soon"]
    assert "[time zone not stated]" in week[0]
    assert [l.split("  ")[1] for l in month] == ["later"]
    brief = brief_markdown("r", recs, [], [], [], today=today)
    assert brief.index("## Due soon") < brief.index("## Verified")
    assert "**Due in the next 7 days:** 2" in brief and "unverified" not in brief.split("## Verified")[0]
    note = notify_email("o@example.org", "s", [], "r", digest_items=digest(recs, today))
    assert "Due in the next 7 days: 2\r\n- 2026-12-02T17:00:00  no zone  (f)  [time zone not stated]" in note
    assert "Due in the next 30 days (after those): 1" in note


def test_mock_brief_shows_the_digest_and_the_fit_of_the_fixture_firm(tmp_path):
    from desk.mock import sandbox
    from tests.test_runner import make
    with sandbox(only={"t01-contest", "t04-unchanged", "t08-pay", "t13-midnight"}) as sb:
        assert sb.fit is not None
        r, _ = make(sb, tmp_path)
        r.fit = sb.fit
        res = r.run()
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "## Due soon" in brief and "## Fit with your limits" in brief
    assert '- t01-contest does not fit: it says "students"' in brief
    assert "- t08-pay does not fit: fee 25 USD is above your limit 20 USD" in brief
    assert "midnight: 00:00 at the start of 14 March 2027 or 24:00 at its end" in brief
