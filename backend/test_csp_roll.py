"""csp_roll — "Roll at Schwab" for an under-water flywheel put (operator tap only)."""
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import csp_flywheel as cf  # noqa: E402
import csp_roll as cr  # noqa: E402
import logging_handler as log  # noqa: E402
from test_csp_entry import live_book  # noqa: E402,F401

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 8, 11, 0, tzinfo=ET)          # Tuesday
OLD, NEW = "2026-12-11", "2026-12-18"
SPOT = 57.94


def _chain():
    return [{"strike": 59.5, "expiration": OLD, "bid": 1.78, "ask": 1.86, "symbol": "EEM   261211P00059500"},
            {"strike": 58.5, "expiration": NEW, "bid": 1.92, "ask": 2.00, "symbol": "EEM   261218P00058500"},
            {"strike": 59.5, "expiration": NEW, "bid": 2.52, "ask": 2.62, "symbol": "EEM   261218P00059500"}]


def _row(choices=None, contracts=3):
    choices = choices if choices is not None else [
        {"kind": "assign", "strike": 59.5, "expiration": OLD, "credit": None, "label": "Let it be assigned"},
        {"kind": "roll_down", "strike": 58.5, "expiration": NEW, "credit": 0.14, "floor": 0.06,
         "label": "Roll down to next week's 58.5"}]
    return {"ticker": "EEM", "strike": 59.5, "expiration": OLD, "contracts": contracts,
            "decision": {"choices": choices}}


def _progress(row):
    return lambda state, now, fetch: {"puts": [row] if row else []}


class RollBroker:
    def __init__(self):
        self.placed, self.cancelled, self.status = [], [], {}

    def place_order(self, account_hash, order):
        oid = f"R{len(self.placed) + 1}"
        self.placed.append((oid, order))
        self.status[oid] = {"status": "WORKING", "price": order.get("price"), "filledQuantity": 0,
                            "quantity": order["orderLegCollection"][0]["quantity"],
                            "orderLegCollection": order["orderLegCollection"]}
        return {"orderId": oid}

    def get_order(self, account_hash, oid):
        return self.status[oid]

    def cancel_order(self, account_hash, oid):
        self.cancelled.append(oid)
        self.status[oid]["status"] = "CANCELED"
        return {}

    def fill(self, oid, qty, debit, prem):
        s = self.status[oid]
        s["filledQuantity"] = qty
        s["orderActivityCollection"] = [{"executionLegs": [{"legId": 1, "quantity": qty, "price": debit},
                                                           {"legId": 2, "quantity": qty, "price": prem}]}]
        if qty == s["quantity"]:
            s["status"] = "FILLED"


@pytest.fixture
def eem(live_book):  # noqa: F811
    import executor
    for prem in (0.64, 0.63, 0.59):                       # three 1-contract fills, as on the screen
        executor.book_flywheel_put_opened("EEM", 59.5, OLD, 1, prem, order_id=f"E{prem}")
    return live_book


def _place(broker, row=None, **kw):
    args = dict(ticker="EEM", strike=59.5, expiration=OLD, new_strike=58.5, new_expiration=NEW, contracts=3,
                now=NOW, client=broker, fetch=lambda t: (SPOT, _chain()), progress=_progress(row or _row()))
    args.update(kw)
    return cr.place(**args)


def _camp():
    return next(c for c in cf.campaigns(log.derived_executions(log.load_state())) if c["ticker"] == "EEM")


def test_validate_rules():
    assert cr.validate(_row(), 58.5, NEW, 3, 0)["kind"] == "roll_down"
    with pytest.raises(cr.RollMoved):
        cr.validate(_row(), 58.0, "2026-12-24", 3, 0)                        # not on offer now
    with pytest.raises(cr.RollMoved, match="back above"):
        cr.validate({**_row(), "decision": None}, 58.5, NEW, 3, 0)
    with pytest.raises(cr.RollRefused, match="all 3"):
        cr.validate(_row(), 58.5, NEW, 2, 0)
    with pytest.raises(cr.RollRefused, match="already used its roll"):
        cr.validate(_row(), 58.5, NEW, 3, 1)
    low = _row([{"kind": "roll_down", "strike": 58.5, "expiration": NEW, "credit": 0.03, "label": "x"}])
    with pytest.raises(cr.RollRefused, match="never a debit"):
        cr.validate(low, 58.5, NEW, 3, 0)
    up = _row([{"kind": "roll_down", "strike": 60.5, "expiration": NEW, "credit": 0.5, "label": "x"}])
    with pytest.raises(cr.RollRefused, match="same strike or lower"):
        cr.validate(up, 60.5, NEW, 3, 0)
    with pytest.raises(cr.RollRefused, match="isn't open"):
        cr.validate(None, 58.5, NEW, 3, 0)


def test_tap_sends_one_credit_order_and_the_fill_books_every_lot(eem):
    broker = RollBroker()
    rec = _place(broker)
    oid, order = broker.placed[0]
    legs = order["orderLegCollection"]
    assert order["orderType"] == "NET_CREDIT" and float(order["price"]) == 0.14
    assert [(l["instruction"], l["quantity"], l["instrument"]["symbol"]) for l in legs] == [
        ("BUY_TO_CLOSE", 3, "EEM   261211P00059500"), ("SELL_TO_OPEN", 3, "EEM   261218P00058500")]
    assert rec["order_id"] == oid and cr.status(now=NOW)["orders"][0]["roll_id"] == rec["roll_id"]
    broker.fill(oid, 3, 1.83, 1.98)
    out = cr.run(NOW.replace(minute=1), client=broker)
    assert out[0]["result"] == "filled" and out[0]["contracts"] == 3
    ex = log.load_state()["executions"]
    closed = [e for e in ex if e["action"] == "put_closed"]
    opened = [e for e in ex if e["action"] == "put_opened" and e.get("roll_kind") == "defensive"]
    assert [e["contracts"] for e in closed] == [1, 1, 1] and all(e["debit_per_share"] == 1.83 for e in closed)
    assert all(e["roll_kind"] == "defensive" and e["mode"] == "live" and e["roll_id"] == rec["roll_id"] for e in closed)
    (o,) = opened
    assert (o["strike"], o["expiration"], o["contracts"], o["premium_per_share"]) == (58.5, NEW, 3, 1.98)
    camp = _camp()
    assert [(p["strike"], p["contracts"]) for p in cf.open_legs(camp)] == [(58.5, 3)]
    assert cr.status(now=NOW)["orders"] == []
    # The campaign has used its one roll.
    assert cr.rolls_used(log.derived_executions(log.load_state()), "EEM", camp["started"]) == 1


def test_a_second_roll_in_the_same_campaign_is_refused(eem):
    broker = RollBroker()
    rec = _place(broker)
    broker.fill(rec["order_id"], 3, 1.83, 1.98)
    cr.run(NOW.replace(minute=1), client=broker)
    row = {**_row(), "strike": 58.5, "expiration": NEW,
           "decision": {"choices": [{"kind": "roll_down", "strike": 57.5, "expiration": "2026-12-24",
                                     "credit": 0.1, "label": "x"}]}}
    with pytest.raises(cr.RollRefused, match="already used its roll"):
        _place(broker, row=row, strike=58.5, expiration=NEW, new_strike=57.5, new_expiration="2026-12-24")


def test_partial_fill_books_its_part_then_steps_the_rest(eem):
    broker = RollBroker()
    rec = _place(broker)
    oid = rec["order_id"]
    broker.fill(oid, 2, 1.83, 1.98)
    cr.run(NOW.replace(minute=1), client=broker)
    cr.run(NOW.replace(minute=1, second=20), client=broker)            # same fill seen again
    camp = _camp()
    assert sorted((p["strike"], p["contracts"]) for p in cf.open_legs(camp)) == [(58.5, 2), (59.5, 1)]
    cr.run(NOW.replace(minute=2), client=broker)                       # cancel the rest
    cr.run(NOW.replace(minute=2, second=30), client=broker)            # re-place 1 a tick lower
    oid2, order2 = broker.placed[1]
    assert order2["orderLegCollection"][0]["quantity"] == 1 and float(order2["price"]) == 0.13
    broker.fill(oid2, 1, 1.80, 1.93)
    out = cr.run(NOW.replace(minute=3), client=broker)
    assert out[0]["result"] == "filled" and out[0]["contracts"] == 3
    assert sorted((p["strike"], p["contracts"]) for p in cf.open_legs(_camp())) == [(58.5, 1), (58.5, 2)]


def test_never_under_the_floor_and_cancel_books_nothing_extra(eem):
    broker = RollBroker()
    rec = _place(broker)
    for i in range(1, 6):
        cr.run(NOW.replace(minute=3 * i), client=broker)
        cr.run(NOW.replace(minute=3 * i, second=30), client=broker)
    prices = [float(o["price"]) for _, o in broker.placed]
    assert prices[0] == 0.14 and min(prices) >= rec["price"]["floor"] >= cf.MIN_ROLL_CREDIT
    assert len(broker.placed) <= 1 + cr.MAX_STEPS and cr.status(now=NOW)["orders"] == []
    assert not [e for e in log.load_state()["executions"] if e["action"] == "put_closed"]


def test_refused_while_another_order_works_and_outside_hours(eem):
    broker = RollBroker()
    with pytest.raises(cr.RollRefused, match="9:45"):
        _place(broker, now=NOW.replace(hour=9, minute=30))
    _place(broker)
    with pytest.raises(cr.RollRefused, match="already working"):
        _place(broker)
    import csp_entry
    with pytest.raises(csp_entry.EntryRefused, match="roll is working"):
        csp_entry.place("EEM", 58, NEW, 1, now=NOW, client=broker)


def test_after_the_roll_the_panel_shows_the_whole_campaign_cost_and_no_more_rolls(eem):
    import csp_autoroll as ar
    broker = RollBroker()
    rec = _place(broker)
    broker.fill(rec["order_id"], 3, 1.64, 1.83)                 # bought back 1.64, sold 1.83
    cr.run(NOW.replace(minute=1), client=broker)
    camp = _camp()
    earlier = ar.campaign_earlier(camp)
    # The 59.5 puts: premium kept minus the $1.64 buy-back, per share of the open 58.5 put.
    closed = [p for p in camp["puts"] if p["outcome"] != "open"]
    want = (sum(p["premium"] - p["commission"] - p["debit"] for p in closed)) / 300
    assert earlier == pytest.approx(want, abs=1e-4) and earlier < 0
    assert 58.5 - 1.83 - earlier == pytest.approx(camp["basis_if_assigned"], abs=1e-3)

    chain = [{"strike": 58.5, "expiration": NEW, "bid": 1.75, "ask": 1.83, "symbol": "x"},
             {"strike": 58.5, "expiration": "2026-12-24", "bid": 2.05, "ask": 2.15, "symbol": "y"},
             {"strike": 58.0, "expiration": "2026-12-24", "bid": 1.80, "ask": 1.90, "symbol": "z"}]
    out = ar.progress(now=NOW, fetch=lambda t: (58.32, chain))
    row = next(r for r in out["puts"] if r["ticker"] == "EEM")
    d = row["decision"]
    assert d["roll_used"] is True and [c["kind"] for c in d["choices"]] == ["assign"]
    assert d["choices"][0]["cost_per_share"] == pytest.approx(camp["basis_if_assigned"], abs=0.01)
    assert "already used its roll" in d["why"] and "cost" in d["earlier_note"]
    assert row["levels"] is None or row["levels"].get("cost") == pytest.approx(camp["basis_if_assigned"], abs=0.01)
    assert row["cushion"]["cost"] == pytest.approx(camp["basis_if_assigned"], abs=0.01)
    assert row["cushion"]["zone"] == "between"


def test_a_put_past_expiry_offers_the_outcome_not_a_roll(eem, monkeypatch):
    import csp_autoroll as ar
    import csp_outcomes
    sat = datetime(2026, 12, 12, 11, 25, tzinfo=ET)              # the day after the 12-11 expiry
    out = ar.progress(now=sat, fetch=lambda t: (57.07, []))
    row = next(r for r in out["puts"] if r["ticker"] == "EEM")
    assert row["expired"] is True and row["status"] == "expired" and "decision" not in row
    assert row["assignment"] is None and "likely assigned" in row["why"]
    rep = {"ticker": "EEM", "transaction_id": "T1", "strike": 59.5, "contracts": 3, "time": "2026-12-11"}
    monkeypatch.setattr(csp_outcomes, "pending_assignments", lambda state=None: [rep])
    row = next(r for r in ar.progress(now=sat, fetch=lambda t: (57.07, []))["puts"] if r["ticker"] == "EEM")
    assert row["assignment"] == rep and "confirm" in row["why"]
    # expiry day itself: still live until the close
    fri = datetime(2026, 12, 11, 15, 0, tzinfo=ET)
    row = next(r for r in ar.progress(now=fri, fetch=lambda t: (57.07, []))["puts"] if r["ticker"] == "EEM")
    assert not row.get("expired")


def test_post_expiry_ingestion_runs_off_hours_only_for_a_put_past_expiry(eem, monkeypatch):
    import alert_scheduler
    import reconcile
    import schwab_api
    import transaction_ingest
    monkeypatch.setattr(schwab_api, "configured", lambda: True)
    calls = {"n": 0}
    monkeypatch.setattr(reconcile, "run_reconciliation", lambda *a, **k: {"status": "CLEAN", "diffs": []})
    monkeypatch.setattr(transaction_ingest, "run_ingestion",
                        lambda *a, **k: (calls.__setitem__("n", calls["n"] + 1), {"assignment_proposals": []})[1])
    monkeypatch.setattr(alert_scheduler, "for_each_account", lambda name, fn: fn("primary"))
    monkeypatch.setattr(alert_scheduler, "_last_post_expiry_ingest", None)
    # Thursday evening: the 12-11 put hasn't expired yet -> nothing
    alert_scheduler._maybe_post_expiry_ingest(datetime(2026, 12, 10, 20, 0, tzinfo=ET))
    assert calls["n"] == 0
    monkeypatch.setattr(alert_scheduler, "_last_post_expiry_ingest", None)
    # Friday after the close, then Saturday: runs, hourly
    alert_scheduler._maybe_post_expiry_ingest(datetime(2026, 12, 11, 18, 0, tzinfo=ET))
    assert calls["n"] == 1
    alert_scheduler._maybe_post_expiry_ingest(datetime(2026, 12, 11, 18, 30, tzinfo=ET))
    assert calls["n"] == 1
    alert_scheduler._maybe_post_expiry_ingest(datetime(2026, 12, 12, 9, 0, tzinfo=ET))
    assert calls["n"] == 2
    # inside the market-hours window the regular interval job does it
    monkeypatch.setattr(alert_scheduler, "_last_post_expiry_ingest", None)
    alert_scheduler._maybe_post_expiry_ingest(datetime(2026, 12, 14, 11, 0, tzinfo=ET))
    assert calls["n"] == 2
