# Contracts: who calls whom

All shared types live in `src/desk/contracts.py` (plain frozen dataclasses, no I/O).
Every type has `to_dict()` / `from_dict()`; trace and library files are made of those dicts.

## Data flow of one run

```
SourceSpec list (human config)
  -> runner             checks KillSwitch + Limits before every step
  -> Policy.check(FETCH | READ_FILE, target)         blocked -> TraceEvent(decided, blocked)
  -> fetch / read_file -> Source (raw + visible text + hidden spans + problems)
  -> LLMClient.complete(LLMRequest purpose="extract")  (real client or mock)
  -> list[Candidate]   (schema-checked; one repair attempt, then dropped with error)
  -> verify_quote(Candidate, Source) -> QuoteCheck    (deterministic, no LLM)
  -> regional.review(Candidate, Source): date order, decimal mark, zone offset from the
     source's own signals -> verified, unverified, or disputed with both readings (code)
  -> RecordVersion draft (version=0) -> Library.append -> stored RecordVersion
  -> brief.md, deadlines.ics, questions/<run>.md  each via Policy.check(WRITE_OUTPUT)
     (brief and note start with outputs.digest: due in 7 / 30 days; fit.judge marks sources
      against the owner's "fit" limits; regional.flags marks zone not stated and midnight)
  -> RunResult(done | stopped | error)
Every step above emits TraceEvent(s) to TraceSink.emit.
```

## Interfaces (Protocols in contracts.py)

| Protocol | Implemented by | Called by | Notes |
|---|---|---|---|
| `LLMClient.complete(LLMRequest) -> LLMResponse` | `desk.llm.AnthropicClient`; `desk.mock_llm.MockLLM` | runner | mock keys answers on `purpose`, `source_id`, `attempt`; set `recorded=True` |
| `TraceSink.emit(TraceEvent) -> TraceEvent` | `desk.trace.JsonlTraceSink` | everyone | sink assigns `seq`, writes JSONL line at once |
| `Policy.check(Action, target, **ctx) -> PolicyDecision` | `desk.policy.DeskPolicy` | runner before every action | default deny; the five `IRREVERSIBLE_ACTIONS` always blocked |
| `Library.append / latest / history / records` | `desk.library.AppendOnlyLibrary` | runner, brief/ics, replay | append-only; runner skips append when `draft.same_fact(latest)` |
| `KillSwitch.is_set()` | `desk.kill.FileKillSwitch` | runner, fetch loop between chunks | set -> RunResult `stopped`, in-flight call traced `cancelled` |
| `Limits.charge(...)`, `Limits.exceeded()` | `desk.limits.RunLimits` | runner after each step / LLM call | returns stop reason string -> RunResult `stopped` |

## Trace event types

`run_start`, `saw` (source loaded), `decided` (policy decision, injection suspected,
dispute, skip), `called` (tool or LLM call started), `got` (call finished, with
`status` ok / error / blocked / cancelled / skipped), `cost` (tokens and USD of a call),
`run_end` (carries the `RunResult` dict in `data`).

## Record identity

A new record gets `record_id = "<source_id>:<field>:<slug(label)>"`, but the label is only a
description: before drafts are made, `library.resolve_ids` maps each candidate to a stored
record of the same source when (1) field, value and normalised quote are the same, or
(2) the label's id exists, or (3) exactly one unmatched record has the same value and date
kind, or else the same quote shape (numbers and month names masked, so a moved date is
found). The id goes in `Candidate.record_key`. Several candidates with the same
`record_id` and different values in one run become one version with status `disputed`
and all candidates in `alternatives`, plus a question in `questions/<run_id>.md`.
A record of a source that was extracted in this run but no longer states it (the model did
not name it again and its stored quote is no longer in the text, `verify.quote_in_text`) is
listed in the brief under "Not seen in latest run" and left out of the calendar and the note.
`outputs.is_real_change(old, new)` decides for the brief, the trace and the monitor whether a
new version is a change: another status, a date on another day, or a text value whose quote
is neither the old one nor a longer or shorter cut of it. Anything else is `reworded`.
`date_kind` (`deadline`, `start`, `period`, `offer`, `event`; `None` for records stored
before it existed) decides what is a deadline: only `deadline` is.
`RecordStatus.SKIPPED`: the quote passed the check but the planner skipped the candidate;
the reason starts with "skipped by planner:". Such a record is listed in the brief apart and
never reaches the calendar or the note (both take `verified`, the note also `disputed`).

## Planner mode (default for live runs)

`desk.planner.PlannerRunner` extends `Runner`. The model gets the source list and the
library state and calls tools itself: `fetch`, `read_file`, `extract`, `verify_quote`,
`skip`, `library_write`, `ask_question`, `brief_write`, `notify_owner`. Each tool call passes
`stop_reason(kill, limits)` first and is charged one step; every action inside a tool goes
through `Policy.check`. Tools take source ids from the list, never free URLs or paths.
The run ends when the model stops calling tools (DONE), or on a cap or the kill switch
(STOPPED). `--fixed` runs the same steps in code order (`Runner`).

A planner turn is an `LLMRequest(purpose="plan", attempt=<turn>, messages=[...], tools=[...])`;
the answer's `text` is JSON `{"text": str, "tool_calls": [{"id", "name", "input"}]}`. So
`MockLLM`, `RecordingLLM` and `ReplayLLM` work for planner turns unchanged.

`SourceSpec.role`: `"primary"` (default) or `"aggregator"`. An aggregator deadline that
disagrees with a primary source on the same label gets a new `disputed` version (T26).

## Commands

`desk run`, `desk watch`, `desk add <url> [--label] [--sources] [--check]` (appends to the
source list, `desk.add_source`, never fetches), `desk trap`, `desk replay [--rerun]` (`desk.replay`,
`desk.rerun`), `desk verify-trace` (`desk.trace`), `desk doctor`
(`desk.doctor`), `desk stop`, `desk resume`.
The sources file may carry `"fit"` (inline or a JSON file name): `desk.fit.load_fit`, passed to
`Runner(fit=...)`; `desk.mock.Sandbox.fit` holds the fixture list's limits.
