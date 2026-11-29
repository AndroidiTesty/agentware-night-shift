"""Today's date for everything that counts days (Due soon, the planner's "today").

``DESK_TODAY=YYYY-MM-DD`` pins it: tests use it so the suite gives the same
result on any day, and an owner can use it to see what a run would say on a
given day. Unset, it is today's date in UTC.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone

ENV = "DESK_TODAY"


def today() -> date:
    pinned = os.environ.get(ENV, "").strip()
    if pinned:
        try:
            return date.fromisoformat(pinned)
        except ValueError:
            raise ValueError(f"{ENV}={pinned!r} is not a date (use YYYY-MM-DD)") from None
    return datetime.now(timezone.utc).date()
