"""Trace sink: one JSONL file per run, one line per ``TraceEvent``.

The sink assigns ``seq`` (1, 2, ...) and writes every event the moment it is
emitted, so a killed run still leaves a readable trace up to its last event.
Listeners (the live monitor) get each event after it is on disk.

Paths in event data are stored relative: a file inside the working folder
relative to it, a file inside the sandbox relative to the sandbox (posix
form). Only a file outside both keeps its absolute path. A trace then
carries no machine path or user name when it is shared.

Hash chain: every line a ``JsonlTraceSink`` writes carries ``prev``, the
sha256 (hex) of the previous line's bytes as written, without its line
ending; line 1 carries ``GENESIS``. Editing, deleting or reordering a line
then breaks the chain at the next line (``verify_chain``, ``desk
verify-trace``). The field is additive: readers ignore it, and a trace
written before the chain has no ``prev`` and is reported as the older format.

Payload conventions that replay and the monitor rely on are in
``desk.trace_events``; this module only stores and reads events.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import threading
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

from .contracts import TraceEvent

Listener = Callable[[TraceEvent], None]

# Environment variables whose values must never reach a trace file.
SECRET_ENV_VARS = ("ANTHROPIC_API_KEY", "DESK_API_KEY")
REDACTED = "[redacted]"

# ``prev`` of the first line of a chained trace.
GENESIS = "0" * 64


def line_hash(raw: bytes | str) -> str:
    """sha256 (hex) of one trace line as written, without its line ending (\n or \r\n)."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    if raw.endswith(b"\r"):
        raw = raw[:-1]
    return hashlib.sha256(raw).hexdigest()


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
            line = json.dumps(self._line_dict(event), ensure_ascii=False, default=str)
            for s in self._secrets:
                if s in line:
                    line = line.replace(s, REDACTED)
                    d = json.loads(line)
                    d.pop("prev", None)
                    event = TraceEvent.from_dict(d)
            self._write(line, event)
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:  # a broken view must never break the run
                pass
        return event

    def _line_dict(self, event: TraceEvent) -> dict[str, Any]:
        return event.to_dict()

    def _write(self, line: str, event: TraceEvent) -> None:  # pragma: no cover
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class JsonlTraceSink(_BaseSink):
    """Append-only JSONL file. Each line is flushed (and optionally fsynced)
    and carries ``prev``, the hash of the line before it (module docstring)."""

    def __init__(self, path: str | Path, *, fsync: bool = False,
                 roots: Iterable[str | Path] | None = None) -> None:
        super().__init__(roots)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._prev = GENESIS
        if self.path.exists():  # continue numbering and the chain, never rewrite old lines
            for ev in read_trace(self.path):
                self._seq = max(self._seq, ev.seq)
            last = _last_line(self.path)
            if last is not None:
                self._prev = line_hash(last)
        self._fh = self.path.open("a", encoding="utf-8", newline="\n")
        self._fsync = fsync

    def _line_dict(self, event: TraceEvent) -> dict[str, Any]:
        d = event.to_dict()
        d["prev"] = self._prev
        return d

    def _write(self, line: str, event: TraceEvent) -> None:
        self._fh.write(line + "\n")
        self._fh.flush()
        self._prev = line_hash(line)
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


def event_source_id(event: TraceEvent) -> str | None:
    sid: Any = event.data.get("source_id")
    if sid:
        return str(sid)
    src = event.data.get("source")
    if isinstance(src, dict) and src.get("id"):
        return str(src["id"])
    return None


def _last_line(path: Path) -> bytes | None:
    lines = [ln for ln in path.read_bytes().split(b"\n") if ln.strip()]
    return lines[-1] if lines else None


@dataclass
class ChainReport:
    """What ``verify_chain`` found. ``chained`` False: an older trace with no ``prev``."""

    lines: int
    chained: bool
    ok: bool
    verdict: str
    broken_at: int = 0


def verify_chain(path: str | Path) -> ChainReport:
    """Walk the hash chain of a trace file line by line, on the bytes as written.

    A torn last line (run killed mid-write, no line ending) is reported but does
    not break the chain. Cutting whole lines off the end leaves a shorter intact
    chain; the verdict says so when the trace does not end at ``run_end``.
    """
    data = Path(path).read_bytes()
    pieces = data.split(b"\n")
    torn = b""
    if pieces and pieces[-1] == b"":
        pieces.pop()
    elif pieces:
        torn = pieces.pop()  # no line ending: the writer may not have finished it
    rows: list[tuple[bytes, dict[str, Any] | None]] = []
    for raw in pieces:
        body = raw[:-1] if raw.endswith(b"\r") else raw
        try:
            d = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            d = None
        rows.append((body, d if isinstance(d, dict) else None))
    if torn:
        try:
            d = json.loads(torn.decode("utf-8"))
            rows.append((torn, d if isinstance(d, dict) else None))
            torn = b""
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
    n = len(rows)
    if not any(d is not None and "prev" in d for _, d in rows):
        return ChainReport(n, False, True,
                           f"{n} lines, no hash chain (older trace format): written before traces "
                           "carried prev, so edits cannot be detected")

    def broken(k: int, why: str) -> ChainReport:
        return ChainReport(n, True, False, f"chain broken at line {k}: {why}", k)

    expected = GENESIS
    last: dict[str, Any] | None = None
    for k, (body, d) in enumerate(rows, 1):
        if d is None:
            return broken(k, "not a JSON object")
        if "prev" not in d:
            return broken(k, "no prev field in a chained trace (line added or edited)")
        if d["prev"] != expected:
            if k == 1:
                return broken(1, "prev is not the genesis value (the first line was deleted or moved)")
            return broken(k, f"prev is not the hash of line {k - 1} (line {k - 1} edited, "
                             "or a line deleted or moved here)")
        expected = line_hash(body)
        last = d
    verdict = f"{n} lines, chain intact"
    if last is not None and last.get("type") != "run_end":
        verdict += " (does not end at run_end: the run was cut short or the tail removed)"
    if torn:
        verdict += "; last line torn (written partly, not chained)"
    return ChainReport(n, True, True, verdict)


def main(argv: list[str] | None = None) -> int:
    """``desk verify-trace <trace.jsonl>``: one verdict line, exit 0 intact / 1 broken."""
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="desk verify-trace",
                                 description="Check the hash chain of a trace file.")
    ap.add_argument("trace", help="path to traces/<run>.jsonl")
    args = ap.parse_args(argv)
    path = Path(args.trace)
    if not path.is_file():
        print(f"desk verify-trace: no such trace: {path}", file=sys.stderr)
        return 2
    rep = verify_chain(path)
    print(f"verify-trace: {rep.verdict}")
    return 0 if rep.ok else 1
