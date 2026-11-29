"""One run at a time per output folder.

Two runs writing the same library interleave lines (the library lock is a
thread lock, it covers one process). ``RunLock`` is a file, ``RUNNING.lock``
in the output folder, created with ``O_CREAT | O_EXCL`` so only one process
gets it, on Windows, macOS and Linux alike. It holds the owner's PID and start
time. A lock whose PID is no longer running, or that is older than
``STALE_AFTER_S`` (a crash, a reboot), is taken over, and the caller is told.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

LOCK_FILE = "RUNNING.lock"
STALE_AFTER_S = 12 * 3600  # no run lasts this long: caps stop it far earlier


class LockHeld(Exception):
    """Another live run is using this folder."""


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class RunLock:
    def __init__(self, folder: Path | str):
        self.path = Path(folder) / LOCK_FILE
        self.took_over: str | None = None  # why an old lock was replaced, for the caller to print
        self._held = False

    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _stale_reason(self) -> str | None:
        d = self._read()
        pid = d.get("pid") if isinstance(d.get("pid"), int) else 0
        try:
            since = d.get("ts") if isinstance(d.get("ts"), (int, float)) else self.path.stat().st_mtime
        except OSError:
            return "lock vanished"
        age = time.time() - since
        if age > STALE_AFTER_S:
            return f"lock from pid {pid or '?'} is {age / 3600:.0f} h old"
        if not d:
            # Unreadable: it may be a lock still being written; only age makes it stale.
            return "unreadable lock" if age > 60 else None
        if not pid_alive(pid):
            return f"pid {pid} is no longer running"
        return None

    def acquire(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                reason = self._stale_reason()
                if reason is None:
                    d = self._read()
                    raise LockHeld(f"another run is using this folder (pid {d.get('pid', '?')}, "
                                   f"since {d.get('started', '?')}). If no run is active, delete {self.path}")
                self.took_over = reason
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "ts": time.time(),
                           "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, f)
            self._held = True
            return self
        raise LockHeld(f"could not take the lock {self.path}")

    def release(self) -> None:
        if not self._held:
            return
        self._held = False
        try:
            if self._read().get("pid") == os.getpid():
                self.path.unlink()
        except OSError:
            pass

    def __enter__(self) -> "RunLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()
