"""Play-money micro futures (MES, MNQ, M2K, MYM) for the Day Trader game.

Same rules as practice_trading.py, whose saved game this extends: ZERO AUTHORITY,
quotes are only READ, and there is no route to a real order. Fills live in the
book's ``futures`` list; position, fees and P/L derive from it (``replay``).

Kept close to real life on purpose:
- buys pay the ask, sales get the bid, each side of each contract costs ``FEE``;
- a stop fills at the market once touched, so it can slip past its price; a target
  fills only at its own price;
- every open contract ties up a deposit (``margin``), and if the account falls
  below half of it everything is closed;
- a position stays on ITS contract month (never repriced onto the next one), and is
  closed at the market on that month's roll day.

Stops, targets and those closes are checked on every screen refresh and by a small
background watcher that runs only while a position is open.
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
from datetime import date, datetime, timedelta

import accounts
import config
import data_handler
import practice_charts
import practice_stream
import practice_trading as pt

logger = logging.getLogger(__name__)

# Only contracts on the quarterly index calendar (``_MONTHS``, ``_roll_day``) belong here.
# margin_pct approximates a broker's deposit as a share of the contract's value.
CONTRACTS = {
    "MES": {"name": "S&P 500", "point_value": 5.0, "tick": 0.25, "margin_pct": 0.08, "stop": 5, "target": 5},
    "MNQ": {"name": "Nasdaq 100", "point_value": 2.0, "tick": 0.25, "margin_pct": 0.10, "stop": 20, "target": 20},
    "M2K": {"name": "Russell 2000", "point_value": 5.0, "tick": 0.1, "margin_pct": 0.10, "stop": 4, "target": 4},
    "MYM": {"name": "Dow", "point_value": 0.5, "tick": 1.0, "margin_pct": 0.08, "stop": 40, "target": 40},
}
FEE = 2.25                       # per contract, per side
MAX_CONTRACTS = 100
MAX_QUOTE_AGE_SECONDS = 60
QUOTE_CACHE_SECONDS = 1.5        # shared by the screen's poll and the watcher
WATCH_SECONDS = 5
TICK_SECONDS = 0.25              # the watcher's fastest pace, on streamed prices
LIQUIDATE_AT = 0.5               # of the deposit
_MONTHS = ((3, "H"), (6, "M"), (9, "U"), (12, "Z"))

_cache: dict[str, tuple[float, dict]] = {}
_watch_lock = threading.Lock()
_wanted = threading.Event()
_watcher: threading.Thread | None = None


# --- contracts and hours ---------------------------------------------------
def _roll_day(year: int, month: int) -> date:
    """Monday of expiration week (expiration is the month's third Friday)."""
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14 - 4)


def front_contract(root: str, today: date) -> str:
    """The quarterly contract being traded, e.g. MES -> /MESH27."""
    for year in (today.year, today.year + 1):
        for month, code in _MONTHS:
            if today < _roll_day(year, month):
                return f"/{root}{code}{year % 100:02d}"
    raise AssertionError("unreachable")


def _root(contract: str) -> str:
    return contract[1:-3]


def current_contract(root: str) -> str:
    """The contract being held for this root, else the front month."""
    held = replay(pt._load())["held"]
    return next((c for c in held if _root(c) == root), front_contract(root, pt._now().date()))


def _must_roll(contract: str, today: date) -> bool:
    month = next(m for m, code in _MONTHS if code == contract[-3])
    return today >= _roll_day(2000 + int(contract[-2:]), month)


def is_open(now: datetime | None = None) -> bool:
    """Sunday 6 PM to Friday 5 PM ET with a 5–6 PM break each day. Holiday halts
    aren't listed: the quotes stop then, and a stale quote never fills."""
    now = now or pt._now()
    day, hour = now.weekday(), now.hour
    if day == 5:
        return False
    if day == 6:
        return hour >= 18
    if day == 4:
        return hour < 17
    return hour != 17


def _quote(raw: dict) -> dict:
    price, stamp = raw.get("last") or raw.get("mark") or raw.get("close"), raw.get("quoteTimeMs")
    return {"price": price, "bid": raw.get("bid"), "ask": raw.get("ask"),
            "live": bool(stamp) and time.time() - stamp / 1000 <= MAX_QUOTE_AGE_SECONDS} if price else {}


def quotes(contracts) -> dict[str, dict]:
    """{contract: {price, bid, ask, live}} — Schwab only: the stream when it is up
    (practice_stream), else quotes over HTTP."""
    if config.demo_enabled():
        return {}
    contracts = list(dict.fromkeys(contracts))
    streamed = {c: _quote(s) for c in contracts if (s := practice_stream.quote(c))}
    rest = [c for c in contracts if c not in streamed]
    return {**streamed, **(_polled(rest) if rest else {})}


def _polled(contracts: list[str]) -> dict[str, dict]:
    clock = time.monotonic()
    if any(clock - _cache.get(c, (-1e9, {}))[0] > QUOTE_CACHE_SECONDS for c in contracts):
        try:
            raw = data_handler.client().get_quotes(contracts)
        except Exception as e:  # noqa: BLE001 — not connected / a blip: no price
            logger.info("practice futures quotes unavailable: %s", e)
            raw = {}
        for c in contracts:
            _cache[c] = (clock, _quote(raw.get(c) or {}))
            if _cache[c][1].get("live"):
                practice_charts.record(c, _cache[c][1]["price"])     # the futures chart, see practice_charts
    return {c: _cache[c][1] for c in contracts if _cache[c][1]}


# --- derivation ------------------------------------------------------------
def replay(book: dict) -> dict:
    """Net cash effect, open positions (``qty`` is negative when short) and each
    fill's result after the fees on both sides."""
    cash = fees = 0.0
    held: dict[str, dict] = {}
    rows = []
    for f in book.get("futures", []):
        c, signed = f["contract"], f["qty"] if f["side"] == "buy" else -f["qty"]
        pv = CONTRACTS[_root(c)]["point_value"]
        fee = f["fee"] * f["qty"]
        cash -= fee
        fees += fee
        p = held.setdefault(c, {"qty": 0, "avg": 0.0, "entry_fees": 0.0})
        row = {**f, "pnl": None}
        closing = min(abs(p["qty"]), f["qty"]) if p["qty"] * signed < 0 else 0
        if closing:
            way = 1 if p["qty"] > 0 else -1
            gross = (f["price"] - p["avg"]) * way * closing * pv
            entry_fees = p["entry_fees"] * closing / abs(p["qty"])
            cash += gross
            row["pnl"] = round(gross - entry_fees - f["fee"] * closing, 2)
            p["qty"] -= way * closing
            p["entry_fees"] -= entry_fees
        opening = f["qty"] - closing
        if opening:
            total = abs(p["qty"]) + opening
            p["avg"] = (p["avg"] * abs(p["qty"]) + f["price"] * opening) / total
            p["qty"] += opening if signed > 0 else -opening
            p["entry_fees"] += f["fee"] * opening
        if not p["qty"]:
            del held[c]
        rows.append(row)
    return {"cash": cash, "fees": round(fees, 2), "held": held, "fills": rows}


def _mark(contract: str, p: dict, qs: dict) -> dict:
    """Open P/L (before the exit fee) and the deposit for one position."""
    spec = CONTRACTS[_root(contract)]
    price = (qs.get(contract) or {}).get("price")
    pnl = (price - p["avg"]) * p["qty"] * spec["point_value"] if price else None
    return {"price": price, "pnl": pnl,
            "margin": abs(p["qty"]) * (price or p["avg"]) * spec["point_value"] * spec["margin_pct"]}


def totals(book: dict, qs: dict) -> dict:
    """{open_pnl, margin} over every open position (an unpriced one adds no P/L)."""
    marks = [_mark(c, p, qs) for c, p in replay(book)["held"].items()]
    return {"open_pnl": sum(m["pnl"] or 0 for m in marks), "margin": sum(m["margin"] for m in marks)}


def held_quotes(book: dict) -> dict:
    held = replay(book)["held"]
    return quotes(held) if held else {}


# --- fills -----------------------------------------------------------------
def _append(book: dict, contract: str, side: str, qty: int, price: float,
            reason: str, client_id: str | None = None) -> dict:
    fill = {"contract": contract, "side": side, "qty": qty, "price": round(price, 4),
            "fee": FEE, "at": pt._now().isoformat(), "reason": reason, "client_id": client_id}
    before = replay(book)["held"].get(contract, {}).get("qty", 0)
    book.setdefault("futures", []).append(fill)
    after = replay(book)["held"].get(contract, {}).get("qty", 0)
    if before * after <= 0:      # flat or flipped: the old stop and target are done
        book.setdefault("protect", {}).pop(contract, None)
    return fill


def _exits(book: dict, qs: dict) -> list[tuple[str, float, str]]:
    """(contract, price, reason) for every position that must close right now."""
    held = replay(book)["held"]
    live = {c: p for c, p in held.items() if (qs.get(c) or {}).get("live")}
    t = totals(book, qs)
    broke = pt.replay(book)["cash"] + t["open_pnl"] < t["margin"] * LIQUIDATE_AT
    today = pt._now().date()
    out = []
    for c, p in live.items():
        q, way = qs[c], 1 if p["qty"] > 0 else -1
        market = pt.fill_price("sell" if way > 0 else "buy", q)
        guard = book.get("protect", {}).get(c, {})
        stop, target = guard.get("stop"), guard.get("target")
        if stop is not None and (q["price"] - stop) * way <= 0:
            out.append((c, min(market, stop) if way > 0 else max(market, stop), "stop"))
        elif target is not None and (market - target) * way >= 0:
            out.append((c, target, "target"))
        elif broke:
            out.append((c, market, "margin"))
        elif _must_roll(c, today):
            out.append((c, market, "roll"))
    return out


def run_rules() -> dict:
    """Fill any stop, target, margin or roll-day close; returns the current book."""
    book = pt._load()
    if not replay(book)["held"] or not is_open():
        return book
    qs = held_quotes(book)
    with pt._lock:
        book = pt._load()
        exits = _exits(book, qs)
        for c, price, reason in exits:
            qty = replay(book)["held"][c]["qty"]
            _append(book, c, "sell" if qty > 0 else "buy", abs(qty), price, reason)
        if exits:
            pt._save(book)
            practice_stream.book_changed()
    return book


def _points(raw, tick: float, label: str) -> float | None:
    """A distance in points, snapped to the tick; blank means none."""
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number of points") from None
    if not (math.isfinite(value) and value >= tick):
        raise ValueError(f"{label} must be at least {tick} points")
    return round(round(value / tick) * tick, 4)


def order(side: str, root: str, qty, stop_points=None, target_points=None,
          close_only: bool = False, client_id: str | None = None) -> dict:
    """Fill one practice futures order at the market, or raise ValueError saying why
    not. Selling while flat opens a short. ``close_only`` never opens or flips, so a
    Close tap that loses a race with the stop can't start a new trade."""
    if side not in ("buy", "sell"):
        raise ValueError("choose buy or sell")
    spec = CONTRACTS.get(root)
    if not spec:
        raise ValueError(f"choose one of {', '.join(CONTRACTS)}")
    if isinstance(qty, bool) or not isinstance(qty, int) or not 1 <= qty <= MAX_CONTRACTS:
        raise ValueError(f"contracts must be a whole number from 1 to {MAX_CONTRACTS}")
    stop = _points(stop_points, spec["tick"], "stop")
    target = _points(target_points, spec["tick"], "target")
    if config.demo_enabled():
        raise ValueError("Micro futures need live prices, so they don't work in demo mode.")
    if not is_open():
        raise ValueError("Futures are closed right now. They trade Sunday 6 PM to Friday 5 PM ET, "
                         "with a break from 5 to 6 PM each day.")
    book = run_rules()
    front = front_contract(root, pt._now().date())
    held = replay(book)["held"]
    contract = next((c for c in held if _root(c) == root), front)
    qs = quotes([*held, contract])
    if not (qs.get(contract) or {}).get("live"):
        raise ValueError(f"No live price for {root} right now, so nothing was traded. "
                         "Check that Schwab is connected and sends live futures prices.")
    price = pt.fill_price(side, qs[contract])
    way = 1 if side == "buy" else -1
    with pt._lock:
        book = pt._load()
        if client_id:
            done = next((f for f in book.get("futures", []) if f.get("client_id") == client_id), None)
            if done:
                return done
        have = replay(book)["held"].get(contract, {}).get("qty", 0)
        if close_only:
            if have * way >= 0:
                raise ValueError(f"That {root} position is already closed.")
            qty = min(qty, abs(have))
        fill = _append(book, contract, side, qty, price, "order", client_id)
        now_have = replay(book)["held"].get(contract, {}).get("qty", 0)
        if abs(now_have) > abs(have) or now_have * have < 0:    # opened, added or flipped
            t = totals(book, qs)
            cash = pt.replay(book)["cash"]
            if cash + t["open_pnl"] < t["margin"]:
                raise ValueError(f"Not enough practice cash: holding that would need a deposit of about "
                                 f"${t['margin']:,.0f} and you'd have ${cash + t['open_pnl']:,.0f}.")
            if stop or target:
                book.setdefault("protect", {})[contract] = {
                    "stop": price - way * stop if stop else None,
                    "target": price + way * target if target else None}
        pt._save(book)
    ensure_watch()
    return fill


def view() -> dict:
    """Everything the Micro futures tab shows."""
    book = run_rules()
    r = replay(book)
    today = pt._now().date()
    fronts = {root: front_contract(root, today) for root in CONTRACTS}
    qs = quotes([*r["held"], *fronts.values()])
    by_root = {_root(c): c for c in r["held"]}
    t = totals(book, qs)
    cash = pt.replay(book)["cash"]
    if r["held"]:
        ensure_watch()
    positions = []
    for c, p in r["held"].items():
        m = _mark(c, p, qs)
        positions.append({
            "contract": c, "root": _root(c), "qty": p["qty"], "avg": round(p["avg"], 4),
            "price": m["price"], "margin": round(m["margin"], 2),
            "pnl": None if m["pnl"] is None else round(m["pnl"], 2),
            "stop": None, "target": None, **book.get("protect", {}).get(c, {})})
    closed = [f for f in r["fills"] if f["pnl"] is not None]
    done_today = [f["pnl"] for f in closed if f["at"][:10] == today.isoformat()]
    return {
        "open": is_open(), "demo": config.demo_enabled(), "fee": FEE,
        "contracts": [{"root": root, **spec, "contract": by_root.get(root, fronts[root]),
                       "tick_value": spec["tick"] * spec["point_value"],
                       "quote": qs.get(by_root.get(root, fronts[root]))}
                      for root, spec in CONTRACTS.items()],
        "positions": positions, "cash": cash, "margin": round(t["margin"], 2),
        "free": round(cash + min(0, t["open_pnl"]) - t["margin"], 2), "open_pnl": round(t["open_pnl"], 2),
        "today": round(sum(done_today), 2), "fees": r["fees"],
        "closes": len(closed), "wins": sum(1 for f in closed if f["pnl"] > 0),
        "fills": r["fills"][::-1][:50], "fill_count": len(r["fills"]),
    }


# --- background watcher ----------------------------------------------------
def _check_all() -> bool:
    """Run the rules for every account's game; True while any position is open."""
    any_open = False
    for account_id in accounts.scheduled_ids():
        try:
            with accounts.use(account_id):
                held = replay(run_rules())["held"]
                if held:
                    any_open = True
                    practice_stream.want(held)
        except Exception as e:  # noqa: BLE001 — one bad book must not stop the others
            logger.warning("practice futures check failed for %s: %s", account_id, e)
            any_open = True
    return any_open


def _watch() -> None:
    global _watcher
    seq = 0
    while True:
        if is_open():        # wake on a streamed price, or every few seconds without one
            time.sleep(min(TICK_SECONDS, WATCH_SECONDS))
            seq = practice_stream.wait(seq, WATCH_SECONDS)
        else:
            time.sleep(60)
        _wanted.clear()
        if _check_all():
            continue
        # A position opened during that check set _wanted again: keep going.
        with _watch_lock:
            if not _wanted.is_set():
                _watcher = None
                return


def ensure_watch() -> None:
    """Start the watcher unless it is already running (it stops itself when flat)."""
    global _watcher
    if os.environ.get("CFM_PRACTICE_WATCH", "").strip() == "0":
        return
    with _watch_lock:
        _wanted.set()
        if _watcher is None or not _watcher.is_alive():
            _watcher = threading.Thread(target=_watch, name="practice-futures", daemon=True)
            _watcher.start()


def resume() -> None:
    """After a restart: pick the watch back up if a game has been saved."""
    if os.path.isdir(pt.STORE_DIR):
        ensure_watch()
