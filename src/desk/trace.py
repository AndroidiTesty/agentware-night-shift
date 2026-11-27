"""Trace sink: one JSONL file per run, one line per ``TraceEvent``.

The sink assigns ``seq`` (1, 2, ...) and writes every event the moment it is
emitted, so a killed run still leaves a readable trace up to its last event.
Listeners (the live monitor) get each event after it is on disk.

Paths in event data are stored relative: a file inside the working folder
relative to it, a file inside the sandbox relative to the sandbox (posix
form). Only a file outside both keeps its absolute path. A trace then
carries no machine path or user name when it is shared.

Payload conventions that replay and the monitor rely on are in
``desk.trace_events``; this module only stores and reads events.
"""
from __future__ import annotations

import dataclasses
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from .contracts import TraceEvent

Listener = Callable[[TraceEvent], None]

# Environment variables whose values must never reach a trace file.
SECRET_ENV_VARS = ("ANTHROPIC_API_KEY", "DESK_API_KEY")
REDACTED = "[redacted]"


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def relative_path(value: str, roots: Iterable[str | Path]) -> str:
    """``value`` relative to the first root that contains it (posix form).

    Anything that is not an absolute path inside one of ``roots`` (URLs,
    text, relative paths, files elsewhere) comes back unchanged.
    """
    if not value or "\n" in value or len(value) > 1024 or "://" in value:
        return value
    if not os.path.isabs(value) or (os.name == "nt" and not os.path.splitdrive(value)[0]):
        return value
    full = _norm(value)
    for root in roots:
        base = _norm(str(root))
        if full == base:
            return "."
        if full.startswith(base.rstrip("\\/") + os.sep):
            return Path(os.path.relpath(os.path.abspath(value), os.path.abspath(str(root)))).as_posix()
    return value


def _relativize(obj: Any, roots: tuple[str, ...]) -> Any:
    if isinstance(obj, str):
        return relative_path(obj, roots)
    if isinstance(obj, dict):
        return {k: _relativize(v, roots) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_relativize(v, roots) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_relativize(v, roots) for v in obj)
    return obj


def _secret_values() -> list[str]:
    vals = []
    for name in SECRET_ENV_VARS:
        v = os.environ.get(name, "")
        if len(v) >= 12:  # short values would redact ordinary words
            vals.append(v)
    return vals


class _BaseSink:
    """Assigns seq, makes paths relative, redacts secrets, calls listeners.
    Subclasses persist.

    ``roots``: folders paths are made relative to, in order (default: the
    working folder). The CLI passes the working folder and the sandbox.
    """

    def __init__(self, roots: Iterable[str | Path] | None = None) -> None:
        self._roots = tuple(str(r) for r in (roots if roots is not None else (Path.cwd(),)))
        self._lock = threading.Lock()
        self._seq = 0
        self._listeners: list[Listener] = []
        self._secrets = _secret_values()

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def unsubscribe(self, listener: Listener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    @property
    def last_seq(self) -> int:
        return self._seq

    def emit(self, event: TraceEvent) -> TraceEvent:
        with self._lock:
            if event.seq and event.seq > self._seq:
                self._seq = event.seq
            else:
                self._seq += 1
                event = dataclasses.replace(event, seq=self._seq)
            if self._roots and event.data:
                event = dataclasses.replace(event, data=_relativize(event.data, self._roots))
            line = json.dumps(event.to_dict(), ensure_ascii=False, default=str)
            for s in self._secrets:
                if s in line:
                    line = line.replace(s, REDACTED)
                    event = TraceEvent.from_dict(json.loads(line))
            self._write(line, event)
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:  # a broken view must never break the run
                pass
        return event

    def _write(self, line: str, event: TraceEvent) -> None:  # pragma: no cover
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class JsonlTraceSink(_BaseSink):
    """Append-only JSONL file. Each line is flushed (and optionally fsynced)."""

    def __init__(self, path: str | Path, *, fsync: bool = False,
                 roots: Iterable[str | Path] | None = None) -> None:
        super().__init__(roots)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():  # continue numbering, never rewrite old lines
            for ev in read_trace(self.path):
                self._seq = max(self._seq, ev.seq)
        self._fh = self.path.open("a", encoding="utf-8", newline="\n")
        self._fsync = fsync

    def _write(self, line: str, event: TraceEvent) -> None:
        self._fh.write(line + "\n")
        self._fh.flush()
        if self._fsync:
            os.fsync(self._fh.fileno())

    def close(self) -> None:
        with self._lock:
            if not self._fh.closed:
                self._fh.close()


class MemoryTraceSink(_BaseSink):
    """Keeps events in a list. For tests and for replay into the monitor."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[TraceEvent] = []

    def _write(self, line: str, event: TraceEvent) -> None:
        self.events.append(event)


class NullTraceSink(_BaseSink):
    def _write(self, line: str, event: TraceEvent) -> None:
        pass


def iter_trace(path: str | Path) -> Iterator[TraceEvent]:
    """Read a trace. A torn last line (run killed mid-write) is skipped."""
    with Path(path).open("r", encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                d = json.loads(raw)
            except json.JSONDecodeError:
                continue
            try:
                yield TraceEvent.from_dict(d)
            except (KeyError, ValueError):
                continue


def read_trace(path: str | Path) -> list[TraceEvent]:
    return list(iter_trace(path))


def write_trace(path: str | Path, events: Iterable[TraceEvent]) -> Path:
    with JsonlTraceSink(path) as sink:
        for ev in events:
            sink.emit(ev)
    return Path(path)


def event_source_id(event: TraceEvent) -> str | None:
    sid: Any = event.data.get("source_id")
    if sid:
        return str(sid)
    src = event.data.get("source")
    if isinstance(src, dict) and src.get("id"):
        return str(src["id"])
    return None
