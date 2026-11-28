"""LLM clients behind the ``LLMClient`` protocol (see contracts.py).

- ``AnthropicClient``: the real model. Reads the key from the environment
  (``ANTHROPIC_API_KEY``); the key is never logged, traced or printed.
- ``load_env_file``: before a live run the CLI copies ``KEY=value`` lines
  from ``.env`` in the working folder into the environment, without
  replacing a variable that is already set and without printing anything.
- ``RecordedClient``: answers from a JSON file of recorded responses, keyed by
  ``purpose``, ``source_id`` and ``attempt``. No key, no network. Module C may
  replace it with a richer mock; anything implementing ``complete`` works.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .contracts import LLMRequest, LLMResponse

DEFAULT_MODEL = "claude-sonnet-5-5"
# USD per 1M tokens (input, output). Unknown models are priced at the highest
# listed rate so the USD limit errs on the safe side.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}


def price(model: str, tokens_in: int, tokens_out: int) -> float:
    pin, pout = PRICES.get(model, (4.00, 20.00))
    return round((tokens_in * pin + tokens_out * pout) / 1_000_000, 6)


def cache_price(model: str, read_tokens: int, write_tokens: int) -> float:
    """Cache reads bill at 0.1x the input rate, 5-minute cache writes at 1.25x."""
    pin, _ = PRICES.get(model, (4.00, 20.00))
    return (read_tokens * pin * 0.1 + write_tokens * pin * 1.25) / 1_000_000


def load_env_file(path: Path | str = ".env") -> list[str]:
    """Set variables from a ``.env`` file that are not set yet. Returns their names.

    Format: ``KEY=value`` per line; blank lines, ``#`` comments and an
    ``export`` prefix are allowed, surrounding quotes are removed. An empty
    value sets nothing. A variable already in the environment is never
    replaced. Nothing is printed, so a key cannot end up on screen.
    """
    p = Path(path)
    if not p.is_file():
        return []
    names = []
    for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not key.isidentifier() or not value or key in os.environ:
            continue
        os.environ[key] = value
        names.append(key)
    return names


class LLMError(Exception):
    """A model call failed in a way the runner reports as a clean error."""


class AnthropicClient:
    name = "anthropic"

    def __init__(self, model: str | None = None, timeout: float = 60.0):
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise LLMError("ANTHROPIC_API_KEY is not set (use --mock to run without a key)")
        try:
            import anthropic
        except ImportError as exc:  # optional dependency
            raise LLMError("the 'anthropic' package is not installed: pip install anthropic") from exc
        self._anthropic = anthropic
        self._timeout = timeout
        self.model = model or os.environ.get("DESK_MODEL", DEFAULT_MODEL)
        # The SDK reads the key from the environment itself; we never hold it.
        self._client = anthropic.Anthropic(timeout=timeout, max_retries=2)

    def cancel(self) -> None:
        """Abort the request in flight: close the HTTP client it uses (its socket closes,
        so the waiting read fails at once) and start a fresh client for later calls.
        Called by the runner from another thread when the kill switch is set."""
        old = self._client
        self._client = self._anthropic.Anthropic(timeout=self._timeout, max_retries=2)
        old.close()

    def _thinking_off(self) -> dict | None:
        # Planner turns run without extended thinking, so no thinking blocks
        # have to be carried through the tool loop. Each model family has its
        # own way to say that.
        if self.model.startswith("claude-haiku-5"):
            return {"type": "disabled"}
        if self.model.startswith("claude-sonnet-5-5"):
            return {"type": "between_tools"}
        return None

    def complete(self, request: LLMRequest) -> LLMResponse:
        kwargs = dict(model=self.model, max_tokens=request.max_tokens, system=request.system,
                      messages=request.messages or [{"role": "user", "content": request.prompt}],
                      output_config={"effort": "low"})
        if request.json_schema:
            kwargs["output_config"]["format"] = {"type": "json_schema", "schema": request.json_schema}
        if request.tools:
            kwargs["tools"] = request.tools
            kwargs["tool_choice"] = {"type": "auto"}
            kwargs["cache_control"] = {"type": "ephemeral"}
            off = self._thinking_off()
            if off:
                kwargs["thinking"] = off
        a = self._anthropic
        try:
            resp = self._client.messages.create(**kwargs)
        except a.APIStatusError as e:
            raise LLMError(f"API error {e.status_code}: {getattr(e, 'message', '')}"[:300]) from None
        except a.APIConnectionError:
            raise LLMError("API connection error") from None
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        if request.tools:
            calls = [{"id": b.id, "name": b.name, "input": b.input}
                     for b in resp.content if getattr(b, "type", "") == "tool_use"]
            text = json.dumps({"text": text, "tool_calls": calls}, ensure_ascii=False)
        u = resp.usage
        tin = u.input_tokens + (getattr(u, "cache_read_input_tokens", 0) or 0)             + (getattr(u, "cache_creation_input_tokens", 0) or 0)
        tout = u.output_tokens
        cost = price(self.model, u.input_tokens, tout) + cache_price(
            self.model, getattr(u, "cache_read_input_tokens", 0) or 0,
            getattr(u, "cache_creation_input_tokens", 0) or 0)
        return LLMResponse(text=text, model=resp.model, tokens_in=tin, tokens_out=tout,
                           cost_usd=round(cost, 6),
                           stop_reason=resp.stop_reason or "end_turn")


class RecordedClient:
    """Deterministic answers from a recording file.

    File format: ``{"model": "...", "responses": [{"purpose": "extract",
    "source_id": "...", "attempt": 1, "text": "...", "tokens_in": 0,
    "tokens_out": 0}]}``. A missing entry answers with an empty candidate list
    so that a run on new inputs still completes.
    """

    name = "recorded"

    def __init__(self, path: Path | str | None = None, responses: list[dict] | None = None,
                 model: str = "recorded"):
        data = {"responses": responses or []}
        if path:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.model = data.get("model", model)
        self._by_key = {(r["purpose"], r.get("source_id", ""), r.get("attempt", 1)): r
                        for r in data.get("responses", data.get("answers", []))}
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        r = self._by_key.get((request.purpose, request.source_id, request.attempt))
        if r is None:
            r = {"text": json.dumps({"candidates": [], "instructions_seen": []})}
        tin, tout = r.get("tokens_in", 0), r.get("tokens_out", 0)
        return LLMResponse(text=r["text"], model=self.model, tokens_in=tin, tokens_out=tout,
                           cost_usd=price(DEFAULT_MODEL, tin, tout),
                           stop_reason=r.get("stop_reason", "end_turn"), recorded=True)
