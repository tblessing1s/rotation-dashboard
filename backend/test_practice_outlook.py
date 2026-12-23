"""Day Trader's combined direction and cap."""
from __future__ import annotations

import random
from datetime import datetime

import practice_charts as pc
import practice_outlook as po
import practice_patterns as pp
import practice_signals as sg
import practice_trading as pt

M5 = 300_000
T0 = int(datetime(2026, 12, 22, 9, 30, tzinfo=pt.ET).timestamp() * 1000)
KW = dict(minutes=5, futures=True, tz=pt.ET, tick=0.25, cost=0.9)


def bar(i, o, c, h=None, l=None, v=100.0, t0=T0):  # noqa: E741
    return {"t": t0 + i * M5, "o": o, "c": c, "h": max(o, c) + .5 if h is None else h,
            "l": min(o, c) - .5 if l is None else l, "v": v}


def lines(rows):
    return pc.add_lines([dict(r) for r in rows], "5", True)


def rising(n=40):
    return [bar(i, 1000 + i, 1001 + i) for i in range(n)]


def combined(rows, levels=()):
    rows, now = lines(rows), rows[-1]["t"] + M5
    return po.read(rows, sg.read(rows, now_ms=now, **KW), pp.read(rows, now_ms=now, **KW), list(levels), now_ms=now, **KW)


def lv(**kw):
    return [{"label": k.replace("_", " "), "price": v} for k, v in kw.items()]


def test_cap_is_the_nearest_cluster_and_names_what_is_there():
    c = po.caps(100, 4, vwap=95, levels=lv(Prev_high=110, Night_high=111.5, Prev_low=80), fib=None, usual=None)
    assert c["up"] == {"price": 110, "far": 111.5, "room": 10, "names": ["Prev high", "Night high"],
                       "kinds": 2}
    assert c["down"]["price"] == 95 and c["down"]["names"] == ["VWAP"]


def test_one_high_seen_twice_is_one_level():
    fib = {"up": True, "from": 80, "to": 110, "levels": []}
    c = po.caps(100, 4, vwap=None, levels=lv(Night_high=110), fib=fib, usual=None)["up"]
    assert (c["names"], c["kinds"]) == (["Night high", "Swing high"], 1)


def test_no_level_ahead_is_no_cap():
    assert po.caps(100, 4, vwap=95, levels=[], fib=None, usual=None)["up"] is None


def test_a_high_made_just_now_is_not_a_cap_but_an_older_one_is():
    fib = {"up": True, "from": 80, "to": 101, "levels": []}
    kw = dict(vwap=None, levels=lv(Night_high=101), usual=None, fib=fib)
    assert po.caps(100, 4, recent=[bar(0, 100, 100, h=101, l=99)], **kw)["up"] is None
    assert po.caps(100, 4, recent=[bar(0, 100, 100, h=100.5, l=99)], **kw)["up"]["names"] == ["Night high", "Swing high"]


def test_usual_range_needs_finished_days_and_skips_the_first():
    rows, days = [], []
    for d, size in enumerate((50, 10, 20, 4)):
        rows.append(bar(d, 100, 100, h=100 + size, l=100))
        days.append(d)
    u = po.usual_range(rows, days)
    assert u == {"low": 100, "high": 104, "size": 15}
    assert po.caps(103, 1, vwap=None, levels=[], fib=None, usual=u)["up"]["price"] == 115
    assert po.usual_range(rows[:3], days[:3]) is None


def test_votes_count_what_backs_the_direction():
    r = combined(rising(), lv(Prev_close=900))
    by = {v["id"]: v["up"] for v in r["votes"]}
    assert by == {"vwap": True, "cross": True, "slope": True, "volume": True, "pattern": None, "close": True}
    assert (r["up"], r["down"]) == (5, 0)
    assert {v["id"]: v["up"] for v in combined([{**b, "v": None} for b in rising()])["votes"]}["volume"] is None


def test_target_stops_short_of_the_cap_only_when_it_still_pays():
    price = rising()[-1]["c"]                       # stop 3, target 6
    r = combined(rising(), lv(Prev_high=price + 5))
    assert r["room"] == "some" and r["exits"] == {"stop": 3, "target": 4.75, "before_cap": True}
    r = combined(rising(), lv(Prev_high=price + 2))
    assert r["room"] == "tight" and r["exits"]["target"] == 6 and not r["exits"]["before_cap"]
    assert combined(rising(), lv(Prev_high=price + 40))["exits"]["target"] == 6


def test_history_counts_a_turn_and_a_break(monkeypatch):
    monkeypatch.setattr(po, "_at", lambda rows, days, atr, i, **k: {
        "up": {"price": 1045, "far": 1045, "room": 1045 - rows[i]["c"], "names": ["x"], "kinds": 2} if rows[i]["c"] < 1044 else None,
        "down": None})
    base = rising(44)
    kw = {**KW, "known": True}

    def run(*more):
        rows = lines(base + list(more))
        return po.history(rows, now_ms=rows[-1]["t"] + M5, **kw)
    assert run() == {"caps": 0, "reached": 0, "turned": 0, "broke": 0, "joined": {"turned": 0, "broke": 0}}
    turn = run(bar(44, 1044, 1044.8), bar(45, 1044.8, 1042))
    assert (turn["reached"], turn["turned"], turn["broke"], turn["joined"]) == (1, 1, 0, {"turned": 1, "broke": 0})
    through = run(bar(44, 1044, 1044.8), bar(45, 1044.8, 1048))
    assert (through["reached"], through["turned"], through["broke"]) == (1, 0, 1)


def test_history_only_knows_what_was_known_then():
    rnd, closes = random.Random(7), [1000.0]
    for _ in range(400):
        closes.append(closes[-1] + rnd.gauss(0, 1.5))
    rows = lines([bar(i, closes[i], closes[i + 1]) for i in range(400)])
    atr, days = sg._atr(rows), sg._sessions(rows, True, pt.ET)
    kw = dict(minutes=5, futures=True, tz=pt.ET, known=True)
    for i in range(30, 400, 37):
        assert po._at(rows, days, atr, i, **kw) == po._at(rows[:i + 1], days[:i + 1], atr[:i + 1], i, **kw)
    h = po.history(rows, now_ms=rows[-1]["t"] + M5, **{**KW, "known": True})
    assert h["caps"] >= h["reached"] >= h["turned"] + h["broke"] and h["reached"] > 3


def test_chart_answer_carries_it_and_replays_once_per_candle(monkeypatch):
    calls = []
    monkeypatch.setattr(pc.config, "demo_enabled", lambda: False)
    monkeypatch.setattr(pc, "_history", lambda *a: rising())
    monkeypatch.setattr(po, "history", lambda *a, **k: calls.append(1) or {"caps": 0, "reached": 0, "turned": 0, "broke": 0})
    pc._cap_history.clear()
    out = [pc.candles("SPY", "5")["outlook"] for _ in range(3)]
    assert out[0]["up"] >= 3 and out[0]["history"]["reached"] == 0 and len(calls) == 1
    pc._cap_history.clear()


def test_too_few_candles():
    assert combined(rising(10)) is None
