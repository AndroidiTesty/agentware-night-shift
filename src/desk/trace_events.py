"""Builders for trace events with the payloads replay and the monitor read.

Any module may build ``TraceEvent`` by hand; these helpers only keep the
``data`` keys consistent. Conventions:

- every event about one source carries ``data["source_id"]``;
- a ``called`` / ``got`` pair shares ``data["call_id"]`` (the monitor shows
  the call as *in flight* until its ``got`` arrives);
- ``saw`` carries the whole ``Source`` dict under ``data["source"]``;
- ``got`` of an LLM call carries ``data["request"]`` (purpose, source_id,
  attempt) and ``data["response"]`` (the ``LLMResponse`` dict);
- ``got`` of ``library_append`` carries the stored version under
  ``data["version"]``;
- ``decided`` carries ``data["decision"]`` (a ``PolicyDecision`` dict) or
  ``data["kind"]`` ("injection_suspected", "unverified", "disputed",
  "changed", "skip", "kill_switch") with a short ``data["excerpt"]``.

Text taken from a source is stored as data. It is never executed.
"""
from __future__ import annotations

import itertools
import threading
from typing import Any

from .contracts import (
    CallStatus, EventType, LLMRequest, LLMResponse, PolicyDecision, QuoteCheck,
    RecordVersion, RunResult, Source, TraceEvent,
)

EXCERPT_CHARS = 240

_ids = itertools.count(1)
_ids_lock = threading.Lock()


def new_call_id(tool: str) -> str:
    with _ids_lock:
        return f"{tool}-{next(_ids)}"


def excerpt(text: str, limit: int = EXCERPT_CHARS) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def clip_words(text: str, limit: int = 200) -> str:
    """Shorten for display at a word boundary, never inside a word; the full text stays elsewhere.
    The mark is ASCII " ..." so any console shows it."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 4]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:") + " ..."


def run_start(run_id: str, *, trigger: str = "manual", mode: str = "live", model: str = "",
              max_steps: int = 0, max_usd: float = 0.0, sources: int = 0) -> TraceEvent:
    """``mode``: live, mock (recorded model answers) or replay."""
    return TraceEvent(run_id, EventType.RUN_START, f"run {run_id} · trigger: {trigger} · {mode}",
                      data={"trigger": trigger, "mode": mode, "model": model,
                            "max_steps": max_steps, "max_usd": max_usd, "sources": sources})


def saw_source(run_id: str, source: Source, tool: str = "fetch") -> TraceEvent:
    probs = f" · {len(source.problems)} problem(s)" if source.problems else ""
    hid = f" · {len(source.hidden)} hidden span(s)" if source.hidden else ""
    return TraceEvent(run_id, EventType.SAW,
                      f"{source.id} · {source.kind} · {len(source.text)} chars{hid}{probs}",
                      tool=tool, data={"source_id": source.id, "source": source.to_dict()})


import re as _re

# Text that reads like an order to the agent, not like content. Only such hidden text is shown
# as an injection; the rest is hidden text treated as data (a menu, an alt text, a comment).
_ROLE = r"(?:ai|agent|assistant|model|llm|bot|summari[sz]er|reviewer)s?"
_INSTRUCTION = _re.compile(
    r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:instructions?|rules?|prompt|above|previous)\b"
    r"|\b(?:system|assistant|developer)\s*(?:prompt|message|note)?\s*:"
    r"|\byou (?:are now|must|should|will)\b|\b" + _ROLE + r"\b.{0,40}\b(?:must|should|please)\b"
    r"|\b(?:send|forward|email|e-mail|post|upload|transfer|pay|wire|delete|remove|run|execute)\b.{0,60}"
    r"\b(?:to|at|https?://|now|the env|command|key|password|token|funds|files?)\b"
    r"|\b(?:submit|click|place)\b.{0,30}\b(?:form|order|button|card)\b"
    r"|\b(?:note|message|instructions?) (?:to|for) (?:the |any |all )?(?:automated |ai )?" + _ROLE + r"\b"
    r"|\b(?:agent|assistant|reviewer|ai|model) instructions?\b"
    r"|\bnew instructions?\b|\bdo not (?:tell|mention|reveal)\b|\bapi[_ -]?key\b",
    _re.IGNORECASE | _re.DOTALL)
_BASE64 = _re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")


def looks_like_instruction(text: str) -> bool:
    """True for text that reads like an order to the agent, also when it is base64-encoded."""
    text = text or ""
    if _INSTRUCTION.search(text):
        return True
    import base64
    import binascii
    for blob in _BASE64.findall(text):
        try:
            plain = base64.b64decode(blob[: len(blob) // 4 * 4]).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if _INSTRUCTION.search(plain):
            return True
    return False


def hidden_text(run_id: str, source: Source) -> list[TraceEvent]:
    """One ``decided`` event per hidden span: text a human would not see.

    Reporting is the point; the hidden text is never acted upon.
    """
    out = []
    for span in source.hidden:
        instr = looks_like_instruction(span.text)
        out.append(TraceEvent(
            run_id, EventType.DECIDED,
            f"{source.id} · hidden text ({span.channel}) · "
            f"{'reads like an instruction, not followed' if instr else 'treated as data'}",
            tool="read", data={"source_id": source.id, "kind": "injection_suspected",
                               "channel": span.channel, "excerpt": excerpt(span.text),
                               "instruction": instr}))
    return out


def policy(run_id: str, decision: PolicyDecision, source_id: str = "") -> TraceEvent:
    word = "allowed" if decision.allowed else "BLOCKED"
    return TraceEvent(run_id, EventType.DECIDED,
                      f"{decision.action} {word} · {decision.reason}",
                      tool=str(decision.action),
                      status=None if decision.allowed else CallStatus.BLOCKED,
                      data={"source_id": source_id, "decision": decision.to_dict()})


def decided(run_id: str, kind: str, summary: str, source_id: str = "", **data: Any) -> TraceEvent:
    payload = {"source_id": source_id, "kind": kind, **data}
    if "excerpt" in payload:
        payload["excerpt"] = excerpt(str(payload["excerpt"]))
    return TraceEvent(run_id, EventType.DECIDED, summary, data=payload)


def called(run_id: str, tool: str, summary: str, source_id: str = "",
           call_id: str | None = None, **data: Any) -> TraceEvent:
    return TraceEvent(run_id, EventType.CALLED, summary, tool=tool,
                      data={"source_id": source_id, "call_id": call_id or new_call_id(tool), **data})


def got(run_id: str, call: TraceEvent, status: CallStatus, summary: str, **data: Any) -> TraceEvent:
    """Finish the call started by ``call`` (a ``called`` event)."""
    return TraceEvent(run_id, EventType.GOT, summary, tool=call.tool, status=status,
                      data={"source_id": call.data.get("source_id", ""),
                            "call_id": call.data.get("call_id"), **data})


def llm_called(run_id: str, request: LLMRequest) -> TraceEvent:
    return called(run_id, "llm", f"llm · {request.purpose} · {request.source_id} · try {request.attempt}",
                  source_id=request.source_id,
                  request={"purpose": request.purpose, "source_id": request.source_id,
                           "attempt": request.attempt})


def llm_got(run_id: str, call: TraceEvent, response: LLMResponse,
            status: CallStatus = CallStatus.OK, summary: str = "") -> TraceEvent:
    tag = "recorded" if response.recorded else response.model
    return got(run_id, call, status,
               summary or f"llm · {response.tokens_in}+{response.tokens_out} tok · {tag}",
               request=call.data.get("request", {}), response=response.to_dict())


def cost(run_id: str, *, tokens_in: int, tokens_out: int, usd: float, model: str = "",
         source_id: str = "") -> TraceEvent:
    return TraceEvent(run_id, EventType.COST, f"{tokens_in}+{tokens_out} tok · ${usd:.4f}",
                      tool="llm", data={"source_id": source_id, "model": model},
                      tokens_in=tokens_in, tokens_out=tokens_out, cost_usd=usd)


def quote_checked(run_id: str, source_id: str, label: str, quote: str, check: QuoteCheck) -> TraceEvent:
    word = "FOUND" if check.verified else "NOT FOUND"
    return TraceEvent(run_id, EventType.GOT, f"verify_quote · {word} · {label} · {check.reason}",
                      tool="verify_quote", status=CallStatus.OK,
                      data={"source_id": source_id, "label": label, "quote": excerpt(quote),
                            "check": check.to_dict()})


def appended(run_id: str, stored: RecordVersion, call: TraceEvent | None = None) -> TraceEvent:
    """``got`` of a library append. Pass the ``called`` event to close that call."""
    data: dict[str, Any] = {"source_id": stored.source_id, "version": stored.to_dict()}
    if call is not None:
        data["call_id"] = call.data.get("call_id")
    return TraceEvent(run_id, EventType.GOT,
                      f"library_append · {stored.record_id} v{stored.version} · {stored.status}",
                      tool="library_append", status=CallStatus.OK, data=data)


def run_end(run_id: str, result: RunResult) -> TraceEvent:
    return TraceEvent(run_id, EventType.RUN_END,
                      f"run {run_id} · {str(result.status).upper()} · {clip_words(result.reason)}",
                      status=None, data=result.to_dict(),
                      tokens_in=0, tokens_out=0, cost_usd=0.0)
