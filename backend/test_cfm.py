"""CFM backend tests — indicator math, sector parsing, and the execute/ledger
flow. Run offline (no provider keys) with: python -m pytest backend -q
"""
import os
import tempfile
import time

import numpy as np
import pandas as pd
import pytest

# Point state/cache at a temp dir before importing config-bound modules.
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))

import config  # noqa: E402
import indicators as ind  # noqa: E402
import sector_data  # noqa: E402


def _frame(values, vol=1e6):
    idx = pd.bdate_range("2024-01-01", periods=len(values))
    c = pd.Series(values, index=idx, dtype=float)
    return pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c, "Volume": vol}, index=idx)


# ---- sector data -----------------------------------------------------------
def test_sectors_parse():
    etfs = sector_data.sector_etfs()
    # 11 SPDR sectors + SPY (the Broad Market ETF group: QQQ/IWM/DIA).
    assert "XLK" in etfs and len(etfs) == 12
    assert "NVDA" in sector_data.constituents("XLK")
    assert sector_data.sector_for("NVDA") == "XLK"
    assert sector_data.sector_for("XLK") == "XLK"  # ETFs map to themselves


def test_all_tickers_includes_sector_etfs_as_candidates():
    # Sector ETFs are liquid, weekly-optionable tickers in their own right —
    # every scan (Scorecard, Ready-to-Enter, calibration) sweeps all_tickers(),
    # so including them here is what makes them selectable everywhere.
    names = sector_data.all_tickers()
    for etf in sector_data.sector_etfs():
        assert etf in names
    assert "NVDA" in names  # constituents are still present too
    assert len(names) == len(set(names))  # de-duplicated


# ---- indicators ------------------------------------------------------------
def test_sma_and_pct_from_ma():
    df = _frame(list(range(1, 60)))
    assert ind.sma(df, 21) == pytest.approx(df["Close"].tail(21).mean())
    assert ind.pct_from_ma(df, 21) > 0  # rising series sits above its MA


def test_rsi_bounds():
    df = _frame(100 + np.cumsum(np.random.RandomState(0).normal(0, 1, 80)))
    r = ind.rsi(df)
    assert 0 <= r <= 100


def test_atr_positive():
    df = _frame(100 + np.cumsum(np.random.RandomState(1).normal(0, 1, 60)))
    assert ind.atr(df, 9) > 0
    assert ind.atr_pct(df, 9) > 0


def test_rs3m_outperformer_positive():
    n = 100
    bench = _frame([100] * n)
    strong = _frame([100 + i for i in range(n)])  # symbol climbs vs flat bench
    assert ind.rs3m(strong, bench) > 0


def test_short_strike_spacing():
    # price 150, ATR 4, 1.5x -> 150 - 6 = 144
    assert ind.short_strike(150.0, 4.0) == 144.0


def test_short_strike_from_table_takes_the_deeper_candidate():
    # price 150, ATR 4: ATR leg 1.0x -> 146; ITM leg 5% -> 142.5. ITM is deeper -> wins.
    assert ind.short_strike_from_table(150.0, 4.0, 1.0, 0.05) == 142.5
    # ATR leg 3.0x -> 138; ITM leg 1% -> 148.5. ATR is deeper -> wins.
    assert ind.short_strike_from_table(150.0, 4.0, 3.0, 0.01) == 138.0
    # 0 ATR / 0% ITM -> both candidates equal price -> ATM.
    assert ind.short_strike_from_table(150.0, 4.0, 0.0, 0.0) == 150.0


def test_black_scholes_delta_and_implied_vol_roundtrip():
    # ATM, 1y, r=0, sigma=0.20 -> delta = N(0.1) ≈ 0.5398
    assert ind.bs_call_delta(100, 100, 1.0, 0.0, 0.20) == pytest.approx(0.5398, abs=1e-3)
    # Price -> implied vol -> back to the same sigma.
    price = ind._bs_call_price(100, 100, 1.0, 0.0, 0.20)
    assert ind.implied_vol_call(price, 100, 100, 1.0, 0.0) == pytest.approx(0.20, abs=1e-3)
    # Below-intrinsic / nonsensical price -> no solution.
    assert ind.implied_vol_call(0.0, 100, 100, 1.0, 0.0) is None


def test_call_greeks_matches_tos_not_schwab_raw_delta():
    # AMD-like deep-ITM LEAP: Schwab's chain returned delta 0.88 (wrong); with its
    # reported IV (~77%) the Black–Scholes delta lands near TOS's ~0.93.
    d, iv = ind.call_greeks(521.58, 260, 174, 275.10, reported_iv=76.8)
    assert 0.92 < d < 0.96 and iv == 76.8
    # Delta must DECREASE as strike rises (the flat ~0.88 across strikes was the bug).
    d260, _ = ind.call_greeks(521.58, 260, 174, 275.10, reported_iv=76.8)
    d300, _ = ind.call_greeks(521.58, 300, 174, 241.38, reported_iv=76.1)
    assert d260 > d300
    # Falls back to mark-implied vol when no IV is reported.
    d_mark, iv_mark = ind.call_greeks(521.58, 260, 174, 275.10, reported_iv=None)
    assert d_mark is not None and iv_mark is not None
    # Insufficient inputs -> (None, None).
    assert ind.call_greeks(None, 260, 174, 275.10) == (None, None)


def test_calculate_extrinsic_midpoint_minus_intrinsic():
    # underlying 145, strike 140 -> intrinsic 5; mid (8+9)/2=8.5 -> extrinsic 3.5
    assert ind.calculate_extrinsic(8.0, 9.0, 140.0, 145.0) == pytest.approx(3.5)
    # OTM call: intrinsic 0 -> extrinsic = mid
    assert ind.calculate_extrinsic(1.0, 1.5, 150.0, 145.0) == pytest.approx(1.25)
    # missing quote -> None; deep ITM under intrinsic clamps to 0
    assert ind.calculate_extrinsic(None, 2.0, 140.0, 145.0) is None
    assert ind.calculate_extrinsic(4.0, 4.5, 140.0, 145.0) == 0.0


def test_find_leap_strike_picks_dte_then_delta():
    contracts = [
        {"strike": 120.0, "dte": 178, "delta": 0.95, "bid": 27.0, "ask": 27.4, "mark": 27.2},
        {"strike": 130.0, "dte": 178, "delta": 0.90, "bid": 18.0, "ask": 18.4, "mark": 18.2},
        {"strike": 140.0, "dte": 178, "delta": 0.70, "bid": 10.0, "ask": 10.4, "mark": 10.2},
        # a closer-to-money but wrong-DTE expiration must be ignored for DTE choice
        {"strike": 130.0, "dte": 30, "delta": 0.90, "bid": 16.0, "ask": 16.4, "mark": 16.2},
    ]
    leap = ind.find_leap_strike(contracts, 145.0)
    assert leap["strike"] == 130.0 and leap["dte"] == 178
    assert leap["intrinsic"] == pytest.approx(15.0)  # 145 - 130
    assert leap["extrinsic"] == pytest.approx(3.2)   # 18.2 - 15.0


def test_find_leap_strike_delta_fallback_when_greeks_missing():
    contracts = [
        {"strike": 110.0, "dte": 180, "delta": None, "bid": 36.0, "ask": 36.4},
        {"strike": 130.0, "dte": 180, "delta": None, "bid": 18.0, "ask": 18.4},
        {"strike": 145.0, "dte": 180, "delta": None, "bid": 6.0, "ask": 6.4},
    ]
    leap = ind.find_leap_strike(contracts, 145.0)
    # proxy ~= 145*(1-0.1)=130.5 -> nearest strike is 130
    assert leap["strike"] == 130.0


def test_get_leap_strikes_offers_band_and_flags_suggested():
    # Deeper ITM = higher delta / lower strike. Band is 0.88–0.91.
    contracts = [
        {"strike": 110.0, "dte": 178, "delta": 0.95, "bid": 36.0, "ask": 36.4},
        {"strike": 120.0, "dte": 178, "delta": 0.90, "bid": 27.0, "ask": 27.4},
        {"strike": 125.0, "dte": 178, "delta": 0.88, "bid": 22.0, "ask": 22.4},
        {"strike": 130.0, "dte": 178, "delta": 0.84, "bid": 18.0, "ask": 18.4},
        {"strike": 130.0, "dte": 30, "delta": 0.90, "bid": 16.0, "ask": 16.4},  # wrong DTE
    ]
    rows = ind.get_leap_strikes(contracts, 145.0)
    assert [r["strike"] for r in rows] == sorted(r["strike"] for r in rows)  # ascending
    assert all(r["dte"] == 178 for r in rows)                                # right expiration
    # The two in-band strikes (0.90, 0.88) are present; suggested is nearest 0.90.
    assert 120.0 in [r["strike"] for r in rows] and 125.0 in [r["strike"] for r in rows]
    sug = [r for r in rows if r["suggested"]]
    assert len(sug) == 1 and sug[0]["strike"] == 120.0 and sug[0]["delta"] == 0.90


def test_get_leap_strikes_pads_when_band_empty():
    # AMD-like: chain only lists 0.93 and 0.85 around the band — offer both so the
    # user can choose, suggesting the one nearest 0.90.
    contracts = [
        {"strike": 100.0, "dte": 180, "delta": 0.93, "bid": 44.0, "ask": 44.5},
        {"strike": 115.0, "dte": 180, "delta": 0.85, "bid": 30.0, "ask": 30.5},
    ]
    rows = ind.get_leap_strikes(contracts, 140.0)
    assert {r["strike"] for r in rows} == {100.0, 115.0}
    sug = next(r for r in rows if r["suggested"])
    assert sug["delta"] == 0.93  # closest available to 0.90


def test_get_nearby_strikes_flags_suggested():
    contracts = [
        {"strike": 68.0, "dte": 5, "bid": 5.0, "ask": 5.2},
        {"strike": 69.0, "dte": 5, "bid": 4.2, "ask": 4.4},
        {"strike": 70.0, "dte": 5, "bid": 3.4, "ask": 3.6},
        {"strike": 71.0, "dte": 5, "bid": 2.6, "ask": 2.8},
    ]
    rows = ind.get_nearby_strikes(contracts, 69.4, 72.0, count=3)
    assert [r["strike"] for r in rows] == [68.0, 69.0, 70.0]  # sorted ascending
    suggested = [r for r in rows if r["suggested"]]
    assert len(suggested) == 1 and suggested[0]["strike"] == 69.0  # closest to 69.4


def test_get_nearby_strikes_span_to_atm_fills_the_ladder_to_the_money():
    # Suggested (target) strike is well OTM from spot — with the count-3 window
    # alone the ladder would stop short of the ATM strike. span_to_atm should
    # pull in every listed strike between the target and the money.
    contracts = [
        {"strike": s, "dte": 5, "bid": 1.0, "ask": 1.2}
        for s in (65.0, 68.0, 69.0, 70.0, 71.0, 72.0, 75.0)
    ]
    rows = ind.get_nearby_strikes(contracts, 71.0, 65.0, count=3, span_to_atm=True)
    strikes = [r["strike"] for r in rows]
    # Spans target(71) down to ATM(65), plus whatever count=3 already pulled in.
    assert strikes == [65.0, 68.0, 69.0, 70.0, 71.0, 72.0]
    suggested = [r for r in rows if r["suggested"]]
    assert len(suggested) == 1 and suggested[0]["strike"] == 71.0

    # Without span_to_atm, the same inputs stay windowed to `count` — it does not
    # reach all the way down to the ATM strike (65.0).
    rows_plain = ind.get_nearby_strikes(contracts, 71.0, 65.0, count=3)
    assert [r["strike"] for r in rows_plain] == [70.0, 71.0, 72.0]


def test_hist_vol_is_positive_annualized_pct():
    df = _frame(100 + np.cumsum(np.random.RandomState(7).normal(0, 1, 60)))
    hv = ind.hist_vol(df, 20)
    assert hv is not None and hv > 0
    assert ind.hist_vol(_frame([100, 101, 102]), 20) is None  # too little history


def test_hv_rank_ranks_current_vol_in_its_own_range():
    rs = np.random.RandomState(11)
    # 300 bars: a calm first half, a volatile recent stretch -> current HV ranks high.
    calm = np.cumsum(rs.normal(0, 0.4, 150))
    wild = np.cumsum(rs.normal(0, 2.0, 150))
    df = _frame(100 + np.concatenate([calm, calm[-1] + wild]))
    out = ind.hv_rank(df, window=20, lookback=252)
    assert out["n"] >= 252 and out["hv"] is not None
    assert 0.0 <= out["hv_rank"] <= 100.0 and 0.0 <= out["hv_percentile"] <= 100.0
    assert out["hv_rank"] > 50   # recent vol is elevated vs the calm history

    # Insufficient depth -> INSUFFICIENT_DATA (all None), with the sample count.
    short = ind.hv_rank(_frame(100 + np.cumsum(rs.normal(0, 1, 60))), lookback=252)
    assert short["hv_rank"] is None and short["hv_percentile"] is None
    assert ind.hv_rank(None)["hv"] is None


def test_detect_action_follows_position_state():
    import option_chain as oc
    assert oc._detect_action(has_leap=False, open_shorts=[])[0] == "buy_leap"
    assert oc._detect_action(has_leap=True, open_shorts=[])[0] == "sell_short"
    assert oc._detect_action(has_leap=True, open_shorts=[{"strike": 50}])[0] == "close_short"
    # Management-only (RED) — entries are off the table. Close the short first
    # if one is open, otherwise sell the LEAP to exit the long.
    assert oc._detect_action(True, [{"strike": 50}], management_only=True)[0] == "close_short"
    assert oc._detect_action(True, [], management_only=True)[0] == "close_leap"


def test_detect_action_shares_mode_suggests_shares_base():
    import option_chain as oc
    # Shares-primary: a fresh entry is buy_shares (not buy_leap); the income leg is
    # the same weekly short, sold as a covered call against the owned shares.
    assert oc._detect_action(has_leap=False, open_shorts=[], shares_mode=True,
                             has_shares=False)[0] == "buy_shares"
    assert oc._detect_action(has_leap=False, open_shorts=[], shares_mode=True,
                             has_shares=True)[0] == "sell_short"
    assert oc._detect_action(has_leap=False, open_shorts=[{"strike": 50}], shares_mode=True,
                             has_shares=True)[0] == "close_short"
    # A legacy LEAP position in shares mode still counts as a base (no new LEAP suggested).
    assert oc._detect_action(has_leap=True, open_shorts=[], shares_mode=True)[0] == "sell_short"


def test_red_regime_blocks_entries_but_allows_managing_open_positions(monkeypatch):
    import option_chain as oc
    import data_handler
    import logging_handler as log
    import screening

    monkeypatch.setattr(screening, "regime", lambda: {"status": "red"})

    # RED + nothing to manage -> blocked (no chain fetch, no entries possible).
    monkeypatch.setattr(log, "load_state", lambda: {"extrinsic_payback": {}})
    monkeypatch.setattr(log, "find_position", lambda s, t: None)
    with pytest.raises(oc.RegimeBlocked):
        oc.option_chain("ON")

    # RED + an open short -> management-only mode so the user can exit.
    df = _frame([100.0] * 60)
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(data_handler, "latest_quote", lambda s: {"price": 100.0, "source": "test"})
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {
        "status": "SUCCESS", "underlyingPrice": 100.0,
        "callExpDateMap": {"2026-07-02:5": {"100.0": [
            {"symbol": "X", "strikePrice": 100.0, "daysToExpiration": 5,
             "bid": 1.4, "ask": 1.8, "mark": 1.6, "delta": 0.5, "volatility": 40.0, "openInterest": 5}]}}})
    monkeypatch.setattr(log, "find_position", lambda s, t: {
        "ticker": "ON", "leap": {"strike": 80.0, "contracts": 5},
        "short_calls": [{"strike": 100.0, "contracts": 5, "dte": 3, "entry_extrinsic_per_share": 1.2}]})
    monkeypatch.setattr(log, "load_state", lambda: {"extrinsic_payback": {"ON": {"remaining_to_payback": 1000.0}}})

    out = oc.option_chain("ON")
    assert out["management_only"] is True
    assert out["suggested_action"] == "close_short"
    assert out["position"]["open_short"]["current_mark"] == 1.6


def test_existing_leap_matches_stored_expiration(monkeypatch):
    # Two contracts share strike 80 at different expirations; the held LEAP's
    # stored expiration must disambiguate which one values the position.
    import option_chain as oc
    import data_handler
    import logging_handler as log
    import screening

    monkeypatch.setattr(screening, "regime", lambda: {"status": "green"})
    df = _frame([100.0] * 60)
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(data_handler, "latest_quote", lambda s: {"price": 100.0, "source": "test"})
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {
        "status": "SUCCESS", "underlyingPrice": 100.0,
        "callExpDateMap": {
            "2026-09-18:90": {"80.0": [{"symbol": "A", "strikePrice": 80.0, "daysToExpiration": 90,
                                        "bid": 21.0, "ask": 21.4, "mark": 21.2, "delta": 0.9}]},
            "2026-12-18:174": {"80.0": [{"symbol": "B", "strikePrice": 80.0, "daysToExpiration": 174,
                                         "bid": 22.0, "ask": 22.6, "mark": 22.3, "delta": 0.93}]},
            "2026-07-02:5": {"100.0": [{"symbol": "W", "strikePrice": 100.0, "daysToExpiration": 5,
                                        "bid": 1.4, "ask": 1.8, "mark": 1.6, "delta": 0.5}]},
        }})
    monkeypatch.setattr(log, "load_state", lambda: {"extrinsic_payback": {"ON": {"remaining_to_payback": 1000.0}}})
    monkeypatch.setattr(log, "find_position", lambda s, t: {
        "ticker": "ON", "short_calls": [],
        "leap": {"strike": 80.0, "contracts": 5, "cost_basis": 16500.0, "expiration": "2026-09-18"}})

    out = oc.option_chain("ON")
    el = out["position"]["existing_leap"]
    assert el["current_dte"] == 90 and el["current_mark"] == 21.2  # the Sep contract, not Dec


def test_schwab_account_methods_are_class_methods():
    # Regression: the chain parsers were once inserted mid-class, orphaning the
    # account/order methods as dead nested functions. They must be real methods.
    import schwab_api
    for name in ("account_numbers", "get_accounts", "preview_order", "place_order", "get_order"):
        assert hasattr(schwab_api.SchwabClient, name), name
    assert hasattr(schwab_api, "parse_call_chain") and hasattr(schwab_api, "parse_put_iv")


def test_parse_put_iv_maps_expiration_strike_to_iv():
    import schwab_api
    payload = {"putExpDateMap": {"2026-06-29:2": {
        "180.0": [{"strikePrice": 180.0, "volatility": 90.0}],
        "175.0": [{"strikePrice": 175.0, "volatility": "NaN"}],  # dropped
    }}}
    m = schwab_api.parse_put_iv(payload)
    assert m[("2026-06-29", 180.0)] == 90.0
    assert ("2026-06-29", 175.0) not in m


def test_itm_call_delta_uses_otm_put_iv(monkeypatch):
    # A 2-DTE ITM call with thin time value: its own IV collapses (delta -> ~1.0).
    # The recompute must instead use the OTM put's skew IV, pulling delta down to
    # a realistic level (this is what TOS shows).
    import option_chain as oc
    import data_handler
    import logging_handler as log
    import screening

    monkeypatch.setattr(screening, "regime", lambda: {"status": "green"})
    df = _frame([192.5] * 60)
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(data_handler, "latest_quote", lambda s: {"price": 192.5, "source": "t"})
    monkeypatch.setattr(log, "load_state", lambda: {"extrinsic_payback": {}})
    monkeypatch.setattr(log, "find_position", lambda s, t: None)
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {
        "status": "SUCCESS", "underlyingPrice": 192.5,
        "callExpDateMap": {"2026-06-29:2": {"180.0": [
            {"symbol": "C", "strikePrice": 180.0, "daysToExpiration": 2,
             "bid": 11.20, "ask": 15.10, "mark": 13.15, "volatility": 15.0}]}},
        "putExpDateMap": {"2026-06-29:2": {"180.0": [
            {"symbol": "P", "strikePrice": 180.0, "daysToExpiration": 2,
             "bid": 0.50, "ask": 0.80, "mark": 0.65, "volatility": 90.0}]}},
    })
    out = oc.option_chain("ON")
    s180 = next(s for s in out["weekly"]["strikes"] if s["strike"] == 180.0)
    assert 0.80 < s180["delta"] < 0.90  # ~0.85 from the 90% put IV, not ~1.0


def test_weekly_short_skips_0dte_expiration(monkeypatch):
    # A chain that includes a same-day (0 DTE) expiration alongside a proper
    # week-out one must never pick the 0-DTE leg as "this week's short" — its
    # near-zero time value collapses delta to ~1.0 and is useless to sell fresh.
    import option_chain as oc
    import data_handler
    import logging_handler as log
    import screening

    monkeypatch.setattr(screening, "regime", lambda: {"status": "green"})
    df = _frame([112.5] * 60)
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(data_handler, "latest_quote", lambda s: {"price": 112.5, "source": "t"})
    monkeypatch.setattr(log, "load_state", lambda: {"extrinsic_payback": {}})
    monkeypatch.setattr(log, "find_position", lambda s, t: None)
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {
        "status": "SUCCESS", "underlyingPrice": 112.5,
        "callExpDateMap": {
            "2026-07-02:0": {"105.0": [
                {"symbol": "C0", "strikePrice": 105.0, "daysToExpiration": 0,
                 "bid": 6.85, "ask": 8.30, "mark": 7.58, "delta": 1.0, "volatility": 45.1}]},
            "2026-07-10:5": {"105.0": [
                {"symbol": "C5", "strikePrice": 105.0, "daysToExpiration": 5,
                 "bid": 7.10, "ask": 8.50, "mark": 7.80, "volatility": 42.0}]},
        },
        "putExpDateMap": {},
    })
    out = oc.option_chain("ON")
    assert out["weekly"]["expiration"] == "2026-07-10"
    assert out["weekly"]["dte"] == 5


def test_implied_vol_put_roundtrip():
    p = ind._bs_put_price(117.7, 108.0, 2 / 365, 0.04, 0.90)
    assert ind.implied_vol_put(p, 117.7, 108.0, 2 / 365, 0.04) == pytest.approx(0.90, abs=1e-3)
    # Above the no-arbitrage ceiling -> no solution.
    assert ind.implied_vol_put(10_000, 117.7, 108.0, 2 / 365, 0.04) is None


def test_itm_call_delta_implied_from_put_mark_when_iv_missing(monkeypatch):
    # Off-hours (CSCO-like): Schwab returns NaN IV on the put, so the skew can't
    # come from its IV field. We imply it from the put's mark, or the deep-ITM
    # call's delta collapses toward 1.0 on the flat call IV. Spot 117.7, a 2-DTE
    # 108 call near intrinsic — TOS shows ~0.92, not ~0.99.
    import option_chain as oc
    import data_handler
    import logging_handler as log
    import screening

    monkeypatch.setattr(screening, "regime", lambda: {"status": "yellow"})
    df = _frame([117.7] * 60)
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(data_handler, "latest_quote", lambda s: {"price": 117.7, "source": "t"})
    monkeypatch.setattr(log, "load_state", lambda: {"extrinsic_payback": {}})
    monkeypatch.setattr(log, "find_position", lambda s, t: None)
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {
        "status": "SUCCESS", "underlyingPrice": 117.7,
        "callExpDateMap": {"2026-07-02:2": {"108.0": [
            {"symbol": "C", "strikePrice": 108.0, "daysToExpiration": 2,
             "bid": 9.50, "ask": 9.85, "mark": 9.68, "volatility": 48.0}]}},
        "putExpDateMap": {"2026-07-02:2": {"108.0": [
            {"symbol": "P", "strikePrice": 108.0, "daysToExpiration": 2,
             "bid": 0.30, "ask": 0.34, "mark": 0.32, "volatility": "NaN"}]}},
    })
    out = oc.option_chain("CSCO")
    s108 = next(s for s in out["weekly"]["strikes"] if s["strike"] == 108.0)
    assert 0.85 < s108["delta"] < 0.95  # skew-aware (~0.91), not ~0.99 off a flat 48% IV


def test_dividend_yield_lowers_call_delta_and_roundtrips():
    # LEAP-like deep ITM: a 3% dividend yield should pull the call delta down a
    # bit (forgone dividends), and implying vol back must stay q-consistent.
    S, K, T, r, sigma = 117.7, 85.0, 171 / 365, 0.04, 0.45
    d_nodiv = ind.bs_call_delta(S, K, T, r, sigma, 0.0)
    d_div = ind.bs_call_delta(S, K, T, r, sigma, 0.03)
    assert d_div < d_nodiv and 0.005 < (d_nodiv - d_div) < 0.05
    # q defaults to 0 -> identical to the legacy no-dividend delta.
    assert ind.bs_call_delta(S, K, T, r, sigma) == d_nodiv
    # Dividend-consistent implied-vol roundtrips (call and put).
    cprice = ind._bs_call_price(S, K, T, r, sigma, 0.03)
    assert ind.implied_vol_call(cprice, S, K, T, r, 0.03) == pytest.approx(sigma, abs=1e-3)
    pprice = ind._bs_put_price(S, K, T, r, sigma, 0.03)
    assert ind.implied_vol_put(pprice, S, K, T, r, 0.03) == pytest.approx(sigma, abs=1e-3)


def test_dividend_yield_override_and_unknown(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    import importlib
    import dividends
    importlib.reload(dividends)
    # A hand-entered override given as a percent normalizes to a decimal.
    monkeypatch.setattr(dividends.log, "load_state",
                        lambda: {"metadata": {"dividend_overrides": {"CSCO": 3.0}}})
    assert dividends.yield_for("CSCO") == pytest.approx(0.03)
    # No override and no providers configured -> 0.0 (the safe no-op).
    monkeypatch.setattr(dividends.log, "load_state", lambda: {"metadata": {}})
    monkeypatch.setattr(dividends.schwab_api, "configured", lambda: False)
    monkeypatch.setattr(dividends.alpha_vantage, "configured", lambda: False)
    assert dividends.yield_for("ZZZZ", refresh=True) == 0.0


def test_coverage_floor_and_cover_checks(monkeypatch):
    # Delta guardrails for the PMCC diagonal: the LEAP must hold the 0.50 floor,
    # and the long's total delta must stay >= the short's (or the short is
    # uncovered). Stub the BS augmentation so we drive exact deltas.
    import option_chain as oc
    import schwab_api
    import logging_handler as log

    monkeypatch.setattr(schwab_api, "configured", lambda: True)
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {})
    contracts = [
        {"strike": 85.0, "expiration": "2026-12-18", "dte": 171, "delta": None},
        {"strike": 115.0, "expiration": "2026-07-02", "dte": 2, "delta": None},
    ]
    monkeypatch.setattr(schwab_api, "parse_call_chain", lambda p: (117.7, contracts))
    monkeypatch.setattr(log, "load_state", lambda: {})
    monkeypatch.setattr(log, "find_position", lambda s, t: {
        "ticker": "CSCO", "status": "active",
        "leap": {"strike": 85.0, "contracts": 5, "expiration": "2026-12-18"},
        "short_calls": [{"strike": 115.0, "contracts": 5, "expiration": "2026-07-02"}]})

    def set_deltas(leap_d, short_d):
        def fake(payload, cs, underlying, ticker):
            for c in cs:
                c["delta"] = leap_d if c["strike"] == 85.0 else short_d
        monkeypatch.setattr(oc, "_augment_call_greeks", fake)

    # Healthy: LEAP 0.90 ≥ floor and ≥ short 0.70 -> covered, green.
    set_deltas(0.90, 0.70)
    ok = oc.coverage("CSCO")
    assert ok["status"] == "green" and ok["covered"] is True
    assert ok["leap"]["delta"] == 0.90 and ok["shorts"][0]["delta"] == 0.70

    # LEAP below the 0.50 floor -> red (even though still nominally covering).
    set_deltas(0.45, 0.40)
    floor = oc.coverage("CSCO")
    assert floor["status"] == "red" and floor["alert"] is True
    assert "below 0.50" in floor["message"]

    # Short delta exceeds the LEAP's -> uncovered, red.
    set_deltas(0.80, 0.85)
    unc = oc.coverage("CSCO")
    assert unc["status"] == "red" and unc["covered"] is False
    assert "exceeds the LEAP" in unc["message"]


def test_coverage_multi_short_uses_totals(monkeypatch):
    # Two short calls against one LEAP: the coverage test and its message must use
    # the contract-weighted TOTAL short delta, not a single leg's delta. Each short
    # is under the LEAP's per-contract delta, but their SUM exceeds it -> uncovered.
    import option_chain as oc
    import schwab_api
    import logging_handler as log

    monkeypatch.setattr(schwab_api, "configured", lambda: True)
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {})
    contracts = [
        {"strike": 138.0, "expiration": "2027-01-15", "dte": 193, "delta": 0.90},
        {"strike": 179.0, "expiration": "2026-07-24", "dte": 15, "delta": 0.72},
        {"strike": 183.0, "expiration": "2026-07-17", "dte": 5, "delta": 0.64},
    ]
    monkeypatch.setattr(schwab_api, "parse_call_chain", lambda p: (186.02, contracts))
    monkeypatch.setattr(oc, "_augment_call_greeks", lambda *a, **k: None)
    monkeypatch.setattr(log, "load_state", lambda: {})
    monkeypatch.setattr(log, "find_position", lambda s, t: {
        "ticker": "XLK", "status": "active",
        "leap": {"strike": 138.0, "contracts": 1, "expiration": "2027-01-15"},
        "short_calls": [
            {"strike": 179.0, "contracts": 1, "expiration": "2026-07-24"},
            {"strike": 183.0, "contracts": 1, "expiration": "2026-07-17"},
        ]})

    cov = oc.coverage("XLK")
    # Neither leg (0.72, 0.64) exceeds the LEAP's 0.90, but 0.72 + 0.64 = 1.36 does.
    assert cov["status"] == "red" and cov["covered"] is False
    assert cov["short_total_delta"] == 1.36 and cov["long_total_delta"] == 0.90
    assert cov["net_delta"] == round(0.90 - 1.36, 4)
    # The message reports the totals that actually drove the verdict — not "0.72".
    assert "1.36 vs 0.90" in cov["message"]


def test_coverage_sums_all_leap_legs(monkeypatch):
    # Multi-tranche long: two LEAP legs cover two short calls. Coverage must sum
    # delta across EVERY long leg (leap_legs), not just leg 0 — otherwise it
    # under-counts the long and falsely reads "uncovered". This is the two-longs-
    # vs-two-shorts case: 0.90 + 0.88 = 1.78 long vs 0.72 + 0.64 = 1.36 short.
    import option_chain as oc
    import schwab_api
    import logging_handler as log

    monkeypatch.setattr(schwab_api, "configured", lambda: True)
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {})
    contracts = [
        {"strike": 138.0, "expiration": "2027-01-15", "dte": 193, "delta": 0.90},
        {"strike": 150.0, "expiration": "2027-01-15", "dte": 193, "delta": 0.88},
        {"strike": 179.0, "expiration": "2026-07-24", "dte": 15, "delta": 0.72},
        {"strike": 183.0, "expiration": "2026-07-17", "dte": 5, "delta": 0.64},
    ]
    monkeypatch.setattr(schwab_api, "parse_call_chain", lambda p: (186.02, contracts))
    monkeypatch.setattr(oc, "_augment_call_greeks", lambda *a, **k: None)
    monkeypatch.setattr(log, "load_state", lambda: {})
    monkeypatch.setattr(log, "find_position", lambda s, t: {
        "ticker": "XLK", "status": "active",
        "leap": {"strike": 138.0, "contracts": 1, "expiration": "2027-01-15"},
        "leap_legs": [
            {"strike": 138.0, "contracts": 1, "expiration": "2027-01-15"},
            {"strike": 150.0, "contracts": 1, "expiration": "2027-01-15"},
        ],
        "short_calls": [
            {"strike": 179.0, "contracts": 1, "expiration": "2026-07-24"},
            {"strike": 183.0, "contracts": 1, "expiration": "2026-07-17"},
        ]})

    cov = oc.coverage("XLK")
    assert cov["long_total_delta"] == 1.78 and cov["short_total_delta"] == 1.36
    assert cov["net_delta"] == round(1.78 - 1.36, 4)
    assert cov["covered"] is True and cov["status"] == "green"
    assert len(cov["leaps"]) == 2
    assert "exceeds the LEAP" not in cov["message"]


def test_coverage_unknown_without_schwab(monkeypatch):
    import option_chain as oc
    import schwab_api
    import logging_handler as log
    monkeypatch.setattr(log, "load_state", lambda: {})
    monkeypatch.setattr(log, "find_position", lambda s, t: {
        "ticker": "ON", "status": "active", "leap": {"strike": 80.0, "contracts": 5},
        "short_calls": []})
    monkeypatch.setattr(schwab_api, "configured", lambda: False)
    assert oc.coverage("ON")["status"] == "unknown"


def test_iv_view_flags_rich_vs_cheap():
    import option_chain as oc
    assert oc._iv_view(weekly_iv=44.0, leap_iv=33.0, hv=20.0)["premium"] == "rich"
    assert oc._iv_view(weekly_iv=15.0, leap_iv=14.0, hv=20.0)["premium"] == "cheap"
    assert oc._iv_view(weekly_iv=21.0, leap_iv=20.0, hv=20.0)["premium"] == "fair"
    assert oc._iv_view(weekly_iv=None, leap_iv=None, hv=20.0)["premium"] == "unknown"


def test_insufficient_history_returns_none():
    df = _frame([1, 2, 3])
    assert ind.sma(df, 21) is None
    assert ind.atr(df, 9) is None


# ---- execute / ledger flow -------------------------------------------------
def test_execute_flow_builds_ledger(monkeypatch, tmp_path):
    # Isolate state to this test.
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    import importlib
    import logging_handler
    importlib.reload(logging_handler)
    import executor
    importlib.reload(executor)

    executor.execute({"action": "buy_leap", "ticker": "ON", "strike": 130,
                      "contracts": 5, "execution_price": 3300, "stock_price": 145,
                      "expiration": "2026-12-18", "override_reason": "test fixture"})
    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 140.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 145})
    res = executor.execute({"action": "close_short", "ticker": "ON", "strike": 140.5,
                            "contracts": 5, "close_price_per_share": 2.5, "stock_price": 142})

    state = logging_handler.load_state()
    # buy_leap: extrinsic_at_entry = (3300 - (145-130)*100) * 5 = (3300-1500)*5 = 9000
    assert state["extrinsic_payback"]["ON"]["leap_extrinsic_at_entry"] == 9000.0
    # sell short extrinsic = 6.0 - (145-140.5)=4.5 -> 1.5; close paid back = 2.5 - 1.5 = 1.0
    # net juice/share 0.5 * 5 * 100 = 250
    assert res["execution"]["net_juice_total"] == 250.0
    assert state["theta_ledger"]["totals"]["ytd"] == 250.0
    assert state["extrinsic_payback"]["ON"]["collected_to_date"] == 250.0
    # short was closed -> removed from the position
    pos = logging_handler.find_position(state, "ON")
    assert pos["short_calls"] == []
    # LEAP expiration is persisted at entry for exact close matching later.
    assert pos["leap"]["expiration"] == "2026-12-18"

    # The LEAP extrinsic is folded into the ledger as the income hurdle: only
    # $250 of the $9000 is filled, so the book is not yet income-positive.
    summary = state["theta_ledger"]["extrinsic_summary"]
    assert summary["leap_extrinsic_at_entry"] == 9000.0
    assert summary["remaining_to_payback"] == 8750.0
    assert summary["net_income"] == -8750.0
    assert summary["income_positive"] is False


def test_close_leap_clears_position_and_records_pnl(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    import importlib
    import logging_handler
    importlib.reload(logging_handler)
    import executor
    importlib.reload(executor)

    executor.execute({"action": "buy_leap", "ticker": "ON", "strike": 130,
                      "contracts": 5, "execution_price": 3300, "stock_price": 145,
                      "override_reason": "test fixture"})
    # Sell the LEAP to close: proceeds 3600*5=18000 vs cost basis 3300*5=16500.
    res = executor.execute({"action": "close_leap", "ticker": "ON", "strike": 130,
                            "contracts": 5, "close_price": 3600, "stock_price": 150,
                            "exit_reason": "TARGET_REACHED"})
    assert res["execution"]["realized_pnl"] == 1500.0
    # intrinsic/contract = (150-130)*100 = 2000; extrinsic remaining = (3600-2000)*5 = 8000
    assert res["execution"]["extrinsic_remaining"] == 8000.0

    state = logging_handler.load_state()
    pos = logging_handler.find_position(state, "ON")
    assert pos["leap"] is None
    assert pos["status"] == "closed"  # no shares or shorts left


def test_execute_rejects_bad_action():
    import executor
    with pytest.raises(ValueError):
        executor.execute({"action": "nope", "ticker": "ON"})


def test_execute_reports_filled_status(monkeypatch, tmp_path):
    # The paper/logged path commits immediately, so the response status is
    # "filled" — the frontend toasts a success on it (a future live path returns
    # "working" and resolves the fill / auto-cancel asynchronously).
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    import importlib
    import logging_handler
    importlib.reload(logging_handler)
    import executor
    importlib.reload(executor)

    res = executor.execute({"action": "buy_leap", "ticker": "ON", "strike": 130,
                            "contracts": 5, "execution_price": 3300, "stock_price": 145,
                            "override_reason": "test fixture"})
    assert res["status"] == "filled" and res["mode"] == "logged"


# ---- live order ticket + place/poll/cancel lifecycle -----------------------
def test_a_forced_chain_pull_is_floored_per_ticker(monkeypatch):
    """The ticket's bid/ask poll asks for a FORCED chain pull every cycle. The
    chain is the heaviest Schwab call there is, and re-fetching unchanged strikes
    spends the paced request budget with the operator's next ORDER queued behind
    it — so a forced pull inside the floor is served the cached chain."""
    import option_chain as oc

    pulls = {"n": 0}

    class _Client:
        def get_option_chain(self, ticker, **kwargs):
            pulls["n"] += 1
            return {"status": "SUCCESS", "callExpDateMap": {}}

    monkeypatch.setattr(oc.schwab_api, "market_configured", lambda: True)
    monkeypatch.setattr(oc.data_handler, "client", lambda: _Client())
    monkeypatch.setattr(oc, "_chain_cache", {})
    monkeypatch.setattr(config, "CHAIN_LIVE_REFRESH_MIN_SECONDS", 20)

    assert oc._fetch_chain("ABC")["status"] == "SUCCESS"
    assert pulls["n"] == 1
    oc._fetch_chain("ABC", refresh=True)        # inside the floor — cached
    oc._fetch_chain("ABC", refresh=True)
    assert pulls["n"] == 1

    # Past the floor, a forced pull goes live again — the ticket still tracks the
    # market, just at a cadence the request budget survives.
    stamped, payload = oc._chain_cache["ABC"]
    oc._chain_cache["ABC"] = (stamped - 21, payload)
    oc._fetch_chain("ABC", refresh=True)
    assert pulls["n"] == 2

    # An unforced read keeps the full 5-minute TTL.
    oc._chain_cache["ABC"] = (time.time() - 60, payload)
    oc._fetch_chain("ABC")
    assert pulls["n"] == 2


def test_fetch_chain_retries_narrower_window_on_chain_not_found(monkeypatch):
    """Live case (SPCX): the wide LEAP-spanning request 404s even though Schwab
    has calls and puts listed — its furthest expiration is just closer than that
    window asks for. _fetch_chain must retry once with a narrower window rather
    than surfacing the failure outright."""
    import option_chain as oc
    import schwab_api

    calls = []

    class _Client:
        def get_option_chain(self, ticker, from_date=None, to_date=None, **kwargs):
            calls.append(to_date)
            if len(calls) == 1:
                raise schwab_api.SchwabChainNotFoundError(f"no chain out to {to_date}")
            return {"status": "SUCCESS", "callExpDateMap": {}}

    monkeypatch.setattr(oc.schwab_api, "market_configured", lambda: True)
    monkeypatch.setattr(oc.data_handler, "client", lambda: _Client())
    monkeypatch.setattr(oc, "_chain_cache", {})

    result = oc._fetch_chain("SPCX")
    assert result["status"] == "SUCCESS"
    assert len(calls) == 2
    # The retry's window is meaningfully narrower than the first, wide attempt.
    from datetime import datetime
    first_dte = (datetime.strptime(calls[0], "%Y-%m-%d") - datetime.now()).days
    second_dte = (datetime.strptime(calls[1], "%Y-%m-%d") - datetime.now()).days
    assert second_dte < first_dte


def test_fetch_chain_narrow_retry_failure_still_raises(monkeypatch):
    """If even the narrower window 404s, the (still informative) error propagates
    rather than being swallowed."""
    import option_chain as oc
    import schwab_api

    class _Client:
        def get_option_chain(self, ticker, from_date=None, to_date=None, **kwargs):
            raise schwab_api.SchwabChainNotFoundError(f"no chain out to {to_date}")

    monkeypatch.setattr(oc.schwab_api, "market_configured", lambda: True)
    monkeypatch.setattr(oc.data_handler, "client", lambda: _Client())
    monkeypatch.setattr(oc, "_chain_cache", {})

    with pytest.raises(schwab_api.SchwabChainNotFoundError):
        oc._fetch_chain("SPCX")


def test_fetch_chain_probes_known_expiration_when_both_ranges_404(monkeypatch):
    """Second live round on SPCX: even the narrow ~90-day window 404d, despite
    covering a date (the position's own open short's expiration) Schwab
    demonstrably lists contracts for. A single-date probe on that known-good
    expiration is the last thing worth trying before concluding this isn't a
    date-range problem at all."""
    import option_chain as oc
    import schwab_api

    calls = []

    class _Client:
        def get_option_chain(self, ticker, from_date=None, to_date=None,
                              expiry_date=None, **kwargs):
            calls.append((from_date, to_date, expiry_date))
            if expiry_date is None:
                raise schwab_api.SchwabChainNotFoundError("no chain in range")
            return {"status": "SUCCESS", "callExpDateMap": {}}

    monkeypatch.setattr(oc.schwab_api, "market_configured", lambda: True)
    monkeypatch.setattr(oc.data_handler, "client", lambda: _Client())
    monkeypatch.setattr(oc, "_chain_cache", {})

    result = oc._fetch_chain("SPCX", known_expiration="2026-09-25")
    assert result["status"] == "SUCCESS"
    assert len(calls) == 3
    assert calls[2] == (None, None, "2026-09-25")


def test_fetch_chain_gives_up_with_a_clear_diagnosis_when_even_the_known_date_404s(monkeypatch):
    """When a probe on a date the position's own fill already trades still 404s,
    this can't be a date-range issue — the error must say so plainly rather than
    keep suggesting a narrower window."""
    import option_chain as oc
    import schwab_api

    class _Client:
        def get_option_chain(self, ticker, from_date=None, to_date=None,
                              expiry_date=None, **kwargs):
            raise schwab_api.SchwabChainNotFoundError("no chain")

    monkeypatch.setattr(oc.schwab_api, "market_configured", lambda: True)
    monkeypatch.setattr(oc.data_handler, "client", lambda: _Client())
    monkeypatch.setattr(oc, "_chain_cache", {})

    with pytest.raises(schwab_api.SchwabError, match="isn't a date-range issue"):
        oc._fetch_chain("SPCX", known_expiration="2026-09-25")


def test_short_call_dte_recomputed_from_calendar_not_frozen_at_sale():
    """Unlike leap_dte (already recomputed from the calendar every pass), a
    short call's own `dte` used to be whatever the sell/roll ticket stamped
    once (executor.py's payload.get("dte", 5)) and never changed afterward —
    so a call sold with 6 DTE still read "6" the morning it actually expired,
    which made ROLL_SCHEDULED_WEEKLY (dte <= EXPIRY_WARN_DTE) unreachable by
    calendar decay alone. recompute_derived must now recompute it from
    (expiration - today), the same derivation leap_dte already gets."""
    import logging_handler as log
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).date()
    state = log._default_state()
    state["positions"] = [{
        "ticker": "IBIT", "status": "active", "position_type": "SHARES",
        "shares": {"count": 100, "cost_basis_per_share": 44.51},
        "short_calls": [{
            "strike": 43.0, "contracts": 1, "expiration": today.isoformat(),
            "dte": 6,  # stale — stamped when sold a week ago, never refreshed
            "entry_premium_total": 200.0, "current_bid": 1.9,
            "entry_extrinsic_per_share": 1.0,
        }],
    }]
    log.recompute_derived(state)
    assert state["positions"][0]["short_calls"][0]["dte"] == 0


def test_short_call_dte_falls_back_to_stored_value_without_an_expiration():
    """A leg with no (or an unparseable) expiration keeps its stored dte —
    same fallback leap_dte already uses — rather than being blanked."""
    import logging_handler as log

    state = log._default_state()
    state["positions"] = [{
        "ticker": "IBIT", "status": "active", "position_type": "SHARES",
        "shares": {"count": 100, "cost_basis_per_share": 44.51},
        "short_calls": [{"strike": 43.0, "contracts": 1, "dte": 6}],
    }]
    log.recompute_derived(state)
    assert state["positions"][0]["short_calls"][0]["dte"] == 6


def test_occ_symbol_and_order_ticket():
    import schwab_api
    assert schwab_api.occ_option_symbol("AAPL", "2024-09-20", 250) == "AAPL  240920C00250000"
    sym = schwab_api.occ_option_symbol("ON", "2026-07-10", 139.5)
    assert sym == "ON    260710C00139500"  # 6-char root, half-strike ×1000
    order = schwab_api.build_single_leg_order("SELL_TO_OPEN", 5, sym, 6.0)
    assert order["orderType"] == "LIMIT" and order["price"] == "6.00" and order["duration"] == "DAY"
    leg = order["orderLegCollection"][0]
    assert leg["instruction"] == "SELL_TO_OPEN" and leg["quantity"] == 5
    assert leg["instrument"] == {"symbol": sym, "assetType": "OPTION"}


class _FakeSchwab:
    """Minimal stand-in for the live Schwab client used by the order lifecycle."""
    def __init__(self, status="WORKING", fill_price=None):
        self._status, self._fill_price = status, fill_price
        self.placed = self.canceled = None
    def primary_account_hash(self):
        return "HASH"
    def get_quotes(self, symbols):
        # Fresh two-sided quote so the send-time re-price validates (mid 6.0 matches
        # the sell payloads' staged 6.0). No quoteTimeMs => not a staleness reject.
        return {s: {"bid": 5.9, "ask": 6.1} for s in symbols}
    def place_order(self, account_hash, order):
        self.placed = (account_hash, order)
        return {"orderId": "ORD1"}
    def get_order(self, account_hash, order_id):
        out = {"status": self._status}
        if self._fill_price is not None:
            out["orderActivityCollection"] = [{"executionLegs": [{"price": self._fill_price}]}]
        return out
    def cancel_order(self, account_hash, order_id):
        self.canceled = (account_hash, order_id)
        # Schwab cancels asynchronously; a normal successful cancel lands the
        # order in a terminal CANCELED state, which the confirm re-poll then sees.
        self._status = "CANCELED"
        return {"canceled": True}


def _live_executor(monkeypatch, tmp_path, fake):
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    import importlib
    import logging_handler
    importlib.reload(logging_handler)
    import executor
    importlib.reload(executor)
    import data_handler
    import schwab_api
    monkeypatch.setattr(executor, "live_enabled", lambda: True)
    monkeypatch.setattr(schwab_api, "configured", lambda: True)
    monkeypatch.setattr(data_handler, "client", lambda: fake)
    return executor, logging_handler


def test_live_order_places_then_fills_and_commits(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="FILLED", fill_price=5.0)
    executor, log = _live_executor(monkeypatch, tmp_path, fake)

    res = executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                            "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                            "expiration": "2026-07-10"})
    # Placed a working order — nothing committed to state yet.
    assert res["status"] == "working" and res["order_id"] == "ORD1"
    assert res["option_symbol"] == "ON    260710C00139500"
    assert fake.placed[1]["orderLegCollection"][0]["instruction"] == "SELL_TO_OPEN"
    state = log.load_state()
    assert state["executions"] == [] and "ORD1" in state["pending_orders"]

    # Poll: it filled → commit at the real 5.0 fill (not the 6.0 limit) and clear.
    st = executor.order_status("ORD1")
    assert st["status"] == "filled"
    state = log.load_state()
    assert "ORD1" not in state["pending_orders"]
    pos = log.find_position(state, "ON")
    assert len(pos["short_calls"]) == 1 and pos["short_calls"][0]["strike"] == 139.5
    assert state["executions"][-1]["premium_per_share"] == 5.0


def test_live_order_cancel_clears_pending(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)

    res = executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                            "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                            "expiration": "2026-07-10"})
    assert res["status"] == "working"
    assert executor.order_status("ORD1")["status"] == "working"  # not filled yet

    cancelled = executor.cancel_order("ORD1")
    assert cancelled["status"] == "canceled"
    assert fake.canceled == ("HASH", "ORD1")
    state = log.load_state()
    assert "ORD1" not in state["pending_orders"] and state["executions"] == []


def test_cancel_commits_a_fill_that_slipped_in(monkeypatch, tmp_path):
    # The order can fill in the gap between the last poll and the cancel.
    # cancel_order must settle that fill (cancelling a filled order fails at the
    # broker) rather than drop the pending record and lose the trade.
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)

    res = executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                            "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                            "expiration": "2026-07-10"})
    assert res["status"] == "working"

    fake._status, fake._fill_price = "FILLED", 5.0  # filled just before we cancel
    out = executor.cancel_order("ORD1")
    assert out["status"] == "filled"
    assert fake.canceled is None  # never asked the broker to cancel a filled order
    state = log.load_state()
    assert "ORD1" not in state["pending_orders"]
    pos = log.find_position(state, "ON")
    assert len(pos["short_calls"]) == 1 and state["executions"][-1]["premium_per_share"] == 5.0


def test_cancel_failure_keeps_pending_order(monkeypatch, tmp_path):
    # A broker cancel that fails leaves the order STILL WORKING at Schwab — we
    # must keep the pending record and surface the error, not silently forget it
    # (else the operator's next order collides: "an order is already running").
    import schwab_api
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)

    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                      "expiration": "2026-07-10"})

    def boom(account_hash, order_id):
        raise schwab_api.SchwabError("schwab cancel order: HTTP 400 order not cancelable")
    fake.cancel_order = boom

    with pytest.raises(schwab_api.SchwabError):
        executor.cancel_order("ORD1")
    state = log.load_state()
    assert "ORD1" in state["pending_orders"]  # not forgotten while still live


def test_cancel_not_confirmed_keeps_pending_and_reports_pending_cancel(monkeypatch, tmp_path):
    # Schwab's DELETE only ACKNOWLEDGES the cancel — the order can stay WORKING
    # (PENDING_CANCEL) and still fill. We must NOT claim it canceled or drop the
    # pending record until the broker actually confirms a terminal state; doing
    # so is what showed orders "cancelled" in the app while ToS still worked them.
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)

    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                      "expiration": "2026-07-10"})

    # Broker acknowledges the cancel but leaves the order WORKING (async, unconfirmed).
    ack = []
    def ack_only(account_hash, order_id):
        ack.append((account_hash, order_id))
        return {"canceled": True}
    fake.cancel_order = ack_only
    monkeypatch.setattr(executor, "CANCEL_CONFIRM_TIMEOUT_S", 0.3)
    monkeypatch.setattr(executor, "CANCEL_CONFIRM_POLL_S", 0.1)

    out = executor.cancel_order("ORD1")
    assert out["status"] == "pending_cancel"
    assert ack == [("HASH", "ORD1")]  # we DID ask the broker to cancel
    state = log.load_state()
    assert "ORD1" in state["pending_orders"]  # record kept — order may still be live


def test_cancel_confirms_a_fill_that_lands_during_confirmation(monkeypatch, tmp_path):
    # The order can fill AFTER we issue the cancel but before it takes hold. The
    # confirm re-poll must settle that fill rather than report it canceled.
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)

    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                      "expiration": "2026-07-10"})

    def fills_instead(account_hash, order_id):
        fake.canceled = (account_hash, order_id)
        fake._status, fake._fill_price = "FILLED", 5.0  # raced us to a fill
        return {"canceled": True}
    fake.cancel_order = fills_instead
    monkeypatch.setattr(executor, "CANCEL_CONFIRM_POLL_S", 0.05)

    out = executor.cancel_order("ORD1")
    assert out["status"] == "filled"
    state = log.load_state()
    assert "ORD1" not in state["pending_orders"]
    pos = log.find_position(state, "ON")
    assert len(pos["short_calls"]) == 1 and state["executions"][-1]["premium_per_share"] == 5.0


def test_roll_short_closes_old_and_opens_new(monkeypatch, tmp_path):
    # A roll is one operation: buy to close the old short and sell a new one at a
    # freely chosen week + strike. Both legs are logged; the position ends with a
    # single short at the new strike/expiration and the close books net juice.
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    import importlib
    import logging_handler
    importlib.reload(logging_handler)
    import executor
    importlib.reload(executor)

    # to_expiration is pinned to "today + 7" (not a hardcoded literal) — the
    # new leg's dte is now recomputed from the calendar on every write (see
    # test_short_call_dte_recomputed_from_calendar_not_frozen_at_sale), so a
    # fixed past/future date would no longer round-trip to to_dte below.
    from datetime import datetime, timedelta, timezone
    to_exp = (datetime.now(timezone.utc).date() + timedelta(days=7)).isoformat()

    executor.execute({"action": "buy_leap", "ticker": "ON", "strike": 130,
                      "contracts": 5, "execution_price": 3300, "stock_price": 145,
                      "override_reason": "test fixture"})
    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 140.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 145,
                      "expiration": "2026-07-03"})
    res = executor.execute({
        "action": "roll_short", "ticker": "ON", "contracts": 5,
        "from_strike": 140.5, "close_price_per_share": 2.5,
        "to_strike": 139.0, "premium_per_share": 5.0,
        "to_expiration": to_exp, "to_dte": 7, "stock_price": 142})

    # net credit = new premium total (5.0*5*100=2500) − buyback (2.5*5*100=1250)
    assert res["net_credit"] == 1250.0
    assert [e["roll_leg"] for e in res["executions"]] == ["close", "open"]

    state = logging_handler.load_state()
    pos = logging_handler.find_position(state, "ON")
    assert len(pos["short_calls"]) == 1
    new = pos["short_calls"][0]
    assert new["strike"] == 139.0 and new["expiration"] == to_exp and new["dte"] == 7
    # Closing the 140.5 (sold extrinsic 1.5, paid back 1.0) books 0.5/sh*5*100=250.
    assert state["theta_ledger"]["totals"]["ytd"] == 250.0
    assert state["extrinsic_payback"]["ON"]["collected_to_date"] == 250.0


def test_roll_short_requires_both_strikes(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    import importlib
    import logging_handler
    importlib.reload(logging_handler)
    import executor
    importlib.reload(executor)
    with pytest.raises(ValueError):
        executor.execute({"action": "roll_short", "ticker": "ON", "contracts": 5,
                          "from_strike": 140.5, "stock_price": 142})


# ---- earnings --------------------------------------------------------------
def test_earnings_summary_flags_warning_window():
    import earnings
    from datetime import date, timedelta
    soon = (date.today() + timedelta(days=3)).isoformat()
    far = (date.today() + timedelta(days=40)).isoformat()
    assert earnings._summary("ON", soon, "x")["warning"] is True
    assert earnings._summary("ON", soon, "x")["days_until"] == 3
    assert earnings._summary("ON", far, "x")["warning"] is False
    assert earnings._summary("ON", None, "x")["date"] is None


def test_earnings_override_beats_provider(monkeypatch):
    import earnings
    from datetime import date, timedelta
    d = (date.today() + timedelta(days=2)).isoformat()
    monkeypatch.setattr(earnings, "_override", lambda t: d)
    out = earnings.next_earnings("ON")
    assert out["source"] == "override" and out["date"] == d and out["warning"] is True


def test_earnings_unknown_when_provider_unconfigured(monkeypatch):
    import alpha_vantage
    import earnings
    monkeypatch.setattr(earnings, "_override", lambda t: None)
    monkeypatch.setattr(alpha_vantage, "configured", lambda: False)
    out = earnings.next_earnings("ZZZZ", refresh=True)
    assert out["date"] is None and out["source"] == "alpha_vantage"


def test_earnings_summary_staleness_and_conflict():
    import time
    import config
    import earnings
    from datetime import date, timedelta
    soon = (date.today() + timedelta(days=3)).isoformat()
    assert earnings._summary("ON", soon, "cache", rec={"fetched_at": time.time()})["stale"] is False
    old = {"fetched_at": time.time() - (config.EARNINGS_STALE_DAYS + 1) * 86400}
    assert earnings._summary("ON", soon, "cache", rec=old)["stale"] is True
    # A hand-set override never goes stale.
    assert earnings._summary("ON", soon, "override", rec={"fetched_at": 0})["stale"] is False
    # Conflict flag flows through from the cache rec.
    assert earnings._summary("ON", soon, "cache",
                             rec={"conflict": True, "schwab_date": soon})["conflict"] is True


def test_earnings_cross_check_fills_and_flags_conflict(monkeypatch):
    import earnings
    from datetime import date, timedelta
    av = (date.today() + timedelta(days=5)).isoformat()
    schwab = (date.today() + timedelta(days=20)).isoformat()
    monkeypatch.setattr(earnings, "_fetch_av_date", lambda t: av)
    monkeypatch.setattr(earnings, "_fetch_schwab_date", lambda t: schwab)
    rec = earnings._fetch_combined("ON")
    assert rec["date"] == av and rec["source"] == "alpha_vantage"
    assert rec["conflict"] is True and rec["schwab_date"] == schwab
    # AV blank -> Schwab fills the gap, no conflict.
    monkeypatch.setattr(earnings, "_fetch_av_date", lambda t: None)
    rec2 = earnings._fetch_combined("ON")
    assert rec2["date"] == schwab and rec2["source"] == "schwab" and rec2["conflict"] is False
    # Agreeing sources within the tolerance -> no conflict.
    monkeypatch.setattr(earnings, "_fetch_av_date", lambda t: av)
    monkeypatch.setattr(earnings, "_fetch_schwab_date", lambda t: av)
    assert earnings._fetch_combined("ON")["conflict"] is False


def test_earnings_calendar_parses_soonest_first(monkeypatch):
    import alpha_vantage
    csv_text = ("symbol,name,reportDate,fiscalDateEnding,estimate,currency\n"
                "ON,ON Semiconductor,2026-07-28,2026-06-30,1.10,USD\n"
                "ON,ON Semiconductor,2026-10-27,2026-09-30,1.20,USD\n")
    monkeypatch.setattr(alpha_vantage, "_get_csv", lambda params, timeout=20: csv_text)
    rows = alpha_vantage.earnings_calendar("ON")
    assert len(rows) == 2 and rows[0]["reportDate"] == "2026-07-28"


def test_rs3m_returns_native_float():
    # round() on a numpy scalar yields numpy.float64, whose comparisons produce
    # numpy.bool_ (not JSON serializable). rs3m must return a native float.
    n = 100
    bench = _frame([100.0] * n)
    strong = _frame([100 + i for i in range(n)])
    assert type(ind.rs3m(strong, bench)) is float


def test_entry_gate_is_json_serializable(monkeypatch):
    # Feed real numbers through the whole gate and assert the response has no
    # numpy types left (regression for "Object of type bool is not JSON
    # serializable").
    import json
    import data_handler
    import screening

    n = 120
    spy = _frame([100.0] * n)
    strong = _frame([100 + i * 0.8 for i in range(n)])

    def fake_get_daily(symbol, force=False):
        return spy if symbol.upper() == "SPY" else strong

    monkeypatch.setattr(data_handler, "get_daily", fake_get_daily)
    monkeypatch.setattr(data_handler, "get_many", lambda syms, force=False: {s.upper(): strong for s in syms})
    monkeypatch.setattr(data_handler, "prefetch", lambda syms, force=False: None)
    screening._results.clear()  # bypass the TTL cache

    gate = screening.entry_gate("NVDA")
    # Must not raise:
    json.dumps(gate)
    assert gate["verdict"] in ("ELIGIBLE", "BLOCKED")
    assert isinstance(gate["blocked_by"], list)


def test_the_light_vote_ranks_and_no_longer_blocks(monkeypatch):
    # This used to assert that a YELLOW (3-of-4) name did NOT clear Level 3 — a
    # watchlist state, never enterable. The light vote is a RANKING input now, so
    # the same name is ELIGIBLE and carries its missing light in `ranking`.
    import screening
    screening._results.clear()
    monkeypatch.setattr(screening, "regime",
                        lambda: {"status": "green", "breadth": 70, "vix": 15})
    monkeypatch.setattr(screening, "sectors",
                        lambda: {"XLK": {"name": "Technology", "rs1m": 5.0, "rs3m": 20,
                                         "breadth": 70, "atr_expanding": True, "status": "green"}})
    lights = {"close_vs_ma": {"signal": "green"}, "fast_vs_slow": {"signal": "green"},
              "sar": {"signal": "green"}, "momentum": {"signal": "red"}}   # 3 green -> YELLOW
    monkeypatch.setattr(screening, "_stock_row", lambda *a, **k: {
        "ticker": "NVDA", "sector": "XLK", "lights": lights, "greens": 3,
        "verdict": "yellow", "atr_pct": 3.0, "consolidating": True,
        "right_spot": {"pass": True, "checks": [], "blocked_by": []}, "status": "wait"})

    gate = screening.entry_gate("NVDA")
    assert gate["verdict"] == "ELIGIBLE"           # 3-of-4 no longer blocks
    assert gate["ranking"]["stock_greens"] == 3    # ...and the vote is carried to rank
    assert gate["lights"] is lights


def test_stock_row_sector_etf_carries_no_sector_rs_surface(monkeypatch):
    # XLK entered as its own CFM candidate used to need three special cases: N/A
    # rs3m/rs1m-vs-Sector (a self-comparison computes a misleading ~0) and a
    # waived vs-sector veto. All three went with the sector RS removal on
    # 2026-08-21 (docs/decision-2026-08-21-remove-sector-rs.md) — there is simply
    # no sector-relative surface left to special-case. The lights run identically.
    import data_handler
    import screening

    df = _frame([100 + i * 0.08 for i in range(230)])   # gentle uptrend -> 4 green + right spot
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)

    row = screening._stock_row("XLK", df, "XLK", regime_green=True, sector_strong=True)
    assert row["is_sector_etf"] is True
    assert row["is_etf"] is True
    # Both vs-sector RS legs were removed 2026-08-21
    # (docs/decision-2026-08-21-remove-sector-rs.md); the fields are gone, not None.
    assert "rs3m_vs_sector" not in row
    assert "rs1m_vs_sector" not in row
    # The veto itself is gone from the list, for every name.
    assert not any(v["id"] == "rs3m_vs_sector" for v in row["vetoes"])
    assert {v["id"] for v in row["vetoes"]} == {"atr_expanding_high_ivr", "close_below_ma200"}
    assert row["verdict"] == "green"
    assert row["status"] == "ready"


def test_entry_gate_level4_is_the_right_spot_gate(monkeypatch):
    # Level 4 is the SEPARATE right-spot gate (not a light). A 4/4-green but
    # EXTENDED name clears Level 3 (lights green) yet fails Level 4 on extension.
    import data_handler
    import screening
    screening._results.clear()

    n = 260
    spy = _frame([100.0] * n)
    # Steep uptrend -> green lights, but extended. A little sinusoidal noise on
    # top of the ramp (rather than a perfectly monotonic line) gives it real
    # up/down days: a perfectly monotonic series has ZERO down-days, which
    # degenerates the structure classifier's up/down-volume ratio to
    # unmeasurable (InstFlow -> INSUFFICIENT_DATA -> entrability BLOCKED),
    # which would make route() route to shares for a reason unrelated to what
    # this test is actually exercising.
    import math
    breakout = _frame([100 + i * 0.7 + 3 * math.sin(i / 3.0) for i in range(n)])

    def fake_get_daily(symbol, force=False):
        return spy if symbol.upper() == "SPY" else breakout

    monkeypatch.setattr(data_handler, "get_daily", fake_get_daily)
    monkeypatch.setattr(data_handler, "get_many", lambda syms, force=False: {s.upper(): breakout for s in syms})
    monkeypatch.setattr(data_handler, "prefetch", lambda syms, force=False: None)
    monkeypatch.setattr(screening, "regime",
                        lambda: {"status": "green", "breadth": 70, "vix": 15})
    monkeypatch.setattr(screening, "sectors",
                        lambda: {"XLK": {"name": "Technology", "rs1m": 5.0, "rs3m": 20,
                                         "breadth": 70, "atr_expanding": False, "status": "green"}})

    gate = screening.entry_gate("XLK")
    # Extended past the old Level-4 bar. That no longer blocks — it selects the
    # ROUTE: you are paid to wait for the price via a weekly put instead.
    assert gate["verdict"] == "ELIGIBLE"
    assert gate["ranking"]["right_spot"]["pass"] is False
    assert gate["route"]["route"] == "CASH_SECURED_PUT"


def test_rs_vs_spy_min_uses_a_lower_bar_for_etfs():
    import config
    assert config.rs_vs_spy_min(is_etf=False) == config.STOCK_RS_VS_SPY_MIN
    assert config.rs_vs_spy_min(is_etf=True) == config.STOCK_RS_VS_SPY_MIN_ETF
    assert config.STOCK_RS_VS_SPY_MIN_ETF < config.STOCK_RS_VS_SPY_MIN


def test_stock_and_etf_get_identical_lights_and_right_spot(monkeypatch):
    # Evaluation is IDENTICAL for stocks and ETFs on the same series: same lights,
    # same right-spot verdict. Only the vs-sector veto applicability differs (waived
    # for ETFs), which doesn't change the outcome when no sector frame is supplied.
    import data_handler
    import screening
    import sector_data

    df = _frame([100 + i * 0.08 for i in range(230)])
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)

    monkeypatch.setattr(sector_data, "is_etf", lambda t: False)
    as_stock = screening._stock_row("NVDA", df, "XLK", regime_green=True, sector_strong=True)
    monkeypatch.setattr(sector_data, "is_etf", lambda t: True)
    as_etf = screening._stock_row("QQQ", df, "XLK", regime_green=True, sector_strong=True)
    assert as_stock["lights"] == as_etf["lights"]
    assert as_stock["verdict"] == as_etf["verdict"]
    assert as_stock["right_spot"]["pass"] == as_etf["right_spot"]["pass"]


def test_stock_filter_includes_the_sector_etf_alongside_constituents(monkeypatch):
    import data_handler
    import screening
    screening._results.clear()

    df = _frame([100.0] * 70)
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(data_handler, "prefetch", lambda syms, force=False: None)
    monkeypatch.setattr(screening, "regime", lambda: {"status": "green"})
    monkeypatch.setattr(screening, "sectors", lambda: {"XLK": {"status": "green"}})
    monkeypatch.setattr(ind, "rs3m", lambda d, b, **k: 5.0)
    monkeypatch.setattr(ind, "atr_pct", lambda d, **k: 2.0)
    monkeypatch.setattr(ind, "consolidating", lambda d: True)

    rows = screening._compute_stock_filter("XLK")
    tickers = [r["ticker"] for r in rows]
    assert "XLK" in tickers  # the ETF is a row in its own sector's filter view
    etf_row = next(r for r in rows if r["ticker"] == "XLK")
    assert etf_row["is_sector_etf"] is True
    assert "NVDA" in tickers  # constituents are still present


def test_filter_ready_requires_regime_and_sector(monkeypatch):
    # A stock can be lights-GREEN + in the right spot (gate Levels 3/4) yet not
    # entry-ready because the market regime or its sector isn't green. The filter's
    # "ready" must agree with the gate's READY TO ENTER, naming what blocks it.
    import data_handler
    import screening

    df = _frame([100 + i * 0.08 for i in range(230)])   # 4 green + right spot
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)

    # A weak regime blocks even a lights-GREEN, in-the-right-spot name.
    weak_regime = screening._stock_row("NVDA", df, "XLK", regime_green=False, sector_strong=True)
    assert weak_regime["verdict"] == "green"
    assert weak_regime["enterable"] is True            # the stock itself is enterable...
    assert weak_regime["status"] == "wait"             # ...but the pipeline isn't ready
    assert "regime" in weak_regime["blocked_by"]

    all_green = screening._stock_row("NVDA", df, "XLK", regime_green=True, sector_strong=True)
    assert all_green["status"] == "ready"
    assert all_green["blocked_by"] == []


def test_level2_is_a_veto_not_a_selector(monkeypatch):
    # The Level-2 reframe: a merely-NEUTRAL sector (not strong, but not
    # deteriorating) now PASSES Level 2, where the old "sector strong" bar failed
    # it. Only positive deterioration (RS1M<0 / breadth collapsing / under
    # distribution) blocks.
    import screening
    screening._results.clear()
    df = _frame([100 + i * 0.08 for i in range(230)])
    monkeypatch.setattr(__import__("data_handler"), "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(screening, "regime", lambda: {"status": "green", "published_regime": "green"})

    # SECTOR NO LONGER VETOES. All three of these — weak RS1M, collapsing breadth,
    # a sector under distribution — used to be Level-2 veto legs. They are ranking
    # inputs now: a deteriorating sector costs a name rank, never eligibility.
    import scan_score
    for sector in ({"rs1m": 1.0, "breadth": 50.0, "inst_flow": "NO_INTEREST"},
                   {"rs1m": -3.0, "breadth": 70.0, "inst_flow": "ACCUMULATING"},
                   {"rs1m": 5.0, "breadth": 20.0, "inst_flow": "DISTRIBUTING"}):
        screening._results.clear()
        monkeypatch.setattr(screening, "sectors", lambda s=sector: {"XLK": s})
        gate = screening.entry_gate("NVDA")
        assert gate["verdict"] == "ELIGIBLE", sector
        assert not any("sector" in b for b in gate["blocked_by"]), sector

    # A weak sector DOES cost rank — the input is wired, not merely dropped.
    strong = scan_score.compute_score(sector_rs1m=5.0, sector_breadth=70.0,
                                      net_juice_weekly_pct=2.0)
    weak = scan_score.compute_score(sector_rs1m=-5.0, sector_breadth=20.0,
                                    net_juice_weekly_pct=2.0)
    assert weak["score"] < strong["score"]


# ---------------------------------------------------------------------------
# Pending-orders panel + on-demand re-poll (a lost fill's recovery path)
# ---------------------------------------------------------------------------
def test_list_pending_orders_exposes_captured_stock_price(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                      "expiration": "2026-07-10"})

    rows = executor.list_pending_orders()
    assert len(rows) == 1
    row = rows[0]
    assert row["order_id"] == "ORD1" and row["ticker"] == "ON" and row["action"] == "sell_short"
    assert row["contracts"] == 5 and row["strike"] == 139.5 and row["expiration"] == "2026-07-10"
    assert row["stock_price"] == 142          # the at-order capture a re-poll books the fill at
    assert row["limit_price"] == 6.0 and row["placed_at"]
    assert row["lock_state"] == "WORKING"


def test_repoll_books_a_fill_the_poll_never_committed(monkeypatch, tmp_path):
    # The order filled at the broker but the app's fill poll never ran (or its
    # commit was overwritten). The pending record is the trace it left; a re-poll
    # must book the fill with the ORIGINAL captured stock price and clear it.
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                      "expiration": "2026-07-10"})
    fake._status, fake._fill_price = "FILLED", 5.0

    out = executor.repoll_pending_orders()
    assert out["polled"] == 1 and out["settled"] == 1 and out["remaining"] == 0
    assert out["results"][0]["status"] == "filled" and out["results"][0]["execution_id"]

    state = log.load_state()
    assert "ORD1" not in state["pending_orders"]
    ex = state["executions"][-1]
    assert ex["action"] == "sell_short" and ex["premium_per_share"] == 5.0
    assert ex["stock_price"] == 142
    pos = log.find_position(state, "ON")
    assert len(pos["short_calls"]) == 1 and pos["short_calls"][0]["strike"] == 139.5
    assert executor.list_pending_orders() == []


def test_repoll_reports_a_broker_error_without_hard_locking(monkeypatch, tmp_path):
    import schwab_api
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                      "expiration": "2026-07-10"})

    def boom(account_hash, order_id):
        raise schwab_api.SchwabError("schwab account: HTTP 429 too many requests")
    fake.get_order = boom

    out = executor.repoll_pending_orders()
    assert out["polled"] == 1 and out["settled"] == 0 and out["remaining"] == 1
    assert out["results"][0]["status"] == "error" and "429" in out["results"][0]["error"]
    state = log.load_state()
    assert "ORD1" in state["pending_orders"]  # kept for the next re-poll
    # A transient read failure on an operator click must NOT lock the position.
    assert state["order_locks"]["ON:sell_short"]["state"] == "WORKING"


def test_repoll_leaves_a_working_order_pending(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    executor.execute({"action": "sell_short", "ticker": "ON", "strike": 139.5,
                      "contracts": 5, "premium_per_share": 6.0, "stock_price": 142,
                      "expiration": "2026-07-10"})
    out = executor.repoll_pending_orders()
    assert out["settled"] == 0 and out["remaining"] == 1
    assert out["results"][0]["status"] == "working"
    assert "ORD1" in log.load_state()["pending_orders"]


# ---------------------------------------------------------------------------
# The stock price at the fill: guaranteed, provenance-stamped, journaled
# ---------------------------------------------------------------------------
def _quote(monkeypatch, price, source="test"):
    import data_handler
    monkeypatch.setattr(
        data_handler, "latest_quote",
        lambda symbol: ({"symbol": symbol, "price": price, "source": source}
                        if price is not None else None))


_ORDER = {"action": "sell_short", "ticker": "ON", "strike": 139.5, "contracts": 5,
          "premium_per_share": 6.0, "expiration": "2026-07-10"}


def test_live_placement_refuses_without_a_stock_price(monkeypatch, tmp_path):
    # No fresh quote and no snapshot: the order must NOT leave the app — the fill
    # would be booked with no spot and the extrinsic split would be wrong forever.
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _quote(monkeypatch, None)
    with pytest.raises(executor.StockPriceUnavailable) as ei:
        executor.execute(dict(_ORDER))
    assert "no underlying quote" in str(ei.value)
    assert fake.placed is None
    assert log.load_state()["pending_orders"] == {}
    assert log.order_journal_entries() == []


def test_fill_books_the_spot_at_the_fill_with_provenance(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _quote(monkeypatch, 142.0)
    res = executor.execute(dict(_ORDER, stock_price=141.0))  # stale snapshot is ignored
    assert res["status"] == "working"
    assert log.get_pending_order("ORD1")["stock_price"] == 142.0

    _quote(monkeypatch, 143.5)                    # the market moved while it worked
    fake._status, fake._fill_price = "FILLED", 5.0
    assert executor.order_status("ORD1")["status"] == "filled"

    ex = log.load_state()["executions"][-1]
    assert ex["stock_price"] == 143.5
    assert ex["stock_price_at_placement"] == 142.0
    assert ex["stock_price_at_fill"] == 143.5
    assert ex["stock_price_source"] == "fill_quote:test"
    assert ex["stock_price_captured_at"]
    # extrinsic = premium − intrinsic at the FILL spot: 5.0 − (143.5 − 139.5)
    assert ex["entry_extrinsic_per_share"] == pytest.approx(1.0)


def test_old_fill_keeps_the_placement_spot_not_a_quote_from_now(monkeypatch, tmp_path):
    # A re-poll hours after the fill: a quote taken NOW is a different moment
    # entirely — the placement-time capture is the better number, and it's labelled.
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _quote(monkeypatch, 142.0)
    executor.execute(dict(_ORDER))

    _quote(monkeypatch, 150.0)
    from datetime import datetime, timedelta, timezone
    filled_at = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    orig_get_order = fake.get_order
    def get_order(account_hash, order_id):
        out = orig_get_order(account_hash, order_id)
        out["closeTime"] = filled_at
        for act in out.get("orderActivityCollection") or []:
            for leg in act.get("executionLegs") or []:
                leg["time"] = filled_at
        return out
    fake.get_order = get_order
    fake._status, fake._fill_price = "FILLED", 5.0

    assert executor.order_status("ORD1")["status"] == "filled"
    ex = log.load_state()["executions"][-1]
    assert ex["stock_price"] == 142.0
    assert ex.get("stock_price_at_fill") is None
    assert ex["stock_price_source"].startswith("placement")
    assert ex["fill_time"].startswith(filled_at[:16])


def test_fill_quote_failure_falls_back_to_the_placement_spot(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _quote(monkeypatch, 142.0)
    executor.execute(dict(_ORDER))

    import data_handler
    def boom(symbol):
        raise RuntimeError("HTTP 429 too many requests")
    monkeypatch.setattr(data_handler, "latest_quote", boom)
    fake._status, fake._fill_price = "FILLED", 5.0

    assert executor.order_status("ORD1")["status"] == "filled"
    ex = log.load_state()["executions"][-1]
    assert ex["stock_price"] == 142.0
    assert ex["stock_price_source"] == "placement:test"


def test_order_journal_records_placement_and_fill_outside_state(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _quote(monkeypatch, 142.0)
    executor.execute(dict(_ORDER))
    _quote(monkeypatch, 143.5)
    fake._status, fake._fill_price = "FILLED", 5.0
    executor.order_status("ORD1")

    path = log.order_journal_path()
    assert path == str(tmp_path / "orders.jsonl") and os.path.exists(path)
    j = log.order_journal_lookup("ORD1")
    assert j["events"] == ["placed", "filled"]
    assert j["ticker"] == "ON" and j["action"] == "sell_short"
    assert j["stock_price_at_placement"] == 142.0
    assert j["stock_price"] == 143.5 and j["stock_price_source"] == "fill_quote:test"
    assert j["execution_ids"] == [log.load_state()["executions"][-1]["id"]]
    assert j["fill_prices"][0]["premium_per_share"] == 5.0

    # A stale copy of the store saved over the fresh one takes the fill away from
    # state.json. The journal is a separate append-only file: still there.
    state = log.load_state()
    state["executions"] = []
    state["positions"] = []
    log.save_state(state)
    assert log.order_journal_lookup("ORD1")["stock_price"] == 143.5
    assert log.order_journal_lookup("NOPE") is None


# ---------------------------------------------------------------------------
# The same guarantee on the CLOSE of the short (extrinsic paid back needs the spot)
# ---------------------------------------------------------------------------
_CLOSE = {"action": "close_short", "ticker": "ON", "strike": 139.5, "contracts": 5,
          "close_price_per_share": 6.0, "expiration": "2026-07-10"}


def _open_short_live(executor, log, fake, monkeypatch, spot=142.0, premium=5.0):
    _quote(monkeypatch, spot)
    executor.execute(dict(_ORDER))
    fake._status, fake._fill_price = "FILLED", premium
    assert executor.order_status("ORD1")["status"] == "filled"
    # The next placement is a NEW broker order.
    fake._status, fake._fill_price = "WORKING", None
    fake.place_order = lambda account_hash, order: {"orderId": "ORD2"}


def test_close_short_live_refuses_without_a_stock_price(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _open_short_live(executor, log, fake, monkeypatch)
    _quote(monkeypatch, None)
    with pytest.raises(executor.StockPriceUnavailable):
        executor.execute(dict(_CLOSE))
    assert "ORD2" not in log.load_state()["pending_orders"]
    assert log.order_journal_lookup("ORD2") is None


def test_close_short_fill_books_juice_paid_back_at_the_fill_spot(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _open_short_live(executor, log, fake, monkeypatch, spot=142.0, premium=5.0)
    opened = log.load_state()["executions"][-1]
    assert opened["entry_extrinsic_per_share"] == pytest.approx(2.5)  # 5.0 − (142 − 139.5)

    _quote(monkeypatch, 141.0)                       # spot when the close is sent
    res = executor.execute(dict(_CLOSE))
    assert res["status"] == "working" and res["order_id"] == "ORD2"
    assert log.get_pending_order("ORD2")["stock_price"] == 141.0

    _quote(monkeypatch, 140.0)                       # spot when it fills
    fake._status, fake._fill_price = "FILLED", 1.0
    assert executor.order_status("ORD2")["status"] == "filled"

    ex = log.load_state()["executions"][-1]
    assert ex["action"] == "close_short"
    assert ex["stock_price"] == 140.0
    assert ex["stock_price_at_placement"] == 141.0
    assert ex["stock_price_at_fill"] == 140.0
    assert ex["stock_price_source"] == "fill_quote:test"
    # extrinsic paid back = close − intrinsic at the FILL spot: 1.0 − (140 − 139.5)
    assert ex["extrinsic_paid_back"] == pytest.approx(0.5)
    assert ex["extrinsic_sold"] == pytest.approx(2.5)
    assert ex["net_juice"] == pytest.approx(2.0)
    pos = log.find_position(log.load_state(), "ON")
    assert pos["short_calls"] == []

    j = log.order_journal_lookup("ORD2")
    assert j["events"] == ["placed", "filled"] and j["action"] == "close_short"
    assert j["stock_price_at_placement"] == 141.0 and j["stock_price"] == 140.0
    assert j["fill_prices"][0]["close_price_per_share"] == 1.0


def test_old_close_fill_keeps_the_placement_spot(monkeypatch, tmp_path):
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _open_short_live(executor, log, fake, monkeypatch)
    _quote(monkeypatch, 141.0)
    executor.execute(dict(_CLOSE))

    from datetime import datetime, timedelta, timezone
    filled_at = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    orig = fake.get_order
    def get_order(account_hash, order_id):
        out = orig(account_hash, order_id)
        out["closeTime"] = filled_at
        return out
    fake.get_order = get_order
    _quote(monkeypatch, 155.0)
    fake._status, fake._fill_price = "FILLED", 1.0
    executor.order_status("ORD2")
    ex = log.load_state()["executions"][-1]
    assert ex["action"] == "close_short" and ex["stock_price"] == 141.0
    assert ex["stock_price_source"] == "placement_stale:test"  # a day between fill and capture


def test_assignment_booking_is_not_an_order_and_needs_no_quote(monkeypatch, tmp_path):
    # close_shares_assigned records an event, never transmits: the no-spot-no-order
    # guard must not refuse it, and the operator's price (else the strike) is kept.
    fake = _FakeSchwab(status="WORKING")
    executor, log = _live_executor(monkeypatch, tmp_path, fake)
    _open_short_live(executor, log, fake, monkeypatch)
    assert executor._transmits("close_shares_assigned") is False
    _quote(monkeypatch, None)
    res = executor.execute({"action": "close_shares_assigned", "ticker": "ON",
                            "strike": 139.5, "contracts": 5, "stock_price": 145.0})
    assert res["status"] == "filled"
    execs = log.load_state()["executions"]
    closed = [e for e in execs if e["action"] == "close_short"][-1]
    assert closed["assigned"] is True and closed["stock_price"] == 145.0
    assert closed["stock_price_source"] == "assignment:supplied"


def test_index_mode_call_ticket_defaults_to_the_entry_week(monkeypatch):
    """Index mode: a new call's default week is Mon–Wed this week, Thursday+ next week
    (market_calendar.entry_weekly_expiration); the juice comparison week is unchanged."""
    from datetime import date
    import data_handler
    import logging_handler as log
    import market_calendar
    import option_chain as oc
    import screening
    import strategy_mode

    monkeypatch.setattr(screening, "regime", lambda: {"status": "green"})
    df = _frame([100.0] * 60)
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(data_handler, "latest_quote", lambda s: {"price": 100.0, "source": "test"})
    row = lambda sym, dte: {"symbol": sym, "strikePrice": 100.0, "daysToExpiration": dte,  # noqa: E731
                            "bid": 1.4, "ask": 1.8, "mark": 1.6, "delta": 0.5}
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {
        "status": "SUCCESS", "underlyingPrice": 100.0,
        "callExpDateMap": {"2026-12-04:2": {"100.0": [row("W1", 2)]},
                           "2026-12-11:9": {"100.0": [row("W2", 9)]}}})
    monkeypatch.setattr(log, "load_state", lambda: {})
    monkeypatch.setattr(log, "find_position", lambda s, t: None)
    monkeypatch.setattr(strategy_mode, "is_index", lambda st=None: True)
    for entry, flagged in ((date(2026, 12, 4), "2026-12-04"), (date(2026, 12, 11), "2026-12-11")):
        monkeypatch.setattr(market_calendar, "entry_weekly_expiration", lambda today, e=entry: e)
        w = oc.option_chain("IWM")["weekly"]
        assert [g["expiration"] for g in w["expirations"] if g.get("is_entry")] == [flagged]
        assert w["entry_expiration"] == flagged
        assert [g["expiration"] for g in w["expirations"] if g["is_comparison"]] == ["2026-12-11"]
