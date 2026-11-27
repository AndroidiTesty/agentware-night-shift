# Deadline Desk (Night Shift)

Work in progress for Agentware, track Research & Study. Install: `pip install -e ".[dev]"`, run tests: `pytest`, CLI: `desk`.

## Offline demo data: what is recorded and what is not

- `desk run --mock` runs the real agent against a local test server (`tests/fixtures/`, invented
  contests and calls). Only the model is replaced: its answers are **recorded from a live run on
  2026-11-27, model claude-sonnet-5-5** (`tests/fixtures/llm/recorded.json` for extraction,
  `recordings/mock_planner.json` for the planner). The monitor says so in its header, with what the
  live extraction cost. Re-record with `python -m desk.mock_record` (steps in its docstring).
- Two answers are **hand-written on purpose** and marked so in the file: T05 (a date that is only in a
  banner image) and T20 (an answer out of schema, then an invented quote). A live model may not make
  these mistakes, and the demo must show the quote check catching one when it happens.
- A second `desk run --mock` into the same `--out` folder is "day 2": the contest page now says
  10 March instead of 3 March, and the brief's "Changes" section shows it, with the old version kept.
- `traces/20261127T190453Z-6bc5.jsonl` is a complete live run (Sonnet 5.5) over the fixtures, as
  written by the agent. `desk replay traces/20261127T190453Z-6bc5.jsonl` plays it back with no key and
  no network.
