"""The no-key, no-internet sandbox for ``desk run --mock``.

``sandbox()`` starts the local test server, expands the fixture source list
to real URLs and paths, and loads the recorded model answers::

    from desk.mock import sandbox
    with sandbox() as sb:
        PlannerRunner(specs=sb.sources, llm=sb.llm, ...).run()   # see mock_record.py
        sb.server.set_round(2)                                   # T02/T04: second visit

Everything the run reaches is on 127.0.0.1 or under ``tests/fixtures``.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from .contracts import KillSwitch, SourceSpec
from .mock_llm import MockLLM
from .mock_server import FIXTURES, FixtureServer

SOURCES_FILE = FIXTURES / "sources.json"
ANSWERS_FILE = FIXTURES / "llm" / "recorded.json"
MODE_LABEL = "model: recorded responses"


def load_sources(base_url: str, root: Path = FIXTURES, path: Path | None = None,
                 only: set[str] | None = None) -> list[SourceSpec]:
    """Fixture sources with ``{base}`` and relative paths resolved."""
    d = json.loads((path or root / "sources.json").read_text(encoding="utf-8"))
    out = []
    for s in d["sources"]:
        if only is not None and s["id"] not in only:
            continue
        spec = {k: v for k, v in s.items() if k in {"id", "url", "path", "kind", "check", "role"}}
        if spec.get("url"):
            spec["url"] = spec["url"].replace("{base}", base_url.rstrip("/"))
        if spec.get("path"):
            spec["path"] = str((root / spec["path"]).resolve())
        out.append(SourceSpec.from_dict(spec))
    return out


def source_cases(root: Path = FIXTURES) -> dict[str, str]:
    """source_id -> test case ids (e.g. ``"T01 T02"``), for reports."""
    d = json.loads((root / "sources.json").read_text(encoding="utf-8"))
    return {s["id"]: s.get("case", "") for s in d["sources"]}


@dataclass
class Sandbox:
    server: FixtureServer
    sources: list[SourceSpec]
    llm: MockLLM
    root: Path
    mode_label: str = MODE_LABEL
    allowed_hosts: set[str] = field(default_factory=set)
    fit: Any = None  # desk.fit.FitRules from the fixture list's "fit" (an invented small firm's limits)
    # past awards: the local stand-in for ted.europa.eu and for the TED Search API
    ted_hosts: frozenset[str] = frozenset()
    ted_api: str = ""
    ted_recorded_on: date | None = None  # the recorded answers' day: the 24-month window ends there

    @property
    def base_url(self) -> str:
        return self.server.base_url


def previous_runs(state_dir: Path | None) -> int:
    """How many runs already left a trace in this output sandbox."""
    if state_dir is None:
        return 0
    traces = Path(state_dir) / "traces"
    return len(list(traces.glob("*.jsonl"))) if traces.is_dir() else 0


def recording_label(root: Path = FIXTURES) -> str:
    """What the monitor says about the model: recorded, from which live run, at what cost."""
    try:
        d = json.loads((root / "llm" / "recorded.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return MODE_LABEL
    if not d.get("recorded_on"):
        return MODE_LABEL
    return (f"{MODE_LABEL} (extraction answers recorded in a live {d.get('recorded_model', '')} "
            f"run on {d['recorded_on']}, whose extraction calls cost "
            f"${float(d.get('live_cost_usd', 0)):.4f}; this run calls no model)")


def _ted_recorded_on(root: Path) -> date | None:
    try:
        d = json.loads((root / "ted" / "recorded.json").read_text(encoding="utf-8"))
        return date.fromisoformat(d["recorded_on"])
    except (OSError, ValueError, KeyError):
        return None


@contextmanager
def sandbox(*, root: Path = FIXTURES, port: int = 0, slow_s: float = 25.0,
            only: set[str] | None = None, llm_delay_s: float = 0.0,
            kill_switch: KillSwitch | None = None, round: int | None = None,
            state_dir: Path | None = None) -> Iterator[Sandbox]:
    """Start the fixture server and yield a ready ``Sandbox``; stop it on exit.

    ``only`` limits the run to some source ids (fast tests). ``llm_delay_s``
    makes each model call take that long, so the kill switch demo has a call
    in flight to cancel.

    ``round``: 1 serves the pages as on day one, 2 the changed pages
    (``web/round2/``: the contest deadline moves from 3 to 10 March). By default
    it is 2 when the output sandbox already holds a trace, so a second
    ``desk run --mock`` into the same folder sees a real change. The sandbox
    folder is ``state_dir``, or the folder of the kill switch's STOP file.
    """
    if state_dir is None and kill_switch is not None and getattr(kill_switch, "stop_file", None):
        state_dir = Path(kill_switch.stop_file).parent
    if round is None:
        round = 2 if previous_runs(state_dir) else 1
    srv = FixtureServer(root, port=port, slow_s=slow_s).start()
    srv.set_round(round)
    try:
        llm = MockLLM.from_file(root / "llm" / "recorded.json", delay_s=llm_delay_s,
                                kill_switch=kill_switch)
        sources = load_sources(srv.base_url, root, only=only)
        hosts = {f"127.0.0.1:{srv.port}"}
        label = recording_label(root) + (f" | day {round}" if round > 1 else "")
        from .fit import load_fit
        yield Sandbox(server=srv, sources=sources, llm=llm, root=root, allowed_hosts=hosts,
                      mode_label=label, fit=load_fit(root / "sources.json"),
                      ted_hosts=frozenset(hosts), ted_api=srv.ted_api,
                      ted_recorded_on=_ted_recorded_on(root))
    finally:
        srv.stop()
