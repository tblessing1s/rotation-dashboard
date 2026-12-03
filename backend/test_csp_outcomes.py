"""csp_outcomes — worthless expiries recorded on evidence; assignments in one tap."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import config  # noqa: E402
import csp_flywheel as cf  # noqa: E402
import csp_outcomes as co  # noqa: E402

PUT = {"strike": 500.0, "expiration": "2026-11-27", "contracts": 1, "premium": 300.0}
TODAY = date(2026, 11, 30)                       # the Monday after
RECON = {"broker_ok": True, "as_of": "2026-11-30T13:00:00Z",   # after the 27th's close
         "broker_view": [{"underlying": "IWM", "instrument_type": "EQUITY", "quantity": 0}]}


def _ev(**kw):
    args = dict(today=TODAY, recon=RECON, log_shares=0, ingestion={}, close_on_expiry=503.2)
    args.update(kw)
    return co.expiry_evidence(PUT, "IWM", **args)


def test_every_piece_of_evidence_is_required():
    assert _ev()["ok"] is True
    assert _ev(today=date(2026, 11, 27))["missing"] == ["expired"]
    stale = {**RECON, "as_of": "2026-11-27T19:00:00Z"}                 # 2pm ET on expiry day
    assert "schwab_checked_after_expiry" in _ev(recon=stale)["missing"]
    held = {**RECON, "broker_view": RECON["broker_view"] + [{
        "underlying": "IWM", "instrument_type": "OPTION", "put_call": "PUT", "strike": 500.0,
        "expiry": "2026-11-27", "quantity": -1}]}
    assert "put_gone_at_schwab" in _ev(recon=held)["missing"]
    assigned_shares = {**RECON, "broker_view": [{"underlying": "IWM", "instrument_type": "EQUITY", "quantity": 100}]}
    assert "shares_match" in _ev(recon=assigned_shares)["missing"]
    feed = {"assignment_proposals": [{"ticker": "IWM", "transaction_id": "T1"}]}
    assert "no_assignment_on_feed" in _ev(ingestion=feed)["missing"]
    odd = {"last": {"unrecognized_put_activity": [{"ticker": "IWM", "type": "RECEIVE_AND_DELIVER"}]}}
    assert "no_assignment_on_feed" in _ev(ingestion=odd)["missing"]
    assert "closed_above_strike" in _ev(close_on_expiry=498.0)["missing"]
    assert "closed_above_strike" in _ev(close_on_expiry=None)["missing"]
    assert not _ev(recon={})["ok"]


@pytest.fixture
def book(tmp_path, monkeypatch):
    import executor
    import fund_deck
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(config, "DEFAULT_STRATEGY_MODE", "INDEX_ACCUMULATION")
    monkeypatch.setattr(executor, "_capture_price", lambda t, s, at_order_time=False: (503.0, "test"))
    monkeypatch.setattr(executor, "_heal_positions", lambda tickers: None)
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st=None: [{"funds": [{"ticker": "IWM"}]}])
    r = executor.execute({"action": "put_opened", "ticker": "IWM", "strike": 500, "expiration": "2026-11-27",
                          "contracts": 1, "premium_per_share": 3.0, "strategy": "csp_flywheel",
                          "stock_price": 503.0})
    assert r["success"]
    return tmp_path


def _set(fn):
    import logging_handler as log
    log.mutate_state(fn)


def test_auto_expire_records_on_evidence_and_holds_without_it(book, monkeypatch):
    import logging_handler as log
    monkeypatch.setattr(co, "_close_on", lambda t, d: 503.2)
    # No Schwab snapshot yet -> left for the operator.
    out = co.auto_expire(TODAY)
    assert out[0]["result"] == "needs_you" and "schwab_checked_after_expiry" in out[0]["missing"]
    _set(lambda st: st.__setitem__("reconciliation", {"last": RECON}))
    sent = []
    monkeypatch.setattr(co, "_notify", lambda st, title, body, t: sent.append(title))
    out = co.auto_expire(TODAY)
    assert out == [{"ticker": "IWM", "strike": 500.0, "result": "recorded"}]
    e = [x for x in log.load_state()["executions"] if x["action"] == "put_closed"][-1]
    assert e["reason"] == "expired_worthless" and e["booked_by"] == "auto_expiry"
    assert e["strategy"] == "csp_flywheel" and e["mode"] == "logged"
    camp = cf.campaigns(log.derived_executions(log.load_state()), {"IWM"})[0]
    assert camp["puts"][0]["outcome"] == "expired" and camp["puts"][0]["auto"] is True
    assert "expired worthless" in sent[0]
    assert co.auto_expire(TODAY) == []                 # nothing left to record


def test_auto_expire_never_places_even_with_put_placement_on(book, monkeypatch):
    import executor
    monkeypatch.setattr(co, "_close_on", lambda t, d: 503.2)
    monkeypatch.setattr(co, "_notify", lambda *a: None)
    _set(lambda st: st.__setitem__("reconciliation", {"last": RECON}))
    monkeypatch.setattr(config, "CSP_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(executor, "live_transmit", lambda: True)
    monkeypatch.setattr(executor, "_place_live", lambda *a, **k: pytest.fail("an expiry was placed"))
    assert co.auto_expire(TODAY)[0]["result"] == "recorded"


def test_demo_never_auto_records(book, monkeypatch):
    monkeypatch.setattr(config, "_demo_mode", True)
    assert co.auto_expire(TODAY) == []


def test_assignment_one_tap(book):
    import logging_handler as log
    import transaction_ingest as ti
    prop = {"transaction_id": "A77", "ticker": "IWM", "strike": 500.0, "expiration": "2026-11-27",
            "contracts": 1, "time": "2026-11-28T10:00:00+0000", "proposal_id": "assign_A77",
            "action": "put_assigned", "source": "broker_assignment"}
    _set(lambda st: st.setdefault("ingestion", {}).__setitem__("assignment_proposals", [prop]))
    assert [a["transaction_id"] for a in co.pending_assignments()] == ["A77"]
    co.adopt_assignment("A77")
    st = log.load_state()
    e = [x for x in st["executions"] if x["action"] == "put_assigned"][-1]
    assert e["shares_received"] == 100 and e["assignment_date"] == "2026-11-28"
    assert e["strategy"] == "csp_flywheel"
    assert "A77" in ti.ingested_ids(st) and co.pending_assignments(st) == []
    with pytest.raises(ValueError):
        co.adopt_assignment("A77")


def test_assignment_api(book):
    import app as app_module
    _set(lambda st: st.setdefault("ingestion", {}).__setitem__("assignment_proposals", [
        {"transaction_id": "B1", "ticker": "IWM", "strike": 500.0, "expiration": "2026-11-27",
         "contracts": 1, "time": "2026-11-28"}]))
    c = app_module.app.test_client()
    assert c.post("/api/index/csp/assignment", json={}).status_code == 400
    assert c.post("/api/index/csp/assignment", json={"transaction_id": "B1"}).status_code == 200
    assert c.post("/api/index/csp/assignment", json={"transaction_id": "B1"}).status_code == 400


def test_ingestion_now_keeps_assignments_so_the_alert_fires(book, monkeypatch):
    """The bug this fixes: assignment proposals lived only on the in-memory report,
    so the PUT_ASSIGNED page never saw them."""
    import alerts
    import logging_handler as log
    import transaction_ingest as ti
    monkeypatch.setattr(ti, "_enrich_proposals_from_journal", lambda rep: None)
    feed = [{"activityId": "Z9", "type": "RECEIVE_AND_DELIVER", "time": "2026-11-28T10:00:00+0000",
             "description": "OPTION ASSIGNMENT",
             "transferItems": [{"instrument": {"symbol": "IWM   261127P00500000", "underlyingSymbol": "IWM",
                                               "assetType": "OPTION", "putCall": "PUT", "strikePrice": 500,
                                               "expirationDate": "2026-11-27"}, "amount": 1}]}]
    rep = ti.run_ingestion(feed=feed)
    found = rep.get("assignment_proposals") or rep.get("unrecognized_put_activity")
    assert found, "the feed row should be recognized as an assignment or flagged as unrecognized"
    st = log.load_state()
    kept = (st["ingestion"].get("assignment_proposals") or []) + \
        (st["ingestion"]["last"].get("unrecognized_put_activity") or [])
    assert kept
    fired = {a["type"] for a in alerts.check_put_assignment_detected(st)}
    assert fired & {"PUT_ASSIGNED", "PUT_ACTIVITY_UNRECOGNIZED"}


def test_inbox_offers_one_tap_confirm_for_a_reported_assignment(book):
    import game
    import logging_handler as log
    _set(lambda st: st.setdefault("ingestion", {}).__setitem__("assignment_proposals", [
        {"transaction_id": "C3", "ticker": "IWM", "strike": 500.0, "expiration": "2026-11-27",
         "contracts": 1, "time": "2026-11-28"}]))
    metrics = {"next_block": {"target": "IWM"}, "blocks_owned_total": 0, "funds": {"IWM": {"price": 503.0}}}
    cards = game._csp_cards(log.load_state(), metrics, "red", 60000.0, TODAY)
    assert cards[0]["cta"] == {"type": "adopt_assignment", "transaction_id": "C3", "ticker": "IWM",
                               "label": "Confirm & sell its first call"}
    # The "how did it end?" card is not ALSO shown for the same fund.
    assert not any("how did it end" in c["title"] for c in cards)


# --- #6: early-assignment watch (warn, never trade) ------------------------------------
D = date(2026, 12, 3)


def _ea(**kw):
    args = dict(strike=500.0, expiration="2026-12-11", spot=490.0, mid=10.02, today=D)
    args.update(kw)
    return cf.early_assignment(**args)


def test_early_assignment_levels():
    assert _ea(spot=505.0)["level"] == "none"                      # out of the money
    hi = _ea()                                                     # $10 ITM, $0.02 time value
    assert hi["level"] == "high" and hi["extrinsic"] == 0.02 and "what_to_do" in hi
    assert "before 2026-12-11" in hi["why"]
    assert hi["carry"] == 0.44                                     # 500 × 4% × 8/365
    assert _ea(mid=10.40)["level"] == "high"                       # time value under the carry
    assert _ea(mid=10.60)["level"] == "watch"                      # under twice the carry
    assert _ea(mid=11.00)["level"] == "low"
    # An ex-date before expiration holds the holder off until after it.
    held = _ea(ex_date="2026-12-08")
    assert held["level"] == "low" and "ex-dividend" in held["why"]
    assert _ea(ex_date="2026-12-02")["level"] == "high"            # already passed
    assert _ea(mid=None)["level"] == "unknown"


def test_early_watch_pushes_once_and_feeds_the_inbox(book, monkeypatch):
    import game
    import logging_handler as log
    sent = []
    monkeypatch.setattr(co, "_notify", lambda st, title, body, t: sent.append(title))
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: {"ex_date": None})
    monkeypatch.setattr(cf, "dividend_amount", lambda t: None)
    chain = [{"strike": 500.0, "expiration": "2026-11-27", "bid": 9.98, "ask": 10.04}]
    today = date(2026, 11, 23)
    out = co.early_watch(today, fetch_chain=lambda t: (490.0, chain))
    assert out == [{"key": "IWM|500|2026-11-27", "level": "high"}]
    assert sent == ["IWM 500 put may be assigned early"]
    co.early_watch(today, fetch_chain=lambda t: (490.0, chain))
    assert len(sent) == 1                                          # once per put
    cards = co.watch_cards(log.load_state())
    assert cards[0]["urgent"] and cards[0]["cta"]["scene"] == "farm"
    metrics = {"next_block": {"target": "IWM"}, "blocks_owned_total": 0, "funds": {"IWM": {"price": 490.0}}}
    titles = [c["title"] for c in game._csp_cards(log.load_state(), metrics, "red", 60000.0, today)]
    assert "IWM 500 put may be assigned early" in titles
    # Out of the money again: the card goes away.
    co.early_watch(today, fetch_chain=lambda t: (510.0, chain))
    assert co.watch_cards(log.load_state()) == []


def test_early_watch_never_places(book, monkeypatch):
    import executor
    monkeypatch.setattr(co, "_notify", lambda *a: None)
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: {"ex_date": None})
    monkeypatch.setattr(executor, "_place_live", lambda *a, **k: pytest.fail("the watch placed an order"))
    monkeypatch.setattr(executor, "execute", lambda *a, **k: pytest.fail("the watch booked something"))
    chain = [{"strike": 500.0, "expiration": "2026-11-27", "bid": 9.98, "ask": 10.04}]
    co.early_watch(date(2026, 11, 23), fetch_chain=lambda t: (490.0, chain))
