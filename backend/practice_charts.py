"""Candles for the Day Trader charts (read-only, zero authority).

Shares: Schwab minute history, or the app's daily bars for the Day view. Micro
futures: Schwab's history when it has any, else candles RECORDED from the live
prices the game itself reads (``record``, in memory, from whenever trading was last
open on screen). ``source`` tells the screen which it got, so a short recorded
chart is never passed off as the full day.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

import pandas as pd

import config
import data_handler
import practice_outlook
import practice_patterns
import practice_signals
import practice_strength
import practice_trading as pt

logger = logging.getLogger(__name__)

FRAMES = ("1", "5", "15", "day")
DAYS_BACK = {"1": 1, "5": 4, "15": 14}  # calendar days before today (plus weekends)
MAX_CANDLES = 300
RECORDED_MINUTES = 1500                  # about one futures session
FRESH_SECONDS = 10
RETRY_SECONDS = 60                       # after a failed or empty answer

_lock = threading.Lock()
_recorded: dict[str, dict[int, dict]] = {}
_cache: dict[tuple, tuple[float, list | None]] = {}
_cap_history: dict[tuple, tuple[tuple, dict]] = {}
BIGGER = {"1": "5", "5": "15"}
BIGGER_SECONDS = 60                      # it changes slowly, and each look is a Schwab request
_bigger: dict[tuple, tuple[float, str | None]] = {}


def record(symbol: str, price: float, at: float | None = None) -> None:
    """Add one live price to the symbol's one-minute recording."""
    minute = int((time.time() if at is None else at) // 60) * 60_000
    with _lock:
        bars = _recorded.setdefault(symbol, {})
        b = bars.get(minute)
        if b is None:
            bars[minute] = {"t": minute, "o": price, "h": price, "l": price, "c": price, "v": None}
            for old in list(bars)[:-RECORDED_MINUTES]:
                del bars[old]
        else:
            b["h"], b["l"], b["c"] = max(b["h"], price), min(b["l"], price), price


def _recording(symbol: str, minutes: int) -> list[dict]:
    step = minutes * 60_000
    out: list[dict] = []
    with _lock:
        bars = [dict(b) for b in _recorded.get(symbol, {}).values()]
    for b in bars:
        t = b["t"] // step * step
        if out and out[-1]["t"] == t:
            last = out[-1]
            last["h"], last["l"], last["c"] = max(last["h"], b["h"]), min(last["l"], b["l"]), b["c"]
        else:
            out.append({**b, "t": t})
    return out


def _rows(df) -> list[dict]:
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    return [{"t": int(ts.timestamp() * 1000), "o": float(r.Open), "h": float(r.High),
             "l": float(r.Low), "c": float(r.Close), "v": float(r.Volume) if r.Volume == r.Volume else 0.0}
            for ts, r in zip(df.index, df.itertuples())]


def _history(symbol: str, frame: str, futures: bool) -> list[dict] | None:
    """Schwab's minute candles, or None when it has none. Briefly cached, a miss for
    longer, so a chart left open doesn't keep asking for what isn't there."""
    key = (symbol, frame)
    hit = _cache.get(key)
    if hit and time.monotonic() < hit[0]:
        return hit[1]
    back = DAYS_BACK[frame] + (2 if pt._now().weekday() in (0, 6) else 0)
    try:
        rows = _rows(data_handler.client().get_intraday_bars(
            symbol, minutes=int(frame), days_back=back, extended=futures))
    except Exception as e:  # noqa: BLE001 — no history / not connected
        logger.info("no chart history for %s: %s", symbol, e)
        rows = None
    _cache[key] = (time.monotonic() + (FRESH_SECONDS if rows else RETRY_SECONDS), rows or None)
    return rows or None


def _daily(symbol: str) -> list[dict]:
    df = data_handler.get_daily(symbol)
    if df is None or df.empty:
        return []
    df = df.tail(MAX_CANDLES)
    # Noon ET, so the date reads the same in every US time zone.
    return _rows(df.set_axis([pd.Timestamp(ts.year, ts.month, ts.day, 12, tz=pt.ET) for ts in df.index]))


def add_lines(rows: list[dict], frame: str, futures: bool) -> list[dict]:
    """EMA 9, EMA 20 and the session VWAP on each candle (None where undefined)."""
    session, pv, vol = None, 0.0, 0.0
    ema = {9: None, 20: None}
    for i, r in enumerate(rows):
        for n in ema:
            ema[n] = r["c"] if ema[n] is None else ema[n] + (r["c"] - ema[n]) * 2 / (n + 1)
            r[f"ema{n}"] = round(ema[n], 4) if i >= n - 1 else None
        r["vwap"] = None
        if frame == "day" or r["v"] is None:
            continue
        at = datetime.fromtimestamp(r["t"] / 1000, pt.ET)
        day = (at + timedelta(hours=6)).date() if futures else at.date()   # futures start at 6 PM
        if day != session:
            session, pv, vol = day, 0.0, 0.0
        pv += (r["h"] + r["l"] + r["c"]) / 3 * r["v"]
        vol += r["v"]
        r["vwap"] = round(pv / vol, 4) if vol else None
    return rows


def candles(symbol, frame: str = "5") -> dict:
    """{symbol, frame, source, read, extras, levels, outlook, candles}. ``symbol`` is a ticker, or a micro future like MES."""
    if frame not in FRAMES:
        raise ValueError(f"frame must be one of {', '.join(FRAMES)}")
    import practice_futures               # it records into this module
    symbol = pt.clean_ticker(symbol)
    futures = symbol in practice_futures.CONTRACTS
    if futures:
        if frame == "day":
            raise ValueError("the Day view is for stocks and funds")
        contract = practice_futures.current_contract(symbol)
        rows = None if config.demo_enabled() else _history(contract, frame, True)
        source = "schwab" if rows else "recorded"
        rows = rows or _recording(contract, int(frame))
    elif frame == "day":
        rows, source = _daily(symbol), "daily"
    else:
        rows = None if config.demo_enabled() else _history(symbol, frame, False)
        rows, source = rows or [], "schwab" if rows else "none"
    rows = add_lines([dict(r) for r in rows], frame, futures)
    read, extras, outlook, levels = None, None, None, []
    if frame != "day":
        spec = practice_futures.CONTRACTS.get(symbol)
        about = {"minutes": int(frame), "futures": futures, "tz": pt.ET, "now_ms": time.time() * 1000,
                 "tick": spec["tick"] if spec else 0.01,
                 "cost": 2 * practice_futures.FEE / spec["point_value"] if spec else 0.0}
        read = practice_signals.read(rows, **about)
        extras = practice_patterns.read(rows, **about)
        if source == "schwab":            # a recording has gaps, so its highs and lows aren't the day's
            levels = practice_patterns.levels(rows, minutes=int(frame), futures=futures, tz=pt.ET)
        outlook = practice_outlook.read(rows, read, extras, levels, **about)
        if outlook:                       # the replay changes only when a candle finishes
            key, stamp = (symbol, frame), (source, len(rows), rows[-1]["t"])
            if _cap_history.get(key, (None,))[0] != stamp:
                _cap_history[key] = (stamp, practice_outlook.history(rows, known=source == "schwab", **about))
            outlook["history"] = _cap_history[key][1]
    elif rows:
        levels = practice_patterns.daily_levels(rows, today=pt._now().date(), tz=pt.ET)
        extras = {"fib": practice_patterns.fibonacci(rows, practice_signals._atr(rows)[-1] or float("inf")),
                  "patterns": [], "records": []}
    if rows and extras:
        # The last candle of the Day view, and the one still forming, are not finished.
        done = practice_outlook._finished(rows, 1440 if frame == "day" else int(frame), time.time() * 1000)
        atr, fib, vwap = practice_signals._atr(rows), extras["fib"], rows[-1]["vwap"]
        spot = [] if vwap is None else [{"label": "VWAP", "price": vwap}]
        lines = fib["levels"] if fib else []
        about = {"atr": atr, "done": done, "ratio": practice_strength.volume_ratio(rows, done, daily=frame == "day", tz=pt.ET)}
        rated = practice_strength.rate(rows, levels, others=[*lines, *spot], **about)
        if fib:
            extras["fib"] = {**fib, "levels": practice_strength.rate(rows, lines, others=[*levels, *spot], **about)}
        levels = rated
    return {"symbol": symbol, "frame": frame, "source": source, "read": read,
            "extras": extras, "levels": levels, "outlook": outlook,
            "candles": rows[-MAX_CANDLES:]}


def bigger(symbol, frame: str) -> dict | None:
    """{frame, direction} of the next chart size up, or None when it can't be read. The
    chart is worth showing without it, so nothing here raises."""
    up = BIGGER.get(frame)
    if not up or config.demo_enabled():
        return None
    import practice_futures
    symbol = pt.clean_ticker(symbol)
    futures = symbol in practice_futures.CONTRACTS
    hit = _bigger.get((symbol, up))
    if not hit or time.monotonic() >= hit[0]:
        way = None
        try:
            rows = _history(practice_futures.current_contract(symbol) if futures else symbol, up, futures)
            read = practice_signals.read(add_lines([dict(r) for r in rows or []], up, futures), minutes=int(up),
                                         futures=futures, tick=0.01, cost=0.0, tz=pt.ET, now_ms=time.time() * 1000)
            way = read["direction"] if read else None
        except Exception as e:  # noqa: BLE001
            logger.info("no %sm direction for %s: %s", up, symbol, e)
        hit = _bigger[(symbol, up)] = (time.monotonic() + BIGGER_SECONDS, way)
    return {"frame": up, "direction": hit[1]} if hit[1] else None
