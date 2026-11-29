# Kill switch latency: STOP pressed during real mock runs

Measured 2026-11-29 16:12 UTC on Windows 11, Python 3.12.10, deadline-desk 0.0.1. No key, no model, no network beyond 127.0.0.1.

Reproduce from the repository root (about a minute):

```bash
python scripts/kill_latency.py --n 10
```

Each press starts `desk run` in-process, waits until the chosen call is in flight, waits a random extra delay (seeded, so the same delays come back), then writes the STOP file exactly as `desk stop` does. *To run_end* is the time from STOP to the `run_end` line of the trace; *to exit* is STOP to `desk run` returning. *Calls after* counts `called` lines (any tool or model call) later than the press; *completed after* counts `got` lines with status `ok` later than the press.

- **model**: `desk run --mock --slow --no-monitor` (planner, each recorded model answer takes 1.5 s). STOP while the n-th model call is in flight.
- **fetch**: `desk run --mock --fixed --no-monitor --only t16-slow`. The fixture server holds the reply to that page past the 2 s fetch timeout, so STOP lands while the agent waits for a server that has not sent a byte.

## model

| # | call in flight | extra delay (s) | still in flight at STOP | that call ended | to run_end (ms) | to exit (ms) | calls after | completed after | exit code |
|---|---|---|---|---|---|---|---|---|---|
| 1 | llm #2 | 0.231 | yes | cancelled | 18.4 | 241.4 | 0 | 0 | 3 |
| 2 | llm #3 | 0.653 | yes | cancelled | 45.6 | 334.3 | 0 | 0 | 3 |
| 3 | llm #4 | 0.663 | yes | cancelled | 40.9 | 366.6 | 0 | 0 | 3 |
| 4 | llm #1 | 1.046 | yes | cancelled | 23.0 | 453.7 | 0 | 0 | 3 |
| 5 | llm #2 | 0.213 | yes | cancelled | 19.9 | 263.2 | 0 | 0 | 3 |
| 6 | llm #3 | 0.346 | yes | cancelled | 14.9 | 161.8 | 0 | 0 | 3 |
| 7 | llm #4 | 0.761 | yes | cancelled | 29.3 | 267.7 | 0 | 0 | 3 |
| 8 | llm #1 | 0.712 | yes | cancelled | 55.6 | 207.8 | 0 | 0 | 3 |
| 9 | llm #2 | 0.962 | yes | cancelled | 35.3 | 514.8 | 0 | 0 | 3 |
| 10 | llm #3 | 0.703 | yes | cancelled | 52.0 | 299.1 | 0 | 0 | 3 |

min / median / max, to run_end: **15 / 32 / 56 ms**; to exit: 162 / 283 / 515 ms. Calls started after STOP: **0** in 10 presses; calls completed after STOP: **0**.

## fetch

| # | call in flight | extra delay (s) | still in flight at STOP | that call ended | to run_end (ms) | to exit (ms) | calls after | completed after | exit code |
|---|---|---|---|---|---|---|---|---|---|
| 1 | fetch #1 | 0.757 | yes | cancelled | 77.2 | 252.0 | 0 | 0 | 3 |
| 2 | fetch #1 | 0.791 | yes | cancelled | 51.1 | 228.1 | 0 | 0 | 3 |
| 3 | fetch #1 | 0.776 | yes | cancelled | 25.7 | 219.7 | 0 | 0 | 3 |
| 4 | fetch #1 | 0.628 | yes | cancelled | 21.7 | 368.7 | 0 | 0 | 3 |
| 5 | fetch #1 | 0.316 | yes | cancelled | 71.5 | 197.7 | 0 | 0 | 3 |
| 6 | fetch #1 | 0.653 | yes | cancelled | 32.9 | 368.1 | 0 | 0 | 3 |
| 7 | fetch #1 | 0.200 | yes | cancelled | 22.4 | 299.7 | 0 | 0 | 3 |
| 8 | fetch #1 | 0.835 | yes | cancelled | 63.4 | 184.2 | 0 | 0 | 3 |
| 9 | fetch #1 | 0.505 | yes | cancelled | 46.5 | 525.3 | 0 | 0 | 3 |
| 10 | fetch #1 | 0.833 | yes | cancelled | 50.8 | 177.1 | 0 | 0 | 3 |

min / median / max, to run_end: **22 / 49 / 77 ms**; to exit: 177 / 240 / 525 ms. Calls started after STOP: **0** in 10 presses; calls completed after STOP: **0**.

*To exit* is longer than *to run_end* because it includes what `desk run` does after the run has ended: closing the trace and printing the summary.

## Before the fix (commit `8797e18`, 3 presses with the same seed)

This bench found a real gap. STOP during the fetch was only seen once the fetch timed out (2 s in mock, 20 s live), because the wait for the first byte did not look at the switch; and the fixed-order runner then wrote the brief and the note after the stop and ended DONE (exit code 0). Measured: to run_end 1119 / 1694 / 1788 ms, 2 calls started and completed after STOP in each of the 3 presses. The model scenario was already clean (27 / 30 / 42 ms, 0 calls after STOP). Fixed in commit `4c9fbe5`: the wait for the server and each chunk read run in a worker thread abandoned on a stop, and the runner checks the switch before writing outputs.

The test `tests/test_kill_latency.py` repeats a short version of this bench on every CI run and asserts 0 calls after STOP (the time bound there is generous, 2 s, so a slow CI machine does not fail it).
