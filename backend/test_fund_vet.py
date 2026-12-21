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
