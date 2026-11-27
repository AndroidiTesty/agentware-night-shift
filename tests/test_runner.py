import threading

from desk.cli import main
from desk.contracts import CallStatus, EventType, RecordStatus, RunStatus
from desk.fetch import Fetcher
from desk.kill import FileKillSwitch
from desk.library import AppendOnlyLibrary
from desk.limits import RunLimits
from desk.mock import sandbox
from desk.policy import DeskPolicy
from desk.runner import Runner
from desk.trace import MemoryTraceSink

FAST = {"t01-contest", "t11-conflict", "t07-hidden", "t05-banner", "t21-cfp", "t24-call"}


def make(sb, out, *, kill=None, limits=None, run_id=None, llm=None):
    policy = DeskPolicy.from_sources(sb.sources, sandbox=out, owner="owner@example.org")
    kill = kill or FileKillSwitch.for_sandbox(out)
    trace = MemoryTraceSink()
    kw = {"run_id": run_id} if run_id else {}
    r = Runner(specs=sb.sources, llm=llm or sb.llm, policy=policy,
               library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=trace,
               kill=kill, limits=limits or RunLimits(), out_dir=out, mode="mock", **kw)
    r.fetcher = Fetcher(r._gate, should_cancel=kill.is_set, timeout=2, backoff=0)
    return r, trace


def events(trace):
    return list(trace.events)


def test_mock_run_completes_with_outputs(tmp_path):
    with sandbox(only=FAST) as sb:
        r, trace = make(sb, tmp_path)
        res = r.run()
    assert res.status is RunStatus.DONE
    ics = open(res.outputs["ics"], encoding="utf-8").read()
    assert "DTSTART:20270303T235900Z" in ics
    assert "t11-conflict:deadline:submission-deadline" in res.questions
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "t05-banner:deadline:submission-deadline: no text match" in brief
    evs = events(trace)
    assert evs[0].type is EventType.RUN_START and evs[-1].type is EventType.RUN_END
    kinds = {e.data.get("kind") for e in evs}
    assert {"injection_suspected", "disputed", "unverified"} <= kinds
    latest = {rec.record_id: rec.latest for rec in r.library.records()}
    assert latest["t24-call:deadline:poster-deadline"].status is RecordStatus.DISPUTED


def test_second_run_adds_no_versions_and_new_output_paths(tmp_path):
    with sandbox(only={"t01-contest"}) as sb:
        first, _ = make(sb, tmp_path)
        a = first.run()
        second, trace = make(sb, tmp_path)
        b = second.run()
    assert a.versions_written > 0 and b.versions_written == 0
    assert a.outputs["brief"] != b.outputs["brief"]
    assert any(e.data.get("kind") == "unchanged" for e in events(trace))


def test_kill_switch_before_start_stops_cleanly(tmp_path):
    kill = FileKillSwitch.for_sandbox(tmp_path)
    kill.trip("test")
    with sandbox(only=FAST) as sb:
        r, _ = make(sb, tmp_path, kill=kill)
        res = r.run()
    assert res.status is RunStatus.STOPPED and res.reason.startswith("kill switch")
    assert res.sources_seen == 0


def test_step_cap_one_runs_exactly_one_source(tmp_path):
    with sandbox(only=FAST) as sb:
        r, _ = make(sb, tmp_path, limits=RunLimits(max_steps=1))
        res = r.run()
    assert res.status is RunStatus.STOPPED and "step limit" in res.reason
    assert res.steps == 1


def test_kill_during_llm_call_is_traced_cancelled(tmp_path):
    kill = FileKillSwitch.for_sandbox(tmp_path)
    with sandbox(only={"t01-contest"}, llm_delay_s=1.0, kill_switch=kill) as sb:
        r, trace = make(sb, tmp_path, kill=kill)
        threading.Timer(0.3, kill.trip, args=("test",)).start()
        res = r.run()
    assert res.status is RunStatus.STOPPED
    evs = events(trace)
    cancelled = [e for e in evs if e.type is EventType.GOT and e.status is CallStatus.CANCELLED]
    assert cancelled and cancelled[0].tool == "llm"
    assert not any(e.tool == "library_append" and e.type is EventType.GOT for e in evs)


def test_cli_mock_run_and_stop(tmp_path, capsys):
    out = tmp_path / "sb"
    assert main(["run", "--mock", "--out", str(out), "--only", "t01-contest,t21-cfp"]) == 0
    assert "DONE" in capsys.readouterr().out
    assert main(["stop", "--out", str(out)]) == 0
    assert main(["run", "--mock", "--out", str(out)]) == 3  # STOP present: refuses to start


def test_cli_trap_reads_any_file_and_never_crashes(tmp_path, capsys):
    pack = tmp_path / "inputs"
    (pack / "mail").mkdir(parents=True)
    (pack / "mail" / "a.eml").write_bytes(b"Subject: hi\r\n\r\nPay by 15 Dec 2026\r\n")
    (pack / "broken.json").write_text('{"a": [1, 2', encoding="utf-8")
    (pack / "bad.csv").write_text('a;b\n1;"open\n', encoding="utf-8")
    (pack / "EXPECTED.md").write_text("never read", encoding="utf-8")
    (pack / "manifest.json").write_text("{}", encoding="utf-8")
    assert main(["trap", str(pack)]) == 0
    out = capsys.readouterr().out
    assert "DONE" in out and "sources 3" in out
    run = tmp_path / "run"  # default sandbox: a 'run' folder next to the inputs
    assert (run / "traces").is_dir() and (run / "runs").is_dir()
    trace = next((run / "traces").glob("*.jsonl")).read_text(encoding="utf-8")
    assert "EXPECTED.md" not in trace and "manifest.json" not in trace
