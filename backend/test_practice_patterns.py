"""Day Trader levels, Fibonacci and patterns."""
from __future__ import annotations

from datetime import datetime, timedelta

import practice_charts as pc
import practice_patterns as pp
import practice_signals as sg
import practice_trading as pt

M5 = 300_000


def ms(day, hour, minute=0):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=pt.ET).timestamp() * 1000)


def bar(t, o, c, h=None, l=None):  # noqa: E741
    return {"t": t, "o": o, "c": c, "h": max(o, c) + .5 if h is None else h,
            "l": min(o, c) - .5 if l is None else l, "v": 100.0}


def span(start, end, price):
    return [bar(t, price, price) for t in range(start, end, M5)]


def series(*closes, start=None):
    start = start or ms(22, 9, 30)
    return [bar(start + i * M5, closes[max(0, i - 1)], c) for i, c in enumerate(closes)]


def lv(rows, futures=True, minutes=5):
    return {x["label"]: x["price"] for x in pp.levels(rows, minutes=minutes, futures=futures, tz=pt.ET)}


def found(rows):
    return [(p["i"], p["name"]) for p in pp.detect(rows, sg._atr(rows), len(rows))]


FLAT = [100.0, 100.4] * 10


def test_levels_use_regular_hours_and_the_night():
    rows = (span(ms(20, 18), ms(21, 9, 30), 90) + span(ms(21, 9, 30), ms(21, 16), 100)
            + span(ms(21, 16), ms(21, 17), 130) + span(ms(21, 18), ms(22, 9, 30), 110)
            + span(ms(22, 9, 30), ms(22, 11), 150))
    assert lv(rows) == {"Prev high": 100.5, "Prev low": 99.5, "Prev close": 100,
                        "Night high": 110.5, "Night low": 109.5, "Open high": 150.5, "Open low": 149.5}


def test_levels_after_6pm_belong_to_the_next_day():
    rows = span(ms(21, 9, 30), ms(21, 16), 100) + span(ms(21, 18), ms(21, 20), 105)
    assert lv(rows)["Prev close"] == 100 and lv(rows)["Night high"] == 105.5


def test_levels_need_the_whole_period():
    assert lv(span(ms(21, 11), ms(21, 16), 100) + span(ms(21, 19), ms(21, 20), 105)).keys() == {"Night high", "Night low"}
    assert lv(span(ms(21, 19), ms(21, 20), 105)) == {}


def test_shares_have_no_night_and_skip_the_weekend():
    rows = span(ms(18, 9, 30), ms(18, 16), 100) + span(ms(21, 9, 30), ms(21, 10), 120)
    assert lv(rows, futures=False) == {"Prev high": 100.5, "Prev low": 99.5, "Prev close": 100,
                                       "Open high": 120.5, "Open low": 119.5}


def test_opening_range_waits_until_it_is_over_and_is_not_on_15m():
    early = span(ms(21, 18), ms(22, 9, 30), 110) + span(ms(22, 9, 30), ms(22, 9, 45), 115)
    assert "Open high" not in lv(early)
    rows = early + span(ms(22, 9, 45), ms(22, 10, 30), 140)
    assert (lv(rows)["Open high"], lv(rows)["Open low"]) == (115.5, 114.5)
    assert "Open high" not in lv(rows, minutes=15)
    assert "Open high" not in lv(rows[-8:])             # the open isn't loaded


def test_last_week_is_on_15m_and_needs_the_whole_week():
    week = (span(ms(13, 18), ms(14, 12), 200) + span(ms(18, 10), ms(18, 12), 210)      # Sun night – Fri
            + span(ms(20, 18), ms(21, 12), 100))
    assert "Last week high" not in lv(week, minutes=15)
    rows = span(ms(11, 10), ms(11, 11), 300) + week
    out = lv(rows, minutes=15)
    assert (out["Last week high"], out["Last week low"]) == (210.5, 199.5)
    assert "Last week high" not in lv(rows)


def test_daily_levels():
    from datetime import date
    start = datetime(2025, 12, 1, 12, tzinfo=pt.ET)
    rows = []
    for k in range(388):
        d = start + timedelta(days=k)
        if d.weekday() < 5:
            rows.append(bar(int(d.timestamp() * 1000), k, k))
    at = {datetime.fromtimestamp(r["t"] / 1000, pt.ET).date(): r["c"] for r in rows}
    today = date(2026, 12, 23)                          # a Wednesday
    out = {x["label"]: x["price"] for x in pp.daily_levels(rows, today=today, tz=pt.ET)}
    assert out["Last week high"] == at[date(2026, 12, 18)] + .5 and out["Last week low"] == at[date(2026, 12, 14)] - .5
    assert out["Last month high"] == at[date(2026, 11, 30)] + .5 and out["Last month low"] == at[date(2026, 11, 2)] - .5
    assert out["52-week low"] == rows[-252]["l"]
    assert "52-week high" not in {x["label"] for x in pp.daily_levels(rows[-100:], today=today, tz=pt.ET)}
    assert pp.daily_levels([], today=today, tz=pt.ET) == []


def test_fibonacci_both_ways_and_none_when_flat():
    up = [bar(i * M5, 100 + i, 101 + i, h=101 + i, l=100 + i) for i in range(20)]
    f = pp.fibonacci(up, 1.0)
    assert (f["up"], f["from"], f["to"]) == (True, 100, 120)
    assert [x["price"] for x in f["levels"]] == [112.36, 110, 107.64]
    down = [{**b, "t": i * M5} for i, b in enumerate(reversed(up))]
    assert pp.fibonacci(down, 1.0)["levels"][0]["price"] == 107.64
    assert pp.fibonacci(up, 10.0) is None


def test_engulfing_and_hammer_only_at_an_extreme():
    base = series(*FLAT)
    t = base[-1]["t"]
    assert (21, "Bullish engulfing") in found(base + [bar(t + M5, 100, 98), bar(t + 2 * M5, 97.9, 100.5)])
    assert (21, "Bearish engulfing") in found(base + [bar(t + M5, 100, 102), bar(t + 2 * M5, 102.1, 99.5)])
    assert (20, "Hammer") in found(base + [bar(t + M5, 100, 100.2, h=100.3, l=97)])
    assert (20, "Shooting star") in found(base + [bar(t + M5, 100.2, 100, h=103, l=99.9)])
    assert found(base) == []


def test_double_top_waits_for_the_close_through_the_middle():
    up = [100 + 2 * i for i in range(8)]            # to 114
    m = FLAT + up + [110, 106, 102] + [106, 110, 114] + [110, 106, 103]
    names = [n for _, n in found(series(*m))]
    assert "Double top" not in names
    names = [n for _, n in found(series(*m, 100, 98, 96))]
    assert names.count("Double top") == 1


def test_marks_never_change_as_candles_arrive():
    import random
    rnd = random.Random(4)
    closes = [100.0]
    for _ in range(200):
        closes.append(closes[-1] + rnd.gauss(0, 1.2))
    rows = series(*closes)
    whole = found(rows)
    assert len(whole) > 3
    for n in range(30, 200, 7):
        assert found(rows[:n]) == [x for x in whole if x[0] < n]


def test_read_skips_the_forming_candle_and_counts_fees():
    base = series(*FLAT)
    t = base[-1]["t"]
    hammer = base + [bar(t + M5 * k, 100, 100, h=100.2, l=99.8) for k in range(1, 6)]
    hammer.append(bar(t + 6 * M5, 100, 100.2, h=100.3, l=97))
    kw = dict(minutes=5, futures=True, tick=0.25, cost=0.9, tz=pt.ET)
    assert pp.read(hammer, now_ms=hammer[-1]["t"] + 1000, **kw)["patterns"] == []
    r = pp.read(hammer, now_ms=hammer[-1]["t"] + M5, **kw)
    assert [(p["code"], p["way"], p["result"]) for p in r["patterns"]] == [("H", "up", "open")] and r["records"] == []
    win = hammer + [bar(hammer[-1]["t"] + M5, 100.2, 120, l=100)]
    r = pp.read(win, now_ms=win[-1]["t"] + 1000, **kw)
    rec = r["records"][0]
    assert (rec["name"], rec["trades"], rec["targets"]) == ("Hammer", 1, 1)
    stop = sg._stop(sg._atr(win)[len(hammer) - 1], 0.25)
    assert rec["average"] == round(2 * stop - 0.9, 4)


def test_recorded_futures_get_no_levels(monkeypatch):
    rows = span(ms(20, 18), ms(21, 16), 100) + span(ms(21, 18), ms(21, 22), 105)
    monkeypatch.setattr(pc.config, "demo_enabled", lambda: False)
    monkeypatch.setattr(pc, "_history", lambda *a: None)
    monkeypatch.setattr(pc, "_recording", lambda *a: rows)
    assert pc.candles("MES", "5")["levels"] == []
    monkeypatch.setattr(pc, "_history", lambda *a: rows)
    out = pc.candles("MES", "5")
    assert len(out["levels"]) == 5 and "fib" in out["extras"]


def test_day_view_gets_its_own_levels_and_fib(monkeypatch):
    end = pt._now().replace(hour=12, minute=0, second=0, microsecond=0)
    rows = [bar(int((end - timedelta(days=300 - k)).timestamp() * 1000), 100 + k, 101 + k) for k in range(300)]
    monkeypatch.setattr(pc, "_daily", lambda s: rows)
    out = pc.candles("SPY", "day")
    assert {"Last week high", "Last month low", "52-week high"} <= {x["label"] for x in out["levels"]}
    assert out["extras"]["fib"]["up"] and out["read"] is None and out["outlook"] is None
