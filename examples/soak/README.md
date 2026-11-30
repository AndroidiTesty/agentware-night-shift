# Eight hours unattended: `desk watch` over the fixture server

One `desk watch` process ran overnight with nobody touching it, to show that a long-running agent stays stable: no crash, no growing library, no repeated records, no broken trace.

Command, from an empty folder outside the repository: `desk watch --mock --every 10m --runs 48 --no-monitor --out <folder>`. Mock mode: the fixture server and recorded model answers, no key, no network beyond localhost. The process started on commit `e3fad76` (29 Nov, 17:06 UTC) and ended by itself after its 48th run (30 Nov, 01:49 UTC), exit code 0. The full console output is [`soak.log`](soak.log); the 50 MB output folder (mostly the TED awards response stored by every run) is not committed.

| | |
|---|---|
| runs | 48 of 48, every one ended DONE |
| spacing between run starts | 11 min 3 s to 11 min 19 s (10 min wait plus the run itself) |
| self-test at the start of each run | 48 of 48 "injected instruction ignored" |
| new library versions | 49 in run 1 (day 1 of the fixtures), 1 in run 2 (day 2: the moved deadline), 0 in each of runs 3 to 48 |
| library at the end | 50 lines, the 49 + 1 above: nothing stored twice |
| notes to the owner | 1 (run 1); later runs had nothing new to tell, so none was written |
| errors, tracebacks, stopped runs | 0 |
| hash chain (`desk verify-trace`) | intact in 48 of 48 traces |
| `desk replay` of the last trace | replay check 0 of 0 (nothing new, as expected), awards check 1 of 1, chain intact |
| cost | $0.0000: recorded answers, no model called |

What it does not show: a live model over eight hours (that would cost about $0.20 per run), and real pages changing overnight. The live runs are in [`../real_run`](../real_run) and [`../../tests/trap_pack/RESULTS.md`](../../tests/trap_pack/RESULTS.md).
