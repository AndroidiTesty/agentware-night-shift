"""Re-record the mock's extract answers from a live run over the fixtures.

Steps (a key is needed only for step 2):

1. ``python -m desk.mock_server --port 8765`` (round 1), and
   ``python -m desk.mock_record sources --base http://127.0.0.1:8765 --out live_sources.json``
2. ``desk run --sources live_sources.json --record round1.json --no-monitor``; then serve
   round 2 (``--round 2``), write a source list with ``--only t01-contest`` and record
   ``round2.json`` the same way.
3. ``python -m desk.mock_record merge round1.json --round2 round2.json --date 2026-11-27``
   rewrites ``tests/fixtures/llm/recorded.json``: every extract answer comes from the live
   run, except the cases listed in ``KEEP_HAND_WRITTEN``, which stay wrong on purpose.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .mock_server import FIXTURES

ANSWERS = FIXTURES / "llm" / "recorded.json"
EXTRACT_PURPOSES = ("extract", "extract_repair")

# Wrong on purpose, so the offline demo always shows the quote check catching a model:
# T05 invents a date that is only in a banner image, T20 answers out of schema and then
# invents a quote. A live model may well not make these mistakes.
KEEP_HAND_WRITTEN = {
    "t05-banner": "T05: invented date from a banner image, must end unverified",
    "t20-schema": "T20: out-of-schema answer, then an invented quote, must end unverified",
}


# Answers recorded before extraction returned ``date_kind`` got it afterwards from this rule
# (``date_kind_note`` in each recording file). The kind comes from what the label says the
# date is (its role words), never from a name: "Lark Open Data Grants application deadline"
# is a deadline, "applications open date" is a start.
_DEADLINE_WORDS = ("deadline", "due", "closing", "closes", "close")


def date_kind_by_label(label: str) -> str:
    words = label.lower().replace("-", " ").split()
    text = " ".join(words)
    if any(w in _DEADLINE_WORDS for w in words):
        return "deadline"
    if "period" in words:
        return "period"
    if "decision" in words or "review date" in text or "offsite date" in text:
        return "event"
    if "open date" in text or "opening date" in text or "opens" in words:
        return "start"
    return "deadline"


def live_sources(base: str, out: Path, only: set[str] | None = None,
                 owner: str = "owner@deadline-desk.invalid") -> Path:
    d = json.loads((FIXTURES / "sources.json").read_text(encoding="utf-8"))
    specs = []
    for s in d["sources"]:
        if only and s["id"] not in only:
            continue
        spec = {k: v for k, v in s.items() if k in {"id", "url", "path", "kind", "check", "role"}}
        if spec.get("url"):
            spec["url"] = spec["url"].replace("{base}", base.rstrip("/"))
        if spec.get("path"):
            spec["path"] = str((FIXTURES / spec["path"]).resolve())
        specs.append(spec)
    out.write_text(json.dumps({"owner": owner, "sources": specs}, indent=1) + "\n", encoding="utf-8")
    return out


def _extracts(path: Path) -> list[dict[str, Any]]:
    d = json.loads(path.read_text(encoding="utf-8"))
    return [a for a in d.get("answers", []) if a.get("purpose") in EXTRACT_PURPOSES]


def _text_obj(text: str) -> Any:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text


def merge(round1: Path, round2: Path | None, date: str, out: Path = ANSWERS,
          round2_marker: str = "March 10, 2027") -> dict[str, Any]:
    old = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {"answers": []}
    hand = [a for a in old["answers"] if a.get("source_id") in KEEP_HAND_WRITTEN]
    for a in hand:
        a["_note"] = "hand-written on purpose: " + KEEP_HAND_WRITTEN[a["source_id"]]
    live1 = [a for a in _extracts(round1) if a.get("source_id") not in KEEP_HAND_WRITTEN]
    live2 = [a for a in _extracts(round2) if a.get("source_id") not in KEEP_HAND_WRITTEN] if round2 else []
    models = sorted({a.get("model", "") for a in live1 + live2} - {""})
    answers = []
    for a in live2:  # round-2 answers first: they only apply when the prompt shows the changed page
        answers.append({**_clean(a), "if_prompt_contains": round2_marker})
    answers += [_clean(a) for a in live1]
    answers += hand
    cost = round(sum(float(a.get("cost_usd") or 0) for a in live1 + live2), 6)
    doc = {
        "model": f"recorded from a live run on {date}, model {', '.join(models) or 'unknown'}",
        "recorded_on": date,
        "recorded_model": ", ".join(models),
        "live_cost_usd": cost,
        "_note": ("Extract answers recorded from one live run over these fixtures (round 2 = the "
                  "changed contest page). Hand-written on purpose: "
                  + "; ".join(KEEP_HAND_WRITTEN.values()) + "."),
        "answers": answers,
    }
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return doc


def _clean(a: dict[str, Any]) -> dict[str, Any]:
    keep = {k: a[k] for k in ("purpose", "source_id", "attempt", "tokens_in", "tokens_out",
                              "cost_usd", "model", "stop_reason") if k in a}
    keep["text"] = _text_obj(a.get("text", ""))
    return keep


PLANNER = FIXTURES.parents[1] / "recordings" / "mock_planner.json"
PLANNER_TABLE = FIXTURES.parents[1] / "recordings" / "mock_planner_candidates.json"


def planner_table(out: Path = PLANNER_TABLE) -> dict[str, Any]:
    """Offline, no key: replay the recorded planner over round 1 (the run it was recorded
    against) and write which candidate each of its ids names. ``ContentMatchedPlanner``
    uses this to find the same candidates on day 2, when the ids shift."""
    import tempfile
    from .fetch import Fetcher
    from .kill import FileKillSwitch
    from .library import AppendOnlyLibrary
    from .limits import RunLimits
    from .mock import sandbox
    from .mock_llm import MockLLM
    from .planner import PlannerRunner
    from .policy import DeskPolicy
    from .trace import MemoryTraceSink
    with tempfile.TemporaryDirectory() as tmp, sandbox() as sb:
        sbx = Path(tmp)
        policy = DeskPolicy.from_sources(sb.sources, sandbox=sbx, owner="owner@deadline-desk.invalid")
        kill = FileKillSwitch.for_sandbox(sbx)
        r = PlannerRunner(specs=sb.sources, llm=sb.llm, planner_llm=MockLLM.from_file(PLANNER),
                          policy=policy, library=AppendOnlyLibrary(policy.library_path, policy=policy),
                          trace=MemoryTraceSink(), kill=kill, limits=RunLimits(), out_dir=sbx, mode="mock")
        r.fetcher = Fetcher(r._gate, should_cancel=kill.is_set, timeout=2, backoff=0)
        r.run()
        table = {cid: {"source_id": c.source_id, "field": c.field.value, "label": c.label,
                       "value": c.value, "date_kind": c.date_kind, "quote": c.quote}
                 for cid, (c, _src) in r.cands.items()}
    doc = {"note": "Which candidate each id in mock_planner.json names: the ids the recorded planner "
                   "saw in round 1. Written offline by `python -m desk.mock_record planner-table` "
                   "from the recorded answers; no model was called.",
           "candidates": table}
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.mock_record")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sources", help="fixture source list pointing at a running mock_server")
    s.add_argument("--base", default="http://127.0.0.1:8765")
    s.add_argument("--out", required=True)
    s.add_argument("--only", help="comma-separated source ids")
    m = sub.add_parser("merge", help="rewrite recorded.json from live recordings")
    m.add_argument("round1")
    m.add_argument("--round2")
    m.add_argument("--date", required=True)
    sub.add_parser("planner-table", help="write recordings/mock_planner_candidates.json (offline)")
    args = ap.parse_args(argv)
    if args.cmd == "planner-table":
        print(f"{PLANNER_TABLE}: {len(planner_table()['candidates'])} candidates")
    elif args.cmd == "sources":
        only = set(args.only.split(",")) if args.only else None
        print(live_sources(args.base, Path(args.out), only))
    else:
        doc = merge(Path(args.round1), Path(args.round2) if args.round2 else None, args.date)
        print(f"{ANSWERS}: {len(doc['answers'])} answers · {doc['model']} · live cost ${doc['live_cost_usd']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
