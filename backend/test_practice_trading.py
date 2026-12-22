"""Practice trading (play money): fills, derivation, refusals and isolation."""
from __future__ import annotations

import json
import time
from datetime import datetime

import pytest

import accounts
import config
import data_handler
import practice_trading as pt


class Quotes:
    """Read-only on purpose: any order call on it would be an AttributeError."""

    def __init__(self):
        self.q = {}
        self.set("SPY", 100.0)

    def set(self, ticker, last, spread=0.1, age=0):
        self.q[ticker] = {"last": last, "bid": last - spread / 2, "ask": last + spread / 2,
                          "quoteTimeMs": (time.time() - age) * 1000}

    def get_quotes(self, tickers):
        return {t: self.q.get(t) for t in tickers}


@pytest.fixture
def market(tmp_path, monkeypatch):
    client = Quotes()
    monkeypatch.setattr(pt, "STORE_DIR", str(tmp_path / "practice"))
    monkeypatch.setattr(config, "demo_enabled", lambda: False)
    monkeypatch.setattr(accounts, "active_id", lambda: "primary")
    monkeypatch.setattr(data_handler, "client", lambda: client)
    monkeypatch.setattr(data_handler, "latest_quotes", lambda s: {})
    monkeypatch.setattr(pt, "_now", lambda: datetime(2026, 12, 22, 11, 0, tzinfo=pt.ET))
    return client


def test_buy_at_the_ask_sell_at_the_bid(market):
    assert pt.order("buy", "spy", 10)["price"] == 100.05
    market.set("SPY", 110.0)
    assert pt.order("sell", "SPY", 10)["price"] == 109.95
    v = pt.view()
    assert v["positions"] == []
    assert v["cash"] == v["total"] == 10_099.0
    assert v["pnl"] == v["realized_today"] == 99.0
    assert (v["sales"], v["wins"]) == (1, 1)


def test_average_cost_across_buys_and_a_partial_sale(market):
    market.set("SPY", 100.0, spread=0)
    pt.order("buy", "SPY", 10)
    market.set("SPY", 120.0, spread=0)
    pt.order("buy", "SPY", 10)
    pt.order("sell", "SPY", 5)
    v = pt.view()
    p = v["positions"][0]
    assert (p["shares"], p["avg_cost"], p["pnl"]) == (15, 110.0, 150.0)
    assert v["trades"][0]["pnl"] == 50.0
    assert v["pnl"] == 200.0


def test_cannot_overspend_or_oversell(market):
    with pytest.raises(ValueError, match="You can afford 99"):
        pt.order("buy", "SPY", 100)
    with pytest.raises(ValueError, match="You hold 0"):
        pt.order("sell", "SPY", 1)
    assert pt.view()["trade_count"] == 0


@pytest.mark.parametrize("shares", [0, -5, 1.5, "10", True, None, pt.MAX_SHARES + 1])
def test_bad_share_counts_are_refused(market, shares):
    with pytest.raises(ValueError, match="whole number"):
        pt.order("buy", "SPY", shares)


@pytest.mark.parametrize("when,is_open", [
    ((2026, 12, 22, 9, 29), False), ((2026, 12, 22, 9, 30), True),
    ((2026, 12, 22, 16, 0), False), ((2026, 12, 24, 13, 0), False),   # early close
    ((2026, 12, 25, 11, 0), False), ((2026, 12, 26, 11, 0), False),   # holiday, Saturday
])
def test_market_hours(when, is_open):
    assert pt.market_open(datetime(*when, tzinfo=pt.ET)) is is_open


def test_closed_market_refuses(market, monkeypatch):
    monkeypatch.setattr(pt, "market_open", lambda now=None: False)
    with pytest.raises(ValueError, match="market is closed"):
        pt.order("buy", "SPY", 1)


def test_a_stale_or_fallback_price_is_shown_but_never_filled(market, monkeypatch):
    market.set("SPY", 100.0, age=900)
    with pytest.raises(ValueError, match="No live price"):
        pt.order("buy", "SPY", 1)
    monkeypatch.setattr(data_handler, "latest_quotes",
                        lambda s: {t: {"price": 50.0, "source": "cache"} for t in s})
    assert pt.view("IWM")["quotes"]["IWM"]["price"] == 50.0
    with pytest.raises(ValueError, match="No live price"):
        pt.order("buy", "IWM", 1)


def test_unknown_ticker(market):
    with pytest.raises(ValueError, match="No price found"):
        pt.order("buy", "ZZZZ", 1)
    with pytest.raises(ValueError, match="ticker"):
        pt.order("buy", "$SPX", 1)


def test_a_position_without_a_quote_is_held_at_cost_and_flagged(market):
    pt.order("buy", "SPY", 10)
    market.q.clear()
    v = pt.view()
    assert v["unpriced"] == ["SPY"]
    assert v["positions"][0]["pnl"] is None
    assert v["total"] == 10_000.0


def test_a_retry_does_not_trade_twice(market):
    a = pt.order("buy", "SPY", 1, "tap-1")
    assert pt.order("buy", "SPY", 1, "tap-1") == a
    assert pt.view()["trade_count"] == 1


def test_reset_keeps_the_old_game(market):
    pt.order("buy", "SPY", 1)
    pt.reset(25_000)
    v = pt.view()
    assert (v["cash"], v["trade_count"], v["past_games"]) == (25_000.0, 0, 1)
    with open(pt._path(), encoding="utf-8") as fh:
        assert len(json.load(fh)["past_games"][0]["trades"]) == 1
    for bad in (5, "lots", float("nan"), 1e9):
        with pytest.raises(ValueError):
            pt.reset(bad)


def test_each_account_has_its_own_game(market, monkeypatch):
    pt.order("buy", "SPY", 1)
    monkeypatch.setattr(accounts, "active_id", lambda: "ira")
    assert pt.view()["trade_count"] == 0


def test_demo_fills_any_time_in_its_own_file(market, monkeypatch):
    monkeypatch.setattr(config, "demo_enabled", lambda: True)
    monkeypatch.setattr(pt, "market_open", lambda now=None: False)
    monkeypatch.setattr(data_handler, "latest_quotes", lambda s: {t: {"price": 20.0} for t in s})
    assert pt.order("buy", "SPY", 1)["price"] == 20.0
    monkeypatch.setattr(config, "demo_enabled", lambda: False)
    assert pt.view()["trade_count"] == 0


def test_routes(market):
    from flask import Flask
    from blueprints.practice_bp import practice_bp
    app = Flask(__name__)
    app.register_blueprint(practice_bp)
    c = app.test_client()
    r = c.post("/api/practice/order", json={"side": "buy", "ticker": "SPY", "shares": 2})
    assert r.status_code == 200 and r.get_json()["trade"]["shares"] == 2
    assert c.get("/api/practice").get_json()["positions"][0]["ticker"] == "SPY"
    assert c.post("/api/practice/order", json={}).status_code == 400
    assert c.get("/api/practice?ticker=$$").status_code == 400
    assert c.post("/api/practice/reset", json={"starting_cash": 500}).status_code == 200
