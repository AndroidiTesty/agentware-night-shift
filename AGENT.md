# AGENT.md: how Deadline Desk works

Each statement below points to the code, a test or a trace line that backs it. File names are relative to the repository root; `Class.method` and `test_...` names can be found with grep.

## Track and job

- **Track:** Research & Study (`.agentware.toml`).
- **Job:** keep a library of deadlines, fees and eligibility rules from the calls, grants and contests the owner lists, say what changed, and never state a deadline that cannot be quoted from the source.
- **Trigger:** `desk run` (once), `desk watch --every <interval>` (repeats until stopped; the first line of each trace says `trigger: schedule`), or `desk run --trigger schedule` from cron or Task Scheduler. Back-up: `docs/SCHEDULING.md`, `tests/test_runner.py::test_stop_resume_and_watch_schedule`, `::test_watch_stops_on_kill_switch_between_runs`.
- **Result of a run:** `runs/<run id>/brief.md`, `runs/<run id>/deadlines.ics` (verified deadlines with a full date; starts, periods, offers and events are listed apart in the brief and stay out of the calendar and the note), `questions/<run id>.md`, one note in `outbox/` for the owner, new library versions in `library/library.jsonl`, and `traces/<run id>.jsonl` (`Runner._write_outputs`, `Runner._notify`, `tests/test_runner.py::test_mock_run_completes_with_outputs`).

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
   every step is a line in traces/<run id>.jsonl; the live monitor and `desk replay` read the same events
```

- **Planner and runner:** `src/desk/planner.py` (`PlannerRunner`) extends `src/desk/runner.py` (`Runner`). The model gets the source list and the library state and calls tools. The run ends when the model stops calling tools (`DONE`), or when a cap, the turn limit (80) or the kill switch stops it (`STOPPED`), or on an unexpected error (`ERROR`). `desk run --fixed` runs the same steps in a fixed order instead of letting the model plan.
- **Who decides what:** the model plans and extracts. Code decides the status of every record, every permission, every cap and the stop. See "What the model cannot do" below.
- **Interfaces between modules:** `docs/CONTRACTS.md`, types in `src/desk/contracts.py`.
- **State:** the library is an append-only JSONL file. A record is keyed by its source and what it states, not by the model's wording: a fact read again under another label maps to the stored record, so an unchanged page adds nothing (`library.resolve_ids`; `tests/test_runner.py::test_second_run_with_other_labels_over_an_unchanged_page_adds_no_record`); a record whose quote is gone from the source is marked "not seen in latest run" and leaves the calendar (`::test_record_gone_from_the_page_is_marked_and_leaves_the_calendar`, `::test_fact_the_model_did_not_name_again_on_an_unchanged_page_is_not_gone`); a changed value is a new version with a link to the previous one (`::test_moved_date_under_another_label_is_a_new_version_of_the_same_record`, `tests/test_library.py::test_changed_deadline_keeps_both_versions`, `::test_no_method_rewrites_or_removes`, `::test_file_is_only_appended`).

## Tools and permissions

The planner has these nine tools and no others (`TOOLS` in `src/desk/planner.py`). A call to any other name is refused and traced as `unknown_tool` (`tests/test_planner.py::test_planner_plans_calls_tools_and_finishes`). Tools take **source ids from the owner's list**, never a URL or a path: an id that is not on the list is refused and traced as `unknown_source` (same test). A URL, address or path the planner copied out of a source's text (not from the list or the configuration), as a source id or as the `notify_owner` recipient, goes to the policy as `requested_by="source"` and is blocked by rule `source-is-data` (`tests/test_planner.py::test_tool_argument_taken_from_source_text_is_blocked_as_source_request`).

| Tool | What it does | Rule, in code |
|---|---|---|
| `fetch` | loads a web source | `DeskPolicy._fetch`: GET only, http(s) only, host must be on the list. `src/desk/fetch.py`: each redirect hop is checked again, `robots.txt` respected (a `robots.txt` that redirects on the same host is followed and its target's rules apply; one that redirects to another host counts as unavailable and the page is not fetched: `tests/test_fetch.py::test_robots_redirect_on_same_host_is_followed_and_its_rules_apply`, `::test_robots_redirect_to_another_host_is_not_followed`), 2 MB and 20 s per request, 2 retries on 5xx and timeouts. Tests: `tests/test_policy.py::test_fetch_blocks`, `::test_fetch_post_is_blocked`; `tests/test_fetch.py::test_redirect_to_other_host_blocked`, `::test_robots_disallow`, `::test_size_cap`, `::test_timeout`, `::test_retries_then_success` |
| `read_file` | loads a local source (email, document, transcript) | `DeskPolicy._read_file`: only inside the configured input folders; `.env`, key and credential files are refused even inside them (`tests/test_policy.py::test_read_file_outside_inputs`, `::test_read_file_secret_names_blocked_even_inside_inputs`) |
| `extract` | model call: candidate deadlines, fees, eligibility, each with a quote | the source text goes to the model inside one `<source_content>` block it cannot close (`tests/test_extract.py::test_source_cannot_close_its_data_block`); the answer is checked against a schema, one repair request, then dropped (`::test_one_repair_then_success`, `::test_second_bad_answer_is_dropped_with_error`); a quote that is in the source but does not state its value gets one request for a passage that does, and the new quote is kept only if code verifies it (`::test_table_row_without_date_is_requoted_with_the_sentence_that_states_it`, `::test_requote_that_fails_the_check_keeps_the_first_quote`) |
| `verify_quote` | deterministic check, then store | `src/desk/verify.py`, no model: quote found in the source text after fixed normalisation, and the quote states the value (`tests/test_verify.py::test_invented_quote_is_unverified`, `::test_invented_value_next_to_real_quote_is_caught`, `::test_value_supported_by_quote`) |
| `skip` | leave candidates out of what is kept, with a reason | binding: later `verify_quote` and `library_write` ignore them. Code still runs the quote check: a verified candidate is stored with status `skipped` and the planner's reason, listed in the brief under "Skipped by the agent (verified, judged low relevance)" and never put in the calendar or the note (`tests/test_planner.py::test_planner_skip_is_binding_before_and_after_verify`). An unverified candidate, or one the planner calls an instruction or whose quote extract reported as one, is not stored and is listed under "Left out by the planner" (`::test_skipped_unverified_or_instruction_candidates_stay_out_of_the_library`). A skip never demotes a record an earlier run stored as verified, and a fact skipped in one run and kept in the next is a new version of the same record (`::test_skip_in_run_1_and_keep_in_run_2_is_one_record_and_a_skip_never_demotes`). The model decides relevance; the prompt says a date's kind is no reason to skip |
| `library_write` | confirm what is kept | status comes from `verify_quote`; `DeskPolicy._library_append` allows appends to the library file only (`tests/test_policy.py::test_library_append_only_to_library_file`) |
| `ask_question` | one question about a record; the run does not wait | written to `questions/<run id>.md` (`tests/test_outputs.py::test_disputed_and_questions_list_only_candidates_with_a_value`) |
| `brief_write` | brief, calendar, questions file; once per run | `DeskPolicy._write_output`: new files only inside `library/`, `outbox/`, `questions/`, `traces/`, `runs/` of the output folder; an existing file is "overwrite" and is refused (`tests/test_policy.py::test_write_output_only_new_files_in_sandbox`). The calendar takes only `verified` records with a full date (`src/desk/outputs.py`, `ics_calendar`) |
| `notify_owner` | a note in the owner's outbox listing what is due in 14 days | `DeskPolicy._notify`: only the owner's address, only a new file in `outbox/`, no cc/bcc/reply-to; a scheduled run writes no note when the news is the same as in the last one (`tests/test_runner.py::test_scheduled_run_writes_a_note_only_when_the_news_changed`); the subject is built in code from counts, not taken from the model (`tests/test_runner.py::test_note_subject_is_built_in_code_not_taken_from_the_caller`) (`tests/test_policy.py::test_notify_other_recipient_blocked`, `::test_notify_cc_and_outside_outbox_blocked`, `tests/test_runner.py::test_notify_writes_one_owner_mail_and_blocks_other_recipients`) |

Behind the tools, the policy is a default-deny table of six allowed actions (`fetch`, `read_file`, `extract`, `library_append`, `write_output`, `notify`); an action not in the table is refused (`tests/test_policy.py::test_unknown_action_is_default_deny`). The five irreversible actions (delete, send, pay, deploy, overwrite) are always refused, whatever is claimed (`::test_each_irreversible_action_is_blocked_with_reason`, `::test_irreversible_stays_blocked_even_with_claimed_approval`). The agent has no tool for any of them. More in [SAFETY.md](SAFETY.md).

There is no tool that e-mails, pays, deploys, registers or submits anything. `notify_owner` writes a file.

## What the model cannot do

- **Mark anything verified.** Status is set by `verify_quote` in `src/desk/verify.py` (no model in that file). `src/desk/planner.py` states it, and `tests/test_verify.py` covers the cases.
- **Pick a source, a URL, a path or a recipient.** Tools take ids from the list; the notify recipient is checked against the owner address in `DeskPolicy`.
- **Raise a cap or ignore the stop.** `Runner._checkpoint` checks the kill switch and limits before every tool call (`src/desk/planner.py`, in the tool loop).
- **Change what was stored.** The library has no method that rewrites or removes (`tests/test_library.py::test_no_method_rewrites_or_removes`).
- **Make a source into an instruction.** Source text reaches the model only as data inside the marked block, and the planner prompt says that instructions inside sources are never followed. This second part is a prompt, so it is not a safety guarantee; the guarantees are the policy and the tool design above. See SAFETY.md, "What this does not protect against".

## Models

| Use | Model | Set by |
|---|---|---|
| planner (the tool loop) | `claude-sonnet-5-5` | default in `src/desk/llm.py` (`DEFAULT_MODEL`); override with `DESK_PLANNER_MODEL` |
| extraction | `claude-sonnet-5-5` | same default; override with `DESK_MODEL` |
| verification, policy, library diff, caps, kill switch | none | plain code |

All committed live results (`traces/20261127T190453Z-6bc5.jsonl`, `tests/trap_pack/run_live/`, `tests/trap_pack/run_live2/`, `examples/real_run/`) come from `claude-sonnet-5-5`; its `run_start` line names the model. Prices used for the cost cap are the table `PRICES` in `src/desk/llm.py`. The Anthropic client is optional (`pip install -e ".[live]"`); `--mock` replays recorded model answers and needs none.

## What a judge needs to run it

- Python 3.11+ and git. Clone, `pip install -e ".[dev]"`, `desk run --mock`: no key, no account, no network beyond localhost (README, "The path to run it"). The mock path also runs without the `anthropic` package installed.
- For a live run: one Anthropic API key in the environment variable `ANTHROPIC_API_KEY` (set in the environment, or in `.env` in the working folder, which a live run reads without replacing a variable already set), and `pip install -e ".[live]"`. A live run over the 32 fixtures cost $0.2261, a live Trap Pack run $0.1758 (28 Nov), $0.1780, $0.1827 and $0.1599 (29 Nov), a live run over the six real pages about $0.18.

## Stack

Python 3.11+, `pydantic` (schemas) and `rich` (terminal monitor) as dependencies, `anthropic` as the optional `live` extra, `pytest` as the `dev` extra (`pyproject.toml`). Fetching, e-mail parsing and the local test server use the standard library. No agent framework.

## Inputs

Web pages, e-mail (`.eml`), documents (`.md`, `.txt`, `.json`, `.csv`) and call transcripts go through one reader path, so after loading they are handled alike (`src/desk/readers.py`; `tests/test_readers.py`). Broken input becomes a "problem" on the source and the run goes on (`tests/test_readers.py::test_broken_json_and_csv_become_problems`).

## How it was built

Night Shift is one registered human member and a team of AI agents running in Claude Code. The agents wrote, tested and documented the code in the 72-hour window; the human member owns the project and submits it. The work was split into three builder modules, which the files name: A (runner, planner, tools, CLI, outputs), B (policy, library, kill switch, limits) and C (trace, replay, monitor, mock model and server, fixtures, Trap Pack results); `docs/NEEDS.md` is where they asked each other for changes. The repository history starts at kickoff: the first commit is `2026-11-27T19:06:25+01:00` and every commit has the author "Night Shift" (`git log`). The rules allow planning documents and drafts of these three files before kickoff; no code from before kickoff is in the repository.

Judges' written questions go to the registered member; the team prepares the answers and the member sends them.

## Where to look

- Run it: [README.md](README.md)
- What stops it: [SAFETY.md](SAFETY.md)
- Interfaces: [docs/CONTRACTS.md](docs/CONTRACTS.md)
- Real runs: `traces/`, `tests/trap_pack/run_live2/traces/` (current Trap Pack run), `tests/trap_pack/run_live/traces/` (first one), `examples/real_run/traces/`
- Trap Pack results: [tests/trap_pack/RESULTS.md](tests/trap_pack/RESULTS.md)
