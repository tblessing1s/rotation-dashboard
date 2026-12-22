"""call_autoroll — covered calls rolled at their capture point (real orders, gated)."""
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import call_autoroll as car  # noqa: E402

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 3, 11, 0, tzinfo=ET)          # Thursday, inside 9:45–15:45
LEG = {"ticker": "IWM", "strike": 230.0, "expiration": "2026-12-04", "contracts": 2, "action": "roll",
       "due_reasons": ["86% of the time value captured"]}
TICKET = {"ok": True, "direction": "credit", "net_per_share": 0.46, "contracts": 2,
          "from": {"strike": 230.0}, "to": {"strike": 232.0, "expiration": "2026-12-11"},
          "payload": {"action": "roll_short", "ticker": "IWM", "from_strike": 230.0, "to_strike": 232.0}}


def test_decide_only_rolls_captured_credit_tickets():
    assert car.decide(LEG, TICKET) == (True, "due; credit roll")
    assert car.decide({**LEG, "due_reasons": ["3 days left"]}, TICKET)[0] is False          # unknown reason
    assert car.decide({**LEG, "due_reasons": ["1 day(s) to expiry"]}, TICKET)[0] is True    # last day, credit
    assert car.decide({**LEG, "due_reasons": ["1 day(s) to expiry", "ex-dividend assignment risk"]}, TICKET)[0] is False
    assert car.decide({**LEG, "action": "hold"}, TICKET)[0] is False
    assert car.decide(LEG, {**TICKET, "direction": "debit"})[1].startswith("would be a debit")
    assert car.decide(LEG, {**TICKET, "net_per_share": 0.03})[1] == "credit under $0.05"
    assert car.decide(LEG, {"ok": False, "why": "isn't quoted"}) == (False, "isn't quoted")


@pytest.fixture
def book(monkeypatch):
    import csp_autoroll
    import index_roll_rules
    import logging_handler as log
    import notifier
    store = {"metadata": {}, "pending_orders": {}}
    monkeypatch.setattr(log, "load_state", lambda: store)
    monkeypatch.setattr(log, "mutate_state", lambda f: f(store))
    monkeypatch.setattr(index_roll_rules, "live", lambda st: {"legs": [LEG, {**LEG, "ticker": "SPY", "action": "hold"}]})
    monkeypatch.setattr(csp_autoroll, "in_window", lambda now: True)
    monkeypatch.setattr(notifier, "dispatch", lambda a, s=None: store.setdefault("_pushed", []).append(a))
    return store


def test_nothing_runs_until_every_gate_is_open(book, monkeypatch):
    sent = []
    run = lambda: car.run(NOW, ticket_fn=lambda *a, **k: TICKET,  # noqa: E731
                          execute_fn=lambda p: sent.append(p) or {"order_id": "O1"})
    assert run() == [] and not sent                      # not granted (and autopilot/live off)
    book["metadata"][car.GRANT_KEY] = True
    assert run() == [] and not sent                      # Autopilot / live still off
    assert "Call auto-roll is off" not in car.status(book)["blockers"]


def test_places_a_credit_roll_once_then_cools_down(book, monkeypatch):
    monkeypatch.setattr(car, "status", lambda st=None: {"active": True})
    sent = []
    ex = lambda p: sent.append(p) or {"order_id": "O1"}  # noqa: E731
    out = car.run(NOW, ticket_fn=lambda *a, **k: TICKET, execute_fn=ex)
    assert [r["result"] for r in out] == ["placed"] and len(sent) == 1
    p = sent[0]
    assert p["min_net_credit"] == 0.05 and p["source"] == "call_autoroll" and p["client_order_ref"].startswith("car-")
    assert book["_pushed"] and book["metadata"][car.LAST_KEY][0]["result"] == "placed"
    assert car.run(NOW, ticket_fn=lambda *a, **k: TICKET, execute_fn=ex) == [] and len(sent) == 1   # cooling
    # An order already working on the fund: never a second one.
    book["metadata"][car.COOLDOWN_KEY] = {}
    book["pending_orders"] = {"O1": {"ticker": "IWM"}}
    assert car.run(NOW, ticket_fn=lambda *a, **k: TICKET, execute_fn=ex) == [] and len(sent) == 1


def test_a_send_time_refusal_is_recorded_not_retried_at_once(book, monkeypatch):
    monkeypatch.setattr(car, "status", lambda st=None: {"active": True})

    def refuse(p):
        raise ValueError("Refusing the roll — live net +0.02/share is under the $0.05 credit floor")
    out = car.run(NOW, ticket_fn=lambda *a, **k: TICKET, execute_fn=refuse)
    assert out[0]["result"] == "refused" and "credit floor" in book["metadata"][car.LAST_KEY][0]["why"]
    assert car.run(NOW, ticket_fn=lambda *a, **k: TICKET, execute_fn=refuse) == []


def test_api_grant(tmp_path, monkeypatch):
    import app as app_module
    import config
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    c = app_module.app.test_client()
    assert c.get("/api/index/calls/autoroll").get_json()["granted"] is False
    assert c.post("/api/index/calls/autoroll", json={}).status_code == 400
    r = c.post("/api/index/calls/autoroll", json={"enabled": True}).get_json()
    assert r["granted"] is True and r["active"] is False and "Live trading is off (or this is demo data)" in r["blockers"]
