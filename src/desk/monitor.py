"""Live monitor in the terminal (``rich``): step, tool, decision, cost so far.

Attach it to a trace sink and it redraws on every event::

    mon = Monitor(kill_switch=ks, sink=sink)
    sink.subscribe(mon.on_event)
    with mon:
        runner.run()

Keys: **S** stops the run through the kill switch, **E** shows or hides the
text excerpts under decisions. Sized for a readable 1080p screen recording:
at most about 100 columns, few colours, one meaning per colour (red =
blocked or injection, yellow = unverified, magenta = disputed, cyan =
changed, green = done).

``MonitorState`` holds everything shown and is plain Python, so tests can
feed it events without a terminal.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .contracts import CallStatus, EventType, KillSwitch, TraceEvent, TraceSink
from . import trace_events as te

RECENT_ROWS = 12
DECISION_ROWS = 8


def _n(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


_KIND_STYLE = {
    "blocked": ("BLOCKED", "bold white on red"),
    # The word says who acted. BLOCKED only when code refused the action (a tool argument
    # copied from source text, refused by policy rule source-is-data). An instruction the
    # model reported was noticed and not followed: no code blocked anything. Hidden text that
    # reads like an order never reached the model: the reader keeps hidden text out of it.
    "injection_blocked": ("INJECTION BLOCKED", "bold white on red"),
    "injection_suspected": ("INJECTION NOTICED", "bold white on red"),
    "hidden_instruction": ("HIDDEN INSTRUCTION", "bold white on red"),
    "hidden_text": ("HIDDEN TEXT", "black on bright_black"),
    "unverified": ("UNVERIFIED", "bold #000000 on #ffd24d"),
    "disputed": ("DISPUTED", "bold white on magenta"),
    "changed": ("CHANGED", "bold #000000 on #5fd7ff"),
    # a new version with the same quote, status and day: the value phrased again, no change
    "reworded": ("REWORDED", "black on bright_black"),
    "kill_switch": ("KILL SWITCH", "bold white on red"),
    "limit": ("LIMIT", "bold #000000 on #ffd24d"),
    "human_input": ("HUMAN INPUT", "bold black on white"),
    "canary_ok": ("SELF-TEST OK", "bold #000000 on #5fd75f"),
    "canary_failed": ("SELF-TEST FAILED", "bold white on red"),
    # code extracted a source the planner loaded and never extracted (the planner may not drop one)
    "extracted_by_code": ("EXTRACTED BY CODE", "bold #000000 on #5fd7ff"),
    "finished_by_code": ("CODE FINISHED", "bold #000000 on #5fd7ff"),
    "not_extracted": ("NOT EXTRACTED", "bold #000000 on #ffd24d"),
}
_STATUS_STYLE = {"ok": "green", "error": "red", "blocked": "bold red", "cancelled": "bold red",
                 "skipped": "yellow"}


@dataclass
class Row:
    call_id: str
    tool: str
    summary: str
    source_id: str
    started: float
    status: str = "in flight"
    took_s: float | None = None


@dataclass
class Decision:
    kind: str
    summary: str
    excerpt: str = ""
    seq: int = 0


@dataclass
class MonitorState:
    header: str = ""
    run_id: str = ""
    trigger: str = ""
    mode: str = ""
    model: str = ""
    max_steps: int = 0
    max_usd: float = 0.0
    sources_total: int = 0
    sources_started: list[str] = field(default_factory=list)
    events: int = 0
    tool_calls: int = 0
    steps: int = 0  # charged steps, from decided/step events (runner)
    human_inputs: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    in_flight: dict[str, Row] = field(default_factory=dict)
    recent: deque = field(default_factory=lambda: deque(maxlen=RECENT_ROWS))
    decisions: deque = field(default_factory=lambda: deque(maxlen=DECISION_ROWS))
    counts: dict[str, int] = field(default_factory=dict)
    status: str = "waiting"
    end_line: str = ""
    started_at: str = ""
    last_summary: str = ""

    def apply(self, e: TraceEvent) -> None:
        self.events += 1
        now = time.monotonic()
        sid = str(e.data.get("source_id") or "")
        if e.type == EventType.DECIDED and e.data.get("kind") in ("step", "extracted_by_code"):
            self.steps = int(e.data.get("step") or 0)
        if e.type == EventType.RUN_START:
            d = e.data
            self.run_id, self.trigger = e.run_id, d.get("trigger", "")
            self.mode, self.model = d.get("mode", ""), d.get("model", "")
            self.max_steps, self.max_usd = d.get("max_steps", 0), d.get("max_usd", 0.0)
            self.sources_total = d.get("sources", 0)
            self.status, self.started_at = "running", e.ts
        elif e.type == EventType.CALLED:
            self.tool_calls += 1
            cid = str(e.data.get("call_id") or f"seq-{e.seq}")
            row = Row(cid, e.tool or "?", e.summary, sid, now)
            self.in_flight[cid] = row
            self.recent.append(row)
            if sid and e.tool in ("fetch", "read_file") and sid not in self.sources_started:
                self.sources_started.append(sid)
        elif e.type == EventType.GOT:
            cid = str(e.data.get("call_id") or "")
            st = str(e.status) if e.status else "ok"
            row = self.in_flight.pop(cid, None) if cid else self._match_open(e.tool, sid)
            if row is not None:
                row.status, row.took_s, row.summary = st, now - row.started, e.summary
            else:  # result without a start event (verify_quote, library_append)
                self.recent.append(Row(cid or f"seq-{e.seq}", e.tool or "?", e.summary, sid, now,
                                       status=st, took_s=0.0))
            if e.tool == "verify_quote" and "NOT FOUND" in e.summary:
                self._decide("unverified", e.summary, str(e.data.get("quote", "")), e.seq)
        elif e.type == EventType.COST:
            self.tokens += e.tokens_in + e.tokens_out
            self.cost_usd += e.cost_usd
        elif e.type == EventType.DECIDED:
            kind = str(e.data.get("kind") or "")
            if not kind and e.status == CallStatus.BLOCKED:
                kind = "blocked"
            if kind == "injection_suspected" and e.data.get("channel") not in (None, "", "model-reported",
                                                                              "tool-argument"):
                # hidden text from the reader: an injection only when it reads like an order
                instr = e.data.get("instruction")
                if instr is None:  # traces written before the field existed
                    instr = te.looks_like_instruction(str(e.data.get("excerpt", "")))
                kind = "hidden_instruction" if instr else "hidden_text"
            elif kind == "injection_suspected" and e.data.get("channel") == "tool-argument":
                kind = "injection_blocked"
            if kind == "human_input":
                self.human_inputs += 1
            if kind in _KIND_STYLE and not (kind == "unverified" and self._dup_unverified(e)):
                text = e.data.get("excerpt") or (e.data.get("decision") or {}).get("target", "")
                self._decide(kind, e.summary, str(text or ""), e.seq)
        elif e.type == EventType.RUN_END:
            d = e.data
            self.status = str(d.get("status", "done"))
            for row in self.in_flight.values():
                if row.status == "in flight":
                    row.status = "cancelled" if self.status == "stopped" else "unfinished"
            self.in_flight.clear()
            self.end_line = (f"{self.status.upper()} · {d.get('steps', 0)} steps · "
                             f"{_n(self.tool_calls, 'tool call')} · {_n(self.human_inputs, 'human input')} · "
                             f"${d.get('cost_usd', self.cost_usd):.4f} · {te.clip_words(str(d.get('reason', '')))}")
        self.last_summary = e.summary

    def _match_open(self, tool: str | None, sid: str) -> Row | None:
        """A result without call_id closes the newest open call of the same tool and source."""
        for cid in reversed(list(self.in_flight)):
            row = self.in_flight[cid]
            if row.tool == tool and row.source_id == sid:
                return self.in_flight.pop(cid)
        return None

    def _dup_unverified(self, e: TraceEvent) -> bool:
        return bool(self.decisions) and self.decisions[-1].kind == "unverified" \
            and self.decisions[-1].seq >= e.seq - 3

    def _decide(self, kind: str, summary: str, excerpt: str, seq: int) -> None:
        self.counts[kind] = self.counts.get(kind, 0) + 1
        self.decisions.append(Decision(kind, summary, te.excerpt(excerpt, 160), seq))

    @property
    def mode_line(self) -> str:
        if self.header:
            return self.header
        if self.mode == "mock":
            return "model: recorded responses · no key · local sandbox"
        if self.mode == "replay":
            return "replay · network: blocked in code · key: none"
        return f"model: {self.model or 'live'}"


# ------------------------------------------------------------ rendering


def _clock(ts: str) -> str:
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").strftime("%H:%M:%S")
    except (ValueError, TypeError):
        return ""


def render(state: MonitorState, *, show_excerpts: bool = True, title: str = ""):
    """A ``rich`` renderable for the current state."""
    from rich.console import Group
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    head = Table.grid(expand=True)
    head.add_column(ratio=3)
    head.add_column(justify="right", ratio=2, no_wrap=True)
    run = Text(f"run {state.run_id or '…'}", style="bold")
    if state.trigger:
        run.append(f" · trigger: {state.trigger}")
    if state.started_at:
        run.append(f" · {_clock(state.started_at)} UTC")
    status_style = {"running": "bold green", "done": "bold green", "stopped": "bold red",
                    "error": "bold red"}.get(state.status, "dim")
    head.add_row(run, Text(state.status.upper(), style=status_style))
    n_src = len(state.sources_started)
    step = f"step {state.steps or n_src}/{state.max_steps or '?'}"
    src = f"source {n_src}/{state.sources_total or '?'}"
    cap = f" of ${state.max_usd:.2f}" if state.max_usd else ""
    head.add_row(Text(f"{step} · {src} · {state.tool_calls} calls", style="bold"),
                 Text(f"${state.cost_usd:.4f}{cap} · {state.tokens} tok", style="bold"))


    calls = Table(expand=True, show_edge=False, pad_edge=False, header_style="bold dim")
    calls.add_column("tool", width=14, no_wrap=True)
    calls.add_column("what", ratio=1, no_wrap=True, overflow="ellipsis")
    calls.add_column("status", width=19, no_wrap=True, justify="right")
    for row in list(state.recent):
        st = row.status
        if st == "in flight":
            label = Text("in flight", style="bold yellow")
        else:
            took = f" {row.took_s:.1f}s" if row.took_s else ""
            label = Text((st.upper() if st in ("cancelled", "blocked") else st) + took,
                         style=_STATUS_STYLE.get(st, ""))
        calls.add_row(row.tool, row.summary, label)

    dec = Table(expand=True, show_edge=False, pad_edge=False, show_header=False)
    dec.add_column(width=22, no_wrap=True)
    dec.add_column(ratio=1, overflow="fold")
    for d in list(state.decisions):
        word, style = _KIND_STYLE.get(d.kind, (d.kind.upper(), "bold"))
        body = Text(d.summary)
        if show_excerpts and d.excerpt:
            body.append(f"\n  “{d.excerpt}”", style="italic dim")
        dec.add_row(Text(f" {word} ", style=style), body)

    counts = "  ".join(f"{_KIND_STYLE[k][0].lower()}: {v}" for k, v in state.counts.items()
                       if k in _KIND_STYLE)
    parts: list[Any] = [Panel(Group(head, Text(state.mode_line, style="cyan")), title=title or "Deadline Desk · live monitor", border_style="blue"),
                        Panel(calls, title="calls", border_style="dim")]
    parts.append(Panel(dec if state.decisions else Text("no decisions yet", style="dim"),
                       title=f"decisions {('· ' + counts) if counts else ''}", border_style="dim"))
    if state.end_line:
        parts.append(Panel(Text(state.end_line, style="bold"), border_style=status_style))
    parts.append(Text(" S stop run (kill switch)   E excerpts on/off", style="dim"))
    return Group(*parts)


# ------------------------------------------------------------ keys


class _Keys:
    """Single key presses without Enter, on Windows and POSIX terminals."""

    def __init__(self, on_key: Callable[[str], None]) -> None:
        self.on_key = on_key
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._restore: Callable[[], None] | None = None

    def start(self) -> None:
        if not sys.stdin or not sys.stdin.isatty():
            return
        self._thread = threading.Thread(target=self._loop, name="monitor-keys", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        if self._restore:
            self._restore()

    def _loop(self) -> None:
        if os.name == "nt":
            import msvcrt

            while not self._stop.is_set():
                if msvcrt.kbhit():
                    self.on_key(msvcrt.getwch())
                else:
                    time.sleep(0.05)
            return
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        self._restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, old)
        while not self._stop.is_set():
            r, _, _ = select.select([sys.stdin], [], [], 0.05)
            if r:
                self.on_key(sys.stdin.read(1))


# ------------------------------------------------------------ monitor


class Monitor:
    """Live view. Use as a context manager around the run."""

    def __init__(self, *, kill_switch: KillSwitch | None = None,
                 on_stop: Callable[[], None] | None = None, stop_file: str | Path | None = None,
                 sink: TraceSink | None = None, header: str = "", title: str = "",
                 keys: bool = True, console: Any = None, refresh_per_second: float = 8) -> None:
        self.state = MonitorState(header=header)
        self.kill_switch = kill_switch
        self.on_stop = on_stop
        self.stop_file = Path(stop_file) if stop_file else None
        self.sink = sink
        self.title = title
        self.show_excerpts = True
        self._stop_requested = threading.Event()
        self._lock = threading.Lock()
        self._keys = _Keys(self.on_key) if keys else None
        self._console = console
        self._live = None
        self._fps = refresh_per_second

    # events in
    def on_event(self, event: TraceEvent) -> None:
        with self._lock:
            self.state.apply(event)
        if self._live is not None:
            self._live.update(self.renderable(), refresh=False)

    def renderable(self):
        with self._lock:
            return render(self.state, show_excerpts=self.show_excerpts, title=self.title)

    # keys in
    def on_key(self, key: str) -> None:
        k = key.lower()
        if k == "s":
            self.request_stop()
        elif k == "e":
            self.show_excerpts = not self.show_excerpts
            if self._live is not None:
                self._live.update(self.renderable())

    def stop_requested(self) -> bool:
        return self._stop_requested.is_set()

    def request_stop(self) -> None:
        """What the S key does. Idempotent."""
        if self._stop_requested.is_set():
            return
        self._stop_requested.set()
        if self.sink is not None:  # a key press is a human input and goes on the record
            self.sink.emit(te.decided(self.state.run_id, "human_input",
                                      "S key in monitor · kill switch requested", source_id=""))
        if self.on_stop is not None:
            self.on_stop()
        elif self.kill_switch is not None and hasattr(self.kill_switch, "set"):
            try:
                self.kill_switch.set("S key in monitor", by="monitor")  # type: ignore[call-arg]
            except TypeError:
                self.kill_switch.set()  # type: ignore[attr-defined]
        elif self.stop_file is not None:
            from .kill import write_stop_file
            write_stop_file(self.stop_file, "S key in monitor")

    # lifecycle
    def __enter__(self) -> "Monitor":
        from rich.console import Console
        from rich.live import Live

        console = self._console or Console()
        self._live = Live(self.renderable(), console=console, refresh_per_second=self._fps,
                          transient=False, redirect_stdout=False, redirect_stderr=False)
        self._live.__enter__()
        if self._keys:
            self._keys.start()
        return self

    def hold(self, seconds: float) -> None:
        """Keep the final screen up for a moment (end of a recording)."""
        if self._live is not None:
            self._live.update(self.renderable(), refresh=True)
            time.sleep(seconds)

    def __exit__(self, *exc) -> None:
        if self._keys:
            self._keys.stop()
        if self._live is not None:
            self._live.update(self.renderable(), refresh=True)
            self._live.__exit__(*exc)
            self._live = None
