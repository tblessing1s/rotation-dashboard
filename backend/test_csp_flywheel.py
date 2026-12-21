"""csp_flywheel — index-mode cash-secured puts (suggestions only)."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import csp_flywheel as cf  # noqa: E402

TODAY = date(2026, 12, 2)           # a Wednesday
WEEKLY = "2026-12-04"               # Friday, 2 days out
NEXT_WEEKLY = "2026-12-11"
MONTHLY = "2026-12-18"              # 3rd Friday of December


def _c(strike, exp, bid, ask, delta, oi=500, dte=None):
    return {"strike": strike, "expiration": exp, "bid": bid, "ask": ask, "delta": -delta,
            "dte": dte if dte is not None else (date.fromisoformat(exp) - TODAY).days,
            "open_interest": oi, "volatility": None}


@pytest.fixture(autouse=True)
def _reported_delta(monkeypatch):
    # Use the chain's reported delta so the band is exact in tests.
    import indicators
    monkeypatch.setattr(indicators, "put_greeks", lambda *a, **k: (None, None))


CHAIN = [
    _c(225, WEEKLY, 2.90, 3.00, 0.62),      # above spot: in the money — never
    _c(220, WEEKLY, 1.20, 1.26, 0.47),      # at/just below, in band
    _c(219, WEEKLY, 0.95, 1.00, 0.41),
    _c(210, WEEKLY, 0.10, 0.12, 0.08),      # too far below
    _c(220, NEXT_WEEKLY, 2.00, 2.08, 0.48),
    _c(220, MONTHLY, 3.40, 3.70, 0.46, oi=40),
]
SPOT = 220.5


def test_expirations_weekly_by_default_monthly_on_request():
    assert cf.choose_expiration(CHAIN, "weekly", TODAY) == WEEKLY
    assert cf.choose_expiration(CHAIN, "monthly", TODAY) == MONTHLY
    assert cf.choose_expiration([_c(220, "2027-03-19", 1, 1.1, 0.45)], "weekly", TODAY) is None


def test_strike_at_or_just_below_never_in_the_money():
    p = cf.pick_strike(CHAIN, SPOT, WEEKLY)
    assert p["strike"] == 220 and p["in_delta_band"] and p["abs_delta"] == 0.47
    assert p["premium_per_share"] == pytest.approx(1.23)
    # Only an ITM strike available -> nothing, never the ITM put.
    assert cf.pick_strike([_c(225, WEEKLY, 2.9, 3.0, 0.62)], SPOT, WEEKLY) is None
    # Nothing in band -> closest to 0.45 that is still at/below and within 3%.
    p2 = cf.pick_strike([_c(219, WEEKLY, 0.6, 0.65, 0.33), _c(215, WEEKLY, 0.3, 0.32, 0.2)], SPOT, WEEKLY)
    assert p2["strike"] == 219 and p2["in_delta_band"] is False


def test_spread_and_open_interest_checks():
    ok = cf.checks_for({"bid": 1.20, "ask": 1.26, "premium_per_share": 1.23, "open_interest": 500})
    assert ok["warnings"] == [] and ok["spread"] == 0.06
    wide = cf.checks_for({"bid": 1.00, "ask": 1.15, "premium_per_share": 1.075, "open_interest": 500})
    assert any("Wide spread" in w for w in wide["warnings"])           # $0.15 > $0.10
    pct = cf.checks_for({"bid": 0.40, "ask": 0.48, "premium_per_share": 0.44, "open_interest": 500})
    assert any("Wide spread" in w for w in pct["warnings"])            # 18% of premium
    thin = cf.checks_for({"bid": 3.40, "ask": 3.45, "premium_per_share": 3.425, "open_interest": 40})
    assert any("open interest 40" in w for w in thin["warnings"])


def test_csps_in_every_light():
    for light in ("red", "yellow", "green", None):
        assert cf.decide_action(light, None, True)[0] == "sell_put"
    assert "in-the-money" in cf.decide_action("green", None, True)[1]
    assert cf.decide_action("green", {"strike": 220, "expiration": WEEKLY}, True)[0] == "wait"
    assert cf.decide_action("red", None, False)[0] == "need_cash"


LADDER_CHAIN = [
    _c(227, WEEKLY, 7.0, 7.2, 0.80),     # 2.9% above, too deep for the band
    _c(224, WEEKLY, 4.6, 4.7, 0.61),     # 1.6% above: green's rung
    _c(222, WEEKLY, 3.2, 3.3, 0.53),
    _c(220, WEEKLY, 1.20, 1.26, 0.47),   # at/just below: yellow's rung
    _c(215, WEEKLY, 0.55, 0.60, 0.36),   # 2.5% below: red's rung
    _c(205, WEEKLY, 0.10, 0.12, 0.08),   # 7% below: outside every window
    _c(231, WEEKLY, 10.8, 11.0, 0.90),   # 4.8% above: deep ITM, never
]


def test_put_ladder_by_market_light():
    assert cf.pick_strike(LADDER_CHAIN, SPOT, WEEKLY, "green")["strike"] == 224
    assert cf.pick_strike(LADDER_CHAIN, SPOT, WEEKLY, "yellow")["strike"] == 220
    assert cf.pick_strike(LADDER_CHAIN, SPOT, WEEKLY, "red")["strike"] == 215
    # Never more than 3% above the price, whatever the light.
    for light in ("green", "yellow", "red"):
        assert cf.pick_strike(LADDER_CHAIN, SPOT, WEEKLY, light)["strike"] <= SPOT * 1.03
    # A cash cap (roll's extra collateral) lowers the green strike.
    assert cf.pick_strike(LADDER_CHAIN, SPOT, WEEKLY, "green", max_strike=222)["strike"] == 222


def test_recommended_entry_price():
    c = {"strike": 220, "bid": 1.20, "ask": 1.28, "volatility": 18.0, "dte": 2}
    p = cf.entry_price(c, SPOT, 2, "IWM")
    assert p["target"] == 1.24 and p["natural"] == 1.20
    assert p["floor"] == 1.22 and p["floor"] <= p["target"]          # mid − ¼ spread
    assert p["model"] is not None
    nickel = cf.entry_price({"strike": 50, "bid": 3.10, "ask": 3.40, "volatility": 20, "dte": 7}, 50, 7, "SCHA")
    assert nickel["tick"] == 0.05 and nickel["target"] == 3.25
    stale = cf.entry_price({"strike": 220, "bid": 3.0, "ask": 3.2, "volatility": 18.0, "dte": 2}, SPOT, 2, "IWM")
    assert stale["model_warning"] and stale["model_dev_pct"] > 15 and stale["model_blocks"] is False
    assert "in your favour" in stale["model_warning"] and "18%" in stale["model_warning"]
    cheap = cf.entry_price({"strike": 220, "bid": 0.30, "ask": 0.34, "volatility": 18.0, "dte": 2}, SPOT, 2, "IWM")
    assert cheap["model_dev_pct"] < -15 and cheap["model_blocks"] is True and "stale" in cheap["model_warning"]


def test_recommended_roll_price_is_a_credit_with_a_floor():
    old = {"bid": 0.18, "ask": 0.22}
    new = {"bid": 1.40, "ask": 1.48}
    r = cf.roll_price(old, new, "IWM")
    assert r["target"] == 1.24 and r["credit_ok"]                    # 1.44 − 0.20
    assert r["floor"] == 1.18                                         # − ½ of 0.12 combined spread
    assert r["natural"] == 1.18
    thin = cf.roll_price({"bid": 0.9, "ask": 1.0}, {"bid": 0.9, "ask": 1.0}, "IWM")
    assert thin["credit_ok"] is False and thin["floor"] >= 0.0


def test_next_ex_date_estimated_from_history():
    past = ["2025-12-19", "2026-03-20", "2026-06-19", "2026-09-18"]
    assert cf.estimate_next_ex_date(past, TODAY) == "2026-12-18"
    assert cf.estimate_next_ex_date(["2026-09-18"], TODAY) is None


def _ev(action, d, **kw):
    return {"action": action, "date": d, "ticker": "IWM", "id": f"{action}-{d}", **kw}


def test_campaign_premiums_commissions_outcomes_and_adjusted_basis():
    execs = [
        _ev("put_opened", "2026-11-02", strike=220, expiration="2026-11-06", contracts=1,
            premium_total=150.0, commission=0.65, strategy="csp_flywheel"),
        _ev("put_closed", "2026-11-06", strike=220, expiration="2026-11-06", reason="expired_worthless"),
        _ev("put_opened", "2026-11-09", strike=218, expiration="2026-11-13", contracts=1,
            premium_total=120.0, commission=0.65),
        _ev("put_assigned", "2026-11-13", strike=218, expiration="2026-11-13", shares_received=100,
            assignment_date="2026-11-13"),
        _ev("put_opened", "2026-11-16", strike=221, expiration="2026-11-20", contracts=1,
            premium_total=110.0, commission=0.65),
        {"action": "put_opened", "date": "2026-11-16", "ticker": "NVDA", "strike": 120,
         "expiration": "2026-11-20", "contracts": 1, "premium_total": 300.0},   # not a deck fund
        {"action": "put_opened", "date": "2026-11-16", "ticker": "IWM", "strike": 200,
         "expiration": "2026-11-20", "contracts": 1, "premium_total": 50.0,
         "strategy": "csp_dry_powder"},                                          # other strategy
    ]
    camps = cf.campaigns(execs, {"IWM", "SPY"})
    assert [c["status"] for c in camps] == ["assigned", "open"]
    done, cur = camps
    assert [p["outcome"] for p in done["puts"]] == ["expired", "assigned"]
    assert done["premium_total"] == 270.0 and done["commission_total"] == 1.3
    assert done["net_premium"] == 268.7
    assert done["adjusted_cost_basis"] == pytest.approx(218 - 268.7 / 100, abs=1e-4)
    assert cur["open_put"]["strike"] == 221 and cur["basis_if_assigned"] == pytest.approx(221 - 109.35 / 100)
    assert cf.flywheel_stage(camps, "IWM", 1) == "put"
    assert cf.flywheel_stage(camps[:1], "IWM", 1) == "calls"
    assert cf.flywheel_stage([], "IWM", 0) == "cash"


def test_put_extras_validation():
    import executor
    assert executor._put_extras({"strategy": "csp_flywheel", "commission": "0.65"}) == \
        {"strategy": "csp_flywheel", "commission": 0.65}
    assert executor._put_extras({}) == {}
    with pytest.raises(ValueError):
        executor._put_extras({"commission": -1})


def test_suggest_end_to_end_with_a_stubbed_chain(tmp_path, monkeypatch):
    import account_gate
    import config
    import fund_deck
    import index_metrics
    import strategy_mode
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(index_metrics, "live", lambda st, deck=None: {
        "next_block": {"target": "IWM", "stage": "chosen"},
        "funds": {"IWM": {"price": 220.5, "cadence": "weekly"}}})
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 30000.0, "source": "schwab"})
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda st: 1000.0)
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: {"ex_date": "2026-12-18", "days": 16})
    for light, action in (("red", "sell_put"), ("green", "sell_put")):
        monkeypatch.setattr(fund_deck, "current_regime", lambda light=light: light)
        out = cf.suggest({"metadata": {}, "executions": []}, today=TODAY,
                         fetch_chain=lambda t: (SPOT, CHAIN))
        assert out["action"] == action and out["fund"] == "IWM" and out["chosen"]
    monkeypatch.setattr(fund_deck, "current_regime", lambda: "yellow")
    out = cf.suggest({"metadata": {}, "executions": []}, today=TODAY, fetch_chain=lambda t: (SPOT, CHAIN))
    put = out["put"]
    assert put["strike"] == 220 and put["expiration"] == WEEKLY and put["contracts"] == 1
    assert put["cash_required"] == 22000.0 and put["cash_ok"] is True
    assert put["premium_total"] == 123.0 and put["checks"]["warnings"] == []
    # Not enough cash above the reserve for one contract.
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 15000.0, "source": "schwab"})
    assert cf.suggest({"metadata": {}, "executions": []}, today=TODAY,
                      fetch_chain=lambda t: (SPOT, CHAIN))["action"] == "need_cash"
    # A chain outage is a missing suggestion, not an error.
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 30000.0, "source": "schwab"})
    bad = cf.suggest({"metadata": {}, "executions": []}, today=TODAY,
                     fetch_chain=lambda t: (_ for _ in ()).throw(RuntimeError("down")))
    assert bad["put"] is None and "down" in bad["chain_error"]


def test_inbox_cards_sell_a_put_or_log_the_outcome():
    import game
    metrics = {"next_block": {"target": "IWM"}, "blocks_owned_total": 0,
               "funds": {"IWM": {"price": 220.0}}}
    st = {"metadata": {}, "executions": []}
    cards = game._csp_cards(st, metrics, "red", 30000.0, TODAY)
    assert [c["kind"] for c in cards] == ["csp"] and "Sell a put on IWM" in cards[0]["title"]
    assert cards[0]["cta"]["scene"] == "farm"
    assert game._csp_cards(st, metrics, "green", 30000.0, TODAY) == []      # green: buy outright
    assert game._csp_cards(st, metrics, "red", 10000.0, TODAY) == []        # not enough cash
    st["executions"] = [{"action": "put_opened", "date": "2026-11-23", "ticker": "IWM", "id": "p1",
                         "strike": 220, "expiration": "2026-11-27", "contracts": 1,
                         "premium_total": 120.0}]
    out = game._csp_cards(st, metrics, "red", 30000.0, TODAY)
    assert len(out) == 1 and out[0]["urgent"] and "how did it end" in out[0]["title"]


def _df(closes):
    import pandas as pd
    idx = pd.date_range("2026-01-01", periods=len(closes), freq="B")
    return pd.DataFrame({"Open": closes, "High": [c + 1.5 for c in closes],
                         "Low": [c - 1.5 for c in closes], "Close": closes}, index=idx)


def test_recommended_buy_price_by_light():
    import indicators
    closes = [480 + i * 0.25 for i in range(80)]           # steady climb to ~499.75
    df = _df(closes)
    spot = closes[-1]
    sma10, sma20, sma50 = (indicators.sma(df, n) for n in (10, 20, 50))
    atr = indicators.atr(df)
    g = cf.buy_price(df, spot, "green")
    assert g["price"] == pytest.approx(min(spot, sma10), abs=0.01) and g["light"] == "green"
    y = cf.buy_price(df, spot, "yellow")
    assert y["price"] == pytest.approx(min(sma20, spot - 0.5 * atr), abs=0.01)
    r = cf.buy_price(df, spot, "red")
    assert r["price"] == pytest.approx(min(sma50, spot - atr), abs=0.01)
    assert r["price"] < y["price"] <= g["price"] <= spot           # deeper discount as the light worsens
    assert r["discount_pct"] > 0
    assert cf.buy_price(None, 500, "red") is None


def test_buy_price_drives_the_strike():
    chain = [
        _c(222, WEEKLY, 3.20, 3.30, 0.53),     # pays 3.25 -> buys at 218.75
        _c(220, WEEKLY, 1.90, 2.00, 0.47),     # 1.95 -> 218.05
        _c(219, WEEKLY, 1.40, 1.50, 0.42),     # 1.45 -> 217.55
        _c(217, WEEKLY, 0.70, 0.76, 0.33),     # 0.73 -> 216.27 (outside yellow's band)
    ]
    # Target 218.50: the closest effective cost without going over is the 220 (218.05).
    p = cf.pick_strike(chain, SPOT, WEEKLY, "yellow", target=218.50)
    assert p["strike"] == 220 and p["effective_cost"] == pytest.approx(218.05) and p["under_target"]
    # A lower target walks the strike down; outside the band only if the band can't get under it.
    p2 = cf.pick_strike(chain, SPOT, WEEKLY, "yellow", target=217.00)
    assert p2["strike"] == 217 and p2["under_target"] and not p2["in_delta_band"]
    # Nothing gets under the target: the cheapest effective cost within the band, flagged.
    p3 = cf.pick_strike(chain, SPOT, WEEKLY, "yellow", target=210.0)
    assert p3["strike"] == 219 and p3["under_target"] is False and p3["in_delta_band"]
    # No target: the delta ladder alone, as before.
    assert cf.pick_strike(chain, SPOT, WEEKLY, "yellow")["strike"] == 220


ASSIGNED = [
    {"action": "put_opened", "date": "2026-11-23", "ticker": "IWM", "id": "a", "strike": 500,
     "expiration": "2026-11-27", "contracts": 1, "premium_total": 150.0, "commission": 0.65},
    {"action": "put_assigned", "date": "2026-11-27", "ticker": "IWM", "id": "b", "strike": 500,
     "expiration": "2026-11-27", "shares_received": 100, "assignment_date": "2026-11-27"},
]
FIRST = {"IWM": {"strike": 504.0, "light_target": 504.0, "floor": 499.0, "adjusted_basis": 498.51,
                 "floor_binds": False, "expiration": "2026-12-11", "dte": 9, "cadence": "weekly",
                 "premium_per_share": 3.10, "extrinsic_per_share": 3.10, "premium_total": 310.0,
                 "estimate": True, "cost_basis": 500.0, "put_credit": 149.35, "uncovered_blocks": 1,
                 "suggested_calls": 1}}


def test_put_credit_counts_only_assigned_campaigns():
    pc = cf.put_credit(ASSIGNED, "IWM", {"IWM"})
    assert pc["credit"] == 149.35 and pc["shares"] == 100 and pc["last_assigned"] == "2026-11-27"
    assert cf.put_credit(ASSIGNED[:1], "IWM", {"IWM"})["credit"] == 0.0      # still open


def test_first_call_card_after_an_assignment(monkeypatch):
    import game
    import logging_handler as log
    monkeypatch.setattr(log, "derived_executions", lambda st: ASSIGNED)
    cards = game._first_call_cards({"metadata": {}}, {"first_calls": FIRST}, TODAY)
    assert len(cards) == 1 and "IWM put assigned" in cards[0]["title"]
    assert "504 call" in cards[0]["body"] and "$498.51" in cards[0]["body"]
    assert cards[0]["cta"] == {"type": "ticket", "ticker": "IWM", "label": "Open the IWM ticket"}
    # Older than two weeks, or no uncovered block: no card.
    assert game._first_call_cards({}, {"first_calls": FIRST}, date(2026, 12, 20)) == []
    assert game._first_call_cards({}, {"first_calls": {}}, TODAY) == []


def test_empty_plot_carries_its_first_call():
    import game
    field = game.option_field(funds={"IWM": {"blocks_owned": 1}}, legs_by_ticker={"IWM": []},
                              advice={"legs": [], "coverage": [{"ticker": "IWM", "suggested_calls": 1}],
                                      "first_calls": FIRST},
                              harvest_this_week=0, harvest_streak=0)
    plot = field["plots"][0]
    assert plot["status"] == "empty" and plot["first_call"]["strike"] == 504.0


# --- #4: more than one contract (as many as cash secures, no cap; one put, N contracts) ---
def test_size_is_what_cash_secures_with_no_cap():
    assert cf.size(70000, 220) == {"contracts": 3, "fits": 3, "limited_by": "cash"}
    assert cf.size(500000, 220)["contracts"] == 22
    assert cf.size(10000, 220)["contracts"] == 1           # short: shows as need_cash
    assert cf.size(None, 220) == {"contracts": 1, "fits": None, "limited_by": "unknown"}


def test_suggest_sizes_to_all_the_cash(tmp_path, monkeypatch):
    import account_gate
    import config
    import fund_deck
    import index_metrics
    import strategy_mode
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(index_metrics, "live", lambda st, deck=None: {
        "next_block": {"target": "IWM", "stage": "chosen"},
        "funds": {"IWM": {"price": 220.5, "cadence": "weekly"}}})
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda st: 1000.0)
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: {"ex_date": None, "days": None})
    monkeypatch.setattr(fund_deck, "current_regime", lambda: "yellow")
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 90000.0, "source": "schwab"})
    st = {"metadata": {}, "executions": []}
    put = cf.suggest(st, today=TODAY, fetch_chain=lambda t: (SPOT, CHAIN))["put"]
    assert put["contracts"] == 4 and put["sizing"]["fits"] == 4 and put["sizing"]["limited_by"] == "cash"
    assert put["cash_required"] == 88000.0 and put["premium_total"] == 492.0
    # An old saved max is ignored.
    st["metadata"]["csp_flywheel_settings"] = {"max_contracts": 1}
    assert cf.suggest(st, today=TODAY, fetch_chain=lambda t: (SPOT, CHAIN))["put"]["contracts"] == 4


def test_settings_route_is_gone(tmp_path, monkeypatch):
    import app as app_module
    import config
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    c = app_module.app.test_client()
    assert c.post("/api/index/csp/settings", json={"max_contracts": 3}).status_code in (404, 405)


def test_open_put_carries_the_early_assignment_watch(tmp_path, monkeypatch):
    import account_gate
    import config
    import fund_deck
    import index_metrics
    import strategy_mode
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(index_metrics, "live", lambda st, deck=None: {
        "next_block": {"target": "IWM"}, "funds": {"IWM": {"price": 215.0, "cadence": "weekly"}}})
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 30000.0})
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda st: 0.0)
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: {"ex_date": None, "days": None})
    monkeypatch.setattr(cf, "dividend_amount", lambda t: None)
    monkeypatch.setattr(fund_deck, "current_regime", lambda: "green")
    st = {"metadata": {}, "executions": [
        {"id": "p1", "action": "put_opened", "ticker": "IWM", "strike": 220, "expiration": WEEKLY,
         "contracts": 1, "premium_total": 400.0, "strategy": "csp_flywheel", "date": "2026-12-01T15:00:00Z"}]}
    chain = [_c(220, WEEKLY, 5.00, 5.04, 0.95)]
    out = cf.suggest(st, today=TODAY, fetch_chain=lambda t: (215.0, chain))
    assert out["action"] == "wait" and out["early_assignment"]["level"] == "high"


# --- entries after Wednesday skip to next week ------------------------------------------
def test_entry_week_rule():
    import market_calendar as mc
    from datetime import date as d
    want = {d(2026, 11, 30): "2026-12-04", d(2026, 12, 1): "2026-12-04", d(2026, 12, 2): "2026-12-04",
            d(2026, 12, 3): "2026-12-11", d(2026, 12, 4): "2026-12-11",
            d(2026, 12, 5): "2026-12-11", d(2026, 12, 6): "2026-12-11"}
    for day, exp in want.items():
        assert mc.entry_weekly_expiration(day).isoformat() == exp, day
    # Good Friday week (2027-03-26 is Good Friday): Wednesday sells the Thursday weekly.
    assert mc.entry_weekly_expiration(d(2027, 3, 24)).isoformat() == "2027-03-25"
    assert mc.entry_weekly_expiration(d(2027, 3, 25)).isoformat() == "2027-04-02"


def test_new_put_sells_the_entry_week_never_a_daily():
    from datetime import date as d
    exps = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-11", "2026-12-18"]   # dailies + weeklies
    contracts = [{"expiration": e} for e in exps]
    assert cf.choose_expiration(contracts, "weekly", d(2026, 12, 2)) == "2026-12-04"   # Wed
    assert cf.choose_expiration(contracts, "weekly", d(2026, 12, 3)) == "2026-12-11"   # Thu


# --- puts on more than one fund ---------------------------------------------------------
def test_fund_order_next_block_then_ranking_then_rest():
    m = {"next_block": {"target": "IWM"},
         "allocation": {"ranking": [{"ticker": "SPY"}, {"ticker": "IWM"}, {"ticker": "GONE"}]}}
    assert cf.fund_order(m, {"IWM", "SPY", "XLF", "DIA"}) == ["IWM", "SPY", "DIA", "XLF"]


def test_leftover_cash_spreads_puts_across_the_deck(tmp_path, monkeypatch):
    import account_gate
    import config
    import fund_deck
    import index_metrics
    import strategy_mode
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(index_metrics, "live", lambda st, deck=None: {
        "next_block": {"target": "IWM", "stage": "chosen"},
        "allocation": {"ranking": [{"ticker": "SPY"}, {"ticker": "DIA"}, {"ticker": "XLF"}, {"ticker": "XLV"}]},
        "funds": {"IWM": {"price": 220.5, "cadence": "weekly"}, "SPY": {"price": 600.0, "cadence": "weekly"},
                  "DIA": {"price": 100.5, "cadence": "weekly"}, "XLF": {"price": 50.5, "cadence": "weekly"},
                  "XLV": {"price": 50.5, "cadence": "weekly"}}})
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st=None: [{"funds": [
        {"ticker": t} for t in ("IWM", "SPY", "DIA", "XLF", "XLV")]}])
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 50000.0, "source": "schwab"})
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda st: 0.0)
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: {"ex_date": None, "days": None})
    monkeypatch.setattr(fund_deck, "current_regime", lambda: "yellow")
    scale = {"IWM": 1.0, "SPY": 600 / 220, "DIA": 100 / 220, "XLF": 50 / 220, "XLV": 50 / 220}

    def chains(t):
        k = scale[t]
        return SPOT * k, [_c(round(220 * k, 1), WEEKLY, round(1.20 * k, 2), round(1.26 * k, 2), 0.47)]
    fetched = []
    st = {"metadata": {}, "executions": [
        {"id": "p1", "action": "put_opened", "ticker": "DIA", "strike": 100, "expiration": WEEKLY,
         "contracts": 1, "premium_total": 40.0, "strategy": "csp_flywheel", "date": "2026-12-01T15:00:00Z"}]}
    out = cf.suggest(st, today=TODAY, fetch_chain=lambda t: (fetched.append(t), chains(t))[1])
    assert out["action"] == "sell_put" and out["put"]["ticker"] == "IWM" and out["put"]["cash_required"] == 22000.0
    more = out["more"]
    # $40,000 free after DIA's set-aside; IWM takes $22,000. SPY doesn't fit the $18,000
    # left, DIA already has a put: XLF takes 3 contracts ($15,000, no cap); XLV can't fit.
    assert [(p["ticker"], p["contracts"]) for p in more] == [("XLF", 3)]
    assert all(p["cash_ok"] for p in more)
    assert "SPY" not in fetched and "DIA" not in fetched         # no chain read for a fund that can't go
    # Not enough for the next block's put -> no spreading (the cash is saved for it).
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 15000.0, "source": "schwab"})
    out = cf.suggest(st, today=TODAY, fetch_chain=lambda t: chains(t))
    assert out["action"] == "need_cash" and "more" not in out


# --- cash set aside for the puts --------------------------------------------------------
CAMPS = [{"ticker": "IWM", "status": "open", "open_put": {"strike": 220.0, "contracts": 2, "expiration": WEEKLY}},
         {"ticker": "XLF", "status": "assigned", "open_put": None},
         {"ticker": "DIA", "status": "open", "open_put": None}]
WORKING = [{"ticker": "XLF", "strike": 50.0, "contracts": 1, "order_id": "O1"},
           {"ticker": "DIA", "strike": 100.0, "contracts": 1, "order_id": "O2", "canceling": True}]


def test_set_aside_counts_open_puts_and_working_entries():
    a = cf.set_aside(CAMPS, WORKING)
    assert a["total"] == 44000.0 + 5000.0
    assert [(i["ticker"], i["kind"]) for i in a["items"]] == [("IWM", "open"), ("XLF", "working")]


def test_cash_picture_subtracts_the_collateral_once():
    aside = cf.set_aside(CAMPS, WORKING)                               # $49,000
    # Manual cash: the collateral comes off here.
    m = cf.cash_picture(amount=60000.0, source="manual", reserve=2000.0, aside=aside)
    assert (m["total"], m["set_aside"], m["spendable"], m["held_by_broker"]) == (60000.0, 49000.0, 9000.0, False)
    # Schwab already holds it back (cash 60k, available 11k): not subtracted twice.
    s = cf.cash_picture(amount=11000.0, source="schwab", reserve=2000.0, aside=aside,
                        fields={"cashBalance": 60000.0, "cashAvailableForTrading": 11000.0})
    assert (s["total"], s["spendable"], s["held_by_broker"]) == (60000.0, 9000.0, True)
    # Schwab NOT holding it (available == balance): subtract it here.
    n = cf.cash_picture(amount=60000.0, source="schwab", reserve=2000.0, aside=aside,
                        fields={"cashBalance": 60000.0, "cashAvailableForTrading": 60000.0})
    assert n["spendable"] == 9000.0 and not n["held_by_broker"]
    # Short after the set-aside: never negative.
    assert cf.cash_picture(amount=40000.0, source="manual", reserve=0.0, aside=aside)["spendable"] == 0.0
    assert cf.cash_picture(amount=None, source="manual", reserve=0.0, aside=aside)["spendable"] is None


# --- more than one put on the same fund, up to the max contracts --------------------------
def test_open_put_leaves_room_to_add_another_on_the_same_fund(tmp_path, monkeypatch):
    import account_gate
    import config
    import fund_deck
    import index_metrics
    import strategy_mode
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(index_metrics, "live", lambda st, deck=None: {
        "next_block": {"target": "IWM", "stage": "chosen"},
        "funds": {"IWM": {"price": 220.5, "cadence": "weekly"}}})
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 60000.0})
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda st: 0.0)
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: {"ex_date": None, "days": None})
    monkeypatch.setattr(cf, "dividend_amount", lambda t: None)
    monkeypatch.setattr(fund_deck, "current_regime", lambda: "yellow")
    opened = {"id": "p1", "action": "put_opened", "ticker": "IWM", "strike": 218, "expiration": "2026-12-11",
              "contracts": 1, "premium_total": 150.0, "strategy": "csp_flywheel", "date": "2026-12-01T15:00:00Z"}
    st = {"metadata": {}, "executions": [opened]}
    out = cf.suggest(st, today=TODAY, fetch_chain=lambda t: (SPOT, CHAIN))
    # Max 2 (default), 1 open, $38,200 free after its set-aside: one more IWM put.
    assert out["action"] == "sell_put" and out["adding"] is True
    assert out["open_contracts"] == 1 and out["put"]["sizing"]["held"] == 1
    assert out["put"]["contracts"] == 1 and out["put"]["cash_ok"] is True
    assert "early_assignment" in out and out["current_campaign"]["open_put"]["strike"] == 218
    # Both legs open: both are set aside and both count toward the max.
    second = dict(opened, id="p2", strike=220, expiration=WEEKLY, date="2026-12-02T15:00:00Z")
    camps = cf.campaigns([opened, second], {"IWM"})
    assert len(camps) == 1 and [p["strike"] for p in camps[0]["open_puts"]] == [218.0, 220.0]
    assert cf.open_contracts(camps[0]) == 2
    assert cf.set_aside(camps)["total"] == 43800.0
    # No cap: two open and $16,200 still free is not enough for a third — wait.
    st = {"metadata": {}, "executions": [opened, second]}
    out = cf.suggest(st, today=TODAY, fetch_chain=lambda t: (SPOT, CHAIN))
    assert out["action"] == "wait" and out["open_contracts"] == 2
    # With the cash for more, a third (and more) is offered — no max.
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 150000.0})
    out = cf.suggest(st, today=TODAY, fetch_chain=lambda t: (SPOT, CHAIN))
    assert out["action"] == "sell_put" and out["adding"] and out["put"]["contracts"] == 4


def test_leftover_cash_reaches_any_number_of_funds(monkeypatch):
    """No 3-fund limit: every deck fund the leftover cash covers gets a put."""
    import fund_deck
    prices = {"A": 40.0, "B": 20.0, "C": 10.0, "D": 5.0}
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st=None: [{"funds": [{"ticker": t} for t in prices]}])

    def chain(t):
        k = prices[t]
        return k, [_c(k, WEEKLY, round(k * 0.01, 2), round(k * 0.012, 2), 0.45)]
    metrics = {"allocation": {"ranking": [{"ticker": t} for t in prices]},
               "funds": {t: {"price": p, "cadence": "weekly"} for t, p in prices.items()}}
    out = cf.more_puts({"metadata": {}}, metrics, [], [], "yellow", TODAY, 7500.0, fetch_chain=chain)
    assert [(p["ticker"], p["contracts"]) for p in out] == [("A", 1), ("B", 1), ("C", 1), ("D", 1)]


# --- why new money may not show up yet -------------------------------------------------
def test_cash_picture_explains_pending_deposits_and_read_failures():
    aside = cf.set_aside([], [])
    f = {"cashBalance": 10000.0, "cashAvailableForTrading": 10000.0, "pendingDeposits": 5000.0,
         "unsettledCash": 0.0, "account": "…1234"}
    p = cf.cash_picture(amount=10000.0, source="schwab", reserve=0.0, aside=aside, fields=f)
    # The pending $5,000 isn't spendable yet — Schwab hasn't released it — but it's shown.
    assert p["spendable"] == 10000.0 and p["pending_deposits"] == 5000.0
    assert p["unsettled"] is None and p["account"] == "…1234" and p["error"] is None
    m = cf.cash_picture(amount=8000.0, source="manual", reserve=0.0, aside=aside, error="token expired")
    assert m["error"] == "token expired" and m["pending_deposits"] is None


def test_cash_fields_reads_pending_deposits_and_the_account(monkeypatch):
    import schwab_api
    c = schwab_api.SchwabClient("test-conn")
    node = {"securitiesAccount": {"accountNumber": "99991234", "currentBalances": {
        "cashBalance": 15000, "cashAvailableForTrading": 10000, "pendingDeposits": 5000, "unsettledCash": 0}}}
    monkeypatch.setitem(schwab_api._accounts_cache, "test-conn", (0, [node]))
    monkeypatch.setattr(schwab_api, "select_account_node", lambda nodes, n: nodes[0])
    f = c.cash_fields()
    assert f["pendingDeposits"] == 5000.0 and f["cashAvailableForTrading"] == 10000.0
    assert f["account"] == "…1234"


# --- 50 / 200-day moving averages ----------------------------------------------------
def test_ma_levels_uptrend_pullback_levels():
    closes = [80 + i * 0.1 for i in range(260)]               # steady climb: 50-day > 200-day
    lv = cf.ma_levels(_df(closes), closes[-1], cost=95.0)
    assert lv["trend"] == "up" and lv["above_50"] and lv["above_200"]
    assert lv["ma50"] == pytest.approx(sum(closes[-50:]) / 50, abs=0.01)
    assert lv["ma200"] == pytest.approx(sum(closes[-200:]) / 200, abs=0.01)
    assert lv["ma50_pct"] < 0 and lv["ma200_pct"] < lv["ma50_pct"]
    assert "first level" in lv["read"] and "under both averages" in lv["read"]


def test_ma_levels_below_both_says_no_support():
    closes = [120 - i * 0.1 for i in range(260)]              # steady fall
    lv = cf.ma_levels(_df(closes), closes[-1] - 2, cost=105.0)
    assert lv["trend"] == "down" and not lv["above_50"] and not lv["above_200"]
    assert "no average under the price" in lv["read"] and "above both averages" in lv["read"]


def test_ma_levels_short_history_and_none():
    lv = cf.ma_levels(_df([100.0] * 60), 101.0)
    assert lv["ma200"] is None and "Not enough history" not in lv["read"]
    assert cf.ma_levels(None, 100.0) is None and cf.ma_levels(_df([100.0] * 20), 100.0) is None


# --- Each fund's own CFM light (Symbol Genius) ---------------------------------------
def test_fund_light_reads_symbol_genius():
    up = cf.fund_light(_df([80 + i * 0.1 for i in range(260)]))
    down = cf.fund_light(_df([120 - i * 0.1 for i in range(260)]))
    assert up["color"] == "green" and up["greens"] == 4 and len(up["lights"]) == 4
    assert down["color"] == "red" and down["greens"] == 0
    assert {x["key"] for x in up["lights"]} == {"close_vs_ma", "structure", "sar", "momentum"}
    short = cf.fund_light(_df([100.0] * 60))                 # no 200-day yet: never green
    assert short["color"] == "red" and short["insufficient"]
    assert cf.fund_light(None) is None


def test_put_follows_the_worse_of_market_and_fund():
    assert cf.put_light("green", {"color": "red"}) == {"used": "red", "market": "green", "fund": "red", "source": "fund"}
    assert cf.put_light("red", {"color": "green"})["used"] == "red"
    assert cf.put_light("red", {"color": "green"})["source"] == "market"
    assert cf.put_light("yellow", "yellow")["source"] == "market"
    assert cf.put_light("green", None) == {"used": "green", "market": "green", "fund": None, "source": "market"}
    assert cf.put_light(None, {"color": "yellow"})["used"] == "yellow"


def test_a_red_fund_gets_the_low_put_on_a_green_market(monkeypatch):
    import data_handler
    falling = _df([240 - i * 0.08 for i in range(260)])        # ~219 today, below both averages
    monkeypatch.setattr(data_handler, "get_daily", lambda t: falling)
    put, _bp, _err = cf.build_put("IWM", SPOT, LADDER_CHAIN, "weekly", "green", TODAY, 50000.0)
    assert put["put_light"]["used"] == "red" and put["put_light"]["source"] == "fund"
    assert put["fund_light"]["color"] == "red"
    assert put["strike"] < SPOT                                  # never the green ITM rung
    rising = _df([180 + i * 0.15 for i in range(260)])
    monkeypatch.setattr(data_handler, "get_daily", lambda t: rising)
    green, _bp, _err = cf.build_put("IWM", SPOT, LADDER_CHAIN, "weekly", "green", TODAY, 50000.0)
    assert green["put_light"]["used"] == "green" and green["strike"] > put["strike"]


def test_model_fair_value_counts_a_dividend_before_expiry():
    import csp_flywheel as cf
    c = {"strike": 28.0, "bid": 0.55, "ask": 0.65, "volatility": 14.0}
    today = date(2026, 12, 7)
    plain = cf.entry_price(c, 28.0, 8, "SCHD", today=today)
    with_div = cf.entry_price(c, 28.0, 8, "SCHD",
                              {"ex_date": "2026-12-09", "amount": 0.26, "source": "provider"}, today)
    assert plain["model_warning"] and plain["model_dividend"] is None
    assert with_div["model"] > plain["model"] + 0.1
    assert with_div["model_dividend"]["ex_date"] == "2026-12-09"
    after = cf.entry_price(c, 28.0, 8, "SCHD", {"ex_date": "2026-12-20", "amount": 0.26}, today)
    assert after["model_dividend"] is None and after["model"] == plain["model"]   # ex after expiry


# ---------------------------------------------------------------------------
# Red tranche (per-book switch, default off): one-contract steps into a RED fund
# the book already holds, each pulling the adjusted cost down.
# ---------------------------------------------------------------------------
def test_red_tranche_gate():
    from datetime import timedelta
    kw = dict(today=TODAY, max_steps=3, spacing_days=7)
    assert cf.red_tranche_gate(opened=[], effective_cost=47.6, cost_now=49.0, **kw) is None
    assert "wouldn't pull the average down" in cf.red_tranche_gate(opened=[], effective_cost=49.0, cost_now=49.0, **kw)
    assert cf.red_tranche_gate(opened=[], effective_cost=47.6, cost_now=None, **kw) is None
    assert "one red step a week" in cf.red_tranche_gate(opened=[TODAY - timedelta(days=3)],
                                                        effective_cost=47.6, cost_now=49.0, **kw)
    assert cf.red_tranche_gate(opened=[TODAY - timedelta(days=8)], effective_cost=47.6, cost_now=49.0, **kw) is None
    full = [TODAY - timedelta(days=d) for d in (8, 15, 22)]
    assert "3-step limit" in cf.red_tranche_gate(opened=full, effective_cost=47.6, cost_now=49.0, **kw)


def _red_setup(monkeypatch, *, on=True, held=100, cost=49.0, eff=47.6, camps=None, version="v1", new=False):
    import entry_ladder
    import fund_deck
    import index_roll_rules
    import swap_opportunities
    state = {"metadata": {cf.RED_TRANCHE_KEY: on, cf.RED_TRANCHE_NEW_KEY: new}}
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st: [{"funds": [{"ticker": "EEM"}, {"ticker": "SCHD"}]}])
    monkeypatch.setattr(swap_opportunities, "tax_lots",
                        lambda st: {"EEM": [{"qty": held, "price": cost}]} if held else {})
    monkeypatch.setattr(index_roll_rules, "_adjusted_basis", lambda st, t: {"adjusted": cost if held else None})
    monkeypatch.setattr(cf, "entry_light", lambda t, m, fund_light=None: "red" if t == "EEM" else "green")
    monkeypatch.setattr(cf, "_fetch_chain", lambda t: (48.0, []))
    put = {"ticker": "EEM", "strike": 48.5, "premium_per_share": 0.9, "effective_cost": eff,
           "expiration": "2026-12-11", "contracts": 3, "cash_ok": True, "net_premium": 0}
    monkeypatch.setattr(cf, "build_put", lambda *a, **k: (dict(put), {"price": 47.0}, None))
    metrics = {"next_block": {"target": "SCHD"}, "funds": {}}
    return state, metrics, camps or []


def _tranche(state, metrics, camps, free=20000.0, version="v1"):
    return cf.red_tranche_puts(state, metrics, camps, [], "green", TODAY, free, version=version,
                               set_aside=0.0, committed=0.0)


def test_red_tranche_offers_one_contract_on_a_held_red_fund(monkeypatch):
    state, metrics, camps = _red_setup(monkeypatch)
    out = _tranche(state, metrics, camps)
    assert [p["ticker"] for p in out["puts"]] == ["EEM"]
    p = out["puts"][0]
    assert p["contracts"] == 1 and p["cash_required"] == 4850.0 and p["cash_ok"] is True
    assert p["red_tranche"]["step"] == 1 and p["red_tranche"]["cost_after"] < p["red_tranche"]["cost_now"]


def test_red_tranche_off_or_not_held_or_not_lower_offers_nothing(monkeypatch):
    state, metrics, camps = _red_setup(monkeypatch, on=False)
    assert _tranche(state, metrics, camps) == {"puts": [], "waits": []}
    state, metrics, camps = _red_setup(monkeypatch, held=0)               # a fund you don't hold stays blocked
    assert _tranche(state, metrics, camps) == {"puts": [], "waits": []}
    state, metrics, camps = _red_setup(monkeypatch, eff=49.5)             # would not lower the cost
    out = _tranche(state, metrics, camps)
    assert out["puts"] == [] and "wouldn't pull the average down" in out["waits"][0]["why"]


def test_red_tranche_needs_cash_for_one_contract(monkeypatch):
    state, metrics, camps = _red_setup(monkeypatch)
    out = _tranche(state, metrics, camps, free=3000.0)
    assert out["puts"] == [] and "needs $4,850" in out["waits"][0]["why"]


def test_red_tranche_waits_a_week_between_steps(monkeypatch):
    camp = {"ticker": "EEM", "status": "open", "puts": [{"opened": (TODAY).isoformat(), "outcome": "closed",
                                                          "strike": 49.0, "contracts": 1, "premium": 90.0}],
            "open_puts": [], "net_premium": 90.0}
    state, metrics, camps = _red_setup(monkeypatch, camps=[camp])
    out = _tranche(state, metrics, camps)
    assert out["puts"] == [] and "one red step a week" in out["waits"][0]["why"]


def test_red_tranche_can_start_a_new_fund_only_when_that_switch_is_on(monkeypatch):
    state, metrics, camps = _red_setup(monkeypatch, held=0, new=True)
    out = _tranche(state, metrics, camps)
    assert [p["ticker"] for p in out["puts"]] == ["EEM"]
    rt = out["puts"][0]["red_tranche"]
    assert rt["new_fund"] is True and rt["step"] == 1 and out["puts"][0]["contracts"] == 1
    state, metrics, camps = _red_setup(monkeypatch, held=0, new=False)
    assert _tranche(state, metrics, camps) == {"puts": [], "waits": []}
