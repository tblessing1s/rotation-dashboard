"""Direction and entries for the Day Trader charts. Pure, zero authority: it reads
candles and says what the lines say. Nothing trades on it.

DIRECTION — up when all of these hold (down is the mirror image, else mixed):
  price above the session VWAP · EMA 9 above EMA 20 · EMA 20 rising.
ENTRY — a pullback that resumes, in that direction: a candle (or the one before it)
  touched EMA 9, then closed back beyond it and beyond the previous candle's high,
  without having run more than one ATR past EMA 9.
EXITS suggested with it: a stop 1.5 ATR away and a target twice the stop.

Only FINISHED candles count, so a mark never appears and then vanishes. ``record``
replays every past entry on the loaded candles, one trade at a time, costs included;
when one candle covers both the stop and the target it counts as the stop.
"""
from __future__ import annotations

from datetime import datetime, timedelta

ATR_CANDLES = 14
STOP_ATR = 1.5
TARGET_MULTIPLE = 2.0
SLOPE_CANDLES = 3
SESSION_SKIP = 3        # the first candles of a session: VWAP means little yet
MIN_STOP_TICKS = 4


def _atr(rows: list[dict]) -> list[float | None]:
    out, atr = [], None
    for i, r in enumerate(rows):
        prev = rows[i - 1]["c"] if i else r["o"]
        tr = max(r["h"], prev) - min(r["l"], prev)
        atr = tr if atr is None else atr + (tr - atr) / ATR_CANDLES
        out.append(atr if i >= ATR_CANDLES else None)
    return out


def _sessions(rows: list[dict], futures: bool, tz) -> list:
    """The trading day of each candle; a futures day starts at 6 PM."""
    shift = timedelta(hours=6 if futures else 0)
    return [(datetime.fromtimestamp(r["t"] / 1000, tz) + shift).date() for r in rows]


def checks(rows: list[dict], i: int) -> list[dict]:
    """The direction tests on candle ``i``; ``up`` is None when one can't be read."""
    r = rows[i]
    back = rows[i - SLOPE_CANDLES]["ema20"] if i >= SLOPE_CANDLES else None

    def above(a, b):
        return None if a is None or b is None or a == b else a > b
    return [
        {"id": "vwap", "up": above(r["c"], r["vwap"]), "yes": "Price is above VWAP", "no": "Price is below VWAP",
         "unknown": "No VWAP here (it needs volume)"},
        {"id": "cross", "up": above(r["ema9"], r["ema20"]), "yes": "EMA 9 is above EMA 20", "no": "EMA 9 is below EMA 20",
         "unknown": "Not enough candles for the EMAs yet"},
        {"id": "slope", "up": above(r["ema20"], back), "yes": "EMA 20 is rising", "no": "EMA 20 is falling",
         "unknown": "EMA 20 is flat or not ready"},
    ]


def direction(rows: list[dict], i: int) -> str:
    """up / down / mixed. A chart without VWAP is judged on the two EMA tests."""
    c = checks(rows, i)
    votes = [x["up"] for x in c if not (x["id"] == "vwap" and rows[i]["vwap"] is None)]
    if all(v is True for v in votes):
        return "up"
    return "down" if all(v is False for v in votes) else "mixed"


def _triggered(rows: list[dict], i: int, way: int, atr: float) -> bool:
    r, p = rows[i], rows[i - 1]
    if p["ema9"] is None:
        return False
    near, far = ("l", "h") if way > 0 else ("h", "l")
    touched = any((x[near] - x["ema9"]) * way <= 0 for x in (r, p))
    return (touched and (r["c"] - p[far]) * way > 0
            and 0 < (r["c"] - r["ema9"]) * way <= atr)


def _stop(atr: float, tick: float) -> float:
    return max(round(atr * STOP_ATR / tick), MIN_STOP_TICKS) * tick


def _outcome(rows: list[dict], days: list, i: int, way: int, stop: float, target: float):
    """(index it ended on, result, points before costs). Still open → (None, "open", …)."""
    entry = rows[i]["c"]
    for j in range(i + 1, len(rows)):
        if days[j] != days[i]:                    # never held into the next session
            return j - 1, "time", (rows[j - 1]["c"] - entry) * way
        worst, best = (rows[j]["l"], rows[j]["h"]) if way > 0 else (rows[j]["h"], rows[j]["l"])
        if (worst - entry) * way <= -stop:
            return j, "stop", -stop
        if (best - entry) * way >= target:
            return j, "target", target
    return None, "open", (rows[-1]["c"] - entry) * way


def read(rows: list[dict], *, minutes: int, futures: bool, tick: float, cost: float,
         tz, now_ms: float) -> dict | None:
    """The whole read for one chart, or None before there is enough to go on.
    ``cost`` is the round trip's fees in points."""
    done = len(rows)
    if done and rows[-1]["t"] + minutes * 60_000 > now_ms:
        done -= 1                                 # the last candle is still forming
    if done <= 20 + SLOPE_CANDLES:
        return None
    atr, days = _atr(rows), _sessions(rows, futures, tz)
    signals, busy_until = [], -1
    for i in range(20 + SLOPE_CANDLES, done):
        if i <= busy_until or days[i] != days[max(0, i - SESSION_SKIP)]:
            continue
        way = {"up": 1, "down": -1, "mixed": 0}[direction(rows, i)]
        if not way or (way < 0 and not futures):  # shares can't be shorted here
            continue
        if not _triggered(rows, i, way, atr[i]):
            continue
        stop = _stop(atr[i], tick)
        end, result, points = _outcome(rows, days, i, way, stop, stop * TARGET_MULTIPLE)
        signals.append({"t": rows[i]["t"], "side": "long" if way > 0 else "short", "price": rows[i]["c"],
                        "stop": round(stop, 4), "target": round(stop * TARGET_MULTIPLE, 4),
                        "result": result, "points": round(points, 4)})
        busy_until = len(rows) if end is None else end
    last = done - 1
    closed = [s for s in signals if s["result"] != "open"]
    stop = _stop(atr[last], tick)
    way = direction(rows, last)
    fresh = signals[-1] if signals and signals[-1]["t"] == rows[last]["t"] else None
    return {
        "direction": way, "checks": checks(rows, last), "setup": fresh, "signals": signals,
        "stop": round(stop, 4), "target": round(stop * TARGET_MULTIPLE, 4),
        "record": {"trades": len(closed), "targets": sum(s["result"] == "target" for s in closed),
                   "stops": sum(s["result"] == "stop" for s in closed), "cost": round(cost, 4),
                   "average": round(sum(s["points"] - cost for s in closed) / len(closed), 4) if closed else None,
                   "since": rows[0]["t"]},
    }
