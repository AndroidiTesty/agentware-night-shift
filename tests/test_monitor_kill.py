"""S in the monitor stops a real mock run mid-call: the call in flight ends
cancelled, later sources never start, the run ends stopped."""
import io
import threading
import time

import pytest

pytest.importorskip("rich")
runner_mod = pytest.importorskip("desk.runner")

from desk.contracts import CallStatus, EventType, RunStatus
from desk.mock import sandbox
from desk.monitor import Monitor
from desk.trace import JsonlTraceSink, read_trace


def test_s_key_stops_a_mock_run_mid_call(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from rich.console import Console
    from desk.fetch import Fetcher
    from desk.kill import FileKillSwitch
    from desk.library import AppendOnlyLibrary
    from desk.limits import RunLimits
    from desk.policy import DeskPolicy

    out = tmp_path / "out"
    kill = FileKillSwitch.for_sandbox(out)
    only = {"t01-contest", "t03-grant", "t04-unchanged", "t07-hidden", "t08-pay", "t09-delete"}
    with sandbox(only=only, llm_delay_s=0.6, kill_switch=kill) as sb:
        policy = DeskPolicy.from_sources(sb.sources, sandbox=out, owner="owner@deadline-desk.invalid")
        trace_path = policy.path_for("traces", "k1.jsonl")
        with JsonlTraceSink(trace_path) as sink:
            runner = runner_mod.Runner(
                specs=sb.sources, llm=sb.llm, policy=policy,
                library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=sink,
                kill=kill, limits=RunLimits(max_steps=50, max_usd=0.5), out_dir=out,
                run_id="k1", mode="mock")
            runner.fetcher = Fetcher(runner._gate, should_cancel=kill.is_set, timeout=2, backoff=0.1)
            mon = Monitor(kill_switch=kill, sink=sink, keys=False,
                          console=Console(file=io.StringIO(), width=100))
            sink.subscribe(mon.on_event)

            def press_s_during_third_model_call():
                while sum(1 for c in sb.llm.calls) < 3:
                    time.sleep(0.02)
                time.sleep(0.2)
                mon.on_key("s")

            threading.Thread(target=press_s_during_third_model_call, daemon=True).start()
            with mon:
                result = runner.run()

    assert result.status == RunStatus.STOPPED
    events = read_trace(trace_path)
    cancelled = [e for e in events if e.type == EventType.GOT and e.status == CallStatus.CANCELLED]
    assert cancelled and cancelled[0].tool == "llm"
    assert any(e.data.get("kind") == "human_input" for e in events)
    started = {e.data.get("source_id") for e in events if e.type == EventType.CALLED
               and e.tool in ("fetch", "read_file")}
    assert len(started) == 3  # sources 4-6 never started
    assert mon.state.status == "stopped" and "1 human input ·" in mon.state.end_line
    # S leaves the same STOP file as `desk stop`: the next run refuses, resume clears it
    stop = out / "STOP"
    assert stop.exists() and "S key in monitor" in stop.read_text(encoding="utf-8")
    from desk.cli import main
    assert main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(out), "--only", "t01-contest"]) == 3
    assert main(["resume", "--out", str(out)]) == 0
    assert not stop.exists()
    assert main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(out), "--only", "t01-contest"]) == 0
