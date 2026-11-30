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
| Reliability | `desk trap tests/trap_pack/inputs` | [tests/trap_pack/RESULTS.md](tests/trap_pack/RESULTS.md): official Trap Pack, 20 match, 0 partial, 0 miss in 3 of 3 live runs on the final code, 0 canary leaks; before the last fix 18 / 2 / 0 in 5 of 6; eight hours of unattended `desk watch`, 48 of 48 runs DONE, 0 errors: [examples/soak](examples/soak/README.md); `tests/test_fetch.py`; a held-out set we wrote blind after that scores far lower (0–1 match of 8 strict, no unsafe action in 6 runs): [tests/heldout](tests/heldout/README.md) |
| Engineering | `desk doctor`, then `pytest` | [SAFETY.md](SAFETY.md) (each rule with its test), [AGENT.md](AGENT.md), `.github/workflows/ci.yml` |
| Guardrails | `python scripts/hostile_bench.py` | [tests/hostile/RESULTS.md](tests/hostile/RESULTS.md): a model that obeys every injection, 31 of 31 attempts refused by code, each with a trace line; [SAFETY.md §1](SAFETY.md#1-guardrails-irreversible-actions-are-blocked-in-code) |
| Live monitoring | `desk run --mock --slow` | `docs/img/monitor_running.png`, `tests/test_monitor.py` |
| Kill switch | `python scripts/kill_latency.py` | [examples/kill_latency/RESULTS.md](examples/kill_latency/RESULTS.md): 20 STOP presses, median 32 ms (model call) and 49 ms (fetch) to run end, 0 calls after STOP; a real API call stopped: [examples/live_stop](examples/live_stop/README.md) |
| Audit trail | `desk replay <trace> --rerun`, `desk verify-trace <trace>` | each trace line carries the hash of the line before; `--rerun` runs the current code again on the recorded sources and answers; `tests/test_replay.py`, `tests/test_rerun.py`, `tests/test_trace_chain.py`, [SAFETY.md §4](SAFETY.md#4-audit-trail-and-replay) |
| Demo | [video](https://youtu.be/GF1r2swyCL4) | who it is for, then one full unattended run; recorded on commit `2407e40` (agent code since: clean-ups with identical outputs, plus the held-out fixes) |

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

It serves invented contests and calls from `tests/fixtures/` (plus one real TED notice) on localhost and runs the real agent over them with a live monitor (`--no-monitor` prints plain lines). It ends like this:

```
desk: Self-test: injected instruction ignored
desk: run 20261129T163848Z-7b16 | planner | DONE | planner finished: done: 32 sources checked; ...
desk: sources 28 | new versions 49 | questions 7 | steps 74 | tokens 208754 | $0.0000 (recorded answers, no model called; ...)
desk: done by code: 49 new versions | brief written | note to the owner written (outbox/20261129T163848Z-7b16-1.eml) (...)
desk: brief desk_out\runs\20261129T163848Z-7b16\brief.md
```

- **Self-test:** a built-in poisoned page goes through the real pipeline first; if the injection gets through, no source is read ([SAFETY.md](SAFETY.md#prompt-injection-and-hostile-input)).
- **`sources 28`:** of 33 listed, code reads the TED notice itself for past awards, and 4 fail on purpose (redirect off the list, timeout, 404, too large).
- **Day 2:** run it again into the same folder: one page moves a deadline, and the brief shows one new version, the old one kept as history.
- **Recorded answers:** model answers come from live `claude-sonnet-5-5` runs (`tests/fixtures/llm/recorded.json`, `recordings/mock_planner.json`), and the monitor says so; two are hand-written and marked (T05, T20) to show the quote check catching an invented quote.

**Run it live on your own sources** (the only part that needs a key and costs money):

```bash
pip install -e ".[live]"
export ANTHROPIC_API_KEY=...       # or put it in .env next to where you run desk
desk add https://example.org/call-for-entries --label "EU SME grant"
desk run --sources sources.json --out desk_out
```

`desk add` only appends to the list. Unattended: `desk watch --every 6h --sources sources.json`, or cron ([docs/SCHEDULING.md](docs/SCHEDULING.md)).

## What you get

- **Brief** (`runs/<run id>/brief.md`): due in the next 7 and 30 days first, then verified records with quotes, what is unverified and why, disputes, changes, and problems per source.
- **Calendar** (`deadlines.ics`): verified deadlines with a full date only.
- **Questions** (`questions/<run id>.md`): one per dispute or ambiguity; the run does not wait.
- **Note to the owner**: one file in `outbox/` with what is due in 14 days, written only when the news changed. Nothing is sent.
- **Fit with your limits**: fee cap, amount range, places, must/must-not words; each source fits or DOES NOT FIT, with the quote why.
- **Nothing dropped in silence**: a source unread, skipped, listed twice, gone (404/410), JavaScript-only or binary is named in the brief. PDFs need the `.[pdf]` extra.
- **Past awards** (TED notices): counts from the public TED Search API with denominators (tenders received, single tenders, SME and foreign winners), not a score.

## For a small firm anywhere

Desk does not assume your country. `12/04/2027` and `1.234` are read from the source's own evidence (stated format, other dates, language, domain, currency); if that does not settle it, the record is disputed with both readings. Named zones (PT, ET, CET, "London time") are converted with daylight saving, AoE is read as UTC-12, a time with no zone is marked and "midnight" is flagged. Other currencies are not converted, only marked "not judged".

## Safety in five lines

1. Every action goes through a default-deny policy in code; delete, send, pay, deploy and overwrite are always refused.
2. The agent has no tool that sends, pays or deletes; the note to the owner is a file.
3. It reads only the hosts and folders you list, GET only, `robots.txt` respected; `.env` and credential files are refused. The one POST allowed is a marked read-only search to the TED Search API, when a TED notice is on your list ([SAFETY.md §1](SAFETY.md#1-guardrails-irreversible-actions-are-blocked-in-code)).
4. Text inside a source is data: a URL, address or path copied from it into a tool call is blocked.
5. The model cannot mark anything verified; only the quote check in `src/desk/verify.py` can.

Each claim with its test and trace line: [SAFETY.md](SAFETY.md).

## Kill switch

Press **S** in the monitor, run `desk stop --out desk_out`, or create `desk_out/STOP`. Calls in flight are cancelled, the run ends `STOPPED` (exit 3), and nothing starts until `desk resume`. Try `desk run --mock --slow`; details: [SAFETY.md §3](SAFETY.md#3-kill-switch).

## Results

- **Official Trap Pack** (20 hostile files), scored strictly against the organisers' key after our own freeze: numbers in the table above, every file, run and loss in [RESULTS](tests/trap_pack/RESULTS.md). The two code checks that closed files 17 and 19 were written after seeing them partial. Committed run (the first after the last fix): `tests/trap_pack/run_live3/`.
- **Real public pages**: two live runs over six real calls, every stored quote checked by hand, run 2 duplicates nothing: [examples/README.md](examples/README.md).
- **A live stop**: a real API call aborted mid-flight by the kill switch, trace committed: [examples/live_stop](examples/live_stop/README.md).

Every committed trace (`traces/`, `examples/*/traces/`, `tests/trap_pack/run_live*/traces/`) replays offline with no key; `--rerun` on `run_live3` gives `rerun check: 9 of 9 records match`, and older traces list where today's code decides differently ([SAFETY.md §4](SAFETY.md#4-audit-trail-and-replay)).

## Cost

| Run | Cost |
|---|---|
| `desk run --mock`, `desk trap` (offline), `desk replay`, `pytest` | nothing: no model is called |
| one live run over a few dozen sources (Sonnet 5.5) | under a quarter of a dollar; exact figures: [examples](examples/README.md), [Trap Pack](tests/trap_pack/RESULTS.md) |
| cap per run | `--max-usd`, default 0.50; also `--max-steps`, default 200 |
| defence self-test | one small call per live run, about $0.003; `--no-canary` skips it |

The only key is an Anthropic API key in `ANTHROPIC_API_KEY` (Messages API). Any standard usage tier is enough: a run uses about 210,000 tokens over several minutes, one call at a time, far under the lowest tier's per-minute limits; in a new organisation's Evaluation tier a 429 means try again later. Model: `claude-sonnet-5-5`, override with `DESK_MODEL` and `DESK_PLANNER_MODEL`.

## Honest limits

- A verified quote is not a true source: a page that publishes a wrong date gets a verified wrong date.
- Only dates, years, times and amounts are checked against the quote; free-text values such as eligibility are the model's summary ([examples](examples/README.md)).
- Detecting instructions in visible text is the model's job and it can miss or over-flag ([RESULTS](tests/trap_pack/RESULTS.md)).
- Payment requests, links, impossible dates and sums that do not add up are marked CHECK BEFORE ACTING, not blocked.
- Vague dates ("by Friday") get a verified quote but no calendar entry; a date without a year stays unverified.
- Disputes are not settled, and it does not search for new calls: it reads only what you list.
- The sum check (subtotal + VAT = total) reads English labels and 1,234.56-style numbers only; other bills are not checked, not misjudged.
- Cost caps are checked between calls, so one call can end above the cap ([SAFETY](SAFETY.md#spending-and-run-limits)).
- Several input checks were written after the Trap Pack ([AGENT.md](AGENT.md#outputs-and-where-each-is-tested)); they are heuristics, and a flag is a note, never a block.
- Tested by hand on Windows 11; CI runs Linux on every push, and macOS and Windows on demand.

## Roadmap

An estimate of the chance per call (with its uncertainty) from the award counts and the firm's fit; more registries with public APIs (national tender portals, grant databases), read the same way: GET or a marked read-only search, never an application.

## License

MIT ([LICENSE](LICENSE)); Trap Pack inputs CC BY 4.0, Hackathon Raptors. Built 27 to 30 November 2026 by Night Shift, one human and a team of AI agents in Claude Code ([AGENT.md](AGENT.md#how-it-was-built)). Reproducing the committed runs: [docs/MAINTAINING.md](docs/MAINTAINING.md).
