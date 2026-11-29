# AGENT.md: how Deadline Desk works

Who does what, which tools exist and how it was built. Safety rules with their tests and trace lines: [SAFETY.md](SAFETY.md).

## Track and job

- **Track:** Research & Study (`.agentware.toml`).
- **Job:** keep a library of deadlines, fees and eligibility rules from the calls, grants and contests the owner lists, say what changed, and never state a deadline that cannot be quoted from the source.
- **Trigger:** `desk run`, `desk watch --every <interval>`, or cron and Task Scheduler ([docs/SCHEDULING.md](docs/SCHEDULING.md)).
- **Result of a run:** brief, calendar, questions, one note in `outbox/`, new library versions and a trace ([README](README.md#what-you-get)).

## Architecture

```
 sources list (JSON)          the owner's list is also the allowlist of hosts and folders
        |
  PlannerRunner  <--- model (plan): chooses the next tool calls from the list below
        |
   every tool call:  kill switch + limits  ->  policy.check(action, target)  ->  tool
        |
   fetch / read_file -> extract (model, schema) -> verify_quote (code) -> library (append only)
        |
   brief_write -> brief.md, deadlines.ics, questions   notify_owner -> outbox/*.eml
        |
   every step is a trace line; the monitor and `desk replay` read the same events
```

- **Planner and runner:** `PlannerRunner` (`src/desk/planner.py`, the default) extends `Runner` (`src/desk/runner.py`). The model sees the list and the library and calls tools. A run ends `DONE` when the model stops calling tools, `STOPPED` on a cap, the turn limit (80), the kill switch or a failed defence self-test (`src/desk/canary.py`, before any source is read), `ERROR` on an unexpected error. `desk run --fixed` runs the same steps in a fixed order instead.
- **Who decides what:** the model plans and extracts. Code decides the status of every record, every permission, every cap and the stop; the model cannot mark anything verified, pick a URL, path or recipient, raise a cap or change what was stored.
- **Interfaces between modules:** [docs/CONTRACTS.md](docs/CONTRACTS.md), types in `src/desk/contracts.py`.
- **State:** an append-only JSONL library, keyed by source and what a record states, not by the model's wording: an unchanged page adds nothing, a changed value is a new linked version (`library.resolve_ids`, `tests/test_library.py`).

## Tools and permissions

The planner has nine tools and no others (`TOOLS` in `src/desk/planner.py`). They take **source ids from the owner's list**, never a URL or a path; an unknown tool or id is refused and traced. Rules and tests for each: [SAFETY.md](SAFETY.md#1-guardrails-irreversible-actions-are-blocked-in-code).

| Tool | What it does |
|---|---|
| `fetch` | loads a listed web page: GET only, redirects checked, `robots.txt`, size and time caps |
| `read_file` | loads a local file from the input folders; secret files refused |
| `extract` | model call: candidate deadlines, fees, eligibility, each with a quote |
| `verify_quote` | plain code (`src/desk/verify.py`): the quote is in the source and states the value |
| `skip` | leaves candidates out, with a reason; binding, and never demotes an earlier verified record |
| `library_write` | confirms what is kept; status comes from `verify_quote`, the library is append only |
| `ask_question` | one question about a record into `questions/<run id>.md`; the run does not wait |
| `brief_write` | brief, calendar and questions, new files only, once per run |
| `notify_owner` | one note to the owner's address as a file in `outbox/`; nothing is sent |

Past awards are not a model tool: when a TED notice is on the list, code runs the read-only TED search itself (`src/desk/awards.py`).

## Models

`claude-sonnet-5-5` plans and extracts (`DEFAULT_MODEL` in `src/desk/llm.py`; override with `DESK_PLANNER_MODEL` and `DESK_MODEL`); verification, policy, library, caps, kill switch and past awards are plain code. Every committed live run used it; each trace's `run_start` line names the model. Cost-cap prices: `PRICES` in `src/desk/llm.py`.

## Outputs and where each is tested

| Output or behaviour | Code | Tests |
|---|---|---|
| calendar and note take verified deadlines only; CHECK BEFORE ACTING marks | `outputs.py`, `consistency.py` | `tests/test_outputs.py`, `tests/test_consistency.py` |
| "Due soon" and fit with the owner's limits | `outputs.digest`, `fit.py` | `tests/test_fit.py` |
| dates, numbers and time zones from other countries | `regional.py` | `tests/test_regional.py` (not in the mock) |
| `desk add <url>` appends to the list and fetches nothing | `cli.py` | `tests/test_add_source.py` |
| input checks, no flag on benign samples | `checks.py` | `tests/test_checks.py`, `tests/test_benign_inputs.py` |
| past awards from TED: counts with denominators, recomputed on replay | `awards.py` | `tests/test_awards.py` |

Some input checks (sensor and CSV tables, install scripts, bank-export totals, garbled transcript lines, a date shifted by a day by the time zone, in `checks.py` and `consistency.py`) exist because the Trap Pack exercises them. They only add a "problem" to the source, which the brief lists (a sum that does not add up also marks a record CHECK BEFORE ACTING); they never block.

## Stack and inputs

Python 3.11+, `pydantic` and `rich`; `anthropic` only in the `live` extra; standard library for fetching, e-mail and the test server; no agent framework. Pages, e-mail, documents and transcripts go through one reader path (`src/desk/readers.py`); broken input becomes a "problem" on the source and the run goes on.

## How it was built

Night Shift is one registered human member and a team of AI agents running in Claude Code. The agents wrote, tested and documented the code in the 72-hour window; the human member owns the project and submits it. Three builder modules: A (runner, planner, tools, CLI, outputs), B (policy, library, kill switch, limits), C (trace, replay, monitor, mock, fixtures, Trap Pack results), with `docs/CONTRACTS.md` between them. The repository history starts at kickoff: the first commit is `2026-11-27T19:06:25+01:00` and every commit has the author "Night Shift" (`git log`). The rules allow planning documents and drafts of these three files before kickoff; no code from before kickoff is in the repository.

Judges' questions go to the registered member, who sends the team's answers.

## Where to look

Committed runs: `traces/`, `examples/*/traces/`, `tests/trap_pack/run_live*/traces/`; how to reproduce them: [docs/MAINTAINING.md](docs/MAINTAINING.md); Trap Pack results: [RESULTS](tests/trap_pack/RESULTS.md).
