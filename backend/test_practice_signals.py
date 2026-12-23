"""Day Trader direction and entries: the rules, and an honest replay of them."""
from __future__ import annotations

from datetime import datetime

import practice_charts as pc
import practice_signals as sg
import practice_trading as pt

T0 = int(datetime(2026, 12, 22, 9, 30, tzinfo=pt.ET).timestamp() * 1000)
M5 = 300_000


def bar(i, o, c, h=None, l=None, v=100.0):  # noqa: E741
    return {"t": T0 + i * M5, "o": o, "c": c, "h": max(o, c) + .5 if h is None else h,
            "l": min(o, c) - .5 if l is None else l, "v": v}


def trend(n=40, way=1):
    """A steady move of one point a candle: a direction but no pullback."""
    return [bar(i, 1000 + way * i, 1000 + way * (i + 1)) for i in range(n)]


def pullback(way=1):
    """The trend, two candles down to EMA 9, then a close back past the second one."""
    rows = trend(40, way)
    path = [rows[-1]["c"] - way * d for d in (0, 3, 4.5, 2)]
    return rows + [bar(40 + i, path[i], path[i + 1]) for i in range(3)]


def read(rows, futures=True, ahead=1, cost=0.0, **kw):
    rows = pc.add_lines([dict(r) for r in rows], "5", futures)
    return sg.read(rows, minutes=5, futures=futures, tick=0.25, cost=cost, tz=pt.ET,
                   now_ms=rows[-1]["t"] + ahead * M5, **kw)


def test_direction_needs_every_line_to_agree():
    assert read(trend())["direction"] == "up"
    assert read(trend(way=-1))["direction"] == "down"
    drop = trend() + [bar(40, 1040, 1016)]          # below VWAP, EMAs still up
    r = read(drop)
    assert r["direction"] == "mixed"
    assert [c["up"] for c in r["checks"]] == [False, True, True]


def test_no_vwap_is_judged_on_the_emas():
    r = read([{**b, "v": None} for b in trend()])
    assert r["direction"] == "up" and r["checks"][0]["up"] is None


def test_a_straight_run_is_not_an_entry_but_a_pullback_is():
    assert read(trend())["signals"] == []
    for way, side in ((1, "long"), (-1, "short")):
        r = read(pullback(way))
        assert r["setup"]["side"] == side and r["setup"]["result"] == "open"
        assert r["setup"]["target"] == r["setup"]["stop"] * 2
        assert r["setup"]["stop"] % 0.25 == 0


def test_the_forming_candle_never_signals():
    assert read(pullback(), ahead=0.5)["signals"] == []


def test_a_signal_never_changes_as_candles_arrive():
    rows = pullback() + [bar(43 + i, 1038 + i, 1039 + i) for i in range(12)]
    whole = [(s["t"], s["side"], s["price"], s["stop"]) for s in read(rows)["signals"]]
    assert whole
    for n in range(43, len(rows)):
        part = [(s["t"], s["side"], s["price"], s["stop"]) for s in read(rows[:n])["signals"]]
        assert part == whole[:len(part)]


def test_shares_never_show_a_short():
    r = read(pullback(-1), futures=False)
    assert r["direction"] == "down" and r["signals"] == []


def test_replay_counts_target_stop_and_costs():
    base = pullback()
    s = read(base)["setup"]
    win = base + [bar(43, s["price"], s["price"], h=s["price"] + s["target"], l=s["price"])]
    rec = read(win, cost=0.9)["record"]
    assert (rec["trades"], rec["targets"], rec["stops"]) == (1, 1, 0)
    assert rec["average"] == round(s["target"] - 0.9, 4)
    both = base + [bar(43, s["price"], s["price"], h=s["price"] + s["target"], l=s["price"] - s["stop"])]
    rec = read(both)["record"]
    assert (rec["targets"], rec["stops"], rec["average"]) == (0, 1, -s["stop"])


def test_replay_does_not_hold_into_the_next_session():
    base = pullback()
    price = base[-1]["c"]
    later = [{**bar(43, price + 100, price + 100), "t": T0 + 24 * 3_600_000}]
    s = read(base + later)["signals"][0]
    assert (s["result"], s["points"]) == ("time", 0)


def test_too_few_candles():
    assert read(trend(15)) is None


def test_chart_answer_carries_the_read(monkeypatch):
    monkeypatch.setattr(pc.config, "demo_enabled", lambda: False)
    monkeypatch.setattr(pc, "_history", lambda *a: pullback())
    r = pc.candles("SPY", "5")["read"]
    assert r["signals"][-1]["side"] == "long" and r["record"]["cost"] == 0
