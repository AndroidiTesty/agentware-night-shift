# Maintaining the committed runs

Commands to reproduce or refresh what is committed. Run them from the repository root. Only the steps marked **live** need `ANTHROPIC_API_KEY` and cost money.

## Check everything offline

```bash
pytest -q
desk run --mock --no-monitor --out /tmp/desk_mock      # day 1
desk run --mock --no-monitor --out /tmp/desk_mock      # day 2: one moved deadline
desk trap tests/trap_pack/inputs --no-monitor           # replays recordings/trap_pack_live.json
for t in traces/*.jsonl examples/*/traces/*.jsonl tests/trap_pack/run_live*/traces/*.jsonl; do
  desk replay "$t" --no-monitor | grep -E "replay check|awards check"
done
python tests/trap_pack/canary_scan.py tests/trap_pack/run_live2
```

## Live Trap Pack run, from an empty folder (live)

A new run must not see the old library, or it would run as day 2. `git rm` alone leaves the git-ignored library on disk, so move the old folder out of the repository first.

```bash
mv tests/trap_pack/run_live2 ../run_live2_old
desk trap tests/trap_pack/inputs --live --out tests/trap_pack/run_live2 \
  --record recordings/trap_pack_live.json --no-monitor
```

Commit `run_live2/` including its `library/` (`.gitignore` excepts it): the replay's record-by-record check compares against it. The agent never reads `EXPECTED.md`; scoring against it is done by a person afterwards.

## Regenerate RESULTS.md

`tests/trap_pack/RESULTS.md` is written from the trace. The reviewer notes (`reviewer_notes.txt`, one `FILE=TEXT` per line) and the history paragraph (`run_note.txt`) are passed in, so a regeneration keeps them. In bash:

```bash
mapfile -t N < tests/trap_pack/reviewer_notes.txt
a=(); for n in "${N[@]}"; do a+=(--note "${n%$'\r'}"); done
python -m desk.trace_results tests/trap_pack/run_live2/traces/<run id>.jsonl tests/trap_pack/inputs \
  --sandbox tests/trap_pack/run_live2 --run-note "$(cat tests/trap_pack/run_note.txt)" "${a[@]}"
```

Change a reviewer note or the history in those two files, never in RESULTS.md by hand. The first run's table stays as scored in `tests/trap_pack/run_live/`.

## Re-record the mock

Extraction answers (`tests/fixtures/llm/recorded.json`, live): follow the three steps in the docstring of `src/desk/mock_record.py` (serve the fixtures, run live with `--record`, then `python -m desk.mock_record merge ...`). The hand-written answers for T05 and T20 are kept by `KEEP_HAND_WRITTEN`.

Planner turns (`recordings/mock_planner.json`, live), then the offline id table for day 2:

```bash
desk run --mock --live-planner --record recordings/mock_planner.json --no-monitor --out <empty dir>
python -m desk.mock_record planner-table
```

## Real pages (live)

```bash
desk run --sources examples/real_sources.json --out examples/real_run \
  --record examples/real_run/recorded_run<N>.json --no-monitor --max-usd 0.30
```

Run it twice into the same folder for run 1 and run 2, then check each stored quote against the page by hand and update `examples/README.md`, which is the only place for these runs' figures.
