# A real agent, run twice on real public pages

Everything else in this repository runs on invented fixtures or on the Trap Pack. This folder holds two live runs, one straight after the other, over six real public pages with deadlines between November 2026 and November 2027. Both runs wrote into the same output folder, as an agent left running would. The outputs are exactly as the agent wrote them, followed by our own check against the pages. The question this folder answers: **does the second run over unchanged pages duplicate anything?** No record exists twice. Run 2 added two new records (a fact run 1 had extracted and then dropped, and a rule run 1 had folded into another record) and seven new versions of records it already had, each one the same fact quoted or phrased again.

| | Run 1 | Run 2 |
|---|---|---|
| run id | `20261128T071943Z-12b5` | `20261128T072025Z-9922` |
| when (UTC) | 28 Nov, 07:19:49 to 07:20:24 (35 s) | 28 Nov, 07:20:28 to 07:21:02 (34 s) |
| model | `claude-sonnet-5-5` | `claude-sonnet-5-5` |
| cost | $0.1730, 85,613 tokens, 14 steps | $0.1496, 79,598 tokens, 14 steps |
| cap | `--max-usd 0.30` | `--max-usd 0.30` |
| pages read | 4 of 6 | 4 of 6 |
| new library versions | 35 (35 new records: 33 verified, 2 skipped) | 9 (2 new records, 7 new versions of existing records) |
| "Changes in this run" in the brief | first run | 5 entries, all the same day or the same rule quoted again (see below) |
| calendar entries / note | 8 / 3 deadlines in the next 14 days | the same 8 / the same 3 |
| model answers | `recorded_run1.json` | `recorded_run2.json` |

Command, from the repository root: `desk run --sources examples/real_sources.json --out examples/real_run --record examples/real_run/recorded_run<N>.json --no-monitor --max-usd 0.30`.

Both runs were made with the code of commit `ad16b6b`. Two commits after it change what these outputs would say, and both came from reading these runs; they are named where they matter below (`df50d70`: what counts as a change; `94e91cb`: a candidate the planner drops). Everything else in these files is what the current code writes.

## The sources

We checked each host's `robots.txt` by hand before listing it, and none of the six disallows the page. The agent checks `robots.txt` again itself and uses GET only, with no login.

| id | page | what it is | result (both runs) |
|---|---|---|---|
| `agentware-brief` | agentwarehack.com/brief/ | this hackathon's brief | read |
| `ai-weather-quest` | aiweatherquest.ecmwf.int/competition-structure/ | ECMWF forecasting contest, 2026-27 periods | read |
| `esa-lunar-x-view` | kelvins.esa.int/lunar-x-view/rules/ | ESA contest, ends 31 March 2027 | read. Its `robots.txt` redirects to `/robots.txt/` on the same host, which the agent follows |
| `itch-jams` | itch.io/jams | listing of game jams, marked `aggregator` | read |
| `neurips-predictive-eval` | aims.stanford.edu/competition | NeurIPS 2026 competition | **not read**: 308 to `competition.measurementdb.org`, which is not on the list. This is intended: a redirect off the list stays blocked |
| `qnx-hackathon` | qnx.devpost.com | QNX hackathon, deadline 15 Dec 2026 | **not read**: HTTP 403 to the agent. The same minute, curl got the page with status 200, even with a Python client's User-Agent; we do not know what Devpost keys on, and we do not get around it |

## How the second run avoids duplicates

The model names each fact in its own words, and those words change from run to run. A record's id is not built from that label alone. Before anything is stored, code (`library.resolve_ids`, no model) maps each fact to the stored record of the same source that states it. The rules, in order: same value and same quote; the id the label gives already exists; exactly one remaining record with the same value and date kind; or exactly one with the same quote shape, meaning numbers and month names masked, which is how a moved date is found. The `matched` lines in run 2's trace show where a new label was mapped to a stored record.

**What run 2 wrote, and why:**

- **2 new records.** `SON 2026 forecast period start` (13 Aug 2026): run 1's model extracted it, but run 1's planner never checked, kept or skipped it, so it was dropped without a word in the brief. Since `94e91cb` such a candidate is listed under "Left out by the planner" with the reason "the planner neither checked, kept nor skipped it" (`tests/test_planner.py::test_candidate_the_planner_did_nothing_with_is_listed_as_left_out`); run 1's committed brief was written before that and does not list it. `nationality restrictions` (ESA): run 1 had folded "no nationality restrictions" into the value of another record ("who may participate"), whose quote does not say it; run 2 stored it as its own rule with its own quote.
- **7 new versions of the same facts.** Five dates on the same day under another quote from the same page (kickoff 27 Nov 18:00 UTC, Treg opt-in 28 Nov, Solari 4 Dec, judging start 30 Nov, and Keenable 30 Nov read once as a date and once as 23:59:59 Pacific time from "until the end of November 30, Pacific time"), and two text values from a longer or shorter cut of one sentence ("Is it free? Yes. Entering…" against "Yes. Entering…"; the ESA rule on AI agents). Versions are append-only, so each one is history, not a duplicate.
- **What the brief and the trace call them.** Run 2's brief lists five of these under "Changes in this run" (for example "2026-11-28 -> 2026-11-28"), and its trace has four `changed` lines and two `reworded` ones, so `desk replay` of run 2 shows CHANGED labels. That was the rule at `ad16b6b`: a date without a time was not read as a date, and any other quote counted as a change. Since `df50d70` a date on the same day, or a longer or shorter cut of the same quote, is `reworded`, and all seven are (`tests/test_outputs.py::test_same_day_requotes_and_longer_cuts_from_the_live_run_are_reworded_not_changes` uses the quotes of this run). The calendar gave Treg's entry a new UID with its new version, so importing both runs' files into one calendar would show that deadline twice; that is open (the fix is one UID per record with a sequence number, held back until these runs are recorded again).

**What it would have done.** These behaviours have tests on a local page: a second run with different labels adds no record (`tests/test_runner.py::test_second_run_with_other_labels_over_an_unchanged_page_adds_no_record`); a moved date under another label becomes a new version of the same record (`::test_moved_date_under_another_label_is_a_new_version_of_the_same_record`); a fact that the page no longer states is listed under "Not seen in latest run" and leaves the calendar and the note (`::test_record_gone_from_the_page_is_marked_and_leaves_the_calendar`), while a fact the model just did not name again on an unchanged page stays (`::test_fact_the_model_did_not_name_again_on_an_unchanged_page_is_not_gone`). Neither live run had a record vanish from a page.

## Our check against the pages

We downloaded the four pages that loaded on 28 Nov at 07:23 UTC, two minutes after run 2, and looked up the quote of every one of the 44 versions in the page text and read its value against it. **All 44 quotes are on their pages, and every date and amount matches its quote.** They cover:

- **agentware-brief:** submission 30 Nov 18:00 UTC, Treg opt-in 28 Nov and Near Miss write-ups 7 Dec 18:00 UTC (kind `deadline`; the timeline says "All times are UTC"); kickoff 27 Nov 18:00 UTC; winners 11 Dec; judging 30 Nov to 10 Dec (stored as skipped); the Keenable, Solari and Rack'Em offers; entry is free; who can enter; Rack'Em is for builders in India.
- **ai-weather-quest:** the start and end of all five 2026-27 forecast periods (kind `period`) and the rule that a team can join any period. Four of the starts are starts of a range that writes its year once, at the end ("13th May – 5th August 2027"); the code gives the start that year (`desk.verify.year_from_range`), and this is the first live run where that held.
- **esa-lunar-x-view:** start 1 Nov 2026 and end 31 Mar 2027 ("Nov. 1, 2026, midnight UTC", "March 31, 2027, midnight UTC" under "Timeline"); four eligibility rules, among them that AI agents may enter only with a human companion who takes full responsibility.
- **itch-jams:** four closing dates (kind `deadline`) and three start dates (kind `start`). We matched each jam's title to its line on the page.

**Requoting on the live page.** In run 1 the model first quoted two lines without their date (kickoff, Treg); the requote step asked once, the model returned a sentence from the same page that contains the date, and code verified it (`requote` lines in run 1's trace).

**What is still wrong or missing:**

- **A free-text value can say more than its quote.** "who can enter" is stored as "Anyone from any country; teams of 1 to 4; every member must register" with the quote "Anyone, from any country. Students and professionals alike."; ESA's "who may participate" adds "no nationality restrictions" to a quote that does not say it. Both additions are true on the page, in other sentences. Code checks that a quote states its date, year, time or amount; it does not check free text, so the owner should read the quote, not only the value.
- **The model missed facts.** Neither run extracted the brief's rule for entrants under 18 ("a parent or guardian confirms consent by email"). Neither run extracted the partner workshops and demos, the 17 Dec roast or the akta.pro renewal price, which an earlier run of the same day did extract (and skipped as off the subject). What the model extracts varies between runs.
- **The planner dropped one fact without a reason in run 1** (SON 2026 period start, above) and skipped the judging period as "judging window duplicates", which it is not. Both are visible: the skip in the brief with that reason, the drop now under "Left out" in new runs.
- **One date is ambiguous.** "March 31, 2027, midnight UTC" is stored as 2027-03-31T00:00Z. That is the literal reading, but the organiser may mean the end of that day.
- **What the check cannot prove.** A quote like "Submission closes in 2026-12-16T03:00:00Z" contains no jam name. Which jam it belongs to comes from the model. We confirmed it by hand; the code did not.
- **Not read:** NeurIPS (redirect to another host) and QNX (403).

## Earlier runs

Two live runs earlier on 28 Nov (07:15 and 07:16 UTC, $0.1870 and $0.1573, same command, code of `36d5f74`) were not committed. Their run 2 listed four facts as "Not seen in latest run" although the page still stated them, because the model had not named them again; that is fixed in `ad16b6b` (a record is gone only when its quote is gone from the page), and the two runs above were made after it. Before that, two live runs on 27 Nov (`20261127T202307Z-cce3` and `20261127T202355Z-e1a8`) were committed here, and two more in `e9c7b99` and `dabb70a`; they found the problems fixed since (a missing submission date, periods and offers counted as deadlines, a skipped `robots.txt` redirect, unverified dates in the note's subject, duplicate records under new labels, skipped facts the owner never saw). They were removed with `git rm` and stay in the history.

## Play them back without a key

```bash
desk replay examples/real_run/traces/20261128T071943Z-12b5.jsonl --no-monitor
desk replay examples/real_run/traces/20261128T072025Z-9922.jsonl --no-monitor
```

Each one rebuilds its library versions from the trace (35 and 9) with every network connection blocked in code, and ends `run ended DONE · network attempts refused: 0`. The CLI has no option to re-run a live source list offline from the recorded answers. The recordings are there so that the model's answers can be read.
