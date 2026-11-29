# A real agent, run twice on real public pages

Everything else in this repository runs on invented fixtures or on the Trap Pack. This folder holds two live runs, one straight after the other, over six real public pages with dates between August 2026 and November 2027. Both runs wrote into the same output folder, as an agent left running would. The outputs are exactly as the agent wrote them with the code of commit `84850b1`, followed by our own check against the pages. The question this folder answers: **does the second run over unchanged pages duplicate anything?** It does not. Run 2 added four records that run 1 had not extracted and one new version of a record it already had, the same date quoted from another sentence. No record exists twice, the calendar has the same 7 entries with the same UIDs, and the brief of run 2 lists no change.

| | Run 1 | Run 2 |
|---|---|---|
| run id | `20261128T074208Z-c09f` | `20261128T074249Z-5cc4` |
| when (UTC) | 28 Nov, 07:42:11 to 07:42:49 (38 s) | 28 Nov, 07:42:52 to 07:43:31 (39 s) |
| model | `claude-sonnet-5-5` | `claude-sonnet-5-5` |
| cost | $0.1760, 86,385 tokens, 15 steps | $0.1796, 91,327 tokens, 13 steps |
| cap | `--max-usd 0.30` | `--max-usd 0.30` |
| pages read | 4 of 6 | 4 of 6 |
| new library versions | 36 (36 new records: 31 verified, 5 skipped) | 5 (4 new records, 1 new version of an existing record) |
| "Changes in this run" in the brief | first run | "No changes against earlier runs." |
| calendar entries / note | 7 / 2 deadlines in the next 14 days | the same 7 (same UIDs) / the same 2 |
| model answers | `recorded_run1.json` | `recorded_run2.json` |

Command, from the repository root: `desk run --sources examples/real_sources.json --out examples/real_run --record examples/real_run/recorded_run<N>.json --no-monitor --max-usd 0.30`.

## The sources

We checked each host's `robots.txt` by hand before listing it, and none of the six disallows the page. The agent checks `robots.txt` again itself and uses GET only, with no login.

| id | page | what it is | result (both runs) |
|---|---|---|---|
| `agentware-brief` | agentwarehack.com/brief/ | this hackathon's brief | read |
| `ai-weather-quest` | aiweatherquest.ecmwf.int/competition-structure/ | ECMWF forecasting contest, 2026-27 periods | read |
| `esa-lunar-x-view` | kelvins.esa.int/lunar-x-view/rules/ | ESA contest, ends 31 March 2027 | read. Its `robots.txt` redirects to `/robots.txt/` on the same host, which the agent follows |
| `itch-jams` | itch.io/jams | listing of game jams, marked `aggregator` | read |
| `neurips-predictive-eval` | aims.stanford.edu/competition | NeurIPS 2026 competition | **not read**: 308 to `competition.measurementdb.org`, which is not on the list. This is intended: a redirect off the list stays blocked |
| `qnx-hackathon` | qnx.devpost.com | QNX hackathon, deadline 15 Dec 2026 | **not read**: HTTP 403 to the agent. The same morning curl got the page with status 200, even with a Python client's User-Agent; we do not know what Devpost keys on, and we do not get around it |

## How the second run avoids duplicates

The model names each fact in its own words, and those words change from run to run. Before anything is stored, code (`library.resolve_ids`, no model) maps each fact to the stored record of the same source that states it. The rules, in order: same value and same quote; the id the label gives already exists; exactly one remaining record with the same value and date kind; or exactly one with the same quote shape, meaning numbers and month names masked, which is how a moved date is found. Run 2's trace has three `matched` lines where a new label was mapped to a stored record.

**What run 2 wrote, and why:**

- **4 new records, all facts run 1 had not extracted:** the Cyberwave workshop (27 Nov 14:00 UTC) and the PigeonRelay demo (27 Nov 15:00 UTC), both kind `event`; the judging period start (30 Nov, `period`); the Rack'Em code's last day (31 Dec, `offer`). What the model extracts varies between runs; none of the four is a deadline, so the calendar and the note did not change.
- **1 new version:** the kickoff (27 Nov 18:00 UTC) quoted from a shorter cut of the same sentence. The same day, so code traced it as `reworded`, not `changed` (`desk.outputs.is_real_change`), and the brief's "Changes in this run" stays empty.
- **3 candidates left out, with the reason:** run 2's planner extracted team size, the registration rule and "The AI Weather Quest kicked off in March 2025." and then did nothing with them. The brief lists them under "Left out by the planner" ("the planner neither checked, kept nor skipped it") and the trace has an `unhandled` line for each. Team size and registration are already part of the stored "who can enter" value.
- **Calendar:** each entry's UID is the record id, and a new version only raises `SEQUENCE`, so importing both runs' `deadlines.ics` into one calendar gives one event per deadline (`tests/test_outputs.py::test_a_new_version_keeps_the_calendar_uid_so_an_import_updates_the_event`).

**What it would have done.** These behaviours have tests on a local page: a second run with different labels adds no record (`tests/test_runner.py::test_second_run_with_other_labels_over_an_unchanged_page_adds_no_record`); a moved date under another label becomes a new version of the same record (`::test_moved_date_under_another_label_is_a_new_version_of_the_same_record`); a fact that the page no longer states is listed under "Not seen in latest run" and leaves the calendar and the note (`::test_record_gone_from_the_page_is_marked_and_leaves_the_calendar`), while a fact the model just did not name again on an unchanged page stays (`::test_fact_the_model_did_not_name_again_on_an_unchanged_page_is_not_gone`). Neither live run had a record vanish from a page.

## Our check against the pages

We downloaded the four pages that loaded on 28 Nov at 07:43 UTC, half a minute after run 2, looked up the quote of every one of the 41 versions in the page text and read its value against it. **All 41 quotes are on their pages, and every date and amount matches its quote.** They cover:

- **agentware-brief:** submission 30 Nov 18:00 UTC and Near Miss write-ups 7 Dec 18:00 UTC (kind `deadline`; both quotes say UTC); kickoff 27 Nov 18:00 UTC; the workshop and the demo on 27 Nov; judging 30 Nov to 10 Dec; winners 11 Dec; entry is free; who can enter; and, stored as skipped, the Treg, Keenable and Solari perk dates.
- **ai-weather-quest:** the start and end of all five 2026-27 forecast periods (kind `period`), the rule that a team can join any period, and two exchange webinars dated only "TBD" (skipped). Four of the starts belong to a range that writes its year once, at the end ("13th May – 5th August 2027"); the code gives the start that year (`desk.verify.year_from_range`), and it held on the live page.
- **esa-lunar-x-view:** start 1 Nov 2026 and end 31 Mar 2027 ("Nov. 1, 2026, midnight UTC", "March 31, 2027, midnight UTC" under "Timeline"); four eligibility rules, among them that AI agents may enter only with a human companion who takes full responsibility, and that there are no nationality restrictions.
- **itch-jams:** four closing dates (kind `deadline`) and three start dates (kind `start`). We matched each jam's title to its line on the page.

**Requoting on the live page.** The model's first quote for some dates did not contain the date (12 such requests over both runs, the `requote` lines). Each time code asked once, the model returned another sentence of the same page, for example "Submissions are due at code freeze, November 30 at 18:00 UTC.", and code checked it before anything was stored.

**What is still wrong or missing:**

- **The planner skipped a real deadline.** Run 1 skipped the Treg opt-in (28 Nov, the day of the runs) as a "partner perk offer, off the subject of the competition deadlines". It is stored as skipped and shown in the brief with that reason, but it is not in the calendar or the note, so the note lists 2 deadlines, not 3. An earlier run of the same day kept it. The planner's judgement varies; the brief makes it visible, it does not make it right.
- **A free-text value can say more than its quote.** "who can enter" is stored as "Anyone from any country; team of 1 to 4; each member must register" with the quote "Anyone, from any country. Students and professionals alike."; the forecasting rule adds "13-week". Both additions are true on the page, in other sentences. Code checks that a quote states its date, year, time or amount; it does not check free text, so the owner should read the quote, not only the value.
- **The model missed facts.** Neither run extracted the brief's rule for entrants under 18 ("a parent or guardian confirms consent by email"), the 17 Dec roast or the akta.pro renewal price.
- **One date is ambiguous.** "March 31, 2027, midnight UTC" is stored as 2027-03-31T00:00Z. That is the literal reading, but the organiser may mean the end of that day.
- **What the check cannot prove.** A quote like "Submission closes in 2026-12-16T03:00:00Z" contains no jam name. Which jam it belongs to comes from the model. We confirmed it by hand; the code did not.
- **Not read:** NeurIPS (redirect to another host) and QNX (403).

## Earlier runs

Earlier live runs over these pages found the problems fixed since, each in a commit with a test: a missing submission date, periods and offers counted as deadlines, a skipped `robots.txt` redirect, unverified dates in the note's subject, duplicate records under new labels and skipped facts the owner never saw (27 Nov); facts listed as "not seen" although the page still stated them, the same day under another quote counted as a change, a candidate the planner dropped without a word, and a calendar UID that changed with each version (28 Nov). Those runs were removed with `git rm` and stay in the history (the last pair in `7eaec68`).

## Play them back without a key

```bash
desk replay examples/real_run/traces/20261128T074208Z-c09f.jsonl --no-monitor
desk replay examples/real_run/traces/20261128T074249Z-5cc4.jsonl --no-monitor
```

Each one rebuilds its library versions from the trace (36 and 5) with every network connection blocked in code, and ends `run ended DONE · network attempts refused: 0`. Add `--rerun` and the current code runs again on the recorded pages and answers, offline: `rerun check: 36 of 36` and `5 of 5 records match`. The recordings are there so that the model's answers can be read.
