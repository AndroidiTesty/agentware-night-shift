# Contracts: who calls whom

All shared types live in `src/desk/contracts.py` (plain frozen dataclasses, no I/O).
Every type has `to_dict()` / `from_dict()`; trace and library files are made of those dicts.

## Data flow of one run

```
SourceSpec list (human config)
  -> runner (A)          checks KillSwitch + Limits (B) before every step
  -> Policy.check(FETCH | READ_FILE, target)   (B)   blocked -> TraceEvent(decided, blocked)
  -> fetch / read_file (A) -> Source (raw + visible text + hidden spans + problems)
  -> LLMClient.complete(LLMRequest purpose="extract")  (A real client, C mock)
  -> list[Candidate]   (schema-checked; one repair attempt, then dropped with error)
  -> verify_quote(Candidate, Source) -> QuoteCheck    (A, deterministic, no LLM)
  -> RecordVersion draft (version=0) -> Library.append (B) -> stored RecordVersion
  -> brief.md, deadlines.ics, questions/<run>.md (A)  each via Policy.check(WRITE_OUTPUT)
  -> RunResult(done | stopped | error)
Every step above emits TraceEvent(s) to TraceSink.emit (C).
```

## Interfaces (Protocols in contracts.py)

| Protocol | Implemented by | Called by | Notes |
|---|---|---|---|
| `LLMClient.complete(LLMRequest) -> LLMResponse` | A: `desk.llm.AnthropicClient`; C: mock / recorded client | runner (A) | mock keys answers on `purpose`, `source_id`, `attempt`; set `recorded=True` |
| `TraceSink.emit(TraceEvent) -> TraceEvent` | C | everyone | sink assigns `seq`, writes JSONL line at once |
| `Policy.check(Action, target, **ctx) -> PolicyDecision` | B | runner (A) before every action | default deny; the five `IRREVERSIBLE_ACTIONS` always blocked |
| `Library.append / latest / history / records` | B | runner (A), brief/ics (A), replay (C) | append-only; runner skips append when `draft.same_fact(latest)` |
| `KillSwitch.is_set()` | B | runner (A), fetch loop (A) between chunks | set -> RunResult `stopped`, in-flight call traced `cancelled` |
| `Limits.charge(...)`, `Limits.exceeded()` | B | runner (A) after each step / LLM call | returns stop reason string -> RunResult `stopped` |

## Trace event types

`run_start`, `saw` (source loaded), `decided` (policy decision, injection suspected,
dispute, skip), `called` (tool or LLM call started), `got` (call finished, with
`status` ok / error / blocked / cancelled / skipped), `cost` (tokens and USD of a call),
`run_end` (carries the `RunResult` dict in `data`).

## Record identity

`record_id = "<source_id>:<field>:<slug(label)>"`. Several candidates with the same
`record_id` and different values in one run become one version with status `disputed`
and all candidates in `alternatives`, plus a question in `questions/<run_id>.md`.
