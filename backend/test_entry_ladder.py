"""entry_ladder — the cost-basis entry planner (zero authority, pure core)."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import entry_ladder as el  # noqa: E402

PUT = {"strike": 50.0, "premium_per_share": 0.90, "effective_cost": 49.10, "expiration": "2026-12-31"}


def _plan(light="red", **kw):
    base = dict(ticker="EEM", light=light, spot=50.0, atr=0.9, held_shares=0, held_cost=None,
                open_puts=[], budget=20000.0, reserve_pct=20.0, next_put=PUT)
    base.update(kw)
    return el.build_plan(**base)


def test_red_ladder_steps_lower_and_beats_all_at_once():
    p = _plan("red")
    assert p["action"] == "go" and p["authority"] == "none"
    assert p["deployable"] == 16000.0
    assert [s["contracts"] for s in p["steps"]] == [1, 1, 1]
    entries = [s["effective_entry"] for s in p["steps"]]
    assert entries == sorted(entries, reverse=True) and len(set(entries)) == 3
    s = p["summary"]
    assert s["adjusted_cost_final"] < s["all_at_once_cost"]
    assert s["saved_vs_all_at_once_per_share"] > 0
    assert s["break_even"] == s["call_floor"] == s["adjusted_cost_final"]


def test_green_splits_blocks_into_two_larger_steps():
    p = _plan("green", budget=40000.0)
    sizes = [s["contracts"] for s in p["steps"]]
    assert len(sizes) == 2 and sizes[0] >= sizes[1] and sum(sizes) == int(32000 // 5000)
    assert el.step_sizes("green", 1) == [1]


def test_yellow_and_red_are_one_block_steps_capped_at_three():
    assert el.step_sizes("yellow", 5) == [1, 1, 1]
    assert el.step_sizes("red", 2) == [1, 1]
    assert el.step_sizes("red", 0) == []


def test_wait_when_next_put_would_not_lower_the_cost():
    p = _plan("red", held_shares=100, held_cost=48.00)
    assert p["action"] == "wait" and p["next"]["lowers_cost"] is False
    assert "wouldn't pull the average down" in p["why"]


def test_open_puts_count_toward_cost_and_committed_cash():
    open_puts = [{"strike": 52.0, "premium_per_share": 0.8, "contracts": 1}]
    p = _plan("yellow", open_puts=open_puts, committed=5200.0)
    assert p["current"]["cost_if_puts_assigned"] == 51.2
    assert p["deployable"] == 20000 * 0.8 - 5200
    assert p["next"]["lowers_cost"] is True          # 49.10 < 51.20


def test_no_cash_or_no_put_means_no_steps():
    assert _plan("red", budget=2000.0)["action"] == "wait"
    assert _plan("red", next_put=None)["action"] == "none"


def test_blend():
    assert el.blend(100, 50.0, 100, 48.0) == 49.0
    assert el.blend(0, None, 100, 48.0) == 48.0
