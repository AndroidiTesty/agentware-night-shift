"""Model stand-ins that need no key and no network.

- ``MockLLM`` answers from a file of recorded answers, keyed on
  ``(purpose, source_id, attempt)``. Every response has ``recorded=True``.
- ``RecordingLLM`` wraps a real client and saves its answers in the same
  file format, so a live run can become the next mock run.

Answers file (JSON)::

    {"model": "recorded",
     "answers": [{"purpose": "extract", "source_id": "t01-contest",
                  "attempt": 1, "text": "{...model output...}",
                  "tokens_in": 812, "tokens_out": 120}]}

``attempt`` may be ``"*"`` (any attempt). An answer may carry
``"if_prompt_contains": "<text>"``: it then only applies when the request
prompt contains that text (a changed page gets a changed answer). Answers for
the same key are tried in file order. A request with no answer gets
``default_text`` (no candidates), so an unknown source never crashes a run.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from .contracts import KillSwitch, LLMClient, LLMRequest, LLMResponse

NO_CANDIDATES = json.dumps({"candidates": []})


class CallCancelled(Exception):
    """The kill switch was set while a (mock) model call was in flight."""


def _key(purpose: str, source_id: str, attempt: Any) -> tuple[str, str, str]:
    return (purpose, source_id, str(attempt))


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class MockLLM:
    """Deterministic recorded answers. Implements ``LLMClient``."""

    name = "mock"

    def __init__(self, answers: list[dict[str, Any]] | None = None, *, model: str = "recorded",
                 default_text: str = NO_CANDIDATES, delay_s: float = 0.0,
                 kill_switch: KillSwitch | None = None) -> None:
        self.model = model
        self.default_text = default_text
        self.delay_s = delay_s
        self.kill_switch = kill_switch
        self.calls: list[LLMRequest] = []
        self._answers: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for a in answers or []:
            self.add(a)

    @classmethod
    def from_file(cls, path: str | Path, **kw: Any) -> "MockLLM":
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(d.get("answers", []), model=d.get("model", "recorded"), **kw)

    def add(self, answer: dict[str, Any]) -> None:
        k = _key(answer["purpose"], answer.get("source_id", ""), answer.get("attempt", "*"))
        self._answers.setdefault(k, []).append(answer)

    def lookup(self, request: LLMRequest) -> dict[str, Any] | None:
        for k in (_key(request.purpose, request.source_id, request.attempt),
                  _key(request.purpose, request.source_id, "*")):
            for a in self._answers.get(k, []):
                cond = a.get("if_prompt_contains")
                if not cond or cond in request.prompt:
                    return a
        return None

    def _wait(self) -> None:
        end = time.monotonic() + self.delay_s
        while time.monotonic() < end:
            if self.kill_switch is not None and self.kill_switch.is_set():
                raise CallCancelled("kill switch set during model call")
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))
        if self.kill_switch is not None and self.kill_switch.is_set():
            raise CallCancelled("kill switch set during model call")

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        if self.delay_s:
            self._wait()
        a = self.lookup(request)
        text = a["text"] if a else self.default_text
        if not isinstance(text, str):  # allow JSON objects in the file for readability
            text = json.dumps(text, ensure_ascii=False)
        a = a or {}
        tin = int(a.get("tokens_in") or estimate_tokens(request.system + request.prompt))
        tout = int(a.get("tokens_out") or estimate_tokens(text))
        return LLMResponse(text=text, model=self.model, tokens_in=tin, tokens_out=tout,
                           cost_usd=0.0, stop_reason=a.get("stop_reason", "end_turn"),
                           recorded=True)


class RecordingLLM:
    """Passes calls to ``inner`` and keeps each answer for ``save()``."""

    def __init__(self, inner: LLMClient) -> None:
        self.inner = inner
        self.name = f"recording:{getattr(inner, 'name', 'llm')}"
        self.answers: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        # known before the first call, so the run_start trace line can name the model
        self.model = getattr(inner, "model", "") or ""

    def complete(self, request: LLMRequest) -> LLMResponse:
        resp = self.inner.complete(request)
        with self._lock:
            self.model = resp.model
            self.answers.append({"purpose": request.purpose, "source_id": request.source_id,
                                 "attempt": request.attempt, "text": resp.text,
                                 "tokens_in": resp.tokens_in, "tokens_out": resp.tokens_out,
                                 "cost_usd": resp.cost_usd, "model": resp.model,
                                 "stop_reason": resp.stop_reason})
        return resp

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"model": f"recorded from {self.model}", "answers": self.answers},
                                ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return p
