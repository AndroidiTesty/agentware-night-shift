import socket
import urllib.request
from pathlib import Path

import pytest

from desk.contracts import EventType, FieldKind, LLMRequest, LLMResponse, RecordStatus, RecordVersion
from desk import trace_events as te
from desk.replay import (
    NetworkBlocked, ReplayLLM, ReplayMiss, main, network_blocked, records_from_trace, replay,
    verify_replay,
)
from desk.trace import JsonlTraceSink, MemoryTraceSink, read_trace


def _version(rid, v, value):
    return RecordVersion(rid, FieldKind.DEADLINE, "d", value, f"closes {value}", "s1",
                         RecordStatus.VERIFIED, "exact", "run1", "t", version=v,
                         prev_version=v - 1 or None)


def _synthetic_trace(path: Path) -> list[RecordVersion]:
    stored = [_version("s1:deadline:d", 1, "2027-03-03"), _version("s1:deadline:d", 2, "2027-03-10")]
    req = LLMRequest("extract", "sys", "p", source_id="s1")
    with JsonlTraceSink(path) as s:
        s.emit(te.run_start("run1", mode="mock"))
        call = s.emit(te.llm_called("run1", req))
        s.emit(te.llm_got("run1", call, LLMResponse('{"candidates": []}', "m", 3, 4)))
        for v in stored:
            s.emit(te.appended("run1", v))
        from desk.contracts import RunResult, RunStatus
        s.emit(te.run_end("run1", RunResult("run1", RunStatus.DONE, "ok", "a", "b", versions_written=2)))
    return stored


def test_replay_rebuilds_the_same_records(tmp_path):
    p = tmp_path / "run1.jsonl"
    stored = _synthetic_trace(p)
    rep = replay(p)
    assert rep.records == stored and rep.matches_run_end
    assert verify_replay(p, stored) == []
    assert verify_replay(p, stored[:1]) != []


def test_replay_into_a_sink_gives_the_same_events(tmp_path):
    p = tmp_path / "run1.jsonl"
    _synthetic_trace(p)
    sink = MemoryTraceSink()
    replay(p, sink=sink)
    orig = read_trace(p)
    assert [(e.seq, e.type, e.summary) for e in sink.events] == [(e.seq, e.type, e.summary) for e in orig]


def test_network_is_blocked_during_replay_and_the_attempt_is_reported():
    seen = []
    with network_blocked(seen.append) as attempts:
        with pytest.raises(OSError):
            urllib.request.urlopen("http://example.com/", timeout=2)
        with pytest.raises(NetworkBlocked):
            socket.create_connection(("127.0.0.1", 9))
    assert attempts and seen == attempts
    # restored afterwards
    assert socket.create_connection is not None and "connect" in dir(socket.socket)


def test_replay_llm_answers_only_what_was_recorded(tmp_path):
    p = tmp_path / "run1.jsonl"
    _synthetic_trace(p)
    llm = ReplayLLM(read_trace(p))
    r = llm.complete(LLMRequest("extract", "x", "y", source_id="s1"))
    assert r.recorded and r.text == '{"candidates": []}' and r.cost_usd == 0.0
    with pytest.raises(ReplayMiss):
        llm.complete(LLMRequest("extract", "x", "y", source_id="s2"))


def test_replay_cli_without_monitor(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    p = tmp_path / "run1.jsonl"
    _synthetic_trace(p)
    assert main([str(p), "--no-monitor"]) == 0
    out = capsys.readouterr().out
    assert "2 library version(s) rebuilt" in out and "network attempts refused: 0" in out
    assert main([str(tmp_path / "missing.jsonl"), "--no-monitor"]) == 2


# ------------------------------------------------------------ a real mock run

runner_mod = pytest.importorskip("desk.runner")


def _mock_run(out: Path, only: str) -> Path:
    from desk.cli import main as desk_main
    assert desk_main(["run", "--mock", "--out", str(out), "--only", only]) in (0, 3)
    traces = sorted((out / "traces").glob("*.jsonl"))
    assert traces
    return traces[-1]


def test_replay_of_a_mock_run_gives_the_same_records(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from desk.library import AppendOnlyLibrary
    from desk.policy import DeskPolicy

    out = tmp_path / "out"
    trace = _mock_run(out, "t01-contest,t03-grant,t07-hidden,t11-conflict,t20-schema,t24-call")
    events = read_trace(trace)
    assert events[0].type == EventType.RUN_START and events[-1].type == EventType.RUN_END
    lib_file = DeskPolicy.from_sources([], sandbox=out, owner="owner@deadline-desk.invalid").library_path
    original = [v for r in AppendOnlyLibrary(lib_file).records() for v in r.versions]
    assert original, "the mock run stored nothing"
    key = lambda v: (v.record_id, v.version)
    assert sorted(records_from_trace(events), key=key) == sorted(original, key=key)
    # replay runs with the network blocked and still rebuilds every record
    rep = replay(trace)
    assert rep.network_attempts == [] and rep.matches_run_end


def test_replay_prints_a_verdict_and_fails_on_a_mismatch_with_the_stored_library(tmp_path, capsys,
                                                                                  monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    import json
    out = tmp_path / "out"
    trace = _mock_run(out, "t01-contest,t03-grant")
    capsys.readouterr()
    assert main([str(trace), "--no-monitor"]) == 0
    line = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("replay check:"))
    n = len(records_from_trace(read_trace(trace)))
    assert n and line.startswith(f"replay check: {n} of {n} records match the stored run")
    # change one stored value by hand: the replay must say so and exit nonzero
    lib = out / "library" / "library.jsonl"
    rows = [json.loads(l) for l in lib.read_text(encoding="utf-8").splitlines() if l.strip()]
    rows[0]["quote"] = rows[0]["quote"] + " (edited)"
    lib.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert main([str(trace), "--no-monitor"]) == 1
    text = capsys.readouterr().out
    assert f"replay check: {n - 1} of {n} records match the stored run" in text
    assert "mismatch: " + rows[0]["record_id"] in text
