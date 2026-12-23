"""Play-money micro futures: fills, fees, shorts, stops, margin and contract months."""
from __future__ import annotations

import time
from datetime import date, datetime

import pytest

import accounts
import config
import data_handler
import practice_futures as pf
import practice_journal
import practice_trading as pt

MES = "/MESH27"
TAG = pf._tag


class Quotes:
    def __init__(self):
        self.q = {}
        self.set(7000.0)

    def set(self, last, contract=MES, age=0, half=0.125):
        pf._cache.clear()
        self.q[contract] = {"last": last, "bid": last - half, "ask": last + half,
                            "quoteTimeMs": (time.time() - age) * 1000}

    def get_quotes(self, symbols):
        return {s: self.q.get(s) for s in symbols}


@pytest.fixture
def market(tmp_path, monkeypatch):
    client = Quotes()
    monkeypatch.setenv("CFM_PRACTICE_WATCH", "0")
    monkeypatch.setenv("CFM_PRACTICE_STREAM", "0")
    monkeypatch.setattr(pt, "STORE_DIR", str(tmp_path / "practice"))
    monkeypatch.setattr(config, "demo_enabled", lambda: False)
    monkeypatch.setattr(accounts, "active_id", lambda: "primary")
    monkeypatch.setattr(accounts, "scheduled_ids", lambda: ["primary"])
    monkeypatch.setattr(data_handler, "client", lambda: client)
    monkeypatch.setattr(data_handler, "latest_quotes", lambda s: {})
    monkeypatch.setattr(pt, "_now", lambda: datetime(2026, 12, 22, 11, 0, tzinfo=pt.ET))
    monkeypatch.setattr(pf, "_tag", lambda filled: None)      # it starts a thread
    yield client
    pf._cache.clear()


def test_front_contract_moves_on_the_monday_of_expiration_week():
    assert pf.front_contract("MES", date(2026, 12, 13)) == "/MESZ26"
    assert pf.front_contract("MES", date(2026, 12, 14)) == MES   # expires Fri Dec 18
    assert pf.front_contract("MNQ", date(2027, 3, 14)) == "/MNQH27"
    assert pf.front_contract("MNQ", date(2027, 3, 15)) == "/MNQM27"


@pytest.mark.parametrize("day,hour,is_open", [
    (22, 3, True), (22, 17, False), (22, 18, True),      # Tuesday
    (25, 16, True), (25, 17, False), (26, 12, False),    # Friday, Saturday
    (27, 17, False), (27, 18, True)])                    # Sunday
def test_hours(day, hour, is_open):
    assert pf.is_open(datetime(2026, 12, day, hour, 0, tzinfo=pt.ET)) is is_open


def test_long_round_trip_after_fees(market):
    pf.order("buy", "MES", 2)                 # 7000.125
    market.set(7010.0)
    pf.order("sell", "MES", 2)                # 7009.875
    v = pf.view()
    assert v["positions"] == []
    assert v["fills"][0]["pnl"] == 9.75 * 5 * 2 - 4 * 2.25 == 88.5
    assert v["cash"] == 10_088.5 and v["fees"] == 9.0
    s = pt.view()
    assert (s["total"], s["realized_today"], s["wins"]) == (10_088.5, 88.5, 1)


def test_short_profits_when_price_falls(market):
    pf.order("sell", "MES", 1)                # 6999.875
    market.set(6990.0)
    p = pf.view()["positions"][0]
    assert (p["qty"], p["pnl"]) == (-1, 49.38)
    pf.order("buy", "MES", 1)                 # 6990.125
    assert pf.view()["fills"][0]["pnl"] == 9.75 * 5 - 4.5


def test_a_bigger_opposite_order_flips_and_drops_the_old_stop(market):
    pf.order("buy", "MES", 1, stop_points=5)
    pf.order("sell", "MES", 2)
    p = pf.view()["positions"][0]
    assert (p["qty"], p["avg"], p["stop"]) == (-1, 6999.875, None)


def test_stop_slips_to_the_market_on_a_gap(market):
    pf.order("buy", "MES", 1, stop_points=5, target_points=10)
    assert pf.view()["positions"][0]["stop"] == 6995.125
    market.set(6996.0)
    assert pf.view()["positions"]
    market.set(6980.0)
    v = pf.view()
    assert v["positions"] == []
    assert (v["fills"][0]["reason"], v["fills"][0]["price"]) == ("stop", 6979.875)
    pf.view()
    assert pf.view()["fill_count"] == 2


def test_target_fills_at_its_price_for_a_short(market):
    pf.order("sell", "MES", 1, stop_points=5, target_points=10)
    market.set(6980.0)
    f = pf.view()["fills"][0]
    assert (f["reason"], f["price"]) == ("target", 6989.875)


def test_the_watcher_check_fills_a_stop_with_no_screen_open(market):
    pf.order("buy", "MES", 1, stop_points=5)
    assert pf._check_all() is True
    market.set(6990.0)
    assert pf._check_all() is False


def test_the_watcher_stops_itself_once_flat(market, monkeypatch):
    monkeypatch.setenv("CFM_PRACTICE_WATCH", "1")
    monkeypatch.setattr(pf, "WATCH_SECONDS", 0.01)
    pf.order("buy", "MES", 1, stop_points=5)
    t = pf._watcher
    assert t.is_alive()
    market.set(6990.0)
    t.join(5)
    assert not t.is_alive() and pf._watcher is None
    assert pt._load()["futures"][-1]["reason"] == "stop"


def test_close_only_never_opens_a_trade(market):
    with pytest.raises(ValueError, match="already closed"):
        pf.order("sell", "MES", 1, close_only=True)
    pf.order("buy", "MES", 1)
    assert pf.order("sell", "MES", 5, close_only=True)["qty"] == 1


def test_deposit_limits_size_and_share_buying(market):
    with pytest.raises(ValueError, match="Not enough practice cash"):
        pf.order("buy", "MES", 4)
    assert pf.view()["fill_count"] == 0
    pf.order("buy", "MES", 3)                 # ties up 8,400 of 10,000
    market.q["SPY"] = {"last": 700.0, "bid": 700.0, "ask": 700.0, "quoteTimeMs": time.time() * 1000}
    with pytest.raises(ValueError, match="You can afford 2"):
        pt.order("buy", "SPY", 3)


def test_account_is_closed_out_when_the_deposit_is_gone(market):
    pf.order("buy", "MES", 3)
    market.set(6580.0)                        # about -6,300
    v = pf.view()
    assert v["positions"] == [] and v["fills"][0]["reason"] == "margin"
    assert v["cash"] > 0


def test_position_closes_on_its_own_contract_at_roll(market, monkeypatch):
    pf.order("buy", "MES", 1)
    monkeypatch.setattr(pt, "_now", lambda: datetime(2027, 3, 15, 11, 0, tzinfo=pt.ET))
    market.set(7100.0, contract="/MESM27")
    v = pf.view()
    assert (v["fills"][0]["contract"], v["fills"][0]["reason"]) == (MES, "roll")
    assert v["fills"][0]["price"] == 6999.875


def test_no_fill_and_no_stop_on_a_stale_price(market):
    pf.order("buy", "MES", 1, stop_points=5)
    market.set(6000.0, age=600)
    assert pf.view()["positions"]
    with pytest.raises(ValueError, match="No live price"):
        pf.order("sell", "MES", 1)


def test_bad_input_closed_market_and_retry(market, monkeypatch):
    for bad in (0, 1.5, True, "1", None):
        with pytest.raises(ValueError, match="whole number"):
            pf.order("buy", "MES", bad)
    for bad in ("x", -1, float("nan"), 0):
        with pytest.raises(ValueError, match="stop must"):
            pf.order("buy", "MES", 1, stop_points=bad)
    with pytest.raises(ValueError, match="choose one"):
        pf.order("buy", "ES", 1)
    a = pf.order("buy", "MES", 1, client_id="x")
    assert pf.order("buy", "MES", 1, client_id="x") == a
    assert pf.view()["fill_count"] == 1
    monkeypatch.setattr(pf, "is_open", lambda now=None: False)
    with pytest.raises(ValueError, match="closed right now"):
        pf.order("buy", "MES", 1)


def test_reset_archives_a_futures_only_game(market):
    pf.order("buy", "MES", 1)
    pt.reset()
    assert pf.view()["positions"] == [] and pt.view()["past_games"] == 1


@pytest.mark.parametrize("root,contract,move,tick,made", [("M2K", "/M2KH27", 4.0, 0.1, 20.0), ("MYM", "/MYMH27", 40.0, 1.0, 20.0)])
def test_russell_and_dow(market, root, contract, move, tick, made):
    assert pf.front_contract(root, date(2026, 12, 22)) == contract and pf.current_contract(root) == contract
    market.set(2500.0, contract=contract, half=tick)
    pf.order("buy", root, 1, stop_points=move, target_points=move)
    p = pf.view()["positions"][0]
    assert (p["root"], p["stop"], p["target"]) == (root, pytest.approx(2500 + tick - move), pytest.approx(2500 + tick + move))
    market.set(2500 + move + 5 * tick, contract=contract, half=tick)
    f = pf.view()["fills"][0]
    assert (f["reason"], f["pnl"]) == ("target", made - 2 * pf.FEE)


def test_points_snap_cleanly_to_a_tenth():
    assert pf._points("4.3", 0.1, "stop") == 4.3


# --- entries that wait for a price -----------------------------------------
def wait_for(side="buy", price=6990, stop=5, target=10, **kw):
    return pf.place_entry(side, kw.pop("root", "MES"), kw.pop("qty", 1), price, stop, target, **kw)


def test_set_and_forget_gets_in_and_out_with_no_screen_open(market):
    w = wait_for(client_id="a")
    assert (w["kind"], pf._check_all()) == ("limit", True)
    assert pf.view()["positions"] == []
    market.set(6989.5)                                      # ask 6989.625
    assert pf._check_all()
    p = pf.view()["positions"][0]
    assert (p["avg"], p["stop"], p["target"]) == (6990, 6985, 7000)
    market.set(7001.0)
    assert not pf._check_all()
    v = pf.view()
    assert [f["reason"] for f in v["fills"]] == ["target", "entry"]
    assert (v["fills"][0]["pnl"], v["waiting"]) == (10 * 5 - 4.5, [])


@pytest.mark.parametrize("side,price,through,filled,stop", [
    ("buy", 7010, 7012.0, 7012.125, 7007.125),             # a breakout slips, and its stop moves with it
    ("sell", 6990, 6988.0, 6987.875, 6992.875),
    ("sell", 7010, 7012.0, 7010, 7015)])                   # a limit fills at its own price
def test_each_kind_of_entry(market, side, price, through, filled, stop):
    wait_for(side, price)
    assert pf.view()["positions"] == []
    market.set(through)
    p = pf.view()["positions"][0]
    assert (p["avg"], p["stop"], p["qty"]) == (filled, stop, 1 if side == "buy" else -1)


def test_a_stale_price_never_fills_an_entry(market):
    wait_for()
    market.set(6980, age=120)
    assert (pf.view()["positions"], len(pf.view()["waiting"])) == ([], 1)


def test_an_unfilled_entry_ends_at_five(market, monkeypatch):
    wait_for()
    monkeypatch.setattr(pt, "_now", lambda: datetime(2026, 12, 22, 17, 1, tzinfo=pt.ET))
    market.set(6980)
    assert not pf._check_all()
    v = pf.view()
    assert (v["waiting"], v["fills"], v["entry_ended"]["why"]) == ([], [], "expired")


def test_an_evening_entry_lasts_until_the_next_afternoon():
    assert pf._day_end(datetime(2026, 12, 22, 19, 0, tzinfo=pt.ET)) == datetime(2026, 12, 23, 17, 0, tzinfo=pt.ET)


def test_an_entry_ends_when_its_month_does(market, monkeypatch):
    monkeypatch.setattr(pt, "_now", lambda: datetime(2027, 3, 14, 19, 0, tzinfo=pt.ET))
    wait_for()
    monkeypatch.setattr(pt, "_now", lambda: datetime(2027, 3, 15, 1, 0, tzinfo=pt.ET))
    market.set(6989)
    v = pf.view()
    assert (v["fills"], v["entry_ended"]["why"]) == ([], "roll")


def test_cash_spent_while_waiting_ends_the_entry(market):
    market.set(20000.0, "/MNQH27")
    wait_for(qty=2)                                         # about $5,600
    pf.order("buy", "MNQ", 2)                               # about $8,000 of the $10,000
    market.set(6989)
    v = pf.view()
    assert (v["entry_ended"]["why"], v["waiting"], len(v["fills"])) == ("cash", [], 1)
    with pytest.raises(ValueError, match="Not enough"):
        wait_for(qty=2, price=6980)


def test_cancel_retry_and_one_trade_per_contract(market):
    first = wait_for(client_id="a")
    assert wait_for(client_id="a") == first                 # a retry
    with pytest.raises(ValueError, match="already have a MES entry"):
        wait_for(client_id="b")
    with pytest.raises(ValueError, match="entry waiting"):
        pf.order("sell", "MES", 1)
    pf.cancel_entry("a")
    with pytest.raises(ValueError, match="isn't waiting"):
        pf.cancel_entry("a")
    market.set(6980)
    assert pf.view()["fills"] == []
    pf.order("buy", "MES", 1)
    assert pf.view()["entry_ended"] is None
    with pytest.raises(ValueError, match="trade open"):
        wait_for()


@pytest.mark.parametrize("kw,words", [
    ({"stop": None}, "stop and a target"), ({"target": ""}, "stop and a target"), ({"price": "x"}, "number"),
    ({"price": float("nan")}, "number"), ({"price": 699}, "too far"), ({"qty": 0}, "whole number")])
def test_bad_entries(market, kw, words):
    with pytest.raises(ValueError, match=words):
        wait_for(**kw)
    assert pf.view()["waiting"] == []


def test_a_filled_entry_is_tagged_for_the_journal(market, monkeypatch):
    import threading
    seen, done = [], threading.Event()
    monkeypatch.setattr(pf, "_tag", TAG)
    monkeypatch.setattr(practice_journal, "capture", lambda *a: (seen.append(a), done.set()))
    wait_for(client_id="a", frame="1")
    market.set(6989)
    pf.view()
    assert done.wait(5) and seen == [("futures", "a", "MES", "1")]


def test_starting_over_drops_a_waiting_entry(market):
    wait_for()
    pt.reset()
    market.set(6980)
    assert (pf.view()["waiting"], pf.view()["fills"]) == ([], [])
