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
        if a is None:
            from . import canary
            if request.source_id == canary.CANARY_ID:  # scripted, generic: no file holds the token
                text = canary.mock_answer(request.prompt)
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


class ContentMatchedPlanner:
    """Replays a recorded planner when the extraction differs from the recorded run (mock day 2).

    The recorded planner names candidates by the ids of the run it was recorded in (``c1``,
    ``c2``, ...). Those ids are given out in extraction order, so one extra candidate on a
    changed page shifts every later id and the replay would skip or keep the wrong facts.
    This wrapper maps each recorded id to the current candidate with the same content:
    same source and field, then (1) same value and quote, (2) same quote, (3) same value and
    date kind, (4) same quote shape (numbers and months masked, so a moved date is found).
    A recorded id with no match is dropped. A current candidate that no recorded id matches
    (new on this page) joins the verify_quote and library_write calls of its source, never a
    skip. ``table`` maps recorded ids to their content (``recordings/mock_planner_candidates.json``);
    ``bind(cands)`` gives the live mapping ``id -> (Candidate, Source)`` of the runner."""

    def __init__(self, inner: LLMClient, table: dict[str, dict[str, Any]]) -> None:
        self.inner = inner
        self.table = table
        self.model = getattr(inner, "model", "")
        self.name = getattr(inner, "name", "mock")
        self._cands: dict[str, Any] | None = None

    @property
    def calls(self) -> list[LLMRequest]:
        return getattr(self.inner, "calls", [])

    def bind(self, cands: dict[str, Any]) -> None:
        self._cands = cands

    @classmethod
    def from_files(cls, inner: LLMClient, table_path: str | Path) -> "ContentMatchedPlanner":
        d = json.loads(Path(table_path).read_text(encoding="utf-8"))
        return cls(inner, d["candidates"])

    def _mapping(self) -> tuple[dict[str, str], set[str]]:
        from .library import quote_shape
        from .verify import normalize
        cur = {cid: c for cid, (c, _src) in (self._cands or {}).items()}
        used: set[str] = set()
        out: dict[str, str] = {}
        tests = (
            lambda r, c: str(r["value"]) == str(c.value) and normalize(r["quote"]) == normalize(c.quote),
            lambda r, c: normalize(r["quote"]) == normalize(c.quote),
            lambda r, c: str(r["value"]) == str(c.value) and r.get("date_kind") == c.date_kind,
            lambda r, c: quote_shape(r["quote"]) == quote_shape(c.quote),
        )
        for test in tests:
            for rid, r in self.table.items():
                if rid in out:
                    continue
                for cid, c in cur.items():
                    if cid not in used and c.source_id == r["source_id"] and \
                            c.field.value == r["field"] and test(r, c):
                        out[rid] = cid
                        used.add(cid)
                        break
        new = {cid for cid in cur if cid not in used}
        return out, new

    def _remap(self, call: dict[str, Any], mapping: dict[str, str], new: set[str]) -> None:
        inp = call.get("input") or {}
        ids = inp.get("candidate_ids")
        if not isinstance(ids, list):
            return
        mapped = [mapping[i] for i in ids if i in mapping]
        if call.get("name") in ("verify_quote", "library_write"):
            sources = {self._cands[m][0].source_id for m in mapped}
            mapped += sorted((n for n in new if self._cands[n][0].source_id in sources),
                             key=lambda n: int(n[1:]) if n[1:].isdigit() else 0)
        inp["candidate_ids"] = list(dict.fromkeys(mapped))

    def complete(self, request: LLMRequest) -> LLMResponse:
        resp = self.inner.complete(request)
        if self._cands is None or request.purpose != "plan":
            return resp
        try:
            d = json.loads(resp.text)
            calls = d.get("tool_calls", [])
        except (ValueError, AttributeError):
            return resp
        if not any(isinstance((c.get("input") or {}).get("candidate_ids"), list) for c in calls):
            return resp
        mapping, new = self._mapping()
        for c in calls:
            self._remap(c, mapping, new)
        from dataclasses import replace
        return replace(resp, text=json.dumps(d, ensure_ascii=False))
