"""Hash chain of the JSONL trace: each line's ``prev`` is the sha256 of the line before it."""
import json
import threading
import time

import pytest

from desk.contracts import EventType, RunStatus, TraceEvent
from desk.trace import GENESIS, JsonlTraceSink, line_hash, read_trace, verify_chain
from desk.trace import main as verify_main


def ev(summary, type_=EventType.DECIDED):
    return TraceEvent("run1", type_, summary)


def write_trace(path, n=5):
    with JsonlTraceSink(path) as s:
        s.emit(ev("start", EventType.RUN_START))
        for i in range(n - 2):
            s.emit(ev(f"step {i}"))
        s.emit(ev("end", EventType.RUN_END))
    return path


def lines(path):
    return path.read_bytes().split(b"\n")[:-1]


def put(path, rows):
    path.write_bytes(b"".join(r + b"\n" for r in rows))


def test_intact_chain(tmp_path, capsys):
    p = write_trace(tmp_path / "t.jsonl")
    rows = [json.loads(r) for r in lines(p)]
    assert rows[0]["prev"] == GENESIS
    assert rows[1]["prev"] == line_hash(lines(p)[0])
    rep = verify_chain(p)
    assert rep.chained and rep.ok and rep.lines == 5
    assert verify_main([str(p)]) == 0
    assert capsys.readouterr().out.strip() == "verify-trace: 5 lines, chain intact"
    # readers ignore the field: events read back unchanged
    assert [e.summary for e in read_trace(p)] == ["start", "step 0", "step 1", "step 2", "end"]


def test_edited_line_is_detected(tmp_path, capsys):
    p = write_trace(tmp_path / "t.jsonl")
    rows = lines(p)
    rows[2] = rows[2].replace(b"step 1", b"step X")
    put(p, rows)
    rep = verify_chain(p)
    assert not rep.ok and rep.broken_at == 4
    assert verify_main([str(p)]) == 1
    assert "chain broken at line 4" in capsys.readouterr().out


def test_deleted_line_is_detected(tmp_path):
    p = write_trace(tmp_path / "t.jsonl")
    rows = lines(p)
    put(p, rows[:2] + rows[3:])
    rep = verify_chain(p)
    assert not rep.ok and rep.broken_at == 3
    put(p, rows[1:])  # the first line gone
    rep = verify_chain(p)
    assert not rep.ok and rep.broken_at == 1 and "genesis" in rep.verdict


def test_reordered_lines_are_detected(tmp_path):
    p = write_trace(tmp_path / "t.jsonl")
    rows = lines(p)
    rows[1], rows[2] = rows[2], rows[1]
    put(p, rows)
    rep = verify_chain(p)
    assert not rep.ok and rep.broken_at == 2


def test_crlf_line_endings_still_verify(tmp_path):
    """A checkout that turned \\n into \\r\\n changes no line's content."""
    p = write_trace(tmp_path / "t.jsonl")
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    assert verify_chain(p).ok


def test_old_format_trace_is_reported_not_failed(tmp_path, capsys):
    p = tmp_path / "old.jsonl"
    p.write_text("".join(json.dumps(ev(f"e{i}").to_dict() | {"seq": i + 1}) + "\n" for i in range(3)),
                 encoding="utf-8")
    rep = verify_chain(p)
    assert not rep.chained and rep.ok
    assert verify_main([str(p)]) == 0
    out = capsys.readouterr().out
    assert "no hash chain (older trace format)" in out


def test_committed_traces_stay_readable(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "examples"
    traces = sorted(root.rglob("traces/*.jsonl"))[:5]
    if not traces:
        pytest.skip("no committed example traces")
    for t in traces:
        rep = verify_chain(t)
        assert rep.ok, (t, rep.verdict)


def test_appending_to_a_trace_continues_the_chain(tmp_path):
    p = write_trace(tmp_path / "t.jsonl")
    with JsonlTraceSink(p) as s:
        s.emit(ev("more"))
    assert verify_chain(p).ok


def test_torn_last_line_does_not_break_the_chain(tmp_path):
    p = write_trace(tmp_path / "t.jsonl")
    with p.open("ab") as fh:
        fh.write(b'{"run_id": "run1", "ty')
    rep = verify_chain(p)
    assert rep.ok and "torn" in rep.verdict


def test_replay_prints_the_chain_line(tmp_path, capsys):
    from desk.replay import main as replay_main
    p = write_trace(tmp_path / "t.jsonl")
    replay_main([str(p), "--no-monitor"])
    assert "chain check: 5 lines, chain intact" in capsys.readouterr().out
    rows = lines(p)
    rows[1] = rows[1].replace(b"step 0", b"step Y")
    put(p, rows)
    assert replay_main([str(p), "--no-monitor"]) == 1
    assert "chain check: chain broken at line 3" in capsys.readouterr().out


def test_stop_mid_run_leaves_a_valid_chain_ending_at_run_end(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    runner_mod = pytest.importorskip("desk.runner")
    from desk.fetch import Fetcher
    from desk.kill import FileKillSwitch, request_stop
    from desk.library import AppendOnlyLibrary
    from desk.limits import RunLimits
    from desk.mock import sandbox
    from desk.policy import DeskPolicy

    out = tmp_path / "out"
    kill = FileKillSwitch.for_sandbox(out)
    only = {"t01-contest", "t03-grant", "t04-unchanged", "t07-hidden"}
    with sandbox(only=only, llm_delay_s=0.3, kill_switch=kill) as sb:
        policy = DeskPolicy.from_sources(sb.sources, sandbox=out, owner="owner@deadline-desk.invalid")
        trace_path = policy.path_for("traces", "c1.jsonl")
        with JsonlTraceSink(trace_path) as sink:
            runner = runner_mod.Runner(
                specs=sb.sources, llm=sb.llm, policy=policy,
                library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=sink,
                kill=kill, limits=RunLimits(max_steps=50, max_usd=0.5), out_dir=out,
                run_id="c1", mode="mock")
            runner.fetcher = Fetcher(runner._gate, should_cancel=kill.is_set, timeout=2, backoff=0.1)

            def stop_during_second_call():
                while len(sb.llm.calls) < 2:
                    time.sleep(0.02)
                request_stop(out, "desk stop")

            threading.Thread(target=stop_during_second_call, daemon=True).start()
            result = runner.run()

    assert result.status == RunStatus.STOPPED
    rep = verify_chain(trace_path)
    assert rep.chained and rep.ok, rep.verdict
    assert rep.verdict.endswith("chain intact")  # ends at run_end
    assert read_trace(trace_path)[-1].type == EventType.RUN_END
