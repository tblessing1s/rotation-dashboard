"""How strong a Day Trader level is. Pure, zero authority: a label on the chart.

A rule of thumb with its reasons shown, not a forecast. Points come from
- the period: last week / month / 52 weeks 3, yesterday's high or low 2, yesterday's
  close, the night and the opening range 1, a Fib line 0;
- company: +1 for each other kind of level within half an ATR, at most 2. The same high
  seen through two periods (an identical price) is one level, not company;
- record: +1 when price has turned at it more than it broke through SINCE it formed, −1
  when it broke at least as often.
3 or more is strong, 2 medium, less weak.

A test starts when price touches the level after closing half an ATR away. It held if
price then moved one ATR back before one ATR through; about half would by chance.
"""
from __future__ import annotations

CLUSTER_ATR = 0.5
WATCH_CANDLES = 12       # after a touch: turned, broke, or neither
FAMILIES = ("Prev", "Night", "Open", "Last week", "Last month", "52-week", "VWAP", "Fib", "Swing", "Usual")
WEIGHT = {"Last week": 3, "Last month": 3, "52-week": 3, "Prev": 2, "Night": 1, "Open": 1, "Fib": 0}
MAX_COMPANY = 2


def family(label: str) -> str:
    return next((f for f in FAMILIES if label.startswith(f)), label)


def record(rows: list[dict], atr: list, done: int, price: float, since: float) -> tuple[int, int]:
    """(held, broke) for the tests of ``price`` on finished candles after ``since``."""
    held = broke = 0
    side = 0                                     # which side price last closed clear of it
    i = 0
    while i < done:
        r, size = rows[i], atr[i]
        if size and r["t"] > since and side and (r["l"] if side > 0 else r["h"]) * side <= price * side:
            back, through = ("h", "l") if side > 0 else ("l", "h")
            k = i
            while k < min(done, i + WATCH_CANDLES):
                if (price - rows[k][through]) * side >= size:    # both in one candle counts as broken
                    broke += 1
                    break
                if k > i and (rows[k][back] - price) * side >= size:
                    held += 1
                    break
                k += 1
            i, side = min(k, done - 1), 0
            r, size = rows[i], atr[i]
        if size and abs(r["c"] - price) >= CLUSTER_ATR * size:
            side = 1 if r["c"] > price else -1
        i += 1
    return held, broke


def rate(rows: list[dict], levels: list[dict], *, atr: list, done: int, others: list[dict]) -> list[dict]:
    """``levels`` with {grade, held, broke, company} added; ``others`` are the further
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
            out.append({**lv, "grade": None, "held": 0, "broke": 0, "company": company})
            continue
        held, broke = record(rows, atr, done, lv["price"], lv["since"])
        points = 1 if lv["label"] == "Prev close" else WEIGHT[kind]
        points += min(len(company), MAX_COMPANY) + (1 if held > broke else -1 if broke else 0)
        out.append({**lv, "held": held, "broke": broke, "company": company,
                    "grade": "strong" if points >= 3 else "medium" if points == 2 else "weak"})
    return out
