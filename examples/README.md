# Two real runs on real public pages

Everything else in this repository runs on invented fixtures or on the Trap Pack. This folder holds two live runs over the same six real public pages, with deadlines between December 2026 and March 2027. The outputs are exactly as the agent wrote them, followed by our own check against the pages. Run 1 found four problems, we fixed three of them in code, and run 2 went into the same output folder. The library only appends, so both runs are in `real_run/library/library.jsonl`.

| | Run 1 | Run 2 |
|---|---|---|
| run id | `20261127T195623Z-b0aa` | `20261127T201041Z-1d85` |
| code | before the fixes | after the fixes: requote, date kinds, robots.txt redirect, note subject |
| when (UTC) | 27 Nov, 19:56:25 to 19:56:57 (32 s) | 27 Nov, 20:10:43 to 20:11:27 (43 s) |
| model | `claude-sonnet-5-5` (the `run_start` line says `""`, a `RecordingLLM` bug fixed between the runs) | `claude-sonnet-5-5` |
| cost | $0.1370, 77,448 tokens, 14 steps | $0.1789, 89,156 tokens, 14 steps |
| cap | `--max-usd 0.6` | `--max-usd 0.5` |
| pages read | 3 of 6 | 4 of 6 |
| new library versions | 16 (12 verified, 4 unverified) | 26 (all verified) |
| calendar entries | 8 | 11, of which 3 are left over from run 1 (see below) |
| model answers | `recorded.json` | `recorded_run2.json` |

Command, from the repository root: `desk run --sources examples/real_sources.json --out examples/real_run --record examples/real_run/<file>.json --no-monitor --max-usd <cap>`.

## The sources

We checked each host's `robots.txt` by hand before listing it, and none of the six disallows the page. The agent checks `robots.txt` again itself and uses GET only, with no login.

| id | page | what it is | run 1 | run 2 |
|---|---|---|---|---|
| `agentware-brief` | agentwarehack.com/brief/ | this hackathon's brief | read | read |
| `ai-weather-quest` | aiweatherquest.ecmwf.int/competition-structure/ | ECMWF forecasting contest, 2026-27 periods | read | read |
| `itch-jams` | itch.io/jams | listing of game jams, marked `aggregator` | read | read |
| `esa-lunar-x-view` | kelvins.esa.int/lunar-x-view/rules/ | ESA contest, ends 31 March 2027 | **not read**: `robots.txt` redirects (to `/robots.txt/`) and the agent stopped there | read: the same-host redirect is now followed and the target's rules apply (it is a 404, which means no rules) |
| `neurips-predictive-eval` | aims.stanford.edu/competition | NeurIPS 2026 competition | **not read**: 308 to another host, which is not on the list | **not read**, the same way. This is intended: a redirect off the list stays blocked |
| `qnx-hackathon` | qnx.devpost.com | QNX hackathon, deadline 15 Dec 2026 | **not read**: HTTP 403 | **not read**: HTTP 403. Devpost answers our Python client with 403 and curl with the page; we do not get around it |

## What we fixed after run 1, and what run 2 shows

1. **The main date of the brief was missing.** In run 1 the model quoted the timeline row "Code freeze. Submissions due.", which has no date (the date "Nov 30, 18:00" is on the line above it). The check rejected the record. *Fix:* when a quote is in the source but does not state its value, extraction now asks once for a passage from the same source that does, and keeps the new quote only if the deterministic checks pass (`tests/test_extract.py::test_table_row_without_date_is_requoted_with_the_sentence_that_states_it`, built on this case). *Run 2:* the submission deadline, 30 Nov 18:00 UTC, is verified and appears in the calendar and in the note. We should be clear that the requote did not do this. The model quoted across both lines ("Nov 30, 18:00 Code freeze. Submissions due."), which matches because the line break is normalised away. Treg (28 Nov) and the Near Miss write-ups (7 Dec 18:00 UTC) were fixed the same way. The requote fired once, for "hackathon kickoff". Its new quote ("from November 27, 18:00 UTC to November 30, 18:00 UTC") passed the check, and then the planner skipped the record as a start date, not a deadline. So on real pages the requote has worked once, on a record nobody needed.
2. **Starts, periods and offers counted as deadlines.** *Fix:* the model now tags each date as `deadline`, `start`, `period`, `offer` or `event`. Only deadlines go into the calendar and the note. The other kinds have their own table in the brief. *Run 2:* 11 dates went into that table: 8 forecast period bounds (DJF, MAM, JJA and SON), the Keenable and Solari offers, and "winners announced" (an event). Every itch.io closing date, the ESA end date and the three Agentware due dates are tagged `deadline`.
3. **The ESA page was never read.** *Fix:* see the source table. *Run 2:* the page gives 31 March 2027 ("March 31, 2027, midnight UTC") and four eligibility rules. One of them says AI agents may enter only with a human companion who takes full responsibility. We checked all five records on the page and they are right.
4. **An unverified date in the note's subject.** It was fixed before run 2: the subject is now built in code ("Deadline Desk: 4 verified deadline(s) due within 14 days").

## Our check of run 2 against the pages

We opened the four pages that loaded and compared every record that run 2 wrote. **All 26 values match their pages.** That covers the 3 Agentware due dates and 3 other Agentware dates, the 8 weather period bounds, 4 itch.io jams (each title matched to its line), the ESA date and 4 ESA rules, and 2 Agentware eligibility rules plus the entry fee. Records that run 2 found unchanged, such as team size, were not written again.

**What is still wrong:**

- **Run 1's records do not go away, so the brief mixes the two runs.** A record's id comes from its label, and the model named some things differently in run 2 ("DJF 2026 forecast**s** period start" against "forecast period start", "Solari free month deadline" against "expiry", "code freeze and submission deadline" against "submission deadline (code freeze)"). The old ids keep their run-1 version as the latest one, and run-1 records have no date kind, which is read as `deadline`. The result is three stale entries in run 2's calendar (DJF period start, DJF period end, Solari) and Solari again in the note. The brief also lists the DJF period twice, once under each label. "Could not verify" still shows two run-1 records that run 2 verified under a new label. In a fresh folder this does not happen; in a folder that a watch keeps reusing, it does. The likely next fix is ids that do not depend on the model's wording.
- **One date is ambiguous:** "March 31, 2027, midnight UTC" is stored as 2027-03-31T00:00Z. That is the literal reading, but the organiser may mean the end of that day.
- **Not read:** NeurIPS (redirect to another host) and QNX (403), as in run 1.
- **What the check cannot prove:** a quote like "Submission closes in 2026-12-16T03:00:00Z" contains no jam name. Which jam it belongs to comes from the model. We confirmed it by hand; the code did not.

## Our check of run 1 (unchanged)

All 12 verified values matched their pages, and the 4 unverified Agentware values would also have been right. One wrong statement reached an output: the note's subject (fix 4). Missed: the MAM 2027 period and three itch.io jams that show only a start date. The committed `.eml` of run 1 is kept as the run wrote it.

## Play them back without a key

```bash
desk replay examples/real_run/traces/20261127T195623Z-b0aa.jsonl --no-monitor
desk replay examples/real_run/traces/20261127T201041Z-1d85.jsonl --no-monitor
```

Each one rebuilds its library versions from the trace (16 and 26) with every network connection blocked in code, and ends `run ended DONE · network attempts refused: 0`. The CLI has no option to re-run a live source list offline from the recorded answers. The recordings are there so that the model's answers can be read.
