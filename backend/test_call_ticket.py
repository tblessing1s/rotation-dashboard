"""call_ticket — the Farm's one-tap call, resolved on the live chain."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import call_ticket as ct  # noqa: E402

TODAY = date(2026, 12, 3)            # Thursday


def _c(k, exp, bid, ask):
    return {"strike": k, "expiration": exp, "bid": bid, "ask": ask, "dte": (date.fromisoformat(exp) - TODAY).days,
            "symbol": f"IWM_{exp}_{k}C"}


CHAIN = [
    _c(230, "2026-12-04", 0.05, 0.08),                       # the open call, ~done
    _c(229, "2026-12-11", 1.10, 1.20), _c(231, "2026-12-11", 0.70, 0.76), _c(232, "2026-12-11", 0.50, 0.56),
    _c(231, "2026-12-18", 1.30, 1.40),
]
LEG = {"ticker": "IWM", "strike": 230.0, "expiration": "2026-12-04", "contracts": 2, "spot": 226.4,
       "action": "roll", "branch": "a_credit", "due_reasons": ["86% of the time value captured"],
       "flags": [], "choice": {"strike": 231.5, "dte": 8, "net": 120.0}}


def test_roll_snaps_to_the_listed_week_and_strike():
    r = ct.resolve_roll(LEG, CHAIN, TODAY)
    assert r["ok"] and r["contracts"] == 2
    assert r["from"]["mid"] == 0.07 and r["to"]["expiration"] == "2026-12-11"   # 8 days -> 12-11
    assert r["to"]["strike"] == 232.0                       # 231.5: tie between 231/232 goes up
    assert r["net_per_share"] == round(0.53 - 0.07, 2) and r["direction"] == "credit"
    assert r["net_total"] == round(0.46 * 200, 2)
    p = r["payload"]
    assert p["action"] == "roll_short" and (p["from_strike"], p["to_strike"]) == (230.0, 232.0)
    assert p["to_dte"] == 8 and p["roll_reason"] == "extrinsic-captured"


def test_roll_not_due_or_unquoted_has_no_payload():
    hold = ct.resolve_roll({**LEG, "action": "hold", "choice": None}, CHAIN, TODAY)
    assert hold["ok"] is False and "payload" not in hold and "growing" in hold["why"]
    esc = ct.resolve_roll({**LEG, "action": "escalate", "choice": None}, CHAIN, TODAY)
    assert "your call" in esc["why"]
    gone = ct.resolve_roll(LEG, [c for c in CHAIN if c["expiration"] != "2026-12-04"], TODAY)
    assert gone["ok"] is False and "isn't quoted" in gone["why"]


def test_first_call_snaps_up_to_respect_the_floor():
    fc = {"strike": 230.5, "expiration": "2026-12-11", "uncovered_blocks": 2, "suggested_calls": 2,
          "floor_binds": True, "adjusted_basis": 229.8}
    r = ct.resolve_first(fc, {"suggested_calls": 2, "calls_open": 0}, CHAIN, "IWM", 226.4, TODAY)
    assert r["ok"] and r["contracts"] == 2 and r["to"]["strike"] == 231.0
    assert r["payload"]["action"] == "sell_short" and r["payload"]["expiration"] == "2026-12-11"
    assert r["net_total"] == round(0.73 * 200, 2)
    # Coverage wants only one more call (strong uptrend leaves a block free).
    one = ct.resolve_first(fc, {"suggested_calls": 2, "calls_open": 1}, CHAIN, "IWM", 226.4, TODAY)
    assert one["contracts"] == 1
    rest = ct.resolve_first(fc, {"suggested_calls": 1, "calls_open": 1}, CHAIN, "IWM", 226.4, TODAY)
    assert rest["ok"] is False and "free to run" in rest["why"]


def test_ticket_picks_the_due_leg_and_reports_mode(monkeypatch):
    import executor
    monkeypatch.setattr(executor, "live_transmit", lambda: False)
    adv = {"legs": [{**LEG, "strike": 225.0, "action": "hold", "choice": None}, LEG],
           "first_calls": {}, "coverage": []}
    r = ct.ticket("iwm", "roll", state={}, advice=adv, chain_fn=lambda t: (226.4, CHAIN), today=TODAY)
    assert r["ok"] and r["from"]["strike"] == 230.0 and r["live"] is False
    with pytest.raises(ValueError):
        ct.ticket("IWM", "first", state={}, advice=adv, chain_fn=lambda t: (226.4, CHAIN), today=TODAY)
    with pytest.raises(ValueError):
        ct.ticket("IWM", "sideways", state={}, advice=adv, chain_fn=lambda t: (226.4, CHAIN), today=TODAY)


def test_first_call_payload_books_through_the_executor(tmp_path, monkeypatch):
    """The resolved payload is a valid sell_short: logged mode books it at once."""
    import config
    import executor
    import logging_handler as log
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "DEFAULT_STRATEGY_MODE", "INDEX_ACCUMULATION")
    monkeypatch.setattr(executor, "_capture_price", lambda t, s, at_order_time=False: (226.4, "test"))
    r = executor.execute({"action": "buy_shares", "ticker": "IWM", "qty": 100, "price_per_share": 220.0,
                          "stock_price": 220.0})
    assert r["success"]
    fc = {"strike": 230.5, "expiration": "2026-12-11", "uncovered_blocks": 1, "suggested_calls": 1}
    t = ct.resolve_first(fc, {"suggested_calls": 1, "calls_open": 0}, CHAIN, "IWM", 226.4, TODAY)
    res = executor.execute(t["payload"])
    assert res["success"]
    sold = [e for e in log.load_state()["executions"] if e["action"] == "sell_short"]
    assert sold and sold[-1]["strike"] == 231.0 and sold[-1]["contracts"] == 1


def test_red_first_call_below_cost_says_what_it_protects_and_locks_in():
    fc = {"strike": 229.0, "expiration": "2026-12-11", "uncovered_blocks": 1, "suggested_calls": 1,
          "floor_waived": True, "adjusted_basis": 230.5}
    r = ct.resolve_first(fc, {"suggested_calls": 1, "calls_open": 0}, CHAIN, "IWM", 226.4, TODAY)
    assert r["ok"] and r["to"]["strike"] == 229.0 and r["advice"]["floor_waived"]
    (flag,) = r["flags"]
    # mid 1.15: cushions to 226.40 − 1.15 = 225.25; called -> 229 + 1.15 = 230.15, $0.35 under 230.50
    assert "$225.25" in flag and "$230.15" in flag and "$0.35 below your cost" in flag
    # Over cost (or the floor not waived): no flag.
    assert ct.resolve_first({**fc, "adjusted_basis": 220.0}, {"suggested_calls": 1, "calls_open": 0},
                            CHAIN, "IWM", 226.4, TODAY)["flags"] == []
    assert ct.resolve_first({**fc, "floor_waived": False}, {"suggested_calls": 1, "calls_open": 0},
                            CHAIN, "IWM", 226.4, TODAY)["flags"] == []


def test_split_intrinsic_is_protection_extrinsic_is_income():
    s = ct.split(57.07, 56.5, 0.75, basis=57.71)
    assert s["intrinsic"] == 0.57 and s["extrinsic"] == 0.18 and s["protects_to"] == 56.32
    assert s["if_called"] == round(56.5 + 0.75 - 57.71, 2)
    otm = ct.split(57.07, 58.0, 0.05)
    assert otm["intrinsic"] == 0.0 and otm["extrinsic"] == 0.05 and "if_called" not in otm
    assert ct.split(None, 58, 0.05) is None
    # The ticket carries it on the call it sells (first and roll alike).
    fc = {"strike": 229.0, "expiration": "2026-12-11", "uncovered_blocks": 1, "suggested_calls": 1,
          "adjusted_basis": 225.0}
    r = ct.resolve_first(fc, {"suggested_calls": 1, "calls_open": 0}, CHAIN, "IWM", 226.4, TODAY)
    assert r["to"]["split"]["intrinsic"] == 0.0 and r["to"]["split"]["extrinsic"] == 1.15
    roll = ct.resolve_roll(LEG, CHAIN, TODAY)
    assert roll["to"]["split"]["extrinsic"] == 0.53 and roll["from"]["split"]["extrinsic"] == 0.07
