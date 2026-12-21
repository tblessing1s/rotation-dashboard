"""Index-accumulation Step 5: index roll rules (advisory / shadow) and the
coverage invariant (enforced)."""
import os
import tempfile
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import index_roll_rules as irr  # noqa: E402
import logging_handler as log  # noqa: E402
import strategy_mode  # noqa: E402

TODAY = date(2026, 11, 30)          # Monday


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


def _leg(strike, exp_days=4, contracts=1, entry_ext=2.0):
    return {"strike": strike, "contracts": contracts,
            "expiration": (TODAY + timedelta(days=exp_days)).isoformat(),
            "entry_extrinsic_per_share": entry_ext}


def _advise(leg, **kw):
    base = dict(ticker="IWM", spot=220.0, atr=4.0, sigma=0.20, q=0.0, light="yellow",
                cost_basis=180.0, mark=None, entry_extrinsic=leg.get("entry_extrinsic_per_share"),
                dividend=None, cadence="weekly", weekly_premium_block=100.0, reserve=1000.0,
                block_share=0.5, spent_this_week=0.0, today=TODAY)
    base.update(kw)
    return irr.advise_leg(leg, **base)


# --- strike depth by light -----------------------------------------------------------------
def test_light_sets_the_depth():
    assert irr.light_target(220, 4, "green") == 222.0       # OTM
    assert irr.light_target(220, 4, "yellow") == 218.0      # slightly ITM
    assert irr.light_target(220, 4, "red") == 216.0         # deeper ITM
    assert irr.light_target(220, 4, None) == 218.0          # unknown -> yellow, never thinner


# --- strike floor -----------------------------------------------------------------------
def test_floor_binds_on_a_roll_down_below_cost_basis_and_is_logged(isolated_state):
    # Fell to 200 under a YELLOW light; the light wants 198 but shares cost 210.
    # (RED waives the floor — see test_red_writes_itm_below_cost.)
    a = _advise(_leg(218, exp_days=1), spot=200.0, light="yellow", cost_basis=210.0, mark=0.05)
    assert a["light_target"] == 198.0 and a["floor"] == 210.0 and a["target"] == 210.0
    assert a["binds"][0]["kind"] == "strike_floor"
    assert all(c >= 210.0 for c in [a["choice"]["strike"]]) if a["choice"] else True
    # The bind is appended to the review log once per day/leg.
    advice = {"as_of": TODAY.isoformat(), "light": "yellow", "legs": [a]}
    assert irr.record_binds(advice) == 1 and irr.record_binds(advice) == 0
    assert irr.read_binds()[0]["kind"] == "strike_floor"


def test_floor_never_turns_a_roll_down_into_a_roll_up():
    """Call already below cost basis (150 < 170) and the light wants lower still:
    the floor means 'roll out in time at 150' — never 'jump up to 170'."""
    a = _advise(_leg(150, exp_days=1), spot=144.0, atr=3.0, light="green", cost_basis=170.0,
                mark=0.05)
    assert a["floor"] == 170.0 and a["target"] == 150.0
    assert a["binds"][0]["kind"] == "strike_floor"
    if a["choice"]:
        assert a["choice"]["strike"] == 150.0
    plan = irr.best_roll(spot=144.0, sigma=0.2, q=0.0, current_strike=150.0, buyback=0.05,
                         contracts=1, target=150.0, floor=170.0, budget_amt=0.0, cadence_days=7)
    assert plan["choice"]["strike"] == 150.0


def test_floor_does_not_touch_rolls_that_stay_above_basis():
    a = _advise(_leg(218), spot=210.0, light="red", cost_basis=150.0)
    assert a["binds"] == [] and a["target"] == a["light_target"]


# --- budget ----------------------------------------------------------------------------
def test_budget_is_the_smallest_of_three_limits():
    b = irr.budget(reserve=890, block_share=22000 / 44500, weekly_premium_block=85,
                   spent_this_week=0, contracts=1)
    assert b["reserve_share"] == pytest.approx(440.0, abs=0.01)
    assert b["payback_limit"] == 340.0
    assert b["weekly_remaining"] == 222.5
    assert b["amount"] == 222.5 and b["binding"] == "weekly_cap"
    assert irr.budget(reserve=0, block_share=1, weekly_premium_block=85, spent_this_week=0,
                      contracts=1)["amount"] == 0.0
    assert irr.budget(reserve=-500, block_share=1, weekly_premium_block=85, spent_this_week=0,
                      contracts=1)["amount"] == 0.0


# --- the rally ladder ----------------------------------------------------------------------
def test_rally_climbs_as_high_as_the_budget_allows():
    """IWM ran from 220 to 232 through a 220 call; GREEN wants ~234. The chosen
    roll is the highest strike whose net cost fits the budget."""
    leg = _leg(220, exp_days=1, entry_ext=1.5)
    a = _advise(leg, spot=232.0, light="green", mark=12.20, reserve=890.0, block_share=1.0,
                weekly_premium_block=85.0)
    assert a["due"] and a["action"] in ("roll", "pause")
    ch = a["choice"]
    assert ch["net"] >= -a["budget"]["amount"] - 1e-6
    assert ch["strike"] > 220.0
    # Nothing higher fits the budget.
    plan = irr.best_roll(spot=232.0, sigma=0.20, q=0.0, current_strike=220.0, buyback=12.20,
                         contracts=1, target=a["target"], floor=a["floor"],
                         budget_amt=a["budget"]["amount"], cadence_days=7)
    assert plan["choice"]["strike"] == ch["strike"]


def test_zero_reserve_means_credit_rolls_only():
    a = _advise(_leg(220, exp_days=1, entry_ext=1.5), spot=232.0, light="green", mark=12.20,
                reserve=0.0)
    assert a["budget"]["amount"] == 0.0
    assert a["choice"]["net"] >= 0 and a["branch"] == "a_credit"


def test_ladder_escalates_when_nothing_fits():
    # A deep-ITM call worth far more than any 6-week call at or above it, no reserve.
    p = irr.best_roll(spot=300.0, sigma=0.05, q=0.0, current_strike=200.0, buyback=150.0,
                      contracts=1, target=305.0, floor=250.0, budget_amt=0.0, cadence_days=7)
    assert p["choice"] is None and p["branch"] == "c_escalate" and p["fallback"]


def test_escalation_is_advice_and_logged(isolated_state, monkeypatch):
    monkeypatch.setattr(irr, "best_roll", lambda **k: {"choice": None, "branch": "c_escalate",
                                                       "fallback": {"strike": 220, "net": -50},
                                                       "candidates": 3})
    a = _advise(_leg(220, exp_days=1), spot=232.0, light="green", mark=12.2)
    assert a["action"] == "escalate" and a["binds"][0]["kind"] == "rally_escalation"
    irr.record_binds({"as_of": TODAY.isoformat(), "legs": [a]})
    assert irr.read_binds()[-1]["kind"] == "rally_escalation"


def test_not_due_means_hold():
    a = _advise(_leg(218, exp_days=4, entry_ext=2.0), mark=2.5)      # little captured, 4 DTE
    assert not a["due"] and a["action"] == "hold" and a["choice"] is None


# --- ex-dividend guard ---------------------------------------------------------------------
def test_ex_div_guard_flags_only_when_time_value_is_below_the_dividend():
    ex = (TODAY + timedelta(days=2)).isoformat()                     # 2 trading days
    # ITM 210 call at 220, mark 10.05 -> $0.05 time value left < $0.80 dividend.
    a = _advise(_leg(210, exp_days=4), mark=10.05, dividend={"ex_date": ex, "amount": 0.80})
    assert a["ex_dividend"] and a["due"] and "ex-dividend" in " ".join(a["due_reasons"])
    b = _advise(_leg(210, exp_days=4), mark=11.20, dividend={"ex_date": ex, "amount": 0.80})
    assert b["ex_dividend"] is None
    far = (TODAY + timedelta(days=10)).isoformat()
    c = _advise(_leg(210, exp_days=14), mark=10.05, dividend={"ex_date": far, "amount": 0.80})
    assert c["ex_dividend"] is None


def test_trading_days_skip_weekends():
    assert irr.trading_days_until(date(2026, 12, 7), date(2026, 12, 4)) == 1   # Fri -> Mon


# --- coverage rule (shadow) ----------------------------------------------------------------
def test_premium_floor_pauses_a_call_that_pays_too_little():
    # Ultra-calm market: the premium can't clear 0.10%/wk of the block.
    a = _advise(_leg(218, exp_days=1), sigma=0.004, atr=0.5, mark=2.0, light="green")
    assert a["action"] == "pause"


def _uptrend(n=60, start=200.0, step=0.9):
    c = pd.Series([start + i * step for i in range(n)], index=pd.bdate_range("2026-09-01", periods=n))
    return pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c, "Volume": 1e6})


def test_strong_green_uptrend_detection():
    df = _uptrend()
    assert irr.strong_uptrend(df, 2.0, "green") is True
    assert irr.strong_uptrend(df, 2.0, "yellow") is False
    assert irr.strong_uptrend(_uptrend(step=0.0), 2.0, "green") is False


# --- cap cost (shadow) -------------------------------------------------------------------
def test_cap_cost_compares_upside_given_away_with_time_value_earned(monkeypatch):
    import regime_history
    monkeypatch.setattr(regime_history, "series",
                        lambda: [{"date": "2026-11-02", "published_regime": "green"}])
    st = {"executions": [
        {"action": "sell_short", "ticker": "IWM", "strike": 222, "stock_price": 220,
         "contracts": 1, "premium_per_share": 1.2, "date": "2026-11-02T15:00:00Z"},
        {"action": "close_short", "ticker": "IWM", "strike": 222, "stock_price": 231,
         "contracts": 1, "close_price_per_share": 9.1, "net_juice_total": 110.0,
         "date": "2026-11-06T15:00:00Z"}]}
    g = irr.cap_cost(st)["by_light"]["green"]
    assert g["given_away"] == 900.0 and g["earned"] == 110.0 and g["cap_cost"] == 790.0


# --- the coverage invariant (enforced, index mode only) ---------------------------------
def _book(execs):
    st = log.load_state()
    st["executions"] = execs
    log.save_state(st)


def test_index_mode_refuses_a_call_without_a_whole_block_of_the_same_fund(isolated_state):
    import executor
    strategy_mode.set_mode(strategy_mode.INDEX)
    _book([{"action": "buy_shares", "ticker": "SPYM", "qty": 100, "price_per_share": 75,
            "execution_total": 7500, "date": "2026-11-02T15:00:00Z"}])
    # 100 SPYM + 0 SPY -> no SPY call is possible (cross-symbol coverage).
    with pytest.raises(ValueError, match="Coverage"):
        executor.execute({"action": "sell_short", "ticker": "SPY", "strike": 600, "contracts": 1,
                          "premium_per_share": 3.0, "stock_price": 600.0})
    # Two SPYM calls on one block -> refused.
    with pytest.raises(ValueError, match="Coverage"):
        executor.execute({"action": "sell_short", "ticker": "SPYM", "strike": 75, "contracts": 2,
                          "premium_per_share": 0.5, "stock_price": 75.0})


def test_index_mode_refuses_a_share_sale_that_leaves_a_call_naked(isolated_state):
    import executor
    strategy_mode.set_mode(strategy_mode.INDEX)
    _book([{"action": "buy_shares", "ticker": "IWM", "qty": 100, "price_per_share": 220,
            "execution_total": 22000, "date": "2026-11-02T15:00:00Z"},
           {"action": "sell_short", "ticker": "IWM", "strike": 222, "contracts": 1,
            "premium_per_share": 1.2, "premium_total": 120, "stock_price": 220,
            "date": "2026-11-02T15:05:00Z"}])
    with pytest.raises(ValueError, match="Coverage"):
        executor.execute({"action": "sell_shares", "ticker": "IWM", "qty": 50,
                          "price_per_share": 221.0, "stock_price": 221.0})


def test_legacy_mode_keeps_its_old_sell_short_behavior(isolated_state):
    """Legacy has no executor-side coverage check (unchanged); the call books."""
    import executor
    _book([])
    executor.execute({"action": "sell_short", "ticker": "SPY", "strike": 600, "contracts": 1,
                      "premium_per_share": 3.0, "stock_price": 600.0})
    assert [e["action"] for e in log.load_state()["executions"]] == ["sell_short"]


def test_advice_is_never_imported_by_the_decision_path():
    here = os.path.dirname(__file__)
    for mod in ("recommendation_engine.py", "recommendation_runner.py", "executor.py",
                "recommendation_auto_execute.py", "autopilot.py", "alerts.py"):
        with open(os.path.join(here, mod)) as f:
            assert "index_roll_rules" not in f.read(), mod


# --- the flywheel's first call after an assignment ------------------------------------
def test_first_call_strike_by_light_never_below_the_adjusted_basis():
    import index_roll_rules as irr
    from datetime import date
    today = date(2026, 12, 2)
    kw = dict(spot=500.0, atr=8.0, sigma=0.18, q=0.012, today=today)
    g = irr.first_call(light="green", adjusted_basis=490.0, cadence="weekly", **kw)
    assert g["strike"] == 504.0 and not g["floor_binds"]          # spot + 0.5 ATR
    assert g["expiration"] == "2026-12-04" and g["premium_total"] > 0   # Wednesday: this week
    thu = irr.first_call(light="green", adjusted_basis=490.0, cadence="weekly",
                         **{**kw, "today": date(2026, 12, 3)})
    assert thu["expiration"] == "2026-12-11"                          # Thursday: next week
    gf = irr.first_call(light="green", adjusted_basis=505.3, cadence="weekly", **kw)
    # Green wants spot + ½ ATR = 504, but the adjusted basis 505.30 floors it at 505.5.
    assert gf["light_target"] == 504.0 and gf["strike"] == 505.5 and gf["floor_binds"]
    y = irr.first_call(light="yellow", adjusted_basis=498.3, cadence="weekly", **kw)
    # Yellow wants 496; 496 + its premium covers 498.30, so the break-even floor allows it.
    assert y["strike"] == 496.0 and y["breakeven_floor"] == 496.0 and not y["floor_binds"]
    assert y["strike"] + y["premium_per_share"] >= 498.3
    r = irr.first_call(light="red", adjusted_basis=496.7, cadence="weekly", **kw)
    # Red goes in the money for protection even under cost: spot − 1 ATR = 492.
    assert r["strike"] == 492.0 and r["floor_waived"] and not r["floor_binds"]
    bc = r["below_cost"]
    assert bc["protects_to"] == round(500.0 - r["premium_per_share"], 2)
    assert bc["if_called_per_share"] == round(492.0 + r["premium_per_share"] - 496.7, 2)
    m = irr.first_call(light="yellow", adjusted_basis=None, cadence="monthly", **kw)
    assert m["expiration"] == "2026-12-18" and m["strike"] == 496.0


def test_adjusted_basis_subtracts_assigned_put_premium(monkeypatch):
    import index_roll_rules as irr
    import swap_opportunities
    import fund_deck
    import logging_handler as log
    lots = {"IWM": [{"date": "2026-11-13", "qty": 100, "price": 500.0}]}
    monkeypatch.setattr(swap_opportunities, "tax_lots", lambda st: lots)
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st=None: [{"funds": [{"ticker": "IWM"}]}])
    execs = [
        {"action": "put_opened", "date": "2026-11-02", "ticker": "IWM", "id": "a", "strike": 500,
         "expiration": "2026-11-06", "contracts": 1, "premium_total": 180.0, "commission": 0.65},
        {"action": "put_closed", "date": "2026-11-06", "ticker": "IWM", "id": "b", "strike": 500,
         "expiration": "2026-11-06", "reason": "expired_worthless"},
        {"action": "put_opened", "date": "2026-11-09", "ticker": "IWM", "id": "c", "strike": 500,
         "expiration": "2026-11-13", "contracts": 1, "premium_total": 150.0, "commission": 0.65},
        {"action": "put_assigned", "date": "2026-11-13", "ticker": "IWM", "id": "d", "strike": 500,
         "expiration": "2026-11-13", "shares_received": 100, "assignment_date": "2026-11-13"},
    ]
    monkeypatch.setattr(log, "derived_executions", lambda st: execs)
    ab = irr._adjusted_basis({}, "IWM")
    assert ab["basis"] == 500.0 and ab["put_credit"] == pytest.approx(328.7)
    assert ab["adjusted"] == pytest.approx(500 - 3.287, abs=1e-4)
    monkeypatch.setattr(log, "derived_executions", lambda st: [])
    assert irr._adjusted_basis({}, "IWM")["adjusted"] == 500.0


# --- ex-dividend early assignment on calls (flywheel #1, 2026-12-03) ------------------------
DIV = 0.80


def _div(ex):
    return {"ex_date": ex, "amount": DIV, "source": "estimated"}


def test_exdiv_high_three_trading_days_out_rolls_past_the_dividend():
    # Monday; ex-date Thursday 12-03 (eve Wednesday), call expires Friday 12-04, $10 ITM.
    a = _advise(_leg(210.0, exp_days=4, entry_ext=None), dividend=_div("2026-12-03"))
    x = a["ex_dividend"]
    assert x["level"] == "high" and x["eve"] == "2026-12-02" and x["trading_days"] == 3
    assert x["extrinsic_at_eve"] < DIV and a["due"] and "ex-dividend assignment risk" in a["due_reasons"]
    # The roll it suggests is still worth more than the dividend on the eve.
    assert a["choice"]["clears_exdiv"] is True
    assert a["ex_dividend_watch"] is None


def test_exdiv_watch_a_week_out_is_a_heads_up_not_due():
    # Ex-date Tuesday 12-08 (6 trading days), call to 12-11, deep ITM.
    a = _advise(_leg(200.0, exp_days=11, entry_ext=None), dividend=_div("2026-12-08"))
    w = a["ex_dividend_watch"]
    assert w["level"] == "watch" and w["eve"] == "2026-12-07" and a["ex_dividend"] is None
    assert not a["due"] and any("Plan to roll before 2026-12-07" in f for f in a["flags"])


def test_no_exdiv_risk_when_out_of_the_money_after_expiry_or_rich_in_time_value():
    assert _advise(_leg(230.0, exp_days=4), dividend=_div("2026-12-03"))["ex_dividend"] is None
    assert _advise(_leg(210.0, exp_days=4, entry_ext=None),
                   dividend=_div("2026-12-10"))["ex_dividend"] is None          # ex after expiry
    rich = _advise(_leg(219.0, exp_days=4, entry_ext=None), mark=3.5, dividend=_div("2026-12-03"))
    assert rich["ex_dividend"] is None                                         # $2.50 time value
    assert _advise(_leg(210.0, exp_days=4), dividend={"ex_date": "2026-12-03", "amount": None})["ex_dividend"] is None


def test_eve_projection_decays_todays_time_value():
    now = irr.extrinsic_at(spot=220, strike=219, sigma=0.2, q=0, days_left=10, now_days_left=10, now_extrinsic=1.0)
    eve = irr.extrinsic_at(spot=220, strike=219, sigma=0.2, q=0, days_left=2, now_days_left=10, now_extrinsic=1.0)
    assert now == pytest.approx(1.0) and 0 < eve < 0.6
    assert irr.ex_eve(date(2026, 12, 7)) == date(2026, 12, 4)                 # Monday ex -> Friday eve


def test_dividend_for_estimates_etf_ex_dates_from_history(monkeypatch):
    import dividend_history
    import dividends
    monkeypatch.setattr(dividends, "cached_dividend", lambda t: {"ex_date": None, "amount": None})
    hist = {"IWM": {"events": [{"ex_date": d, "amount": a} for d, a in (
        ("2025-12-15", 0.70), ("2026-03-16", 0.55), ("2026-06-15", 0.60), ("2026-09-14", 0.65))]}}
    monkeypatch.setattr(dividend_history, "_read", lambda: hist)
    d = irr.dividend_for("IWM", date(2026, 12, 1))
    assert d["source"] == "estimated" and d["amount"] == 0.65 and d["ex_date"].startswith("2026-12")
    # The provider wins when it has a future ex-date; history fills a missing amount.
    monkeypatch.setattr(dividends, "cached_dividend", lambda t: {"ex_date": "2026-12-14", "amount": None,
                                                                 "source": "provider"})
    assert irr.dividend_for("IWM", date(2026, 12, 1)) == {"ex_date": "2026-12-14", "amount": 0.65,
                                                          "source": "provider"}


def test_first_call_warns_when_an_itm_call_spans_the_ex_date():
    kw = dict(spot=500.0, atr=8.0, sigma=0.18, q=0.012, adjusted_basis=None, cadence="weekly",
              today=date(2026, 12, 2), dividend={"ex_date": "2026-12-04", "amount": 1.6})
    red = irr.first_call(light="red", **kw)                                   # 492, in the money
    assert red["ex_dividend_risk"]["eve"] == "2026-12-03"
    assert irr.first_call(light="green", **kw)["ex_dividend_risk"] is None   # 504, out of the money


def test_red_writes_itm_below_cost(isolated_state, monkeypatch):
    # Fell to 200 under RED; shares cost 210: the roll may go down to the red target.
    a = _advise(_leg(218, exp_days=1), spot=200.0, light="red", cost_basis=210.0, mark=0.05)
    assert a["floor_waived"] and a["floor"] == 210.0 and a["target"] == 196.0
    assert not a["binds"] and any("below your (adjusted) cost" in f for f in a["flags"])
    # The switch is a reviewed constant: off -> the floor binds again.
    monkeypatch.setattr(config, "INDEX_RED_ITM_BELOW_COST", False)
    b = _advise(_leg(218, exp_days=1), spot=200.0, light="red", cost_basis=210.0, mark=0.05)
    assert b["target"] == 210.0 and b["binds"][0]["kind"] == "strike_floor"
    # A first call over cost is unaffected (nothing to waive).
    monkeypatch.setattr(config, "INDEX_RED_ITM_BELOW_COST", True)
    fc = irr.first_call(spot=500.0, atr=8.0, sigma=0.18, q=0.0, light="red", adjusted_basis=480.0,
                        cadence="weekly", today=date(2026, 12, 2))
    assert fc["strike"] == 492.0 and fc["below_cost"] is None


def test_calls_follow_the_worse_of_the_market_and_the_fund_light(isolated_state, monkeypatch):
    import rollup_reserve
    monkeypatch.setattr(rollup_reserve, "summary", lambda st, today=None: {"balance": 0.0})
    _book([{"action": "buy_shares", "ticker": "EEM", "qty": 300, "price_per_share": 58.5,
            "execution_total": 17550, "date": "2026-12-18T21:00:00Z"}])
    st = log.load_state()
    m = {"spot": 57.07, "atr": 0.8, "sigma": 0.18, "q": 0.0, "cadence": "weekly", "dividend": None}
    green = irr.advise(st, market={"EEM": m}, light="green", today=date(2026, 12, 21))
    assert green["first_calls"]["EEM"]["light"] == "green"
    red = irr.advise(st, market={"EEM": {**m, "fund_light": {"color": "red", "score": 0}}},
                     light="green", today=date(2026, 12, 21))
    fc = red["first_calls"]["EEM"]
    # Green market, red fund -> red: spot − 1 ATR = 56.27 -> 56.5, in the money under the 58.50 cost.
    assert fc["light"] == "red" and red["fund_lights"]["EEM"] == "red"
    assert fc["strike"] == 56.5 and fc["floor_waived"] and fc["below_cost"]["if_called_per_share"] < 0
    assert red["light"] == "green"                     # the market's light is still reported


def test_cadence_is_monthly_only_when_weeklies_are_known_absent():
    assert irr.cadence_for(True) == "weekly"
    assert irr.cadence_for(None) == "weekly"          # unknown (cold cache) is not "no weeklies"
    assert irr.cadence_for(False) == "monthly"


# --- red: roll or let it be called ------------------------------------------------------
def _eem_leg(prem=1.64):
    return {**_leg(56.0, exp_days=1, contracts=3, entry_ext=0.45), "premium_per_share": prem}


def test_red_itm_call_near_break_even_is_let_go(isolated_state):
    # EEM 57.19, 56 call sold for 1.64, cost 57.71: called -> 56 + 1.64 − 57.71 = −0.07 (inside $0.10).
    a = _advise(_eem_leg(), spot=57.19, atr=1.39, light="red", cost_basis=57.71, mark=1.20)
    assert a["due"] and a["if_called"] == -0.07
    assert a["action"] == "let_go" and a["choice"] is None
    assert any("let it be called at 56" in f for f in a["flags"])


def test_red_itm_call_well_under_cost_rolls_for_credit(isolated_state):
    # Sold for only 1.30: called -> −0.41 — roll on (a credit lowers the cost first).
    a = _advise(_eem_leg(1.30), spot=57.19, atr=1.39, light="red", cost_basis=57.71, mark=1.20)
    assert a["if_called"] == -0.41 and a["action"] != "let_go"
    # Earlier calls' premium counts: +0.40/share already earned -> −0.01 -> let it go.
    b = _advise(_eem_leg(1.30), spot=57.19, atr=1.39, light="red", cost_basis=57.71, mark=1.20,
                earlier_calls_ps=0.40)
    assert b["if_called"] == -0.01 and b["action"] == "let_go"


def test_yellow_or_green_keeps_the_block_and_otm_red_is_not_let_go(isolated_state):
    y = _advise(_eem_leg(), spot=57.19, atr=1.39, light="yellow", cost_basis=57.71, mark=1.20)
    assert y["action"] != "let_go" and y["if_called"] == -0.07
    otm = _advise({**_eem_leg(0.40), "strike": 58.0}, spot=57.19, atr=1.39, light="red", cost_basis=57.71,
                  mark=0.02)
    assert otm["action"] != "let_go"            # out of the money: nothing to be called
    not_due = _advise({**_eem_leg(), "expiration": (TODAY + timedelta(days=6)).isoformat()},
                      spot=57.19, atr=1.39, light="red", cost_basis=57.71, mark=1.60, entry_extrinsic=0.45)
    assert not_due["action"] == "hold"


def test_earlier_call_credit_counts_closed_calls_since_the_shares_arrived(isolated_state):
    _book([{"action": "buy_shares", "ticker": "EEM", "qty": 100, "price_per_share": 58.5,
            "execution_total": 5850, "date": "2026-12-18T21:00:00Z"},
           {"action": "sell_short", "ticker": "EEM", "strike": 57, "contracts": 1, "premium_per_share": 1.0,
            "premium_total": 100.0, "date": "2026-12-21T15:00:00Z", "expiration": "2026-12-24"},
           {"action": "close_short", "ticker": "EEM", "strike": 57, "contracts": 1, "close_price_per_share": 0.6,
            "date": "2026-12-23T15:00:00Z", "expiration": "2026-12-24"},
           {"action": "sell_short", "ticker": "EEM", "strike": 56, "contracts": 1, "premium_per_share": 1.5,
            "premium_total": 150.0, "date": "2026-12-23T15:00:00Z", "expiration": "2026-12-31"}])
    st = log.load_state()
    open_legs = [{"entry_premium_total": 150.0}]
    assert irr._earlier_call_credit_ps(st, "EEM", open_legs) == 0.40      # (100 − 60) / 100


def test_yellow_breakeven_floor_only_as_low_as_the_premium_covers(monkeypatch):
    kw = dict(spot=500.0, atr=8.0, sigma=0.18, q=0.0, dte=7)
    # Cost far above: no strike's premium covers it -> the plain floor.
    hi = irr.call_strike(light="yellow", basis=520.0, **kw)
    assert hi["strike"] == 520.0 and hi["breakeven_floor"] is None and hi["floor_binds"]
    # Cost just above the target: the lowest strike whose strike + premium >= cost.
    mid = irr.call_strike(light="yellow", basis=500.5, **kw)
    k = mid["strike"]
    assert 496.0 <= k < 500.5 and k + irr.call_value(500.0, k, 7, 0.18) >= 500.5
    assert k - 0.5 < 496.0 or (k - 0.5) + irr.call_value(500.0, k - 0.5, 7, 0.18) < 500.5
    # Green never uses it; switched off, yellow floors at cost again.
    assert irr.call_strike(light="green", basis=505.3, **kw)["strike"] == 505.5
    monkeypatch.setattr(config, "INDEX_YELLOW_BREAKEVEN_FLOOR", False)
    assert irr.call_strike(light="yellow", basis=500.5, **kw)["strike"] == 500.5


def test_option_chain_screen_uses_the_farms_strike(isolated_state, monkeypatch):
    import csp_flywheel
    _book([{"action": "buy_shares", "ticker": "EEM", "qty": 300, "price_per_share": 57.71,
            "execution_total": 17313, "date": "2026-12-18T21:00:00Z"}])
    st = log.load_state()
    monkeypatch.setattr(csp_flywheel, "fund_light_for", lambda t, df=None: {"color": "red", "greens": 0})
    r = irr.screen_call_strike(st, "EEM", 57.27, 1.39, "green")
    # Green market, red fund -> red: 57.27 − 1.39 = 55.88 -> 56, under the 57.71 cost (waived).
    assert r["light"] == "red" and r["strike"] == 56.0 and r["floor_waived"]
    assert "price − 1 ATR" in r["label"] and "below your $57.71 cost" in r["label"]
    monkeypatch.setattr(csp_flywheel, "fund_light_for", lambda t, df=None: {"color": "green", "greens": 4})
    g = irr.screen_call_strike(st, "EEM", 57.27, 1.39, "green")
    assert g["light"] == "green" and g["strike"] == 58.0 and not g["floor_waived"]
