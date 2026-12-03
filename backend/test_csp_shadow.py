"""csp_shadow — the 80% roll point and the put ladder replayed over history (no authority)."""
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(__file__))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

import csp_shadow as sh  # noqa: E402


def _frame(n=260, start=200.0, drift=0.0004, vol=0.012, seed=7):
    rng = np.random.default_rng(seed)
    px = start * np.exp(np.cumsum(drift + vol * rng.standard_normal(n)))
    days = pd.bdate_range("2025-12-01", periods=n)
    return pd.DataFrame({"Open": px, "High": px * 1.005, "Low": px * 0.995, "Close": px,
                         "Volume": 1_000_000}, index=days)


def _flat_series(n=120, price=100.0, light="yellow", vol=0.20):
    d0 = date(2026, 1, 5)                             # a Monday
    dates, k = [], 0
    while len(dates) < n:
        d = d0 + timedelta(days=k)
        if d.weekday() < 5:
            dates.append(d)
        k += 1
    return dates, [price] * n, [light] * n, [vol] * n


def test_pick_strike_by_delta_never_deep_itm():
    k45 = sh.pick(100.0, 7 / 365, 0.20, 0.45)
    k30 = sh.pick(100.0, 7 / 365, 0.20, 0.30)
    k60 = sh.pick(100.0, 7 / 365, 0.20, 0.60)
    assert k30 < k45 <= 100 < k60 <= 103
    assert sh.pick(100.0, 7 / 365, 0.20, 0.99) == 103      # capped at 3% in the money


def test_flat_market_rolls_at_the_threshold_and_never_assigns_otm():
    dates, closes, lights, vols = _flat_series()
    hold = sh.replay(dates, closes, lights, vols, None, {"green": .3, "yellow": .3, "red": .3})
    assert hold["rolls"] == 0 and hold["assigned"] == 0 and hold["expired"] > 0
    assert hold["net_premium"] > 0 and hold["edge"] == hold["net_premium"]
    early = sh.replay(dates, closes, lights, vols, 50, {"green": .3, "yellow": .3, "red": .3})
    assert early["rolls"] > 0 and early["trades"] > hold["trades"]


def test_falling_market_assigns_and_counts_the_strike_against_the_price():
    dates, _, lights, vols = _flat_series()
    closes = [100.0 * (0.997 ** i) for i in range(len(dates))]
    r = sh.replay(dates, closes, lights, vols, 80, sh.LADDERS["ladder"])
    assert r["assigned"] > 0
    assert r["edge"] < r["net_premium"]                    # strikes above that day's price cost


def test_check_reports_variants_and_verdict_without_authority():
    out = sh.check("IWM", df_fund=_frame(), df_spy=_frame(seed=3), today=date(2026, 12, 2),
                   campaigns=[{"puts": [{"outcome": "closed", "premium": 300.0, "debit": 60.0},
                                        {"outcome": "expired", "premium": 250.0, "debit": 0.0},
                                        {"outcome": "open", "premium": 200.0, "debit": 0.0}]}])
    assert out["authority"] == "none" and out["shadow"] is True
    assert [r["threshold"] for r in out["thresholds"]] == [50, 65, 80, 90, None]
    assert sum(r["live"] for r in out["thresholds"]) == 1 and sum(l["live"] for l in out["ladders"]) == 1
    assert out["period"]["weeks"] > 30 and out["verdict"]["note"]
    assert "threshold" in out["verdict"] and "ladder" in out["verdict"]
    assert out["real"] == {"puts": 3, "rolled_or_closed": 1, "expired": 1, "assigned": 0, "open": 1,
                           "avg_captured_on_close_pct": 80.0}
    short = sh.check("IWM", df_fund=_frame(n=40), df_spy=_frame(n=40), today=date(2026, 12, 2))
    assert "error" in short


def test_live_rules_are_untouched_by_the_shadow():
    import csp_autoroll
    import csp_flywheel
    assert csp_autoroll.CAPTURE_PCT == sh.LIVE_THRESHOLD == 80
    for light in ("green", "yellow", "red"):
        assert csp_flywheel.LADDER[light]["target"] == pytest.approx(sh.LADDERS["ladder"][light])


def test_real_prices_recover_the_iv_ratio_the_market_paid():
    dates, closes, lights, vols = _flat_series(price=100.0, vol=0.23)       # model vol = 0.20 realized × 1.15
    puts = []
    for i, d in enumerate(dates[70:100:7]):
        exp = d + timedelta(days=7)
        # The market paid at 1.40 × realized (0.28), not the model's 1.15.
        paid = sh._bs(100.0, 99.0, 7 / 365, 0.20 * 1.40)
        puts.append({"opened": d.isoformat(), "strike": 99.0, "expiration": exp.isoformat(), "contracts": 2,
                     "premium": round(paid * 200, 2), "outcome": "closed"})
    camps = [{"ticker": "IWM", "puts": puts}, {"ticker": "SPY", "puts": puts[:1]}]
    rp = sh.real_prices(camps, "IWM", dates, closes, vols)
    assert rp["n"] == 5 and rp["enough"]
    assert rp["iv_vs_realized"] == pytest.approx(1.40, abs=0.02)
    assert rp["model_vs_real_pct"] < 0                    # the model under-priced what was really paid
    assert all(f["diff"] > 0 for f in rp["fills"])
    assert sh.real_prices(camps[:1], "QQQ", dates, closes, vols) == {"fills": [], "n": 0, "enough": False}
    assert sh.implied_vol(0.0, 100, 99, 7 / 365) is None


def test_check_runs_a_calibrated_replay_on_enough_real_fills():
    sh._cache.clear()
    df = _frame()
    dates = [x.date() for x in df.index]
    closes = list(df["Close"])
    puts = [{"opened": dates[i].isoformat(), "strike": round(closes[i] - 1), "contracts": 1,
             "expiration": (dates[i] + timedelta(days=7)).isoformat(),
             "premium": round(sh._bs(closes[i], round(closes[i] - 1), 7 / 365, 0.25) * 100, 2), "outcome": "expired"}
            for i in (150, 160, 170, 180)]
    camps = [{"ticker": "IWM", "status": "open", "puts": puts}]
    out = sh.check("IWM", df_fund=df, df_spy=_frame(seed=3), today=date(2026, 12, 2), campaigns=camps)
    assert out["real_prices"]["n"] == 4 and out["real_prices"]["enough"]
    cal = out["calibrated"]
    assert cal["iv_vs_realized"] == out["real_prices"]["iv_vs_realized"]
    assert {r["id"] for r in cal["thresholds"]} == {r["id"] for r in out["thresholds"]}
    assert "verdict" in cal and out["authority"] == "none"
    few = sh.check("IWM", df_fund=df, df_spy=_frame(seed=3), today=date(2026, 12, 2), campaigns=[
        {"ticker": "IWM", "puts": puts[:2]}])
    assert few["real_prices"]["n"] == 2 and "calibrated" not in few
