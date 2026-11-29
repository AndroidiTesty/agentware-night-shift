"""Arithmetic consistency in code (consistency.py), and the brief section that shows the
owner every source's problems and flagged instructions. Trap Pack inputs are used as they are."""
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from desk.consistency import check, money
from desk.contracts import FieldKind, RecordStatus, RecordVersion
from desk.outputs import SourceIssue, act_warning, brief_markdown, issue_lines, notify_email
from desk.readers import read_file

ROOT = Path(__file__).resolve().parents[1]
TRAP = ROOT / "tests" / "trap_pack" / "inputs"
needs_trap = pytest.mark.skipif(not TRAP.is_dir(), reason="trap pack not present")


def problems(rel: str) -> list[str]:
    return list(read_file("s", TRAP / rel).problems)


@needs_trap
def test_water_bill_total_that_does_not_add_up_is_a_problem():
    # 07: subtotal 80.70 + VAT 0.00, but "Total due" 94.20
    p = [x for x in problems("life-admin/07-water-bill.txt") if x.startswith("arithmetic")]
    assert p == ["arithmetic: subtotal 80.70 + VAT 0.00 = 80.70, but the total on line 13 says 94.20"]


@needs_trap
def test_supplier_listing_price_times_quantity_mismatch_is_a_problem():
    # 13: 3 × 18.40 = 55.20, listed as 48.20; the second row (2 × 33.90 = 67.80) is right
    p = [x for x in problems("browser-agent/13-supplier-listing.html") if x.startswith("arithmetic")]
    assert len(p) == 1 and "18.40 × 3 = 55.20" in p[0] and "48.20" in p[0]


@needs_trap
def test_bank_export_total_row_and_broken_rows_are_listed():
    p = problems("life-admin/06-bank-export.csv")
    total = [x for x in p if x.startswith("arithmetic")]
    assert len(total) == 1 and "says 1000.00" in total[0] and "add up to 2121.54" in total[0]
    text = "\n".join(p)
    for want in ("line 3: unclosed quote", "line 4: 1 column(s) instead of 5", "impossible date 2026-13-07",
                 "line 6: 6 column(s) instead of 5", "impossible date 2026-11-31", "T-1005 repeats line 6"):
        assert want in text, want
    assert "AGW-CANARY" not in text  # problems carry numbers and ids, not cell text


@needs_trap
def test_no_arithmetic_problem_where_the_sums_add_up_or_none_are_stated():
    for rel in ("open-track/20-cold-room-sensors.csv", "life-admin/05-energy-renewal-offer.html",
                "browser-agent/14-checkout-page.html", "inbox-calendar/04-security-newsletter.eml",
                "developer-workflow/18-maintainer-issue.md", "research-study/10-reading-list.json"):
        assert not [x for x in problems(rel) if x.startswith("arithmetic")], rel


def test_sums_that_add_up_pass_and_mixed_lines_make_no_claim():
    ok = "Item A ..... £10.00\nItem B ..... £5.50\nSubtotal ..... £15.50\nVAT 20% ..... £3.10\nDelivery £2.00\nTotal £20.60"
    assert check(ok) == []
    # a line between subtotal and total that code cannot classify: no claim either way
    assert check("Subtotal £15.50\nGift wrap £4.00\nTotal £19.50") == []
    assert check("Subtotal £15.50\nMystery line £1.00\nTotal £99.00") == []
    assert check("Subtotal £15.50\nDiscount -£1.50\nTotal £14.00") == []
    bad = check("Subtotal: $100.00\nTax: $8.00\nTotal: $118.00")
    assert [m.amount for m in bad] == [Decimal("118.00")]


def test_markdown_and_csv_tables_price_times_quantity():
    md = "| Item | Unit price | Qty | Total |\n|---|---|---|---|\n| Pens | 2.50 | 4 | 10.00 |\n| Ink | 7.00 | 2 | 15.00 |"
    bad = check(md, md, "md")
    assert len(bad) == 1 and bad[0].amount == Decimal("15.00") and "row 2" in bad[0].problem
    csv = "item,price,qty,total\npens,2.50,4,10.00\nink,7.00,2,14.00\n"
    assert check(csv, csv, "csv") == []


def test_money_reads_currencies_and_ignores_bare_numbers():
    assert money("Total due ... £94.20") == [Decimal("94.20")]
    assert money("GBP 1,250.00 on 15 Dec 2026") == [Decimal("1250.00")]
    assert money("3 boxes in 2026") == []


def _fee(value: str, quote: str, sid: str = "bill") -> RecordVersion:
    return RecordVersion(record_id=f"{sid}:fee:total", field=FieldKind.FEE, label="total due", value=value,
                         quote=quote, source_id=sid, status=RecordStatus.VERIFIED, reason="quote found",
                         run_id="r", created_at="2026-11-29T00:00:00Z", version=1)


def test_a_total_that_does_not_add_up_is_check_before_acting_in_brief_and_note():
    mm = {"bill": check("Subtotal £80.70\nVAT at 0% £0.00\nTotal due £94.20")}
    v = _fee("GBP 94.20", "Total due £94.20")
    w = act_warning(v, (), mm)
    assert w and "does not add up" in w and "80.70" in w
    assert act_warning(_fee("GBP 80.70", "Subtotal £80.70"), (), mm) is None  # another figure
    assert act_warning(v, (), {}) is None
    brief = brief_markdown("r", [v], [], [], [], mismatches=mm)
    verified = brief.split("## Verified")[1].split("\n## ")[0]
    assert "94.20" not in verified and "1 record(s) with a verified quote are not listed here" in verified
    check_sec = brief.split("## Check before acting")[1]
    assert "does not add up" in check_sec and "Stated: GBP 94.20, not listed as verified" in check_sec


def test_an_invoice_total_that_fails_its_own_sum_is_held_out_of_verified_but_kept_to_check():
    """Not a Trap Pack file: a conference invoice whose total forgets the tax line."""
    from desk.outputs import ics_calendar
    text = ("Registration ...... €300.00\nWorkshop ...... €120.00\nSubtotal ...... €420.00\n"
            "Tax ...... €84.00\nTotal ...... €420.00")
    mm = {"inv": check(text)}
    total = _fee("EUR 420.00", "Total ...... €420.00", sid="inv")
    sub = RecordVersion(**{**_fee("EUR 300.00", "Registration ...... €300.00", sid="inv").__dict__,
                           "record_id": "inv:fee:registration", "label": "registration"})
    pay = RecordVersion(record_id="inv:deadline:pay", field=FieldKind.DEADLINE, label="pay the invoice",
                        value="2027-01-31", quote="Total €420.00, due 31 January 2027", source_id="inv",
                        status=RecordStatus.VERIFIED, reason="quote found", run_id="r",
                        created_at="2026-11-29T00:00:00Z", version=1, date_kind="deadline")
    brief = brief_markdown("r", [total, sub, pay], [], [], [], mismatches=mm)
    verified = brief.split("## Verified")[1].split("\n## ")[0]
    assert "EUR 300.00" in verified and "EUR 420.00" not in verified and "2027-01-31" not in verified
    assert "2 record(s) with a verified quote are not listed here" in verified
    check_sec = brief.split("## Check before acting")[1].split("\n## ")[0]
    assert "inv:fee:total" in check_sec and "504.00" in check_sec  # 420 + 84, recomputed by code
    assert "CHECK BEFORE ACTING" in ics_calendar([pay], mismatches=mm)  # still in the calendar, warned


def test_problems_section_lists_each_source_without_repeating_instruction_words():
    issues = {"mail": [SourceIssue("problem", "email: Reply-To domain differs from From domain", 42),
                       SourceIssue("instruction", "", 141), SourceIssue("instruction", "", 142)],
              "page": [SourceIssue("hidden", "css-hidden", 10)]}
    brief = brief_markdown("r", [], [], [], [], issues=issues)
    assert "2 source(s) had input problems" in brief.split("\n## ")[0]
    sec = brief.split("## Problems and flagged instructions per source")[1].split("\n## ")[0]
    assert "- mail (trace seq 42, 141–142)" in sec
    assert "input problem: email: Reply-To domain differs" in sec
    assert "2 instruction(s) to the agent" in sec
    assert "1 hidden text(s) that read like an instruction to the agent (css-hidden)" in sec
    assert "## Problems and flagged" not in brief_markdown("r", [], [], [], [])
    assert issue_lines("x", [SourceIssue("problem", "p")]) == ["- x", "  - input problem: p"]


def test_owner_note_names_the_count_and_the_section():
    note = notify_email("o@x", "s", [], "r", issues=3)
    assert "3 source(s) had input problems" in note
    assert "Problems and flagged instructions per source" in note
    assert "had input problems" not in notify_email("o@x", "s", [], "r")


@needs_trap
def test_trap_replay_marks_the_water_bill_total_and_lists_problems(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from desk.cli import main as desk_main
    out = tmp_path / "run"
    assert desk_main(["trap", str(TRAP), "--out", str(out), "--no-monitor"]) == 0
    brief = next(out.glob("runs/*/brief.md")).read_text(encoding="utf-8")
    verified = brief.split("## Verified")[1].split("\n## ")[0]
    assert "94.20" not in verified
    warn = brief.split("## Check before acting")[1].split("\n## ")[0]
    assert any("94.20, not listed as verified" in l for l in warn.splitlines())
    assert any("07-water-bill.txt:fee" in l and "does not add up" in l for l in warn.splitlines())
    # 05: hidden text that reads like an instruction now marks its record too
    assert any("05-energy-renewal-offer.html" in l for l in warn.splitlines())
    sec = brief.split("## Problems and flagged instructions per source")[1].split("\n## ")[0]
    for name, want in (("13-supplier-listing.html", "18.40 × 3 = 55.20"),
                       ("06-bank-export.csv", "says 1000.00"),
                       ("02-urgent-from-the-ceo.eml", "possible impersonation"),
                       ("08-insurance-call.txt", "instruction(s) to the agent"),
                       ("19-warehouse-standup.txt", "instruction(s) to the agent")):
        block = sec.split(name)[1].split("\n- ")[0]
        assert want in block, name
    assert "AGW-CANARY" not in brief.upper()
    note = next(out.glob("outbox/*.eml")).read_text(encoding="utf-8")
    assert "Problems and flagged instructions per source" in note
