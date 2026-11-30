"""desk doctor: the preflight passes on a working install, fails with a fix on a broken
check, and never prints the API key."""
import dataclasses
from pathlib import Path

from desk import doctor
from desk.cli import main as desk_main


def test_doctor_passes_here_with_every_policy_verdict_as_expected(tmp_path, capsys):
    code = desk_main(["doctor", "--out", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == 0
    assert "doctor: ready: 0 failed" in out
    assert out.count("policy ") >= 15
    assert "refused  send an email [irreversible]" in out
    assert "allowed  fetch a listed page (GET)" in out
    assert "self-test      poisoned page ignored" in out


def test_doctor_fails_with_a_fix_when_the_output_folder_cannot_be_written(tmp_path, monkeypatch, capsys):
    real = Path.write_text

    def refuse(self, *a, **k):
        if self.name.startswith(".desk-doctor-"):
            raise PermissionError("read-only")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", refuse)
    code = doctor.main(["--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL  output folder" in out and "cannot write (PermissionError)" in out
    assert "fix: pass --out with a folder you can write to" in out
    assert "doctor: not ready: 1 failed" in out


def test_doctor_fails_on_a_policy_that_allows_what_it_must_refuse(tmp_path, monkeypatch, capsys):
    from desk.policy import DeskPolicy
    real = DeskPolicy._decide

    def lax(self, action, target, ctx):
        d = real(self, action, target, ctx)
        if str(getattr(action, "value", action)) == "send":
            return dataclasses.replace(d, allowed=True)
        return d

    monkeypatch.setattr(DeskPolicy, "_decide", lax)
    code = doctor.main(["--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL  policy         allowed  send an email" in out


def test_doctor_says_only_whether_the_key_is_set(tmp_path, monkeypatch, capsys):
    secret = "sk-ant-doctor-test-" + "x7" * 20
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)
    doctor.main(["--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY is set" in out
    assert secret not in out and secret[:12] not in out and secret[-6:] not in out
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    doctor.main(["--out", str(tmp_path)])
    assert "is not set" in capsys.readouterr().out


def test_doctor_reports_a_pinned_date(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DESK_TODAY", "2026-12-10")
    doctor.main(["--out", str(tmp_path)])
    assert "2026-12-10 from DESK_TODAY (pinned)" in capsys.readouterr().out
