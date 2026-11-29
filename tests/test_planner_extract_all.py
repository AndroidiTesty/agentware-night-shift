"""The planner may choose the order, not drop a listed source: a source it loaded and never
extracted is extracted by code after the planner ends, inside the caps."""
from desk.contracts import RunStatus
from desk.limits import RunLimits
from desk.mock import sandbox
from desk.mock_llm import MockLLM
from desk.planner import PlannerRunner

from test_coverage import build, kinds
from test_planner import turn

IDS = ["t01-contest", "t03-grant", "t11-conflict"]


def lazy_script():
    """Reads all three, extracts only the first ("most look like noise"), writes the brief."""
    return [turn(1, "Plan: load everything.", *[("fetch", {"source_id": s}) for s in IDS]),
            turn(2, "Most look like noise.", ("extract", {"source_id": "t01-contest"})),
            turn(3, "", ("verify_quote", {"candidate_ids": ["c1", "c2", "c3", "c4", "c5", "c6"]})),
            turn(4, "", ("brief_write", {})),
            turn(5, "done: one source was worth it")]


def run(tmp_path, limits=None):
    with sandbox(only=set(IDS)) as sb:
        r, trace = build(PlannerRunner, list(sb.sources), sb.llm, tmp_path, planner_llm=MockLLM(lazy_script()))
        if limits is not None:
            r.limits = limits
        res = r.run()
    return r, trace, res


def test_code_extracts_what_the_planner_read_and_skipped(tmp_path):
    r, trace, res = run(tmp_path)
    assert res.status is RunStatus.DONE
    by_code = kinds(trace, "extracted_by_code")
    assert [e.data["source_id"] for e in by_code] == ["t03-grant", "t11-conflict"]
    assert all(e.data["reason"] == "planner did not extract it" for e in by_code)
    assert r.extracted == set(IDS)
    stored = {r_.latest.source_id for r_ in r.library.records()}
    assert {"t03-grant", "t11-conflict"} <= stored
    assert not kinds(trace, "not_extracted")
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "code extracted 2 sources the planner skipped" in brief
    assert kinds(trace, "finished_by_code")[0].summary == "code extracted 2 sources the planner skipped"
    # each code extraction is a charged step, counted with the planner's tool calls
    assert res.steps == 3 + 1 + 1 + 1 + 2


def test_with_a_tight_cap_the_rest_are_named_not_extracted(tmp_path):
    # 6 steps: five planner tool calls charged, one code extraction, then the cap
    r, trace, res = run(tmp_path, limits=RunLimits(max_steps=6))
    assert "brief" in res.outputs  # the cap does not lose the brief; the next planner turn stops
    assert [e.data["source_id"] for e in kinds(trace, "extracted_by_code")] == ["t03-grant"]
    missing = kinds(trace, "not_extracted")
    assert [e.data["source_id"] for e in missing] == ["t11-conflict"]
    assert missing[0].data["reason"].startswith("step limit reached")
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "input problem: not extracted this run: step limit reached" in brief
    assert "code extracted 1 source the planner skipped; 1 not extracted" in brief


def test_a_stopped_planner_run_is_not_finished_by_code(tmp_path):
    with sandbox(only=set(IDS)) as sb:
        script = lazy_script()[:2]  # then the recorded answers run out: turn limit
        r, trace = build(PlannerRunner, list(sb.sources), sb.llm, tmp_path, planner_llm=MockLLM(script),
                         max_turns=2)
        res = r.run()
    assert res.status is RunStatus.STOPPED
    assert not kinds(trace, "extracted_by_code") and not kinds(trace, "finished_by_code")


def test_a_planner_that_extracts_everything_gets_no_extra_events(tmp_path):
    from test_planner import SCRIPT
    with sandbox(only={"t01-contest", "t11-conflict"}) as sb:
        r, trace = build(PlannerRunner, list(sb.sources), sb.llm, tmp_path, planner_llm=MockLLM(SCRIPT))
        res = r.run()
    assert not kinds(trace, "extracted_by_code") and not kinds(trace, "finished_by_code")
    assert "the planner skipped" not in open(res.outputs["brief"], encoding="utf-8").read()
