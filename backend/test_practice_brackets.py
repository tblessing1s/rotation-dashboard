"""Practice shares: stops, targets and buys that wait for a price."""
from __future__ import annotations

from datetime import datetime

import pytest
from flask import Flask

import accounts
import practice_brackets as pb
import practice_futures as pf
import practice_trading as pt
from test_practice_trading import market as _shares_market  # noqa: F401


@pytest.fixture
def market(_shares_market, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CFM_PRACTICE_WATCH", "0")
    monkeypatch.setenv("CFM_PRACTICE_STREAM", "0")
    monkeypatch.setattr(accounts, "scheduled_ids", lambda: ["primary"])
    monkeypatch.setattr(pf, "_tag", lambda *a: tagged.append(a))
    monkeypatch.setattr(pf, "QUOTE_CACHE_SECONDS", -1)
    tagged = _shares_market.tagged = []
    pb._cache.clear()
    return _shares_market


def clock(monkeypatch, *at):
    monkeypatch.setattr(pt, "_now", lambda: datetime(*at, tzinfo=pt.ET))


def pos():
    return pt.view()["positions"][0]


def wait_for(price=99, stop=1, target=2, shares=10, **kw):
    return pb.place_entry("SPY", shares, price, stop, target, **kw)


def test_a_buy_with_exits_sells_itself_with_no_screen_open(market):
    pt.order("buy", "SPY", 10, stop_away="1", target_away="2")          # filled at 100.05
    assert (pos()["stop"], pos()["target"]) == (99.05, 102.05)
    assert pf._check_all()                                               # the watcher keeps going
    market.set("SPY", 103)
    assert not pf._check_all()
    v = pt.view()
    assert (v["positions"], v["trades"][0]["reason"], v["trades"][0]["price"], v["trades"][0]["pnl"]) == ([], "target", 102.05, 20)
    assert pt._load()["share_protect"] == {}


def test_a_stop_sells_everything_and_slips_on_a_gap(market):
    pt.order("buy", "SPY", 10, stop_away=1)
    pt.order("buy", "SPY", 5)                                            # blank keeps the stop
    market.set("SPY", 95)
    t = pt.view()["trades"][0]
    assert (t["reason"], t["shares"], t["price"]) == ("stop", 15, 94.95)


def test_nothing_sells_on_a_stale_price_or_a_closed_market(market, monkeypatch):
    pt.order("buy", "SPY", 10, stop_away=1)
    market.set("SPY", 90, age=900)
    assert pos()["shares"] == 10
    market.set("SPY", 90)
    clock(monkeypatch, 2026, 12, 22, 17, 0)
    assert pos()["shares"] == 10
    clock(monkeypatch, 2026, 12, 23, 9, 31)
    assert pt.view()["positions"] == []


def test_exits_on_shares_already_held(market):
    pt.order("buy", "SPY", 10)
    assert pb.set_exits("spy", 99, "") == {"stop": 99, "target": None}
    assert (pos()["stop"], pos()["target"]) == (99, None)
    for bad, words in (((100, None), "below"), ((None, 100), "above"), (("x", None), "dollar"), ((-1, None), "at least")):
        with pytest.raises(ValueError, match=words):
            pb.set_exits("SPY", *bad)
    pb.set_exits("SPY", "", None)
    assert pos()["stop"] is None and not pf._check_all()
    pb.set_exits("SPY", 99, 105)
    pt.order("sell", "SPY", 4)
    assert pos()["stop"] == 99                                           # still there after a part sale
    pt.order("sell", "SPY", 6)
    pt.order("buy", "SPY", 1)
    assert pos()["stop"] is None                                         # a new trade starts clean
    with pytest.raises(ValueError, match="No price"):
        pb.set_exits("QQQ", 1, None)


def test_a_waiting_buy_gets_in_and_out(market):
    w = wait_for(client_id="a", frame="1")
    assert w["kind"] == "limit" and pf._check_all() and pt.view()["positions"] == []
    market.set("SPY", 98.5)
    assert pf._check_all()
    assert (pos()["avg_cost"], pos()["stop"], pos()["target"]) == (99, 98, 101)
    assert market.tagged == [("shares", [("a", "SPY", "1")])]
    market.set("SPY", 97)
    assert not pf._check_all()
    assert [t["reason"] for t in pt.view()["trades"]] == ["stop", "entry"]


def test_a_breakout_buy_fills_at_the_market(market):
    assert wait_for(101)["kind"] == "stop"
    assert pt.view()["positions"] == []
    market.set("SPY", 101.5)
    assert (pos()["avg_cost"], pos()["stop"]) == (101.55, 100.55)


def test_a_waiting_buy_ends_at_the_close(market, monkeypatch):
    clock(monkeypatch, 2026, 12, 24, 11, 0)                              # an early close
    assert wait_for()["until"].startswith("2026-12-24T13:00")
    clock(monkeypatch, 2026, 12, 24, 13, 0)
    market.set("SPY", 98)
    v = pt.view()
    assert (v["waiting"], v["trades"], v["entry_ended"]["why"]) == ([], [], "expired")


def test_a_waiting_buy_ends_when_the_cash_is_gone(market):
    market.set("QQQ", 100)
    wait_for(shares=60)
    pt.order("buy", "QQQ", 60)
    market.set("SPY", 98)
    assert pt.view()["entry_ended"]["why"] == "cash"
    with pytest.raises(ValueError, match="free practice cash"):
        wait_for(97, shares=60)


def test_one_trade_per_ticker_retry_and_cancel(market):
    first = wait_for(client_id="a")
    assert wait_for(client_id="a") == first
    with pytest.raises(ValueError, match="already have"):
        wait_for(client_id="b")
    with pytest.raises(ValueError, match="entry waiting"):
        pt.order("buy", "SPY", 1)
    pb.cancel_entry("a")
    with pytest.raises(ValueError, match="isn't waiting"):
        pb.cancel_entry("a")
    pt.order("buy", "SPY", 1)
    with pytest.raises(ValueError, match="already hold"):
        wait_for()


@pytest.mark.parametrize("kw,words", [
    ({"stop": ""}, "stop and a target"), ({"target": None}, "stop and a target"), ({"price": None}, "entry price"),
    ({"price": 10}, "too far|share price"), ({"stop": 99}, "share price"), ({"shares": 0}, "whole number")])
def test_bad_entries(market, kw, words):
    with pytest.raises(ValueError, match=words):
        wait_for(**kw)


def test_closed_market_refuses_a_new_entry(market, monkeypatch):
    clock(monkeypatch, 2026, 12, 22, 17, 0)
    with pytest.raises(ValueError, match="closed"):
        wait_for()


def test_starting_over_clears_it_all(market):
    wait_for()
    pt.reset()
    assert (pt.view()["waiting"], pb.active(pt._load())) == ([], [])


def test_routes(market):
    from blueprints.practice_bp import practice_bp
    app = Flask(__name__)
    app.register_blueprint(practice_bp)
    c = app.test_client()
    order = {"side": "buy", "ticker": "SPY", "shares": 1, "entry_price": 99, "stop_away": 1, "target_away": 1, "client_id": "z"}
    assert c.post("/api/practice/order", json=order).get_json()["waiting"]["price"] == 99
    assert c.post("/api/practice/order", json={**order, "side": "sell"}).status_code == 400
    assert c.post("/api/practice/cancel", json={"id": "z"}).status_code == 200
    assert c.post("/api/practice/cancel", json={"id": "z"}).status_code == 400
    c.post("/api/practice/order", json={**order, "entry_price": "", "client_id": "y"})
    assert c.get("/api/practice").get_json()["positions"][0]["stop"] == 99.05
    assert c.post("/api/practice/exits", json={"ticker": "SPY", "stop": 98}).get_json() == {"stop": 98, "target": None}
    assert c.post("/api/practice/exits", json={"ticker": "SPY", "stop": 200}).status_code == 400
