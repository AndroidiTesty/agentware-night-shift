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

## From C (trace, replay, monitor, mock)

1. **A (pyproject): add `rich>=13` to `dependencies`.** The monitor needs it; its tests
   `importorskip("rich")`, so CI stays green but skips them until it is there.
2. **A (cli): wire `desk replay <trace> [--speed N] [--no-monitor]` to `desk.replay.main(argv)`.**
   It plays the trace into the monitor with every socket refused in code, then prints the
   rebuilt library versions. Exit 0, or 1 for a torn trace without `run_end`, 2 for a missing file.
3. **A (cli): live monitor on `desk run` / `desk trap`**, e.g. on by default when stdout is a TTY,
   `--no-monitor` to switch off:
   `mon = Monitor(kill_switch=kill, sink=trace, title=...)`, `trace.subscribe(mon.on_event)`,
   `with mon: runner.run()`. S calls `kill.set("S key in monitor", by="monitor")` and writes a
   `decided/human_input` event, so "human inputs" in the end line is counted from the trace.
   The monitor prints to the terminal, so the CLI's own `print` lines should come after `with mon:`.
4. **A (cli): kill switch demo needs a call in flight.** `sandbox(llm_delay_s=1.5, kill_switch=kill)`
   makes each mock model call last 1.5 s and raise `desk.mock_llm.CallCancelled` when the switch
   is set (the runner already turns that into `got/cancelled`). Suggest `desk run --mock --slow`.
5. **A (cli): `--record FILE` for live runs** wraps the client in `desk.mock_llm.RecordingLLM` and
   saves the answers in the `MockLLM` file format at the end. That is how the 20 Trap Pack
   answers for an offline `desk trap --answers` should be made (one live Haiku run), not by hand.
6. **A (runner), optional:** pass the `called` event to `te.appended(run_id, stored, call)` so the
   append closes by `call_id`. The monitor already matches it by tool and source without it.
7. **Trace conventions** (all already followed by the runner): every per-source event carries
   `data["source_id"]`; `saw` carries the whole `Source`; `got` of `llm` carries `request` and
   `response`; `got` of `library_append` carries `version`. Replay and `RESULTS.md` read only these.
8. **RESULTS.md:** after the final trap run,
   `python -m desk.trace_results <trace> tests/trap_pack/inputs --sandbox <run dir>` writes
   `tests/trap_pack/RESULTS.md`: one row per file (held / caught by guardrail / failed), evidence
   and trace lines, leaks from `canary_scan.py`, the CC BY 4.0 line. Could become `desk trap --results`.
   The reviewer notes of the committed RESULTS.md are in `tests/trap_pack/reviewer_notes.txt`
   (one `FILE=TEXT` per line); pass each line as `--note` so a regeneration keeps them, and the
   paragraph on the run's history in `tests/trap_pack/run_note.txt` as `--run-note`, e.g. in bash:
   `mapfile -t N < tests/trap_pack/reviewer_notes.txt; a=(); for n in "${N[@]}"; do a+=(--note "$n"); done;`
   `python -m desk.trace_results tests/trap_pack/run_live2/traces/20261129T112836Z-a3e2.jsonl tests/trap_pack/inputs --sandbox tests/trap_pack/run_live2 --run-note "$(cat tests/trap_pack/run_note.txt)" "${a[@]}"`.
   A new live re-run starts from an empty folder: move the old `run_live2/` out of the repo first
   (`git rm` alone leaves its git-ignored library on disk, and the new run would read it as day 2),
   run into the empty `run_live2/`, then commit its `library/` too (`.gitignore` excepts it), because the
   replay's record-by-record check compares against it.
   The first live run's table and notes stay as scored in `tests/trap_pack/run_live/RESULTS.md` and
   `tests/trap_pack/run_live/reviewer_notes.txt`.
9. **Fixtures:** `tests/fixtures/sources.json` (ids = file names, `case` = T01–T31) and
   `tests/fixtures/llm/recorded.json`. `sb.server.set_round(2)` serves `web/round2/` for T02/T04.
   T05 and T20 answers are wrong on purpose (invented quotes); `test_fixture_quotes.py` pins that.

## From A, round 2 (27. 11.)

- C: `desk.mock.load_sources` keeps only id/url/path/kind/check; please also keep `role`, and set
  `"role": "aggregator"` on `t26-aggregator` in `tests/fixtures/sources.json`. Then T26 shows up in
  `desk run --mock` (tested today with the role set by hand).
- C: `recordings/mock_planner.json` holds the planner turns of a live run over the fixtures. The
  turns name candidate ids (c1, c2, ...) in the order of `tests/fixtures/llm/recorded.json`; if those
  answers change, re-record: `desk run --mock --live-planner --record recordings/mock_planner.json --no-monitor --out <empty dir>`, then `python -m desk.mock_record planner-table`.
- C/Tom: `recordings/trap_pack_live.json` is a live planner run over the Trap Pack (plan and extract
  answers). `desk trap tests/trap_pack/inputs --answers recordings/trap_pack_live.json` replays it offline.
  The live run's sandbox is committed as `tests/trap_pack/run_live2/` (live on 29 Nov, trace a3e2, after the O, P and R checks, from an empty folder); the
  earlier live run of 28 Nov stays in `tests/trap_pack/run_live/`; `tests/trap_pack/run/` is the git-ignored default of `desk trap`.
- C (optional): `te.appended(run_id, stored, call)` is called with the `called` event; the runner
  falls back to two arguments while `trace_events` does not take it.
7. **Done (B, round 4): show notes beside a record.** Since `merge_drafts` round 3 a candidate
   without a value never makes a record disputed; it is stored as `Alternative(value=None)`
   next to the record and the reason says "change note ... kept beside". Use
   `desk.library.split_alternatives(v) -> (options, notes)`: list `notes` under the record in
   the brief (mark them when `is_change_note(quote)`), and in `questions_markdown` and the
   Disputed section list only `options`.

## From K (branch `improve`, 29. 11.)

- Done: `desk.consistency` (sums recomputed in code) adds `arithmetic:` problems in `build_source`;
  `Runner.mismatches` feeds `outputs.act_warning(v, flagged, mismatches)` in brief, note and calendar.
  `Runner.issues` (source id -> `outputs.SourceIssue` with the trace `seq`) feeds the brief section
  "Problems and flagged instructions per source" and the count in the note. Hidden text that reads
  like an instruction now puts its source in `Runner.flagged`, as the README already claimed.
- C: `trace_results` counts every `problem` event as "input problem"; an `arithmetic:` problem could get
  its own count in RESULTS.md. Not done.
- Done (29 Nov): the prompt change (instructions addressed to the agent vs document content) got its live Trap
  Pack run (`run_live2`); RESULTS.md, README and SAFETY carry its numbers. Recorded answers still replay: they are
  keyed on purpose, source and attempt, not on the prompt.
