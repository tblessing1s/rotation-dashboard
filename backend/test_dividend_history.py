"""dividend_history — a fund's average dividend from its real payout history."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

import alpha_vantage  # noqa: E402
import config  # noqa: E402
import dividend_history as dh  # noqa: E402
import fund_deck  # noqa: E402
import index_metrics  # noqa: E402

TODAY = date(2026, 12, 2)


def _q(year, amounts, months=(3, 6, 9, 12)):
    return [{"ex_date": f"{year}-{m:02d}-20", "amount": a} for m, a in zip(months, amounts)]


# SPY-like quarterly payer: 2023 6.40, 2024 7.00, 2025 7.60, 2026 so far (3 paid).
EVENTS = _q(2022, [1.5] * 4) + _q(2023, [1.6] * 4) + _q(2024, [1.75] * 4) + _q(2025, [1.9] * 4) \
    + _q(2026, [1.8, 1.85, 1.95], months=(3, 6, 9))


def test_average_of_last_three_full_years_ignores_the_year_in_progress():
    s = dh.summarize(EVENTS, TODAY)
    assert s["years_used"] == [2023, 2024, 2025]
    assert s["avg_annual_per_share"] == pytest.approx((6.4 + 7.0 + 7.6) / 3, abs=1e-4)
    # TTM: Dec 2025 + the three 2026 payments.
    assert s["ttm_per_share"] == pytest.approx(1.9 + 1.8 + 1.85 + 1.95, abs=1e-4)
    assert s["payments_per_year"] == 4
    assert set(s["by_year"]) == {"2023", "2024", "2025", "2026"}


def test_short_history_and_nothing():
    s = dh.summarize(_q(2025, [0.5] * 4) + _q(2026, [0.5], months=(3,)), TODAY)
    assert s["years_used"] == [2025] and s["avg_annual_per_share"] == 2.0
    only_this_year = dh.summarize(_q(2026, [0.5], months=(3,)), TODAY)
    assert only_this_year["avg_annual_per_share"] is None and only_this_year["ttm_per_share"] == 0.5
    assert dh.summarize([], TODAY) is None
    assert dh.summarize([{"ex_date": "2027-01-01", "amount": 1}], TODAY) is None   # future rows ignored


def test_refresh_caches_for_a_week_and_reads_are_cache_only(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(alpha_vantage, "configured", lambda: True)
    monkeypatch.setattr(alpha_vantage, "dividends", lambda t: calls.append(t) or EVENTS)
    assert dh.cached_summary("SPY") is None                 # nothing cached, no fetch
    assert dh.refresh("spy")["avg_annual_per_share"] and calls == ["SPY"]
    dh.refresh("SPY")                                       # fresh: no second call
    assert calls == ["SPY"] and dh.is_fresh("SPY")
    dh.refresh("SPY", force=True)
    assert calls == ["SPY", "SPY"]
    # A provider failure keeps the last good history.
    monkeypatch.setattr(alpha_vantage, "dividends", lambda t: (_ for _ in ()).throw(RuntimeError("down")))
    assert dh.refresh("SPY", force=True)["avg_annual_per_share"]


def test_deed_prefers_the_history_average_over_the_quoted_yield():
    idx = pd.date_range("2025-01-01", periods=260, freq="B")
    df = pd.DataFrame({"Open": 500.0, "High": 505.0, "Low": 495.0, "Close": np.full(260, 500.0)}, index=idx)
    hist = dh.summarize(EVENTS, TODAY)
    d = fund_deck.build_deed("SPY", df, 1.0, shares_owned=0, settings=fund_deck.resolve({}),
                             weeklies=True, weeklies_known=True, div_history=hist)
    assert d["dividend_source"] == "avg_history"
    assert d["dividend_per_block_month"] == pytest.approx(7.0 * 100 / 12, abs=0.01)
    assert d["dividend_avg_yield_pct"] == pytest.approx(7.0 / 500 * 100, abs=0.01)
    quoted = fund_deck.build_deed("SPY", df, 1.2, shares_owned=0, settings=fund_deck.resolve({}),
                                  weeklies=True, weeklies_known=True)
    assert quoted["dividend_source"] == "quoted_yield" and quoted["dividend_per_block_month"] == 50.0
    # The metrics carry the basis through; your own booked year still wins first.
    div, basis = index_metrics.dividend_month_per_block([], d, TODAY)
    assert basis == "avg_history" and div == pytest.approx(58.33, abs=0.01)
