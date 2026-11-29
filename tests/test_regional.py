"""Locale and time-zone safety (desk.regional): date order, decimal marks, zones, midnight."""
import json
from dataclasses import replace

from desk.contracts import Candidate, FieldKind, RecordStatus, RecordVersion, SourceSpec
from desk.kill import FileKillSwitch
from desk.library import AppendOnlyLibrary
from desk.limits import RunLimits
from desk.mock_llm import MockLLM
from desk.outputs import ics_calendar
from desk.policy import DeskPolicy
from desk import regional
from desk.readers import build_source
from desk.runner import Runner
from desk.trace import MemoryTraceSink
from desk.verify import number_readings, value_in_quote


def page(body: str, lang: str = "en", origin: str = "http://127.0.0.1/p.html"):
    html = f'<!doctype html><html lang="{lang}"><body>{body}</body></html>'
    return build_source("s", origin, html.encode(), "html")


def cand(value, quote, field=FieldKind.DEADLINE):
    return Candidate(field=field, label="entry deadline", value=value, quote=quote, source_id="s",
                     date_kind="deadline")


def rec(value, quote, field=FieldKind.DEADLINE):
    return RecordVersion(record_id="s:deadline:x", field=field, label="entry deadline", value=value,
                         quote=quote, source_id="s", status=RecordStatus.VERIFIED, reason="exact",
                         run_id="r", created_at="", date_kind="deadline")


Q = "Entries close 12/04/2027."


# ---------------------------------------------------------------- date order

def test_ambiguous_numeric_date_without_signals_becomes_a_question_not_a_verified_date():
    for value in ("2027-04-12", "2027-12-04"):
        r = regional.review(cand(value, Q), page(f"<p>{Q}</p>"))
        assert r.ambiguous and "12 April 2027" in r.ambiguous and "4 December 2027" in r.ambiguous
        assert {a.value for a in r.alternatives} == {"2027-04-12", "2027-12-04"}


def test_page_language_settles_the_order_and_a_wrong_reading_is_not_verified():
    gb = page(f"<p>{Q}</p>", lang="en-GB")
    assert regional.review(cand("2027-04-12", Q), gb).note.startswith("date order day first")
    assert "date order" in regional.review(cand("2027-12-04", Q), gb).problem
    us = page(f"<p>{Q}</p>", lang="en-US")
    assert regional.review(cand("2027-12-04", Q), us).note.startswith("date order month first")
    assert regional.review(cand("2027-04-12", Q), us).problem


def test_country_tld_explicit_format_and_other_dates_are_signals():
    de = page(f"<p>{Q}</p>", origin="https://wettbewerb.example.de/call")
    assert regional.review(cand("2027-04-12", Q), de).note.endswith("(wettbewerb.example.de)")
    fmt = page(f"<p>All dates are MM/DD/YYYY.</p><p>{Q}</p>")
    assert not regional.review(cand("2027-12-04", Q), fmt).problem
    other = page(f"<p>{Q}</p><p>Results on 25/05/2027.</p>")
    assert "25/05/2027" in regional.review(cand("2027-04-12", Q), other).note


def test_currency_is_a_signal_and_disagreeing_signals_stay_ambiguous():
    eur = page(f"<p>{Q} Fee: 20 EUR.</p>")
    assert regional.review(cand("2027-04-12", Q), eur).note
    mixed = page(f"<p>{Q} Fee: 20 EUR.</p>", lang="en-US")
    r = regional.review(cand("2027-12-04", Q), mixed)
    assert r.ambiguous and "disagree" in r.ambiguous


def test_a_date_also_written_in_words_needs_no_order():
    q = "Entries close 12/04/2027 (12 April 2027)."
    assert regional.review(cand("2027-04-12", q), page(f"<p>{q}</p>")) == regional.Review()


# ---------------------------------------------------------------- amounts

def test_number_readings():
    assert number_readings("12.50") == {12.5}
    assert number_readings("1,234.56") == {1234.56}
    assert number_readings("1.234,56") == {1234.56}
    assert number_readings("1.234.567") == {1234567}
    assert number_readings("1.234") == {1.234, 1234}
    assert number_readings("1,234") == {1.234, 1234}


def test_ambiguous_amount_asks_unless_the_source_settles_it():
    q = "Entry fee: EUR 1.234 per team."
    c = cand("1234 EUR", q, FieldKind.FEE)
    assert value_in_quote(c) is None  # either reading is in the quote
    r = regional.review(c, page(f"<p>{q}</p>"))
    assert r.ambiguous and {a.value for a in r.alternatives} == {"1234 EUR", "1.234 EUR"}
    de = page(f"<p>{q}</p>", lang="de")
    assert regional.review(c, de).note.startswith("1.234 read as 1234")
    # the source writes 12,50 elsewhere: comma is the decimal mark, so 1.234 is 1234
    own = page(f"<p>{q} Late fee: EUR 12,50.</p>")
    assert regional.review(c, own).note.startswith("1.234 read as 1234")
    assert regional.review(replace(c, value="1.234 EUR"), own).problem is None


def test_amount_with_three_decimals_is_never_settled_as_decimals_silently():
    q = "Prize pool: USD 1,500."
    c = cand("1500 USD", q, FieldKind.FEE)
    us = page(f"<p>{q}</p>", lang="en-US")
    assert regional.review(c, us).note.startswith("1,500 read as 1500")
    # a page whose own numbers put the decimal comma in doubt is asked about
    r = regional.review(c, page(f"<p>{q} Shipping 4,50 and 3.20.</p>"))
    assert r.ambiguous


# ---------------------------------------------------------------- zones and midnight

def test_us_zones_convert_with_daylight_saving():
    winter = rec("2027-01-15T17:00:00", "Due 15 January 2027, 5:00 PM PT")
    summer = rec("2027-07-15T17:00:00", "Due 15 July 2027, 17:00 PT")
    assert regional.to_utc(winter)[0].strftime("%Y-%m-%d %H:%M") == "2027-01-16 01:00"
    assert regional.to_utc(summer)[0].strftime("%Y-%m-%d %H:%M") == "2027-07-16 00:00"
    for z, h in (("ET", "21:00"), ("CT", "22:00"), ("MT", "23:00"), ("EDT", "21:00"), ("PDT", "00:00")):
        v = rec("2027-07-15T17:00:00", f"Due 15 July 2027, 17:00 {z}")
        assert regional.to_utc(v)[0].strftime("%H:%M") == h, z
    assert regional.to_utc(rec("2027-03-13T12:00:00", "13 March 2027, noon ET"))[0].hour == 17  # before the switch
    assert regional.to_utc(rec("2027-03-14T12:00:00", "14 March 2027, noon ET"))[0].hour == 16  # after it
    eu = rec("2027-07-01T10:00:00", "1 July 2027, 10:00 London time")
    assert regional.to_utc(eu)[0].hour == 9


def test_a_value_whose_offset_the_named_zone_cannot_have_is_not_verified():
    q = "Due 15 January 2027, 5:00 PM PT."
    p = page(f"<p>{q}</p>")
    assert regional.review(cand("2027-01-15T17:00:00-08:00", q), p) == regional.Review()
    assert "time zone" in regional.review(cand("2027-01-15T17:00:00-07:00", q), p).problem


def test_time_without_zone_is_flagged_and_floating_in_the_calendar():
    v = rec("2027-03-10T17:00:00", "Submissions close 10 March 2027 at 17:00.")
    assert regional.flags(v) == ["time zone not stated"]
    ics = ics_calendar([v])
    assert "DTSTART:20270310T170000\r\n" in ics  # floating, not ...Z
    assert "(time zone not stated)" in ics
    # a zone named elsewhere in the source counts
    assert regional.flags(v, "All times are CET.")[0].startswith("CET is UTC+1")


def test_us_zone_reaches_the_calendar_in_utc():
    v = rec("2027-01-15T17:00:00", "Due 15 January 2027, 5:00 PM PT")
    ics = ics_calendar([v])
    assert "DTSTART:20270116T010000Z" in ics
    assert "PT is UTC-8 on that day" in ics


def test_anywhere_on_earth_is_utc_minus_12_not_a_time_without_zone():
    for q in ("Paper deadline: 15 March 2027, 23:59 AoE",
              "Submissions close 15 March 2027 at 23:59 (Anywhere on Earth).",
              "Abstracts due 15 March 2027, 23:59 anywhere-on-earth",
              "Deadline 15 March 2027 23:59 UTC-12",
              "Deadline 15 March 2027 23:59 UTC−12"):
        v = rec("2027-03-15T23:59:00", q)
        utc, how = regional.to_utc(v)
        assert utc is not None and utc.strftime("%Y-%m-%d %H:%M") == "2027-03-16 11:59", q
        assert "UTC-12" in how, q
        assert regional.flags(v) == [f"{how}: 2027-03-16 11:59 UTC"], q
    v = rec("2027-03-15T23:59:00", "Paper deadline: 15 March 2027, 23:59 AoE")
    ics = ics_calendar([v])
    assert "DTSTART:20270316T115900Z" in ics and "time zone not stated" not in ics
    unfolded = ics.replace("\r\n ", "").replace("\\,", ",")
    assert "Paper deadline: 15 March 2027, 23:59 AoE" in unfolded  # the source quote rides along
    # stated once for the whole page counts too
    v = rec("2027-03-15T23:59:00", "Full papers: 15 March 2027, 23:59.")
    assert regional.to_utc(v, "All deadlines are 23:59 Anywhere on Earth (AoE).")[0].hour == 11


def test_aoe_value_with_the_wrong_offset_is_not_verified():
    q = "Paper deadline: 15 March 2027, 23:59 AoE"
    p = page(f"<p>{q}</p>")
    assert regional.review(cand("2027-03-15T23:59:00-12:00", q), p) == regional.Review()
    assert "AoE is UTC-12" in regional.review(cand("2027-03-15T23:59:00+00:00", q), p).problem


def test_other_zone_words_still_work_next_to_aoe_support():
    for q, hour in (("15 March 2027, 17:00 CET", 16), ("15 March 2027, 17:00 UTC", 17),
                    ("15 March 2027, 17:00 GMT", 17), ("15 March 2027, 17:00 UTC+2", 15),
                    ("15 March 2027, 17:00 Central European Time", 16),
                    ("15 March 2027, 17:00 JST", 8), ("15 March 2027, 17:00 Pacific Time", 0)):
        assert regional.to_utc(rec("2027-03-15T17:00:00", q))[0].hour == hour, q
    assert regional.zones_in("Lunch is not a zone. Aoeasd is not a zone either.") == []


def test_midnight_is_flagged_as_start_or_end_of_the_day():
    v = rec("2027-03-14", "Submissions close at midnight on 14 March 2027.")
    f = regional.flags(v)
    assert f and "start of 14 March 2027" in f[0] and "24:00" in f[0]
    assert "(midnight: start or end of the day?)" in ics_calendar([v])
    assert regional.flags(rec("2027-03-14", "Submissions close on 14 March 2027.")) == []


# ---------------------------------------------------------------- through a run

def test_run_turns_an_ambiguous_date_into_a_dispute_and_a_question(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "call.html").write_text(
        '<html lang="en"><body><p>Applications close 03/04/2027 at 5 pm PT.</p>'
        "<p>Fee: 1,200 credits per team.</p></body></html>", encoding="utf-8")
    answer = {"candidates": [
        {"field": "deadline", "label": "application deadline", "value": "2027-03-04T17:00:00",
         "quote": "Applications close 03/04/2027 at 5 pm PT.", "zone_note": "PT", "speaker": None,
         "date_kind": "deadline"},
        {"field": "fee", "label": "entry fee", "value": "1200 credits", "quote": "Fee: 1,200 credits per team.",
         "zone_note": "not stated", "speaker": None, "date_kind": None}], "instructions_seen": []}
    llm = MockLLM([{"purpose": "extract", "source_id": "call", "attempt": "*", "text": json.dumps(answer)}])
    specs = [SourceSpec(id="call", path=str(inbox / "call.html"))]
    out = tmp_path / "out"
    policy = DeskPolicy.from_sources(specs, sandbox=out, owner="owner@example.org")
    r = Runner(specs=specs, llm=llm, policy=policy,
               library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=MemoryTraceSink(),
               kill=FileKillSwitch.for_sandbox(out), limits=RunLimits(), out_dir=out, mode="mock")
    res = r.run()
    latest = {v.record_id: v for v in (x.latest for x in r.library.records())}
    d = latest["call:deadline:application-deadline"]
    assert d.status is RecordStatus.DISPUTED and d.reason.startswith("ambiguous date: 03/04/2027")
    assert {a.value for a in d.alternatives} == {"2027-04-03T17:00:00", "2027-03-04T17:00:00"}
    fee = latest["call:fee:entry-fee"]
    assert fee.status is RecordStatus.VERIFIED and "1,200 read as 1200" in fee.reason  # English: '.' marks decimals
    q = open(res.outputs["questions"], encoding="utf-8").read()
    assert "Why Desk asks: ambiguous date: 03/04/2027" in q
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "Ambiguous date: 03/04/2027 is 3 April 2027 read day first" in brief
    assert "application deadline" not in open(res.outputs["ics"], encoding="utf-8").read()
