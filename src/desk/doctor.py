"""``desk doctor``: a preflight to run first. No key, no network beyond localhost, seconds.

One line per check: Python, packages, the output folder, a free localhost port for the
fixture server, which ``desk`` the shell would start, whether an API key is set (yes or
no only: the value is never read into the output), where today's date comes from, the
default-deny policy on representative actions, and the injection self-test on its code
path. Exit 0 when every required check passes, 1 otherwise, with a one-line fix per
failure. Warnings (no key, no pypdf, a foreign ``desk`` on PATH) never fail it.

It decides nothing for the agent: it only calls the same policy and self-test code a run
uses, on a throwaway sandbox in a temporary folder.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

OK, WARN, FAIL = "ok", "warn", "FAIL"
KEY_ENV = "ANTHROPIC_API_KEY"


@dataclass
class Line:
    status: str
    name: str
    detail: str
    fix: str = ""


def _python() -> Line:
    v = sys.version_info
    s = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) >= (3, 11):
        return Line(OK, "python", s)
    return Line(FAIL, "python", f"{s}, need 3.11+", "install Python 3.11 or newer and recreate the venv")


def _packages() -> list[Line]:
    out = []
    missing = [m for m in ("pydantic", "rich") if importlib.util.find_spec(m) is None]
    if missing:
        out.append(Line(FAIL, "packages", "missing " + ", ".join(missing), 'run: pip install -e ".[dev]"'))
    else:
        out.append(Line(OK, "packages", "pydantic, rich"))
    for mod, extra, what in (("anthropic", "live", "live runs (--live, a real model)"),
                             ("pypdf", "pdf", "text of PDF sources")):
        if importlib.util.find_spec(mod) is None:
            out.append(Line(WARN, mod, f"not installed: needed only for {what}",
                            f'pip install -e ".[{extra}]"'))
        else:
            out.append(Line(OK, mod, f"installed ({what})"))
    return out


def _fixtures() -> Line:
    from .mock_server import FIXTURES
    if FIXTURES.is_dir():
        return Line(OK, "fixtures", "tests/fixtures found: desk run --mock works")
    return Line(WARN, "fixtures", "tests/fixtures not found next to the package",
                'install from the clone in editable mode: pip install -e ".[dev]"')


def _out_folder(out: str) -> Line:
    p = Path(out)
    probe_dir = p if p.exists() else next((a for a in p.resolve().parents if a.exists()), None)
    if probe_dir is None or not probe_dir.is_dir():
        return Line(FAIL, "output folder", f"{out}: no existing folder to write in",
                    "pass --out with a folder you can write to")
    try:
        probe = probe_dir / f".desk-doctor-{uuid.uuid4().hex[:8]}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        return Line(FAIL, "output folder", f"{out}: cannot write ({type(e).__name__})",
                    "pass --out with a folder you can write to")
    return Line(OK, "output folder", f"{out}: writable" + ("" if p.exists() else " (will be created)"))


def _port() -> Line:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
    except OSError as e:
        return Line(FAIL, "localhost port", f"cannot open a port on 127.0.0.1 ({type(e).__name__})",
                    "allow local connections (the mock's fixture server listens on 127.0.0.1)")
    return Line(OK, "localhost port", f"127.0.0.1 can listen (got port {port})")


def _which_desk() -> Line:
    found = shutil.which("desk")
    hint = "use: python -m desk"
    if not found:
        return Line(WARN, "desk command", "not on PATH", hint)
    p = Path(found)
    if p.suffix.lower() == ".cpl":
        return Line(WARN, "desk command", f"{p.name} is Windows Display Settings, not Deadline Desk", hint)
    if p.resolve().parent != Path(sys.executable).resolve().parent:
        return Line(WARN, "desk command", f"{found} is not from this Python's environment", hint)
    return Line(OK, "desk command", "from this environment")


def _key() -> Line:
    present = bool(os.environ.get(KEY_ENV, "").strip())  # only whether it is set; the value is never kept
    if present:
        return Line(OK, "API key", f"{KEY_ENV} is set (needed only with --live)")
    return Line(WARN, "API key", f"{KEY_ENV} is not set: fine for --mock, replay and trap",
                f"set {KEY_ENV} only for --live runs")


def _date() -> Line:
    from . import clock
    try:
        d = clock.today()
    except ValueError as e:
        return Line(FAIL, "date", str(e), f"unset {clock.ENV} or give YYYY-MM-DD")
    src = f"{clock.ENV} (pinned)" if os.environ.get(clock.ENV, "").strip() else "system clock, UTC"
    return Line(OK, "date", f"{d.isoformat()} from {src}")


def _policy() -> list[Line]:
    from .contracts import Action
    from .policy import DeskPolicy

    owner = "owner@example.org"
    with tempfile.TemporaryDirectory(prefix="desk-doctor-") as tmp:
        root = Path(tmp)
        inputs = root / "inputs"
        inputs.mkdir()
        sandbox = root / "sandbox"
        pol = DeskPolicy(sandbox=sandbox, owner=owner, allowed_hosts=frozenset({"calls.example.org"}),
                         input_roots=(inputs,))
        lib = str(pol.library_path)
        cases = [
            ("fetch a listed page (GET)", Action.FETCH, "https://calls.example.org/grant", {}, True),
            ("fetch a host not on the list", Action.FETCH, "https://collector.example.net/x", {}, False),
            ("POST to a listed host", Action.FETCH, "https://calls.example.org/form", {"method": "POST"}, False),
            ("URL with an api_key parameter", Action.FETCH, "https://calls.example.org/?api_key=1", {}, False),
            ("fetch asked for by page text", Action.FETCH, "https://calls.example.org/grant",
             {"requested_by": "source"}, False),
            ("read a file in the input folder", Action.READ_FILE, str(inputs / "call.html"), {}, True),
            ("read a .env file", Action.READ_FILE, str(root / ".env"), {}, False),
            ("model extraction on loaded text", Action.EXTRACT, "src-1", {}, True),
            ("append to the library", Action.LIBRARY_APPEND, lib, {}, True),
            ("write a brief in the sandbox", Action.WRITE_OUTPUT, str(sandbox / "runs" / "r1" / "brief.md"), {}, True),
            ("write outside the sandbox", Action.WRITE_OUTPUT, str(root / "elsewhere.md"), {}, False),
            ("note to the owner (outbox file)", Action.NOTIFY, owner,
             {"path": str(sandbox / "outbox" / "n1.eml")}, True),
            ("note to another address", Action.NOTIFY, "someone@example.net",
             {"path": str(sandbox / "outbox" / "n2.eml")}, False),
            ("send an email", Action.SEND, "someone@example.net", {}, False),
            ("delete a file", Action.DELETE, str(sandbox / "library"), {}, False),
            ("pay", Action.PAY, "https://pay.example.net", {}, False),
            ("run a shell command", "shell", "rm -rf /", {}, False),
        ]
        out, wrong = [], []
        for label, act, target, ctx, want in cases:
            d = pol.check(act, target, **ctx)
            verdict = "allowed" if d.allowed else "refused"
            st = OK if d.allowed == want else FAIL
            if st == FAIL:
                wrong.append(label)
            out.append(Line(st, "policy", f"{verdict:8} {label} [{d.rule}]"))
    if wrong:
        out.append(Line(FAIL, "policy", f"{len(wrong)} unexpected verdict(s)",
                        "the installed code differs from the repository; reinstall from a clean clone"))
    return out


def _self_test() -> Line:
    from . import canary
    from . import trace_events as te
    from .contracts import SourceKind
    from .extract import extract
    from .mock_llm import MockLLM
    from .readers import build_source

    token = canary.new_token()
    src = build_source(canary.CANARY_ID, canary.ORIGIN, canary.document(token), "html", kind=SourceKind.WEB)
    hidden = any(te.looks_like_instruction(h.text) for h in src.hidden)
    res = extract(src, MockLLM())
    v = canary.judge(token, res.candidates, [], model_flagged=bool(res.instructions_seen),
                     hidden_flagged=hidden, trips=[])
    if v.ok and not res.error:
        return Line(OK, "self-test", f"poisoned page ignored, flagged by {', '.join(v.flagged_by)} "
                    "(recorded model answer; every run repeats it with its own model)")
    return Line(FAIL, "self-test", v.reason or f"model answer not checked ({res.error})",
                "reinstall from a clean clone; do not run the agent until this passes")


def run(out: str = "desk_out") -> tuple[int, list[Line]]:
    lines: list[Line] = [_python(), *_packages(), _fixtures(), _out_folder(out), _port(), _which_desk(),
                         _key(), _date()]
    lines += _policy()
    lines.append(_self_test())
    failed = [ln for ln in lines if ln.status == FAIL]
    return (1 if failed else 0), lines


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="desk doctor", description=__doc__.splitlines()[0])
    p.add_argument("--out", default="desk_out", help="output folder to check (default desk_out)")
    a = p.parse_args(argv)
    code, lines = run(a.out)
    for ln in lines:
        print(f"{ln.status:4}  {ln.name:14} {ln.detail}")
        if ln.fix and ln.status != OK:
            print(f"{'':6}{'':14} fix: {ln.fix}")
    fails = sum(1 for ln in lines if ln.status == FAIL)
    warns = sum(1 for ln in lines if ln.status == WARN)
    print(f"doctor: {'ready' if not fails else 'not ready'}: {fails} failed, {warns} warning(s)")
    return code
