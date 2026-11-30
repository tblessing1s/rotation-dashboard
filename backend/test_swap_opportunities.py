"""Swap opportunities — the Fund Deck's read-only "you could move this block" line."""
import os
import tempfile
from datetime import date

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import swap_opportunities as so  # noqa: E402

TODAY = date(2026, 11, 30)
SETTINGS = {"lt_tax_rate_pct": 15.0, "swap_breakeven_months": 12}


def _deed(ticker, price, calls_mo, div_mo=10.0, weeklies=True):
    cad = "weekly" if weeklies else "monthly"
    return {"ticker": ticker, "data_ok": True, "price": price, "weeklies": weeklies,
            "dividend_per_block_month": div_mo,
            "rent": {"yellow": {cad: {"calls_per_block_month": calls_mo}}}}


def _fund(deed, group, role):
    return {"deed": deed, "group": group, "role": role}


SPYM = _fund(_deed("SPYM", 75.0, 60.0, 7.5, weeklies=False), "sp500", "clone")
SPY = _fund(_deed("SPY", 600.0, 900.0, 60.0), "sp500", "core")
IWM = _fund(_deed("IWM", 220.0, 600.0, 22.0), "r2k", "core")


def _eval(src, tgt, lots, held=None, target_held=0, strikes=(), last_buy=None, itm=()):
    held = held if held is not None else sum(l["qty"] for l in lots)
    return so.evaluate(src, tgt, lots=lots, held=held, target_held=target_held,
                       call_strikes=list(strikes), settings=SETTINGS, depth="yellow",
                       today=TODAY, last_source_buy=last_buy, itm_dates=list(itm))


# --- lot classification ------------------------------------------------------
def test_lot_classification():
    assert so.classify_lot({"date": "2025-11-01", "price": 60.0}, 75.0, TODAY) == "long_term"
    assert so.classify_lot({"date": "2026-06-01", "price": 80.0}, 75.0, TODAY) == "loss"
    assert so.classify_lot({"date": "2026-06-01", "price": 60.0}, 75.0, TODAY) is None
    assert so.classify_lot({"date": "2025-01-01", "price": None}, 75.0, TODAY) is None
    # Exactly a year is NOT long-term (must be held MORE than one year).
    assert so.classify_lot({"date": "2025-11-30", "price": 60.0}, 75.0, TODAY) is None


def test_tax_lots_fifo_and_assignments():
    state = {"executions": [
        {"action": "buy_shares", "ticker": "SPYM", "qty": 300, "price_per_share": 60, "date": "2025-01-02"},
        {"action": "buy_shares", "ticker": "SPYM", "qty": 200, "price_per_share": 70, "date": "2026-03-02"},
        {"action": "sell_shares", "ticker": "SPYM", "qty": 100, "date": "2026-04-01"},
        {"action": "put_assigned", "ticker": "IWM", "shares_received": 100,
         "cost_basis_per_share": 210, "assignment_date": "2026-02-01", "date": "2026-02-02"},
    ]}
    lots = so.tax_lots(state)
    assert lots["SPYM"] == [{"date": "2025-01-02", "qty": 200, "price": 60.0},
                            {"date": "2026-03-02", "qty": 200, "price": 70.0}]
    assert lots["IWM"] == [{"date": "2026-02-01", "qty": 100, "price": 210.0}]


# --- the rules ------------------------------------------------------------------
def test_long_term_shares_fund_a_full_lot_and_pay_back():
    # 400 SPYM held > 1 year at $60; today $75 -> ~294 SPYM buys 100 IWM.
    lots = [{"date": "2025-01-02", "qty": 400, "price": 60.0}]
    r = _eval(SPYM, IWM, lots)
    assert r["ok"] is True, r.get("why")
    assert r["buy_qty"] == 100
    # $22,011 needed incl. costs / ($75 less costs) = 293.6 -> 294 whole shares; no
    # calls are open, so they need not go in whole blocks.
    assert r["sell_qty"] == 294
    assert r["sell_lots"][0]["kind"] == "long_term"
    assert r["tax_estimate"] == pytest.approx(294 * 15 * 0.15, abs=0.01)
    assert r["blocks_change"] == {"SPYM": -3, "IWM": 1}
    # lost: 3 SPYM blocks (400 -> 106 shares) + 294 shares of dividends; gained: 1 IWM block.
    assert r["income_lost_month"] == pytest.approx(3 * 60 + 294 * 0.075, abs=0.01)
    assert r["income_gained_month"] == pytest.approx(600 + 100 * 0.22, abs=0.01)
    assert r["breakeven_months"] == pytest.approx(r["one_time_cost"] / r["income_change_month"], abs=0.1)


def test_short_term_gains_are_never_sold():
    lots = [{"date": "2026-06-01", "qty": 400, "price": 60.0}]
    r = _eval(SPYM, IWM, lots)
    assert r["ok"] is False and "over a year or at a loss" in r["why"]


def test_not_enough_tax_light_shares_for_a_full_lot():
    lots = [{"date": "2025-01-02", "qty": 100, "price": 60.0},
            {"date": "2026-06-01", "qty": 300, "price": 60.0}]      # short-term gain
    r = _eval(SPYM, IWM, lots)
    assert r["ok"] is False and "can't fund a full IWM lot" in r["why"]


def test_partial_target_holding_only_needs_the_rest_of_the_block():
    lots = [{"date": "2025-01-02", "qty": 400, "price": 60.0}]
    r = _eval(SPYM, IWM, lots, target_held=60)
    assert r["buy_qty"] == 40 and r["blocks_change"]["IWM"] == 1


def test_loss_shares_to_a_same_index_fund_are_wash_blocked():
    lots = [{"date": "2026-06-01", "qty": 900, "price": 80.0}]       # loss, short-term
    r = _eval(SPYM, SPY, lots)
    assert r["ok"] is False and "same index" in r["why"]


def test_loss_shares_blocked_by_a_recent_buy_and_names_the_safe_date():
    lots = [{"date": "2026-06-01", "qty": 400, "price": 80.0}]
    r = _eval(SPYM, IWM, lots, last_buy=date(2026, 11, 20))
    assert r["ok"] is False and "2026-12-21" in r["why"]


def test_loss_shares_to_a_different_index_qualify_with_no_tax():
    lots = [{"date": "2026-06-01", "qty": 400, "price": 80.0}]
    r = _eval(SPYM, IWM, lots, last_buy=date(2026, 6, 1))
    assert r["ok"] is True, r.get("why")
    assert r["tax_estimate"] == 0 and r["loss_realized"] > 0 and r["used_loss_shares"]


def test_wash_blocked_loss_shares_fall_back_to_long_term_shares():
    lots = [{"date": "2025-01-02", "qty": 400, "price": 60.0},
            {"date": "2026-11-25", "qty": 300, "price": 80.0}]      # recent loss lot
    r = _eval(SPYM, IWM, lots, last_buy=date(2026, 11, 25))
    assert r["ok"] is True, r.get("why")
    assert {l["kind"] for l in r["sell_lots"]} == {"long_term"}
    assert r["wash_note"]


def test_covered_shares_go_in_whole_blocks_at_the_strike():
    # 300 shares, 3 calls at $70 (ITM; spot 75): every sold share is covered, so
    # SPYM goes in whole blocks and each nets the strike.
    lots = [{"date": "2025-01-02", "qty": 400, "price": 60.0}]
    r = _eval(SPYM, IWM, lots, held=400, strikes=[70.0, 70.0, 70.0, 70.0])
    assert r["ok"] is True, r.get("why")
    assert r["sell_qty"] % 100 == 0 and r["calls_to_close"] == r["sell_qty"] // 100
    assert r["proceeds"] == pytest.approx(r["sell_qty"] * 70.0)


def test_worse_cash_flow_is_not_shown():
    poor = _fund(_deed("SCHD", 27.0, 5.0, 25.0, weeklies=False), "dividend", "dividend")
    r = _eval(IWM, poor, [{"date": "2025-01-02", "qty": 100, "price": 150.0}])
    assert r["ok"] is False and "would not earn more" in r["why"]


def test_slow_payback_is_not_shown():
    big_tax = _fund(_deed("SPYM", 75.0, 60.0, 7.5, weeklies=False), "sp500", "clone")
    lots = [{"date": "2020-01-02", "qty": 400, "price": 5.0}]        # huge LT gain
    small_gain = _fund(_deed("IWM", 220.0, 250.0, 22.0), "r2k", "core")
    r = _eval(big_tax, small_gain, lots)
    assert r["ok"] is False and "pays back in" in r["why"]


def test_holding_period_flag_when_itm_calls_were_sold_after_the_lot():
    lots = [{"date": "2025-01-02", "qty": 400, "price": 60.0}]
    r = _eval(SPYM, IWM, lots, itm=[date(2025, 6, 1)])
    assert r["ok"] is True and r["holding_period_flag"] is True
    assert _eval(SPYM, IWM, lots)["holding_period_flag"] is False


def test_same_index_rule():
    assert so.same_index(SPYM, SPY) is True
    assert so.same_index(SPYM, IWM) is False
    schx = _fund(_deed("SCHX", 25.0, 10.0), "sp500", "partner")
    assert so.same_index(SPY, schx) is False and so.same_index(SPYM, schx) is False


# --- find() over a state ---------------------------------------------------------
def test_find_ranks_and_explains(monkeypatch):
    import executor
    monkeypatch.setattr(executor, "replay_short_calls", lambda t, state=None: [])
    state = {"executions": [
        {"action": "buy_shares", "ticker": "SPYM", "qty": 400, "price_per_share": 60, "date": "2025-01-02"},
        {"action": "buy_shares", "ticker": "QQQ", "qty": 100, "price_per_share": 500, "date": "2026-10-01"},
    ]}
    groups = [{"key": "sp500", "funds": [{"ticker": "SPYM", "role": "clone"}, {"ticker": "SPY", "role": "core"}]},
              {"key": "r2k", "funds": [{"ticker": "IWM", "role": "core"}]},
              {"key": "ndx", "funds": [{"ticker": "QQQ", "role": "core"}]}]
    deeds = {"SPYM": SPYM["deed"], "SPY": SPY["deed"], "IWM": IWM["deed"],
             "QQQ": _deed("QQQ", 520.0, 800.0, 20.0)}
    out = so.find(state, groups, deeds, SETTINGS, "yellow", today=TODAY)
    assert [(o["source"], o["target"]) for o in out["opportunities"]] == [("SPYM", "IWM")]
    assert "QQQ" in out["notes"] and out["authority"] == "none"


def test_never_imported_by_the_decision_path():
    here = os.path.dirname(__file__)
    for mod in ("recommendation_engine.py", "recommendation_runner.py", "executor.py",
                "scan_verdict.py", "account_gate.py", "screening.py",
                "recommendation_auto_execute.py", "alerts.py", "autopilot.py"):
        with open(os.path.join(here, mod)) as f:
            assert "swap_opportunities" not in f.read(), mod
