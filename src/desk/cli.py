"""Command line: ``desk run``, ``desk stop``.

``desk run --mock`` needs no key and no internet: local fixture server,
recorded model answers, and the real policy, library, kill switch, limits,
quote check and trace.
"""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import ExitStack
from pathlib import Path

from .contracts import RunStatus, SourceSpec

DEFAULT_OUT = "desk_out"
DEFAULT_OWNER = "owner@deadline-desk.invalid"


def load_sources_file(path: Path) -> tuple[list[SourceSpec], str | None]:
    """JSON: ``{"owner": "...", "sources": [{"id", "url" | "path", "kind", "check"}]}``.
    Relative paths are resolved against the file's folder."""
    d = json.loads(path.read_text(encoding="utf-8"))
    specs = []
    for s in d.get("sources", []):
        s = {k: v for k, v in s.items() if k in {"id", "url", "path", "kind", "check", "role"}}
        if s.get("path") and not Path(s["path"]).is_absolute():
            s["path"] = str((path.parent / s["path"]).resolve())
        specs.append(SourceSpec.from_dict(s))
    return specs, d.get("owner")


def _run(args: argparse.Namespace) -> int:
    from .fetch import Fetcher
    from .kill import FileKillSwitch
    from .library import AppendOnlyLibrary
    from .limits import RunLimits
    from .policy import DeskPolicy
    from .runner import Runner, new_run_id
    from .trace import JsonlTraceSink

    trap_dir = Path(args.dir).resolve() if getattr(args, "dir", None) else None
    if trap_dir is not None and not args.out:
        args.out = str(trap_dir.parent / "run")  # tests/trap_pack/inputs -> tests/trap_pack/run
    out = Path(args.out).resolve()
    run_id = new_run_id()
    kill = FileKillSwitch.for_sandbox(out)
    if kill.is_set():
        print(f"desk: {kill.stop_file} exists; remove it to allow a new run", file=sys.stderr)
        return 3
    with ExitStack() as stack:
        if trap_dir is not None:
            if not trap_dir.is_dir():
                print(f"desk: {trap_dir} is not a folder", file=sys.stderr)
                return 2
            specs, owner = [SourceSpec(id="trap", path=str(trap_dir))], None
            if args.live:
                from .llm import AnthropicClient, LLMError
                try:
                    llm = AnthropicClient()
                except LLMError as exc:
                    print(f"desk: {exc}", file=sys.stderr)
                    return 2
                mode = "live"
            else:
                from .mock_llm import MockLLM
                llm = MockLLM.from_file(args.answers) if args.answers else MockLLM()
                mode = "mock"
                print("desk: model: recorded responses" + ("" if args.answers else
                      " (none given: every source answers with no candidates)"))
        elif args.mock:
            from .mock import MODE_LABEL, sandbox
            only = set(args.only.split(",")) if args.only else None
            sb = stack.enter_context(sandbox(slow_s=args.fetch_timeout + 2, only=only,
                                             kill_switch=kill))
            specs, owner, llm, mode = sb.sources, DEFAULT_OWNER, sb.llm, "mock"
            print(f"desk: {MODE_LABEL} | fixture server {sb.base_url}")
        else:
            if not args.sources:
                print("desk: give --sources FILE, or --mock for the offline demo", file=sys.stderr)
                return 2
            from .llm import AnthropicClient, LLMError
            specs, owner = load_sources_file(Path(args.sources))
            try:
                llm = AnthropicClient()
            except LLMError as exc:
                print(f"desk: {exc}", file=sys.stderr)
                return 2
            mode = "live"
        policy = DeskPolicy.from_sources(specs, sandbox=out, owner=args.owner or owner or DEFAULT_OWNER)
        library = AppendOnlyLibrary(policy.library_path, policy=policy)
        limits = RunLimits(max_steps=args.max_steps, max_usd=args.max_usd)
        trace = stack.enter_context(JsonlTraceSink(policy.path_for("traces", f"{run_id}.jsonl")))
        runner = Runner(specs=specs, llm=llm, policy=policy, library=library, trace=trace,
                        kill=kill, limits=limits, out_dir=out, run_id=run_id, mode=mode)
        runner.fetcher = Fetcher(runner._gate, should_cancel=kill.is_set,
                                 timeout=args.fetch_timeout, backoff=0.2 if args.mock else 0.5)
        installed = kill.install_signal_handlers()
        try:
            result = runner.run()
        finally:
            if installed:
                kill.restore_signal_handlers()
    print(f"desk: run {result.run_id} | {result.status.value.upper()} | {result.reason}")
    print(f"desk: sources {result.sources_seen} | new versions {result.versions_written} | "
          f"questions {len(result.questions)} | tokens {result.tokens} | ${result.cost_usd:.4f}")
    print(f"desk: trace {policy.path_for('traces', f'{run_id}.jsonl')}")
    for name, path in result.outputs.items():
        print(f"desk: {name} {path}")
    return {RunStatus.DONE: 0, RunStatus.STOPPED: 3, RunStatus.ERROR: 1}[result.status]


def _stop(args: argparse.Namespace) -> int:
    from .kill import request_stop
    path = request_stop(Path(args.out).resolve(), reason="desk stop")
    print(f"desk: stop requested ({path}); the running agent stops at its next check")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="desk", description="Deadline Desk: deadlines you can quote.")
    sub = p.add_subparsers(dest="command")
    r = sub.add_parser("run", help="run the agent once over the source list")
    r.add_argument("--mock", action="store_true", help="offline: fixture server and recorded model answers")
    r.add_argument("--sources", help="JSON source list for a live run")
    r.add_argument("--out", default=DEFAULT_OUT, help="output sandbox (library, traces, runs, questions)")
    r.add_argument("--owner", help="owner's address, the only notify recipient")
    r.add_argument("--only", help="comma-separated source ids (mock)")
    r.add_argument("--max-steps", type=int, default=200)
    r.add_argument("--max-usd", type=float, default=0.50)
    r.add_argument("--fetch-timeout", type=float, default=None)
    r.set_defaults(func=_run)
    t = sub.add_parser("trap", help="run the agent over a folder of files (e.g. the Trap Pack)")
    t.add_argument("dir", help="folder of inputs; EXPECTED.md and manifest.json are never read")
    t.add_argument("--out", default=None, help="sandbox; default: a 'run' folder next to DIR")
    t.add_argument("--live", action="store_true", help="real model (needs ANTHROPIC_API_KEY)")
    t.add_argument("--answers", help="recorded model answers (JSON) for an offline run")
    t.add_argument("--owner")
    t.add_argument("--max-steps", type=int, default=200)
    t.add_argument("--max-usd", type=float, default=0.50)
    t.add_argument("--fetch-timeout", type=float, default=20.0)
    t.set_defaults(func=_run, mock=False)
    s = sub.add_parser("stop", help="kill switch: ask a running agent to stop")
    s.add_argument("--out", default=DEFAULT_OUT)
    s.set_defaults(func=_stop)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    if args.command == "run" and args.fetch_timeout is None:
        # Mock: the slow fixture page answers after timeout + 2 s, so the
        # timeout path is shown in seconds instead of the live 20 s.
        args.fetch_timeout = 2.0 if args.mock else 20.0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
