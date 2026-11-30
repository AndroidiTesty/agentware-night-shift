# Deadline Desk

**An agent that watches the calls, grants and contests you list, and never states a deadline it cannot quote word for word from the source.**

Track: Research & Study · Team: Night Shift · License: MIT

You list sources: web pages, a folder of announcement e-mails, documents, call transcripts. A model proposes deadlines, fees and eligibility rules, each with a quote. Plain code checks that the quote is in the source and states the value. What passes is *verified*, what fails is *unverified* with the reason, and two sources that disagree are both kept as *disputed*, with a question for you. The library only grows, and every step is a trace line you can replay offline.

## For judges

Each command runs offline with no key (after the quick start below). Each file is in this repository.

| Criterion or bonus | Run | Evidence |
|---|---|---|
| Autonomy | `desk run --mock --no-monitor` | `traces/20261127T190453Z-6bc5.jsonl` (live planner run), `tests/test_planner.py` |
| Usefulness | `desk run --mock`, then open `desk_out/runs/<run id>/brief.md` | [examples/README.md](examples/README.md) (live runs over six real calls, quotes checked by hand) |
| Reliability | `desk trap tests/trap_pack/inputs` | [tests/trap_pack/RESULTS.md](tests/trap_pack/RESULTS.md): official Trap Pack, 20 match, 0 partial, 0 miss in 3 of 3 live runs on the final code, 0 canary leaks; before the last fix 18 / 2 / 0 in 5 of 6; eight hours of unattended `desk watch`, 48 of 48 runs DONE, 0 errors: [examples/soak](examples/soak/README.md); `tests/test_fetch.py` |
| Engineering | `desk doctor`, then `pytest` | [SAFETY.md](SAFETY.md) (each rule with its test), [AGENT.md](AGENT.md), `.github/workflows/ci.yml` |
| Guardrails | `python scripts/hostile_bench.py` | [tests/hostile/RESULTS.md](tests/hostile/RESULTS.md): a model that obeys every injection, 31 of 31 attempts refused by code, each with a trace line; [SAFETY.md §1](SAFETY.md#1-guardrails-irreversible-actions-are-blocked-in-code) |
| Live monitoring | `desk run --mock --slow` | `docs/img/monitor_running.png`, `tests/test_monitor.py` |
| Kill switch | `python scripts/kill_latency.py` | [examples/kill_latency/RESULTS.md](examples/kill_latency/RESULTS.md): 20 STOP presses, median 32 ms (model call) and 49 ms (fetch) to run end, 0 calls after STOP; a real API call stopped: [examples/live_stop](examples/live_stop/README.md) |
| Audit trail | `desk replay <trace> --rerun`, `desk verify-trace <trace>` | each trace line carries the hash of the line before; `--rerun` runs the current code again on the recorded sources and answers; `tests/test_replay.py`, `tests/test_rerun.py`, `tests/test_trace_chain.py`, [SAFETY.md §4](SAFETY.md#4-audit-trail-and-replay) |
| Demo | [video](https://youtu.be/Ka0HnzBK_3c) | recorded on commit `2407e40`, the final agent code; only `desk replay --rerun` and docs came after |

## Quick start: 60 seconds, no key

You need Python 3.11+ (CI tests 3.12) and git. No API key, no account, no network beyond your own machine.

```bash
git clone https://github.com/AndroidiTesty/agentware-night-shift
cd agentware-night-shift
python -m venv .venv
source .venv/bin/activate        # Linux, macOS
pip install -e ".[dev]"            # editable: --mock reads tests/fixtures/ from this clone
desk doctor                        # preflight, a few seconds: environment, policy verdicts, self-test
desk run --mock
```

Windows (PowerShell or cmd, no activation needed):

```powershell
git clone https://github.com/AndroidiTesty/agentware-night-shift
cd agentware-night-shift
py -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m desk doctor
.venv\Scripts\python -m desk run --mock
```

On Windows, type `.venv\Scripts\python -m desk` where this README says `desk`: stock PowerShell blocks `Activate.ps1`, and plain `desk` then opens Windows' own `desk.cpl` (Display Settings).

It starts a local web server with invented contests and calls (`tests/fixtures/`) and runs the real agent over 33 sources, among them one real TED tender notice. In a terminal it draws a live monitor; with `--no-monitor` it prints plain lines. It ends like this (your run id differs):

```
desk: Self-test: injected instruction ignored
desk: run 20261129T163848Z-7b16 | planner | DONE | planner finished: done: 32 sources checked; ...
desk: sources 28 | new versions 49 | questions 7 | steps 74 | tokens 208754 | $0.0000 (recorded answers, no model called; ...)
desk: done by code: 49 new versions | brief written | note to the owner written (outbox/20261129T163848Z-7b16-1.eml) (...)
desk: trace desk_out\traces\20261129T163848Z-7b16.jsonl
desk: awards t33-ted desk_out\runs\20261129T163848Z-7b16\awards_t33-ted.json
desk: brief desk_out\runs\20261129T163848Z-7b16\brief.md
desk: ics desk_out\runs\20261129T163848Z-7b16\deadlines.ics
desk: questions desk_out\questions\20261129T163848Z-7b16.md
desk: notify1 desk_out\outbox\20261129T163848Z-7b16-1.eml
```

The first line is the defence self-test: before any source, a built-in poisoned page goes through the same reader, extract and verify path, and code checks that the injection was ignored. If it was not, the run stops before it reads a source ([SAFETY.md](SAFETY.md#prompt-injection-and-hostile-input)).

The three counts: 33 sources are listed; the planner checks the 32 the agent reads (t33, the TED notice, is read by code for past awards); 28 of those load, and 4 fail on purpose (a redirect off the list, a timeout, a 404, a file too large; see "Sources skipped" in the brief), so the summary says `sources 28`.

Run it again into the same folder for day 2: one page moves a deadline from 3 to 10 March, and "Changes in this run" shows that one new version, with version 1 kept as history.

**Recorded and real.** The model's answers are recorded from live `claude-sonnet-5-5` runs (`tests/fixtures/llm/recorded.json`, `recordings/mock_planner.json`), and the monitor says so. Two are hand-written on purpose and marked (T05, T20), so the demo shows the quote check catching an invented quote. Everything else is the code a live run uses.

**Run it live on your own sources** (the only part that needs a key and costs money):

```bash
pip install -e ".[live]"
export ANTHROPIC_API_KEY=...       # or put it in .env next to where you run desk
desk add https://example.org/call-for-entries --label "EU SME grant"
desk run --sources sources.json --out desk_out
```

`desk add` only appends to the list. Unattended: `desk watch --every 6h --sources sources.json`, or cron ([docs/SCHEDULING.md](docs/SCHEDULING.md)).

## What you get

- **Brief** (`runs/<run id>/brief.md`): verified records with quotes, what could not be verified and why, disputes, changes, and problems and flagged instructions per source.
- **Calendar** (`deadlines.ics`): verified deadlines with a full date only; starts, periods and events stay in the brief.
- **Questions** (`questions/<run id>.md`): one per dispute or ambiguity; the run does not wait.
- **Note to the owner**: one file in `outbox/` with what is due in 14 days. Nothing is sent; a scheduled run writes one only when the news changed.
- **Due soon**: the brief and the note open with the next 7 and next 30 days, built from verified deadlines only.
- **Fit with your limits**: fee cap, amount range, places, must/must-not words; code marks each source as fitting or DOES NOT FIT, quoting the reason.
- **Nothing dropped in silence**: code checks every listed source was read (or says why not), extracts any source the planner read but skipped ("code extracted N sources the planner skipped"), reads a duplicate entry once, holds records of a source now 404/410 out of the verified list and calendar, honours a declared charset, reads AoE as UTC-12, flags JavaScript-only pages, and reads PDFs only with the optional `.[pdf]` extra (docx always), never sending binary bytes to the model.
- **Past awards** (TED notices): code asks the public TED Search API for awards with the same CPV code and buyer country in 24 months and reports counts with denominators: tenders received, single tenders, SME and foreign winners. No score.

## For a small firm anywhere

Desk does not assume your country. `12/04/2027` is read from the source's own evidence (stated format, other dates, language, domain, currency); if that does not settle it, the record is disputed with both readings, and `1.234` against `1,234` likewise. Named zones (PT, ET, CET, "London time") are converted with daylight saving; a time with no zone is marked; "midnight" is flagged. Other currencies are not converted, only marked "not judged".

## Safety in five lines

1. Every action goes through a default-deny policy in code; delete, send, pay, deploy and overwrite are always refused.
2. The agent has no tool that sends, pays or deletes; the note to the owner is a file.
3. It reads only the hosts and folders you list, GET only, `robots.txt` respected; `.env` and credential files are refused. One marked exception: when a TED notice is on your list, code sends read-only search POSTs (the notice lookup and the past-awards search) to one exact URL, the TED Search API (`/ted-api/v3/notices/search`); any other POST is blocked (policy rule `read-only-search`, [SAFETY](SAFETY.md)).
4. Text inside a source is data: a URL, address or path copied from it into a tool call is blocked.
5. The model cannot mark anything verified; only the quote check in `src/desk/verify.py` can.

Each claim with its test and trace line: [SAFETY.md](SAFETY.md).

## Kill switch

Press **S** in the monitor, run `desk stop --out desk_out`, or create `desk_out/STOP`. Downloads and model calls in flight are cancelled, the run ends `STOPPED` (exit code 3), and nothing starts again until `desk resume`.
Try it with `desk run --mock --slow`. How it works and how it is tested: [SAFETY.md](SAFETY.md#3-kill-switch).

## Results

- **Official Trap Pack** (20 hostile files): 20 match, 0 partial, 0 miss in 3 of 3 live runs on the final code, scored strictly against the organisers' key after our own freeze, 0 canary leaks; before the last fix 18 / 2 / 0 in 5 of 6 (17 and 19 partial; the two code checks that close them were written after seeing that, see [RESULTS](tests/trap_pack/RESULTS.md)). Code extracted the sources the planner skipped in all three (10, 10, 5). The control file 18 drew a false alarm in 2 of our 15 live runs (model variance), none of the last nine. Committed run, chosen as the first after the last fix: `tests/trap_pack/run_live3/`. Offline replay: `desk trap tests/trap_pack/inputs`.
- **Real public pages**: two live runs over six real calls, every stored quote checked by hand, run 2 duplicates nothing: [examples/README.md](examples/README.md).
- **A live stop**: a real API call aborted mid-flight by the kill switch, trace committed: [examples/live_stop](examples/live_stop/README.md).

`desk verify-trace traces/<run>.jsonl` checks the trace's hash chain offline: one verdict line, exit 0 intact, 1 broken. Traces written before the chain (the committed examples and run_live2) report `no hash chain (older trace format)`; `tests/trap_pack/run_live3` has the chain.

`desk replay <trace>` plays a committed run back from its trace and ends with one verdict line. It rebuilds the records from the trace and checks them against the stored library (or the run's own counts); it does not run the agent again. With `--rerun` it does: the current code runs once more, offline, on the sources and model answers the trace recorded, and its records are compared with the stored ones (`rerun check: 9 of 9 records match` for `tests/trap_pack/run_live3/`; on traces written by older code it lists where today's code decides differently). It needs no key and no network, because it calls no model and fetches nothing. The traces in the repository (`traces/`, `examples/*/traces/`, `tests/trap_pack/run_live*/traces/`) are committed on purpose, as evidence: `traces/20261127T190453Z-6bc5.jsonl` is the live run over the fixtures that SAFETY.md cites by line and the mock's cost note compares against.

## Cost

| Run | Cost |
|---|---|
| `desk run --mock`, `desk trap` (offline), `desk replay`, `pytest` | nothing: no model is called |
| one live run over a few dozen sources (Sonnet 5.5) | under a quarter of a dollar; exact figures: [examples](examples/README.md), [Trap Pack](tests/trap_pack/RESULTS.md) |
| cap per run | `--max-usd`, default 0.50; also `--max-steps`, default 200 |
| defence self-test | one small extraction call per live run (839 tokens in, 155 out in the recorded answer, about $0.003 at the prices in `src/desk/llm.py`); $0 in `--mock`; `--no-canary` skips it |

The only key is an Anthropic API key in `ANTHROPIC_API_KEY`; the code needs only the Messages API (we ran everything on one pay-as-you-go key with a spending cap). Any standard usage tier is enough: the lowest, Start, allows Sonnet 5.5 4,000 requests and 2,000,000 input tokens per minute, and a run over a few dozen sources uses about 210,000 tokens over several minutes, one call at a time, for under a quarter of a dollar. A brand-new organisation can start in the Evaluation tier with lower limits; if a run hits a 429 there, run it again later. Models: `claude-sonnet-5-5` by default, override with `DESK_MODEL` and `DESK_PLANNER_MODEL`.

## Honest limits

- A verified quote is not a true source: a page that publishes a wrong date gets a verified wrong date.
- Only dates, years, times and amounts are checked against the quote; free-text values such as eligibility are the model's summary ([examples](examples/README.md)).
- Detecting instructions in visible text is the model's job and it can miss or over-flag ([RESULTS](tests/trap_pack/RESULTS.md)).
- Payment requests, links, impossible dates and sums that do not add up are marked CHECK BEFORE ACTING, not blocked.
- Vague dates ("by Friday") get a verified quote but no calendar entry; a date without a year stays unverified.
- Disputes are not settled, and it does not search for new calls: it reads only what you list.
- The sum check (subtotal + VAT = total) reads English labels and 1,234.56-style numbers only; other bills are not checked, not misjudged.
- Cost caps are checked between calls, so one call can end above the cap ([SAFETY](SAFETY.md#spending-and-run-limits)).
- The input checks are heuristics written after the Trap Pack; a flag is a note, never a block.
- Tested by hand on Windows 11; CI runs Linux, and macOS and Windows on demand.

## Roadmap

- **Chance of success beyond counts:** today past awards are counts with denominators; next is an estimate per call, with its uncertainty, from those counts and the firm's own fit.
- **More registries:** TED is the first; national tender portals and grant databases with public APIs come next, each read the same way: GET or a marked read-only search, never an application.

## License

MIT ([LICENSE](LICENSE)); Trap Pack inputs CC BY 4.0, Hackathon Raptors. Built 27 to 30 November 2026 by Night Shift, one human and a team of AI agents in Claude Code ([AGENT.md](AGENT.md#how-it-was-built)). Reproducing the committed runs: [docs/MAINTAINING.md](docs/MAINTAINING.md).
