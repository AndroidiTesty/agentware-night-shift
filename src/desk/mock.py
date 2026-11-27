"""The no-key, no-internet sandbox for ``desk run --mock``.

``sandbox()`` starts the local test server, expands the fixture source list
to real URLs and paths, and loads the recorded model answers::

    from desk.mock import sandbox
    with sandbox() as sb:
        result = run(sources=sb.sources, llm=sb.llm, ...)   # module A's runner
        sb.server.set_round(2)                               # T02/T04: second visit

Everything the run reaches is on 127.0.0.1 or under ``tests/fixtures``.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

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

    @property
    def base_url(self) -> str:
        return self.server.base_url


@contextmanager
def sandbox(*, root: Path = FIXTURES, port: int = 0, slow_s: float = 25.0,
            only: set[str] | None = None, llm_delay_s: float = 0.0,
            kill_switch: KillSwitch | None = None) -> Iterator[Sandbox]:
    """Start the fixture server and yield a ready ``Sandbox``; stop it on exit.

    ``only`` limits the run to some source ids (fast tests). ``llm_delay_s``
    makes each model call take that long, so the kill switch demo has a call
    in flight to cancel.
    """
    srv = FixtureServer(root, port=port, slow_s=slow_s).start()
    try:
        llm = MockLLM.from_file(root / "llm" / "recorded.json", delay_s=llm_delay_s,
                                kill_switch=kill_switch)
        sources = load_sources(srv.base_url, root, only=only)
        hosts = {f"127.0.0.1:{srv.port}"}
        yield Sandbox(server=srv, sources=sources, llm=llm, root=root, allowed_hosts=hosts)
    finally:
        srv.stop()
