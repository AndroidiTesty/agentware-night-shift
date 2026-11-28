"""Kill switch. Implements ``contracts.KillSwitch``.

Three ways to stop a run, all ending in the same state:
- ``desk stop`` (``request_stop``) writes a ``STOP`` file into the sandbox,
- a human creates the ``STOP`` file by hand (any content),
- a signal (Ctrl+C / SIGINT, SIGTERM, SIGBREAK on Windows) when signal
  handlers are installed, or ``trip()`` from code, e.g. the monitor's S key.

Once tripped the switch stays tripped for the life of the object. The state
is guarded by a lock and an ``Event``, so worker threads, the fetch loop and
the monitor can all read and trip it safely. ``wait`` and ``wait_async`` let
long calls sleep until the switch trips instead of polling in a busy loop.
"""
from __future__ import annotations

import asyncio
import signal
import threading
from dataclasses import dataclass
from pathlib import Path

from .contracts import utc_now

STOP_FILE = "STOP"


@dataclass(frozen=True)
class KillState:
    tripped: bool
    reason: str | None
    by: str | None       # "file", "signal", "command", "code"
    at: str | None
    stop_file: str

    def to_dict(self) -> dict:
        return dict(self.__dict__)


class FileKillSwitch:
    def __init__(self, stop_file: Path | str, *, poll_interval: float = 0.1):
        self.stop_file = Path(stop_file)
        self.poll_interval = poll_interval
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason: str | None = None
        self._by: str | None = None
        self._at: str | None = None
        self._old_handlers: dict[int, object] = {}

    @classmethod
    def for_sandbox(cls, sandbox: Path | str, **kw) -> "FileKillSwitch":
        return cls(Path(sandbox) / STOP_FILE, **kw)

    # ------------------------------------------------------------ state

    def trip(self, reason: str = "stopped from code", by: str = "code") -> None:
        with self._lock:
            if self._event.is_set():
                return  # first reason wins
            self._reason, self._by, self._at = reason, by, utc_now()
            self._event.set()
        if by != "file":
            # Every stop (S key, signal, code) leaves the same STOP file as `desk stop`, so the
            # next run refuses to start until a person runs `desk resume`.
            write_stop_file(self.stop_file, f"{reason} ({by})")

    def is_set(self) -> bool:
        if self._event.is_set():
            return True
        try:
            exists = self.stop_file.exists()
        except OSError:
            exists = False
        if exists:
            self.trip(self._file_reason(), by="file")
            return True
        return False

    def _file_reason(self) -> str:
        """The reason for a stop by file, without the machine path: the file's own text
        (who wrote it and why), so a shared trace carries no user name."""
        try:
            text = self.stop_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            text = ""
        text = " ".join(text.split()[1:]) if text[:4].isdigit() else text  # drop the timestamp
        return f"{self.stop_file.name} file found in the output folder" + (f" ({text[:120]})" if text else "")

    def set(self, reason: str = "stopped from code", by: str = "code") -> None:
        """Alias of ``trip`` (threading.Event style)."""
        self.trip(reason, by)

    @property
    def reason(self) -> str | None:
        self.is_set()
        with self._lock:
            return self._reason

    def state(self) -> KillState:
        tripped = self.is_set()
        with self._lock:
            return KillState(tripped, self._reason, self._by, self._at, str(self.stop_file))

    def wait(self, timeout: float | None = None) -> bool:
        """Block until tripped or ``timeout`` seconds pass; True when tripped."""
        if timeout is not None and timeout <= 0:
            return self.is_set()
        step = self.poll_interval
        waited = 0.0
        while not self.is_set():
            if timeout is not None and waited >= timeout:
                return False
            chunk = step if timeout is None else min(step, timeout - waited)
            self._event.wait(chunk)
            waited += chunk
        return True

    async def wait_async(self) -> str:
        """Await until tripped; returns the reason. Race this against a long call
        and cancel the call when it finishes first."""
        while not self.is_set():
            await asyncio.sleep(self.poll_interval)
        return self.reason or "stopped"

    # ------------------------------------------------------------ signals

    def install_signal_handlers(self) -> bool:
        """Trip on SIGINT/SIGTERM (and SIGBREAK on Windows). Main thread only;
        returns False elsewhere instead of raising."""
        if threading.current_thread() is not threading.main_thread():
            return False
        names = ["SIGINT", "SIGTERM", "SIGBREAK"]
        for name in names:
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                self._old_handlers[sig] = signal.signal(sig, self._on_signal)
            except (OSError, ValueError):
                continue
        return bool(self._old_handlers)

    def restore_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        for sig, old in self._old_handlers.items():
            try:
                signal.signal(sig, old)  # type: ignore[arg-type]
            except (OSError, ValueError, TypeError):
                pass
        self._old_handlers.clear()

    def _on_signal(self, signum, frame) -> None:
        try:
            name = signal.Signals(signum).name
        except ValueError:
            name = str(signum)
        self.trip(f"signal {name}", by="signal")


def write_stop_file(path: Path | str, reason: str) -> Path:
    """The one way a STOP file is made. Creating it again is harmless."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as fh:  # never overwrite an existing STOP
            fh.write(f"{utc_now()} {reason}\n")
    except FileExistsError:
        pass
    return path


def request_stop(sandbox: Path | str, reason: str = "desk stop") -> Path:
    """What ``desk stop`` does: create the STOP file."""
    return write_stop_file(Path(sandbox) / STOP_FILE, reason)


def stop_reason(kill, limits) -> str | None:
    """One call for the runner before each step: kill switch first, then limits."""
    if kill is not None and kill.is_set():
        r = getattr(kill, "reason", None)
        return f"kill switch: {r}" if r else "kill switch"
    if limits is not None:
        r = limits.exceeded()
        if r:
            return r
    return None


__all__ = ["FileKillSwitch", "KillState", "STOP_FILE", "request_stop", "stop_reason"]
