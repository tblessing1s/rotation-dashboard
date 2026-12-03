"""flywheel_nudges — the cash-ready push and the expiry-day plan (no authority)."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import flywheel_nudges as fn  # noqa: E402

THU, FRI = date(2026, 12, 3), date(2026, 12, 4)


def test_cash_ready_pushes_once_on_the_crossing():
    rec, push = fn.cash_ready_step(None, fund="IWM", secured=0, busy=False, today=THU)
    assert not push and rec["armed"]
    rec, push = fn.cash_ready_step(rec, fund="IWM", secured=1, busy=False, today=THU)   # the paycheck lands
    assert push and rec["since"] == THU.isoformat()
    rec, push = fn.cash_ready_step(rec, fund="IWM", secured=2, busy=False, today=FRI)   # still ready: quiet
    assert not push and rec["since"] == THU.isoformat()
    rec, push = fn.cash_ready_step(rec, fund="IWM", secured=1, busy=True, today=FRI)    # a put was sold: re-arm
    assert not push and rec["armed"]
    rec, push = fn.cash_ready_step(rec, fund="IWM", secured=1, busy=False, today=FRI)
    assert push
    # The next block's fund changed: a fresh crossing for the new fund.
    _, push = fn.cash_ready_step(rec, fund="SPY", secured=1, busy=False, today=FRI)
    assert push


def test_check_cash_ready_stores_and_pushes(monkeypatch):
    import csp_flywheel as cf
    import fund_deck
    import index_metrics
    import logging_handler as log
    import notifier
    store = {"metadata": {}, "executions": []}
    monkeypatch.setattr(log, "load_state", lambda: store)
    monkeypatch.setattr(log, "mutate_state", lambda f: f(store))
    monkeypatch.setattr(index_metrics, "live", lambda st: {"next_block": {"target": "IWM"},
                                                           "funds": {"IWM": {"price": 220.0}}})
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st=None: [{"funds": [{"ticker": "IWM"}]}])
    cash = {"v": 10000.0}
    monkeypatch.setattr(cf, "cash_for", lambda st, camps=None: {"spendable": cash["v"]})
    sent = []
    monkeypatch.setattr(notifier, "dispatch", lambda a, s=None: sent.append(a))
    assert fn.check_cash_ready(THU) is None and store["metadata"][fn.KEY]["armed"]
    cash["v"] = 23000.0
    r = fn.check_cash_ready(THU)
    assert r["message"] == "Your cash now secures 1 IWM put" and sent[0][0]["type"] == "INDEX_CASH_READY"
    assert fn.check_cash_ready(THU) is None and len(sent) == 1


CAMP = {"ticker": "IWM", "status": "open", "net_premium": 300.0,
        "open_put": {"strike": 220.0, "expiration": "2026-12-04", "contracts": 2}}


def test_expiry_plan_reads_the_last_two_days():
    plan = lambda spot, today=THU: fn.expiry_plan(camps=[CAMP], prices={"IWM": spot},  # noqa: E731
                                                 blocks_owned={"IWM": 3}, today=today)
    (a,) = plan(216.0)
    assert a["likely"] == "assigned" and a["title"] == "IWM 220 put: likely ASSIGNED tomorrow"
    assert a["if_assigned"]["blocks_after"] == 5 and a["if_assigned"]["basis"] == 218.5
    assert any("+200 shares → 5 IWM blocks" in x for x in a["lines"])
    (e,) = plan(226.0, FRI)
    assert e["likely"] == "expires" and "today" in e["title"] and e["if_expires"]["cash_freed"] == 44000.0
    (c,) = plan(221.5)
    assert c["likely"] == "close" and len(c["lines"]) == 3
    assert plan(216.0, date(2026, 12, 2)) == []                     # Wednesday: not yet
    cards = fn.expiry_cards([a])
    assert cards[0]["kind"] == "expiry" and cards[0]["urgent"]


def test_expiry_plan_keeps_the_ticker_case():
    (a,) = fn.expiry_plan(camps=[CAMP], prices={"IWM": 216.0}, blocks_owned={"IWM": 3}, today=THU)
    assert "Monday: sell 2 first calls on the new IWM blocks." in a["lines"][1]
