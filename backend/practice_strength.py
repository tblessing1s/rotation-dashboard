"""How strong a Day Trader level is. Pure, zero authority: a label on the chart.

A rule of thumb with its reasons shown, not a forecast. Points come from
- the period: last week / month / 52 weeks 3, yesterday's high or low 2, yesterday's
  close, the night and the opening range 1, a Fib line 0;
- company: +1 for each other kind of level within half an ATR, at most 2. The same high
  seen through two periods (an identical price) is one level, not company;
- record: +1 when price has turned at it more than it broke through SINCE it formed, −1
  when it broke at least as often;
- volume: +1 when the turns at it (the candle that made it, and each test that held)
  traded at least twice the usual volume for that time of day, −1 when no more than usual.
  Candles only carry a total, so this is volume while price was there, not at the exact price.
3 or more is strong, 2 medium, less weak.

A test starts when price touches the level after closing half an ATR away. It held if
price then moved one ATR back before one ATR through; about half would by chance.
"""
from __future__ import annotations

from datetime import datetime
from statistics import median

CLUSTER_ATR = 0.5
WATCH_CANDLES = 12       # after a touch: turned, broke, or neither
FAMILIES = ("Prev", "Night", "Open", "Last week", "Last month", "52-week", "VWAP", "Fib", "Swing", "Usual")
WEIGHT = {"Last week": 3, "Last month": 3, "52-week": 3, "Prev": 2, "Night": 1, "Open": 1, "Fib": 0}
MAX_COMPANY = 2
# Volume at the turns, as a multiple of usual. Turning candles are busy anyway: about 1.4
# times usual on random prices, so the lines sit either side of that, not of 1.
HEAVY, LIGHT = 2.0, 1.0
USUAL_MINUTES = 30       # "the same time of day"
USUAL_DAYS = 20
MIN_USUAL = 10


def family(label: str) -> str:
    return next((f for f in FAMILIES if label.startswith(f)), label)


def _tests(rows: list[dict], atr: list, done: int, price: float, since: float):
    """(held, candles that reached the level) for each clear test on finished candles after ``since``."""
    side = 0                                     # which side price last closed clear of it
    i = 0
    while i < done:
        r, size = rows[i], atr[i]
        if size and r["t"] > since and side and (r["l"] if side > 0 else r["h"]) * side <= price * side:
            back, through = ("h", "l") if side > 0 else ("l", "h")
            k = i
            while k < min(done, i + WATCH_CANDLES):
                broke = (price - rows[k][through]) * side >= size    # both in one candle counts as broken
                if broke or (k > i and (rows[k][back] - price) * side >= size):
                    yield not broke, [n for n in range(i, k + 1) if rows[n][through] * side <= price * side]
                    break
                k += 1
            i, side = min(k, done - 1), 0
            r, size = rows[i], atr[i]
        if size and abs(r["c"] - price) >= CLUSTER_ATR * size:
            side = 1 if r["c"] > price else -1
        i += 1


def record(rows: list[dict], atr: list, done: int, price: float, since: float) -> tuple[int, int]:
    """(held, broke) for the tests of ``price``."""
    results = [held for held, _ in _tests(rows, atr, done, price, since)]
    return sum(results), len(results) - sum(results)


def volume_ratio(rows: list[dict], done: int, *, daily: bool, tz):
    """A function: candle ``i``'s volume as a multiple of the usual one, or None when there
    is too little to compare with. Usual is the median of the finished candles within half
    an hour of the same time of day (the open is always busy), or of the 20 days before."""
    if not daily:
        at = [datetime.fromtimestamp(r["t"] / 1000, tz) for r in rows[:done]]
        clock = [t.hour * 60 + t.minute for t in at]

    def ratio(i):
        if daily:
            others = range(max(0, i - USUAL_DAYS), i)
        else:
            others = (n for n in range(done) if n != i and min(
                abs(clock[n] - clock[i]), 1440 - abs(clock[n] - clock[i])) <= USUAL_MINUTES)
        usual = [rows[n]["v"] for n in others if rows[n].get("v")]
        if not rows[i].get("v") or len(usual) < MIN_USUAL:
            return None
        return rows[i]["v"] / median(usual)
    return ratio


def turn_volume(rows: list[dict], atr: list, done: int, lv: dict, ratio) -> float | None:
    """Average volume multiple of the turns at ``lv``: the candle that made a high or low,
    and each later test that held. A break's volume is not strength, so it isn't counted."""
    side = {"high": "h", "low": "l"}.get(lv["label"].rsplit(" ", 1)[-1])
    made = [i for i in range(done) if side and rows[i]["t"] <= lv["since"] and rows[i][side] == lv["price"]]
    turns = [made[-1:]] + [reached for held, reached in _tests(rows, atr, done, lv["price"], lv["since"]) if held]
    each = []
    for turn in turns:
        known = [x for x in map(ratio, turn) if x is not None]
        if known:
            each.append(sum(known) / len(known))
    return round(sum(each) / len(each), 1) if each else None


def rate(rows: list[dict], levels: list[dict], *, atr: list, done: int, others: list[dict],
         ratio=lambda i: None) -> list[dict]:
    """``levels`` with {grade, held, broke, company, volume} added; ``ratio`` is ``volume_ratio``'s; ``others`` are the further
    prices that count as company. A level still forming gets grade None."""
    if not levels or not done or not atr[done - 1]:
        return levels
    near = CLUSTER_ATR * atr[done - 1]
    out = []
    for lv in levels:
        kind = family(lv["label"])
        company = list(dict.fromkeys(
            family(o["label"]) for o in [*levels, *others]
            if family(o["label"]) != kind and o["price"] != lv["price"] and abs(o["price"] - lv["price"]) <= near))
        if lv["since"] is None:
            out.append({**lv, "grade": None, "held": 0, "broke": 0, "company": company, "volume": None})
            continue
        held, broke = record(rows, atr, done, lv["price"], lv["since"])
        points = 1 if lv["label"] == "Prev close" else WEIGHT[kind]
        points += min(len(company), MAX_COMPANY) + (1 if held > broke else -1 if broke else 0)
        volume = turn_volume(rows, atr, done, lv, ratio)
        weight = None if volume is None else "heavy" if volume >= HEAVY else "light" if volume <= LIGHT else "normal"
        points += {"heavy": 1, "light": -1}.get(weight, 0)
        out.append({**lv, "held": held, "broke": broke, "company": company,
                    "volume": weight and {"times": volume, "word": weight},
                    "grade": "strong" if points >= 3 else "medium" if points == 2 else "weak"})
    return out
