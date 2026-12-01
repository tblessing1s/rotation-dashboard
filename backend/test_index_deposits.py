"""Paycheck detection: Schwab deposits -> one-tap contributions (never auto-booked)."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import config  # noqa: E402
import fund_deck  # noqa: E402
import index_deposits as dep  # noqa: E402
import index_ledger  # noqa: E402
import logging_handler as log  # noqa: E402
import transaction_ingest as ti  # noqa: E402


def _txn(tid, amount, typ="ACH_RECEIPT", when="2026-11-14T14:00:00+0000", desc="PAYROLL"):
    return {"activityId": tid, "type": typ, "netAmount": amount, "time": when, "description": desc}


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "DEMO_STATE_PATH", str(tmp_path / "state.demo.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(ti, "_enrich_proposals_from_journal", lambda rep: None)
    return tmp_path


def _ingest(feed):
    return ti.run_ingestion(feed=feed)


def test_only_incoming_cash_is_a_deposit():
    assert ti.parse_deposit(_txn(1, 1000.0))["amount"] == 1000.0
    assert ti.parse_deposit(_txn(2, 500.0, typ="WIRE_IN"))["type"] == "WIRE_IN"
    assert ti.parse_deposit(_txn(3, -1000.0, typ="ACH_DISBURSEMENT")) is None   # money out
    assert ti.parse_deposit(_txn(4, -50.0)) is None                              # negative
    assert ti.parse_deposit(_txn(5, 200.0, typ="JOURNAL")) is None               # own transfer
    assert ti.parse_deposit(_txn(6, 12.0, typ="DIVIDEND_OR_INTEREST")) is None   # dividends elsewhere
    assert ti.parse_deposit({"type": "ACH_RECEIPT", "netAmount": 5}) is None     # no id


def test_guess_paycheck_or_bonus():
    s = {"contribution_per_paycheck": 1000, "typical_bonus": 6000}
    assert dep.guess_kind(1000, s) == "paycheck"
    assert dep.guess_kind(1200, s) == "paycheck"
    assert dep.guess_kind(5500, s) == "bonus"
    assert dep.guess_kind(3000, {"contribution_per_paycheck": 1000}) == "bonus"
    assert dep.guess_kind(3000, {}) == "paycheck"


def test_deposits_are_offered_never_booked_then_logged_once(book, monkeypatch):
    monkeypatch.setattr(fund_deck, "resolve", lambda state=None: {"contribution_per_paycheck": 1000,
                                                                  "typical_bonus": 6000})
    _ingest([_txn("A1", 1000.0), _txn("B2", 6000.0, when="2026-11-10T14:00:00+0000"),
             _txn("C3", 250.0, typ="CASH_RECEIPT", when="2026-11-03T14:00:00+0000")])
    st = log.load_state()
    assert not [e for e in st.get("executions", []) if e.get("action") == index_ledger.CONTRIBUTION]
    waiting = dep.open_deposits(st)
    assert [(d["transaction_id"], d["guess"]) for d in waiting] == [("A1", "paycheck"), ("B2", "bonus"), ("C3", "paycheck")]

    entry = dep.log_deposit("A1")
    assert entry["action"] == index_ledger.CONTRIBUTION and entry["amount"] == 1000.0
    assert entry["kind"] == "paycheck" and entry["date"].startswith("2026-11-14")
    dep.log_deposit("B2", kind="bonus")
    dep.dismiss_deposit("C3")
    st = log.load_state()
    assert dep.open_deposits(st) == []
    assert index_ledger.ledger(st)["contributions"]["by_kind"] == {"paycheck": 1000.0, "bonus": 6000.0}
    with pytest.raises(ValueError):
        dep.log_deposit("A1")                       # never twice
    # A later ingestion of the same feed offers nothing again.
    _ingest([_txn("A1", 1000.0), _txn("C3", 250.0, typ="CASH_RECEIPT")])
    assert dep.open_deposits(log.load_state()) == []


def test_open_deposits_survive_a_feed_that_no_longer_shows_them(book):
    _ingest([_txn("OLD", 1000.0)])
    _ingest([])                                     # the 7-day window moved on
    assert [d["transaction_id"] for d in dep.open_deposits(log.load_state())] == ["OLD"]


def test_hand_logged_paycheck_is_flagged_as_possible_duplicate(book):
    hand = index_ledger.log_contribution(1000, date="2026-11-13")
    _ingest([_txn("D1", 1000.0)])
    d = dep.open_deposits(log.load_state())[0]
    assert d["possible_duplicate"] == hand["id"]


def test_deposits_api(book):
    import app as app_module
    _ingest([_txn("E1", 1000.0)])
    c = app_module.app.test_client()
    assert [d["transaction_id"] for d in c.get("/api/index/deposits").get_json()["deposits"]] == ["E1"]
    r = c.post("/api/index/deposits/log", json={"transaction_id": "E1", "kind": "paycheck"})
    assert r.status_code == 200 and r.get_json()["deposits"] == [] and r.get_json()["entry"]["amount"] == 1000.0
    assert c.post("/api/index/deposits/log", json={"transaction_id": "E1"}).status_code == 400
    assert c.post("/api/index/deposits/dismiss", json={"transaction_id": "nope"}).status_code == 400


def test_guess_uses_your_usual_paycheck_when_none_is_set(book):
    for d in ("2026-10-15", "2026-10-30", "2026-11-13"):
        index_ledger.log_contribution(1000, date=d)
    _ingest([_txn("F1", 6000.0, when="2026-11-20T14:00:00+0000"), _txn("F2", 1000.0, when="2026-11-27T14:00:00+0000")])
    guesses = {d["transaction_id"]: d["guess"] for d in dep.open_deposits(log.load_state())}
    assert guesses == {"F1": "bonus", "F2": "paycheck"}
