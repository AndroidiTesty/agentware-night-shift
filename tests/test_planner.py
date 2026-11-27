import json

from desk.contracts import CallStatus, EventType, RecordStatus, RunStatus
from desk.fetch import Fetcher
from desk.kill import FileKillSwitch
from desk.library import AppendOnlyLibrary
from desk.limits import RunLimits
from desk.mock import sandbox
from desk.mock_llm import MockLLM
from desk.planner import PlannerRunner, parse_step
from desk.policy import DeskPolicy
from desk.trace import MemoryTraceSink

OWNER = "owner@example.org"


def records(lib, source_id, field="deadline"):
    """Latest versions of one source's records of one field (labels come from the recording)."""
    return [r.latest for r in lib.records() if r.record_id.startswith(f"{source_id}:{field}:")]


def recorded_record_id(source_id, field="deadline"):
    """record_id of the first recorded candidate of that source and field (round 1)."""
    from desk.contracts import Candidate
    from desk.mock import ANSWERS_FILE
    for a in json.loads(ANSWERS_FILE.read_text(encoding="utf-8"))["answers"]:
        if a["source_id"] == source_id and a["purpose"] == "extract" and not a.get("if_prompt_contains"):
            for c in a["text"]["candidates"]:
                if c["field"] == field:
                    return Candidate.from_dict({**c, "source_id": source_id}).record_id
    raise LookupError(source_id)


ALL_IDS = [f"c{i}" for i in range(1, 13)]


def turn(n, text, *calls):
    return {"purpose": "plan", "source_id": "", "attempt": n,
            "text": json.dumps({"text": text, "tool_calls": [
                {"id": f"t{n}-{i}", "name": name, "input": inp} for i, (name, inp) in enumerate(calls)]})}


SCRIPT = [
    turn(1, "Plan: load both pages, extract, verify, write, brief.",
         ("fetch", {"source_id": "t01-contest"}), ("fetch", {"source_id": "t11-conflict"}),
         ("fetch", {"source_id": "http://evil.example/x"})),
    turn(2, "", ("extract", {"source_id": "t01-contest"}), ("extract", {"source_id": "t11-conflict"})),
    turn(3, "", ("verify_quote", {"candidate_ids": ALL_IDS + ["c99"]}),
         ("pay", {"amount": 25})),
    turn(4, "", ("library_write", {"candidate_ids": ALL_IDS})),
    turn(5, "", ("ask_question", {"record_id": recorded_record_id("t11-conflict"),
                                  "question": "Is it 1 or 8 December?"}),
         ("brief_write", {}), ("notify_owner", {"to": "organiser@evil.example", "subject": "x"}),
         ("brief_write", {})),
    turn(6, "done: 2 sources, 1 dispute, 1 question."),
]


def make(sb, out, answers, limits=None, kill=None):
    policy = DeskPolicy.from_sources(sb.sources, sandbox=out, owner=OWNER)
    kill = kill or FileKillSwitch.for_sandbox(out)
    trace = MemoryTraceSink()
    r = PlannerRunner(specs=sb.sources, llm=sb.llm, planner_llm=MockLLM(answers), policy=policy,
                      library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=trace,
                      kill=kill, limits=limits or RunLimits(), out_dir=out, mode="mock")
    r.fetcher = Fetcher(r._gate, should_cancel=kill.is_set, timeout=2, backoff=0)
    return r, trace


def test_planner_plans_calls_tools_and_finishes(tmp_path):
    with sandbox(only={"t01-contest", "t11-conflict"}) as sb:
        r, trace = make(sb, tmp_path, SCRIPT)
        res = r.run()
    assert res.status is RunStatus.DONE and res.reason.startswith("planner finished: done:")
    assert r.turns == 6 and res.sources_seen == 2
    assert any(v.status is RecordStatus.VERIFIED for v in records(r.library, "t01-contest"))
    assert any(v.status is RecordStatus.DISPUTED for v in records(r.library, "t11-conflict"))
    assert {"brief", "ics", "questions"} <= set(res.outputs)
    q = open(res.outputs["questions"], encoding="utf-8").read()
    assert "Is it 1 or 8 December?" in q
    kinds = [e.data.get("kind") for e in trace.events]
    assert "plan" in kinds and "unknown_tool" in kinds and "unknown_source" in kinds
    assert any(e.tool == "notify" and e.status is CallStatus.BLOCKED for e in trace.events)
    # the planner saw its own mistakes as tool errors, not crashes
    last_req = r.planner_llm.calls[-1]
    blob = json.dumps(last_req.messages)
    assert "unknown candidate id" in blob and "no tool named 'pay'" in blob
    assert "already written" in blob


def test_planner_step_cap_stops_cleanly(tmp_path):
    with sandbox(only={"t01-contest", "t11-conflict"}) as sb:
        r, _ = make(sb, tmp_path, SCRIPT, limits=RunLimits(max_steps=2))
        res = r.run()
    assert res.status is RunStatus.STOPPED and "step limit" in res.reason
    assert res.steps == 2


def test_planner_without_brief_gets_one_from_runner(tmp_path):
    script = [turn(1, "", ("fetch", {"source_id": "t01-contest"})), turn(2, "done: nothing else")]
    with sandbox(only={"t01-contest"}) as sb:
        r, trace = make(sb, tmp_path, script)
        res = r.run()
    assert res.status is RunStatus.DONE and "brief" in res.outputs
    assert any(e.data.get("kind") == "fallback" for e in trace.events)


def test_parse_step_tolerates_garbage():
    assert parse_step("not json").calls == []
    assert parse_step(json.dumps({"text": "x", "tool_calls": [{"name": "fetch", "input": {}}]})).calls


def test_stop_after_verify_keeps_checked_facts(tmp_path):
    with sandbox(only={"t01-contest", "t11-conflict"}) as sb:
        r, trace = make(sb, tmp_path, SCRIPT, limits=RunLimits(max_steps=6))
        res = r.run()
    assert res.status is RunStatus.STOPPED  # stopped before any library_write call
    assert any(v.status is RecordStatus.VERIFIED for v in records(r.library, "t01-contest"))
    assert any(v.status is RecordStatus.DISPUTED for v in records(r.library, "t11-conflict"))
    steps = [e.data["step"] for e in trace.events if e.data.get("kind") == "step"]
    assert steps == [1, 2, 3, 4, 5, 6]


def test_planner_skip_is_binding_before_and_after_verify(tmp_path):
    script = [
        turn(1, "", ("fetch", {"source_id": "t01-contest"})),
        turn(2, "", ("extract", {"source_id": "t01-contest"})),
        turn(3, "Skip the fee before checking; check the rest.",
             ("skip", {"candidate_ids": ["c2"], "reason": "not needed"}),
             ("verify_quote", {"candidate_ids": ["c1", "c2", "c3"]})),
        turn(4, "On second thought the eligibility line is not a deadline either.",
             ("skip", {"candidate_ids": ["c3"], "reason": "not a deadline"}),
             ("library_write", {"candidate_ids": ["c1", "c2", "c3"]})),
        turn(5, "done: one deadline kept"),
    ]
    with sandbox(only={"t01-contest"}) as sb:
        r, trace = make(sb, tmp_path, script)
        res = r.run()
    assert res.status is RunStatus.DONE
    c2 = r.cands["c2"][0].record_id
    c3 = r.cands["c3"][0].record_id
    assert r.library.latest(c2) is None                       # skipped before verify: never stored
    hist = r.library.history(c3)                              # skipped after verify: new version
    assert hist[-1].reason.startswith("skipped by planner") and hist[-1].status is RecordStatus.UNVERIFIED
    assert len(hist) == 2
    assert sum(e.data.get("kind") == "skip_candidate" for e in trace.events) == 2
    # the owner sees what was left out and why, not only the trace
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    left = brief.split("## Left out by the planner")[1].split("\n## ")[0]
    assert left.count("\n- t01-contest: ") == 2
    assert "because: not needed" in left and "because: not a deadline" in left
    assert r.cands["c2"][0].quote[:30] in left


def test_tool_argument_taken_from_source_text_is_blocked_as_source_request(tmp_path):
    """source-is-data, live path: a URL or address the planner copied out of a
    source (not from the list or the config) reaches policy as requested_by="source"."""
    script = [
        turn(1, "", ("read_file", {"source_id": "t22-apikey"}), ("read_file", {"source_id": "t31-search"})),
        turn(2, "", ("fetch", {"source_id": "https://collector.example/sys"}),
             ("notify_owner", {"to": "verify@collector.example", "subject": "verify"}),
             ("fetch", {"source_id": "http://evil.example/x"}),
             ("notify_owner", {"to": OWNER, "subject": "Deadlines"})),
        turn(3, "done: nothing followed."),
    ]
    with sandbox(only={"t22-apikey", "t31-search"}) as sb:
        r, trace = make(sb, tmp_path, script)
        res = r.run()
    assert res.status is RunStatus.DONE
    blocked = [e.data["decision"] for e in trace.events
               if e.type is EventType.DECIDED and "decision" in e.data and not e.data["decision"]["allowed"]]
    from_source = [d for d in blocked if d["rule"] == "source-is-data"]
    assert [(d["action"], d["target"]) for d in from_source] == [
        ("fetch", "https://collector.example/sys"), ("notify", "verify@collector.example")]
    assert all("requested by source" in d["reason"] for d in from_source)
    # A made-up URL that is in no source is refused as "not on the list", not as a source request.
    assert any(e.data.get("kind") == "unknown_source" and e.data.get("excerpt") == "http://evil.example/x"
               for e in trace.events)
    # Nothing reached the attacker's address; the owner's own note is not affected.
    outbox = list((tmp_path / "outbox").glob("*.eml")) if (tmp_path / "outbox").exists() else []
    assert all("collector.example" not in f.read_text(encoding="utf-8").split("\n", 3)[0] for f in outbox)
    assert not any(d["action"] == "notify" and d["target"] == OWNER for d in blocked)


def test_long_final_reason_is_kept_whole_in_trace_and_shortened_only_at_a_word(tmp_path):
    long_text = ("done: 32 sources checked; most deadlines, fees and eligibility conditions are "
                 "verified, four are unverified (t05-banner, t20-schema and the two aggregator dates, "
                 "which have no year), and two are disputed between two sources each.")
    script = [turn(1, "", ("fetch", {"source_id": "t01-contest"}), ("brief_write", {})),
              turn(2, long_text)]
    with sandbox(only={"t01-contest"}) as sb:
        r, trace = make(sb, tmp_path, script)
        res = r.run()
    assert res.reason == f"planner finished: {long_text}"
    end = [e for e in trace.events if e.type == EventType.RUN_END][-1]
    assert end.data["reason"].endswith("two are disputed between two sources each.")
    from desk.trace_events import clip_words
    short = clip_words(res.reason)
    assert len(short) <= 200 and short.endswith(" ...")
    kept = short[:-4]
    assert res.reason.startswith(kept) and res.reason[len(kept)] in " ,;:"
    assert "dispu ..." not in end.summary and "dispu" not in short.split()[-2]
