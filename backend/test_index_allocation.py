"""Index-accumulation Step 6: the block allocation picker (advisory)."""
import os
import tempfile

import pandas as pd
import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import index_allocation as ia  # noqa: E402
import logging_handler as log  # noqa: E402


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


def _f(t, price, monthly, shares=0):
    cost = price * 100
    return {"ticker": t, "shares": shares, "blocks_owned": shares // 100, "block_cost": cost,
            "shares_to_next_block": 100 - shares % 100,
            "dollars_to_next_block": (100 - shares % 100) * price,
            "monthly_per_block": monthly, "income_per_dollar_month": monthly / cost}


FUNDS = {"SPY": _f("SPY", 600, 1000), "SPYM": _f("SPYM", 75, 130),
         "IWM": _f("IWM", 220, 470), "QQQ": _f("QQQ", 520, 950)}
# per dollar: SPY 1.667%, SPYM 1.733%, IWM 2.136%, QQQ 1.827%


def _decide(funds=FUNDS, **settings):
    return ia.decide(funds, {**ia.DEFAULTS, **settings})


# --- starter stage -------------------------------------------------------------------
def test_unset_starter_suggests_the_cheapest_block():
    nb = _decide()["next_block"]
    assert nb["stage"] == "starter" and nb["target"] == "SPYM" and nb["suggested"] is True
    assert "Pick your own starter" in nb["reason"]


def test_chosen_starter_holds_until_its_blocks_are_done():
    nb = _decide(starter_fund="IWM", starter_blocks=2)["next_block"]
    assert (nb["stage"], nb["target"], nb["suggested"]) == ("starter", "IWM", False)
    funds = {**FUNDS, "IWM": _f("IWM", 220, 470, shares=200)}
    assert _decide(funds, starter_fund="IWM", starter_blocks=2)["next_block"]["stage"] == "rotation"


def test_zero_starter_blocks_skips_the_stage():
    assert _decide(starter_blocks=0)["next_block"]["stage"] == "rotation"


# --- core stage (off by default) ----------------------------------------------------
def test_core_stage_only_when_configured():
    funds = {**FUNDS, "SPYM": _f("SPYM", 75, 130, shares=100)}    # starter done
    assert _decide(funds)["next_block"]["stage"] == "rotation"
    nb = _decide(funds, core_fund="SPY", core_blocks=2)["next_block"]
    assert (nb["stage"], nb["target"]) == ("core", "SPY")


# --- rotation ---------------------------------------------------------------------
def test_cashflow_mode_picks_best_income_per_dollar_with_runner_up():
    funds = {**FUNDS, "SPYM": _f("SPYM", 75, 130, shares=100)}
    out = _decide(funds)
    nb = out["next_block"]
    assert (nb["stage"], nb["target"], nb["runner_up"]["ticker"]) == ("rotation", "IWM", "QQQ")
    assert [r["ticker"] for r in out["ranking"]] == ["IWM", "QQQ", "SPYM", "SPY"]
    assert out == _decide(funds)                                        # deterministic


def test_discount_mode_picks_furthest_below_its_average():
    funds = {**FUNDS, "SPYM": _f("SPYM", 75, 130, shares=100)}
    d = {"SPY": 2.0, "SPYM": -1.0, "IWM": 0.5, "QQQ": 6.5}
    out = ia.decide(funds, {**ia.DEFAULTS, "mode": "DISCOUNT"}, discounts=d)
    assert out["next_block"]["target"] == "QQQ" and out["next_block"]["runner_up"]["ticker"] == "SPY"
    assert out == ia.decide(funds, {**ia.DEFAULTS, "mode": "DISCOUNT"}, discounts=d)


def test_block_in_progress_is_finished_first():
    funds = {**FUNDS, "SPYM": _f("SPYM", 75, 130, shares=100), "SPY": _f("SPY", 600, 1000, shares=30)}
    nb = _decide(funds)["next_block"]
    assert nb["target"] == "SPY" and "in progress (30/100)" in nb["reason"]
    assert nb["dollars_to_go"] == 70 * 600


def test_starter_to_core_to_rotation_transitions():
    s = {"starter_fund": "SPYM", "starter_blocks": 1, "core_fund": "SPY", "core_blocks": 1}
    assert _decide(FUNDS, **s)["next_block"]["stage"] == "starter"
    f1 = {**FUNDS, "SPYM": _f("SPYM", 75, 130, shares=100)}
    assert _decide(f1, **s)["next_block"]["stage"] == "core"
    f2 = {**f1, "SPY": _f("SPY", 600, 1000, shares=100)}
    assert _decide(f2, **s)["next_block"]["stage"] == "rotation"


# --- deals -----------------------------------------------------------------------
def test_deals_list_funds_at_least_10pct_off():
    out = ia.decide(FUNDS, dict(ia.DEFAULTS), deal_pcts={"IWM": 12.4, "SPY": 9.9, "QQQ": None})
    assert out["deals"] == [{"ticker": "IWM", "pct_off": 12.4,
                             "text": "IWM deal: block is 12% off its 30-day average"}]


def test_ma_discount():
    c = pd.Series([100.0] * 49 + [90.0])
    df = pd.DataFrame({"Close": c})
    assert ia.ma_discounts({"X": df}, 50)["X"] == pytest.approx((99.8 - 90) / 99.8 * 100, abs=1e-3)
    assert ia.ma_discounts({"X": df.tail(10)}, 50)["X"] is None


# --- settings ---------------------------------------------------------------------
def test_settings_validate_and_persist(isolated_state):
    assert ia.resolve() == ia.DEFAULTS
    out = ia.set_settings({"starter_fund": "spym", "mode": "discount", "discount_ma": 200},
                          deck_tickers={"SPYM", "IWM"})
    assert (out["starter_fund"], out["mode"], out["discount_ma"]) == ("SPYM", "DISCOUNT", 200)
    assert log.load_state()["metadata"]["index_allocation"]["starter_fund"] == "SPYM"
    for bad in ({"starter_fund": "TSLA"}, {"mode": "YOLO"}, {"discount_ma": 100},
                {"starter_blocks": -1}, {"nope": 1}):
        with pytest.raises(ValueError):
            ia.set_settings(bad, deck_tickers={"SPYM", "IWM"})


def test_allocation_settings_api(isolated_state):
    import app as app_module
    c = app_module.app.test_client()
    r = c.post("/api/index/allocation/settings", json={"values": {"starter_fund": "IWM"}})
    assert r.status_code == 200 and r.get_json()["settings"]["starter_fund"] == "IWM"
    assert c.post("/api/index/allocation/settings",
                  json={"values": {"starter_fund": "NOTONDECK"}}).status_code == 400


def test_never_imported_by_the_decision_path():
    here = os.path.dirname(__file__)
    for mod in ("recommendation_engine.py", "recommendation_runner.py", "executor.py",
                "recommendation_auto_execute.py", "autopilot.py", "alerts.py"):
        with open(os.path.join(here, mod)) as f:
            assert "index_allocation" not in f.read(), mod


# --- your pick ------------------------------------------------------------------------
def test_chosen_fund_overrides_every_stage_until_cleared():
    # Overrides the starter suggestion...
    nb = _decide(chosen_fund="QQQ")["next_block"]
    assert nb["stage"] == "chosen" and nb["target"] == "QQQ" and not nb["suggested"]
    assert "Your pick" in nb["reason"]
    # ...a block in progress elsewhere, and the rotation ranking.
    funds = {**FUNDS, "IWM": _f("IWM", 220, 470, shares=140), "SPY": _f("SPY", 600, 1000, shares=100)}
    assert _decide(funds, chosen_fund="SPY", starter_blocks=0)["next_block"]["target"] == "SPY"
    # Cleared -> automatic again (finishing the IWM block in progress).
    assert _decide(funds, chosen_fund="", starter_blocks=0)["next_block"]["target"] == "IWM"
    # A pick no longer on the deck is ignored, never a crash.
    assert _decide(chosen_fund="VTI")["next_block"]["stage"] == "starter"


def test_chosen_fund_validates_against_the_deck(isolated_state):
    out = ia.set_settings({"chosen_fund": "iwm"}, deck_tickers={"SPYM", "IWM"})
    assert out["chosen_fund"] == "IWM"
    assert ia.set_settings({"chosen_fund": ""}, deck_tickers={"SPYM", "IWM"})["chosen_fund"] == ""
    with pytest.raises(ValueError):
        ia.set_settings({"chosen_fund": "TQQQ"}, deck_tickers={"SPYM", "IWM"})
