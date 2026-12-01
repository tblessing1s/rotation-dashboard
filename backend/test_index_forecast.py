"""The freedom forecast — a pure month-by-month simulator."""
import math
import os
import tempfile

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import index_forecast as fc  # noqa: E402

BASE = {"block_cost": 22000.0, "income_per_block": 440.0, "start_blocks": 0, "start_partial_shares": 0,
        "contribution_per_paycheck": 1000.0, "paychecks_per_month": 2, "bonuses_per_year": 0,
        "typical_bonus": 0.0, "reinvest_pct": 100.0, "tax_rate_pct": 25.0, "price_growth_pct_yr": 0.0,
        "reserve_target_pct": 2.0, "months": 360, "target_monthly": 7444.44,
        "funds": {"IWM": {"block_cost": 22000.0, "income_per_block": 440.0},
                  "SPYM": {"block_cost": 7500.0, "income_per_block": 130.0}}}


def test_first_block_and_reserve_first():
    rows = fc.simulate(fc.clean_inputs({}, BASE))
    # $2,000/month buys 9 shares a month at $220; the first block lands in month 11.
    first = next(r for r in rows if r["blocks"] == 1)
    assert first["month"] == 11
    # Once a block exists, the reserve fills to 2% of it ($440) before more shares.
    later = rows[first["month"] + 1]
    assert later["reserve"] == pytest.approx(440.0, abs=0.01)


def test_contributions_are_never_income():
    rows = fc.simulate(fc.clean_inputs({"months": 24}, BASE))
    assert rows[-1]["contributed"] == 24 * 2000.0
    assert rows[5]["income_received"] == 0.0            # no whole block yet -> no income


def test_compounding_beats_no_reinvest_and_milestones_are_ordered():
    out = fc.forecast({}, BASE)
    a, b = out["with_reinvest"][-1], out["without_reinvest"][-1]
    assert a["blocks"] > b["blocks"] and a["passive"] > b["passive"]
    ms = out["milestones"]
    assert ms["half_nut"]["with_reinvest"] < ms["quit_safe"]["with_reinvest"]
    assert ms["freedom"]["with_reinvest"] <= ms["freedom"]["without_reinvest"]
    # Contributions are identical in both runs; only reinvested income differs.
    assert out["with_reinvest"][-1]["contributed"] == out["without_reinvest"][-1]["contributed"]


def test_what_if_i_had_n_lots():
    out = fc.forecast({"start_blocks": 10}, BASE)
    assert out["with_reinvest"][0]["blocks"] == 10
    assert out["with_reinvest"][0]["passive"] == 4400.0
    sooner = out["milestones"]["freedom"]["with_reinvest"]
    assert sooner < fc.forecast({}, BASE)["milestones"]["freedom"]["with_reinvest"]


def test_taxes_slow_the_compounding():
    taxed = fc.forecast({"tax_rate_pct": 30}, BASE)["milestones"]["freedom"]["with_reinvest"]
    untaxed = fc.forecast({"tax_rate_pct": 0}, BASE)["milestones"]["freedom"]["with_reinvest"]
    assert untaxed < taxed


def test_bonuses_and_price_growth():
    base_free = fc.forecast({}, BASE)["milestones"]["freedom"]["with_reinvest"]
    assert fc.forecast({"bonuses_per_year": 2, "typical_bonus": 6000}, BASE)["milestones"]["freedom"]["with_reinvest"] < base_free
    grown = fc.forecast({"price_growth_pct_yr": 7, "months": 120}, BASE)
    assert grown["with_reinvest"][-1]["block_cost"] == pytest.approx(22000 * 1.07 ** 10, rel=1e-6)
    assert fc._bonus_months(2) == {6, 12} and fc._bonus_months(1) == {12} and fc._bonus_months(4) == {3, 6, 9, 12}


def test_switching_fund_uses_its_numbers_and_inputs_validate():
    out = fc.forecast({"fund": "SPYM"}, BASE)
    assert out["inputs"]["block_cost"] == 7500.0 and out["inputs"]["income_per_block"] == 130.0
    for bad in ({"reinvest_pct": 150}, {"tax_rate_pct": -1}, {"months": 5}, {"start_blocks": "x"}):
        with pytest.raises(ValueError):
            fc.forecast(bad, BASE)
    with pytest.raises(ValueError):
        fc.forecast({}, {**BASE, "block_cost": None})


def test_years_table():
    out = fc.forecast({"months": 60}, BASE)
    assert [y["year"] for y in out["years"]] == [0, 1, 2, 3, 4, 5]
    assert out["years"][5]["blocks"] >= out["years"][5]["blocks_no_reinvest"]


def test_forecast_api(tmp_path, monkeypatch):
    import app as app_module
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(fc, "defaults_from_book", lambda state=None: dict(BASE))
    c = app_module.app.test_client()
    r = c.get("/api/index/forecast")
    assert r.status_code == 200 and r.get_json()["milestones"]["freedom"]["with_reinvest"]
    r = c.post("/api/index/forecast", json={"inputs": {"start_blocks": 5}})
    assert r.status_code == 200 and r.get_json()["with_reinvest"][0]["blocks"] == 5
    assert c.post("/api/index/forecast", json={"inputs": {"reinvest_pct": 500}}).status_code == 400


def test_compounding_speed_block_time_shrinks_and_snowball():
    out = fc.forecast({}, BASE)
    sp = out["speed"]
    by = {y["year"]: y for y in out["years"]}
    # Without reinvesting a block takes the same ~11 months every year.
    assert by[1]["months_per_block_no_reinvest"] == pytest.approx(by[20]["months_per_block_no_reinvest"], abs=0.5)
    # Reinvesting, each block comes faster and faster.
    mpb = [by[y]["months_per_block"] for y in (1, 5, 10, 20)]
    assert mpb == sorted(mpb, reverse=True) and mpb[0] > 4 * mpb[2]
    assert sp["marks"][0]["year"] == 1 and sp["marks"][0]["times_faster"] == 1.0
    assert sp["marks"][-1]["times_faster"] > 10
    # The money that bought shares: paychecks stay flat, income grows past them.
    assert by[1]["from_paychecks"] == by[10]["from_paychecks"] == 24000.0
    assert by[10]["from_income"] > by[10]["from_paychecks"] > by[1]["from_income"]
    # Snowball: the first month the reinvested income alone matches a month of pay.
    m = sp["snowball_month"]
    assert out["with_reinvest"][m]["reinvested_month"] >= 2000 > out["with_reinvest"][m - 1]["reinvested_month"]
    # Nothing to compare against with no contributions; none without reinvesting.
    assert fc.forecast({"contribution_per_paycheck": 0, "start_blocks": 3}, BASE)["speed"]["snowball_month"] is None
    assert fc.forecast({"reinvest_pct": 0}, BASE)["speed"]["snowball_month"] is None
