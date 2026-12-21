"""Feeding plan + TARGET allocation (Travis, 2026-12-21)."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import feeding_plan  # noqa: E402
import index_allocation as ia  # noqa: E402

FUNDS = {"SPYM": {"ticker": "SPYM", "shares": 200, "price": 70.0, "blocks_owned": 2, "block_cost": 7000.0},
         "EEM": {"ticker": "EEM", "shares": 300, "price": 57.0, "blocks_owned": 3, "block_cost": 5700.0},
         "SCHD": {"ticker": "SCHD", "shares": 0, "price": 27.0, "blocks_owned": 0, "block_cost": 2700.0}}


def test_target_mode_feeds_the_fund_furthest_under_its_target():
    w = ia.weights(FUNDS)
    assert w == {"SPYM": 45.02, "EEM": 54.98, "SCHD": 0.0}
    out = ia.decide(FUNDS, {**ia.DEFAULTS, "starter_blocks": 0, "mode": "TARGET",
                            "targets": {"SPYM": 50, "EEM": 20, "SCHD": 30}})
    assert out["next_block"]["target"] == "SCHD" and "target weight" in out["next_block"]["reason"]
    assert [r["ticker"] for r in out["ranking"]] == ["SCHD", "SPYM", "EEM"]


def test_targets_are_validated():
    assert ia._clean({"targets": {"spym": 60, "eem": "40"}}, {"SPYM", "EEM"})["targets"] == {"SPYM": 60.0, "EEM": 40.0}
    with pytest.raises(ValueError, match="more than 100"):
        ia._clean({"targets": {"SPYM": 70, "EEM": 40}})
    with pytest.raises(ValueError, match="Fund Deck"):
        ia._clean({"targets": {"QQQ": 10}}, {"SPYM"})
    assert ia._clean({"mode": "target"})["mode"] == "TARGET"


def _build(**kw):
    base = dict(funds=FUNDS, settings={"mode": "TARGET", "targets": {"SPYM": 50, "EEM": 20, "SCHD": 30}},
                lights={"SPYM": "green", "EEM": "red", "SCHD": "yellow"},
                entry={"fund": "SCHD", "skipped": [], "all_red": False}, spendable=3000.0,
                field={"counts": {"empty": 3, "ready": 1}}, open_puts=0, puts_this_week=0, inbox=2,
                today=date(2026, 12, 21))
    base.update(kw)
    return feeding_plan.build(**base)


def test_plan_names_the_next_dollar_and_the_weeks_checklist():
    p = _build()
    nd = p["next_dollar"]
    assert nd["fund"] == "SCHD" and nd["contracts"] == 1 and nd["cash_per_contract"] == 2700.0
    assert [f["ticker"] for f in p["funds"]][0] == "SCHD"            # biggest gap first
    ids = {c["id"]: c for c in p["checklist"]}
    assert ids["put"]["state"] == "todo" and ids["first_calls"]["state"] == "todo"
    assert ids["rolls"]["state"] == "todo" and ids["inbox"]["state"] == "todo"
    assert "review" not in ids                                         # not the first week of the month
    assert p["rules"] and p["targets_set"] is True


def test_plan_short_of_cash_and_all_red():
    short = _build(spendable=1000.0)
    assert short["next_dollar"]["short_by"] == 1700.0 and short["checklist"][0]["state"] == "wait"
    red = _build(entry={"fund": None, "skipped": [{"ticker": "SPYM"}], "all_red": True})
    assert red["checklist"][0]["state"] == "skip"
    review = _build(today=date(2026, 1, 5))
    assert any(c["id"] == "review" for c in review["checklist"])


def test_rules_in_force_follow_the_config(monkeypatch):
    import config
    monkeypatch.setattr(config, "INDEX_SKIP_RED_ENTRIES", True)
    topics = [r["topic"] for r in feeding_plan.rules_in_force()]
    assert "Red funds" in topics and "Roll or let go" in topics and "Calls · red" in topics
    monkeypatch.setattr(config, "INDEX_SKIP_RED_ENTRIES", False)
    assert "Red funds" not in [r["topic"] for r in feeding_plan.rules_in_force()]
