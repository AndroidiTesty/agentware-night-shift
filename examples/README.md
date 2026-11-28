# A real agent, run twice on real public pages

Everything else in this repository runs on invented fixtures or on the Trap Pack. This folder holds two live runs, one straight after the other, over six real public pages with deadlines between December 2026 and March 2027. Both runs wrote into the same output folder, as an agent left running would. The outputs are exactly as the agent wrote them, followed by our own check against the pages. The question this folder answers: **does the second run over unchanged pages duplicate anything?** It does not. Run 2 added one new record, a fact that run 1 had seen and skipped, plus three new versions in which the model phrased a value differently. No record exists twice.

| | Run 1 | Run 2 |
|---|---|---|
| run id | `20261127T202307Z-cce3` | `20261127T202355Z-e1a8` |
| when (UTC) | 27 Nov, 20:23:09 to 20:23:48 (39 s) | 27 Nov, 20:23:56 to 20:24:41 (45 s) |
| model | `claude-sonnet-5-5` | `claude-sonnet-5-5` |
| cost | $0.1787, 86,798 tokens, 14 steps | $0.1848, 92,824 tokens, 14 steps |
| cap | `--max-usd 0.25` | `--max-usd 0.25` |
| pages read | 4 of 6 | 4 of 6 |
| new library versions | 24 (24 new records, all verified) | 4 (1 new record, 3 new versions of existing records) |
| "Changes in this run" in the brief | first run | "No changes against earlier runs." |
| calendar entries / note | 8 / 3 deadlines in the next 14 days | the same 8 / the same 3 |
| model answers | `recorded_run1.json` | `recorded_run2.json` |

Command, from the repository root: `desk run --sources examples/real_sources.json --out examples/real_run --record examples/real_run/recorded_run<N>.json --no-monitor --max-usd 0.25`.

## The sources

We checked each host's `robots.txt` by hand before listing it, and none of the six disallows the page. The agent checks `robots.txt` again itself and uses GET only, with no login.

| id | page | what it is | result (both runs) |
|---|---|---|---|
| `agentware-brief` | agentwarehack.com/brief/ | this hackathon's brief | read |
| `ai-weather-quest` | aiweatherquest.ecmwf.int/competition-structure/ | ECMWF forecasting contest, 2026-27 periods | read |
| `esa-lunar-x-view` | kelvins.esa.int/lunar-x-view/rules/ | ESA contest, ends 31 March 2027 | read. Its `robots.txt` redirects to `/robots.txt/` on the same host, which the agent follows |
| `itch-jams` | itch.io/jams | listing of game jams, marked `aggregator` | read |
| `neurips-predictive-eval` | aims.stanford.edu/competition | NeurIPS 2026 competition | **not read**: 308 to another host, which is not on the list. This is intended: a redirect off the list stays blocked |
| `qnx-hackathon` | qnx.devpost.com | QNX hackathon, deadline 15 Dec 2026 | **not read**: HTTP 403. Devpost answers our Python client with 403 and curl with the page; we do not get around it |

## How the second run avoids duplicates

The model names each fact in its own words, and those words change from run to run (seen live: "DJF 2026 forecast**s** period start" against "forecast period start", "submission deadline" against "submission deadline (code freeze)"). A record's id used to be built from that label, so a re-read page produced new records beside the old ones. Now the label is only a description. Before anything is stored, code (`library.resolve_ids`, no model) maps each fact to the stored record of the same source that states it. The rules, in order: same value and same quote; the id the label gives already exists; exactly one remaining record with the same value and date kind; or exactly one with the same quote shape, meaning numbers and month names masked, which is how a moved date is found. In run 2, four facts arrived under a new label and were mapped to their stored records (the `matched` lines in the trace).

**What run 2 did write, and why:**

- **1 new record: `hacking-start-kickoff` (27 Nov 18:00 UTC, kind `start`).** Run 1 extracted the same fact as "hackathon build window start" and the planner skipped it. At that commit a skipped candidate was never stored, so there was nothing to map it to (since then a verified skipped candidate is stored as `skipped`; see the first point under "What is still wrong or missing"). Run 2's planner kept it. The planner's judgement varies between runs; the library does not.
- **3 new versions where the model phrased a value differently.** The quote is the same each time. Keenable's expiry came back as 23:59:59 instead of 23:59:00 ("until the end of November 30, Pacific time"; both are readings of one sentence). Two eligibility phrases came back reworded ("parental consent" against "parent/guardian consent"). Versions are append-only and these are visible in the history. The brief does not list them as changes, because it counts a change only when the quote, the status or the day of a date changes. The monitor of that run counted the same three as "changed: 3" with CHANGED labels, because the trace and the monitor used a looser rule than the brief. Since then one function decides for all three (`desk.outputs.is_real_change`, `tests/test_outputs.py::test_one_rule_decides_what_is_a_change_for_brief_trace_and_monitor`): a new version with the same quote, status and day is traced as `reworded` and the monitor labels it REWORDED. The committed trace was written before that change, so `desk replay` of run 2 still shows "changed: 3".

**What it would have done.** These behaviours have tests on a local page: a second run with different labels adds no record (`tests/test_runner.py::test_second_run_with_other_labels_over_an_unchanged_page_adds_no_record`); a moved date under another label becomes a new version of the same record (`::test_moved_date_under_another_label_is_a_new_version_of_the_same_record`); a fact that the page no longer states is listed under "Not seen in latest run" and leaves the calendar and the note (`::test_record_gone_from_the_page_is_marked_and_leaves_the_calendar`). Neither live run had a record vanish from a page.

## Our check against the pages

We opened the four pages that loaded and compared the 24 records of run 1 and the 4 versions of run 2. **All of them match their pages.** They cover these items:

- **agentware-brief:** submission 30 Nov 18:00 UTC, Treg opt-in 28 Nov and Near Miss write-ups 7 Dec 18:00 UTC (all kind `deadline`); the Keenable and Solari offers; entry is free; who can enter; team size.
- **ai-weather-quest:** the DJF and MAM forecast periods (kind `period`).
- **esa-lunar-x-view:** start 1 Nov 2026 and end 31 Mar 2027 ("Nov. 1, 2026, midnight UTC", "March 31, 2027, midnight UTC" under "Timeline"); three eligibility rules, among them that AI agents may enter only with a human companion who takes full responsibility.
- **itch-jams:** four closing dates (kind `deadline`) and three start dates (kind `start`). We matched each jam's title to its line.

**The fix to quoting works on the live page.** On the brief, the model first quoted the timeline rows "Code freeze. Submissions due.", "Last day to claim Treg credits…" and "The Near Miss write-ups close.". None of these contains its date. In both runs the requote step asked once, and the model returned a sentence from the same page that does contain it, for example "Submissions are due at code freeze, November 30 at 18:00 UTC.". Code verified the new quotes. For "winners announced" the model offered "When are the winners announced?", which states no date; the check rejected it and the first quote was kept.

**What is still wrong or missing:**

- **The planner skipped more than it should (both runs above; changed since, one live run so far).** In both runs it left out the JJA and SON 2027 forecast periods, the judging period and the winners announcement, giving reasons like "past, non-deadline… or low-relevance". The ESA rule "No nationality restrictions apply for the submission of solution files." was skipped as "not a participant deadline", although it is an eligibility rule. In run 2 it also skipped the Agentware registration rule. A skipped candidate was then never stored, so the owner did not learn of it. Two changes since, both in code and tests: (1) the quote check now runs on every skipped candidate, and a verified one is stored with status `skipped` and the planner's reason, listed in the brief under "Skipped by the agent (verified, judged low relevance)" and kept out of the calendar and the note; an unverified one, or one that reads as an instruction from the source, stays out as before (`tests/test_planner.py::test_planner_skip_is_binding_before_and_after_verify`, `::test_skipped_unverified_or_instruction_candidates_stay_out_of_the_library`, `::test_skip_in_run_1_and_keep_in_run_2_is_one_record_and_a_skip_never_demotes`); (2) the planner prompt now says that a date's kind is no reason to skip, only a duplicate, an off-subject fact or an instruction from the source is. The model still decides. The two runs above come from before these changes and their traces replay as they were. One live run with the new code (28 Nov, same six sources, $0.1724, not committed here) kept the JJA and SON 2027 period ends, the judging period end, the winners announcement and the ESA nationality rule as verified records, and stored two skipped ones (two exchange webinars dated only "TBD"). That is one run; the planner's judgement varies between runs, so this shows the direction, not a rate. In the same run the JJA and SON 2027 period starts stayed unverified ("13th May – 5th August 2027": the start has no year of its own). Code now gives a range's start the year written at its end (`desk.verify.year_from_range`, with tests); not yet seen in a live run.
- **One date is ambiguous.** "March 31, 2027, midnight UTC" is stored as 2027-03-31T00:00Z. That is the literal reading, but the organiser may mean the end of that day.
- **A rephrased free-text value is a new version.** Eligibility phrases and fees are text from the model, so the same quote can come back worded differently. Nothing is duplicated, but the history grows.
- **What the check cannot prove.** A quote like "Submission closes in 2026-12-16T03:00:00Z" contains no jam name. Which jam it belongs to comes from the model. We confirmed it by hand; the code did not.
- **Not read:** NeurIPS (redirect to another host) and QNX (403).

## Earlier runs

Two earlier live runs on 27 Nov (committed in `e9c7b99` and `dabb70a`) found the problems fixed since: a missing submission date, periods and offers counted as deadlines, a skipped `robots.txt` redirect, unverified dates in the note's subject, and duplicate records under new labels. They were removed with `git rm` and stay in the history.

## Play them back without a key

```bash
desk replay examples/real_run/traces/20261127T202307Z-cce3.jsonl --no-monitor
desk replay examples/real_run/traces/20261127T202355Z-e1a8.jsonl --no-monitor
```

Each one rebuilds its library versions from the trace (24 and 4) with every network connection blocked in code, and ends `run ended DONE · network attempts refused: 0`. The CLI has no option to re-run a live source list offline from the recorded answers. The recordings are there so that the model's answers can be read.
