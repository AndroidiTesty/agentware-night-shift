"""A stop during a live model call: the run stops waiting within a fraction of a
second, and the real client's HTTP request is aborted, not left to run out its
timeout. The server here is a local socket that accepts the request and never
answers, like a slow API."""
import socket
import threading
import time

import pytest

from desk.contracts import CallStatus, EventType, LLMResponse, RunStatus
from desk.kill import FileKillSwitch
from desk.mock import sandbox

from test_runner import make


class IgnoresTheSwitch:
    """A client that does not look at the kill switch and answers after 30 s."""

    model = "slow-test"

    def __init__(self):
        self.cancelled = threading.Event()

    def complete(self, request):
        self.cancelled.wait(30)
        return LLMResponse(text='{"candidates": [], "instructions_seen": []}', model=self.model,
                           tokens_in=1, tokens_out=1, cost_usd=0.0)

    def cancel(self):
        self.cancelled.set()


def test_stop_during_a_model_call_that_ignores_the_switch_ends_the_run_within_two_seconds(tmp_path):
    kill = FileKillSwitch.for_sandbox(tmp_path)
    llm = IgnoresTheSwitch()
    with sandbox(only={"t01-contest"}) as sb:
        r, trace = make(sb, tmp_path, kill=kill, llm=llm)
        threading.Timer(0.5, kill.trip, args=("test",)).start()
        t0 = time.monotonic()
        res = r.run()
        took = time.monotonic() - t0
    assert res.status is RunStatus.STOPPED
    assert took < 2.0, took
    assert llm.cancelled.is_set()                      # the client was asked to abort
    evs = list(trace.events)
    got = [e for e in evs if e.type is EventType.GOT and e.tool == "llm"]
    assert got and got[-1].status is CallStatus.CANCELLED
    assert not any(e.tool == "library_append" and e.type is EventType.GOT for e in evs)


class SilentServer:
    """Accepts connections, reads the request, never answers. Records when each
    connection was closed by the client."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.got_request = threading.Event()
        self.closed_at: list[float] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._hold, args=(conn,), daemon=True).start()

    def _hold(self, conn):
        with conn:
            while True:
                try:
                    data = conn.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    self.closed_at.append(time.monotonic())
                    return
                self.got_request.set()

    def close(self):
        self.sock.close()


def test_real_client_request_is_aborted_on_stop_not_left_to_its_timeout(tmp_path, monkeypatch):
    pytest.importorskip("anthropic")
    from desk.llm import AnthropicClient
    from desk.runner import _TracedLLM, StopRun

    srv = SilentServer()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{srv.port}")
    client = AnthropicClient(timeout=60.0)
    kill = FileKillSwitch.for_sandbox(tmp_path)
    with sandbox(only={"t01-contest"}) as sb:
        r, trace = make(sb, tmp_path, kill=kill, llm=client)
        from desk.contracts import LLMRequest
        req = LLMRequest(purpose="extract", system="s", prompt="p", source_id="t01-contest", attempt=1)
        stopper = threading.Thread(target=lambda: (srv.got_request.wait(10), time.sleep(0.2),
                                                   kill.trip("test")))
        stopper.start()
        t0 = time.monotonic()
        with pytest.raises(StopRun):
            _TracedLLM(r, client).complete(req)
        stopped = time.monotonic() - t0
    assert srv.got_request.is_set()                    # the request really was in flight
    assert stopped < 2.0, stopped
    deadline = time.monotonic() + 2.0                  # the socket closes: request aborted
    while not srv.closed_at and time.monotonic() < deadline:
        time.sleep(0.02)
    srv.close()
    assert srv.closed_at, "the HTTP connection was still open 2 s after the stop"
    assert srv.closed_at[0] - t0 < 4.0
    got = [e for e in trace.events if e.type is EventType.GOT and e.tool == "llm"]
    assert got[-1].status is CallStatus.CANCELLED
