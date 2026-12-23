"""Practice trading — buy and sell shares by hand with PLAY MONEY at live prices.

The 🎮 Day Trader game (its own app view, separate from Freedom). Unlike the day-trade sleeve (``daytrade/``, which
trades by its own rules), every trade here is the operator's own tap.

ZERO AUTHORITY, and no route to a real order: this module only ever READS quotes.
It never imports the executor, never touches state.json, and nothing else in the
app reads its file — so practice results can't reach positions, income, XP or
free cash.

One file per account (``DATA_DIR/practice_trading/<account>.json``; demo mode has
its own). The trade list is the record: cash, positions and P/L are all derived
from it by ``replay``.

Micro futures (``practice_futures.py``) share the same saved game and cash. Stops,
targets and entries that wait for a price are in ``practice_brackets.py``.

Fills are meant to be honest: a buy pays the ASK and a sale gets the BID, only on
a live quote, only while the market is open. Long only, whole shares.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import accounts
import config
import data_handler
import market_calendar

ET = ZoneInfo("America/New_York")
STORE_DIR = os.path.join(config.DATA_DIR, "practice_trading")
DEFAULT_CASH = 10_000.0
MIN_CASH, MAX_CASH = 100.0, 1_000_000.0
MAX_SHARES = 100_000
# A quote older than this is not something you could trade on (delayed data).
MAX_QUOTE_AGE_SECONDS = 300
STARTERS = ("SPY", "QQQ", "AAPL", "NVDA", "TSLA")
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,7}$")
_lock = threading.RLock()
CLOSED = ("The market is closed. Practice trades fill at live prices, so they "
          "work only while the market is open (normally 9:30–4:00 ET on weekdays).")


# --- storage ---------------------------------------------------------------
def _path() -> str:
    suffix = ".demo" if config.demo_enabled() else ""
    return os.path.join(STORE_DIR, f"{accounts.active_id()}{suffix}.json")


def _new_game(cash: float) -> dict:
    return {"starting_cash": round(cash, 2), "started_at": _now().isoformat(), "trades": []}


def _load() -> dict:
    """The saved game. A corrupt file raises rather than quietly starting over."""
    try:
        with open(_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {**_new_game(DEFAULT_CASH), "past_games": []}


def _save(book: dict) -> None:
    os.makedirs(STORE_DIR, exist_ok=True)
    path = _path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(book, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


# --- market ----------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(ET)


def market_open(now: datetime | None = None) -> bool:
    now = now or _now()
    close = market_calendar.close_time(now.date())
    return close is not None and (9, 30) <= (now.hour, now.minute) < close


def clean_ticker(raw) -> str:
    ticker = str(raw or "").strip().upper()
    if not _TICKER.match(ticker):
        raise ValueError("enter a stock or ETF ticker, like SPY")
    return ticker


def clean_shares(shares) -> int:
    if isinstance(shares, bool) or not isinstance(shares, int) or not 1 <= shares <= MAX_SHARES:
        raise ValueError(f"shares must be a whole number from 1 to {MAX_SHARES:,}")
    return shares


def quotes(tickers) -> dict[str, dict]:
    """{ticker: {price, bid, ask, live, as_of_ms}}. ``live`` is what a fill needs;
    a fallback price (a cached close) is still shown, but can't be traded on."""
    tickers = list(dict.fromkeys(tickers))
    out: dict[str, dict] = {}
    if not tickers:
        return out
    demo = config.demo_enabled()
    if not demo:
        import practice_stream
        raw = {t: s for t in tickers if (s := practice_stream.quote(t))}
        try:
            rest = [t for t in tickers if t not in raw]
            if rest:
                raw.update(data_handler.client().get_quotes(rest))
        except Exception:  # noqa: BLE001 — not connected / a blip: fall back below
            pass
        for t in tickers:
            q = raw.get(t) or {}
            price = q.get("last") or q.get("mark") or q.get("close")
            if not price:
                continue
            stamp = q.get("quoteTimeMs")
            fresh = bool(stamp) and time.time() - stamp / 1000 <= MAX_QUOTE_AGE_SECONDS
            out[t] = {"price": price, "bid": q.get("bid"), "ask": q.get("ask"),
                      "live": fresh, "as_of_ms": stamp}
    missing = [t for t in tickers if t not in out]
    for t, q in (data_handler.latest_quotes(missing) if missing else {}).items():
        if q and q.get("price"):
            out[t] = {"price": float(q["price"]), "bid": None, "ask": None,
                      "live": demo, "as_of_ms": None}
    return out


def fill_price(side: str, quote: dict) -> float:
    """Buy at the ask, sell at the bid; the last price when there is no usable
    two-sided quote."""
    bid, ask = quote.get("bid"), quote.get("ask")
    if bid and ask and 0 < bid <= ask:
        return round(ask if side == "buy" else bid, 4)
    return round(quote["price"], 4)


# --- derivation ------------------------------------------------------------
def replay(book: dict) -> dict:
    """Cash, open positions (average cost) and each sale's P/L, from the trades."""
    import practice_futures
    cash = float(book["starting_cash"]) + practice_futures.replay(book)["cash"]
    held: dict[str, dict] = {}
    rows = []
    for t in book["trades"]:
        amount = t["shares"] * t["price"]
        row = {**t, "amount": round(amount, 2), "pnl": None}
        if t["side"] == "buy":
            cash -= amount
            p = held.setdefault(t["ticker"], {"shares": 0, "cost": 0.0})
            p["shares"] += t["shares"]
            p["cost"] += amount
        else:
            cash += amount
            p = held[t["ticker"]]
            cost = p["cost"] * t["shares"] / p["shares"]
            row["pnl"] = round(amount - cost, 2)
            p["shares"] -= t["shares"]
            p["cost"] -= cost
            if not p["shares"]:
                del held[t["ticker"]]
        rows.append(row)
    return {"cash": round(cash, 2), "held": held, "trades": rows}


def free_cash(book: dict, futures_quotes: dict) -> float:
    """Cash not needed by open futures (their deposit and any loss so far)."""
    import practice_futures
    fut = practice_futures.totals(book, futures_quotes)
    return replay(book)["cash"] + min(0, fut["open_pnl"]) - fut["margin"]


def view(ticker: str | None = None) -> dict:
    """Everything the Day Trader screen shows."""
    looked_up = clean_ticker(ticker) if ticker else None
    import practice_brackets
    import practice_futures
    practice_futures.run_rules()
    book = practice_brackets.run_rules()
    r = replay(book)
    fut = practice_futures.totals(book, practice_futures.held_quotes(book))
    recent = [t["ticker"] for t in reversed(book["trades"])]
    active = practice_brackets.active(book)
    if active:
        practice_futures.ensure_watch()
    must = list(dict.fromkeys([*r["held"], *active]))
    watch = list(dict.fromkeys([*must, *recent, *STARTERS]))[:max(8, len(must))]
    qs = quotes([*watch, *([looked_up] if looked_up else [])])

    positions, value, unpriced = [], 0.0, []
    for t, p in r["held"].items():
        price = (qs.get(t) or {}).get("price")
        if price is None:
            unpriced.append(t)
        worth = p["shares"] * price if price is not None else p["cost"]
        value += worth
        positions.append({
            "ticker": t, "shares": p["shares"], "avg_cost": round(p["cost"] / p["shares"], 4),
            "price": price, "value": round(worth, 2),
            "pnl": round(worth - p["cost"], 2) if price is not None else None,
            "pnl_pct": round((worth / p["cost"] - 1) * 100, 2) if price is not None else None,
            "stop": None, "target": None, **book.get("share_protect", {}).get(t, {}),
        })
    today = _now().date().isoformat()
    sales = [t for t in [*r["trades"], *practice_futures.replay(book)["fills"]] if t["pnl"] is not None]
    total = r["cash"] + value + fut["open_pnl"]
    start = book["starting_cash"]
    return {
        "market_open": market_open(), "demo": config.demo_enabled(),
        "starting_cash": start, "started_at": book["started_at"],
        "cash": r["cash"], "free": round(r["cash"] + min(0, fut["open_pnl"]) - fut["margin"], 2),
        "futures_margin": round(fut["margin"], 2),
        "total": round(total, 2),
        "pnl": round(total - start, 2), "pnl_pct": round((total / start - 1) * 100, 2),
        "realized_today": round(sum(t["pnl"] for t in sales if t["at"][:10] == today), 2),
        "sales": len(sales), "wins": sum(1 for t in sales if t["pnl"] > 0),
        **practice_brackets.view(book, qs),
        "positions": positions, "unpriced": unpriced,
        "trades": r["trades"][::-1][:50], "trade_count": len(r["trades"]),
        "watch": watch, "quotes": qs, "past_games": len(book.get("past_games", [])),
    }


# --- actions ---------------------------------------------------------------
def order(side: str, ticker, shares, client_id: str | None = None, stop_away=None, target_away=None) -> dict:
    """Fill one practice order now, or raise ValueError saying why not. A buy can set a
    stop and target, in dollars a share from its fill; blank keeps any already set. A
    repeat of the same ``client_id`` (a retry after a timeout) returns the first fill."""
    if side not in ("buy", "sell"):
        raise ValueError("choose buy or sell")
    ticker = clean_ticker(ticker)
    shares = clean_shares(shares)
    if not config.demo_enabled() and not market_open():
        raise ValueError(CLOSED)
    quote = quotes([ticker]).get(ticker)
    if not quote:
        raise ValueError(f"No price found for {ticker}. Check the ticker.")
    if not quote["live"]:
        raise ValueError(f"No live price for {ticker} right now, so nothing was traded. "
                         "Check that Schwab is connected and try again.")
    price = fill_price(side, quote)
    import practice_brackets
    import practice_futures
    stop, target = practice_brackets.distances(stop_away, target_away, price) if side == "buy" else (None, None)
    futures_quotes = practice_futures.held_quotes(practice_brackets.run_rules())
    with _lock:
        book = _load()
        if client_id:
            done = next((t for t in book["trades"] if t.get("client_id") == client_id), None)
            if done:
                return done
        r = replay(book)
        if any(w["ticker"] == ticker for w in book.get("share_waiting", [])):
            raise ValueError(f"You have a {ticker} entry waiting. Cancel it before trading {ticker} now.")
        free = free_cash(book, futures_quotes)
        if side == "buy" and round(shares * price, 2) > free:
            raise ValueError(f"{shares:,} {ticker} costs ${shares * price:,.2f} and you have "
                             f"${free:,.2f} of free practice cash. "
                             f"You can afford {max(0, math.floor(free / price)):,}.")
        have = r["held"].get(ticker, {}).get("shares", 0)
        if side == "sell" and shares > have:
            raise ValueError(f"You hold {have:,} practice shares of {ticker}.")
        trade = {"side": side, "ticker": ticker, "shares": shares, "price": price,
                 "at": _now().isoformat(), "client_id": client_id}
        book["trades"].append(trade)
        book.pop("share_ended", None)
        if side == "sell" and shares == have:
            book.get("share_protect", {}).pop(ticker, None)
        practice_brackets.protect(book, ticker, price, stop, target)
        _save(book)
    if stop or target:
        practice_futures.ensure_watch()
    return trade


def reset(starting_cash=None) -> None:
    """Start over. The finished game's trades are kept under ``past_games``."""
    try:
        cash = float(DEFAULT_CASH if starting_cash is None else starting_cash)
    except (TypeError, ValueError):
        raise ValueError("starting cash must be a number") from None
    if not MIN_CASH <= cash <= MAX_CASH:  # also refuses NaN
        raise ValueError(f"starting cash must be ${MIN_CASH:,.0f} to ${MAX_CASH:,.0f}")
    with _lock:
        book = _load()
        past = book.pop("past_games", [])
        if book["trades"] or book.get("futures"):
            book.pop("waiting", None)
            book.pop("share_waiting", None)
            past.append({**book, "ended_at": _now().isoformat()})
        _save({**_new_game(cash), "past_games": past})
