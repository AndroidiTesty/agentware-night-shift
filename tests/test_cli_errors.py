"""Ordinary mistakes give one line and exit 2, never a traceback; one run per output folder."""
import json
import os
import subprocess
import sys

import pytest

from desk.cli import main
from desk.runlock import LOCK_FILE, LockHeld, RunLock


def _sources(tmp_path):
    (tmp_path / "call.md").write_text("Deadline: 3 March 2027.\n", encoding="utf-8")
    f = tmp_path / "sources.json"
    f.write_text(json.dumps({"sources": [{"id": "c", "path": "call.md"}]}), encoding="utf-8")
    return f


def test_watch_stops_on_a_configuration_error(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no .env here
    f = _sources(tmp_path)
    code = main(["watch", "--every", "1s", "--sources", str(f), "--out", str(tmp_path / "o"), "--no-monitor"])
    out = capsys.readouterr()
    assert code == 2
    assert out.out.count("watch | run") == 1 and "watch stopped" in out.out


@pytest.mark.parametrize("content, says", [
    ("{bad json", "not valid JSON (line 1"),
    ("[1, 2]", "expected {"),
    ('{"sources": [{"url": "https://x.org"}]}', 'needs an "id"'),
])
def test_malformed_sources_file_is_one_line(tmp_path, capsys, content, says):
    f = tmp_path / "sources.json"
    f.write_text(content, encoding="utf-8")
    assert main(["run", "--sources", str(f), "--out", str(tmp_path / "o"), "--no-monitor"]) == 2
    err = capsys.readouterr().err
    assert says in err and "Traceback" not in err


def test_missing_sources_file_is_one_line(tmp_path, capsys):
    assert main(["run", "--sources", str(tmp_path / "nope.json"), "--out", str(tmp_path / "o")]) == 2
    assert "sources file not found" in capsys.readouterr().err


def test_out_that_is_a_file_is_one_line(tmp_path, capsys):
    f = tmp_path / "afile"
    f.write_text("x", encoding="utf-8")
    assert main(["run", "--mock", "--no-monitor", "--out", str(f)]) == 2
    assert "cannot write to --out" in capsys.readouterr().err


def test_mock_without_fixtures_says_install_editable(tmp_path, monkeypatch, capsys):
    import desk.mock_server as ms
    monkeypatch.setattr(ms, "FIXTURES", tmp_path / "no_fixtures")
    assert main(["run", "--mock", "--no-monitor", "--out", str(tmp_path / "o")]) == 2
    assert "pip install -e ." in capsys.readouterr().err
    assert not (tmp_path / "o" / LOCK_FILE).exists()  # the lock is released on every exit


def test_second_run_into_a_held_folder_is_refused(tmp_path, capsys):
    out = tmp_path / "o"
    with RunLock(out):
        assert main(["run", "--mock", "--no-monitor", "--out", str(out)]) == 2
        assert f"another run is using this folder (pid {os.getpid()}" in capsys.readouterr().err
        with pytest.raises(LockHeld):
            RunLock(out).acquire()
    assert not (out / LOCK_FILE).exists()


def test_lock_of_a_dead_process_is_taken_over(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    out = tmp_path / "o"
    out.mkdir()
    (out / LOCK_FILE).write_text(json.dumps({"pid": p.pid, "started": "x"}), encoding="utf-8")
    lock = RunLock(out).acquire()
    try:
        assert lock.took_over and str(p.pid) in lock.took_over
        assert json.loads((out / LOCK_FILE).read_text(encoding="utf-8"))["pid"] == os.getpid()
    finally:
        lock.release()


def test_old_lock_is_taken_over(tmp_path):
    out = tmp_path / "o"
    out.mkdir()
    lf = out / LOCK_FILE
    lf.write_text(json.dumps({"pid": os.getpid(), "started": "x"}), encoding="utf-8")
    os.utime(lf, (1, 1))
    lock = RunLock(out).acquire()
    assert lock.took_over and "h old" in lock.took_over
    lock.release()


def test_python_dash_m_desk_works(tmp_path):
    r = subprocess.run([sys.executable, "-m", "desk", "-h"], capture_output=True, text=True)
    assert r.returncode == 0 and "Deadline Desk" in r.stdout
