"""Kill switch latency, the short version of scripts/kill_latency.py.

STOP is pressed (the STOP file, as ``desk stop`` writes it) during a real mock run while a call
is in flight. The assertion that matters: no tool or model call starts or completes after STOP.
The time bound is generous on purpose (a slow CI machine must not fail it); the measured
numbers are in examples/kill_latency/RESULTS.md.
"""
import importlib.util
import random
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "kill_latency.py"
_spec = importlib.util.spec_from_file_location("kill_latency", SCRIPT)
kl = importlib.util.module_from_spec(_spec)
sys.modules["kill_latency"] = kl
_spec.loader.exec_module(kl)

BOUND_MS = 2000


@pytest.fixture(autouse=True)
def _no_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.mark.parametrize("scenario", ["model", "fetch"])
def test_stop_during_a_call_in_flight_leaves_zero_calls_after_stop(scenario, tmp_path):
    p = kl.one_press(scenario, 1, random.Random(7), tmp_path)
    assert p.in_flight, "STOP must land while the call is in flight for this test to mean anything"
    assert p.ended == "cancelled"
    assert p.calls_after == 0 and p.completed_after == 0
    assert p.exit_code == 3  # STOPPED
    assert p.to_run_end_ms < BOUND_MS


def test_fetch_waiting_for_a_silent_server_is_cancelled_without_waiting_for_the_timeout():
    """A server that accepts the connection and never answers: before the fix, a stop waited
    out the whole fetch timeout (20 s live); now the wait looks at the switch every 50 ms."""
    from desk.fetch import Fetcher

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    held = []
    stop = threading.Event()

    def accept():
        try:
            conn, _ = srv.accept()
            held.append(conn)
            stop.wait(10)
        except OSError:
            pass

    threading.Thread(target=accept, daemon=True).start()
    pressed = threading.Event()
    threading.Timer(0.3, pressed.set).start()
    f = Fetcher(lambda url: (True, "ok"), timeout=30, respect_robots=False, should_cancel=pressed.is_set)
    t0 = time.monotonic()
    try:
        res = f.get(f"http://127.0.0.1:{port}/never")
    finally:
        stop.set()
        for c in held:
            c.close()
        srv.close()
    assert res.outcome == "cancelled"
    assert time.monotonic() - t0 < 2.0
