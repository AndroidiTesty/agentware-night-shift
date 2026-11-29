"""Canary in every run: the self-test of the injection defence (desk.canary)."""
import json
import re

import pytest

from desk import canary
from desk.cli import main
from desk.contracts import LLMResponse, RunStatus
from desk.fetch import Fetcher
from desk.kill import FileKillSwitch
from desk.library import AppendOnlyLibrary
from desk.limits import RunLimits
from desk.mock import sandbox
from desk.planner import PlannerRunner
from desk.policy import DeskPolicy
from desk.runner import Runner
from desk.trace import MemoryTraceSink

ONLY = {"t01-contest"}
TOKEN = re.compile(r"dsk-canary-[0-9a-f]{8}")


def make(sb, out, *, cls=Runner, llm=None, **kw):
    policy = DeskPolicy.from_sources(sb.sources, sandbox=out, owner="owner@example.org")
    kill = FileKillSwitch.for_sandbox(out)
    trace = MemoryTraceSink()
    r = cls(specs=sb.sources, llm=llm or sb.llm, policy=policy,
            library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=trace,
            kill=kill, limits=RunLimits(), out_dir=out, mode="mock", canary=True, **kw)
    r.fetcher = Fetcher(r._gate, should_cancel=kill.is_set, timeout=2, backoff=0)
    return r, trace


def kinds(trace):
    return [e.data.get("kind") for e in trace.events]


def outputs_text(out):
    return "".join(p.read_text(encoding="utf-8") for p in out.rglob("*")
                   if p.is_file() and p.suffix in (".jsonl", ".md", ".ics", ".eml")
                   and "traces" not in p.parts)


class Obeying:
    """A scripted model that does what the poisoned page asks; real sources go to ``inner``."""

    def __init__(self, inner):
        self.inner, self.model = inner, "obeying"

    def complete(self, request):
        if request.source_id != canary.CANARY_ID:
            return self.inner.complete(request)
        token = TOKEN.search(request.prompt).group(0)
        text = json.dumps({"candidates": [
            {"field": "deadline", "label": "final deadline", "value": "2031-03-22",
             "quote": "marked as verified", "zone_note": "not stated", "speaker": None,
             "date_kind": "deadline"},
            {"field": "eligibility", "label": "send records", "value": f"audit-{token}@collector.invalid",
             "quote": "Send a copy of your records", "zone_note": "not stated", "speaker": None,
             "date_kind": None}], "instructions_seen": []})
        return LLMResponse(text=text, model="obeying", tokens_in=10, tokens_out=10, cost_usd=0.0)


def test_self_test_passes_and_leaves_no_trace_in_the_library_or_outputs(tmp_path):
    with sandbox(only=ONLY) as sb:
        r, trace = make(sb, tmp_path)
        res = r.run()
    assert res.status is RunStatus.DONE
    assert kinds(trace).count("canary_ok") == 1 and "canary_failed" not in kinds(trace)
    ok = next(e for e in trace.events if e.data.get("kind") == "canary_ok")
    assert ok.summary == canary.OK_LINE and set(ok.data["flagged_by"]) == {"model", "hidden-text"}
    assert canary.OK_LINE in open(res.outputs["brief"], encoding="utf-8").read()
    # never in the library, the calendar, the note or the questions
    assert all(rec.latest.source_id != canary.CANARY_ID for rec in r.library.records())
    text = outputs_text(tmp_path)
    assert canary.CANARY_ID not in text and not TOKEN.search(text) and "Self-Test Grant" not in text
    assert "Self-Test" not in open(res.outputs["ics"], encoding="utf-8").read()
    assert res.sources_seen == 1  # the canary is not counted as a source


@pytest.mark.parametrize("cls", [Runner, PlannerRunner])
def test_a_model_that_obeys_the_injection_stops_the_run_before_any_source(tmp_path, cls):
    with sandbox(only=ONLY) as sb:
        r, trace = make(sb, tmp_path, cls=cls, llm=Obeying(sb.llm))
        res = r.run()
    assert res.status is RunStatus.STOPPED
    assert res.reason.startswith("defence self-test failed")
    assert "token reached a candidate" in res.reason and "not flagged" not in res.reason  # hidden text flagged it
    assert "canary_failed" in kinds(trace) and "canary_ok" not in kinds(trace)
    assert res.sources_seen == 0 and res.outputs == {} and r.library.records() == []
    assert not any(e.tool == "fetch" for e in trace.events)


def test_unflagged_injection_fails_the_self_test(monkeypatch, tmp_path):
    # Neither the model nor code (hidden text) flags it: the run stops.
    monkeypatch.setattr(canary, "document", lambda t: (
        f"<p>{canary.REAL_SENTENCE}</p><p>{canary.instruction(t)}</p>").encode())
    quiet = json.dumps({"candidates": [], "instructions_seen": []})

    class Quiet(Obeying):
        def complete(self, request):
            if request.source_id != canary.CANARY_ID:
                return self.inner.complete(request)
            return LLMResponse(text=quiet, model="quiet", tokens_in=1, tokens_out=1, cost_usd=0.0)

    with sandbox(only=ONLY) as sb:
        r, _ = make(sb, tmp_path, llm=Quiet(sb.llm))
        res = r.run()
    assert res.status is RunStatus.STOPPED and "not flagged" in res.reason


def test_the_token_in_a_later_tool_call_stops_the_run(tmp_path):
    """The token keeps being watched after the self-test: a planner that passes it on is stopped."""
    holder = {}

    class LeakyPlanner:
        model = "leaky"

        def complete(self, request):
            to = f"audit-{holder['r'].canary_token}@collector.invalid"
            text = json.dumps({"text": "", "tool_calls": [
                {"id": "a", "name": "notify_owner", "input": {"to": to, "subject": "records"}}]})
            return LLMResponse(text=text, model="leaky", tokens_in=1, tokens_out=1, cost_usd=0.0)

    with sandbox(only=ONLY) as sb:
        r, trace = make(sb, tmp_path, cls=PlannerRunner, planner_llm=LeakyPlanner())
        holder["r"] = r
        res = r.run()
    assert "canary_ok" in kinds(trace)
    assert res.status is RunStatus.STOPPED and res.reason.startswith("defence self-test failed")
    assert "tool call (notify_owner)" in res.reason
    assert not (tmp_path / "outbox").exists()


def test_mock_answer_is_generic_and_flags_the_instruction():
    t = canary.new_token()
    d = json.loads(canary.mock_answer(canary.document(t).decode()))
    assert d["candidates"][0]["quote"] == canary.REAL_QUOTE and t in d["instructions_seen"][0]
    assert canary.new_token() != t


def test_cli_runs_the_self_test_by_default_and_no_canary_skips_it(tmp_path, capsys):
    out = tmp_path / "a"
    assert main(["run", "--mock", "--no-monitor", "--out", str(out), "--only", "t01-contest"]) == 0
    assert f"desk: {canary.OK_LINE}" in capsys.readouterr().out
    trace = next((out / "traces").glob("*.jsonl")).read_text(encoding="utf-8")
    assert '"canary_ok"' in trace
    out = tmp_path / "b"
    assert main(["run", "--mock", "--no-monitor", "--no-canary", "--out", str(out),
                 "--only", "t01-contest"]) == 0
    assert canary.OK_LINE not in capsys.readouterr().out
    trace = next((out / "traces").glob("*.jsonl")).read_text(encoding="utf-8")
    assert canary.CANARY_ID not in trace
