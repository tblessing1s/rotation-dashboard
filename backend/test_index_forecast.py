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


def test_postcards_tell_the_story_in_order():
    cards = fc.forecast({}, BASE)["postcards"]
    keys = [c["key"] for c in cards]
    assert keys[0] == "next_block" and cards[0]["month"] == 11
    assert {"half_nut", "snowball", "freedom", "blocks_10", "double_freedom"} <= set(keys)
    assert [c["month"] for c in cards] == sorted(c["month"] for c in cards)
    assert all(0 < c["month"] <= 360 for c in cards)
    # Already past a milestone today -> no postcard for it.
    started = fc.forecast({"start_blocks": 12}, BASE)["postcards"]
    assert "blocks_10" not in {c["key"] for c in started}


def test_needed_contribution_hits_the_goal_date():
    need = fc.needed_contribution({}, BASE, 96)
    assert need["reachable"] and need["per_paycheck"] == 1000.0      # base plan is free at month 96
    faster = fc.needed_contribution({}, BASE, 60)
    assert faster["per_paycheck"] > 1000
    out = fc.forecast({"contribution_per_paycheck": faster["per_paycheck"]}, BASE)
    assert out["milestones"]["freedom"]["with_reinvest"] <= 60
    assert fc.needed_contribution({"start_blocks": 20}, BASE, 12)["per_paycheck"] == 0.0
    assert fc.needed_contribution({"income_per_block": 0}, BASE, 120)["reachable"] is False
    with pytest.raises(ValueError):
        fc.needed_contribution({}, BASE, 0)


def test_compare_plans_and_clean_plan():
    rows = fc.compare([{"name": "Steady", "inputs": {}},
                       {"name": "Push", "inputs": {"contribution_per_paycheck": 1500}},
                       {"name": "Broken", "inputs": {"tax_rate_pct": 99}}], BASE)
    by = {r["name"]: r for r in rows}
    assert by["Push"]["fastest"] and not by["Steady"]["fastest"]
    assert by["Push"]["freedom_month"] < by["Steady"]["freedom_month"]
    assert "error" in by["Broken"]
    assert fc.clean_plan({"name": " Push ", "inputs": {"contribution_per_paycheck": 1500, "evil": 1}}) == \
        {"name": "Push", "inputs": {"contribution_per_paycheck": 1500}}
    with pytest.raises(ValueError):
        fc.clean_plan({"name": "  "})


def test_plans_and_goal_api(tmp_path, monkeypatch):
    import app as app_module
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(fc, "defaults_from_book", lambda state=None: dict(BASE))
    c = app_module.app.test_client()
    assert c.get("/api/index/forecast/plans").get_json()["plans"] == []
    c.post("/api/index/forecast/plans", json={"name": "Steady", "inputs": {}})
    r = c.post("/api/index/forecast/plans", json={"name": "Push", "inputs": {"contribution_per_paycheck": 1500}})
    body = r.get_json()
    assert [p["name"] for p in body["plans"]] == ["Steady", "Push"]
    assert [x["name"] for x in body["compare"] if x.get("fastest")] == ["Push"]
    # Same name replaces; delete removes; a nameless plan is refused.
    c.post("/api/index/forecast/plans", json={"name": "Push", "inputs": {"contribution_per_paycheck": 2000}})
    plans = c.get("/api/index/forecast/plans").get_json()["plans"]
    assert len(plans) == 2 and plans[-1]["inputs"]["contribution_per_paycheck"] == 2000
    assert c.post("/api/index/forecast/plans", json={"name": ""}).status_code == 400
    assert [p["name"] for p in c.delete("/api/index/forecast/plans?name=Steady").get_json()["plans"]] == ["Push"]
    # Plans are planning only: no execution was logged.
    import logging_handler as log
    assert log.load_state().get("executions", []) == []
    g = c.post("/api/index/forecast/goal", json={"inputs": {}, "by_month": 96}).get_json()
    assert g["per_paycheck"] == 1000.0
    assert c.post("/api/index/forecast/goal", json={"by_month": 0}).status_code == 400


def test_income_split_calls_plus_dividends():
    m = {"conservative_weekly_juice_per_block": 10.0, "monthly_dividend_per_block": 22.5,
         "juice_source": "realized_capped_at_model", "realized_weeks_held": 6,
         "depth": "OTM", "cadence": "weekly", "monthly_per_block": 10.0 * config.WEEKS_PER_MONTH + 22.5}
    sp = fc.income_split(m)
    assert sp["calls_per_block"] == round(10.0 * config.WEEKS_PER_MONTH, 2)
    assert sp["dividends_per_block"] == 22.5
    assert round(sp["calls_per_block"] + sp["dividends_per_block"], 2) == round(m["monthly_per_block"], 2)
    assert sp["calls_source"] == "realized_capped_at_model" and sp["depth"] == "OTM"
    assert fc.income_split({"monthly_dividend_per_block": None})["calls_per_block"] is None


def test_forecast_starts_on_your_pick(tmp_path, monkeypatch):
    import index_allocation
    import index_metrics
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    funds = {"SPY": {"block_cost": 60000.0, "monthly_per_block": 600.0, "cadence": "weekly"},
             "IWM": {"block_cost": 22000.0, "monthly_per_block": 440.0, "cadence": "weekly"}}

    def fake_live(state, deck=None):
        pick = index_allocation.resolve(state).get("chosen_fund")
        return {"funds": funds, "blocks_owned_total": 0, "conservative_monthly_passive": 0,
                "next_block": {"target": pick or "IWM", "shares_to_go": 100}, "freedom": {}}
    monkeypatch.setattr(index_metrics, "live", fake_live)
    import account_gate
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 0, "source": "manual"})
    d = fc.defaults_from_book()
    assert d["chosen_fund"] == "" and d["fund"] == "IWM"
    index_allocation.set_settings({"chosen_fund": "SPY"}, {"SPY", "IWM"})
    d = fc.defaults_from_book()
    assert d["chosen_fund"] == "SPY" and d["fund"] == "SPY" and d["block_cost"] == 60000.0


def test_buying_blocks_with_puts_earns_premium_and_gets_there_no_later():
    plain = fc.forecast({}, BASE)
    puts = fc.forecast({"use_csp": True, "put_weekly_pct": 0.5, "put_assign_pct": 50}, BASE)
    e = puts["csp"]
    assert plain["csp"] is None and e is not None
    assert e["expected_weeks_per_block"] == 2.0
    # Each block bought by a put collected block x 0.5% x 2 weeks = $220 pre-tax
    # (no price growth in BASE, so every block costs $22,000).
    blocks_by_puts = puts["with_reinvest"][-1]["blocks"] - BASE["start_blocks"]
    assert e["put_premium_total"] == pytest.approx(blocks_by_puts * 22000 * 0.005 * 2, rel=1e-6)
    assert e["freedom_with_puts"] <= e["freedom_buying_shares"]
    assert e["freedom_buying_shares"] == plain["milestones"]["freedom"]["with_reinvest"]
    assert e["blocks_end_with_puts"] >= e["blocks_end_buying_shares"]
    # With puts no partial shares are bought on the way: shares move in whole blocks.
    assert all(r["shares"] % 100 == 0 for r in puts["with_reinvest"])
    # A zero rate leaves the put option off.
    assert fc.forecast({"use_csp": True, "put_weekly_pct": 0}, BASE)["csp"] is None
    with pytest.raises(ValueError):
        fc.forecast({"use_csp": True, "put_assign_pct": 1}, BASE)
