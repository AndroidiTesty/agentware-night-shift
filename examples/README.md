# A real run on real public pages

Everything else in this repository runs on invented fixtures or on the Trap Pack. This folder is one live run over six real public pages with deadlines between December 2026 and March 2027, exactly as the agent wrote it, and our check of its output against the pages.

- **When:** 27 November 2026, 19:56:25 to 19:56:57 UTC (32 seconds).
- **Model:** `claude-sonnet-5-5` for planning and extraction (named on every `cost` line of the trace; the `run_start` line says `"model": ""` because of a bug in `RecordingLLM`, fixed after this run).
- **Cost:** $0.1370, 77,448 tokens (73,192 in, 4,256 out), 14 planner steps, cap `--max-usd 0.6`.
- **Command:** `desk run --sources examples/real_sources.json --out examples/real_run --record examples/real_run/recorded.json --no-monitor --max-usd 0.6`
- **Files:** [real_sources.json](real_sources.json) (the list), `real_run/runs/<run>/brief.md`, `deadlines.ics`, `questions/<run>.md`, `outbox/<run>-1.eml`, `library/library.jsonl`, `traces/<run>.jsonl`, and `recorded.json` (every model answer).

## The sources

We checked each host's `robots.txt` by hand before listing it; none of the six disallows the page. The agent checks `robots.txt` again itself and uses GET only, with no login.

| id | page | what it is | result |
|---|---|---|---|
| `agentware-brief` | agentwarehack.com/brief/ | this hackathon's brief | read |
| `ai-weather-quest` | aiweatherquest.ecmwf.int/competition-structure/ | ECMWF forecasting contest, 2026-27 periods | read |
| `itch-jams` | itch.io/jams | listing of game jams, marked `aggregator` | read |
| `esa-lunar-x-view` | kelvins.esa.int/lunar-x-view/rules/ | ESA contest, ends 31 March 2027 | **not read**: `robots.txt` answers with a redirect, and the agent does not fetch when it cannot read `robots.txt` |
| `neurips-predictive-eval` | aims.stanford.edu/competition | NeurIPS 2026 competition | **not read**: the page redirects (308) to another host, which is not on the list, so the redirect is blocked |
| `qnx-hackathon` | qnx.devpost.com | QNX hackathon, deadline 15 Dec 2026 | **not read**: HTTP 403. Devpost answers our Python client with 403 (curl gets the page); we did not try to get around it |

Three of six pages loaded. The three refusals are the agent's rules working as written, not crashes, and they are listed under "Sources skipped" in the brief. They also show the cost of those rules on the real web: a page you list may simply not be read.

## What the agent found

12 verified records, 4 unverified, 1 question, 8 calendar entries, 1 note in the outbox.

- **itch-jams (4 deadlines, verified):** Metroidvania Month Finale 2026-12-16 03:00 UTC, Month of Horror #3 2026-12-21 08:59 UTC, #bitsyjam 100 2027-01-24 07:59:59 UTC, LSDJAM 2026 2027-03-01 00:00 UTC.
- **ai-weather-quest (2 verified):** the DJF 2026 forecast period, 2026-11-12 to 2027-02-04.
- **agentware-brief (6 verified, 4 unverified):** verified the Keenable code (until 30 Nov, Pacific time), the Solari offer (until 4 Dec), team size 1 to 4, anyone from any country, every builder registers, entry is free. Unverified: code freeze 30 Nov 18:00 UTC, Treg opt-in 28 Nov, Near Miss write-ups 7 Dec 18:00 UTC, winners 11 Dec.

## Our check against the pages

We opened all three pages that loaded (the same day, a few minutes after the run) and compared every record.

**What is right.** All 12 verified values match their pages. The four itch.io dates belong to the jams they are labelled with (we matched each title to its line on the page). The weather period is quoted exactly. The four unverified Agentware values are also right: the brief says 30 Nov 18:00 UTC, 28 Nov, 7 Dec 18:00 UTC and 11 Dec.

**What is wrong or missing.**

1. **The most important date of the brief is not in the calendar.** The page has a timeline table where the date and the event are separate lines ("Nov 30, 18:00" / "Code freeze. Submissions due."). The model quoted only the event line, so `verify_quote` found no date in the quote and marked it unverified. That is the check doing its job, but the page also says it in one sentence the model could have quoted ("Submissions are due at code freeze, November 30 at 18:00 UTC."). The agent asked the owner to confirm instead. Correct values, lost to a quote choice.
2. **The planner put unverified dates in the note's subject.** The outbox note's subject line names "submission Nov 30" and "Treg opt-in Nov 28", which never passed the check; the body lists only the two verified ones. This broke our own rule that no unverified date is stated. Fixed after this run: the subject is now built in code from counts (`tests/test_runner.py::test_note_subject_is_built_in_code_not_taken_from_the_caller`). The committed `.eml` is kept as the run wrote it.
3. **Missed:** the next weather period, MAM 2027 (11 Feb to 6 May 2027), on the same page; and three itch.io jams that show only a start date and length, not a closing date (7dfps, PROCJAM, MFG Gambler's Jam).
4. **Labels are loose.** The start of the weather forecast period (12 Nov 2026, already past) is stored as a "deadline". The Keenable and Solari dates are partner offers, not contest deadlines; they are true, but an owner tracking contests would not call them deadlines.
5. **What the check cannot prove.** A quote like "Submission closes in 2026-12-16T03:00:00Z" is on the page and states the date, but it does not contain the jam's name. That the date belongs to "Metroidvania Month Finale" comes from the model; we confirmed it by hand, the code did not.

**Count.** 12 of 12 verified values match the source; 4 of 4 unverified values would also have been right; 1 wrong statement reached an output (the note subject, fixed); 1 period and 3 start dates missed; 3 of 6 sources not read.

## Play it back without a key

```bash
desk replay examples/real_run/traces/20261127T195623Z-b0aa.jsonl --no-monitor
```

It rebuilds the 16 library versions from the trace with every network connection blocked in code and prints `run ended DONE · network attempts refused: 0`. The CLI has no option to re-run a live source list from `recorded.json` offline; the file is there so the model's answers can be read.
