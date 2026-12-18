"""csp_entry — one-tap flywheel put entry, booked automatically on the fill."""
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import config  # noqa: E402
import csp_entry as ce  # noqa: E402
import csp_flywheel as cf  # noqa: E402

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 3, 11, 0, tzinfo=ET)          # Thursday
EXP = "2026-12-11"
SPOT = 220.5


def _sug(**put_kw):
    put = {"ticker": "IWM", "strike": 220.0, "expiration": EXP, "contracts": 2, "cash_ok": True,
           "symbol": "IWM   261211P00220000", "spot": SPOT, "rung": "at",
           "price": {"target": 2.10, "floor": 2.07, "tick": 0.01, "model_warning": None},
           "checks": {"bid": 2.05, "ask": 2.15}}
    put.update(put_kw)
    return {"action": "sell_put", "light": "yellow", "put": put, "why": "sell"}


class FakeBroker:
    def __init__(self):
        self.placed, self.cancelled, self.status = [], [], {}

    def place_order(self, account_hash, order):
        oid = f"OID{len(self.placed) + 1}"
        self.placed.append((oid, order))
        self.status[oid] = {"status": "WORKING", "price": order.get("price"),
                            "quantity": order["orderLegCollection"][0]["quantity"], "filledQuantity": 0}
        return {"orderId": oid}

    def get_order(self, account_hash, oid):
        return self.status[oid]

    def cancel_order(self, account_hash, oid):
        self.cancelled.append(oid)
        self.status[oid]["status"] = "CANCELED"
        return {}

    def fill(self, oid, qty, px):
        s = self.status[oid]
        s["filledQuantity"] = qty
        s["orderActivityCollection"] = [{"executionLegs": [{"quantity": qty, "price": px}]}]
        if qty == s["quantity"]:
            s["status"] = "FILLED"


@pytest.fixture
def live_book(tmp_path, monkeypatch):
    import accounts
    import executor
    import schwab_api
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(config, "DEFAULT_STRATEGY_MODE", "INDEX_ACCUMULATION")
    monkeypatch.setattr(executor, "_capture_price", lambda t, s, at_order_time=False: (SPOT, "test"))
    monkeypatch.setattr(executor, "_heal_positions", lambda tickers: None)
    monkeypatch.setattr(executor, "live_transmit", lambda: True)
    monkeypatch.setattr(schwab_api, "configured", lambda: True)
    monkeypatch.setattr(accounts, "broker_hash", lambda client: "HASH")
    sug = {"v": _sug()}
    monkeypatch.setattr(cf, "suggest", lambda state=None, today=None, fetch_chain=None, **k: sug["v"])
    return sug


def _puts():
    import logging_handler as log
    return [e for e in log.load_state().get("executions") or [] if e["action"] == "put_opened"]


def test_validate_refuses_a_moved_or_oversized_ticket():
    put = ce.validate(_sug(), "iwm", 220, EXP, 2)
    assert put["strike"] == 220
    with pytest.raises(ce.SuggestionMoved):
        ce.validate(_sug(), "IWM", 221, EXP, 1)
    with pytest.raises(ce.SuggestionMoved):
        ce.validate(_sug(), "IWM", 220, "2026-12-04", 1)
    with pytest.raises(ce.EntryRefused, match="1–2"):
        ce.validate(_sug(), "IWM", 220, EXP, 3)
    with pytest.raises(ce.EntryRefused, match="cash"):
        ce.validate(_sug(cash_ok=False), "IWM", 220, EXP, 1)
    with pytest.raises(ce.EntryRefused, match="stale"):
        ce.validate(_sug(price={"target": 2.1, "floor": 2.0, "tick": 0.01, "model_blocks": True,
                                "model_warning": "the quote may be stale"}), "IWM", 220, EXP, 1)
    # a mid ABOVE the model only warns — the entry goes through
    assert ce.validate(_sug(price={"target": 2.1, "floor": 2.0, "tick": 0.01, "model_blocks": False,
                                   "model_warning": "68% above the model"}), "IWM", 220, EXP, 1)
    with pytest.raises(ce.EntryRefused, match="open until"):
        ce.validate({"action": "wait", "why": "Your 220 put is open until 12-11."}, "IWM", 220, EXP, 1)


def test_tap_places_and_the_fill_books_itself(live_book):
    broker = FakeBroker()
    rec = ce.place("IWM", 220, EXP, 2, now=NOW, client=broker)
    oid, order = broker.placed[0]
    leg = order["orderLegCollection"][0]
    assert leg["instruction"] == "SELL_TO_OPEN" and leg["quantity"] == 2
    assert float(order["price"]) == 2.10 and rec["order_id"] == oid
    assert _puts() == []                                       # nothing booked while working
    assert ce.run(NOW.replace(minute=1), client=broker)[0]["result"] == "working"
    broker.fill(oid, 2, 2.11)
    out = ce.run(NOW.replace(minute=1, second=30), client=broker)
    assert out[0]["result"] == "filled" and out[0]["contracts"] == 2
    (p,) = _puts()
    assert (p["strike"], p["expiration"], p["contracts"], p["premium_per_share"]) == (220.0, EXP, 2, 2.11)
    assert p["mode"] == "live" and p["strategy"] == "csp_flywheel" and p["broker_order_id"] == oid
    assert p["entry_id"] == rec["entry_id"]
    assert ce.status(now=NOW)["orders"] == []
    # It shows up as the flywheel's open put.
    import logging_handler as log
    camp = cf.campaigns(log.derived_executions(log.load_state()), {"IWM"})[0]
    assert camp["open_put"]["strike"] == 220 and camp["open_put"]["contracts"] == 2


def test_steps_toward_the_floor_then_gives_up(live_book):
    broker = FakeBroker()
    ce.place("IWM", 220, EXP, 1, now=NOW, client=broker)
    limits = [float(broker.placed[0][1]["price"])]
    m = 0
    for _ in range(3):
        m += 3
        ce.run(NOW.replace(minute=m), client=broker)            # cancel (2 min old)
        out = ce.run(NOW.replace(minute=m, second=30), client=broker)  # re-place one tick lower
        assert out[0]["result"] == "stepped"
        limits.append(float(broker.placed[-1][1]["price"]))
    assert limits == [2.10, 2.09, 2.08, 2.07]                    # floor 2.07
    ce.run(NOW.replace(minute=m + 3), client=broker)
    out = ce.run(NOW.replace(minute=m + 3, second=30), client=broker)
    assert out[0]["result"] == "gave_up" and ce.status(now=NOW)["orders"] == []
    assert len(broker.placed) == 4 and _puts() == []


def test_partial_fill_is_booked_once_and_the_rest_steps(live_book):
    broker = FakeBroker()
    ce.place("IWM", 220, EXP, 2, now=NOW, client=broker)
    oid = broker.placed[0][0]
    broker.fill(oid, 1, 2.10)
    ce.run(NOW.replace(minute=1), client=broker)
    ce.run(NOW.replace(minute=1, second=20), client=broker)     # same fill seen again
    assert [p["contracts"] for p in _puts()] == [1]
    ce.run(NOW.replace(minute=2), client=broker)                 # cancel the rest
    ce.run(NOW.replace(minute=2, second=30), client=broker)      # re-place 1 at 2.09
    oid2, order2 = broker.placed[1]
    assert order2["orderLegCollection"][0]["quantity"] == 1 and float(order2["price"]) == 2.09
    broker.fill(oid2, 1, 2.09)
    out = ce.run(NOW.replace(minute=3), client=broker)
    assert out[0]["result"] == "filled" and out[0]["contracts"] == 2
    assert [(p["contracts"], p["broker_order_id"]) for p in _puts()] == [(1, oid), (1, oid2)]


def test_operator_cancel_books_any_part_and_never_replaces(live_book):
    broker = FakeBroker()
    rec = ce.place("IWM", 220, EXP, 2, now=NOW, client=broker)
    broker.fill(rec["order_id"], 1, 2.10)
    ce.cancel(rec["entry_id"], client=broker)
    out = ce.run(NOW.replace(minute=1), client=broker)
    assert out[0]["result"] == "canceled" and out[0]["filled"] == 1
    assert len(broker.placed) == 1 and [p["contracts"] for p in _puts()] == [1]


def test_refused_when_not_live_outside_hours_or_already_working(live_book, monkeypatch):
    import executor
    broker = FakeBroker()
    with pytest.raises(ce.EntryRefused, match="9:45"):
        ce.place("IWM", 220, EXP, 1, now=NOW.replace(hour=9, minute=35), client=broker)
    ce.place("IWM", 220, EXP, 1, now=NOW, client=broker)
    with pytest.raises(ce.EntryRefused, match="already working"):
        ce.place("IWM", 220, EXP, 1, now=NOW, client=broker)
    monkeypatch.setattr(executor, "live_transmit", lambda: False)
    assert "Live trading is off" in " ".join(ce.status(now=NOW)["blockers"])
    with pytest.raises(ce.EntryRefused, match="Live trading"):
        ce.place("QQQ", 220, EXP, 1, now=NOW, client=broker)
    assert len(broker.placed) == 1


def test_broker_error_leaves_nothing_working(live_book):
    class Down(FakeBroker):
        def place_order(self, *a):
            raise RuntimeError("503")
    with pytest.raises(ce.EntryRefused, match="503"):
        ce.place("IWM", 220, EXP, 1, now=NOW, client=Down())
    assert ce.status(now=NOW)["orders"] == []


def test_entry_api_rejects_a_moved_suggestion(live_book, monkeypatch):
    import app as app_module
    import csp_autoroll
    monkeypatch.setattr(csp_autoroll, "in_tap_window", lambda now: True)
    c = app_module.app.test_client()
    r = c.post("/api/index/csp/entry", json={"ticker": "IWM", "strike": 219, "expiration": EXP, "contracts": 1})
    assert r.status_code == 409 and "moved" in r.get_json()["error"]
    assert c.post("/api/index/csp/entry", json={"ticker": "IWM"}).status_code == 400
    body = c.get("/api/index/csp/entry").get_json()
    assert body["ready"] is True and body["orders"] == []


def test_validate_accepts_a_put_on_another_fund():
    xlf = {**_sug()["put"], "ticker": "XLF", "strike": 50.0, "contracts": 2, "symbol": "XLF   261211P00050000"}
    sug = {**_sug(), "more": [xlf]}
    assert ce.validate(sug, "xlf", 50, EXP, 2)["ticker"] == "XLF"
    with pytest.raises(ce.SuggestionMoved, match="IWM, XLF"):
        ce.validate(sug, "SPY", 600, EXP, 1)
    # The next block's put already working: the leftover cash's puts still go.
    wait = {"action": "wait", "why": "open until", "more": [xlf]}
    assert ce.validate(wait, "XLF", 50, EXP, 1)["strike"] == 50.0


def test_schwab_cancel_retries_a_rate_limited_delete(monkeypatch):
    import schwab_api as sa

    class R:
        def __init__(self, code):
            self.status_code, self.text, self.headers = code, '{"errors":[{"status":429}]}', {"Retry-After": "1"}
    codes = [429, 429, 204]
    monkeypatch.setattr(sa.requests, "delete", lambda *a, **k: R(codes.pop(0)))
    c = sa.SchwabClient()
    c._auth_headers = lambda extra=None: {}
    sa.reset_rate_limiter()
    slept = []
    assert c.cancel_order("H", "OID1", sleep=slept.append) == {"orderId": "OID1", "canceled": True}
    assert slept and not codes                          # it sat out Schwab's pause, then retried
    codes[:] = [429, 429, 429]
    with pytest.raises(sa.SchwabError, match="429"):
        c.cancel_order("H", "OID1", sleep=slept.append)
    codes[:] = [400]                                    # not retryable: once
    with pytest.raises(sa.SchwabError, match="400"):
        c.cancel_order("H", "OID1", sleep=slept.append)
    sa.reset_rate_limiter()


def test_refused_cancel_is_queued_and_retried_by_the_watcher(live_book, monkeypatch):
    b = FakeBroker()
    key = "cspe-x"
    rec = {"entry_id": key, "ticker": "IWM", "strike": 220.0, "expiration": EXP, "symbol": "S", "ordered": 1,
           "contracts": 1, "filled": 0, "booked": [], "price": {"target": 2.1, "floor": 2.0, "tick": 0.01},
           "limit": 2.1, "steps": 0, "placed_at": NOW.isoformat(), "order_id": "OID1", "canceling": False}
    b.status["OID1"] = {"status": "WORKING", "quantity": 1, "filledQuantity": 0}
    ce._save(key, rec)
    real_cancel = b.cancel_order
    b.cancel_order = lambda h, oid: (_ for _ in ()).throw(RuntimeError("schwab cancel order: HTTP 429 Too many requests"))
    out = ce.cancel(key, client=b)
    assert out["user_cancel"] and not out["canceling"] and "limiting requests" in out["cancel_error"]
    # Still refused on the next pass: no step, no re-place, still queued.
    ce.run(now=NOW.replace(minute=10), client=b)
    r = ce.status()["orders"][0]
    assert r["user_cancel"] and not r["canceling"] and r["steps"] == 0 and not b.placed
    # Schwab takes it: cancelling, then CANCELED clears it without re-placing.
    b.cancel_order = real_cancel
    ce.run(now=NOW.replace(minute=11), client=b)
    assert ce.status()["orders"][0]["canceling"] and b.cancelled == ["OID1"]
    ce.run(now=NOW.replace(minute=12), client=b)
    assert ce.status()["orders"] == [] and not b.placed


def test_two_checks_at_once_book_a_fill_only_once(live_book, monkeypatch):
    """The scheduler's tick and the Seed bed's poll landing together used to both
    see "not booked yet" and log the fill twice."""
    import threading
    import time
    import executor
    broker = FakeBroker()
    rec = ce.place("IWM", 220, EXP, 1, now=NOW, client=broker)
    broker.fill(rec["order_id"], 1, 2.11)
    real = executor.book_flywheel_put_opened

    def slow(*a, **k):                       # widen the window between check and write
        time.sleep(0.2)
        return real(*a, **k)
    monkeypatch.setattr(executor, "book_flywheel_put_opened", slow)
    go = threading.Barrier(2)

    def tick():
        go.wait()
        ce.run(NOW.replace(minute=1), client=broker)
    threads = [threading.Thread(target=tick) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [p["contracts"] for p in _puts()] == [1]


def test_a_fill_booked_twice_is_found_and_removed(live_book):
    import logging_handler as log
    broker = FakeBroker()
    rec = ce.place("IWM", 220, EXP, 1, now=NOW, client=broker)
    oid = rec["order_id"]
    broker.fill(oid, 1, 2.11)
    ce.run(NOW.replace(minute=1), client=broker)
    assert ce.find_duplicates() == []
    # Simulate the old race: the same fill booked a second time.
    import executor
    executor.book_flywheel_put_opened("IWM", 220, EXP, 1, 2.11, order_id=oid, entry_id=rec["entry_id"])
    (d,) = ce.find_duplicates()
    assert (d["order_id"], d["ordered"], d["booked"], len(d["extra_ids"])) == (oid, 1, 2, 1)
    keep = [p["id"] for p in _puts() if p["id"] not in d["extra_ids"]]
    ce.remove_duplicate(oid)
    live = [e for e in log.load_state()["executions"] if e["action"] == "put_opened" and not e.get("excluded")]
    assert [e["id"] for e in live] == keep and ce.find_duplicates() == []
    camp = cf.campaigns(log.derived_executions(log.load_state()), {"IWM"})[0]
    assert cf.open_contracts(camp) == 1
    with pytest.raises(ce.EntryRefused):
        ce.remove_duplicate(oid)


def test_partial_fills_are_not_duplicates():
    journal = [{"kind": "csp_entry_place", "order_id": "O1", "contracts": 2}]
    rows = [{"id": "a", "action": "put_opened", "broker_order_id": "O1", "contracts": 1, "date": "2026-12-03T15:00"},
            {"id": "b", "action": "put_opened", "broker_order_id": "O1", "contracts": 1, "date": "2026-12-03T15:01"}]
    assert ce.duplicate_fills(rows, journal) == []                      # 1 + 1 of an order for 2
    rows.append({"id": "c", "action": "put_opened", "broker_order_id": "O1", "contracts": 1,
                 "date": "2026-12-03T15:02"})
    assert ce.duplicate_fills(rows, journal)[0]["extra_ids"] == ["c"]
    assert ce.duplicate_fills(rows, []) == []                           # order size unknown: never flagged
