import threading

import pytest

from desk.contracts import Limits, RunStatus
from desk.limits import RunLimits


def test_protocol():
    assert isinstance(RunLimits(), Limits)


def test_step_limit_one_stops_cleanly():
    """A loop shaped like the runner: check, act, charge. Cap of 1 step."""
    lim = RunLimits(max_steps=1, max_tokens=None, max_usd=None)
    done, status, reason = [], None, None
    for item in ["src1", "src2", "src3"]:
        reason = lim.exceeded()
        if reason:
            status = RunStatus.STOPPED
            break
        done.append(item)
        lim.charge(steps=1)
    else:
        status = RunStatus.DONE
    assert done == ["src1"]
    assert status is RunStatus.STOPPED
    assert reason == "step limit reached: 1 of 1 steps"


def test_token_and_usd_limits():
    lim = RunLimits(max_steps=None, max_tokens=1000, max_usd=0.01)
    lim.charge(tokens=999, usd=0.001)
    assert lim.exceeded() is None
    lim.charge(tokens=1)
    assert lim.exceeded().startswith("token limit reached: 1000 of 1000")
    lim2 = RunLimits(max_steps=None, max_tokens=None, max_usd=0.01)
    lim2.charge(usd=0.0101)
    assert lim2.exceeded().startswith("cost limit reached")


def test_zero_means_nothing_and_none_means_unlimited():
    assert RunLimits(max_steps=0).exceeded().startswith("step limit")
    lim = RunLimits(None, None, None)
    lim.charge(steps=10**6, tokens=10**9, usd=10**3)
    assert lim.exceeded() is None


def test_allows_refuses_call_that_would_blow_budget():
    lim = RunLimits(max_steps=None, max_tokens=1000, max_usd=None)
    lim.charge(tokens=900)
    assert lim.allows(tokens=100) is None
    assert lim.allows(tokens=101).startswith("token limit would be exceeded")


def test_bad_values_raise_value_error():
    with pytest.raises(ValueError):
        RunLimits(max_steps=-1)
    with pytest.raises(ValueError):
        RunLimits().charge(tokens=-5)


def test_snapshot_for_trace():
    lim = RunLimits(max_steps=5, max_tokens=100, max_usd=0.5)
    lim.charge(steps=2, tokens=40, usd=0.0123)
    snap = lim.snapshot()
    assert snap["used"] == {"steps": 2, "tokens": 40, "usd": 0.0123}
    assert snap["max"]["steps"] == 5 and snap["exceeded"] is None


def test_concurrent_charges_add_up():
    lim = RunLimits(None, None, None)
    threads = [threading.Thread(target=lambda: [lim.charge(steps=1, tokens=2) for _ in range(1000)])
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    u = lim.usage()
    assert (u.steps, u.tokens) == (8000, 16000)
