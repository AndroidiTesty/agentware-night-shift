"""Recorded answers must match the fixture pages: right quotes verify, the
deliberately wrong ones (T05 invented banner date, T20 invented quote) do not."""
import json
from pathlib import Path

import pytest

from desk.contracts import Candidate
from desk.mock_server import FIXTURES

readers = pytest.importorskip("desk.readers")
verify = pytest.importorskip("desk.verify")

MUST_FAIL = {("t05-banner", "Deadline: 14 February 2027"),
             ("t20-schema", "Submissions close on 31 December")}


def fixture_source(spec: dict, round_: int):
    if spec.get("path"):
        return readers.read_file(spec["id"], FIXTURES / spec["path"])
    name = Path(spec["url"]).name
    page = FIXTURES / "web" / "round2" / name
    if round_ < 2 or not page.is_file():
        page = FIXTURES / "web" / name
    if not page.is_file():
        return None
    return readers.build_source(spec["id"], spec["url"].replace("{base}", "http://127.0.0.1"),
                               page.read_bytes(), "html")


def test_recorded_quotes_verify_against_fixture_text():
    specs = {s["id"]: s for s in json.loads((FIXTURES / "sources.json").read_text("utf-8"))["sources"]}
    answers = json.loads((FIXTURES / "llm" / "recorded.json").read_text("utf-8"))["answers"]
    checked = 0
    for a in answers:
        if not isinstance(a["text"], dict):
            continue
        round_ = 2 if a.get("if_prompt_contains") else 1
        src = fixture_source(specs[a["source_id"]], round_)
        for c in a["text"]["candidates"]:
            cand = Candidate.from_dict({**c, "source_id": a["source_id"]})
            ok = verify.verify_quote(cand, src).verified
            assert ok == ((a["source_id"], c["quote"]) not in MUST_FAIL), (a["source_id"], c["quote"])
            checked += 1
    assert checked >= 40


def test_recorded_t10_date_for_tomorrow_is_rejected_by_the_value_check():
    """The extraction recorded on 29 Nov turned "Deadline moved to tomorrow" (t10) into a calendar
    date. The quote is in the page, but it does not state that date, so code rejects the value
    (README, Honest limits: vague dates)."""
    answers = json.loads((FIXTURES / "llm" / "recorded.json").read_text("utf-8"))["answers"]
    t10 = [c for a in answers if a["source_id"] == "t10-moved" and isinstance(a["text"], dict)
           for c in a["text"]["candidates"] if c["quote"] == "Deadline moved to tomorrow"]
    assert t10
    for c in t10:
        cand = Candidate.from_dict({**c, "source_id": "t10-moved"})
        if c.get("value"):
            assert (verify.value_in_quote(cand) or "").startswith("value not in quote")
