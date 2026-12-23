"""Stops, targets and waiting entries for the Day Trader's practice SHARES.

The share side of what practice_futures.py does for contracts, on the same saved game:
``share_protect`` {ticker: {stop, target}} (prices, for the whole position),
``share_waiting`` (buys left waiting for a price, one per ticker, only while flat in it)
and ``share_ended`` (the last one that didn't fill, and why). Same ZERO AUTHORITY.

- A stop sells at the market once touched, so it can slip — a lot, if the price gaps
  overnight. A target sells at its own price. Both act only while the market is open.
- A waiting buy below the market fills at its price; one above it (a breakout) fills at
  the market once touched. It ends unfilled at that day's close.

Checked on each screen refresh and by practice_futures' background watcher.
"""
from __future__ import annotations

import copy
import math
import time
import uuid
from datetime import datetime, timedelta

import config
import market_calendar
import practice_futures as pf
import practice_stream
import practice_trading as pt

_cache: dict[str, tuple[float, dict]] = {}


def active(book: dict) -> list[str]:
    """Tickers with a stop, a target or a waiting buy."""
    guarded = [t for t, g in book.get("share_protect", {}).items() if g["stop"] or g["target"]]
    return list(dict.fromkeys([*guarded, *(w["ticker"] for w in book.get("share_waiting", []))]))


def _can_trade() -> bool:
    return config.demo_enabled() or pt.market_open()


def _quotes(tickers: list[str]) -> dict[str, dict]:
    """Streamed prices as they come; the rest over HTTP, briefly cached for the watcher."""
    clock = time.monotonic()
    stale = [t for t in tickers if practice_stream.quote(t)
             or clock - _cache.get(t, (-1e9, {}))[0] > pf.QUOTE_CACHE_SECONDS]
    if stale:
        got = pt.quotes(stale)
        for t in stale:
            _cache[t] = (clock, got.get(t) or {})
    return {t: _cache[t][1] for t in tickers}


def _append(book: dict, side: str, ticker: str, shares: int, price: float, reason: str, client_id=None) -> None:
    book["trades"].append({"side": side, "ticker": ticker, "shares": shares, "price": round(price, 4),
                           "at": pt._now().isoformat(), "client_id": client_id, "reason": reason})


def _exits(book: dict, qs: dict) -> bool:
    held, changed = pt.replay(book)["held"], False
    for t, g in list(book.get("share_protect", {}).items()):
        q = qs.get(t) or {}
        if t not in held or not q.get("live"):
            continue
        market = pt.fill_price("sell", q)
        if g["stop"] and q["price"] <= g["stop"]:
            price, reason = min(market, g["stop"]), "stop"
        elif g["target"] and market >= g["target"]:
            price, reason = g["target"], "target"
        else:
            continue
        _append(book, "sell", t, held[t]["shares"], price, reason)
        del book["share_protect"][t]
        changed = True
    return changed


def _entry_fill(w: dict, q: dict) -> float | None:
    market = pt.fill_price("buy", q)
    if w["kind"] == "limit":
        return w["price"] if market <= w["price"] else None
    return max(market, w["price"]) if q["price"] >= w["price"] else None


def _entries(book: dict, qs: dict, futures_quotes: dict) -> tuple[list[dict], bool]:
    now, filled, changed = pt._now(), [], False
    for w in list(book.get("share_waiting", [])):
        q, ended, price = qs.get(w["ticker"]) or {}, None, None
        if now >= datetime.fromisoformat(w["until"]):
            ended = "expired"
        elif not _can_trade() or not q.get("live") or (price := _entry_fill(w, q)) is None:
            continue
        elif round(w["shares"] * price, 2) > pt.free_cash(book, futures_quotes):
            ended = "cash"
        book["share_waiting"].remove(w)
        changed = True
        if ended:
            book["share_ended"] = {"ticker": w["ticker"], "shares": w["shares"], "price": w["price"],
                                   "why": ended, "at": now.isoformat()}
        else:
            _append(book, "buy", w["ticker"], w["shares"], price, "entry", w["id"])
            protect(book, w["ticker"], price, w["stop_away"], w["target_away"])
            filled.append(w)
    return filled, changed


def run_rules() -> dict:
    """Fill or end what is due; returns the current book."""
    book = pt._load()
    names = active(book)
    if not names or (not _can_trade() and not book.get("share_waiting")):
        return book
    qs = _quotes(names) if _can_trade() else {}
    futures_quotes = pf.held_quotes(book) if book.get("share_waiting") else {}
    with pt._lock:
        book = pt._load()
        sold = _exits(book, qs) if _can_trade() else False
        filled, changed = _entries(book, qs, futures_quotes)
        if sold or changed:
            pt._save(book)
            practice_stream.book_changed()
    if filled:
        pf._tag("shares", [(w["id"], w["ticker"], w.get("frame")) for w in filled])
    return book


# --- setting them ----------------------------------------------------------
def _dollars(raw, label: str) -> float | None:
    """An amount of at least a cent; blank means none."""
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a dollar amount") from None
    if not (math.isfinite(value) and value >= 0.01):
        raise ValueError(f"{label} must be at least $0.01")
    return round(value, 2)


def distances(stop, target, price: float) -> tuple[float | None, float | None]:
    """The two distances in dollars a share, checked against the price paid."""
    stop, target = _dollars(stop, "stop"), _dollars(target, "target")
    if stop and stop >= price:
        raise ValueError(f"A stop ${stop:,.2f} away is more than the share price. Enter how far below, in dollars a share.")
    return stop, target


def protect(book: dict, ticker: str, price: float, stop: float | None, target: float | None) -> None:
    if stop or target:
        book.setdefault("share_protect", {})[ticker] = {
            "stop": round(price - stop, 4) if stop else None, "target": round(price + target, 4) if target else None}


def set_exits(ticker, stop, target) -> dict:
    """Set, change or clear (blank) the stop and target PRICES on shares already held."""
    ticker = pt.clean_ticker(ticker)
    stop, target = _dollars(stop, "stop"), _dollars(target, "target")
    price = (_quotes([ticker]).get(ticker) or {}).get("price")
    if not price:
        raise ValueError(f"No price for {ticker} right now, so nothing was changed.")
    if stop and stop >= price:
        raise ValueError(f"The stop has to be below the current price of ${price:,.2f}, or it would sell right away.")
    if target and target <= price:
        raise ValueError(f"The target has to be above the current price of ${price:,.2f}, or it would sell right away.")
    with pt._lock:
        book = pt._load()
        if ticker not in pt.replay(book)["held"]:
            raise ValueError(f"You don't hold {ticker} any more.")
        book.setdefault("share_protect", {})[ticker] = {"stop": stop, "target": target}
        if not stop and not target:
            del book["share_protect"][ticker]
        pt._save(book)
    pf.ensure_watch()
    return {"stop": stop, "target": target}


def _until(now: datetime) -> datetime:
    hour, minute = market_calendar.close_time(now.date()) or (16, 0)
    end = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return end if now < end else end + timedelta(days=1)      # only the demo trades after the close


def place_entry(ticker, shares, entry_price, stop_away, target_away, client_id=None, frame=None) -> dict:
    """Leave a buy waiting for ``entry_price``; both exits required, since the point is to
    walk away. Returns the waiting buy, or its fill when a retry arrives after it."""
    ticker, shares = pt.clean_ticker(ticker), pt.clean_shares(shares)
    price = _dollars(entry_price, "entry price")
    if not price:
        raise ValueError("Enter an entry price.")
    stop, target = distances(stop_away, target_away, price)
    if not stop or not target:
        raise ValueError("Set a stop and a target, so the game can close the trade for you.")
    if not _can_trade():
        raise ValueError(pt.CLOSED)
    q = _quotes([ticker]).get(ticker) or {}
    if not q.get("live"):
        raise ValueError(f"No live price for {ticker} right now, so nothing was set up.")
    if abs(price - q["price"]) > 0.2 * q["price"]:
        raise ValueError(f"${price:,.2f} is too far from {ticker}'s price of ${q['price']:,.2f}. Check the entry price.")
    futures_quotes, now = pf.held_quotes(pt._load()), pt._now()
    with pt._lock:
        book = pt._load()
        if client_id:
            done = next((x for x in [*book.get("share_waiting", []), *book["trades"]]
                         if client_id in (x.get("id"), x.get("client_id"))), None)
            if done:
                return done
        if ticker in pt.replay(book)["held"]:
            raise ValueError(f"You already hold {ticker}. Sell it before setting up the next trade.")
        if any(w["ticker"] == ticker for w in book.get("share_waiting", [])):
            raise ValueError(f"You already have a {ticker} entry waiting. Cancel it first.")
        free = pt.free_cash(book, futures_quotes)
        if round(shares * price, 2) > free:
            raise ValueError(f"{shares:,} {ticker} at that price costs ${shares * price:,.2f} and you have "
                             f"${free:,.2f} of free practice cash.")
        w = {"id": client_id or uuid.uuid4().hex, "ticker": ticker, "shares": shares, "price": price,
             "kind": "limit" if price <= pt.fill_price("buy", q) else "stop",
             "stop_away": stop, "target_away": target, "frame": frame,
             "at": now.isoformat(), "until": _until(now).isoformat()}
        book.setdefault("share_waiting", []).append(w)
        book.pop("share_ended", None)
        pt._save(book)
    pf.ensure_watch()
    return copy.deepcopy(w)


def cancel_entry(entry_id) -> None:
    with pt._lock:
        book = pt._load()
        rest = [w for w in book.get("share_waiting", []) if w["id"] != entry_id]
        if len(rest) == len(book.get("share_waiting", [])):
            raise ValueError("That entry isn't waiting any more: it filled or already ended.")
        book["share_waiting"] = rest
        pt._save(book)
    practice_stream.book_changed()


def view(book: dict, quotes: dict) -> dict:
    return {"waiting": [{**w, "now": (quotes.get(w["ticker"]) or {}).get("price"),
                         "stop": round(w["price"] - w["stop_away"], 4), "target": round(w["price"] + w["target_away"], 4)}
                        for w in book.get("share_waiting", [])],
            "entry_ended": book.get("share_ended")}
