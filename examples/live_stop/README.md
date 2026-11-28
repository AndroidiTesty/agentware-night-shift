# A live run stopped in the middle of a model call

One live run over `examples/real_sources.json` (model `claude-sonnet-5-5`), stopped while a request to the API was in flight. The trace in `traces/` is exactly as the agent wrote it.

| | |
|---|---|
| run id | `20261128T082622Z-e338` (28 Nov 2026, 08:26 UTC) |
| command | `desk run --sources examples/real_sources.json --out examples/live_stop --no-monitor --max-usd 0.05`, from the repository root, key in the environment |
| the stop | a small script watched the trace and, 1.0 s after the third model call started (`extract` of `agentware-brief`, still unanswered), wrote the file `examples/live_stop/STOP`, the same file `desk stop` writes |
| STOP to process exit | **0.22 s**, measured by that script with `time.monotonic()` from writing `STOP` to the process ending |
| exit code | 3 (`STOPPED`) |
| the call in flight | traced `got · cancelled · llm · cancelled by kill switch`, then `stopping cleanly: kill switch: STOP file found in the output folder`, then `run_end` |
| written | 0 library versions, no brief, no note (the run stopped before it got that far) |
| cost | $0.0145, 6,497 tokens: the two planner turns that had finished. The aborted call is not in that sum; what the API billed for it, if anything, we cannot see (SAFETY.md, section 3) |

How the call is aborted: the request runs in a worker thread and the run checks the kill switch every 50 ms while it waits; on a stop it calls `AnthropicClient.cancel()`, which closes the HTTP client, so the socket closes and the request ends (`_TracedLLM._call_inner` in `src/desk/runner.py`).

The `STOP` file was removed after the run, so this folder holds only the trace. An earlier live stop on the same code path (28 Nov, 07:03 UTC) took 0.30 s and is not committed.

Play it back without a key and without network:

```bash
desk replay examples/live_stop/traces/20261128T082622Z-e338.jsonl --no-monitor
```

It ends `run ended STOPPED · network attempts refused: 0`.

To try a live stop yourself (costs a few cents): run the command above with a key, and when the monitor shows an `llm` call in flight, press **S** or run `desk stop --out examples/live_stop` in a second terminal. Then `desk resume --out examples/live_stop` before the next run.
