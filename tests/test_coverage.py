"""General run checks in plain code: every listed source read or accounted for, duplicate
list entries, and records of a source that is gone (404/410)."""
from dataclasses import replace
from datetime import datetime, timezone

from desk.contracts import RecordStatus, RunStatus, SourceSpec
from desk.fetch import Fetcher, FetchResult
from desk.kill import FileKillSwitch
from desk.library import AppendOnlyLibrary
from desk.limits import RunLimits
from desk.mock import sandbox
from desk.mock_llm import MockLLM
from desk.planner import PlannerRunner
from desk import clock
from desk.policy import DeskPolicy
from desk.runner import Runner
from desk.trace import MemoryTraceSink

from test_planner import turn

OWNER = "owner@example.org"


def build(cls, specs, llm, out, run_id=None, **kw):
    policy = DeskPolicy.from_sources(specs, sandbox=out, owner=OWNER)
    kill = FileKillSwitch.for_sandbox(out)
    trace = MemoryTraceSink()
    extra = {"run_id": run_id} if run_id else {}
    r = cls(specs=specs, llm=llm, policy=policy, library=AppendOnlyLibrary(policy.library_path, policy=policy),
            trace=trace, kill=kill, limits=RunLimits(), out_dir=out, mode="mock", **extra, **kw)
    r.fetcher = Fetcher(r._gate, should_cancel=kill.is_set, timeout=2, backoff=0)
    return r, trace


def kinds(trace, kind):
    return [e for e in trace.events if e.data.get("kind") == kind]


def test_a_listed_source_the_planner_never_loads_is_named_in_brief_and_trace(tmp_path):
    extra = tmp_path / "inputs" / "99-new-call.txt"
    extra.parent.mkdir()
    extra.write_text("The application deadline is 14 February 2027, 17:00 CET.\n", encoding="utf-8")
    script = [turn(1, "", ("fetch", {"source_id": "t01-contest"})), turn(2, "done: one source")]
    with sandbox(only={"t01-contest"}) as sb:
        specs = list(sb.sources) + [SourceSpec(id="new-call", path=str(extra))]
        r, trace = build(PlannerRunner, specs, sb.llm, tmp_path / "out", planner_llm=MockLLM(script))
        res = r.run()
    assert res.status is RunStatus.DONE and res.sources_seen == 1
    missing = kinds(trace, "not_read")
    assert [e.data["source_id"] for e in missing] == ["new-call"]
    assert missing[0].data["reason"] == "the planner never loaded it"
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "- new-call (trace seq" in brief
    assert "input problem: not read this run: the planner never loaded it" in brief


def test_fixed_order_reads_every_source_and_reports_nothing_missing(tmp_path):
    with sandbox(only={"t01-contest", "t11-conflict"}) as sb:
        r, trace = build(Runner, list(sb.sources), sb.llm, tmp_path)
        res = r.run()
    assert res.sources_seen == 2 and not kinds(trace, "not_read")
    assert "not read this run" not in open(res.outputs["brief"], encoding="utf-8").read()


def test_a_skipped_source_is_accounted_for_and_not_reported_twice(tmp_path):
    with sandbox(only={"t01-contest"}) as sb:
        specs = list(sb.sources) + [SourceSpec(id="nowhere", path=str(tmp_path / "missing.txt"))]
        r, trace = build(Runner, specs, sb.llm, tmp_path / "out")
        res = r.run()
    assert not kinds(trace, "not_read")  # unreadable: it has its recorded reason
    assert "- nowhere: unreadable" in open(res.outputs["brief"], encoding="utf-8").read()


def test_duplicate_sources_are_read_once_with_one_warning_each(tmp_path):
    with sandbox(only={"t01-contest"}) as sb:
        t01 = sb.sources[0]
        other_spelling = t01.url.replace("http://", "HTTP://") + "#apply"  # same page after normalising
        specs = [t01, replace(t01), replace(t01, id="same-page", url=other_spelling)]
        r, trace = build(Runner, specs, sb.llm, tmp_path)
        res = r.run()
    dups = kinds(trace, "duplicate_source")
    assert [e.data["source_id"] for e in dups] == ["t01-contest", "same-page"]
    assert res.sources_seen == 1
    fetches = [e for e in trace.events if e.tool == "fetch" and e.type.value == "called"]
    assert len(fetches) == 1
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "- t01-contest: duplicate source: this id is listed twice" in brief
    assert "- same-page: duplicate source: same page as t01-contest; read once" in brief
    assert not kinds(trace, "not_read")


class _Gone:
    def get(self, url):
        return FetchResult(url, "gone", status=404, reason="HTTP 404")


def test_records_of_a_source_now_gone_are_not_shown_verified(tmp_path):
    with sandbox(only={"t01-contest"}) as sb:
        specs = list(sb.sources)
        r1, _ = build(Runner, specs, sb.llm, tmp_path, run_id="20270101T000000Z-0001")
        r1.run()
        verified = [r.latest for r in r1.library.records() if r.latest.status is RecordStatus.VERIFIED]
        assert verified
        r2, trace = build(Runner, specs, sb.llm, tmp_path, run_id="20270101T000001Z-0002")
        r2.fetcher = _Gone()
        res = r2.run()
    today = clock.today().isoformat()
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    ics = open(res.outputs["ics"], encoding="utf-8").read()
    assert "BEGIN:VEVENT" not in ics
    for v in verified:
        assert f"| {v.source_id}" not in brief.split("## Problems")[0]  # not in any verified table
        assert (f"source unavailable since {today} (t01-contest: gone: HTTP 404), last verified "
                f"{v.created_at[:10]}: {v.record_id}") in brief
    assert len(kinds(trace, "source_unavailable")) == 1
    assert "- t01-contest: gone: HTTP 404" in brief
    # the library is append-only: nothing was rewritten or demoted
    assert all(r2.library.latest(v.record_id) == v for v in verified)
    assert not any(n for n in res.outputs if n.startswith("notify"))
    # a later run keeps the first day the source was missing
    old = res.outputs["brief"]
    with open(old, encoding="utf-8") as fh:
        text = fh.read().replace(f"since {today}", "since 2026-12-01")
    with open(old, "w", encoding="utf-8") as fh:
        fh.write(text)
    with sandbox(only={"t01-contest"}) as sb:
        r3, _ = build(Runner, specs, sb.llm, tmp_path, run_id="20270101T000002Z-0003")
        r3.fetcher = _Gone()
        res3 = r3.run()
    assert "source unavailable since 2026-12-01 (t01-contest" in open(res3.outputs["brief"], encoding="utf-8").read()
