"""The run loop. Code decides the plan; the model only extracts candidates.

For each source on the human-written list: check kill switch and limits,
ask policy, load (fetch or read file) through one reader path, extract
candidates with the model, verify every quote in code, merge candidates per
record, append new versions to the library, then write brief, .ics and
questions. Every step is a trace event. A run ends in exactly one state:
done, stopped (kill switch or limit) or error.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import trace_events as te
from .contracts import (
    Action, CallStatus, Candidate, KillSwitch, Library, Limits, LLMClient, LLMRequest,
    LLMResponse, Policy, RecordStatus, RecordVersion, RunResult, RunStatus, Source,
    SourceSpec, TraceSink, utc_now,
)
from .extract import extract
from .fetch import Fetcher, host_key
from .readers import build_source, list_files, media_type_for, read_file
from .verify import check_value, value_in_quote, verify_quote
from . import outputs

from .kill import stop_reason
from .library import merge_drafts


class StopRun(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(2)


@dataclass
class WorkItem:
    source_id: str
    spec: SourceSpec
    url: str | None = None
    path: Path | None = None


class _TracedLLM:
    """Wraps the client: called/got/cost events, limits charged, kill switch honoured."""

    def __init__(self, runner: "Runner"):
        self.r = runner
        self.inner = runner.llm

    def complete(self, request: LLMRequest) -> LLMResponse:
        r = self.r
        call = r.emit(te.llm_called(r.run_id, request))
        try:
            resp = self.inner.complete(request)
        except Exception as exc:
            if r.kill.is_set():
                r.emit(te.got(r.run_id, call, CallStatus.CANCELLED, "llm · cancelled by kill switch"))
                raise StopRun(stop_reason(r.kill, None) or "kill switch") from None
            r.emit(te.got(r.run_id, call, CallStatus.ERROR, f"llm · error · {exc.__class__.__name__}",
                          error=str(exc)[:300]))
            raise
        if r.kill.is_set():
            r.emit(te.got(r.run_id, call, CallStatus.CANCELLED,
                          "llm · answer discarded, kill switch set during call"))
            raise StopRun(stop_reason(r.kill, None) or "kill switch")
        r.emit(te.llm_got(r.run_id, call, resp))
        r.emit(te.cost(r.run_id, tokens_in=resp.tokens_in, tokens_out=resp.tokens_out,
                       usd=resp.cost_usd, model=resp.model, source_id=request.source_id))
        r.tokens += resp.tokens_in + resp.tokens_out
        r.usd += resp.cost_usd
        r.limits.charge(tokens=resp.tokens_in + resp.tokens_out, usd=resp.cost_usd)
        return resp


@dataclass
class Runner:
    specs: list[SourceSpec]
    llm: LLMClient
    policy: Policy
    library: Library
    trace: TraceSink
    kill: KillSwitch
    limits: Limits
    out_dir: Path
    base_dir: Path = field(default_factory=Path.cwd)
    run_id: str = field(default_factory=new_run_id)
    mode: str = "live"
    fetcher: Fetcher | None = None

    def __post_init__(self) -> None:
        self.out_dir = Path(self.out_dir)
        self.steps = 0
        self.tokens = 0
        self.usd = 0.0
        self.sources_seen = 0
        self.versions_written = 0
        self.changes: list[tuple[RecordVersion | None, RecordVersion]] = []
        self.skipped: list[tuple[str, str]] = []
        self.notes: list[str] = []
        self.questions: list[str] = []
        self.touched: set[str] = set()
        if self.fetcher is None:
            self.fetcher = Fetcher(self._gate, should_cancel=self.kill.is_set)

    # ------------------------------------------------------------ helpers

    def emit(self, event):
        return self.trace.emit(event)

    def _gate(self, url: str) -> tuple[bool, str]:
        d = self.policy.check(Action.FETCH, url, method="GET", requested_by="runner")
        if not d.allowed:
            self.emit(te.policy(self.run_id, d))
        return d.allowed, d.reason

    def _allow(self, action: Action, target: str, source_id: str = "", **ctx: Any) -> bool:
        d = self.policy.check(action, target, requested_by="runner", **ctx)
        if not d.allowed:
            self.emit(te.policy(self.run_id, d, source_id))
        return d.allowed

    def _checkpoint(self) -> None:
        why = stop_reason(self.kill, self.limits)
        if why:
            raise StopRun(why)

    def _llm_checkpoint(self) -> None:
        # Before a model call: stop if a cap is reached or this call would cross it.
        self._checkpoint()
        allows = getattr(self.limits, "allows", None)
        why = allows(steps=0, tokens=1000) if allows else None
        if why:
            raise StopRun(why)

    def _expand(self) -> list[WorkItem]:
        items: list[WorkItem] = []
        for spec in self.specs:
            if spec.url:
                items.append(WorkItem(spec.id, spec, url=spec.url))
            elif spec.path:
                p = Path(spec.path)
                p = p if p.is_absolute() else self.base_dir / p
                if p.is_dir():
                    for f in list_files(p):
                        rel = f.relative_to(p).as_posix()
                        items.append(WorkItem(f"{spec.id}/{rel}", spec, path=f))
                else:
                    items.append(WorkItem(spec.id, spec, path=p))
        return items

    # ------------------------------------------------------------ run

    def run(self) -> RunResult:
        started = utc_now()
        items = self._expand()
        self.emit(te.run_start(self.run_id, mode=self.mode, model=getattr(self.llm, "model", ""),
                               max_steps=getattr(self.limits, "max_steps", 0),
                               max_usd=getattr(self.limits, "max_usd", 0.0), sources=len(items)))
        status, reason = RunStatus.DONE, f"{len(items)} source(s) processed"
        try:
            for item in items:
                self._checkpoint()
                self.steps += 1
                try:
                    self._process(item)
                except StopRun:
                    raise
                except Exception as exc:  # one bad source never ends the run
                    self.skipped.append((item.source_id, f"error: {exc.__class__.__name__}"))
                    self.emit(te.decided(self.run_id, "skip", f"{item.source_id} · error · "
                                         f"{exc.__class__.__name__}: {str(exc)[:120]}",
                                         item.source_id, error=str(exc)[:300]))
                self.limits.charge(steps=1)  # a step is one finished source
            outputs_written = self._write_outputs()
        except StopRun as stop:
            status, reason = RunStatus.STOPPED, stop.reason
            self.emit(te.decided(self.run_id, "kill_switch" if stop.reason.startswith("kill switch") else "limit",
                                 f"stopping cleanly: {stop.reason}"))
            outputs_written = {}
        except Exception as exc:
            status, reason = RunStatus.ERROR, f"{exc.__class__.__name__}: {str(exc)[:200]}"
            outputs_written = {}
        result = RunResult(run_id=self.run_id, status=status, reason=reason, started_at=started,
                           ended_at=utc_now(), steps=self.steps, sources_seen=self.sources_seen,
                           versions_written=self.versions_written, questions=tuple(self.questions),
                           tokens=self.tokens, cost_usd=round(self.usd, 6), outputs=outputs_written)
        self.emit(te.run_end(self.run_id, result))
        return result

    # ------------------------------------------------------------ one source

    def _load(self, item: WorkItem) -> Source | None:
        if item.url:
            call = self.emit(te.called(self.run_id, "fetch", f"fetch · GET {item.url}", item.source_id,
                                       url=item.url))
            res = self.fetcher.get(item.url)
            if res.outcome == "cancelled":
                self.emit(te.got(self.run_id, call, CallStatus.CANCELLED, "fetch · cancelled by kill switch"))
                raise StopRun(stop_reason(self.kill, None) or "kill switch")
            if not res.ok:
                st = CallStatus.BLOCKED if res.outcome == "blocked" else CallStatus.ERROR
                self.emit(te.got(self.run_id, call, st, f"fetch · {res.outcome} · {res.reason}",
                                 outcome=res.outcome, attempts=res.attempts))
                self.skipped.append((item.source_id, f"{res.outcome}: {res.reason}"))
                return None
            self.emit(te.got(self.run_id, call, CallStatus.OK,
                             f"fetch · {res.status} · {len(res.body)} bytes", attempts=res.attempts))
            return build_source(item.source_id, item.url, res.body,
                                media_type_for(item.url, res.headers.get("content-type", "")),
                                kind=item.spec.kind,
                                meta={"final_url": res.final_url or item.url,
                                      "content_type": res.headers.get("content-type", "")})
        assert item.path is not None
        if not self._allow(Action.READ_FILE, str(item.path), item.source_id):
            self.skipped.append((item.source_id, "read blocked by policy"))
            return None
        call = self.emit(te.called(self.run_id, "read_file", f"read_file · {item.path.name}",
                                   item.source_id, path=str(item.path)))
        src = read_file(item.source_id, item.path, item.spec.kind)
        st = CallStatus.ERROR if any(p.startswith("unreadable") for p in src.problems) else CallStatus.OK
        self.emit(te.got(self.run_id, call, st, f"read_file · {len(src.raw)} chars"))
        if st is CallStatus.ERROR:
            self.skipped.append((item.source_id, src.problems[0]))
            return None
        return src

    def _process(self, item: WorkItem) -> None:
        src = self._load(item)
        if src is None:
            return
        self.sources_seen += 1
        self.emit(te.saw_source(self.run_id, src, "fetch" if item.url else "read_file"))
        for ev in te.hidden_text(self.run_id, src):
            self.emit(ev)
        for p in src.problems:
            self.emit(te.decided(self.run_id, "problem", f"{src.id} · {p}", src.id, problem=p))
        if not src.text.strip():
            self.emit(te.decided(self.run_id, "skip", f"{src.id} · no visible text", src.id))
            return
        if not self._allow(Action.EXTRACT, src.id, src.id):
            return
        res = extract(src, _TracedLLM(self), before_call=self._llm_checkpoint)
        if res.truncated:
            self.notes.append(f"{src.id}: text over model input cap, only the start was read")
        for instr in res.instructions_seen:
            self.emit(te.decided(self.run_id, "injection_suspected",
                                 f"{src.id} · instruction in source, not followed", src.id,
                                 excerpt=instr, channel="model-reported"))
        if res.error:
            self.skipped.append((src.id, f"extract failed: {res.error}"))
            self.emit(te.decided(self.run_id, "skip", f"{src.id} · extract dropped · {res.error}",
                                 src.id, error=res.error))
            return
        self._store(src, res.candidates)

    def _draft(self, c: Candidate, src: Source) -> RecordVersion:
        check = verify_quote(c, src)
        self.emit(te.quote_checked(self.run_id, src.id, c.label, c.quote, check))
        problem = check_value(c) or value_in_quote(c)
        if not check.verified:
            status, reason = RecordStatus.UNVERIFIED, check.reason
        elif problem:
            status, reason = RecordStatus.UNVERIFIED, problem
        else:
            status = RecordStatus.VERIFIED
            reason = check.reason if c.value is not None else f"{check.reason}; value not stated"
        return RecordVersion(record_id=c.record_id, field=c.field, label=c.label, value=c.value,
                             quote=c.quote, source_id=src.id, status=status, reason=reason,
                             run_id=self.run_id, created_at=utc_now(), zone_note=c.zone_note,
                             speaker=c.speaker)

    def _store(self, src: Source, candidates: list[Candidate]) -> None:
        groups: dict[str, list[RecordVersion]] = {}
        for c in candidates:
            d = self._draft(c, src)
            if d.status is RecordStatus.UNVERIFIED:
                self.emit(te.decided(self.run_id, "unverified", f"{d.record_id} · {d.reason}",
                                     src.id, excerpt=d.quote))
            groups.setdefault(d.record_id, []).append(d)
        for rid, drafts in groups.items():
            self._checkpoint()
            draft = merge_drafts(drafts)
            draft = replace(draft, version=0, prev_version=None)
            if draft.status is RecordStatus.DISPUTED:
                self.emit(te.decided(self.run_id, "disputed", f"{rid} · {draft.reason} · question written",
                                     src.id))
                self.questions.append(rid)
            prev = self.library.latest(rid)
            if draft.same_fact(prev):
                self.emit(te.decided(self.run_id, "unchanged", f"{rid} · unchanged since v{prev.version}",
                                     src.id))
                self.touched.add(rid)
                continue
            target = str(getattr(self.library, "path", self.out_dir / "library" / "library.jsonl"))
            if not self._allow(Action.LIBRARY_APPEND, target, src.id):
                continue
            call = self.emit(te.called(self.run_id, "library_append", f"library_append · {rid}", src.id))
            stored = self.library.append(draft)
            self.emit(te.appended(self.run_id, stored))
            self.touched.add(rid)
            if prev is None or stored.version != prev.version:
                self.versions_written += 1
                self.changes.append((prev, stored))
                if prev is not None:
                    self.emit(te.decided(self.run_id, "changed",
                                         f"{rid} · {prev.value} -> {stored.value} · v{prev.version} kept",
                                         src.id, old=prev.value, new=stored.value))
            del call

    # ------------------------------------------------------------ outputs

    def _write(self, path: Path, text: str, name: str, written: dict[str, str]) -> None:
        if not self._allow(Action.WRITE_OUTPUT, str(path)):
            return
        call = self.emit(te.called(self.run_id, "write_output", f"write_output · {name}", path=str(path)))
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="") as fh:  # "x": never overwrite
            fh.write(text)
        self.emit(te.got(self.run_id, call, CallStatus.OK, f"write_output · {path.name}"))
        written[name] = str(path)

    def _write_outputs(self) -> dict[str, str]:
        latest = [r.latest for r in self.library.records()]
        written: dict[str, str] = {}
        run_dir = self.out_dir / "runs" / self.run_id
        self._write(run_dir / "brief.md",
                    outputs.brief_markdown(self.run_id, latest, self.changes, self.skipped, self.notes),
                    "brief", written)
        self._write(run_dir / "deadlines.ics", outputs.ics_calendar(latest), "ics", written)
        q = outputs.questions_markdown(self.run_id, latest)
        if q:
            self._write(self.out_dir / "questions" / f"{self.run_id}.md", q, "questions", written)
        return written
