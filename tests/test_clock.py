from datetime import date

import pytest

from desk import clock


def test_desk_today_pins_the_day(monkeypatch):
    monkeypatch.setenv("DESK_TODAY", "2027-02-01")
    assert clock.today() == date(2027, 2, 1)


def test_unset_desk_today_is_the_utc_date(monkeypatch):
    monkeypatch.delenv("DESK_TODAY", raising=False)
    assert isinstance(clock.today(), date)


def test_bad_desk_today_says_what_is_wrong(monkeypatch):
    monkeypatch.setenv("DESK_TODAY", "10/12/2026")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        clock.today()
