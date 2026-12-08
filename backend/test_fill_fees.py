"""Schwab fees on the app's own put fills, recorded from the transactions feed."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import csp_flywheel as cf  # noqa: E402
import logging_handler as log  # noqa: E402
import transaction_ingest as ti  # noqa: E402
from test_csp_roll import OLD, NEW, eem, RollBroker, _place, NOW  # noqa: E402,F401
from test_csp_entry import live_book  # noqa: E402,F401

CUR = {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"}


def _opt(sym, amount, price, effect):
    return {"instrument": {"assetType": "OPTION", "symbol": sym, "underlyingSymbol": "EEM"},
            "amount": amount, "price": price, "cost": round(-amount * price * 100, 2), "positionEffect": effect}


def _txn(tid, oid, legs, fee, itemized=True):
    items = list(legs)
    if itemized:
        items += [{"instrument": CUR, "amount": 0, "cost": -round(fee - 0.02, 2), "feeType": "COMMISSION"},
                  {"instrument": CUR, "amount": 0, "cost": -0.02, "feeType": "OPT_REG_FEE"}]
    net = round(sum(l["cost"] for l in legs) - fee, 2)
    return {"activityId": tid, "orderId": oid, "type": "TRADE", "time": "2026-12-08T16:00:00+0000",
            "netAmount": net, "transferItems": items}


def test_fees_read_from_currency_rows_or_the_net_gap():
    leg = _opt("EEM   261218P00058500", -3, 1.83, "OPENING")
    assert ti.transaction_fees(_txn(1, "R1", [leg], 1.98)) == 1.98
    assert ti.transaction_fees(_txn(1, "R1", [leg], 1.98, itemized=False)) == 1.98
    buy = _opt("EEM   261211P00059500", 3, 1.64, "CLOSING")
    assert ti.transaction_fees(_txn(2, "R1", [buy], 1.98, itemized=False)) == 1.98


def test_a_filled_roll_gets_its_fees_spread_over_every_fill(eem):  # noqa: F811
    broker = RollBroker()
    rec = _place(broker)
    broker.fill(rec["order_id"], 3, 1.64, 1.83)
    import csp_roll
    csp_roll.run(NOW.replace(minute=1), client=broker)
    oid = rec["order_id"]
    feed = [_txn("T1", oid, [_opt("EEM   261211P00059500", 3, 1.64, "CLOSING")], 1.98),
            _txn("T2", oid, [_opt("EEM   261218P00058500", -3, 1.83, "OPENING")], 1.98)]
    state = log.load_state()
    n = ti.apply_fee_corrections(state, feed)
    log.save_state(state)
    assert n == 4                                         # three closed lots + the new put
    ex = log.derived_executions(log.load_state())
    fees = sorted((e["action"], e["contracts"], e.get("commission")) for e in ex
                  if e.get("broker_order_id") == oid)
    assert fees == [("put_closed", 1, 0.66), ("put_closed", 1, 0.66), ("put_closed", 1, 0.66),
                    ("put_opened", 3, 1.98)]
    # The original one-tap entries (other order ids, not in the feed) are untouched.
    assert all(not e.get("commission") for e in ex if e["action"] == "put_opened" and e.get("broker_order_id") != oid)
    camp = next(c for c in cf.campaigns(ex) if c["ticker"] == "EEM")
    assert camp["commission_total"] == 3.96
    # Idempotent: the next ingestion run changes nothing.
    assert ti.fee_corrections(feed, ex) == []


def test_ingestion_records_fees_as_it_runs(eem):  # noqa: F811
    broker = RollBroker()
    rec = _place(broker)
    broker.fill(rec["order_id"], 3, 1.64, 1.83)
    import csp_roll
    csp_roll.run(NOW.replace(minute=1), client=broker)
    oid = rec["order_id"]
    feed = [_txn("T1", oid, [_opt("EEM   261211P00059500", 3, 1.64, "CLOSING")], 1.98, itemized=False),
            _txn("T2", oid, [_opt("EEM   261218P00058500", -3, 1.83, "OPENING")], 1.98, itemized=False)]
    rep = ti.run_ingestion(feed=feed)
    assert rep["fees_recorded"] == 4
    assert ti.run_ingestion(feed=feed)["fees_recorded"] == 0
    raw = log.load_state()["executions"]
    assert [e["changes"] for e in raw if e["action"] == "txn_correction"].count({"commission": 0.66}) == 3
