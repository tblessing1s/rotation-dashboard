"""fund_vet — does a fund suit the wheel? (advice only, pure core)."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import fund_vet as fv  # noqa: E402


def _wheel(liquid="pass", verdict="ready"):
    return {"verdict": verdict, "target_put": {"strike": 50.0, "expiration": "2026-12-31", "abs_delta": 0.3},
            "checks": [{"key": "liquid", "status": liquid, "detail": "spread ok"},
                       {"key": "premium", "status": "pass", "detail": "0.4%/week"}]}


def test_volatility_bands():
    assert fv.rate_volatility(12.0)["rating"] == "low"
    assert fv.rate_volatility(22.0)["rating"] == "moderate"
    assert fv.rate_volatility(35.0)["rating"] == "elevated"
    assert fv.rate_volatility(60.0)["rating"] == "high"
    assert fv.rate_volatility(None, 20.0)["basis"] == "realized"
    assert fv.rate_volatility(None, None)["rating"] is None
    assert fv.rate_volatility(30.0, 20.0)["premium_vs_realized"].startswith("rich")


def test_good_fit_needs_weeklies_liquidity_and_workable_volatility():
    r = fv.assess(ticker="EEM", weekly=True, wheel=_wheel(), iv=22.0, realized=18.0, iv_rank=45)
    assert r["verdict"] == "good_fit" and r["authority"] == "none"
    assert r["volatility"]["iv_rank"] == 45


def test_no_weeklies_is_a_poor_fit():
    r = fv.assess(ticker="XYZ", weekly=False, wheel=_wheel(liquid="fail", verdict="not_for_puts"),
                  iv=22.0, realized=18.0, iv_rank=None)
    assert r["verdict"] == "poor_fit" and "no weekly options" in r["text"]
    assert r["weeklies"]["status"] == "fail"


def test_unknown_weeklies_warns_and_wide_spread_is_poor():
    r = fv.assess(ticker="EEM", weekly=None, wheel=_wheel(), iv=22.0, realized=18.0, iv_rank=None)
    assert r["verdict"] == "check" and r["weeklies"]["status"] == "warn" and "weeklies unconfirmed" in r["text"]
    r = fv.assess(ticker="EEM", weekly=True, wheel=_wheel(liquid="fail", verdict="not_for_puts"),
                  iv=22.0, realized=18.0, iv_rank=None)
    assert r["verdict"] == "poor_fit" and "spread" in r["text"]


def test_thin_or_extreme_volatility_or_liquidity_is_a_check():
    low = fv.assess(ticker="SCHD", weekly=True, wheel=_wheel(), iv=11.0, realized=10.0, iv_rank=None)
    assert low["verdict"] == "check" and "volatility is low" in low["text"]
    thin = fv.assess(ticker="EEM", weekly=True, wheel=_wheel(liquid="fail", verdict="not_ready"),
                     iv=22.0, realized=18.0, iv_rank=None)
    assert thin["verdict"] == "check" and "options look thin" in thin["text"]


def test_vet_rejects_a_bad_ticker():
    import pytest
    with pytest.raises(ValueError):
        fv.vet("not a ticker!")


def test_after_hours_the_spread_is_not_judged():
    wheel = _wheel(liquid="unknown", verdict="not_ready")
    r = fv.assess(ticker="EEM", weekly=True, wheel=wheel, iv=22.0, realized=18.0, iv_rank=None, quotes_live=False)
    assert r["verdict"] == "check" and r["quotes_live"] is False
    assert "9:45 ET to the close" in r["text"]


def test_market_calendar_quotes_reliable():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import market_calendar as mc
    et = ZoneInfo("America/New_York")
    assert mc.quotes_reliable(datetime(2026, 12, 21, 10, 30, tzinfo=et))          # Monday mid-morning
    assert not mc.quotes_reliable(datetime(2026, 12, 21, 9, 35, tzinfo=et))       # just after the open: still wide
    assert not mc.quotes_reliable(datetime(2026, 12, 21, 16, 5, tzinfo=et))       # after the close
    assert not mc.quotes_reliable(datetime(2026, 12, 20, 11, 0, tzinfo=et))       # Sunday
    assert not mc.quotes_reliable(datetime(2026, 12, 25, 11, 0, tzinfo=et))       # Christmas
    assert mc.quotes_reliable(datetime(2026, 12, 24, 12, 30, tzinfo=et))          # early-close day, before 1:00
    assert not mc.quotes_reliable(datetime(2026, 12, 24, 13, 30, tzinfo=et))
