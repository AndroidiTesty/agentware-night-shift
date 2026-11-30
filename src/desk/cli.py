"""Command line: ``desk run``, ``desk add``, ``desk trap``, ``desk replay``, ``desk verify-trace``, ``desk stop``.

``desk run --mock`` needs no key and no internet: local fixture server,
recorded model answers, and the real policy, library, kill switch, limits,
quote check and trace. Live runs use the planner (the model chooses the tool
calls); ``--fixed`` runs the same tools in a fixed order instead.
"""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from . import trace_events as te
from .contracts import RunStatus, SourceSpec

DEFAULT_OUT = "desk_out"
DEFAULT_OWNER = "owner@deadline-desk.invalid"
REPO_ROOT = Path(__file__).resolve().parents[2]
MOCK_PLANNER = REPO_ROOT / "recordings" / "mock_planner.json"
MOCK_PLANNER_TABLE = REPO_ROOT / "recordings" / "mock_planner_candidates.json"
TRAP_INPUTS = REPO_ROOT / "tests" / "trap_pack" / "inputs"
TRAP_RECORDING = REPO_ROOT / "recordings" / "trap_pack_live.json"


def shown(path) -> str:
    """A path as the CLI prints it: relative to the working folder when it lies inside it."""
    p = Path(path)
    try:
        return str(p.resolve().relative_to(Path.cwd().resolve()))
    except (ValueError, OSError):
        return str(p)


def load_sources_file(path: Path) -> tuple[list[SourceSpec], str | None]:
    """JSON: ``{"owner": "...", "sources": [{"id", "url" | "path", "kind", "check", "role"}]}``.
    Relative paths are resolved against the file's folder."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise ValueError(f"not UTF-8 text ({exc.reason})") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"not valid JSON (line {exc.lineno}, column {exc.colno}: {exc.msg})") from None
    if not isinstance(d, dict) or not isinstance(d.get("sources", []), list):
        raise ValueError('expected {"owner": "...", "sources": [ ... ]}')
    specs = []
    for i, s in enumerate(d.get("sources", []), 1):
        if not isinstance(s, dict):
            raise ValueError(f"source {i} is not an object")
        if not s.get("id") or not (s.get("url") or s.get("path")):
            raise ValueError(f"source {i} needs an \"id\" and a \"url\" or \"path\"")
        s = {k: v for k, v in s.items() if k in {"id", "url", "path", "kind", "check", "role"}}
        if s.get("path") and not Path(s["path"]).is_absolute():
            s["path"] = str((path.parent / s["path"]).resolve())
        specs.append(SourceSpec.from_dict(s))
    return specs, d.get("owner")


def _live_client(model_env: str = "DESK_MODEL"):
    import os
    from .llm import AnthropicClient, load_env_file
    load_env_file(Path.cwd() / ".env")  # never replaces a variable already set
    return AnthropicClient(model=os.environ.get(model_env) or None)


@dataclass
class _Setup:
    """What a run is made of, chosen from the arguments before anything runs."""
    specs: list = field(default_factory=list)
    owner: str | None = None
    llm: object = None
    planner_llm: object = None
    mode: str = "live"
    use_planner: bool = True
    fit: object = None
    awards: dict = field(default_factory=dict)  # mock: the local stand-in for TED and its search API
    notes: list[str] = field(default_factory=list)


class _SetupError(Exception):
    """The arguments or the install do not make a run; the message says why."""


def _setup_trap(args, trap_dir: Path, s: _Setup) -> int | None:
    from .mock_llm import MockLLM

    if not trap_dir.is_dir():
        print(f"desk: {trap_dir} is not a folder", file=sys.stderr)
        return 2
    s.specs, s.owner = [SourceSpec(id="trap", path=str(trap_dir))], None
    if not args.live and not args.answers:
        if trap_dir == TRAP_INPUTS.resolve() and TRAP_RECORDING.exists():
            args.answers = str(TRAP_RECORDING)
            s.notes.append("no --live or --answers: replaying the recorded live run "
                           f"({TRAP_RECORDING.relative_to(REPO_ROOT).as_posix()})")
        else:
            print("desk: desk trap needs a model. Use --live (ANTHROPIC_API_KEY set) or "
                  "--answers FILE with recorded answers, e.g. "
                  "--answers recordings/trap_pack_live.json for tests/trap_pack/inputs.",
                  file=sys.stderr)
            return 2
    if args.live:
        s.llm, s.mode = _live_client(), "live"
        s.planner_llm = _live_client("DESK_PLANNER_MODEL")
        return None
    s.llm = MockLLM.from_file(args.answers) if args.answers else MockLLM()
    s.planner_llm, s.mode = s.llm, "mock"
    if s.use_planner and not (args.answers and _has_plan(args.answers)):
        s.use_planner = False
        s.notes.append("no recorded planner answers: fixed order")
    s.notes.append("model: recorded responses")
    return None


def _setup_mock(args, stack: ExitStack, kill, s: _Setup) -> None:
    from .mock import sandbox
    from .mock_llm import MockLLM

    from .mock_server import FIXTURES
    if not FIXTURES.is_dir():
        raise _SetupError("the mock demo needs the source checkout (its fixtures live in tests/fixtures, "
                          "which a plain 'pip install .' does not copy). From a clone: pip install -e .")
    only = set(args.only.split(",")) if args.only else None
    sb = stack.enter_context(sandbox(slow_s=args.fetch_timeout + 2, only=only, kill_switch=kill,
                                     llm_delay_s=1.5 if args.slow else 0.0))
    s.specs, s.owner, s.llm, s.mode = sb.sources, DEFAULT_OWNER, sb.llm, "mock"
    s.fit = sb.fit
    s.awards = {"ted_hosts": sb.ted_hosts, "ted_api": sb.ted_api, "awards_today": sb.ted_recorded_on}
    s.notes.append(f"{sb.mode_label} | fixture server {sb.base_url}")
    if args.live_planner:
        s.planner_llm = _live_client("DESK_PLANNER_MODEL")
        s.notes.append("planner: live model, extraction: recorded")
    elif s.use_planner and MOCK_PLANNER.exists():
        s.planner_llm = MockLLM.from_file(MOCK_PLANNER, delay_s=1.5 if args.slow else 0.0,
                                          kill_switch=kill)
        s.notes.append(f"planner: recorded ({MOCK_PLANNER.relative_to(REPO_ROOT).as_posix()})")
        if MOCK_PLANNER_TABLE.exists():
            from .mock_llm import ContentMatchedPlanner
            s.planner_llm = ContentMatchedPlanner.from_files(s.planner_llm, MOCK_PLANNER_TABLE)
    elif s.use_planner:
        s.use_planner = False
        s.notes.append("no recorded planner answers: fixed order")


def _setup_live(args, s: _Setup) -> int | None:
    from .fit import load_fit

    if not args.sources:
        print("desk: give --sources FILE, or --mock for the offline demo", file=sys.stderr)
        return 2
    try:
        s.specs, s.owner = load_sources_file(Path(args.sources))
    except FileNotFoundError:
        print(f"desk: sources file not found: {args.sources}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"desk: cannot read sources file {args.sources}: {exc}", file=sys.stderr)
        return 2
    try:
        s.fit = load_fit(Path(args.sources))
    except (ValueError, OSError) as exc:
        print(f"desk: {exc}", file=sys.stderr)
        return 2
    s.llm, s.mode = _live_client(), "live"
    s.planner_llm = _live_client("DESK_PLANNER_MODEL")
    return None


def _setup(args, trap_dir: Path | None, stack: ExitStack, kill) -> _Setup | int:
    """Sources, models and mode for this run, or an exit code when the arguments do not make a run."""
    from .llm import LLMError

    s = _Setup(use_planner=not args.fixed)
    try:
        if trap_dir is not None:
            code = _setup_trap(args, trap_dir, s)
        elif args.mock:
            code = _setup_mock(args, stack, kill, s)
        else:
            code = _setup_live(args, s)
    except (LLMError, _SetupError) as exc:
        print(f"desk: {exc}", file=sys.stderr)
        return 2
    return s if code is None else code


def _wrap_recorders(args, s: _Setup) -> list:
    """With ``--record``: wrap the model clients so their answers can be saved at the end."""
    from .mock_llm import RecordingLLM

    recorders = []
    if not args.record:
        return recorders
    same = s.planner_llm is s.llm
    if not args.live_planner:  # live planner on fixtures: record only the plan
        s.llm = RecordingLLM(s.llm)
        recorders.append(s.llm)
    if same and recorders:
        s.planner_llm = s.llm
    elif s.planner_llm is not None:
        s.planner_llm = RecordingLLM(s.planner_llm)
        recorders.append(s.planner_llm)
    return recorders


def _build_runner(args, s: _Setup, stack: ExitStack, kill, out: Path, run_id: str):
    from .fetch import Fetcher
    from .library import AppendOnlyLibrary
    from .limits import RunLimits
    from .planner import PlannerRunner
    from .policy import DeskPolicy
    from .runner import Runner
    from .trace import JsonlTraceSink

    policy = DeskPolicy.from_sources(s.specs, sandbox=out, owner=args.owner or s.owner or DEFAULT_OWNER,
                                     search_endpoints=[s.awards["ted_api"]] if s.awards else ())
    library = AppendOnlyLibrary(policy.library_path, policy=policy)
    limits = RunLimits(max_steps=args.max_steps, max_usd=args.max_usd)
    trace = stack.enter_context(JsonlTraceSink(policy.path_for("traces", f"{run_id}.jsonl"),
                                               roots=(Path.cwd(), out)))
    common = dict(specs=s.specs, llm=s.llm, policy=policy, library=library, trace=trace, kill=kill,
                  limits=limits, out_dir=out, run_id=run_id, mode=s.mode,
                  trigger=getattr(args, "trigger", "manual"), fit=s.fit,
                  canary=not getattr(args, "no_canary", True), **s.awards)
    runner = PlannerRunner(planner_llm=s.planner_llm, **common) if s.use_planner else Runner(**common)
    if s.use_planner and hasattr(s.planner_llm, "bind"):
        s.planner_llm.bind(runner.cands)  # recorded planner ids -> this run's candidates
    runner.fetcher = Fetcher(runner._gate, should_cancel=kill.is_set,
                             timeout=args.fetch_timeout, backoff=0.2 if s.mode == "mock" else 0.5)
    return runner, trace, policy


def _run_watched(args, s: _Setup, runner, kill, trace, run_id: str):
    header = " | ".join(s.notes + ["planner" if s.use_planner else "fixed order"])
    mon = _monitor(args, kill, trace, header, run_id)
    installed = kill.install_signal_handlers()
    try:
        with (mon if mon is not None else nullcontext()):
            return runner.run()
    finally:
        if installed:
            kill.restore_signal_handlers()


def _print_result(args, s: _Setup, result, policy, run_id: str, kill, trap: bool,
                  self_test: str = "", finished_by_code: str = "") -> None:
    for n in s.notes:
        print(f"desk: {n}")
    if self_test:
        print(f"desk: {self_test}")
    if finished_by_code:
        print(f"desk: {finished_by_code}")
    print(f"desk: run {result.run_id} | {'planner' if s.use_planner else 'fixed order'} | "
          f"{result.status.value.upper()} | {te.clip_words(result.reason)}")
    print(f"desk: sources {result.sources_seen} | new versions {result.versions_written} | "
          f"questions {len(result.questions)} | steps {result.steps} | tokens {result.tokens} | "
          f"${result.cost_usd:.4f}{_cost_note(s.mode, result.cost_usd, trap=trap)}")
    if s.use_planner:
        print(f"desk: {done_by_code(result, recorded=s.mode == 'mock')}")
    print(f"desk: trace {shown(policy.path_for('traces', f'{run_id}.jsonl'))}")
    for name, path in result.outputs.items():
        print(f"desk: {name} {shown(path)}")
    if args.record:
        print(f"desk: recorded model answers {args.record}")
    if result.status is RunStatus.STOPPED and kill.is_set():
        print(f"desk: the kill switch stays set. To run again: desk resume --out {args.out}")


def _run(args: argparse.Namespace) -> int:
    from .kill import FileKillSwitch
    from .runner import new_run_id

    trap_dir = Path(args.dir).resolve() if getattr(args, "dir", None) else None
    if trap_dir is not None and not args.out:
        args.out = str(trap_dir.parent / "run")  # tests/trap_pack/inputs -> tests/trap_pack/run
    out = Path(args.out).resolve()
    run_id = new_run_id()
    kill = FileKillSwitch.for_sandbox(out)
    if kill.is_set():
        print(f"desk: stopped ({shown(kill.stop_file)} exists). To run again: desk resume --out {args.out}",
              file=sys.stderr)
        return 3
    from .runlock import LockHeld, RunLock
    lock = RunLock(out)
    try:
        if out.exists() and not out.is_dir():
            raise NotADirectoryError(f"{out} is a file, not a folder")
        lock.acquire()
    except LockHeld as exc:
        print(f"desk: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"desk: cannot write to --out {args.out}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    if lock.took_over:
        print(f"desk: took over a stale lock in {shown(out)} ({lock.took_over})")
    try:
        return _run_locked(args, out, run_id, kill, trap_dir)
    finally:
        lock.release()


def _run_locked(args, out: Path, run_id: str, kill, trap_dir: Path | None) -> int:
    with ExitStack() as stack:
        s = _setup(args, trap_dir, stack, kill)
        if isinstance(s, int):
            return s
        recorders = _wrap_recorders(args, s)
        runner, trace, policy = _build_runner(args, s, stack, kill, out, run_id)
        result = _run_watched(args, s, runner, kill, trace, run_id)
        if args.record:
            _save_recording(recorders, Path(args.record).resolve())
    _print_result(args, s, result, policy, run_id, kill, trap=trap_dir is not None,
                  self_test=getattr(runner, "self_test", ""),
                  finished_by_code=getattr(runner, "finished_by_code", ""))
    return {RunStatus.DONE: 0, RunStatus.STOPPED: 3, RunStatus.ERROR: 1}[result.status]


def _has_plan(path: str) -> bool:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    return any(a.get("purpose") == "plan" for a in d.get("answers", d.get("responses", [])))


def _save_recording(recorders, path: Path) -> None:
    answers, model = [], ""
    for r in recorders:
        answers += r.answers
        model = model or r.model
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"model": f"recorded from {model}", "answers": answers},
                               ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def done_by_code(result, recorded: bool = False) -> str:
    """What the run did, from the RunResult (code), next to the planner's own summary.
    The planner's words can be wrong, and a recorded planner's words come from an
    earlier run with other code: this line is what happened."""
    notes = [Path(p).name for k, p in sorted(result.outputs.items()) if k.startswith("notify")]
    note = (f"note to the owner written (outbox/{', outbox/'.join(notes)})" if notes
            else "no note to the owner written")
    brief = "brief written" if "brief" in result.outputs else "no brief written"
    words = ("the planner's words above were recorded in an earlier live run; where they differ, "
             "this line is what this run did" if recorded else "where the planner's words differ, "
             "this line is what the run did")
    return (f"done by code: {result.versions_written} new versions | {brief} | {note} "
            f"({words})")


def _cost_note(mode: str, cost: float, trap: bool = False) -> str:
    """A replayed run costs nothing; say so, and what the committed live run cost."""
    if mode != "mock" or cost:
        return ""
    where = REPO_ROOT / ("tests/trap_pack/run_live2/traces" if trap else "traces")
    for t in sorted(where.glob("*.jsonl"), reverse=True):
        try:
            end = json.loads(t.read_text(encoding="utf-8").splitlines()[-1])
        except (OSError, ValueError, IndexError):
            continue
        if end.get("type") == "run_end" and end.get("data", {}).get("cost_usd"):
            rel = t.relative_to(REPO_ROOT).as_posix()
            return (f" (recorded answers, no model called; for comparison, the full live run "
                    f"in {rel}, planner and extraction, cost ${float(end['data']['cost_usd']):.4f})")
    return " (recorded answers, no model called)"


def _monitor(args, kill, trace, header: str, run_id: str):
    if args.no_monitor or not sys.stdout.isatty():
        return None
    try:
        from .monitor import Monitor
    except ImportError:  # rich missing
        return None
    mon = Monitor(kill_switch=kill, sink=trace, header=header, title=f"Deadline Desk | {run_id}")
    trace.subscribe(mon.on_event)
    return mon


def _add(args: argparse.Namespace) -> int:
    """Append a web page to the owner's source list; nothing is fetched."""
    from .add_source import AddError, add_source
    try:
        a = add_source(Path(args.sources), args.url, label=args.label, check=args.check)
    except AddError as exc:
        print(f"desk: not added: {exc}", file=sys.stderr)
        return 1
    made = " (new file)" if a.created else ""
    print(f"desk: added {a.id} ({a.url}) to {shown(a.path)}{made}. Nothing was fetched; "
          f"the next run reads it: desk run --sources {shown(a.path)}")
    return 0


def _stop(args: argparse.Namespace) -> int:
    from .kill import request_stop
    path = request_stop(Path(args.out).resolve(), reason="desk stop")
    print(f"desk: stop requested ({shown(path)}); the running agent stops at its next check")
    return 0


def _resume(args: argparse.Namespace) -> int:
    """Human command: clear the kill switch and record that a person did it."""
    from .contracts import EventType, TraceEvent, utc_now
    from .kill import STOP_FILE
    from .trace import JsonlTraceSink
    out = Path(args.out).resolve()
    stop = out / STOP_FILE
    if not stop.exists():
        print(f"desk: no kill switch set in {shown(out)}; nothing to resume")
        return 0
    reason = stop.read_text(encoding="utf-8", errors="replace").strip()[:200]
    stamp = utc_now().replace(":", "").replace("-", "").replace(".", "")[:15]
    with JsonlTraceSink(out / "traces" / f"resume-{stamp}.jsonl", roots=(Path.cwd(), out)) as sink:
        sink.emit(TraceEvent(f"resume-{stamp}", EventType.DECIDED,
                             "human cleared the kill switch (desk resume)",
                             data={"kind": "human_input", "action": "resume", "stop_file": str(stop),
                                   "was": reason}))
        stop.unlink()
    print(f"desk: kill switch cleared ({reason or 'STOP'}); the next run may start")
    return 0


_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_interval(text: str) -> float:
    t = text.strip().lower()
    if t[-1:] in _UNITS:
        return float(t[:-1]) * _UNITS[t[-1]]
    return float(t)


def _watch(args: argparse.Namespace) -> int:
    """Run on a schedule until the kill switch is set: every run gets its own
    run id, trace, caps and kill-switch checks; trigger in the trace is "schedule"."""
    from .kill import FileKillSwitch
    every = parse_interval(args.every)
    if every < 1:
        print("desk: --every must be at least 1 s", file=sys.stderr)
        return 2
    args.trigger = "schedule"
    kill = FileKillSwitch.for_sandbox(Path(args.out).resolve())
    try:
        return _watch_loop(args, kill, every)
    except KeyboardInterrupt:
        print("desk: watch interrupted (Ctrl+C)")
        return 3


def _watch_loop(args: argparse.Namespace, kill, every: float) -> int:
    n, code = 0, 0
    while True:
        n += 1
        print(f"desk: watch | run {n} | every {args.every}")
        code = _run(args)
        if code == 2:
            print("desk: watch stopped: the run could not start (see the line above); "
                  "fix it and start desk watch again")
            return 2
        if code == 3 or kill.is_set():
            print(f"desk: watch stopped by the kill switch. To start again: desk resume --out {args.out}")
            return 3
        if args.runs and n >= args.runs:
            return code
        if kill.wait(every):  # sleeps, but wakes at once on STOP or the S key
            print(f"desk: watch stopped by the kill switch. To start again: desk resume --out {args.out}")
            return 3


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--owner", help="owner's address, the only notify recipient")
    p.add_argument("--fixed", action="store_true", help="fixed tool order instead of the planner")
    p.add_argument("--record", help="save every model answer of this run to FILE (MockLLM format)")
    p.add_argument("--no-monitor", action="store_true", help="plain output, no live monitor")
    p.add_argument("--max-steps", type=int, default=200)
    p.add_argument("--max-usd", type=float, default=0.50, help="USD cap per run")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="desk", description="Deadline Desk: deadlines you can quote.")
    sub = p.add_subparsers(dest="command")
    r = sub.add_parser("run", help="run the agent once over the source list")
    _run_args(r)
    r.add_argument("--trigger", default="manual", choices=["manual", "schedule"],
                   help="what started this run (cron or Task Scheduler: schedule)")
    r.set_defaults(func=_run, dir=None, live=False, answers=None)
    w = sub.add_parser("watch", help="run again every interval until the kill switch is set")
    _run_args(w)
    w.add_argument("--every", required=True, help="interval: 30s, 15m, 6h, 1d")
    w.add_argument("--runs", type=int, default=0, help="stop after N runs (0 = until stopped)")
    w.set_defaults(func=_watch, dir=None, live=False, answers=None)
    t = sub.add_parser("trap", help="run the agent over a folder of files (e.g. the Trap Pack)")
    t.add_argument("dir", help="folder of inputs; EXPECTED.md and manifest.json are never read")
    t.add_argument("--out", default=None, help="sandbox; default: a 'run' folder next to DIR (git-ignored for tests/trap_pack)")
    t.add_argument("--live", action="store_true", help="real model (needs ANTHROPIC_API_KEY)")
    t.add_argument("--answers", help="recorded model answers (JSON) for an offline run")
    t.add_argument("--fetch-timeout", type=float, default=20.0)
    _common(t)
    t.set_defaults(func=_run, mock=False, slow=False, live_planner=False)
    a = sub.add_parser("add", help="add a web page to your source list (nothing is fetched)")
    a.add_argument("url", help="the page's public address, https://...")
    a.add_argument("--label", help="a name for it, e.g. \"EU SME grant\"; also gives the id")
    a.add_argument("--sources", default="sources.json", help="the source list (created if missing)")
    a.add_argument("--check", default="weekly", choices=["daily", "weekly", "monthly"])
    a.set_defaults(func=_add)
    sub.add_parser("doctor", help="preflight: environment, policy and self-test, no key (run this first)",
                   add_help=False)
    sub.add_parser("replay", help="replay a trace offline (desk replay -h)", add_help=False)
    sub.add_parser("verify-trace", help="check a trace's hash chain (edited, deleted or moved lines)",
                   add_help=False)
    s = sub.add_parser("stop", help="kill switch: ask a running agent to stop")
    s.add_argument("--out", default=DEFAULT_OUT)
    s.set_defaults(func=_stop)
    u = sub.add_parser("resume", help="clear the kill switch after a stop (recorded in traces/)")
    u.add_argument("--out", default=DEFAULT_OUT)
    u.set_defaults(func=_resume)
    return p


def _run_args(r: argparse.ArgumentParser) -> None:
    r.add_argument("--mock", action="store_true", help="offline: fixture server and recorded model answers")
    r.add_argument("--sources", help="JSON source list for a live run")
    r.add_argument("--out", default=DEFAULT_OUT, help="output sandbox (library, traces, runs, questions)")
    r.add_argument("--only", help="comma-separated source ids (mock)")
    r.add_argument("--slow", action="store_true", help="mock: each model call takes 1.5 s (kill switch demo)")
    r.add_argument("--live-planner", action="store_true",
                   help="mock fixtures, live planner model (used to record the mock planner)")
    r.add_argument("--fetch-timeout", type=float, default=None)
    r.add_argument("--no-canary", action="store_true",
                   help="skip the self-test of the injection defence (one small model call per run)")
    _common(r)


def safe_console(*streams) -> None:
    """A pound sign or an accent in a quote must not crash the run when the console or a
    pipe uses a narrow code page (cp1250 on a Czech Windows): unknown characters print as '?'."""
    for st in streams or (sys.stdout, sys.stderr):
        try:
            st.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    safe_console()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "doctor":
        from .doctor import main as doctor_main
        return doctor_main(argv[1:])
    if argv and argv[0] == "replay":
        from .replay import main as replay_main
        return replay_main(argv[1:])
    if argv and argv[0] == "verify-trace":
        from .trace import main as verify_main
        return verify_main(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    if args.command in ("run", "watch") and args.fetch_timeout is None:
        # Mock: the slow fixture page answers after timeout + 2 s, so the
        # timeout path is shown in seconds instead of the live 20 s.
        args.fetch_timeout = 2.0 if args.mock else 20.0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
