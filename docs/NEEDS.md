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
