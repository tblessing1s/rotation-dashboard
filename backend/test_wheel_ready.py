"""wheel_ready — the Fund Deck's Wheel-ready badge (display only)."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import wheel_ready as wr  # noqa: E402
from test_csp_flywheel import _c  # noqa: E402

THU = date(2026, 12, 3)
EXP = "2026-12-11"          # 8 days out
SPOT = 220.5
GREEN = {"color": "green", "greens": 4}
RED = {"color": "red", "greens": 1}


@pytest.fixture(autouse=True)
def _reported_delta(monkeypatch):
    import indicators
    monkeypatch.setattr(indicators, "put_greeks", lambda *a, **k: (None, None))


def _chain(bid=1.60, ask=1.66, oi=5000):
    return [_c(221, EXP, bid + 1.6, ask + 1.6, 0.56, oi=oi, dte=8),
            _c(220, EXP, bid + 0.9, ask + 0.9, 0.48, oi=oi, dte=8),
            _c(217, EXP, bid, ask, 0.40, oi=oi, dte=8)]


def _assess(**kw):
    args = dict(ticker="IWM", in_deck=True, spot=SPOT, contracts=_chain(), weekly=True, light=GREEN,
                ma200=200.0, cash=100000.0, ex_date=None, iv_rank=None, today=THU)
    args.update(kw)
    return wr.assess(**args)


def test_a_liquid_rising_affordable_fund_is_ready():
    r = _assess()
    st = {c["key"]: c["status"] for c in r["checks"]}
    assert r["verdict"] == "ready" and st["liquid"] == "pass" and st["block"] == "pass"
    assert st["iv"] == "unknown" and r["scored"] == 6 and r["passed"] == 6
    assert r["target_put"]["strike"] == 220                      # green band middle 0.50 -> 0.48
    assert r["authority"] == "none"


def test_hopeless_spread_or_no_weeklies_is_not_for_puts():
    wide = _assess(contracts=_chain(bid=1.00, ask=2.26))         # 220 put 1.90 x 3.16: way over $0.25
    assert wide["verdict"] == "not_for_puts"
    assert "of mid" in next(c for c in wide["checks"] if c["key"] == "liquid")["detail"]
    assert _assess(weekly=False)["verdict"] == "not_for_puts"


def test_a_dime_wide_dollar_put_still_passes():
    # an EFA-style $1 put quoted a dime wide is normal, not a failure
    r = _assess(contracts=[_c(220, EXP, 0.95, 1.05, 0.50, oi=300, dte=8),
                           _c(219, EXP, 0.70, 0.80, 0.42, oi=300, dte=8)])
    liq = next(c for c in r["checks"] if c["key"] == "liquid")
    assert liq["status"] == "pass" and "near the money 600" in liq["detail"]


def test_thin_market_is_a_miss_not_hopeless():
    r = _assess(contracts=_chain(oi=40))                          # 3 strikes × 40 = 120 < 500
    assert r["verdict"] == "almost" and r["misses"] == ["liquid"]
    r = _assess(contracts=_chain(bid=1.60, ask=1.90))            # 220 put 2.50 x 2.80: 11% of mid
    assert r["verdict"] == "almost"


def test_no_live_bid_is_unknown():
    r = _assess(contracts=[_c(220, EXP, 0.0, 2.10, 0.50, dte=8)])
    liq = next(c for c in r["checks"] if c["key"] == "liquid")
    assert liq["status"] == "unknown" and r["verdict"] != "not_for_puts"


def test_a_falling_fund_is_wait():
    assert _assess(light=RED)["verdict"] == "wait"
    assert _assess(ma200=230.0)["verdict"] == "wait"                 # yellow/green but under its 200-day


def test_big_block_is_one_miss_almost():
    r = _assess(cash=50000.0)                                        # $22k = 44% of $50k
    assert r["verdict"] == "almost" and r["misses"] == ["block"]


def test_exdividend_before_expiry_and_iv_band():
    r = _assess(ex_date="2026-12-08", iv_rank=85.0)
    st = {c["key"]: c["status"] for c in r["checks"]}
    assert st["exdiv"] == "warn" and st["iv"] == "warn" and r["verdict"] == "not_ready"
    assert {c["key"]: c["status"] for c in _assess(iv_rank=50.0)["checks"]}["iv"] == "pass"


def test_no_chain_reads_unknown_not_fail():
    r = _assess(contracts=[])
    st = {c["key"]: c["status"] for c in r["checks"]}
    assert st["liquid"] == st["premium"] == "unknown" and r["verdict"] == "not_ready"


def test_for_deck_caches_chains(monkeypatch, tmp_path):
    import config
    import csp_flywheel as cf
    import data_handler
    import fund_deck
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st: [{"funds": [{"ticker": "IWM"}]}])
    monkeypatch.setattr(data_handler, "get_daily", lambda t: None)
    monkeypatch.setattr(cf, "cash_for", lambda st, camps: {"spendable": 80000.0, "set_aside": 20000.0})
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: {})
    wr._cache.clear()
    calls = []

    def fetch(t):
        calls.append(t)
        return SPOT, _chain()
    out = wr.for_deck({"metadata": {}, "executions": []}, today=THU, fetch=fetch, now=1000.0)
    wr.for_deck({"metadata": {}, "executions": []}, today=THU, fetch=fetch, now=1500.0)
    assert calls == ["IWM"] and out["cash"] == 100000.0
    assert out["funds"]["IWM"]["ticker"] == "IWM"
    wr.for_deck({"metadata": {}, "executions": []}, today=THU, fetch=fetch, now=1000.0 + 1801)
    assert calls == ["IWM", "IWM"]


def test_off_hours_spread_and_premium_read_unknown_not_fail():
    import wheel_ready as wr
    # A wide off-hours quote: judged live it's "not for puts"; off-hours it's not judged.
    chain = [{"strike": 49.0, "expiration": "2026-12-31", "bid": 0.10, "ask": 1.40, "delta": -0.30,
              "open_interest": 900}]
    kw = dict(ticker="EEM", in_deck=True, spot=50.0, contracts=chain, weekly=True, light=None, ma200=None,
              cash=None, ex_date=None, iv_rank=None, today=date(2026, 12, 22))
    live = wr.assess(quotes_live=True, **kw)
    off = wr.assess(quotes_live=False, **kw)
    by = {c["key"]: c["status"] for c in off["checks"]}
    assert live["verdict"] == "not_for_puts"
    assert off["verdict"] != "not_for_puts" and by["liquid"] == "unknown" and by["premium"] == "unknown"
