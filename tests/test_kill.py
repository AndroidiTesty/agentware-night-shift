import asyncio
import signal
import threading
import time

import pytest

from desk.contracts import KillSwitch
from desk.kill import STOP_FILE, FileKillSwitch, request_stop, stop_reason
from desk.limits import RunLimits


@pytest.fixture
def ks(tmp_path):
    return FileKillSwitch.for_sandbox(tmp_path, poll_interval=0.01)


def test_protocol_and_initial_state(ks):
    assert isinstance(ks, KillSwitch)
    st = ks.state()
    assert not st.tripped and st.reason is None and st.stop_file.endswith(STOP_FILE)


def test_desk_stop_writes_stop_file(ks, tmp_path):
    path = request_stop(tmp_path, "desk stop")
    assert path.exists() and ks.is_set()
    st = ks.state()
    assert st.tripped and st.by == "file" and "STOP" in st.reason
    before = path.read_text(encoding="utf-8")
    request_stop(tmp_path, "again")  # harmless, does not overwrite
    assert path.read_text(encoding="utf-8") == before


def test_hand_made_stop_file(ks, tmp_path):
    (tmp_path / STOP_FILE).write_text("", encoding="utf-8")
    assert ks.is_set()


def test_stop_by_file_names_no_machine_path(ks, tmp_path):
    """Jeníček k3 N6: the reason goes into the trace as text, so it must not carry the
    absolute path of the STOP file (a user name on a shared trace)."""
    request_stop(tmp_path, "desk stop")
    assert ks.is_set()
    assert ks.reason == "STOP file found in the output folder (desk stop)"
    assert str(tmp_path) not in ks.reason


def test_trip_is_sticky_and_first_reason_wins(ks, tmp_path):
    ks.trip("monitor key S", by="command")
    ks.trip("later")
    assert ks.is_set() and ks.reason == "monitor key S" and ks.state().by == "command"


def test_set_alias(ks):
    ks.set()
    assert ks.is_set() and ks.state().by == "code"


def test_signal_trips_switch(ks):
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signals need the main thread")
    assert ks.install_signal_handlers()
    try:
        signal.raise_signal(signal.SIGINT)
        assert ks.is_set() and ks.state().by == "signal" and "SIGINT" in ks.reason
    finally:
        ks.restore_signal_handlers()


def test_install_outside_main_thread_returns_false(ks):
    out = []
    t = threading.Thread(target=lambda: out.append(ks.install_signal_handlers()))
    t.start()
    t.join()
    assert out == [False]


def test_thread_safe_trip(ks):
    barrier = threading.Barrier(16)

    def go(i):
        barrier.wait()
        ks.trip(f"thread {i}")
        assert ks.is_set()
    threads = [threading.Thread(target=go, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert ks.reason.startswith("thread ")


def test_wait_returns_when_file_appears(ks, tmp_path):
    threading.Timer(0.05, request_stop, args=(tmp_path,)).start()
    t0 = time.monotonic()
    assert ks.wait(timeout=2.0)
    assert time.monotonic() - t0 < 1.5
    other = FileKillSwitch(tmp_path / "nope" / STOP_FILE, poll_interval=0.01)
    assert other.wait(timeout=0.05) is False


def test_stop_mid_download_cancels_call_and_nothing_completes_after(ks):
    """A long fetch raced against the switch is cancelled; no 'got ok' after the stop."""
    events = []

    async def fake_download():
        events.append("called")
        for _ in range(100):
            await asyncio.sleep(0.01)  # chunks
        events.append("got ok")

    async def run():
        task = asyncio.create_task(fake_download())
        stopper = asyncio.create_task(ks.wait_async())
        asyncio.get_running_loop().call_later(0.05, ks.trip, "desk stop", "command")
        done, _ = await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if stopper in done:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                events.append("got cancelled")
        events.append(("stopped_at", len(events)))

    asyncio.run(run())
    assert events[:2] == ["called", "got cancelled"]
    assert "got ok" not in events


def test_stop_reason_kill_first_then_limits(ks):
    lim = RunLimits(max_steps=1)
    assert stop_reason(ks, lim) is None
    lim.charge(steps=1)
    assert stop_reason(ks, lim).startswith("step limit")
    ks.trip("desk stop", by="command")
    assert stop_reason(ks, lim) == "kill switch: desk stop"
    assert stop_reason(None, None) is None
