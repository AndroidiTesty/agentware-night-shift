"""``desk replay <trace>``: the same run again, with no network and no key.

Replay reads a JSONL trace and plays its events in order (optionally at the
original pace, sped up) into the live monitor or a new sink. Every socket
connection is refused in code while it runs; an attempt is itself traced.
From the events it rebuilds what the run stored: the library versions, the
model answers and the sources it saw. A replay of a test run therefore
yields the same records as the original run, checked by ``verify_replay``.

Replay never calls a model and never reads ``.env``.
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from .contracts import (
    Action, EventType, LLMRequest, LLMResponse, PolicyDecision, RecordVersion,
    RunResult, RunStatus, Source, TraceEvent, TraceSink,
)
from . import trace_events as te
from .trace import read_trace

REPLAY_HEADER = "replay · network: blocked in code · key: none"


class NetworkBlocked(ConnectionRefusedError):
    """Raised for any connection attempt during replay."""


class ReplayMiss(LookupError):
    """The trace has no recorded answer for this model request."""


# ------------------------------------------------------------ network guard

_guard_lock = threading.Lock()


@contextmanager
def network_blocked(on_attempt: Callable[[str], None] | None = None) -> Iterator[list[str]]:
    """Refuse every outgoing connection and DNS lookup inside the block.

    Yields the list of refused targets. ``on_attempt(target)`` is called for
    each one (replay uses it to write the attempt into the trace).
    """
    attempts: list[str] = []

    def refuse(target: Any) -> None:
        t = str(target)
        attempts.append(t)
        if on_attempt:
            try:
                on_attempt(t)
            except Exception:
                pass
        raise NetworkBlocked(f"network blocked in replay: {t}")

    def connect(self, address, *a, **k):  # noqa: ANN001
        refuse(address)

    def connect_ex(self, address, *a, **k):  # noqa: ANN001
        refuse(address)

    def create_connection(address, *a, **k):  # noqa: ANN001
        refuse(address)

    def getaddrinfo(host, port, *a, **k):  # noqa: ANN001
        refuse(f"{host}:{port}")

    with _guard_lock:
        saved = (socket.socket.connect, socket.socket.connect_ex, socket.create_connection,
                 socket.getaddrinfo)
        socket.socket.connect = connect  # type: ignore[method-assign]
        socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]
        socket.create_connection = create_connection  # type: ignore[assignment]
        socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]
    try:
        yield attempts
    finally:
        with _guard_lock:
            (socket.socket.connect, socket.socket.connect_ex, socket.create_connection,
             socket.getaddrinfo) = saved


# ------------------------------------------------------------ what a trace holds


def run_result_from_dict(d: dict[str, Any]) -> RunResult:
    return RunResult(run_id=d["run_id"], status=RunStatus(d["status"]), reason=d.get("reason", ""),
                     started_at=d.get("started_at", ""), ended_at=d.get("ended_at", ""),
                     steps=d.get("steps", 0), sources_seen=d.get("sources_seen", 0),
                     versions_written=d.get("versions_written", 0),
                     questions=tuple(d.get("questions", [])), tokens=d.get("tokens", 0),
                     cost_usd=d.get("cost_usd", 0.0), outputs=dict(d.get("outputs", {})))


def records_from_trace(events: list[TraceEvent]) -> list[RecordVersion]:
    """Library versions the run stored, in the order it stored them."""
    out = []
    for e in events:
        if e.type == EventType.GOT and e.tool == "library_append" and "version" in e.data:
            out.append(RecordVersion.from_dict(e.data["version"]))
    return out


def sources_from_trace(events: list[TraceEvent]) -> dict[str, Source]:
    out: dict[str, Source] = {}
    for e in events:
        if e.type == EventType.SAW and isinstance(e.data.get("source"), dict):
            s = Source.from_dict(e.data["source"])
            out[s.id] = s
    return out


def run_end_from_trace(events: list[TraceEvent]) -> RunResult | None:
    for e in reversed(events):
        if e.type == EventType.RUN_END and e.data.get("run_id"):
            return run_result_from_dict(e.data)
    return None


class ReplayLLM:
    """``LLMClient`` that answers from the model answers recorded in a trace.

    Lets a runner re-execute a traced run without a key: same request
    (purpose, source_id, attempt) -> same answer, ``recorded=True``.
    """

    name = "replay"

    def __init__(self, events: list[TraceEvent]) -> None:
        self.model = "replay"
        self._answers: dict[tuple[str, str, int], LLMResponse] = {}
        for e in events:
            if e.type == EventType.GOT and e.tool == "llm" and "response" in e.data:
                r = e.data.get("request", {})
                d = e.data["response"]
                resp = LLMResponse(text=d.get("text", ""), model=d.get("model", ""),
                                   tokens_in=d.get("tokens_in", 0), tokens_out=d.get("tokens_out", 0),
                                   cost_usd=0.0, stop_reason=d.get("stop_reason", "end_turn"),
                                   recorded=True)
                self._answers[(r.get("purpose", ""), r.get("source_id", ""),
                               int(r.get("attempt", 1)))] = resp

    def __len__(self) -> int:
        return len(self._answers)

    def complete(self, request: LLMRequest) -> LLMResponse:
        key = (request.purpose, request.source_id, request.attempt)
        if key not in self._answers:
            raise ReplayMiss(f"no recorded answer for {key}")
        return self._answers[key]


# ------------------------------------------------------------ playing a trace


def _ts(e: TraceEvent) -> float | None:
    try:
        return datetime.strptime(e.ts, "%Y-%m-%dT%H:%M:%S.%fZ").timestamp()
    except (ValueError, TypeError):
        return None


@dataclass
class ReplayReport:
    trace: str
    run_id: str
    events: int
    records: list[RecordVersion]
    result: RunResult | None
    network_attempts: list[str] = field(default_factory=list)

    @property
    def matches_run_end(self) -> bool:
        """The rebuilt library agrees with the run's own count of written versions."""
        if self.result is None:
            return False
        return self.result.versions_written == len(self.records)

    def summary(self) -> str:
        st = str(self.result.status).upper() if self.result else "NO RUN_END (torn trace)"
        return (f"replay of {self.run_id}: {self.events} events · {len(self.records)} library "
                f"version(s) rebuilt · run ended {st} · network attempts refused: "
                f"{len(self.network_attempts)}")


def replay(trace_path: str | Path, *, sink: TraceSink | None = None, speed: float = 0.0,
           max_gap_s: float = 2.0, stop: Callable[[], bool] | None = None) -> ReplayReport:
    """Play ``trace_path`` into ``sink`` (e.g. a ``MemoryTraceSink`` the monitor listens to).

    ``speed`` 0 plays as fast as possible; 4 plays at four times the original
    pace (gaps capped at ``max_gap_s`` of replay time). ``stop()`` returning
    True ends the replay early (the S key in the monitor).
    """
    events = read_trace(trace_path)
    run_id = events[0].run_id if events else ""

    def on_attempt(target: str) -> None:
        if sink is not None:
            sink.emit(te.policy(run_id, PolicyDecision(
                Action.FETCH, False, "replay: network blocked in code", target=target,
                rule="replay-offline")))

    with network_blocked(on_attempt) as attempts:
        prev = None
        for e in events:
            if stop is not None and stop():
                break
            if speed > 0:
                t = _ts(e)
                if prev is not None and t is not None:
                    time.sleep(min(max(0.0, (t - prev) / speed), max_gap_s))
                prev = t if t is not None else prev
            if sink is not None:
                sink.emit(e)
    return ReplayReport(trace=str(trace_path), run_id=run_id, events=len(events),
                        records=records_from_trace(events), result=run_end_from_trace(events),
                        network_attempts=list(attempts))


def comparable(v: RecordVersion) -> tuple:
    """What must be equal between a run and its replay (timestamps aside)."""
    return (v.record_id, v.version, v.prev_version, v.value, v.quote, v.status, v.reason,
            v.alternatives, v.zone_note, v.speaker, v.run_id)


def verify_replay(trace_path: str | Path, original: list[RecordVersion]) -> list[str]:
    """Differences between the records a run stored and what its trace replays.

    Empty list = the replay yields the same records.
    """
    rebuilt = replay(trace_path).records
    a = [comparable(v) for v in original]
    b = [comparable(v) for v in rebuilt]
    if a == b:
        return []
    diffs = [f"count: run {len(a)} vs replay {len(b)}"] if len(a) != len(b) else []
    for x, y in zip(a, b):
        if x != y:
            diffs.append(f"{x[0]} v{x[1]}: run {x} vs replay {y}")
    return diffs


# ------------------------------------------------------------ CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="desk replay",
                                 description="Replay a traced run with no network and no key.")
    ap.add_argument("trace", help="path to traces/<run>.jsonl")
    ap.add_argument("--speed", type=float, default=4.0,
                    help="pace relative to the original run (0 = as fast as possible)")
    ap.add_argument("--no-monitor", action="store_true", help="print a summary only")
    args = ap.parse_args(argv)

    path = Path(args.trace)
    if not path.is_file():
        print(f"desk replay: no such trace: {path}", file=sys.stderr)
        return 2
    from .trace import MemoryTraceSink

    sink = MemoryTraceSink()
    if args.no_monitor:
        report = replay(path, sink=sink, speed=0)
    else:
        from .monitor import Monitor

        mon = Monitor(header=REPLAY_HEADER, keys=True, title=f"replay · {path.name}")
        sink.subscribe(mon.on_event)
        with mon:
            report = replay(path, sink=sink, speed=args.speed, stop=mon.stop_requested)
            mon.hold(1.5)
    print(report.summary())
    for v in report.records:
        print(f"  {v.record_id} v{v.version} · {v.status} · {v.value!s} · \"{te.excerpt(v.quote, 70)}\"")
    return 0 if report.result is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
