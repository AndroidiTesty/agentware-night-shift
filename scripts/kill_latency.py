"""Kill switch latency bench: press STOP during real mock runs and time the stop.

Each press runs ``desk run --mock`` in this process (no key, no network beyond
127.0.0.1), waits until a chosen call is in flight, waits a random extra delay,
then does what ``desk stop`` does (writes the STOP file) and measures:

- STOP to the ``run_end`` line in the trace (wall clock, from the trace),
- STOP to ``desk run`` returning (perf counter, includes the final printout),
- tool or model calls *started* after STOP (``called`` lines later than the press),
- calls that *completed* after STOP (``got`` lines with status ok later than the press).

Two scenarios:

- ``model``: ``desk run --mock --slow`` (planner, each model call takes 1.5 s);
  STOP while a model call is in flight.
- ``fetch``: ``desk run --mock --fixed --only t16-slow``; the fixture server holds
  the reply to that page longer than the fetch timeout, so STOP lands while the
  agent is waiting for a server that has not answered yet.

Usage::

    python scripts/kill_latency.py                 # 10 presses each, writes examples/kill_latency/RESULTS.md
    python scripts/kill_latency.py --n 3 --no-write
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import platform
import random
import statistics
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "examples" / "kill_latency" / "RESULTS.md"

SCENARIOS = {
    # name: (argv after "run", tool whose in-flight call is the target, extra delay range in s)
    "model": (["--mock", "--slow", "--no-monitor"], "llm", (0.1, 1.2)),
    "fetch": (["--mock", "--fixed", "--no-monitor", "--only", "t16-slow"], "fetch", (0.1, 1.0)),
}


@dataclass
class Press:
    scenario: str
    index: int
    target_call: int          # which call of that tool was in flight (1 = the first)
    delay_s: float            # extra wait after the call started
    in_flight: bool           # the target call had no answer yet when STOP was written
    to_run_end_ms: float      # STOP -> run_end line (trace wall clock)
    to_exit_ms: float         # STOP -> `desk run` returned
    calls_after: int          # `called` lines after STOP
    completed_after: int      # `got ... ok` lines after STOP
    exit_code: int
    ended: str                # how the target call ended in the trace


def _ts(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()


def _lines(out: Path) -> list[dict]:
    files = list((out / "traces").glob("*.jsonl")) if (out / "traces").is_dir() else []
    if not files:
        return []
    try:
        text = files[0].read_text(encoding="utf-8")
    except OSError:
        return []
    rows = []
    for line in text.splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            break  # a line being written
    return rows


def one_press(scenario: str, index: int, rng: random.Random, work: Path) -> Press:
    from desk.cli import main
    from desk.kill import request_stop

    argv, tool, (lo, hi) = SCENARIOS[scenario]
    target = 1 if tool == "fetch" else 1 + index % 4
    delay = round(rng.uniform(lo, hi), 3)
    out = work / f"{scenario}-{index:02d}"
    box: dict = {}

    def presser() -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            rows = _lines(out)
            calls = [r for r in rows if r.get("type") == "called" and r.get("tool") == tool]
            if len(calls) >= target:
                cid = calls[target - 1]["data"]["call_id"]
                time.sleep(delay)
                done = {r["data"].get("call_id") for r in _lines(out) if r.get("type") == "got"}
                box["in_flight"] = cid not in done
                box["call_id"] = cid
                box["wall"] = time.time()
                box["perf"] = time.perf_counter()
                request_stop(out, "kill latency bench")
                return
            if any(r.get("type") == "run_end" for r in rows):
                return
            time.sleep(0.005)

    t = threading.Thread(target=presser, daemon=True)
    t.start()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        code = main(["run", *argv, "--out", str(out)])
    end_perf = time.perf_counter()
    t.join(5)
    if "wall" not in box:
        raise RuntimeError(f"{scenario} #{index}: the run ended before STOP could be pressed")
    rows = _lines(out)
    press = box["wall"]
    run_end = next(r for r in rows if r.get("type") == "run_end")
    after = [r for r in rows if _ts(r["ts"]) > press]
    ended = next((f"{r['status']}" for r in rows if r.get("type") == "got"
                  and r["data"].get("call_id") == box["call_id"]), "no answer line")
    return Press(scenario, index, target, delay, box["in_flight"],
                 round((_ts(run_end["ts"]) - press) * 1000, 1), round((end_perf - box["perf"]) * 1000, 1),
                 sum(1 for r in after if r.get("type") == "called"),
                 sum(1 for r in after if r.get("type") == "got" and r.get("status") == "ok"),
                 code, ended)


def measure(n: int = 10, scenarios: tuple[str, ...] = ("model", "fetch"), seed: int = 2026,
            work: Path | None = None) -> list[Press]:
    os.environ.pop("ANTHROPIC_API_KEY", None)  # mock only; never a live call
    rng = random.Random(seed)
    presses = []
    with contextlib.ExitStack() as stack:
        if work is None:
            work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="desk-kill-")))
        for sc in scenarios:
            for i in range(1, n + 1):
                presses.append(one_press(sc, i, rng, work))
    return presses


def _stats(xs: list[float]) -> str:
    return f"{min(xs):.0f} / {statistics.median(xs):.0f} / {max(xs):.0f}"


def report(presses: list[Press], n: int) -> str:
    from desk import __version__
    lines = [
        "# Kill switch latency: STOP pressed during real mock runs",
        "",
        f"Measured {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC on {platform.system()} "
        f"{platform.release()}, Python {platform.python_version()}, deadline-desk {__version__}. "
        "No key, no model, no network beyond 127.0.0.1.",
        "",
        "Reproduce from the repository root (about a minute):",
        "",
        "```bash",
        f"python scripts/kill_latency.py --n {n}",
        "```",
        "",
        "Each press starts `desk run` in-process, waits until the chosen call is in flight, waits a "
        "random extra delay (seeded, so the same delays come back), then writes the STOP file exactly "
        "as `desk stop` does. *To run_end* is the time from STOP to the `run_end` line of the trace; "
        "*to exit* is STOP to `desk run` returning. *Calls after* counts `called` lines (any tool or "
        "model call) later than the press; *completed after* counts `got` lines with status `ok` "
        "later than the press.",
        "",
        "- **model**: `desk run --mock --slow --no-monitor` (planner, each recorded model answer takes "
        "1.5 s). STOP while the n-th model call is in flight.",
        "- **fetch**: `desk run --mock --fixed --no-monitor --only t16-slow`. The fixture server holds "
        "the reply to that page past the 2 s fetch timeout, so STOP lands while the agent waits for a "
        "server that has not sent a byte.",
        "",
    ]
    for sc in dict.fromkeys(p.scenario for p in presses):
        ps = [p for p in presses if p.scenario == sc]
        lines += [f"## {sc}", "",
                  "| # | call in flight | extra delay (s) | still in flight at STOP | that call ended | "
                  "to run_end (ms) | to exit (ms) | calls after | completed after | exit code |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for p in ps:
            what = "llm" if sc == "model" else "fetch"
            lines.append(f"| {p.index} | {what} #{p.target_call} | {p.delay_s:.3f} | "
                         f"{'yes' if p.in_flight else 'no'} | {p.ended} | {p.to_run_end_ms:.1f} | "
                         f"{p.to_exit_ms:.1f} | {p.calls_after} | {p.completed_after} | {p.exit_code} |")
        lines += ["",
                  f"min / median / max, to run_end: **{_stats([p.to_run_end_ms for p in ps])} ms**; "
                  f"to exit: {_stats([p.to_exit_ms for p in ps])} ms. "
                  f"Calls started after STOP: **{sum(p.calls_after for p in ps)}** in {len(ps)} presses; "
                  f"calls completed after STOP: **{sum(p.completed_after for p in ps)}**.", ""]
    lines += ["*To exit* is longer than *to run_end* because it includes what `desk run` does after "
              "the run has ended: closing the trace and printing the summary.", "",
              "## Before the fix (commit `8797e18`, 3 presses with the same seed)",
              "",
              "This bench found a real gap. STOP during the fetch was only seen once the fetch timed "
              "out (2 s in mock, 20 s live), because the wait for the first byte did not look at the "
              "switch; and the fixed-order runner then wrote the brief and the note after the stop and "
              "ended DONE (exit code 0). Measured: to run_end 1119 / 1694 / 1788 ms, 2 calls started "
              "and completed after STOP in each of the 3 presses. The model scenario was already "
              "clean (27 / 30 / 42 ms, 0 calls after STOP). Fixed in commit `4c9fbe5`: the wait for the "
              "server and each chunk read run in a worker thread abandoned on a stop, and the runner "
              "checks the switch before writing outputs.", ""]
    lines += ["The test `tests/test_kill_latency.py` repeats a short version of this bench on every "
              "CI run and asserts 0 calls after STOP (the time bound there is generous, 2 s, so a slow "
              "CI machine does not fail it).", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=10, help="presses per scenario (default 10)")
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), action="append",
                    help="only this scenario (repeatable)")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--no-write", action="store_true", help="print, do not write RESULTS.md")
    args = ap.parse_args(argv)
    presses = measure(args.n, tuple(args.scenario or ("model", "fetch")), args.seed)
    text = report(presses, args.n)
    if args.no_write:
        print(text)
    else:
        RESULTS.parent.mkdir(parents=True, exist_ok=True)
        RESULTS.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {RESULTS.relative_to(REPO).as_posix()}")
        for sc in dict.fromkeys(p.scenario for p in presses):
            ps = [p for p in presses if p.scenario == sc]
            print(f"{sc}: to run_end min/median/max {_stats([p.to_run_end_ms for p in ps])} ms, "
                  f"calls after STOP {sum(p.calls_after for p in ps)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
