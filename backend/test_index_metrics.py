"""Index-accumulation Step 3: derived block metrics (shadow, zero authority)."""
import math
import os
import tempfile
from datetime import date, timedelta

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import index_metrics as im  # noqa: E402
import logging_handler as log  # noqa: E402

TODAY = date(2026, 11, 30)          # a Monday
SETTINGS = {"freedom_target_annual_after_tax": 67000.0, "tax_rate_pct": 25.0,
            "contribution_per_paycheck": 1000.0, "paychecks_per_month": 2}
WPM = 365 / 7 / 12


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


def _deed(t, price, wk, div_mo, weeklies=True):
    cad = "weekly" if weeklies else "monthly"
    return {"ticker": t, "price": price, "weeklies": weeklies,
            "dividend_per_block_month": div_mo,
            "rent": {"yellow": {cad: {"calls_per_block_week": wk}}}}


def _state(execs):
    st = log.load_state()
    st["executions"] = execs
    log.recompute_derived(st)
    return st


def _buy(t, qty, day, px=100.0):
    return {"action": "buy_shares", "ticker": t, "qty": qty, "price_per_share": px,
            "execution_total": px * qty, "date": f"{day.isoformat()}T15:00:00Z"}


def _sell(t, day, contracts=1):
    return {"action": "sell_short", "ticker": t, "contracts": contracts, "strike": 100.0,
            "premium_per_share": 1.0, "date": f"{day.isoformat()}T15:00:00Z"}


def _close(t, day, net, contracts=1):
    return {"action": "close_short", "ticker": t, "contracts": contracts,
            "net_juice_total": net, "date": f"{day.isoformat()}T15:00:00Z"}


def _compute(st, deeds, prices=None, settings=SETTINGS):
    return im.compute(st, deeds=deeds, prices=prices or {}, depth="yellow",
                      settings=settings, today=TODAY)


# --- block math -------------------------------------------------------------------
def test_block_math_and_quote_change(isolated_state):
    st = _state([_buy("IWM", 250, TODAY - timedelta(days=10), 220)])
    deeds = {"IWM": _deed("IWM", 220.0, 100.0, 22.0)}
    a = _compute(st, deeds, {"IWM": (220.0, "quote")})["funds"]["IWM"]
    assert (a["blocks_owned"], a["shares_to_next_block"]) == (2, 50)
    assert a["dollars_to_next_block"] == 50 * 220.0
    b = _compute(st, deeds, {"IWM": (230.0, "quote")})["funds"]["IWM"]
    # Only the dollars move with the quote.
    assert {k: v for k, v in a.items() if k not in ("dollars_to_next_block", "price", "block_cost",
                                                   "income_per_dollar_month")} == \
           {k: v for k, v in b.items() if k not in ("dollars_to_next_block", "price", "block_cost",
                                                   "income_per_dollar_month")}
    assert b["dollars_to_next_block"] == 50 * 230.0


# --- conservative juice: model first, realized after 20 weeks ------------------------------
def test_short_history_uses_the_labelled_model(isolated_state):
    st = _state([_buy("IWM", 100, TODAY - timedelta(weeks=5), 220),
                 _close("IWM", TODAY - timedelta(weeks=1), 140.0)])
    f = _compute(st, {"IWM": _deed("IWM", 220.0, 100.0, 22.0)})["funds"]["IWM"]
    assert f["juice_source"] == "estimated" and f["realized_weeks_held"] < 20
    assert f["conservative_weekly_juice_per_block"] == 100.0
    assert f["monthly_per_block"] == pytest.approx(100 * WPM + 22.0, abs=0.01)


def test_realized_median_after_20_weeks_counts_empty_weeks(isolated_state):
    start = TODAY - timedelta(weeks=30)
    execs = [_buy("IWM", 200, start, 220), _sell("IWM", start, 2)]
    # 30 weeks holding 2 blocks; income in 20 of them ($240/wk => $120/block/wk),
    # nothing in 10 (holidays, skipped weeks). Median per block = $120.
    for i in range(1, 31):
        if i % 3:
            execs.append(_close("IWM", start + timedelta(weeks=i, days=4), 240.0, 2))
    st = _state(execs)
    f = _compute(st, {"IWM": _deed("IWM", 220.0, 999.0, 22.0)})["funds"]["IWM"]
    assert f["juice_source"] == "realized" and f["realized_weeks_held"] >= 20
    assert f["conservative_weekly_juice_per_block"] == 120.0


def test_monthly_call_fund_is_measured_per_cycle_not_per_week(isolated_state):
    """A monthly-call fund earns in one week of four. A per-week median would read
    $0; measured per 4-week cycle it reads the real rate."""
    start = TODAY - timedelta(weeks=28)
    execs = [_buy("SPYM", 100, start, 75), _sell("SPYM", start)]
    for i in range(4, 29, 4):
        execs.append(_close("SPYM", start + timedelta(weeks=i, days=-3), 108.0))
    st = _state(execs)
    f = _compute(st, {"SPYM": _deed("SPYM", 75.0, 50.0, 7.5, weeklies=False)})["funds"]["SPYM"]
    assert f["cadence"] == "monthly" and f["juice_source"] == "realized"
    assert f["conservative_weekly_juice_per_block"] == pytest.approx(108 / 4, abs=0.01)


# --- dividends ----------------------------------------------------------------------
def test_dividend_basis_switches_to_booked_ttm_after_a_year(isolated_state):
    def div(day, ps):
        return {"action": "dividend_income", "ticker": "SPY", "amount": ps * 100, "shares": 100,
                "per_share": ps, "pay_date": day.isoformat(), "ex_date": day.isoformat(),
                "date": f"{day.isoformat()}T15:00:00Z"}
    young = _state([_buy("SPY", 100, TODAY - timedelta(days=200), 600),
                    div(TODAY - timedelta(days=100), 1.8)])
    f = _compute(young, {"SPY": _deed("SPY", 600.0, 200.0, 60.0)})["funds"]["SPY"]
    assert f["dividend_basis"] == "quoted_yield" and f["monthly_dividend_per_block"] == 60.0
    old = _state([_buy("SPY", 100, TODAY - timedelta(days=500), 600)] +
                 [div(TODAY - timedelta(days=d), 1.8) for d in (400, 300, 210, 120, 30)])
    f = _compute(old, {"SPY": _deed("SPY", 600.0, 200.0, 60.0)})["funds"]["SPY"]
    assert f["dividend_basis"] == "booked_ttm"
    assert f["monthly_dividend_per_block"] == round(4 * 1.8 * 100 / 12, 2)   # last 365 days only


# --- freedom math, inflow and ETA (fixed fixture -> exact numbers) ---------------------------
def test_freedom_gauge_blocks_to_freedom_and_eta(isolated_state):
    wk0 = TODAY - timedelta(days=TODAY.weekday())
    execs = [_buy("IWM", 300, TODAY - timedelta(days=60), 220),
             _buy("SPYM", 40, TODAY - timedelta(days=20), 75)]
    # Trailing 8 weeks: $100 realized extrinsic every week + $1,000 contributed
    # every other week => inflow = (800 + 4000) / 8 = $600/week.
    for i in range(8):
        execs.append(_close("IWM", wk0 - timedelta(weeks=i) + timedelta(days=1), 100.0, 3))
    st = _state(execs)
    for i in range(0, 8, 2):
        st["executions"].append({"action": "contribution", "ticker": "", "amount": 1000.0,
                                 "id": f"c{i}", "date": f"{(wk0 - timedelta(weeks=i)).isoformat()}T12:00:00Z"})
    st["executions"].append({"action": "doodad_logged", "ticker": "", "amount": 9999.0,
                             "id": "d1", "date": f"{wk0.isoformat()}T12:00:00Z"})
    deeds = {"IWM": _deed("IWM", 220.0, 100.0, 22.0), "SPYM": _deed("SPYM", 75.0, 30.0, 7.5, False)}
    out = _compute(st, deeds, {"IWM": (220.0, "quote"), "SPYM": (75.0, "quote")})

    iwm_mo = 100 * WPM + 22.0                                   # model (short history)
    assert out["conservative_monthly_passive"] == pytest.approx(3 * iwm_mo, abs=0.02)
    assert out["weekly_inflow"]["average"] == 600.0              # the doodad changes nothing
    assert out["weekly_extrinsic_realized"]["trailing_avg_per_block"] == pytest.approx(100 / 3, abs=0.01)

    # IWM scores higher per dollar ((100*WPM+22)/22000 = 2.08%/mo vs SPYM's
    # (30*WPM+7.5)/7500 = 1.84%), but the 40-share SPYM block is in progress, so
    # one-block-at-a-time keeps the money there: 60 shares * $75 at $600/week.
    nb = out["next_block"]
    assert nb["target"] == "SPYM" and nb["stage"] == "rotation"
    assert nb["runner_up"] == "IWM"
    assert nb["dollars_to_go"] == 60 * 75.0
    assert nb["eta_weeks"] == round(4500 / 600, 1)
    assert [r["ticker"] for r in out["allocation"]["ranking"]] == ["IWM", "SPYM"]

    gross = 67000 / 0.75 / 12
    fr = out["freedom"]
    assert fr["gross_monthly_target"] == round(gross, 2)
    assert fr["gauge_pct"] == round(3 * iwm_mo / gross * 100, 2)
    spym_mo = 30 * WPM + 7.5                                    # blocks of the target fund
    assert fr["blocks_to_freedom"] == math.ceil((gross - 3 * iwm_mo) / spym_mo)


def test_replay_is_deterministic(isolated_state):
    st = _state([_buy("IWM", 250, TODAY - timedelta(days=10), 220)])
    deeds = {"IWM": _deed("IWM", 220.0, 100.0, 22.0)}
    assert _compute(st, deeds) == _compute(st, deeds)


def test_metrics_api_and_zero_authority(isolated_state, monkeypatch):
    import app as app_module
    import fund_deck
    monkeypatch.setattr(fund_deck, "deck", lambda state=None, warm=True: {
        "sets": [{"deeds": [_deed("IWM", 220.0, 100.0, 22.0)]}], "default_depth": "yellow"})
    import data_handler
    monkeypatch.setattr(data_handler, "latest_quote", lambda t: {"price": 221.0})
    monkeypatch.setattr(data_handler, "get_daily", lambda t, force=False: None)
    r = app_module.app.test_client().get("/api/index/metrics")
    assert r.status_code == 200 and r.get_json()["authority"] == "none"
    here = os.path.dirname(__file__)
    for mod in ("recommendation_engine.py", "recommendation_runner.py", "executor.py",
                "scan_verdict.py", "account_gate.py", "alerts.py", "autopilot.py"):
        with open(os.path.join(here, mod)) as f:
            assert "index_metrics" not in f.read(), mod


def test_blocks_held_without_calls_use_the_model_not_zero(isolated_state):
    """Weeks before the first call ever written don't count as zero-income weeks."""
    st = _state([_buy("QQQ", 200, TODAY - timedelta(weeks=40), 500)])
    f = _compute(st, {"QQQ": _deed("QQQ", 500.0, 250.0, 20.0)})["funds"]["QQQ"]
    assert f["juice_source"] == "estimated" and f["conservative_weekly_juice_per_block"] == 250.0


def test_realized_above_the_model_is_capped(isolated_state):
    start = TODAY - timedelta(weeks=26)
    execs = [_buy("IWM", 100, start, 220), _sell("IWM", start)]
    execs += [_close("IWM", start + timedelta(weeks=i, days=4), 300.0) for i in range(1, 27)]
    f = _compute(_state(execs), {"IWM": _deed("IWM", 220.0, 100.0, 22.0)})["funds"]["IWM"]
    assert f["realized_weekly_per_block"] == 300.0
    assert f["juice_source"] == "realized_capped_at_model"
    assert f["conservative_weekly_juice_per_block"] == 100.0


def test_non_deck_holdings_are_listed_not_counted(isolated_state):
    st = _state([_buy("AAPL", 300, TODAY - timedelta(days=30), 180),
                 _buy("IWM", 100, TODAY - timedelta(days=30), 220)])
    out = _compute(st, {"IWM": _deed("IWM", 220.0, 100.0, 22.0)})
    assert set(out["funds"]) == {"IWM"} and out["blocks_owned_total"] == 1
    assert out["other_holdings"] == [{"ticker": "AAPL", "shares": 300}]


def test_bonuses_stay_out_of_the_regular_pace_and_feed_a_planned_eta(isolated_state):
    wk0 = TODAY - timedelta(days=TODAY.weekday())
    st = _state([_buy("IWM", 50, TODAY - timedelta(days=30), 220)])
    for i in range(4):
        st["executions"].append({"action": "contribution", "ticker": "", "amount": 1000.0, "id": f"p{i}",
                                 "kind": "paycheck",
                                 "date": f"{(wk0 - timedelta(weeks=2 * i)).isoformat()}T12:00:00Z"})
    st["executions"].append({"action": "contribution", "ticker": "", "amount": 8000.0, "id": "b1",
                             "kind": "bonus", "date": f"{wk0.isoformat()}T12:00:00Z"})
    deeds = {"IWM": _deed("IWM", 220.0, 100.0, 22.0)}
    settings = {**SETTINGS, "bonuses_per_year": 2, "typical_bonus": 8000.0}
    out = _compute(st, deeds, {"IWM": (220.0, "quote")}, settings=settings)
    w = out["weekly_inflow"]
    assert w["average"] == 500.0                    # 4 paychecks / 8 weeks; the bonus isn't averaged in
    assert w["bonuses"] == 8000.0 and w["bonuses_left_for_shares"] == 8000.0
    nb = out["next_block"]
    assert nb["eta_weeks"] == round(50 * 220 / 500, 1)
    planned = 500 + 2 * 8000 / (365 / 7)
    assert w["planned_with_bonuses"] == round(planned, 2)
    assert nb["eta_weeks_with_bonuses"] == round(50 * 220 / planned, 1)
    # No typical bonus entered -> no planned line at all.
    out2 = _compute(st, deeds, {"IWM": (220.0, "quote")})
    assert out2["next_block"]["eta_weeks_with_bonuses"] is None


# --- CSP flywheel puts count toward Freedom ----------------------------------------
def test_weekly_put_income_is_net_premium_in_the_opened_week():
    execs = [{"action": "put_opened", "ticker": "IWM", "id": "p1", "date": "2026-11-16T15:00:00Z",
              "strike": 200, "expiration": "2026-11-20", "contracts": 2,
              "premium_total": 300.0, "commission": 1.3, "strategy": "csp_flywheel"},
             {"action": "put_opened", "ticker": "NVDA", "id": "p2", "date": "2026-11-16T15:00:00Z",
              "strike": 100, "expiration": "2026-11-20", "contracts": 1,
              "premium_total": 999.0}]                                   # not a deck fund
    out = im.weekly_put_income(execs, {"IWM"})
    assert out == {im._week_key(date(2026, 11, 16)): 298.7}


def test_put_premium_raises_passive_income_and_weekly_inflow(isolated_state):
    wk0 = TODAY - timedelta(days=TODAY.weekday())
    execs = [_buy("IWM", 100, TODAY - timedelta(days=60), 220)]
    base = _compute(_state(list(execs)), {"IWM": _deed("IWM", 220.0, 100.0, 22.0)},
                    {"IWM": (220.0, "quote")})
    for i in range(4):
        d = wk0 - timedelta(weeks=i) + timedelta(days=1)
        execs.append({"action": "put_opened", "ticker": "IWM", "id": f"p{i}",
                      "date": f"{d.isoformat()}T15:00:00Z", "strike": 210.0,
                      "expiration": (d + timedelta(days=3)).isoformat(), "contracts": 1,
                      "premium_total": 200.0, "strategy": "csp_flywheel"})
    out = _compute(_state(execs), {"IWM": _deed("IWM", 220.0, 100.0, 22.0)},
                   {"IWM": (220.0, "quote")})
    put_mo = 800.0 / 8 * config.WEEKS_PER_MONTH
    assert out["put_income"]["window_total"] == 800.0
    assert out["put_income"]["monthly"] == pytest.approx(put_mo, abs=0.02)
    assert out["conservative_monthly_passive"] == pytest.approx(
        base["conservative_monthly_passive"] + put_mo, abs=0.02)
    assert out["weekly_inflow"]["puts"] == 800.0                    # window total, like extrinsic
    assert out["weekly_inflow"]["average"] == pytest.approx(
        base["weekly_inflow"]["average"] + 100.0, abs=0.01)
