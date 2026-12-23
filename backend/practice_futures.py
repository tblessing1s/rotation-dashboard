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

An order can also WAIT for a price (``place_entry``, the book's ``waiting`` list, one per
contract, only while flat in it, always with a stop and a target). Better than the market
it is a limit order and fills at its own price; worse, it is a stop order and fills at
the market once touched. It ends unfilled at the day's 5 PM ET close.

Entries, stops, targets and those closes are checked on every screen refresh and by a
small background watcher that runs only while a position is open or an entry waits. The
watcher also runs practice_brackets.py, the same for shares.
"""
from __future__ import annotations

import copy
import logging
import math
import os
import threading
import time
import uuid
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
MAX_ENTRY_AWAY = 0.05            # of the price; further is most likely a typo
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
    """The contract being held or waited for on this root, else the front month."""
    book = pt._load()
    return next((c for c in _active(book) if _root(c) == root), front_contract(root, pt._now().date()))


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


def _active(book: dict) -> list[str]:
    """Contracts with a position or a waiting entry."""
    return list(dict.fromkeys([*replay(book)["held"], *(w["contract"] for w in book.get("waiting", []))]))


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


def _entry_fill(w: dict, q: dict) -> float | None:
    """The price a waiting entry fills at right now, or None while it waits."""
    way = 1 if w["side"] == "buy" else -1
    market = pt.fill_price(w["side"], q)
    if w["kind"] == "limit":
        return w["price"] if (market - w["price"]) * way <= 0 else None
    if (q["price"] - w["price"]) * way < 0:
        return None
    return max(market, w["price"]) if way > 0 else min(market, w["price"])


def _short_of_cash(book: dict, qs: dict) -> str | None:
    t, cash = totals(book, qs), pt.replay(book)["cash"]
    if cash + t["open_pnl"] >= t["margin"]:
        return None
    return (f"Not enough practice cash: holding that would need a deposit of about "
            f"${t['margin']:,.0f} and you'd have ${cash + t['open_pnl']:,.0f}.")


def _protect(book: dict, contract: str, side: str, price: float, stop, target) -> None:
    way = 1 if side == "buy" else -1
    book.setdefault("protect", {})[contract] = {
        "stop": round(price - way * stop, 4) if stop else None,
        "target": round(price + way * target, 4) if target else None}


def _entries(book: dict, qs: dict) -> tuple[dict, list[dict], bool]:
    """(book, entries filled, changed) after filling or ending the waiting entries."""
    now, filled, changed = pt._now(), [], False
    for w in list(book.get("waiting", [])):
        q, ended = qs.get(w["contract"]) or {}, None
        if now >= datetime.fromisoformat(w["until"]):
            ended = "expired"
        elif _must_roll(w["contract"], now.date()):
            ended = "roll"
        elif not is_open(now) or not q.get("live") or (price := _entry_fill(w, q)) is None:
            continue
        rest = [x for x in book["waiting"] if x["id"] != w["id"]]
        if not ended:
            trial = copy.deepcopy(book)
            _append(trial, w["contract"], w["side"], w["qty"], price, "entry", w["id"])
            if _short_of_cash(trial, qs):
                ended = "cash"
            else:
                book = trial
                _protect(book, w["contract"], w["side"], price, w["stop_points"], w["target_points"])
                filled.append(w)
        book["waiting"], changed = rest, True
        if ended:
            book["entry_ended"] = {"root": _root(w["contract"]), "side": w["side"], "qty": w["qty"],
                                   "price": w["price"], "why": ended, "at": now.isoformat()}
    return book, filled, changed


def _tag(market: str, filled: list[tuple]) -> None:
    """Store the chart's read for the journal on each (id, symbol, frame) filled. It fetches candles, so it runs beside the
    watcher: a slow answer must not hold up a stop."""
    import practice_journal
    account = accounts.active_id()

    def run():
        with accounts.use(account):
            for entry in filled:
                practice_journal.capture(market, *entry)
    threading.Thread(target=run, name="practice-journal", daemon=True).start()


def run_rules() -> dict:
    """Fill or end any waiting entry, and fill any stop, target, margin or roll-day
    close; returns the current book."""
    book = pt._load()
    if not book.get("waiting") and (not replay(book)["held"] or not is_open()):
        return book
    qs = quotes(_active(book)) if is_open() else {}
    with pt._lock:
        book = pt._load()
        exits = _exits(book, qs)
        for c, price, reason in exits:
            qty = replay(book)["held"][c]["qty"]
            _append(book, c, "sell" if qty > 0 else "buy", abs(qty), price, reason)
        book, filled, changed = _entries(book, qs)
        if exits or changed:
            pt._save(book)
            practice_stream.book_changed()
    if filled:
        _tag("futures", [(w["id"], _root(w["contract"]), w.get("frame")) for w in filled])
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


def _checked(side, root, qty) -> dict:
    """The contract's spec, or ValueError on an order that can't be right."""
    if side not in ("buy", "sell"):
        raise ValueError("choose buy or sell")
    spec = CONTRACTS.get(root)
    if not spec:
        raise ValueError(f"choose one of {', '.join(CONTRACTS)}")
    if isinstance(qty, bool) or not isinstance(qty, int) or not 1 <= qty <= MAX_CONTRACTS:
        raise ValueError(f"contracts must be a whole number from 1 to {MAX_CONTRACTS}")
    return spec


def _tradable() -> None:
    if config.demo_enabled():
        raise ValueError("Micro futures need live prices, so they don't work in demo mode.")
    if not is_open():
        raise ValueError("Futures are closed right now. They trade Sunday 6 PM to Friday 5 PM ET, "
                         "with a break from 5 to 6 PM each day.")


def _no_price(root: str) -> ValueError:
    return ValueError(f"No live price for {root} right now, so nothing was traded. "
                      "Check that Schwab is connected and sends live futures prices.")


def _day_end(now: datetime) -> datetime:
    """The next 5 PM ET, when the futures day closes."""
    end = now.replace(hour=17, minute=0, second=0, microsecond=0)
    return end if now < end else end + timedelta(days=1)


def place_entry(side: str, root: str, qty, entry_price, stop_points, target_points,
                client_id: str | None = None, frame: str | None = None) -> dict:
    """Leave an order waiting for ``entry_price``. Both exits are required: the point is
    to walk away. Returns the waiting entry, or its fill when a retry arrives after it."""
    spec = _checked(side, root, qty)
    stop = _points(stop_points, spec["tick"], "stop")
    target = _points(target_points, spec["tick"], "target")
    if not stop or not target:
        raise ValueError("Set a stop and a target, so the game can close the trade for you.")
    try:
        price = float(entry_price)
    except (TypeError, ValueError):
        raise ValueError("entry price must be a number") from None
    if not (math.isfinite(price) and price > 0):
        raise ValueError("entry price must be a number above zero")
    price = round(round(price / spec["tick"]) * spec["tick"], 4)
    _tradable()
    book = run_rules()
    now = pt._now()
    contract = front_contract(root, now.date())
    qs = quotes([*_active(book), contract])
    q = qs.get(contract) or {}
    if not q.get("live"):
        raise _no_price(root)
    if abs(price - q["price"]) > MAX_ENTRY_AWAY * q["price"]:
        raise ValueError(f"{price:,.2f} is too far from {root}'s price of {q['price']:,.2f}. Check the entry price.")
    market, way = pt.fill_price(side, q), 1 if side == "buy" else -1
    with pt._lock:
        book = pt._load()
        if client_id:
            done = next((x for x in [*book.get("waiting", []), *book.get("futures", [])]
                         if client_id in (x.get("id"), x.get("client_id"))), None)
            if done:
                return done
        if any(_root(c) == root for c in replay(book)["held"]):
            raise ValueError(f"You already have a {root} trade open. Close it before setting up the next one.")
        if any(_root(w["contract"]) == root for w in book.get("waiting", [])):
            raise ValueError(f"You already have a {root} entry waiting. Cancel it first.")
        w = {"id": client_id or uuid.uuid4().hex, "contract": contract, "side": side, "qty": qty, "price": price,
             "kind": "limit" if (price - market) * way <= 0 else "stop",
             "stop_points": stop, "target_points": target, "frame": frame,
             "at": now.isoformat(), "until": _day_end(now).isoformat()}
        trial = copy.deepcopy(book)
        _append(trial, contract, side, qty, price, "entry")
        problem = _short_of_cash(trial, {**qs, contract: {**q, "price": price}})
        if problem:
            raise ValueError(problem)
        book.setdefault("waiting", []).append(w)
        book.pop("entry_ended", None)
        pt._save(book)
    ensure_watch()
    return w


def cancel_entry(entry_id) -> None:
    with pt._lock:
        book = pt._load()
        rest = [w for w in book.get("waiting", []) if w["id"] != entry_id]
        if len(rest) == len(book.get("waiting", [])):
            raise ValueError("That entry isn't waiting any more: it filled or already ended.")
        book["waiting"] = rest
        pt._save(book)
    practice_stream.book_changed()


def order(side: str, root: str, qty, stop_points=None, target_points=None,
          close_only: bool = False, client_id: str | None = None) -> dict:
    """Fill one practice futures order at the market, or raise ValueError saying why
    not. Selling while flat opens a short. ``close_only`` never opens or flips, so a
    Close tap that loses a race with the stop can't start a new trade."""
    spec = _checked(side, root, qty)
    stop = _points(stop_points, spec["tick"], "stop")
    target = _points(target_points, spec["tick"], "target")
    _tradable()
    book = run_rules()
    front = front_contract(root, pt._now().date())
    held = replay(book)["held"]
    contract = next((c for c in held if _root(c) == root), front)
    qs = quotes([*held, contract])
    if not (qs.get(contract) or {}).get("live"):
        raise _no_price(root)
    price = pt.fill_price(side, qs[contract])
    way = 1 if side == "buy" else -1
    with pt._lock:
        book = pt._load()
        if client_id:
            done = next((f for f in book.get("futures", []) if f.get("client_id") == client_id), None)
            if done:
                return done
        if not close_only and any(_root(w["contract"]) == root for w in book.get("waiting", [])):
            raise ValueError(f"You have a {root} entry waiting. Cancel it before trading {root} now.")
        have = replay(book)["held"].get(contract, {}).get("qty", 0)
        if close_only:
            if have * way >= 0:
                raise ValueError(f"That {root} position is already closed.")
            qty = min(qty, abs(have))
        book.pop("entry_ended", None)
        fill = _append(book, contract, side, qty, price, "order", client_id)
        now_have = replay(book)["held"].get(contract, {}).get("qty", 0)
        if abs(now_have) > abs(have) or now_have * have < 0:    # opened, added or flipped
            problem = _short_of_cash(book, qs)
            if problem:
                raise ValueError(problem)
            if stop or target:
                _protect(book, contract, side, price, stop, target)
        pt._save(book)
    ensure_watch()
    return fill


def view() -> dict:
    """Everything the Micro futures tab shows."""
    book = run_rules()
    r = replay(book)
    today = pt._now().date()
    fronts = {root: front_contract(root, today) for root in CONTRACTS}
    active = _active(book)
    qs = quotes([*active, *fronts.values()])
    by_root = {_root(c): c for c in active}
    t = totals(book, qs)
    cash = pt.replay(book)["cash"]
    if active:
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
        "waiting": [{**w, "root": _root(w["contract"]), "now": (qs.get(w["contract"]) or {}).get("price"),
                     **{k: round(w["price"] + sign * (1 if w["side"] == "buy" else -1) * w[f"{k}_points"], 4)
                        for k, sign in (("stop", -1), ("target", 1))}}
                    for w in book.get("waiting", [])],
        "entry_ended": book.get("entry_ended"),
        "positions": positions, "cash": cash, "margin": round(t["margin"], 2),
        "free": round(cash + min(0, t["open_pnl"]) - t["margin"], 2), "open_pnl": round(t["open_pnl"], 2),
        "today": round(sum(done_today), 2), "fees": r["fees"],
        "closes": len(closed), "wins": sum(1 for f in closed if f["pnl"] > 0),
        "fills": r["fills"][::-1][:50], "fill_count": len(r["fills"]),
    }


# --- background watcher ----------------------------------------------------
def _check_all() -> bool:
    """Run the rules for every account's game; True while a futures position is open, an
    entry waits, or shares have a stop or target."""
    import practice_brackets
    any_open = False
    for account_id in accounts.scheduled_ids():
        try:
            with accounts.use(account_id):
                active = _active(run_rules())
                shares = practice_brackets.active(practice_brackets.run_rules())
                if active or shares:
                    any_open = True
                    practice_stream.want([*active, *(shares if pt.market_open() else [])])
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
