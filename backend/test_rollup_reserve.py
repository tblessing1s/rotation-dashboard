"""Index-accumulation Step 4: the roll-up reserve and the roll-credit split."""
import os
import tempfile
from datetime import date, timedelta

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import logging_handler as log  # noqa: E402
import rollup_reserve as rr  # noqa: E402

TODAY = date(2026, 11, 30)       # Monday; last Fridays: 11-27, 11-20


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


def _ts(d, hh=15):
    return f"{d.isoformat()}T{hh:02d}:00:00Z"


def _buy(t, qty, d, px, src=None):
    e = {"action": "buy_shares", "ticker": t, "qty": qty, "price_per_share": px,
         "execution_total": px * qty, "stock_price": px, "date": _ts(d, 14)}
    if src:
        e["funding_source"] = src
    return e


def _sell(t, strike, stock, premium, d, contracts=1, rid=None, exp=None):
    e = {"action": "sell_short", "ticker": t, "strike": strike, "stock_price": stock,
         "premium_per_share": premium, "premium_total": premium * 100 * contracts,
         "contracts": contracts, "date": _ts(d)}
    if rid:
        e["roll_id"] = rid
    if exp:
        e["expiration"] = exp
    return e


def _close(t, strike, stock, price, d, contracts=1, rid=None):
    e = {"action": "close_short", "ticker": t, "strike": strike, "stock_price": stock,
         "close_price_per_share": price, "close_total": price * 100 * contracts,
         "contracts": contracts, "date": _ts(d)}
    if rid:
        e["roll_id"] = rid
    return e


def _contrib(amount, d, i):
    return {"action": "contribution", "ticker": "", "amount": amount, "id": f"c{i}",
            "date": f"{d.isoformat()}T12:00:00Z"}


def _st(execs):
    st = log.load_state()
    st["executions"] = execs
    return st


# --- the spec's credit-split fixture ------------------------------------------------
def test_roll_down_95_to_75_at_80_puts_intrinsic_in_the_reserve():
    d0 = TODAY - timedelta(days=40)
    d1 = TODAY - timedelta(days=10)
    st = _st([_buy("XYZ", 100, d0, 96),
              _sell("XYZ", 95, 96, 3.0, d0),
              # Price falls to 80: buy back the 95 call (now ~$0.10), sell a 75 call
              # ($5 intrinsic + $1.20 time value).
              _close("XYZ", 95, 80, 0.10, d1, rid="roll_1"),
              _sell("XYZ", 75, 80, 6.20, d1, rid="roll_1")])
    r = rr.replay(st)
    roll = [m for m in r["moves"] if m["kind"] == "roll_down_intrinsic"][0]
    assert roll["amount"] == 500.0                       # $5 intrinsic x 100 -> reserve
    assert roll["net"] == 610.0                          # 620 credit - 10 buyback
    assert roll["extrinsic_part"] == 110.0               # only this is deployable
    assert r["balance"] == 500.0
    # A recovery back to the pre-drawdown strike: ~$2,000 per block to roll 75 -> 95.
    assert r["exposure"] == 2000.0
    assert r["open_legs"][0]["anchor"] == 95.0


def test_roll_up_pays_out_of_the_reserve_and_keeps_the_anchor():
    d0, d1, d2 = (TODAY - timedelta(days=x) for x in (60, 40, 20))
    st = _st([_buy("XYZ", 100, d0, 96), _sell("XYZ", 95, 96, 3.0, d0),
              _close("XYZ", 95, 80, 0.10, d1, rid="r1"), _sell("XYZ", 75, 80, 6.20, d1, rid="r1"),
              # Partial recovery to 90: climb 75 -> 85 for a debit.
              _close("XYZ", 75, 90, 15.30, d2, rid="r2"), _sell("XYZ", 85, 90, 6.00, d2, rid="r2")])
    r = rr.replay(st)
    up = [m for m in r["moves"] if m["kind"] == "roll_up_paid"][0]
    assert up["amount"] == -1000.0                       # (90-85) - (90-75) = -$10 x 100
    assert r["balance"] == -500.0                        # 500 in, 1000 out: overdrawn, shown honestly
    assert r["exposure"] == 1000.0                       # still $10 below the 95 anchor


def test_order_of_roll_legs_does_not_matter():
    d0, d1 = TODAY - timedelta(days=40), TODAY - timedelta(days=10)
    a = rr.replay(_st([_buy("XYZ", 100, d0, 96), _sell("XYZ", 95, 96, 3.0, d0),
                       _sell("XYZ", 75, 80, 6.20, d1, rid="r1"), _close("XYZ", 95, 80, 0.10, d1, rid="r1")]))
    b = rr.replay(_st([_buy("XYZ", 100, d0, 96), _sell("XYZ", 95, 96, 3.0, d0),
                       _close("XYZ", 95, 80, 0.10, d1, rid="r1"), _sell("XYZ", 75, 80, 6.20, d1, rid="r1")]))
    assert (a["balance"], a["exposure"]) == (b["balance"], b["exposure"]) == (500.0, 2000.0)


def test_plain_calls_and_expiries_never_touch_the_reserve():
    d0, d1 = TODAY - timedelta(days=20), TODAY - timedelta(days=13)
    st = _st([_buy("XYZ", 100, d0, 100), _sell("XYZ", 98, 100, 3.0, d0),      # ITM first call
              _close("XYZ", 98, 101, 3.0, d1)])                               # closed, no roll
    r = rr.replay(st)
    assert r["balance"] == 0.0 and r["moves"] == [] and r["exposure"] == 0.0


# --- reserve-first contributions -------------------------------------------------------
def test_contributions_top_up_the_reserve_first():
    d0 = TODAY - timedelta(days=30)
    st = _st([_buy("IWM", 300, d0, 220), _sell("IWM", 218, 220, 3.0, d0, contracts=3),
              _contrib(1000, TODAY - timedelta(days=20), 1),
              _contrib(1000, TODAY - timedelta(days=5), 2)])
    r = rr.replay(st)
    target = 3 * 100 * 220 * 0.02                         # 2% of the covered blocks = $1,320
    tops = [m["amount"] for m in r["moves"] if m["kind"] == "contribution_topup"]
    assert tops == [1000.0, target - 1000.0]               # first paycheck all in, then the rest
    assert r["balance"] == target and r["target"] == target


def test_uncovered_blocks_set_no_target():
    st = _st([_buy("IWM", 300, TODAY - timedelta(days=30), 220),
              _contrib(1000, TODAY - timedelta(days=5), 1)])
    assert rr.replay(st)["balance"] == 0.0


def test_reversed_contribution_does_not_top_up():
    d0 = TODAY - timedelta(days=30)
    st = _st([_buy("IWM", 100, d0, 220), _sell("IWM", 218, 220, 3.0, d0),
              _contrib(1000, TODAY - timedelta(days=5), 1),
              {"action": "index_entry_reversal", "ticker": "", "reverses_id": "c1",
               "date": _ts(TODAY - timedelta(days=4))}])
    assert rr.replay(st)["balance"] == 0.0


# --- excess release ------------------------------------------------------------------
def _excess_case(roll_up_day):
    """Roll-down puts $500 in; target is tiny (one $80 block -> $160); exposure $2,000
    until a roll back up to the anchor clears it, then $340 of excess remains."""
    d0, d1 = TODAY - timedelta(days=60), TODAY - timedelta(days=50)
    return _st([_buy("XYZ", 100, d0, 96), _sell("XYZ", 95, 96, 3.0, d0),
                _close("XYZ", 95, 80, 0.10, d1, rid="r1"), _sell("XYZ", 75, 80, 6.20, d1, rid="r1"),
                _close("XYZ", 75, 76, 1.05, roll_up_day, rid="r2"),
                _sell("XYZ", 95, 76, 0.10, roll_up_day, rid="r2")])


def test_excess_released_only_after_two_weekly_closes():
    # Exposure cleared 3 days ago: only today's reading qualifies -> nothing released.
    s = rr.summary(_excess_case(TODAY - timedelta(days=3)), TODAY)
    assert s["exposure"] == 0.0 and s["excess_now"] > 0 and s["excess_released"] == 0.0
    # Cleared 3 weeks ago: both Friday closes and now qualify -> released.
    s = rr.summary(_excess_case(TODAY - timedelta(days=21)), TODAY)
    assert s["excess_released"] == s["excess_now"] > 0


def test_reserve_excess_funding_is_capped_by_the_release(isolated_state, monkeypatch):
    import index_ledger
    st = _excess_case(TODAY - timedelta(days=21))
    real = rr.summary
    monkeypatch.setattr(rr, "summary", lambda state, today=None: real(state, TODAY))
    released = real(st, TODAY)["excess_released"]
    assert released > 0
    assert index_ledger.validate_funding_source("reserve_excess", cost=released, state=st) == "reserve_excess"
    with pytest.raises(ValueError, match="reserve excess"):
        index_ledger.validate_funding_source("reserve_excess", cost=released + 1, state=st)


def test_spending_released_excess_draws_the_reserve_down():
    base = _excess_case(TODAY - timedelta(days=21))
    before = rr.replay(base)["balance"]
    base["executions"].append(_buy("IWM", 1, TODAY - timedelta(days=1), 100, src="reserve_excess"))
    assert rr.replay(base)["balance"] == before - 100


def test_share_buys_cannot_spend_the_reserve(isolated_state, monkeypatch):
    """The index gate's no-margin check subtracts the derived reserve from cash."""
    import account_gate
    import strategy_mode
    monkeypatch.setattr(account_gate, "resolve_operating_cash",
                        lambda st: {"amount": 1000.0, "source": "schwab", "error": None})
    st = _st([_buy("IWM", 100, TODAY - timedelta(days=30), 220),
              _sell("IWM", 218, 220, 3.0, TODAY - timedelta(days=30)),
              _contrib(440, TODAY - timedelta(days=5), 1)])          # all of it tops up
    assert strategy_mode.position_management_reserve(st) == 440.0
    g = strategy_mode.index_entry_gate(st, "buy_shares", {"qty": 3, "price_per_share": 200.0}, 200.0)
    assert g["blocking_failures"] == ["no_margin"]                # $600 > $1,000 - $440
    g = strategy_mode.index_entry_gate(st, "buy_shares", {"qty": 2, "price_per_share": 200.0}, 200.0)
    assert g["pass"]


def test_inflow_counts_only_the_contribution_left_after_the_top_up(isolated_state):
    import index_metrics as im
    wk0 = TODAY - timedelta(days=TODAY.weekday())
    st = _st([_buy("IWM", 100, TODAY - timedelta(days=60), 220),
              _sell("IWM", 218, 220, 3.0, TODAY - timedelta(days=60)),
              _contrib(1000, wk0, 1)])
    log.recompute_derived(st)
    deed = {"ticker": "IWM", "price": 220.0, "weeklies": True, "dividend_per_block_month": 22.0,
            "rent": {"yellow": {"weekly": {"calls_per_block_week": 100.0}}}}
    out = im.compute(st, deeds={"IWM": deed}, prices={}, depth="yellow",
                     settings={"freedom_target_annual_after_tax": 67000.0, "tax_rate_pct": 25.0},
                     today=TODAY)
    assert out["weekly_inflow"]["reserve_topups"] == 440.0
    assert out["weekly_inflow"]["average"] == round((1000 - 440) / 8, 2)
    assert out["reserve"]["balance"] == 440.0 and out["reserve"]["shortfall"] == 0.0
