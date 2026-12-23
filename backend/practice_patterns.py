"""Levels, Fibonacci and patterns for the Day Trader charts. Pure, zero authority:
drawn on the chart and never traded on.

LEVELS — yesterday's regular-hours high, low and close, and (futures) the high and low
  from 6 PM to 9:30 AM, plus what suits the candle size: the first 15 minutes on 1m and
  5m, last week on 15m; on Day (``daily_levels``) last week, last month and 52 weeks.
  Left out when the loaded candles don't cover the whole period.
FIBONACCI — 38.2 / 50 / 61.8% back along the biggest swing of the last FIB_CANDLES of
  that chart, so each candle size measures its own swing.
PATTERNS — engulfing candle, hammer / shooting star (only at a 10-candle low or high)
  and double top / bottom (only once price closes through the middle). Judged on
  finished candles from what was known then, so a mark never moves. Each comes with a
  replay of the loaded candles: a stop 1.5 ATR away, a target twice that, fees taken off.
"""
from __future__ import annotations

from datetime import datetime, time as clock, timedelta

import practice_signals as sg

OPEN, CLOSE = clock(9, 30), clock(16, 0)
OPENING = clock(9, 45)      # the end of the opening range
YEAR_CANDLES = 252
FIB_CANDLES = 80
FIB_MIN_ATR = 4.0
FIBS = (0.382, 0.5, 0.618)
SWING_ATR = 3.0         # a turn this big makes a swing high or low
EXTREME_CANDLES = 10


def _span(name: str, part: list[dict]) -> list[dict]:
    """``since`` is the last candle that made the level: later ones can test it."""
    since = part[-1]["t"]
    return [{"label": f"{name} high", "price": max(r["h"] for r in part), "since": since},
            {"label": f"{name} low", "price": min(r["l"] for r in part), "since": since}]


def _monday(day):
    return day - timedelta(days=day.weekday())


def daily_levels(rows: list[dict], *, today, tz) -> list[dict]:
    """The Day chart's levels, from daily candles."""
    if not rows:
        return []
    days = [datetime.fromtimestamp(r["t"] / 1000, tz).date() for r in rows]
    out = []
    week, month = _monday(today) - timedelta(days=7), (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    for name, start, end in (("Last week", week, week + timedelta(days=7)), ("Last month", month, today.replace(day=1))):
        part = [r for r, d in zip(rows, days) if start <= d < end]
        if part and days[0] < start:
            out += _span(name, part)
    if len(rows) >= YEAR_CANDLES:
        year = rows[-YEAR_CANDLES:]
        high, low = max(year, key=lambda r: r["h"]), min(year, key=lambda r: r["l"])
        out += [{"label": "52-week high", "price": high["h"], "since": high["t"]},
                {"label": "52-week low", "price": low["l"], "since": low["t"]}]
    return out


def levels(rows: list[dict], *, minutes: int, futures: bool, tz) -> list[dict]:
    if not rows:
        return []
    days = sg._sessions(rows, futures, tz)
    at = [datetime.fromtimestamp(r["t"] / 1000, tz) for r in rows]
    today, out = days[-1], []

    def regular(i):
        return OPEN <= at[i].time() < CLOSE and at[i].date() == days[i]
    before = [i for i in range(len(rows)) if days[i] < today and regular(i)]
    if before:
        day = [i for i in before if days[i] == days[before[-1]]]
        if at[day[0]] < datetime.combine(days[day[0]], OPEN, tz) + timedelta(minutes=max(minutes, 5)):
            out += _span("Prev", [rows[i] for i in day])
            out.append({"label": "Prev close", "price": rows[day[-1]]["c"], "since": rows[day[-1]]["t"]})
    if futures:
        start = datetime.combine(today - timedelta(days=1), clock(18, 0), tz)
        night = [i for i in range(len(rows)) if start <= at[i] < datetime.combine(today, OPEN, tz)]
        if night and at[0] <= start:
            out += _span("Night", [rows[i] for i in night])
            if at[-1] < datetime.combine(today, OPEN, tz):       # still being made
                out = [{**x, "since": None} if x["label"].startswith("Night") else x for x in out]
    if minutes < 15:
        first = [i for i in range(len(rows)) if at[i].date() == today and OPEN <= at[i].time() < OPENING]
        if first and at[first[0]].time() < clock(9, 35) and at[-1] >= datetime.combine(today, OPENING, tz):
            out += _span("Open", [rows[i] for i in first])
    else:
        week = _monday(today) - timedelta(days=7)
        part = [r for r, d in zip(rows, days) if _monday(d) == week]
        if part and days[0] < week:
            out += _span("Last week", part)
    return out


def fibonacci(rows: list[dict], atr: float) -> dict | None:
    """The retracement of the biggest swing in the window, or None in a flat one."""
    w = rows[-FIB_CANDLES:]
    hi = max(range(len(w)), key=lambda i: w[i]["h"])
    lo = min(range(len(w)), key=lambda i: w[i]["l"])
    top, low = w[hi]["h"], w[lo]["l"]
    if hi == lo or top - low < FIB_MIN_ATR * atr:
        return None
    up = lo < hi
    start, end = (low, top) if up else (top, low)
    return {"up": up, "from": start, "to": end,
            "levels": [{"label": f"Fib {f * 100:g}%", "price": round(end - (end - start) * f, 4),
                        "since": w[max(hi, lo)]["t"]} for f in FIBS]}


def _candle(rows: list[dict], i: int, atr: float) -> tuple[str, str, int] | None:
    """(code, name, way) of a one- or two-candle pattern ending on candle ``i``."""
    r, p = rows[i], rows[i - 1]
    past = rows[i - EXTREME_CANDLES:i - 1]
    low = min(r["l"], p["l"]) <= min(x["l"] for x in past)
    high = max(r["h"], p["h"]) >= max(x["h"] for x in past)
    body, prev = r["c"] - r["o"], p["c"] - p["o"]
    for way, there in ((1, low), (-1, high)):
        if (there and body * way >= 0.7 * atr and prev * way < 0
                and (r["o"] - p["c"]) * way <= 0 and (r["c"] - p["o"]) * way > 0):
            return "E", "Bullish engulfing" if way > 0 else "Bearish engulfing", way
    size = r["h"] - r["l"]
    if size < 0.8 * atr or not size:
        return None
    under, over = min(r["o"], r["c"]) - r["l"], r["h"] - max(r["o"], r["c"])
    for way, tail, other, there in ((1, under, over, r["l"] <= p["l"] and low),
                                    (-1, over, under, r["h"] >= p["h"] and high)):
        if there and tail >= 0.6 * size and tail >= 2 * abs(body) and other <= 0.25 * size:
            return "H" if way > 0 else "ST", "Hammer" if way > 0 else "Shooting star", way
    return None


def detect(rows: list[dict], atr: list, done: int) -> list[dict]:
    """[{i, code, name, way}] in time order, each from candles up to its own only."""
    out, pivots = [], []           # pivots: (is_high, price), alternating
    way, hi, lo, used = 0, None, None, 0
    for i in range(done):
        if atr[i] is None:
            continue
        r = rows[i]
        turn = SWING_ATR * atr[i]
        hi, lo = r["h"] if hi is None else hi, r["l"] if lo is None else lo
        if way >= 0 and hi - r["l"] >= turn and r["h"] <= hi:
            pivots.append((True, hi))
            way, lo = -1, r["l"]
        elif way <= 0 and r["h"] - lo >= turn and r["l"] >= lo:
            pivots.append((False, lo))
            way, hi = 1, r["h"]
        else:
            hi = max(hi, r["h"]) if way >= 0 else hi
            lo = min(lo, r["l"]) if way <= 0 else lo
        found = None
        if len(pivots) >= 3 and used != len(pivots):
            (is_high, a), (_, middle), (_, b) = pivots[-3:]
            side = -1 if is_high else 1
            if abs(a - b) <= 0.5 * atr[i] and (r["c"] - middle) * side > 0:
                used = len(pivots)
                found = ("DT", "Double top", -1) if is_high else ("DB", "Double bottom", 1)
        found = found or (_candle(rows, i, atr[i]) if i > EXTREME_CANDLES else None)
        if found:
            out.append({"i": i, "code": found[0], "name": found[1], "way": found[2]})
    return out


def read(rows: list[dict], *, minutes: int, futures: bool, tick: float, cost: float,
         tz, now_ms: float) -> dict | None:
    """{fib, patterns, records} on finished candles, or None before there are enough."""
    done = len(rows)
    if done and rows[-1]["t"] + minutes * 60_000 > now_ms:
        done -= 1
    if done <= sg.ATR_CANDLES + EXTREME_CANDLES:
        return None
    atr, days = sg._atr(rows), sg._sessions(rows, futures, tz)
    marks, tally = [], {}
    for p in detect(rows, atr, done):
        i, way = p["i"], p["way"]
        stop = sg._stop(atr[i], tick)
        _, result, points = sg._outcome(rows, days, i, way, stop, stop * sg.TARGET_MULTIPLE)
        marks.append({"t": rows[i]["t"], "code": p["code"], "name": p["name"],
                      "way": "up" if way > 0 else "down", "result": result})
        if result != "open":
            tally.setdefault((p["code"], p["name"]), []).append((result, points - cost))
    return {
        "fib": fibonacci(rows[:done], atr[done - 1]), "patterns": marks,
        "records": [{"code": code, "name": name, "trades": len(v), "targets": sum(x[0] == "target" for x in v),
                     "average": round(sum(x[1] for x in v) / len(v), 4)}
                    for (code, name), v in sorted(tally.items(), key=lambda kv: -len(kv[1]))],
    }
