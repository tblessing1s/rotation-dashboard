"""Direction and cap for the Day Trader charts: every tool combined into one read.
Pure, zero authority: it describes the chart and nothing trades on it.

DIRECTION is still practice_signals' (VWAP, EMA cross and slope must all agree); this
adds what backs it up: buyer / seller volume, a recent pattern, yesterday's close.
CAP — the first price ahead where the move may stall: the nearest of yesterday's and
  the night's levels, VWAP, Fib lines, the last swing's end and a usual day's range,
  joined with anything within half an ATR of it. More names on it, more eyes on it.
``history`` replays the caps with what was known then: of those price reached, how many
  turned it back one ATR before it ran one ATR past. A coin flip would do about half.
"""
from __future__ import annotations

import practice_patterns as pp
import practice_signals as sg
from practice_strength import CLUSTER_ATR, WATCH_CANDLES, family

VOLUME_CANDLES = 10
VOLUME_LEAN = 0.1        # net buying or selling, as a share of the volume
PATTERN_CANDLES = 6
NEW_CANDLES = 5          # a high or low made this recently is just the move, not a level
RANGE_SESSIONS = 2       # finished sessions needed for a usual day's range
FIRST = 23               # EMA 20 and its slope exist from here


def backing(rows: list[dict], i: int, marks: list[dict], levels: list[dict]) -> list[dict]:
    """The extra votes on candle ``i``: [{id, up, yes, no, unknown}]."""
    part = rows[max(0, i - VOLUME_CANDLES + 1):i + 1]
    total = sum(r["v"] or 0 for r in part)
    lean = None
    if total:
        net = sum((2 * (r["c"] - r["l"]) / (r["h"] - r["l"]) - 1) * (r["v"] or 0) for r in part if r["h"] > r["l"])
        lean = net / total
    first = rows[max(0, i - PATTERN_CANDLES + 1)]["t"]
    recent = [m for m in marks if first <= m["t"] <= rows[i]["t"]]
    close = next((x["price"] for x in levels if x["label"] == "Prev close"), None)
    name = recent[-1]["name"] if recent else ""
    return [
        {"id": "volume", "up": None if lean is None or abs(lean) < VOLUME_LEAN else lean > 0,
         "yes": "Recent volume looks like buyers", "no": "Recent volume looks like sellers",
         "unknown": "Recent volume is even, or there is none"},
        {"id": "pattern", "up": recent[-1]["way"] == "up" if recent else None,
         "yes": f"{name} leans up", "no": f"{name} leans down", "unknown": "No recent pattern"},
        {"id": "close", "up": None if close is None or close == rows[i]["c"] else rows[i]["c"] > close,
         "yes": "Price is above yesterday's close", "no": "Price is below yesterday's close",
         "unknown": "Yesterday's close isn't loaded"},
    ]


def usual_range(rows: list[dict], days: list) -> dict | None:
    """{low, high, size}: today's extremes and the average finished session's size.
    The first loaded session is left out, since it may be cut short."""
    span: dict = {}
    for r, d in zip(rows, days):
        lo, hi = span.get(d, (r["l"], r["h"]))
        span[d] = (min(lo, r["l"]), max(hi, r["h"]))
    past = list(span.values())[1:-1]
    if len(past) < RANGE_SESSIONS:
        return None
    low, high = span[days[-1]]
    return {"low": low, "high": high, "size": sum(h - l for l, h in past) / len(past)}  # noqa: E741


def caps(price: float, atr: float, *, vwap, levels: list[dict], fib: dict | None, usual: dict | None,
         recent: list[dict] = ()) -> dict:
    """{up, down}: the first cap each way, {price, far, room, names, kinds}, or None."""
    spots = [(x["label"], x["price"]) for x in levels]
    if vwap is not None:
        spots.append(("VWAP", vwap))
    if fib:
        spots += [(x["label"], x["price"]) for x in fib["levels"]]
        spots.append(("Swing high" if fib["up"] else "Swing low", fib["to"]))
        spots.append(("Swing low" if fib["up"] else "Swing high", fib["from"]))
    fresh = {max((r["h"] for r in recent), default=None), min((r["l"] for r in recent), default=None)}
    spots = [s for s in spots if not (s[0].startswith(("Swing", "Night")) and s[1] in fresh)]
    out = {}
    for key, way in (("up", 1), ("down", -1)):
        here = list(spots)
        if usual:
            edge = usual["low"] + usual["size"] if way > 0 else usual["high"] - usual["size"]
            here.append(("Usual day's range", edge))
        ahead = sorted((s for s in here if (s[1] - price) * way > 0), key=lambda s: (s[1] - price) * way)
        if not ahead:
            out[key] = None
            continue
        first = ahead[0][1]
        joined = [s for s in ahead if abs(s[1] - first) <= CLUSTER_ATR * atr]
        out[key] = {"price": round(first, 4), "far": round(joined[-1][1], 4),
                    "room": round(abs(first - price), 4), "names": [s[0] for s in joined],
                    # different prices: one high seen twice (night and swing) isn't two levels
                    "kinds": min(len({s[1] for s in joined}), len({family(s[0]) for s in joined}))}
    return out


def _at(rows, days, atr, i, *, minutes, futures, tz, known):
    """The caps as candle ``i`` closed, from candles up to it only."""
    part = rows[:i + 1]
    return caps(rows[i]["c"], atr[i], vwap=rows[i]["vwap"], usual=usual_range(part, days[:i + 1]),
                levels=pp.levels(part, minutes=minutes, futures=futures, tz=tz) if known else [],
                fib=pp.fibonacci(part, atr[i]), recent=part[-NEW_CANDLES:])


def _finished(rows, minutes, now_ms):
    return len(rows) - (1 if rows and rows[-1]["t"] + minutes * 60_000 > now_ms else 0)


def history(rows: list[dict], *, minutes: int, futures: bool, tz, now_ms: float, known: bool, **_) -> dict:
    """{caps, reached, turned, broke, joined} over the loaded candles, one cap at a time;
    ``joined`` is {turned, broke} for the caps where different levels met."""
    done = _finished(rows, minutes, now_ms)
    atr, days = sg._atr(rows), sg._sessions(rows, futures, tz)
    n = reached = turned = broke = 0
    joined = {"turned": 0, "broke": 0}
    i = FIRST
    while i < done:
        way = {"up": 1, "down": -1, "mixed": 0}[sg.direction(rows, i)]
        cap = _at(rows, days, atr, i, minutes=minutes, futures=futures, tz=tz, known=known)[
            "up" if way > 0 else "down"] if way else None
        if not cap or cap["room"] < CLUSTER_ATR * atr[i]:
            i += 1
            continue
        far, near = "h" if way > 0 else "l", "l" if way > 0 else "h"
        j = i + 1
        while j < done and days[j] == days[i] and (rows[j][far] - cap["price"]) * way < 0:
            # The read has turned round: this cap is no longer the one on screen.
            if {"up": 1, "down": -1, "mixed": 0}[sg.direction(rows, j)] == -way:
                break
            j += 1
        if j >= done:
            break                                      # still open
        n += 1
        if days[j] != days[i] or (rows[j][far] - cap["price"]) * way < 0:
            i = j
            continue
        reached += 1
        size, k = atr[i], j
        while k < min(done, j + WATCH_CANDLES) and days[k] == days[i]:
            if (rows[k][far] - cap["far"]) * way >= size:   # both in one candle counts as broken
                broke += 1
                joined["broke"] += cap["kinds"] > 1
                break
            if k > j and (cap["price"] - rows[k][near]) * way >= size:
                turned += 1
                joined["turned"] += cap["kinds"] > 1
                break
            k += 1
        i = max(k, j + 1)
    return {"caps": n, "reached": reached, "turned": turned, "broke": broke, "joined": joined}


def read(rows: list[dict], signal: dict | None, extras: dict | None, levels: list[dict], *,
         minutes: int, futures: bool, tz, tick: float, now_ms: float, **_) -> dict | None:
    """The combined read for the screen, or None before the direction exists."""
    if not signal or not extras:
        return None
    last = _finished(rows, minutes, now_ms) - 1
    atr, days = sg._atr(rows)[last], sg._sessions(rows, futures, tz)
    votes = signal["checks"] + backing(rows, last, extras["patterns"], levels)
    usual = usual_range(rows, days)
    both = caps(rows[-1]["c"], atr, vwap=rows[-1]["vwap"], levels=levels, fib=extras["fib"], usual=usual,
                recent=rows[-NEW_CANDLES:])
    cap = both.get(signal["direction"])
    stop, target = signal["stop"], signal["target"]
    # A target just short of the cap, when that still pays at least what the stop risks.
    short = ((cap["room"] / tick) // 1 - 1) * tick if cap else None
    before = short is not None and stop <= short < target
    return {
        "votes": votes, "up": sum(v["up"] is True for v in votes), "down": sum(v["up"] is False for v in votes),
        "ceiling": both["up"], "floor": both["down"],
        "stretched": bool(usual and usual["high"] - usual["low"] >= usual["size"]),
        "room": None if not cap else "tight" if cap["room"] < stop else "some" if cap["room"] < target else "open",
        "tick": tick,                 # tradeChart.js redoes room and exits as the price moves
        "exits": {"stop": stop, "target": round(short, 4) if before else target, "before_cap": before},
    }
