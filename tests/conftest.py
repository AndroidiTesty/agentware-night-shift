"""Shared test setup.

No test may depend on the day the suite runs: every date that counts days
(Due soon, owner notes, the planner's "today") comes from ``desk.clock.today()``,
pinned here with ``DESK_TODAY``. Inherited by subprocesses the tests start.
A test that needs another day sets ``DESK_TODAY`` itself with ``monkeypatch``.
"""
import pytest

TEST_TODAY = "2026-12-01"


@pytest.fixture(autouse=True)
def _pinned_today(monkeypatch):
    monkeypatch.setenv("DESK_TODAY", TEST_TODAY)
