"""The Day Trader journal: what the chart said at each entry, and how it turned out.

``capture`` runs just after an order fills and stores the chart's read on that fill as
``seen`` (it can fail without touching the trade). ``view`` pairs entries with exits —
one trade runs from flat to flat — and groups the results. Everything is derived from
the saved game's own fills, finished games included. Play money, zero authority.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime

import practice_charts
import practice_futures
import practice_outlook as po
import practice_signals as sg
import practice_trading as pt

logger = logging.getLogger(__name__)

MAX_NOTE = 500
FEW = 30                  # a group smaller than this proves nothing
LIST = 50
# ET, by the minute the trade was opened.
TIMES = ((180, "Night (6 PM–3 AM)"), (480, "London (3–8 AM)"), (570, "Pre-market (8–9:30 AM)"),
         (690, "Morning (9:30–11:30 AM)"), (840, "Midday (11:30 AM–2 PM)"), (960, "Afternoon (2–4 PM)"),
         (1080, "After the close (4–6 PM)"), (1440, "Night (6 PM–3 AM)"))
FAMILIES = (("Prev", "Yesterday's level"), ("Night", "Overnight level"), ("Open", "Opening range"),
            ("Last week", "Last week's level"), ("VWAP", "VWAP"), ("Fib", "Fib line"))
UNKNOWN = "Not recorded"
ENDED = {"stop": "Stop hit", "target": "Target hit", "margin": "Deposit too low", "roll": "Contract month ended",
         "order": "Closed by hand"}


# --- at the entry ----------------------------------------------------------
def describe(chart: dict, side: str, price: float, now_ms: float) -> dict | None:
    """What the chart said about a trade in this direction, or None without a read."""
    read, outlook = chart.get("read"), chart.get("outlook")
    if not read or not outlook:
        return None
    way, word, kind = (1, "up", "long") if side == "buy" else (-1, "down", "short")
    frame_ms = int(chart["frame"]) * 60_000
    direction = read["direction"]

    setup = "No setup"
    signals, marks = read["signals"], chart["extras"]["patterns"]
    if signals and signals[-1]["side"] == kind and signals[-1]["t"] >= now_ms - 3 * frame_ms:
        setup = "Pullback entry"
    elif marks and marks[-1]["way"] == word and marks[-1]["t"] >= now_ms - 4 * frame_ms:
        setup = marks[-1]["name"]

    atr = read["stop"] / sg.STOP_ATR
    spots = [*chart["levels"], *((chart["extras"]["fib"] or {}).get("levels") or [])]
    if chart["candles"][-1]["vwap"] is not None:
        spots.append({"label": "VWAP", "price": chart["candles"][-1]["vwap"]})
    close = min(spots, key=lambda s: abs(s["price"] - price), default=None)
    at_level = bool(close) and abs(close["price"] - price) <= po.CLUSTER_ATR * atr
    near = close["label"] if at_level else None

    cap = outlook["ceiling" if way > 0 else "floor"]
    gap = (cap["price"] - price) * way if cap else None
    return {
        "frame": chart["frame"],
        "trend": "mixed" if direction == "mixed" else "with" if direction == word else "against",
        "agree": outlook[word], "of": outlook["up"] + outlook["down"], "setup": setup, "near": near,
        "strength": close.get("grade") if at_level else None,
        "room": "none" if gap is None else "tight" if gap < read["stop"] else "ok",
    }


def capture(market: str, client_id, symbol, frame) -> None:
    """Store the chart's read on the fill just made. Never raises."""
    try:
        key = "futures" if market == "futures" else "trades"

        def find(book):
            return next((f for f in reversed(book.get(key, [])) if f.get("client_id") == client_id), None)
        fill = find(pt._load()) if client_id else None
        if not fill or "seen" in fill:
            return
        chart = practice_charts.candles(symbol, frame if frame in ("1", "5", "15") else "5")
        seen = describe(chart, fill["side"], fill["price"], time.time() * 1000)
        if not seen:
            return
        with pt._lock:
            book = pt._load()
            fill = find(book)
            if fill and "seen" not in fill:
                fill["seen"] = seen
                pt._save(book)
    except Exception as e:  # noqa: BLE001 — the trade is already made; it just goes untagged
        logger.warning("practice journal: no chart read saved: %s", e)


# --- trades from fills -----------------------------------------------------
def _pair(fills: list[dict], prefix: str, name, size) -> list[dict]:
    """Flat-to-flat trades. ``fills`` are replayed rows (``pnl`` set on a close)."""
    running: dict[str, dict] = {}
    qty: dict[str, int] = {}
    out = []

    def start(i, f, key, n):
        running[key] = {"id": f"{prefix}{i}", "symbol": name(f), "market": "futures" if prefix == "f" else "shares",
                        "side": "long" if n > 0 else "short", "size": abs(n), "opened": f["at"], "entry": f["price"],
                        "pnl": 0.0, "seen": f.get("seen"), "note": f.get("note", "")}
    for i, f in enumerate(fills):
        key, n = f.get("contract") or f["ticker"], size(f) * (1 if f["side"] == "buy" else -1)
        was = qty.get(key, 0)
        qty[key] = now = was + n
        if not was:
            start(i, f, key, n)
            continue
        t = running[key]
        t["size"] = max(t["size"], abs(now)) if now * was > 0 else t["size"]
        if f["pnl"] is not None:
            t["pnl"] += f["pnl"]
        if now * was <= 0:
            t.update(closed=f["at"], exit=f["price"], ended=ENDED.get(f.get("reason", "order"), "Closed by hand"),
                     pnl=round(t["pnl"], 2))
            out.append(running.pop(key))
            if now:
                start(i, f, key, now)
    return out


def trades(book: dict) -> list[dict]:
    """A game's finished trades, oldest first."""
    shares = _pair(pt.replay(book)["trades"], "s", lambda f: f["ticker"], lambda f: f["shares"])
    futures = _pair(practice_futures.replay(book)["fills"], "f", lambda f: practice_futures._root(f["contract"]),
                    lambda f: f["qty"])
    return sorted(shares + futures, key=lambda t: t["closed"])


# --- groups ----------------------------------------------------------------
def _time(t):
    at = datetime.fromisoformat(t["opened"]).astimezone(pt.ET)
    minute = at.hour * 60 + at.minute
    return next(label for end, label in TIMES if minute < end)


def _near(t):
    s = t["seen"]
    if not s:
        return UNKNOWN
    return next((label for start, label in FAMILIES if (s["near"] or "").startswith(start)), "No level nearby")


def _strength(t):
    s = t["seen"]
    if not s or "strength" not in s:
        return UNKNOWN
    return f"{s['strength'].capitalize()} level" if s["strength"] else "No rated level nearby"


def checklist(s: dict) -> bool:
    return s["trend"] == "with" and s["agree"] >= 5 and s["setup"] == "Pullback entry" and s["room"] != "tight"


def _said(key, words):
    return lambda t: words[t["seen"][key]] if t["seen"] else UNKNOWN


GROUPS = (
    ("Checklist", lambda t: UNKNOWN if not t["seen"] else "All four met" if checklist(t["seen"]) else "Not all met"),
    ("Setup", lambda t: t["seen"]["setup"] if t["seen"] else UNKNOWN),
    ("Trend", _said("trend", {"with": "With the trend", "against": "Against the trend", "mixed": "Trend was mixed"})),
    ("Long vs short", lambda t: "Long" if t["side"] == "long" else "Short"),
    ("Time of day", _time),
    ("Nearest level", _near),
    ("Level strength", _strength),
    ("Room to the cap", _said("room", {"tight": "Little room", "ok": "Enough room", "none": "No cap ahead"})),
    ("How it ended", lambda t: t["ended"]),
    ("Market", lambda t: t["symbol"]),
)


def _stats(rows: list[dict]) -> dict:
    total = sum(t["pnl"] for t in rows)
    return {"trades": len(rows), "wins": sum(t["pnl"] > 0 for t in rows), "total": round(total, 2),
            "average": round(total / len(rows), 2)}


def summary(rows: list[dict]) -> dict:
    won, lost = [t["pnl"] for t in rows if t["pnl"] > 0], [-t["pnl"] for t in rows if t["pnl"] < 0]
    win, loss = (sum(x) / len(x) if x else None for x in (won, lost))
    groups = []
    for title, key in GROUPS:
        by: dict[str, list] = {}
        for t in rows:
            by.setdefault(key(t), []).append(t)
        groups.append({"title": title, "rows": sorted(
            ({"name": n, **_stats(v)} for n, v in by.items()), key=lambda r: (r["name"] == UNKNOWN, -r["trades"]))})
    return {**_stats(rows), "average_win": win and round(win, 2), "average_loss": loss and round(loss, 2),
            # The share of trades that must win to break even at those averages.
            "needed": round(loss / (win + loss) * 100, 1) if win and loss else None, "groups": groups}


def view(market: str | None = None) -> dict:
    """The journal screen; ``market`` is shares, futures or None for both."""
    if market not in (None, "", "shares", "futures"):
        raise ValueError("market must be shares or futures")
    book = practice_futures.run_rules()
    rows = []
    for game in book.get("past_games", []):
        rows += [{**t, "id": None} for t in trades(game)]       # finished games are read-only
    rows += trades(book)
    if market:
        rows = [t for t in rows if t["market"] == market]
    return {"few": FEW, "count": len(rows), "summary": summary(rows) if rows else None, "trades": rows[::-1][:LIST]}


def note(trade_id, text) -> None:
    """Save the player's own words on a trade from the current game."""
    text = str(text or "").strip()
    if len(text) > MAX_NOTE:
        raise ValueError(f"keep notes under {MAX_NOTE} characters")
    with pt._lock:
        book = pt._load()
        if trade_id not in {t["id"] for t in trades(book)}:
            raise ValueError("that trade isn't in the current game")
        fills = book["futures" if trade_id[0] == "f" else "trades"]
        fills[int(trade_id[1:])]["note"] = text
        pt._save(book)
