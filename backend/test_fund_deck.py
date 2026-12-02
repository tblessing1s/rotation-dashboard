"""Fund deck (index-accumulation Step 0.5): the read-only "title deed" cards.

Offline: frames are synthetic, providers are stubbed, no Schwab call is made.
"""
import math
import os
import tempfile

import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import fund_deck as fd  # noqa: E402
import indicators  # noqa: E402
import logging_handler as log  # noqa: E402


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


def _frame(n=300, start=100.0, seed=7, drift=0.0003, vol=0.012):
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, vol, n)
    close = start * np.exp(np.cumsum(rets))
    high = close * (1 + np.abs(rng.normal(0, 0.004, n)))
    low = close * (1 - np.abs(rng.normal(0, 0.004, n)))
    idx = pd.bdate_range("2025-09-01", periods=n)
    return pd.DataFrame({"Open": close, "High": high, "Low": low, "Close": close,
                         "Volume": 1_000_000}, index=idx)


SETTINGS = {"contribution_per_paycheck": 1000.0, "paychecks_per_month": 2,
            "freedom_target_annual_after_tax": 67000.0, "tax_rate_pct": 25.0}


# --- the model matches the existing indicator definitions --------------------
def test_atr_and_vol_series_match_indicators_at_every_bar():
    df = _frame(80)
    atr_s = fd._atr_series(df)
    hv_s = fd._hv_series(df)
    for i in (5, 9, 10, 20, 21, 40, 79):
        sl = df.iloc[: i + 1]
        a = indicators.atr(sl)
        h = indicators.hist_vol(sl)
        if a is None:
            assert pd.isna(atr_s.iloc[i])
        else:
            assert atr_s.iloc[i] == pytest.approx(a, rel=1e-12)
        if h is None:
            assert pd.isna(hv_s.iloc[i])
        else:
            assert hv_s.iloc[i] * 100 == pytest.approx(h, abs=0.006)  # hist_vol rounds


def test_depth_mapping_green_otm_red_itm():
    spot, atr_v = 100.0, 2.0
    assert fd._strike(spot, atr_v, config.INDEX_STRIKE_DEPTH_ATR["green"]) > spot
    assert fd._strike(spot, atr_v, config.INDEX_STRIKE_DEPTH_ATR["yellow"]) < spot
    assert (fd._strike(spot, atr_v, config.INDEX_STRIKE_DEPTH_ATR["red"])
            < fd._strike(spot, atr_v, config.INDEX_STRIKE_DEPTH_ATR["yellow"]))


def test_only_extrinsic_counts_and_longer_cadence_earns_less_per_week():
    spot, atr_v, sigma = 100.0, 2.0, 0.20
    wk = fd.weekly_juice_pct(spot, atr_v, sigma, "red", 7)
    mo = fd.weekly_juice_pct(spot, atr_v, sigma, "red", 28)
    assert wk is not None and mo is not None and wk > mo > 0
    # The ITM strike's intrinsic is never income: the red call's whole premium is
    # much larger than the weekly figure.
    k = fd._strike(spot, atr_v, config.INDEX_STRIKE_DEPTH_ATR["red"])
    premium = indicators._bs_call_price(spot, k, 7 / 365.0, config.RISK_FREE_RATE, sigma)
    assert premium / spot * 100 > wk + (spot - k) / spot * 100 - 1e-9


def test_dividend_yield_lowers_call_income():
    a = fd.weekly_juice_pct(100.0, 2.0, 0.2, "yellow", 28, q=0.0)
    b = fd.weekly_juice_pct(100.0, 2.0, 0.2, "yellow", 28, q=0.02)
    assert b < a


def test_unpriceable_inputs_are_none_not_zero():
    assert fd.weekly_juice_pct(100.0, None, 0.2, "green", 7) is None
    assert fd.weekly_juice_pct(100.0, 2.0, 0.0, "green", 7) is None
    assert fd.juice_series(None, 1.0)["green"]["weekly"] == []


# --- the deed ---------------------------------------------------------------
def test_deed_block_math_and_next_block():
    df = _frame()
    spot = float(df["Close"].iloc[-1])
    d = fd.build_deed("IWM", df, 1.2, shares_owned=250, settings=SETTINGS,
                      weeklies=True, weeklies_known=True)
    assert d["block_price"] == pytest.approx(spot * 100, abs=0.01)
    assert d["blocks_owned"] == 2
    assert d["shares_to_next_block"] == 50
    assert d["dollars_to_next_block"] == pytest.approx(50 * spot, abs=0.01)
    assert d["paychecks_to_next_block"] == math.ceil(50 * spot / 1000.0)
    assert d["months_to_next_block"] == round(d["paychecks_to_next_block"] / 2, 1)


def test_deed_rent_uses_median_monthly_factor_and_dividends():
    df = _frame()
    spot = float(df["Close"].iloc[-1])
    d = fd.build_deed("SPY", df, 1.2, shares_owned=0, settings=SETTINGS,
                      weeklies=True, weeklies_known=True)
    r = d["rent"]["yellow"]["weekly"]
    vals = fd.juice_series(df, 1.2)["yellow"]["weekly"]
    import statistics
    typical = statistics.median(vals)
    assert r["obs"] == len(vals) == 252
    assert r["typical_wk_pct"] == pytest.approx(typical, abs=1e-4)
    wk = typical / 100 * spot * 100
    assert r["calls_per_block_week"] == pytest.approx(wk, abs=0.01)
    assert r["calls_per_block_month"] == pytest.approx(wk * 365 / 7 / 12, abs=0.01)
    div = 1.2 / 100 * spot * 100 / 12
    assert d["dividend_per_block_month"] == pytest.approx(div, abs=0.01)
    assert r["total_per_block_month"] == pytest.approx(wk * 365 / 7 / 12 + div, abs=0.02)
    gross = 67000 / 0.75 / 12
    assert r["blocks_to_freedom"] == math.ceil(gross / r["total_per_block_month"])
    # The windows are medians of the newest N observations.
    assert r["windows_wk_pct"]["4wk"] == pytest.approx(statistics.median(vals[-20:]), abs=1e-4)


def test_short_history_is_labelled_estimated_and_has_no_headline():
    df = _frame(35)
    d = fd.build_deed("SPYM", df, None, shares_owned=0, settings=SETTINGS,
                      weeklies=False, weeklies_known=True)
    r = d["rent"]["green"]["monthly"]
    assert r["obs"] < config.CAPACITY_MIN_OBS
    assert r["estimated"] is True
    assert r["typical_wk_pct"] is None and r["blocks_to_freedom"] is None
    assert r["windows_wk_pct"]["52wk"] is None
    # An unknown dividend is not a confident zero.
    assert d["dividend_known"] is False and d["dividend_per_block_month"] is None


def test_no_contribution_means_no_paycheck_estimate():
    d = fd.build_deed("QQQ", _frame(), 0.6, shares_owned=0,
                      settings={**SETTINGS, "contribution_per_paycheck": None},
                      weeklies=True, weeklies_known=True)
    assert d["paychecks_to_next_block"] is None and d["months_to_next_block"] is None
    assert d["shares_to_next_block"] == 100


def test_missing_frame_is_unmeasured():
    d = fd.build_deed("VTWO", None, None, shares_owned=0, settings=SETTINGS,
                      weeklies=None, weeklies_known=False)
    assert d["data_ok"] is False and "rent" not in d


def test_gross_up_and_roth_zero_rate():
    assert fd.gross_monthly_target(SETTINGS) == pytest.approx(67000 / 0.75 / 12)
    assert fd.gross_monthly_target({**SETTINGS, "tax_rate_pct": 0}) == pytest.approx(67000 / 12)


# --- holdings are replayed from the log, not the mirror -----------------------
def test_owned_shares_replays_every_share_event():
    state = {"executions": [
        {"action": "buy_shares", "ticker": "IWM", "qty": 200},
        {"action": "put_assigned", "ticker": "IWM", "shares_received": 100},
        {"action": "sell_shares", "ticker": "IWM", "qty": 100},
        {"action": "adjustment", "ticker": "IWM", "instrument_type": "EQUITY",
         "quantity_delta": 5},
        {"action": "buy_shares", "ticker": "SPY", "qty": 100, "excluded": True},
        {"action": "sell_short", "ticker": "IWM", "contracts": 2},
    ], "positions": [{"ticker": "IWM", "shares": {"count": 999}}]}
    held = fd.owned_shares(state)
    assert held == {"IWM": 205}


# --- settings ---------------------------------------------------------------
def test_settings_defaults_save_and_validate(isolated_state):
    assert fd.resolve()["freedom_target_annual_after_tax"] == 67000.0
    assert fd.resolve()["contribution_per_paycheck"] is None
    out = fd.set_settings({"contribution_per_paycheck": "1250", "tax_rate_pct": 22})
    assert out["contribution_per_paycheck"] == 1250.0 and out["tax_rate_pct"] == 22.0
    assert log.load_state()["metadata"]["fund_deck_settings"]["contribution_per_paycheck"] == 1250.0
    # Clearing the contribution returns it to "not set".
    assert fd.set_settings({"contribution_per_paycheck": ""})["contribution_per_paycheck"] is None
    for bad in ({"tax_rate_pct": 99}, {"paychecks_per_month": 2.5},
                {"nope": 1}, {"freedom_target_annual_after_tax": "abc"}):
        with pytest.raises(ValueError):
            fd.set_settings(bad)


# --- the page ---------------------------------------------------------------
def _stub_providers(monkeypatch, frames, yields, weekly):
    import data_handler
    import dividends
    import weeklies
    monkeypatch.setattr(data_handler, "get_daily", lambda t, force=False: frames.get(t))
    monkeypatch.setattr(dividends, "cached_annual_yield_pct",
                        lambda t, state=None: yields.get(t))
    monkeypatch.setattr(weeklies, "cached",
                        lambda t: (t in weekly, weekly.get(t)))
    monkeypatch.setattr(fd, "current_regime", lambda: "green")
    warmed = []
    monkeypatch.setattr(fd, "_warm", lambda ts: warmed.extend(ts))
    return warmed


def test_deck_groups_every_fund_and_warms_cold_ones(isolated_state, monkeypatch):
    frames = {t: _frame(seed=i) for i, t in enumerate(["SPY", "SPYM", "QQQ", "QQQM", "IWM"])}
    yields = {"SPY": 1.2, "SPYM": 1.2, "QQQ": 0.6, "QQQM": 0.6, "IWM": 1.2}
    weekly = {"SPY": True, "QQQ": True, "IWM": True, "SPYM": False, "QQQM": False}
    warmed = _stub_providers(monkeypatch, frames, yields, weekly)
    out = fd.deck()
    assert [s["key"] for s in out["sets"]] == ["sp500", "ndx", "r2k", "dividend", "intl"]
    assert [d["ticker"] for s in out["sets"] for d in s["deeds"]] == \
        ["SPY", "SPYM", "SCHX", "QQQ", "QQQM", "SCHG", "IWM", "VTWO", "SCHA", "SCHD",
         "EFA", "IEMG"]
    assert out["sets"][0]["deeds"][2]["role"] == "partner"
    cold = ["SCHX", "SCHG", "VTWO", "SCHA", "SCHD", "EFA", "IEMG"]
    assert warmed == cold and out["warming"] == cold
    assert out["fund_list_is_default"] is True
    assert out["default_depth"] == "green" and out["authority"] == "none"
    assert out["gross_monthly_target"] == pytest.approx(67000 / 0.75 / 12, abs=0.01)


def test_deck_api_roundtrip(isolated_state, monkeypatch):
    import app as app_module
    _stub_providers(monkeypatch, {"SPY": _frame()}, {"SPY": 1.2}, {"SPY": True})
    client = app_module.app.test_client()
    r = client.get("/api/fund-deck")
    assert r.status_code == 200 and r.get_json()["sets"][0]["deeds"][0]["data_ok"] is True
    r = client.post("/api/fund-deck/settings", json={"values": {"contribution_per_paycheck": 900}})
    assert r.status_code == 200
    vals = {s["key"]: s["value"] for s in r.get_json()["settings"]}
    assert vals["contribution_per_paycheck"] == 900.0
    r = client.post("/api/fund-deck/settings", json={"values": {"tax_rate_pct": -1}})
    assert r.status_code == 400


def test_deck_is_never_imported_by_the_decision_path():
    """ZERO AUTHORITY: no decision module may import the fund deck."""
    here = os.path.dirname(__file__)
    for mod in ("recommendation_engine.py", "recommendation_runner.py", "executor.py",
                "scan_verdict.py", "account_gate.py", "screening.py",
                "recommendation_auto_execute.py", "alerts.py"):
        with open(os.path.join(here, mod)) as f:
            assert "fund_deck" not in f.read(), mod


# --- the editable fund list ---------------------------------------------------
def test_fund_list_edit_validates_and_persists(isolated_state, monkeypatch):
    assert [f["ticker"] for g in fd.fund_sets() for f in g["funds"]][:3] == ["SPY", "SPYM", "SCHX"]
    saved = fd.set_fund_sets([
        {"name": "S&P 500", "color": "blue", "funds": [{"ticker": "spy", "role": "core"},
                                                       {"ticker": "VOO"}]},
        {"name": "Mid caps", "color": "rose", "funds": ["ijh"]},
    ])
    assert [g["key"] for g in saved] == ["s-p-500", "mid-caps"]
    assert saved[0]["funds"] == [{"ticker": "SPY", "role": "core"},
                                 {"ticker": "VOO", "role": "other"}]
    assert fd.fund_sets() == saved
    for bad in ([], [{"name": "", "funds": ["SPY"]}],
                [{"name": "A", "color": "pink", "funds": ["SPY"]}],
                [{"name": "A", "funds": ["SPY"]}, {"name": "B", "funds": ["spy"]}],
                [{"name": "A", "funds": ["TOO-LONG"]}],
                [{"name": "A", "funds": [{"ticker": "SPY", "role": "moonshot"}]}],
                [{"name": "A", "funds": []}],
                [{"name": "A", "funds": [f"T{chr(65 + i // 26)}{chr(65 + i % 26)}"
                                         for i in range(config.FUND_DECK_MAX_FUNDS + 1)]}]):
        with pytest.raises(ValueError):
            fd.set_fund_sets(bad)
    assert fd.reset_fund_sets() == fd.default_sets() == fd.fund_sets()


def test_corrupt_stored_list_falls_back_to_default(isolated_state):
    st = log.load_state()
    st["metadata"]["fund_deck_sets"] = [{"name": "x", "funds": ["not a ticker!"]}]
    log.save_state(st)
    assert fd.fund_sets() == fd.default_sets()


def test_fund_list_api(isolated_state, monkeypatch):
    import app as app_module
    _stub_providers(monkeypatch, {}, {}, {})
    client = app_module.app.test_client()
    r = client.post("/api/fund-deck/funds",
                    json={"sets": [{"name": "Core", "color": "green", "funds": ["IWM"]}]})
    assert r.status_code == 200
    out = client.get("/api/fund-deck").get_json()
    assert [d["ticker"] for s in out["sets"] for d in s["deeds"]] == ["IWM"]
    assert out["fund_list_is_default"] is False
    assert client.post("/api/fund-deck/funds", json={"sets": []}).status_code == 400
    assert client.post("/api/fund-deck/funds/reset").status_code == 200
    assert client.get("/api/fund-deck").get_json()["fund_list_is_default"] is True


def test_monthly_only_fund_uses_its_shortest_cycle_spread_into_weeks():
    df = _frame()
    d = fd.build_deed("QQQ", df, 0.6, shares_owned=0, settings=SETTINGS,
                      weeklies=False, weeklies_known=True)
    assert d["available_cadences"] == ["monthly"] and d["min_cadence"] == "monthly"
    m = d["rent"]["yellow"]["monthly"]
    assert m["available"] and not d["rent"]["yellow"]["weekly"]["available"]
    assert not d["rent"]["yellow"]["biweekly"]["available"]
    # One ~4-week call, its premium spread across its weeks.
    assert m["weeks_per_cycle"] == 4.0
    assert m["calls_per_cycle"] == pytest.approx(m["calls_per_block_week"] * 4, abs=0.02)
    # Confirmed weeklies keep every cycle; weekly is the shortest.
    w = fd.build_deed("SPY", df, 1.2, shares_owned=0, settings=SETTINGS, weeklies=True, weeklies_known=True)
    assert w["min_cadence"] == "weekly" and w["available_cadences"] == ["weekly", "biweekly", "monthly"]
    # Unknown counts as monthly (conservative, like the income metrics).
    u = fd.build_deed("SPY", df, 1.2, shares_owned=0, settings=SETTINGS, weeklies=None, weeklies_known=False)
    assert u["available_cadences"] == ["monthly"]


def test_potential_annual_return_parts_add_up():
    df = _frame()
    spot = float(df["Close"].iloc[-1])
    d = fd.build_deed("SPY", df, 1.2, shares_owned=0, settings=SETTINGS,
                      weeklies=True, weeklies_known=True)
    r = d["rent"]["green"]["weekly"]
    block = spot * 100
    assert r["calls_pct_yr"] == pytest.approx(r["calls_per_block_month"] * 12 / block * 100, abs=0.01)
    assert r["dividend_pct_yr"] == pytest.approx(1.2, abs=0.01)
    assert r["income_pct_yr"] == pytest.approx(r["calls_pct_yr"] + r["dividend_pct_yr"], abs=0.01)
    assert r["income_pct_yr"] == pytest.approx(r["yield_on_block_pct_yr"], abs=0.02)
    closes = df["Close"].astype(float)
    assert d["price_change_1y_pct"] == pytest.approx((spot / float(closes.iloc[-252]) - 1) * 100, abs=0.05)
    short = fd.build_deed("SPY", df.tail(100), 1.2, shares_owned=0, settings=SETTINGS,
                          weeklies=True, weeklies_known=True)
    assert short["price_change_1y_pct"] is None
