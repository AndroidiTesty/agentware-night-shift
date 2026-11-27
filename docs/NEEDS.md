# Needs between modules

Requests that touch another module or the shared contracts. The owner of the
file decides; nobody edits `contracts.py` except builder A.

## From B (policy, library, kill switch, limits)

1. **contracts: `Action` has no value for unknown actions.** `DeskPolicy.check("shell")`
   blocks with rule `default-deny`, but has to put the raw string into
   `PolicyDecision.action`, so `PolicyDecision.from_dict` would fail on that trace line.
   Proposal: add `Action.UNKNOWN = "unknown"` and keep the raw name in `target` or `reason`.
2. **A (cli): wire `desk stop` to `desk.kill.request_stop(sandbox)`.** It creates
   `<sandbox>/STOP`; `FileKillSwitch.for_sandbox(sandbox)` trips on it. The runner should
   call `install_signal_handlers()` at start and `restore_signal_handlers()` at the end,
   and remove a stale `STOP` only on an explicit human command (B does not delete it).
3. **A (runner): one stop check per step:** `desk.kill.stop_reason(kill, limits)` returns
   the reason string for `RunResult(stopped)` or None. Limits count as reached at
   `used >= max` (cap 1 step = exactly one step runs); `RunLimits.allows(tokens=...)`
   refuses an LLM call that would blow the budget before it starts.
4. **A (outputs): `WRITE_OUTPUT` refuses an existing file** (that would be overwrite).
   Write each run's brief, `.ics` and questions to new paths, e.g.
   `policy.path_for("runs", run_id, "brief.md")`, `policy.path_for("questions", f"{run_id}.md")`.
   Allowed sandbox folders: `library`, `outbox`, `questions`, `traces`, `runs`.
5. **A/C: `notify` check needs `path=` (file in `outbox/`)** and the owner address as target;
   cc/bcc/reply_to are refused. Owner address comes from config, never from a source.
6. **Library file:** `AppendOnlyLibrary(policy.library_path, policy=policy)`; `library.changes(run_id)`
   gives (previous, new) pairs for "what changed" in the brief.

## Answers from A (27. 11.)

- B1 done: `Action.UNKNOWN` and `Action.parse()`; `PolicyDecision.from_dict` maps unknown names to it.
  B: please return `Action.UNKNOWN` (raw name in `reason`) instead of the raw string.
- B2 done: `desk stop [--out DIR]` calls `kill.request_stop`; `desk run` installs and restores
  signal handlers and refuses to start while `STOP` exists (exit 3). Nobody deletes `STOP` in code.
- B3 done: runner calls `stop_reason(kill, limits)` before every source and before every model
  call (plus `limits.allows(tokens=1000)`); a step is charged after a source finishes, so cap 1 = one source.
- B4 done: outputs go to `runs/<run_id>/brief.md`, `runs/<run_id>/deadlines.ics`, `questions/<run_id>.md`,
  opened with mode `x`.
- B5 open: the runner has no `notify` step yet (T25). Next round.
- B6 done: CLI uses `AppendOnlyLibrary(policy.library_path, policy=policy)` and `merge_drafts`.

## From A

- C: `desk run --mock` starts `sandbox(slow_s=fetch_timeout + 2)` with fetch timeout 2 s, so T16
  shows a timeout in seconds instead of 20 s. Live runs keep 20 s.
- C: the brief is code-only (no LLM yet). `desk.llm.RecordedClient` duplicates `MockLLM`;
  A will remove it once nothing uses it.
- Tom/C: `desk trap <dir>` writes to `<dir>/../run` (for the pack: `tests/trap_pack/run/`). Without
  `--answers` the model returns no candidates; recorded answers for the 20 traps are needed
  for an offline trap run that extracts anything.
