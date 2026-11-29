"""Per-run budgets for steps, tokens and USD. Implements ``contracts.Limits``.

The runner charges usage after each step or LLM call and asks ``exceeded()``
before the next one. A reached limit returns a plain reason string, which
becomes ``RunResult(status=stopped, reason=...)``: a clean stop, never an
exception. ``allows()`` refuses to start a call when even a small call
(the runner asks about 1,000 tokens) would cross a cap. Calls are not priced
in advance, so a larger call can still end above a cap (SAFETY.md).

A limit of ``None`` means unlimited; ``0`` means nothing of that kind may be
spent. A limit is reached when usage is at or above it.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

DEFAULT_MAX_STEPS = 200
DEFAULT_MAX_TOKENS = 300_000
DEFAULT_MAX_USD = 0.50


@dataclass(frozen=True)
class Usage:
    steps: int
    tokens: int
    usd: float

    def to_dict(self) -> dict:
        return {"steps": self.steps, "tokens": self.tokens, "usd": round(self.usd, 6)}


class RunLimits:
    def __init__(self, max_steps: int | None = DEFAULT_MAX_STEPS,
                 max_tokens: int | None = DEFAULT_MAX_TOKENS,
                 max_usd: float | None = DEFAULT_MAX_USD):
        for name, v in (("max_steps", max_steps), ("max_tokens", max_tokens), ("max_usd", max_usd)):
            if v is not None and v < 0:
                raise ValueError(f"{name} must be >= 0 or None")
        self.max_steps = max_steps
        self.max_tokens = max_tokens
        self.max_usd = max_usd
        self._lock = threading.Lock()
        self._steps = 0
        self._tokens = 0
        self._usd = 0.0

    def charge(self, steps: int = 0, tokens: int = 0, usd: float = 0.0) -> None:
        if steps < 0 or tokens < 0 or usd < 0:
            raise ValueError("usage cannot be negative")
        with self._lock:
            self._steps += int(steps)
            self._tokens += int(tokens)
            self._usd += float(usd)

    def usage(self) -> Usage:
        with self._lock:
            return Usage(self._steps, self._tokens, self._usd)

    def exceeded(self) -> str | None:
        u = self.usage()
        if self.max_steps is not None and u.steps >= self.max_steps:
            return f"step limit reached: {u.steps} of {self.max_steps} steps"
        if self.max_tokens is not None and u.tokens >= self.max_tokens:
            return f"token limit reached: {u.tokens} of {self.max_tokens} tokens"
        if self.max_usd is not None and u.usd >= self.max_usd:
            return f"cost limit reached: {u.usd:.4f} of {self.max_usd:.4f} USD"
        return None

    def allows(self, steps: int = 0, tokens: int = 0, usd: float = 0.0) -> str | None:
        """None when a call of this estimated size fits; otherwise why not."""
        reached = self.exceeded()
        if reached:
            return reached
        u = self.usage()
        if self.max_steps is not None and u.steps + steps > self.max_steps:
            return f"step limit would be exceeded: {u.steps}+{steps} of {self.max_steps}"
        if self.max_tokens is not None and u.tokens + tokens > self.max_tokens:
            return f"token limit would be exceeded: {u.tokens}+{tokens} of {self.max_tokens}"
        if self.max_usd is not None and u.usd + usd > self.max_usd:
            return f"cost limit would be exceeded: {u.usd:.4f}+{usd:.4f} of {self.max_usd:.4f} USD"
        return None

    def snapshot(self) -> dict:
        """Usage and limits for the trace and the monitor."""
        return {"used": self.usage().to_dict(),
                "max": {"steps": self.max_steps, "tokens": self.max_tokens, "usd": self.max_usd},
                "exceeded": self.exceeded()}


__all__ = ["RunLimits", "Usage", "DEFAULT_MAX_STEPS", "DEFAULT_MAX_TOKENS", "DEFAULT_MAX_USD"]
