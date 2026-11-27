# Leaving Deadline Desk running

Deadline Desk is meant to run unattended. There are two ways to start it on a
schedule. Both write `trigger: schedule` into the first line of every trace,
so a reader can tell scheduled runs from manual ones.

Every run is a complete, separate run. It gets its own run id and trace, the
same per-run caps (`--max-steps`, `--max-usd`), the policy and the kill switch.
A scheduled run never raises a cap that a person has set.

## 1. `desk watch` (one long-running process)

```sh
desk watch --every 6h --sources sources.json --out desk_out
```

- Runs once now, then again every 6 hours (`30s`, `15m`, `6h`, `1d`).
- Between runs it sleeps on the kill switch. `desk stop --out desk_out`, the S
  key in the monitor or a `desk_out/STOP` file ends the watch at once, and
  ends a run that is in progress at its next check.
- `--runs N` stops after N runs (useful for a trial).
- After a stop, nothing starts again until a person runs `desk resume --out desk_out`.
  That command clears the kill switch and writes a `human_input` line to
  `desk_out/traces/resume-*.jsonl`.

## 2. The system scheduler (one run per tick)

Use `desk run --trigger schedule`. It does one run and exits. Exit codes:
0 done, 3 stopped (kill switch or cap), 1 error, 2 bad arguments or missing key.

### cron (Linux, macOS)

```cron
# every day at 07:00; the key comes from the environment, never from this file
0 7 * * * cd /path/to/agentware-night-shift && . .venv/bin/activate && \
  desk run --trigger schedule --sources sources.json --out desk_out --no-monitor \
  >> desk_out/cron.log 2>&1
```

### Windows Task Scheduler

```bat
schtasks /Create /TN "DeadlineDesk" /SC DAILY /ST 07:00 ^
  /TR "cmd /c cd /d C:\path\to\agentware-night-shift && .venv\Scripts\desk.exe run --trigger schedule --sources sources.json --out desk_out --no-monitor >> desk_out\task.log 2>&1"
```

Set `ANTHROPIC_API_KEY` as a user environment variable for the account that
runs the task. Do not put it in the task's command line.

To pause the schedule without deleting it, run `desk stop --out desk_out`.
Each scheduled run then exits with code 3 and the message
"stopped ... To run again: desk resume --out desk_out".
