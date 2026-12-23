"""position_heal — a position drifted from the trade log is rebuilt
automatically only when Schwab's last holdings agree with the log; otherwise it
is held for the operator (POSITION_DRIFT)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import alerts
import config
import executor
import logging_handler as log
import position_heal


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DEMO_STATE_PATH", str(tmp_path / "state.demo.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(executor, "live_enabled", lambda: False)
    return tmp_path


def _now_iso(hours_ago=0):
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _broker(state, holdings, hours_ago=1):
    """A last successful reconciliation that saw ``holdings``."""
    state["reconciliation"] = {"last": {"as_of": _now_iso(hours_ago), "broker_ok": True,
                                        "status": "CLEAN", "diffs": [], "broker_view": holdings}}


def _shares(ticker, qty):
    return {"underlying": ticker, "instrument_type": "EQUITY", "put_call": None,
            "strike": None, "expiry": None, "quantity": qty}


def _call(ticker, strike, expiry, qty=-1):
    return {"underlying": ticker, "instrument_type": "OPTION", "put_call": "CALL",
            "strike": strike, "expiry": expiry, "quantity": qty}


def _book(execs, position, holdings=None, hours_ago=1):
    state = {"executions": execs, "positions": [position]}
    if holdings is not None:
        _broker(state, holdings, hours_ago)
    log.save_state(state)


def _ex(eid, action, date, **kw):
    e = {"id": eid, "ticker": "SPCX", "action": action, "date": date, "mode": "live",
         "live_transmitted": True}
    e.update(kw)
    return e


def _pos(count, calls):
    return {"ticker": "SPCX", "status": "active", "shares": {"count": count, "cap": 500},
            "short_calls": calls}


def test_voiding_a_wrong_buy_heals_the_shares_when_schwab_agrees(store):
    # LIVE shape: another account's buy in this book; Schwab holds no shares here.
    _book([_ex("exec_001", "buy_shares", "2026-09-02T13:49:42Z", qty=100, price_per_share=140.32)],
          _pos(100, []), holdings=[])
    executor.void_executions(["exec_001"], "another account's trade")
    p = log.find_position(log.load_state(), "SPCX")
    assert p["shares"]["count"] == 0
    assert any(e["action"] == "position_rebuild" for e in log.load_state()["executions"])
    assert position_heal.held(log.load_state()) == []


def test_drift_schwab_does_not_confirm_is_held_and_alerted(store):
    # Log implies 0 shares, the mirror says 100 — and Schwab HOLDS 100 (the log is
    # missing the buy). Rebuilding from the log would be wrong: hold it.
    _book([], _pos(100, []), holdings=[_shares("SPCX", 100)])
    rep = position_heal.heal()
    assert rep["healed"] == [] and [d["part"] for d in rep["held"]] == ["shares"]
    assert log.find_position(log.load_state(), "SPCX")["shares"]["count"] == 100
    a = alerts.check_position_drift(log.load_state())
    assert [x["type"] for x in a] == ["POSITION_DRIFT"] and "Schwab 100" in a[0]["message"]


@pytest.mark.parametrize("holdings,hours_ago", [(None, 1), ([], 100)])
def test_no_recent_schwab_holdings_means_hold(store, holdings, hours_ago):
    _book([], _pos(100, []), holdings=holdings, hours_ago=hours_ago)
    rep = position_heal.heal()
    assert rep["healed"] == [] and len(rep["held"]) == 1


def test_short_calls_heal_and_legs_without_an_expiry_pair(store):
    # The open never recorded its expiry, its buy-back did: they still pair, so
    # the log implies only the 142C — which is what Schwab holds.
    _book([
        _ex("o1", "sell_short", "2026-09-16T13:47:41Z", strike=138, contracts=1, premium_per_share=12.69),
        _ex("c1", "close_short", "2026-09-22T13:52:01Z", strike=138, contracts=1,
            expiration="2026-09-25", close_price_per_share=15.39),
        _ex("o2", "sell_short", "2026-09-22T13:52:01Z", strike=142, contracts=1,
            expiration="2026-10-02", premium_per_share=12.74),
    ], _pos(0, [{"strike": 144, "contracts": 1}, {"strike": 142, "contracts": 1,
                                                  "expiration": "2026-10-02"}]),
        holdings=[_call("SPCX", 142.0, "2026-10-02")])
    assert [(l["strike"]) for l in executor.replay_short_calls("SPCX")] == [142]
    position_heal.heal()
    calls = log.find_position(log.load_state(), "SPCX")["short_calls"]
    assert [(c["strike"], c["contracts"]) for c in calls] == [(142, 1)]


def test_a_corrected_buy_price_heals_the_mirrors_cost_basis(store):
    # LIVE: the buy was corrected 140.32 -> 144.09; the mirror kept 140.32, so
    # "current cost of shares held" read $14,032 against $14,409 bought.
    buy = _ex("exec_001", "buy_shares", "2026-09-01T14:40:48Z", qty=100, price_per_share=140.32)
    pos = _pos(100, [])
    pos["shares"]["cost_basis_per_share"] = 140.32
    _book([buy], pos, holdings=[_shares("SPCX", 100)])
    executor.save_transactions([{"id": "exec_001", "price": 144.09}])
    shares = log.find_position(log.load_state(), "SPCX")["shares"]
    assert shares["count"] == 100 and shares["cost_basis_per_share"] == 144.09


def test_cost_basis_drift_heals_even_without_a_schwab_snapshot(store):
    buy = _ex("b1", "buy_shares", "2026-09-01T14:40:48Z", qty=100, price_per_share=144.09)
    pos = _pos(100, [])
    pos["shares"]["cost_basis_per_share"] = 140.32
    _book([buy], pos)
    rep = position_heal.heal()
    assert [d["part"] for d in rep["healed"]] == ["cost_basis"] and rep["held"] == []
    assert log.find_position(log.load_state(), "SPCX")["shares"]["cost_basis_per_share"] == 144.09


def test_in_sync_positions_are_left_alone(store):
    pos = _pos(100, [])
    pos["shares"]["cost_basis_per_share"] = 144.09
    _book([_ex("b1", "buy_shares", "2026-09-01T15:40:48Z", qty=100, price_per_share=144.09)],
          pos, holdings=[_shares("SPCX", 100)])
    assert position_heal.heal() == {"healed": [], "held": []}
    assert not any(e["action"] == "position_rebuild" for e in log.load_state()["executions"])


def test_undoing_an_unfilled_roll_never_restores_the_old_call_twice(store):
    # Schwab still holds the OLD 138C (the roll never filled, not assigned).
    executor.execute({"action": "buy_write", "ticker": "AAA", "qty": 100, "stock_price": 140.0,
                      "price_per_share": 140.0, "strike": 138, "expiration": "2026-09-25",
                      "premium_per_share": 4.0, "override_reason": "fixture"})
    res = executor.execute({"action": "roll_short", "ticker": "AAA", "contracts": 1,
                            "from_strike": 138, "close_price_per_share": 3.0, "to_strike": 141,
                            "premium_per_share": 3.5, "to_expiration": "2026-10-02",
                            "stock_price": 140.5})
    log.mutate_state(lambda s: _broker(s, [_shares("AAA", 100), _call("AAA", 138.0, "2026-09-25")]))
    executor.undo_unfilled_roll("AAA", res["roll_group_id"], "never filled",
                                from_expiration="2026-09-25")
    calls = log.find_position(log.load_state(), "AAA")["short_calls"]
    assert [(c["strike"], c["contracts"]) for c in calls] == [(138, 1)]


def test_reconciliation_keeps_schwabs_holdings_on_its_report(store, monkeypatch):
    import reconcile
    import schwab_api
    log.save_state({"executions": [], "positions": []})
    monkeypatch.setattr(reconcile, "data_handler_client_accounts", lambda: [
        {"securitiesAccount": {"accountNumber": "1", "positions": [
            {"longQuantity": 100, "instrument": {"assetType": "EQUITY", "symbol": "SPCX"}}]}}])
    monkeypatch.setattr(schwab_api, "bound_account_number", lambda: None)
    reconcile.run_reconciliation()
    view = log.load_state()["reconciliation"]["last"]["broker_view"]
    assert view == [{"underlying": "SPCX", "instrument_type": "EQUITY", "put_call": None,
                     "strike": None, "expiry": None, "quantity": 100.0}]


def _put(ticker, strike, expiry, qty=-1):
    return {"underlying": ticker, "instrument_type": "OPTION", "put_call": "PUT",
            "strike": strike, "expiry": expiry, "quantity": qty}


def test_a_voided_duplicate_put_left_in_the_mirror_heals_when_schwab_agrees(store):
    # LIVE shape (EEM, 2026-12): 3 fills at 59.5 + a duplicate booking (voided),
    # rolled 3 to 58.5 — the mirror kept the duplicate's contract, so after the
    # 12-11 expiry reconciliation saw a 59.5 put "gone at broker" and froze EEM.
    execs = [_ex(f"o{i}", "put_opened", "2026-12-0%dT15:00:00Z" % (2 + i), strike=59.5, contracts=1,
                 expiration="2026-12-11", premium_per_share=0.62) for i in range(3)]
    execs.append(_ex("dup", "put_opened", "2026-12-05T15:00:00Z", strike=59.5, contracts=1,
                     expiration="2026-12-11", premium_per_share=0.62, excluded=True))
    execs += [_ex(f"c{i}", "put_closed", "2026-12-08T16:00:00Z", strike=59.5, contracts=1,
                  expiration="2026-12-11", debit_per_share=1.64) for i in range(3)]
    execs.append(_ex("r1", "put_opened", "2026-12-08T16:00:00Z", strike=58.5, contracts=3,
                     expiration="2026-12-18", premium_per_share=1.83))
    pos = {"ticker": "SPCX", "status": "active", "shares": {"count": 0}, "short_calls": [],
           "short_puts": [{"strike": 59.5, "expiration": "2026-12-11", "contracts": 1},
                          {"strike": 58.5, "expiration": "2026-12-18", "contracts": 3}]}
    _book(execs, pos, holdings=[_put("SPCX", 58.5, "2026-12-18", -3)])
    replay = executor.replay_short_puts("SPCX")
    assert [(p["strike"], p["contracts"]) for p in replay] == [(58.5, 3)]
    rep = position_heal.heal()
    assert [d["part"] for d in rep["healed"]] == ["short_puts"]
    puts = log.find_position(log.load_state(), "SPCX")["short_puts"]
    assert [(p["strike"], p["contracts"]) for p in puts] == [(58.5, 3)]


def test_put_drift_schwab_does_not_confirm_is_held(store):
    pos = {"ticker": "SPCX", "status": "active", "shares": {"count": 0}, "short_calls": [],
           "short_puts": [{"strike": 59.5, "expiration": "2026-12-11", "contracts": 1}]}
    _book([], pos, holdings=[_put("SPCX", 59.5, "2026-12-11")])     # Schwab HAS it: the log is missing it
    rep = position_heal.heal()
    assert rep["healed"] == [] and [d["part"] for d in rep["held"]] == ["short_puts"]


def test_share_replay_counts_put_assignments_and_equity_adjustments():
    """Assigned shares once replayed as 0, so "Rebuild from log" would have wiped them."""
    import executor
    state = {"executions": [
        {"id": "exec_001", "ticker": "EEM", "action": "put_assigned", "strike": 56.0,
         "shares_received": 300, "cost_basis_per_share": 56.0, "date": "2026-12-19T14:00:00Z"},
        {"id": "exec_002", "ticker": "EEM", "action": "adjustment", "instrument_type": "OPTION",
         "quantity_delta": 1, "date": "2026-12-20T14:00:00Z"},
        {"id": "exec_003", "ticker": "EEM", "action": "adjustment", "instrument_type": "EQUITY",
         "quantity_delta": -100, "date": "2026-12-21T14:00:00Z"},
    ]}
    shares = executor.replay_shares_from_log("EEM", state)
    assert (shares["count"], shares["cost_basis_per_share"]) == (200, 56.0)
