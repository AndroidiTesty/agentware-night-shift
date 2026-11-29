"""``desk replay <trace> --rerun``: run the agent's code again on what the trace recorded.

Plain ``desk replay`` plays the recorded events back and rebuilds the records
from them. ``--rerun`` goes further: it builds a new runner of the same kind
(planner or fixed order) and runs it, offline, on

- the sources as the trace saw them (each one rebuilt by the reader from its
  recorded raw text; where the reader now gives a different result the
  recorded source is used and the verdict says so),
- the model answers the trace recorded (``ReplayLLM``: same purpose, source
  and attempt, same answer),
- the past-award responses the trace recorded,
- the library as it stood before the run (the stored library's versions that
  precede this run's first one),

with every network connection refused in code and today's date pinned to the
run's own UTC date (or to ``DESK_TODAY`` when that is set). Everything that
decides is the current code: readers and input checks, the parser of the
model's answers, quote verification, merging, the policy, the outputs. The new run writes into a scratch folder; its records
are then compared, version by version, with the ones the run stored.

What it cannot redo: a run that was stopped (a key press or a cap mid-run is
not reproducible) or one whose trace lacks the model answers or sources.
Then it says so in one line.
"""
from __future__ import annotations

import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from . import clock
from .contracts import (
    EventType, RecordVersion, RunStatus, Source, SourceKind, SourceSpec, TraceEvent,
)
from .fetch import FetchResult
from .readers import build_source
from .replay import ReplayLLM, comparable, network_blocked, records_from_trace, run_end_from_trace
from .runner import WorkItem

DEFAULT_OWNER = "owner@deadline-desk.invalid"


@dataclass
class RerunReport:
    possible: bool
    why_not: str = ""
    compared: int = 0
    matched: int = 0
    mismatches: list[str] = field(default_factory=list)
    reader_notes: list[str] = field(default_factory=list)
    status: str = ""

    @property
    def ok(self) -> bool:
        return not self.possible or (not self.mismatches and self.matched == self.compared)

    def lines(self) -> list[str]:
        if not self.possible:
            return [f"rerun not possible: {self.why_not}"]
        head = (f"rerun check: {self.matched} of {self.compared} records match when the current code "
                f"runs again on the recorded sources and model answers (offline, run ended {self.status})")
        if self.mismatches:
            head += f"; {len(self.mismatches)} mismatch(es)"
        return [head] + [f"  mismatch: {m}" for m in self.mismatches] + [f"  {n}" for n in self.reader_notes]


@contextmanager
def _pinned_today(day: str) -> Iterator[None]:
    old = os.environ.get(clock.ENV)
    os.environ[clock.ENV] = day
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(clock.ENV, None)
        else:
            os.environ[clock.ENV] = old


class _RecordedFetcher:
    """Answers the runner's network calls from the trace: a fetch never happens
    (sources come from ``_RerunMixin._load``), a past-award search gets the
    response the run recorded, in order."""

    def __init__(self, responses: list[dict[str, Any]]):
        self._responses = list(responses)

    def get(self, url: str) -> FetchResult:  # pragma: no cover - _load never fetches
        return FetchResult(url=url, outcome="blocked", reason="rerun: no network")

    def post_json(self, url: str, body: Any, gate: Any = None) -> FetchResult:
        import json

        if not self._responses:
            return FetchResult(url=url, outcome="error", reason="rerun: no recorded response left")
        return FetchResult(url=url, outcome="ok", status=200,
                           body=json.dumps(self._responses.pop(0)).encode("utf-8"),
                           headers={"content-type": "application/json"})


def _plan(events: list[TraceEvent]) -> tuple[list[WorkItem], dict[str, Source | None], dict[str, str], list[str]]:
    """Work items in the order the run touched them, the source each one gave
    (None = the load failed, with its reason), and notes on rebuilt sources."""
    # a source's role is config, not data: the run's trace shows it where it mattered, in the
    # aggregator-vs-source disputes it decided (``_cross_source``)
    aggregators = {e.data.get("source_id", "").split("/")[0] for e in events
                   if e.type == EventType.DECIDED and e.data.get("kind") == "disputed" and e.data.get("primary")}
    order: list[str] = []
    item_of: dict[str, WorkItem] = {}
    failed: dict[str, str] = {}
    saw: dict[str, Source] = {}
    calls: dict[str, str] = {}
    for e in events:
        d = e.data
        sid = d.get("source_id", "")
        if e.type == EventType.CALLED and e.tool in ("fetch", "read_file") and sid:
            calls[d.get("call_id", "")] = sid
            if sid not in item_of:
                role = "aggregator" if sid.split("/")[0] in aggregators else "primary"
                spec = SourceSpec(id=sid, url=d.get("url"), path=d.get("path"), role=role)
                item_of[sid] = WorkItem(sid, spec, url=d.get("url"),
                                        path=Path(d["path"]) if d.get("path") else None)
                order.append(sid)
        elif e.type == EventType.GOT and e.tool in ("fetch", "read_file") and str(e.status) != "ok":
            s = calls.get(d.get("call_id", ""), "")
            if s:
                failed[s] = (e.summary.split("·", 1)[-1].strip() or "not loaded")
        elif e.type == EventType.SAW and isinstance(d.get("source"), dict):
            saw[sid or d["source"].get("id", "")] = Source.from_dict(d["source"])
        elif e.type == EventType.DECIDED and d.get("kind") == "not_read" and sid and sid not in item_of:
            item_of[sid] = WorkItem(sid, SourceSpec(id=sid, url=sid if "://" in sid else None), url=None,
                                    path=Path(sid))
            order.append(sid)
    sources: dict[str, Source | None] = {}
    notes: list[str] = []
    same = 0
    for sid in order:
        if sid in saw:
            rec = saw[sid]
            # the raw text back to bytes: in the encoding the reader found, when it recorded one
            enc = next((m.group(1) for p in rec.problems
                        for m in [re.search(r"decoded as ([\w-]+)", p)] if m), "")
            try:
                data = rec.raw.encode(enc) if enc else rec.raw.encode("utf-8")
            except (LookupError, UnicodeEncodeError):
                data, enc = rec.raw.encode("utf-8"), ""
            new = build_source(sid, rec.origin, data, rec.media_type, rec.kind,
                               meta=dict(rec.meta), charset=None if enc else "utf-8")
            if new.text == rec.text and tuple(new.problems) == tuple(rec.problems) and \
                    [h.text for h in new.hidden] == [h.text for h in rec.hidden]:
                sources[sid] = new
                same += 1
            else:
                sources[sid] = rec
                why = ("text" if new.text != rec.text else "problems" if tuple(new.problems) != tuple(rec.problems)
                       else "hidden text")
                notes.append(f"reader: {sid} used as recorded (the current reader gives a different {why} for its recorded raw text)")
        else:
            sources[sid] = None
    if saw:
        notes.insert(0, f"reader: {same} of {len(saw)} source(s) rebuilt by the current reader from their "
                        "recorded raw text, identical to the run")
    return [item_of[s] for s in order], sources, failed, notes


def rerun(trace_path: str | Path, events: list[TraceEvent], out_dir: str | Path | None = None) -> RerunReport:
    """Run the current code again on what ``events`` recorded and compare the records."""
    from .kill import FileKillSwitch
    from .library import AppendOnlyLibrary
    from .limits import RunLimits
    from .planner import PlannerRunner
    from .policy import DeskPolicy
    from .replay import stored_library
    from .runner import Runner
    from .trace import MemoryTraceSink

    end = run_end_from_trace(events)
    start = next((e for e in events if e.type == EventType.RUN_START), None)
    if start is None or end is None:
        return RerunReport(False, "the trace has no run_start or run_end (torn trace)")
    if end.status is not RunStatus.DONE:
        return RerunReport(False, f"the run ended {str(end.status).upper()}; a stop or a cap mid-run "
                                  "cannot be reproduced")
    llm = ReplayLLM(events)
    n_calls = sum(1 for e in events if e.type == EventType.CALLED and e.tool == "llm")
    if n_calls and len(llm) == 0:
        return RerunReport(False, "the trace holds no model answers (older trace format)")
    items, sources, failed, notes = _plan(events)
    if not items:
        return RerunReport(False, "the trace records no sources")
    loaded = {e.data.get("source_id") for e in events
              if e.type == EventType.GOT and e.tool in ("fetch", "read_file") and str(e.status) == "ok"}
    missing = [sid for sid in loaded if sid and sources.get(sid) is None]
    if missing:
        return RerunReport(False, f"the trace does not hold the source text of {missing[0]} "
                                  "(older trace format)")
    run_id = end.run_id
    mine = records_from_trace(events)
    # the library as it stood before the run: stored versions ahead of this run's first one
    before: list[str] = []
    lib = stored_library(trace_path)
    if lib is not None:
        import json

        for line in lib.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                if json.loads(line).get("run_id") == run_id:
                    break
            except ValueError:
                continue
            before.append(line)
    elif any(v.version > 1 and (v.record_id, v.version - 1) not in {(x.record_id, x.version) for x in mine}
             for v in mine):
        return RerunReport(False, "the run started on a library that is not next to the trace")
    m = re.search(r"notify · ([^ ·]+@[^ ·]+)", " ".join(e.summary for e in events
                                                         if e.type == EventType.CALLED and e.tool == "notify"))
    owner = m.group(1) if m else DEFAULT_OWNER
    ted = [e for e in events if e.type == EventType.CALLED and e.tool == "ted_search"]
    ted_api = ted[0].data.get("url", "") if ted else ""
    responses = [e.data["response"] for e in events
                 if e.type == EventType.GOT and e.tool == "ted_search" and isinstance(e.data.get("response"), dict)]
    mode = str(start.data.get("mode", ""))
    planner = "planner" in mode
    tmp = tempfile.TemporaryDirectory(prefix="desk_rerun_") if out_dir is None else None
    out = Path(tmp.name if tmp else out_dir)
    try:
        policy = DeskPolicy.from_sources([it.spec for it in items], sandbox=out, owner=owner,
                                         search_endpoints=[ted_api] if ted_api else ())
        lp = policy.library_path
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text("".join(x + "\n" for x in before), encoding="utf-8")
        library = AppendOnlyLibrary(lp, policy=policy)
        sink = MemoryTraceSink()
        recorded = dict(sources)
        reasons = dict(failed)

        def load(self, item: WorkItem):  # noqa: ANN001
            src = recorded.get(item.source_id)
            if src is None:
                self.skipped.append((item.source_id, reasons.get(item.source_id, "not loaded in the run")))
            return src

        base = PlannerRunner if planner else Runner
        cls = type("RerunRunner", (base,), {"_load": load})
        specs = [it.spec for it in items]
        roots = {it.source_id.split("/")[0] for it in items if it.spec.role == "aggregator"} - {s.id for s in specs}
        specs += [SourceSpec(id=r, role="aggregator") for r in sorted(roots)]
        common = dict(specs=specs, llm=llm, policy=policy, library=library, trace=sink,
                      kill=FileKillSwitch.for_sandbox(out),
                      limits=RunLimits(max_steps=start.data.get("max_steps") or None,
                                       max_usd=start.data.get("max_usd") or None),
                      out_dir=out, run_id=run_id, mode=mode.replace(", planner", ""),
                      trigger=str(start.data.get("trigger", "manual")), canary=False,
                      fetcher=_RecordedFetcher(responses))
        if ted_api:
            common["ted_api"] = ted_api
        runner = cls(planner_llm=llm, **common) if planner else cls(**common)
        runner._expand = lambda: list(items)  # the run's own items, in the order it touched them
        # the run's own date, unless DESK_TODAY is set (then the run most likely used it too)
        day = os.environ.get(clock.ENV, "").strip() or (start.ts or "")[:10] or clock.today().isoformat()
        with _pinned_today(day), network_blocked():
            result = runner.run()
        new = [v for r in AppendOnlyLibrary(lp).records() for v in r.versions if v.run_id == run_id]
    finally:
        if tmp is not None:
            tmp.cleanup()
    a = {(v.record_id, v.version): v for v in mine}
    b = {(v.record_id, v.version): v for v in new}
    bad = []
    for k, v in a.items():
        if k not in b:
            bad.append(f"{k[0]} v{k[1]}: stored by the run, not produced again")
        elif comparable(v) != comparable(b[k]):
            diff = [f for f, x, y in zip(("record_id", "version", "prev_version", "value", "quote", "status",
                                          "reason", "alternatives", "zone_note", "speaker", "run_id"),
                                         comparable(v), comparable(b[k])) if x != y]
            bad.append(f"{k[0]} v{k[1]}: differs in {', '.join(diff)}")
    bad += [f"{k[0]} v{k[1]}: produced again, not stored by the run" for k in b if k not in a]
    matched = sum(1 for k, v in a.items() if k in b and comparable(v) == comparable(b[k]))
    if str(result.status) != str(end.status):
        bad.append(f"run status: stored {end.status}, rerun {result.status} ({result.reason[:120]})")
    return RerunReport(True, compared=len(a), matched=matched, mismatches=bad, reader_notes=notes,
                       status=str(result.status).upper())
