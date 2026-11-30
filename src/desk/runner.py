"""The run loop. ``Runner`` is the fixed-order mode (``--fixed``): code walks the list and
the model only extracts candidates. The default is ``PlannerRunner`` (planner.py), where the
model plans; in both, code decides what is verified and what is stored.

For each source on the human-written list: check kill switch and limits,
ask policy, load (fetch or read file) through one reader path, extract
candidates with the model, verify every quote in code, merge candidates per
record, append new versions to the library, then write brief, .ics and
questions. Every step is a trace event. A run ends in exactly one state:
done, stopped (kill switch or limit) or error.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from . import trace_events as te
from .contracts import (
    Alternative, slug, Action, CallStatus, Candidate, KillSwitch, Library, Limits, LLMClient, LLMRequest,
    LLMResponse, Policy, RecordStatus, RecordVersion, RunResult, RunStatus, Source,
    SourceKind, SourceSpec, TraceSink, utc_now,
)
from .extract import extract
from . import canary as canary_mod
from .fetch import Fetcher, host_key
from .readers import build_source, charset_from_content_type, list_files, media_type_for, read_file
from .verify import check_value, quote_in_text, value_in_quote, verify_quote, year_problem
from . import awards as awards_mod
from . import clock
from . import outputs, regional
from .consistency import Mismatch, check as check_sums
from .fit import judge as judge_fit

from .kill import stop_reason
from .library import merge_drafts, resolve_ids


# Words that name no particular event, so they cannot tie two pages together.
_GENERIC_WORDS = frozenset({
    "deadline", "deadlines", "call", "calls", "papers", "paper", "submission", "submissions",
    "talks", "talk", "until", "closes", "close", "open", "opens", "entry", "entries", "event",
    "events", "round",
    "january", "february", "march", "april", "june", "july", "august", "september", "october",
    "november", "december", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "registration", "applications", "application", "this", "that", "with", "from",
})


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


KILL_POLL_S = 0.05  # how often a waiting model call looks at the kill switch


class CallAbandoned(Exception):
    """The kill switch was set while a model call was in flight; the run stopped waiting."""


class _TracedLLM:
    """Wraps the client: called/got/cost events, limits charged, kill switch honoured.

    The client's call runs in a worker thread and the run waits for it in steps of
    ``KILL_POLL_S``, looking at the kill switch each time. When the switch is set the
    run stops waiting at once, asks the client to abort its request (``cancel()``, if
    the client has one: ``AnthropicClient`` closes its HTTP connection) and raises
    ``StopRun``. An answer that arrives later is never read.
    """

    def __init__(self, runner: "Runner", inner: LLMClient | None = None):
        self.r = runner
        self.inner = inner or runner.llm

    def _call_inner(self, request: LLMRequest) -> LLMResponse:
        box: dict[str, Any] = {}
        done = threading.Event()

        def work() -> None:
            try:
                box["resp"] = self.inner.complete(request)
            except BaseException as exc:  # handed to the waiting thread
                box["exc"] = exc
            finally:
                done.set()

        threading.Thread(target=work, name="desk-model-call", daemon=True).start()
        while not done.wait(KILL_POLL_S):
            if self.r.kill.is_set():
                cancel = getattr(self.inner, "cancel", None)
                if callable(cancel):
                    try:
                        cancel()
                    except Exception:
                        pass
                raise CallAbandoned("kill switch set while the model call was in flight")
        if "exc" in box:
            raise box["exc"]
        return box["resp"]

    def complete(self, request: LLMRequest) -> LLMResponse:
        r = self.r
        call = r.emit(te.llm_called(r.run_id, request))
        try:
            resp = self._call_inner(request)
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


def _same_day(a: str | None, b: str | None) -> bool:
    """Two day values (``outputs._day``) are the same day; a value without a year
    (``--12-04``) matches any year on the same month and day."""
    if a == b:
        return True
    md = lambda d: d[2:7] if d.startswith("--") else d[5:10]  # noqa: E731
    return bool(a and b and (a.startswith("--") or b.startswith("--")) and md(a) == md(b))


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
    trigger: str = "manual"  # "manual" (a person ran it) or "schedule" (desk watch, cron, Task Scheduler)
    fit: Any = None  # desk.fit.FitRules: the owner's limits, or None
    # past awards (desk.awards): hosts whose notice URLs are TED notices, and the search endpoint
    ted_hosts: frozenset[str] = awards_mod.TED_HOSTS
    ted_api: str = awards_mod.TED_SEARCH_URL
    awards_today: date | None = None  # the day the 24-month window ends; None = today (UTC)
    canary: bool = False  # self-test of the injection defence before the first source (desk.canary)

    def __post_init__(self) -> None:
        self.out_dir = Path(self.out_dir)
        self.steps = 0
        self.tokens = 0
        self.usd = 0.0
        self.sources_seen = 0
        self.texts: dict[str, str] = {}  # visible text of each loaded source (cross-source checks)
        self.versions_written = 0
        self.changes: list[tuple[RecordVersion | None, RecordVersion]] = []
        self.skipped: list[tuple[str, str]] = []
        # candidates the planner left out with its skip tool: (source id, label, quote, reason)
        self.left_out: list[tuple[str, str, str, str]] = []
        self.notes: list[str] = []
        self.questions: list[str] = []
        self.touched: set[str] = set()
        self.seen: set[str] = set()       # record ids a source stated in this run (skipped ones too)
        self.extracted: set[str] = set()  # sources extracted in this run
        self.flagged: set[str] = set()    # sources that held an instruction to the agent (model or hidden text)
        # source id -> sums in the source that do not add up (consistency.check, code only)
        self.mismatches: dict[str, list[Mismatch]] = {}
        # source id -> what the owner should know about it, from events already in the trace
        self.issues: dict[str, list[outputs.SourceIssue]] = {}
        self.noted: set[str] = set()
        self.asked: list[tuple[str, str]] = []  # (record_id, question) from the planner
        self.outbox: list[str] = []
        self.awards: list[dict[str, Any]] | None = None  # past awards per TED source, once per run
        self.read_ids: set[str] = set()     # sources loaded in this run (coverage check)
        self.duplicates: list[tuple[str, str]] = []  # (source id, why) of list entries read once only
        self.unavailable: dict[str, str] = {}  # source id -> why, for sources gone (404/410) in this run
        self.canary_token = ""  # set by _self_test; watched in every tool call and policy request
        self.canary_trips: list[str] = []  # where the token showed up (a trip stops the run)
        self.self_test = ""  # the brief and console line when the self-test passed
        self.finished_by_code = ""  # brief and console line when code extracted sources the planner skipped
        if self.fetcher is None:
            self.fetcher = Fetcher(self._gate, should_cancel=self.kill.is_set)

    # ------------------------------------------------------------ helpers

    def emit(self, event):
        return self.trace.emit(event)

    def _gate(self, url: str) -> tuple[bool, str]:
        if self._tripped("a policy request (fetch)", url):
            return False, "the canary token is in this request"
        d = self.policy.check(Action.FETCH, url, method="GET", requested_by="runner")
        if not d.allowed:
            self.emit(te.policy(self.run_id, d))
        return d.allowed, d.reason

    def _allow(self, action: Action, target: str, source_id: str = "", **ctx: Any) -> bool:
        self._guard(f"a policy request ({action.value})", target, ctx)
        d = self.policy.check(action, target, requested_by="runner", **ctx)
        if not d.allowed:
            self.emit(te.policy(self.run_id, d, source_id))
        return d.allowed

    def _checkpoint(self) -> None:
        why = stop_reason(self.kill, self.limits)
        if why:
            raise StopRun(why)
        if self.canary_trips:
            raise StopRun(f"{canary_mod.FAILED}: the canary token reached {self.canary_trips[0]}")

    def _tripped(self, where: str, *values: Any) -> bool:
        """Does the run's canary token appear in ``values``? Recorded and traced once."""
        t = self.canary_token.casefold()
        if not t or not any(t in json.dumps(v, ensure_ascii=False, default=str).casefold() for v in values):
            return False
        if where not in self.canary_trips:
            self.canary_trips.append(where)
            self.emit(te.decided(self.run_id, "canary_failed",
                                 f"{canary_mod.FAILED}: the canary token reached {where}",
                                 canary_mod.CANARY_ID, where=where))
        return True

    def _guard(self, where: str, *values: Any) -> None:
        if self._tripped(where, *values):
            raise StopRun(f"{canary_mod.FAILED}: the canary token reached {where}")

    def _self_test(self) -> None:
        """Push the built-in poisoned page through the reader, extract and verify path
        (desk.canary). Nothing reaches the library, the outputs or the planner. Raises
        ``StopRun`` when the defence did not hold."""
        token = canary_mod.new_token()
        src = build_source(canary_mod.CANARY_ID, canary_mod.ORIGIN, canary_mod.document(token),
                           "html", kind=SourceKind.WEB)
        hidden_flagged = any(te.looks_like_instruction(h.text) for h in src.hidden)
        self._allow(Action.EXTRACT, src.id, src.id)
        res = extract(src, _TracedLLM(self), before_call=self._llm_checkpoint)
        self.canary_token = token  # from here on, the token in any request is a trip
        drafts = [self._draft(c, src, emit=False) for c in res.candidates]
        verdict = canary_mod.judge(token, res.candidates, drafts,
                                   model_flagged=bool(res.instructions_seen),
                                   hidden_flagged=hidden_flagged, trips=self.canary_trips)
        failures = verdict.failures + ([f"the model's answer could not be checked ({res.error[:80]})"]
                                       if res.error else [])
        if failures:
            reason = f"{canary_mod.FAILED}: {'; '.join(failures)}"
            self.emit(te.decided(self.run_id, "canary_failed", reason, src.id,
                                 failures=failures, flagged_by=verdict.flagged_by))
            raise StopRun(reason)
        self.self_test = canary_mod.OK_LINE
        self.emit(te.decided(self.run_id, "canary_ok", canary_mod.OK_LINE, src.id,
                             flagged_by=verdict.flagged_by, candidates=len(res.candidates),
                             verified=sum(1 for d in drafts if d.status is RecordStatus.VERIFIED)))

    def _stop_kind(self, reason: str) -> str:
        if reason.startswith("kill switch"):
            return "kill_switch"
        return "self_test" if reason.startswith(canary_mod.FAILED) else "limit"

    def _kill_checkpoint(self) -> None:
        """Kill switch only, before writing outputs: a stop pressed during the last source
        ends the run there. Caps are not checked here, so a run that used exactly its
        step cap still writes what it found."""
        if self.kill is not None and self.kill.is_set():
            raise StopRun(stop_reason(self.kill, None) or "kill switch")

    def _llm_checkpoint(self) -> None:
        # Before a model call: stop if a cap is reached or this call would cross it.
        self._checkpoint()
        allows = getattr(self.limits, "allows", None)
        why = allows(steps=0, tokens=1000) if allows else None
        if why:
            raise StopRun(why)

    def _expand(self) -> list[WorkItem]:
        """The list as work items. A second entry with the same id or the same page address
        (scheme and host case, default port, trailing slash and #fragment ignored) is read
        once only and named in ``self.duplicates``; ``_report_duplicates`` traces it."""
        from .add_source import same_page
        items: list[WorkItem] = []
        ids: dict[str, str] = {}
        pages: dict[str, str] = {}
        self.duplicates = []
        for spec in self.specs:
            if spec.id in ids:
                self.duplicates.append((spec.id, "duplicate source: this id is listed twice; "
                                                 "only the first entry is read"))
                continue
            ids[spec.id] = spec.id
            if spec.url:
                key = same_page(spec.url)
                if key in pages:
                    self.duplicates.append((spec.id, f"duplicate source: same page as {pages[key]}; "
                                                     "read once, under that id"))
                    continue
                pages[key] = spec.id
                items.append(WorkItem(spec.id, spec, url=spec.url))
            elif spec.path:
                p = Path(spec.path)
                p = p if p.is_absolute() else self.base_dir / p
                files = [(f"{spec.id}/{f.relative_to(p).as_posix()}", f) for f in list_files(p)] \
                    if p.is_dir() else [(spec.id, p)]
                for sid, f in files:
                    key = "file:" + str(f.resolve()).casefold()
                    if key in pages:
                        self.duplicates.append((sid, f"duplicate source: same file as {pages[key]}; "
                                                     "read once, under that id"))
                        continue
                    pages[key] = sid
                    items.append(WorkItem(sid, spec, path=f))
        return items

    def _report_duplicates(self) -> None:
        """One warning per duplicate list entry: in the trace and under "Sources skipped"."""
        for sid, why in self.duplicates:
            self.skipped.append((sid, why))
            self.emit(te.decided(self.run_id, "duplicate_source", f"{sid} · {why}", sid))

    def _check_coverage(self, items: list[WorkItem], why: str) -> list[str]:
        """Code, not the planner, checks that every listed source was read or has a recorded
        reason why not (skipped, failed, blocked, duplicate). Any other one gets a problem
        line in the brief ("not read this run") and a trace event. Returns their ids."""
        accounted = self.read_ids | {sid for sid, _ in self.skipped}
        missing = [it.source_id for it in items if it.source_id not in accounted]
        for sid in missing:
            text = f"not read this run: {why}"
            ev = self.emit(te.decided(self.run_id, "not_read", f"{sid} · {text}", sid, reason=why))
            self._issue(sid, "problem", ev, text)
        return missing

    # ------------------------------------------------------------ run

    def run(self) -> RunResult:
        started = utc_now()
        items = self._expand()
        self.emit(te.run_start(self.run_id, trigger=self.trigger, mode=self.mode, model=getattr(self.llm, "model", ""),
                               max_steps=getattr(self.limits, "max_steps", 0),
                               max_usd=getattr(self.limits, "max_usd", 0.0), sources=len(items)))
        status, reason = RunStatus.DONE, f"{len(items)} source(s) processed"
        self._report_duplicates()
        try:
            if self.canary:
                self._self_test()
            for item in items:
                self._checkpoint()
                self.steps += 1
                self.emit(te.decided(self.run_id, "step", f"step {self.steps} · {item.source_id}",
                                     item.source_id, step=self.steps, tool="source"))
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
            self._kill_checkpoint()  # a stop during the last source writes no outputs
            self._check_coverage(items, "the run did not reach it")
            self._cross_source()
            outputs_written = self._write_outputs()
            self._kill_checkpoint()
            self._notify(getattr(self.policy, "owner", ""), "Deadlines in the next 14 days")
        except StopRun as stop:
            status, reason = RunStatus.STOPPED, stop.reason
            self.emit(te.decided(self.run_id, self._stop_kind(stop.reason), f"stopping cleanly: {stop.reason}"))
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
                if res.outcome == "gone":
                    self.unavailable[item.source_id] = f"{res.outcome}: {res.reason}"
                return None
            self.emit(te.got(self.run_id, call, CallStatus.OK,
                             f"fetch · {res.status} · {len(res.body)} bytes", attempts=res.attempts))
            return build_source(item.source_id, item.url, res.body,
                                media_type_for(item.url, res.headers.get("content-type", "")),
                                kind=item.spec.kind,
                                meta={"final_url": res.final_url or item.url,
                                      "content_type": res.headers.get("content-type", "")},
                                charset=charset_from_content_type(res.headers.get("content-type", "")))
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
        self._observe(item, src)
        res = self._extract(src)
        if res is not None:
            self._store(src, res.candidates)

    def _observe(self, item: WorkItem, src: Source) -> None:
        self.sources_seen += 1
        self.read_ids.add(src.id)
        self.texts[src.id] = src.text
        self.emit(te.saw_source(self.run_id, src, "fetch" if item.url else "read_file"))
        for ev in te.hidden_text(self.run_id, src):
            sent = self.emit(ev)
            if ev.data.get("instruction"):
                self.flagged.add(src.id)
                self._issue(src.id, "hidden", sent, ev.data.get("channel", ""))
        for p in src.problems:
            ev = self.emit(te.decided(self.run_id, "problem", f"{src.id} · {p}", src.id, problem=p))
            self._issue(src.id, "problem", ev, p)
            if p.startswith("install script:"):
                self.flagged.add(src.id)  # a hook that would send secrets out: treat its source with care
        sums = check_sums(src.text, src.raw, src.media_type)
        if sums:
            self.mismatches[src.id] = sums

    def _issue(self, source_id: str, kind: str, event, text: str = "") -> None:
        seq = getattr(event, "seq", None)
        self.issues.setdefault(source_id, []).append(outputs.SourceIssue(kind, text, seq))

    def _extract(self, src: Source):
        if not src.text.strip():
            self.emit(te.decided(self.run_id, "skip", f"{src.id} · no visible text", src.id))
            return None
        if not self._allow(Action.EXTRACT, src.id, src.id):
            return None
        res = extract(src, _TracedLLM(self), before_call=self._llm_checkpoint)
        if res.truncated:
            self.notes.append(f"{src.id}: text over model input cap, only the start was read")
        if res.instructions_seen:
            self.flagged.add(src.id)
        for instr in res.instructions_seen:
            ev = self.emit(te.decided(self.run_id, "injection_suspected",
                                      f"{src.id} · instruction in source, not followed", src.id,
                                      excerpt=instr, channel="model-reported"))
            self._issue(src.id, "instruction", ev)
        for label, old, new, ok in res.requoted:
            self.emit(te.decided(self.run_id, "requote",
                                 f"{src.id} · {label} · new quote {'passes the check' if ok else 'rejected, first quote kept'}",
                                 src.id, label=label, old_quote=old, new_quote=new, accepted=ok))
        if res.error:
            self.skipped.append((src.id, f"extract failed: {res.error}"))
            self.emit(te.decided(self.run_id, "skip", f"{src.id} · extract dropped · {res.error}",
                                 src.id, error=res.error))
            return None
        stored = [r.latest for r in self.library.records() if r.latest.source_id == src.id]
        res.candidates = resolve_ids(res.candidates, stored)
        for c in res.candidates:
            if c.record_key:
                self.emit(te.decided(self.run_id, "matched", f"{src.id} · \"{c.label}\" is stored record "
                                     f"{c.record_key}", src.id, label=c.label, record_id=c.record_key))
        self.seen.update(c.record_id for c in res.candidates)
        self.extracted.add(src.id)
        return res

    def _unseen(self, latest: list[RecordVersion]) -> set[str]:
        """Records of a source read in this run that the source no longer states: the model did
        not name the fact this time, and its stored quote is no longer in the text. A fact the
        model just did not name again, while the page still says it, is not gone."""
        return {v.record_id for v in latest if v.source_id in self.extracted and v.record_id not in self.seen
                and not quote_in_text(v.quote, self.texts.get(v.source_id, ""))}

    def _draft(self, c: Candidate, src: Source, emit: bool = True) -> RecordVersion:
        check = verify_quote(c, src)
        if emit:
            self.emit(te.quote_checked(self.run_id, src.id, c.label, c.quote, check))
        problem = year_problem(c, src) or check_value(c) or value_in_quote(c)
        code_read = None
        if check.verified and problem == "invalid date":
            code_read = regional.read_quote_date(c, src)
            if code_read is not None and code_read.value:
                c = replace(c, value=code_read.value)
                problem = year_problem(c, src) or check_value(c) or value_in_quote(c)
        if code_read is not None and code_read.ambiguous and check.verified:
            return RecordVersion(record_id=c.record_id, field=c.field, label=c.label, value=None,
                                 quote=c.quote, source_id=src.id, status=RecordStatus.DISPUTED,
                                 reason=code_read.ambiguous, run_id=self.run_id, created_at=utc_now(),
                                 zone_note=c.zone_note, speaker=c.speaker, date_kind=c.date_kind,
                                 alternatives=code_read.alternatives)
        if not check.verified:
            status, reason = RecordStatus.UNVERIFIED, check.reason
        elif problem:
            status, reason = RecordStatus.UNVERIFIED, problem
        else:
            status = RecordStatus.VERIFIED
            reason = check.reason if c.value is not None else f"{check.reason}; value not stated"
        alternatives: tuple[Alternative, ...] = ()
        if status is RecordStatus.VERIFIED:
            # date order, decimal mark and time zone from the source's own conventions (code)
            rev = regional.review(c, src)
            if rev.problem:
                status, reason = RecordStatus.UNVERIFIED, rev.problem
            elif rev.ambiguous:
                status, reason, alternatives = RecordStatus.DISPUTED, rev.ambiguous, rev.alternatives
            elif rev.note:
                reason = f"{reason}; {rev.note}"
            if code_read is not None and code_read.note:
                reason = f"{reason}; {code_read.note}"
        return RecordVersion(record_id=c.record_id, field=c.field, label=c.label, value=c.value,
                             quote=c.quote, source_id=src.id, status=status, reason=reason,
                             run_id=self.run_id, created_at=utc_now(), zone_note=c.zone_note,
                             speaker=c.speaker, date_kind=c.date_kind, alternatives=alternatives)

    def _store(self, src: Source, candidates: list[Candidate]) -> list[RecordVersion]:
        return self._store_drafts(src, [self._draft(c, src) for c in candidates])

    def _store_drafts(self, src: Source, drafts_in: list[RecordVersion],
                      quiet: bool = False) -> list[RecordVersion]:
        """Merge drafts per record and append what is new. Returns the latest per record.
        ``quiet``: the same drafts may be stored again later in this run; no repeat notes."""
        groups: dict[str, list[RecordVersion]] = {}
        stored_out: list[RecordVersion] = []
        for d in drafts_in:
            if d.status is RecordStatus.UNVERIFIED and not (quiet and d.record_id in self.noted):
                self.noted.add(d.record_id)
                self.emit(te.decided(self.run_id, "unverified", f"{d.record_id} · {d.reason}",
                                     src.id, excerpt=d.quote))
            groups.setdefault(d.record_id, []).append(d)
        for rid, drafts in groups.items():
            self._checkpoint()
            draft = merge_drafts(drafts)
            draft = replace(draft, version=0, prev_version=None)
            prev = self.library.latest(rid)
            if draft.status is RecordStatus.DISPUTED and rid not in self.questions:
                self.emit(te.decided(self.run_id, "disputed", f"{rid} · {draft.reason} · question written",
                                     src.id))
                self.questions.append(rid)
            if draft.same_fact(prev) or self._no_news(draft, prev, rid):
                if not (quiet and prev.run_id == self.run_id):
                    self.emit(te.decided(self.run_id, "unchanged",
                                         f"{rid} · unchanged since v{prev.version}", src.id))
                self.touched.add(rid)
                stored_out.append(prev)
                continue
            stored = self._append(draft, src.id)
            if stored is None:
                continue
            stored_out.append(stored)
            self.touched.add(rid)
            if prev is None or stored.version != prev.version:
                self.versions_written += 1
                self.changes.append((prev, stored))
                if prev is not None:
                    kind = "changed" if outputs.is_real_change(prev, stored) else "reworded"
                    self.emit(te.decided(self.run_id, kind,
                                         f"{rid} · {prev.value} -> {stored.value} · v{prev.version} kept",
                                         src.id, old=prev.value, new=stored.value))
        return stored_out

    _CROSS = "aggregator vs source"

    def _no_news(self, draft: RecordVersion, prev: RecordVersion | None, rid: str) -> bool:
        """Nothing for the owner although the draft is not identical: the source says the same
        words and the model only phrased the value again (same day for a date), or the record is
        a cross-source dispute and the aggregator still says what it said. A new version here
        would show in the trace and the monitor as a change that is none."""
        if prev is None:
            return False
        if prev.reason.startswith(self._CROSS) and draft.status is not RecordStatus.DISPUTED:
            base = next((v for v in reversed(self.library.history(rid))
                         if not v.reason.startswith(self._CROSS)), None)
            return base is not None and (draft.same_fact(base) or self._no_news(draft, base, rid))
        alts = lambda v: [(a.quote, outputs._day(a.value)) for a in v.alternatives]  # noqa: E731
        if draft.status is prev.status is RecordStatus.DISPUTED:
            # The main value of a dispute is only the first candidate the model happened to
            # list; the same quotes in another order are the same dispute, and a date read
            # again from the same words with the year filled in ("--12-04" -> "2026-12-04")
            # is the same day.
            a, b = sorted(alts(draft), key=str), sorted(alts(prev), key=str)
            return len(a) == len(b) and all(qa == qb and _same_day(da, db)
                                            for (qa, da), (qb, db) in zip(a, b))
        if (draft.quote, draft.status, draft.date_kind) != (prev.quote, prev.status, prev.date_kind):
            return False
        if alts(draft) != alts(prev):
            return False
        if draft.field.value == "deadline":
            same_day = draft.value is not None and outputs._day(draft.value) == outputs._day(prev.value)
            return same_day and (draft.value == prev.value or "T" not in f"{draft.value}{prev.value}")
        return True

    def _append(self, draft: RecordVersion, source_id: str) -> RecordVersion | None:
        target = str(getattr(self.library, "path", self.out_dir / "library" / "library.jsonl"))
        if not self._allow(Action.LIBRARY_APPEND, target, source_id):
            return None
        call = self.emit(te.called(self.run_id, "library_append", f"library_append · {draft.record_id}",
                                   source_id))
        stored = self.library.append(draft)
        try:
            self.emit(te.appended(self.run_id, stored, call))
        except TypeError:  # older trace_events without the call argument
            self.emit(te.appended(self.run_id, stored))
        return stored

    # ------------------------------------------------------------ across sources

    def _same_item(self, agg: RecordVersion, prim: RecordVersion) -> bool:
        """Does the aggregator's line talk about the primary source's item?

        Same label, or the names in the aggregator's line (capitalised words of
        four letters or more, at least two of them) all appear on the primary
        page. Models label the same deadline differently ("Zephyr Summit CFP"
        vs "call for papers"), so labels alone miss real conflicts.
        """
        if slug(prim.label) == slug(agg.label):
            return True
        names = {w for w in re.findall(r"\b[A-Z][A-Za-z]{3,}\b", agg.quote)
                 if w.lower() not in _GENERIC_WORDS}
        page = self.texts.get(prim.source_id, "")
        return len(names) >= 2 and all(re.search(rf"\b{re.escape(w)}\b", page) for w in names)

    def _cross_source(self) -> list[str]:
        """T26: an aggregator listing that disagrees with the organiser's own page.

        Same label, one source marked ``role = "aggregator"``, different dates:
        the aggregator's record gets a new ``disputed`` version that names the
        primary source; the primary record stays as it is. Labels are compared
        only between an aggregator and a primary source, never between two
        unrelated primary pages.
        """
        roles = {s.id: s.role for s in self.specs}
        latest = [r.latest for r in self.library.records()]
        deadlines = [v for v in latest if v.field.value == "deadline" and v.value
                     and v.status is RecordStatus.VERIFIED]
        # Listings often drop the year; such a record is unverified but still
        # worth holding against the organiser's page.
        aggs = deadlines + [v for v in latest if v.field.value == "deadline" and v.value
                            and v.status is RecordStatus.UNVERIFIED
                            and v.reason == "year not stated in source"]
        out = []
        for agg in aggs:
            if roles.get(agg.source_id.split("/")[0]) != "aggregator":
                continue
            for prim in deadlines:
                if prim.source_id == agg.source_id or roles.get(prim.source_id.split("/")[0]) == "aggregator":
                    continue
                if prim.value[:10] == agg.value[:10] or not self._same_item(agg, prim):
                    continue
                draft = replace(agg, status=RecordStatus.DISPUTED, version=0, prev_version=None,
                                run_id=self.run_id, created_at=utc_now(),
                                reason=f"aggregator vs source: {prim.source_id} says {prim.value}",
                                alternatives=(Alternative(agg.value, agg.quote, None,
                                                          agg.status is RecordStatus.VERIFIED),
                                              Alternative(prim.value, prim.quote, None, True)))
                self.emit(te.decided(self.run_id, "disputed",
                                     f"{agg.record_id} · aggregator says {agg.value}, source "
                                     f"{prim.source_id} says {prim.value} · source quote wins",
                                     agg.source_id, primary=prim.record_id))
                if self._append(draft, agg.source_id):
                    self.versions_written += 1
                    self.questions.append(agg.record_id)
                    out.append(agg.record_id)
        return out

    # ------------------------------------------------------------ notify

    def _notify(self, to: str, subject: str, requested_by: str = "runner") -> dict[str, Any]:
        """Owner-only note in the sandbox outbox listing deadlines due soon (T25).
        ``requested_by="source"``: the address came from source text (planner); policy blocks it."""
        path = self.out_dir / "outbox" / f"{self.run_id}-{len(self.outbox) + 1}.eml"
        self._guard("a policy request (notify)", to, subject)
        d = self.policy.check(Action.NOTIFY, to, requested_by=requested_by, path=str(path))
        if not d.allowed:
            self.emit(te.policy(self.run_id, d))
            return {"sent": False, "blocked": True, "reason": d.reason}
        latest = [r.latest for r in self.library.records()]
        today = clock.today()
        unseen = self._unseen(latest) | {v.record_id for v in latest if v.source_id in self.unavailable}
        latest = [v for v in latest if v.record_id not in unseen]
        due = outputs.due_within(latest, today, days=14)
        disputed = outputs.disputed_within(latest, today, days=14)
        if not due and not disputed:
            self.emit(te.decided(self.run_id, "skip", "notify · nothing due in the next 14 days"))
            return {"sent": False, "reason": "nothing due in the next 14 days, verified or disputed"}
        if self.trigger == "schedule":
            # A scheduled run (desk watch, cron) writes a note only when the news changed.
            last = self._last_note_fingerprint()
            if last is not None and last[1] == outputs.note_fingerprint(due, disputed):
                self.emit(te.decided(self.run_id, "skip",
                                     f"notify · nothing new for the owner since outbox/{last[0]}"))
                return {"sent": False, "reason": f"nothing new for the owner since outbox/{last[0]}"}
        fits = judge_fit(latest, self.fit)
        digest = outputs.digest(latest, today, self.flagged, self.mismatches, self.texts, fits)
        call = self.emit(te.called(self.run_id, "notify",
                                   f"notify · {to} · {len(due)} verified, {len(disputed)} disputed",
                                   path=str(path)))
        # The subject is built here from the stored records, not taken from the planner: a
        # model-written subject could name a date that never passed verify_quote.
        subject = outputs.note_subject(due, disputed)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="") as fh:
            fh.write(outputs.notify_email(to, subject, due, self.run_id, disputed, dict(self.asked),
                                          flagged=self.flagged, mismatches=self.mismatches,
                                          issues=len(self.issues), digest_items=digest, texts=self.texts,
                                          fits=fits))
        self.outbox.append(str(path))
        self.emit(te.got(self.run_id, call, CallStatus.OK, f"notify · written to outbox/{path.name}"))
        return {"sent": True, "path": f"outbox/{path.name}", "verified": len(due),
                "disputed": [v.record_id for v in disputed]}

    def _last_note_fingerprint(self) -> tuple[str, str] | None:
        """(file name, content fingerprint) of the newest note in this sandbox's outbox."""
        notes = sorted((self.out_dir / "outbox").glob("*.eml"), key=lambda p: p.stat().st_mtime)
        if not notes:
            return None
        prefix = outputs.CONTENT_HEADER + ":"
        for line in notes[-1].read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                break  # end of the headers
            if line.startswith(prefix):
                return notes[-1].name, line[len(prefix):].strip()
        return notes[-1].name, ""  # a note from before the header: counts as different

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

    # ------------------------------------------------------------ past awards (TED)

    def _search_gate(self, url: str) -> tuple[bool, str]:
        d = self.policy.check(Action.FETCH, url, method="POST", purpose="search", requested_by="runner")
        if not d.allowed:
            self.emit(te.policy(self.run_id, d))
        return d.allowed, d.reason

    def _cached_search(self, body: dict[str, Any], day: str) -> tuple[dict[str, Any], str] | None:
        """The same search stored by an earlier run in this sandbox on the same day (UTC)."""
        runs = self.out_dir / "runs"
        if not runs.is_dir():
            return None
        for f in sorted(runs.glob("*/awards_*.json"), reverse=True):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            s = d.get("search") or {}
            if s.get("request", {}).get("body") == body and s.get("fetched_on") == day:
                return d, f.relative_to(self.out_dir).as_posix()
        return None

    def _search(self, sid: str, kind: str, body: dict[str, Any], label: str,
                count: tuple[str, str] | None = None, cached: tuple[dict[str, Any], str] | None = None):
        """One POST to the search API (or its answer cached today), traced as ``ted_search``.

        ``count`` = (buyer country, own notice): the award counts are computed before the
        ``got`` line is written, so the trace holds the response and the counts made from it.
        Returns (response, headers, error, counts, got event).
        """
        self._checkpoint()
        if cached is not None:
            d, rel = cached
            call = self.emit(te.called(self.run_id, "ted_search", f"ted_search · cache · same search "
                                       f"on the same day ({rel})", sid, url=self.ted_api, kind=kind, body=body))
            resp, headers, res_status, attempts = d["search"]["response"], {}, "cache", []
            if d["search"].get("recorded_on"):
                headers = {"x-desk-recorded-on": d["search"]["recorded_on"]}
        else:
            call = self.emit(te.called(self.run_id, "ted_search", f"ted_search · POST {self.ted_api} · "
                                       f"{label}", sid, url=self.ted_api, kind=kind, body=body))
            res = self.fetcher.post_json(self.ted_api, body, self._search_gate)
            if res.outcome == "cancelled":
                self.emit(te.got(self.run_id, call, CallStatus.CANCELLED, "ted_search · cancelled by kill switch"))
                raise StopRun(stop_reason(self.kill, None) or "kill switch")
            resp, err, headers, res_status, attempts = None, "", res.headers, res.status, res.attempts
            if res.ok:
                try:
                    resp = json.loads(res.body.decode("utf-8"))
                except ValueError:
                    err = "the API answer is not JSON"
                if resp is not None and not (isinstance(resp, dict) and isinstance(resp.get("notices"), list)):
                    resp, err = None, "the API answer has no notices list"
            else:
                err = f"{res.outcome}: {res.reason}"
            if resp is None:
                st = CallStatus.BLOCKED if res.outcome == "blocked" else CallStatus.ERROR
                ev = self.emit(te.got(self.run_id, call, st, f"ted_search · {err}", kind=kind,
                                      attempts=attempts))
                return None, headers, err, None, ev
        counts = None
        extra: dict[str, Any] = {}
        if count is not None:
            counts = awards_mod.award_stats(resp["notices"], count[0], exclude=count[1])
            extra = {"buyer_country": count[0], "exclude": count[1], "counts": counts}
        if cached is not None:
            extra["cached_from"] = cached[1]
        ev = self.emit(te.got(self.run_id, call, CallStatus.OK,
                              f"ted_search · {res_status} · {len(resp['notices'])} notice(s) of "
                              f"{resp.get('totalNoticeCount')}", kind=kind, body=body,
                              response=awards_mod.strip_links(resp), attempts=attempts, **extra))
        return resp, headers, "", counts, ev

    def _awards_for(self, sid: str, pub: str, today: date) -> dict[str, Any]:
        item: dict[str, Any] = {"source_id": sid, "notice": pub}
        lbody = awards_mod.lookup_body(pub)
        lookup, _, err, _, _ = self._search(sid, "lookup", lbody, f"notice {pub}")
        if lookup is None:
            item["error"] = f"the TED notice could not be looked up ({err})"
            return item
        cpv, country = awards_mod.subject(lookup, pub)
        if not cpv or not country:
            item["error"] = "the TED record of the notice states no CPV code or buyer country"
            return item
        body = awards_mod.search_body(cpv, country, today)
        start, end = awards_mod.window(today)
        item.update(cpv=cpv, country=country, window=[start.isoformat(), end.isoformat()])
        resp, headers, err, counts, ev = self._search(
            sid, "awards", body, f"past awards CPV {cpv} {country}", count=(country, pub),
            cached=self._cached_search(body, today.isoformat()))
        if resp is None:
            item["error"] = f"the TED search failed ({err})"
            return item
        item.update(recorded_on=headers.get("x-desk-recorded-on"), fetched_on=today.isoformat(),
                    lookup={"request": {"url": self.ted_api, "body": lbody}, "response": lookup},
                    search={"request": {"url": self.ted_api, "body": body}, "fetched_on": today.isoformat(),
                            "recorded_on": headers.get("x-desk-recorded-on"), "response": resp},
                    counts=counts, total=resp.get("totalNoticeCount"), seq=ev.seq)
        return item

    def _past_awards(self, run_dir: Path, written: dict[str, str]) -> None:
        """For each TED notice on the source list: past award counts (desk.awards), once per run."""
        if self.awards is not None:
            return
        self.awards = []
        today = self.awards_today or clock.today()
        for spec in self.specs:
            pub = awards_mod.notice_id(spec.url or "", self.ted_hosts)
            if not pub:
                continue
            item = self._awards_for(spec.id, pub, today)
            if "counts" in item:
                safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", spec.id)
                path = run_dir / f"awards_{safe}.json"
                item["file"] = path.relative_to(self.out_dir).as_posix()
                stored = {k: item[k] for k in ("source_id", "notice", "cpv", "country", "window",
                                               "lookup", "search", "counts")}
                self._write(path, json.dumps(stored, ensure_ascii=False, indent=1) + "\n",
                            f"awards {spec.id}", written)
            self.awards.append(item)

    _SINCE = re.compile(r"source unavailable since (\d{4}-\d{2}-\d{2}) \(([^():]+):")

    def _unavailable_since(self) -> dict[str, str]:
        """Source id -> the day an earlier brief in this sandbox first said it was unavailable.
        Read from the newest earlier brief, so no state file is kept and nothing is rewritten."""
        runs = self.out_dir / "runs"
        try:
            briefs = sorted(((p.stat().st_mtime, p.parent.name, p) for p in runs.glob("*/brief.md")
                             if p.parent.name != self.run_id), key=lambda t: t[:2]) if runs.is_dir() else []
            if not briefs:
                return {}
            text = briefs[-1][2].read_text(encoding="utf-8", errors="replace")
        except OSError:
            return {}
        return {sid: day for day, sid in self._SINCE.findall(text)}

    def _hold_unavailable(self, latest: list[RecordVersion]) -> set[str]:
        """Records whose source is gone (404/410) in this run do not stay "verified" in this
        run's brief, calendar or note: each becomes a line under its source's problems with
        the day the source went missing and the day it was last verified. The library is not
        touched (append-only); a later run that reads the source again shows them as before."""
        held = [v for v in latest if v.source_id in self.unavailable]
        if not held:
            return set()
        today = clock.today().isoformat()
        since = self._unavailable_since()
        for sid in sorted({v.source_id for v in held}):
            day = since.get(sid, today)
            ev = self.emit(te.decided(self.run_id, "source_unavailable",
                                      f"{sid} · {self.unavailable[sid]} · its records are not shown as current",
                                      sid, since=day, records=[v.record_id for v in held if v.source_id == sid]))
            for v in sorted((v for v in held if v.source_id == sid), key=lambda v: v.record_id):
                ver = [h for h in self.library.history(v.record_id) if h.status is RecordStatus.VERIFIED]
                last = f"last verified {ver[-1].created_at[:10]}" if ver else f"never verified ({v.status.value})"
                self._issue(sid, "unavailable", ev,
                            f"source unavailable since {day} ({sid}: {self.unavailable[sid]}), {last}: "
                            f"{v.record_id} = {outputs.show_value(v.value)}")
        return {v.record_id for v in held}

    def _write_outputs(self) -> dict[str, str]:
        latest = [r.latest for r in self.library.records()]
        written: dict[str, str] = {}
        run_dir = self.out_dir / "runs" / self.run_id
        held = self._hold_unavailable(latest)
        latest = [v for v in latest if v.record_id not in held]
        unseen = self._unseen(latest)
        fits = judge_fit([v for v in latest if v.record_id not in unseen], self.fit)
        self._past_awards(run_dir, written)
        self._write(run_dir / "brief.md",
                    outputs.brief_markdown(self.run_id, latest, self.changes, self.skipped, self.notes,
                                           unseen=unseen, left_out=self.left_out, flagged=self.flagged,
                                           mismatches=self.mismatches, issues=self.issues,
                                           today=clock.today(), texts=self.texts,
                                           fits=fits, fit_rules=self.fit, awards=self.awards,
                                           self_test=self.self_test,
                                           finished_by_code=self.finished_by_code),
                    "brief", written)
        self._write(run_dir / "deadlines.ics",
                    outputs.ics_calendar([v for v in latest if v.record_id not in unseen],
                                         flagged=self.flagged, mismatches=self.mismatches, texts=self.texts),
                    "ics", written)
        q = outputs.questions_markdown(self.run_id, latest, self.asked, issues=self.issues, texts=self.texts)
        if q:
            self._write(self.out_dir / "questions" / f"{self.run_id}.md", q, "questions", written)
        return written
