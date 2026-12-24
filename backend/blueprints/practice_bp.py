"""Practice trading (play money) — see practice_trading.py. Nothing here can place
a real order."""
from __future__ import annotations

import json
import threading
import time

from flask import Blueprint, Response, jsonify, request

from api_common import _err

import practice_brackets
import practice_charts
import practice_futures
import practice_journal
import practice_stream
import practice_trading

practice_bp = Blueprint("practice", __name__)

# An open stream holds a server thread (gunicorn runs 8), so only a few are allowed;
# a screen that is refused keeps polling. Each ends after a while and reconnects.
_viewers = threading.BoundedSemaphore(3)
STREAM_SECONDS = 600
PUSH_SECONDS = 0.25
MAX_SYMBOLS = 20


@practice_bp.route("/api/practice")
def api_practice():
    """The practice account; ``?ticker=`` adds a quote for one more symbol."""
    try:
        return jsonify(practice_trading.view(request.args.get("ticker")))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/order", methods=["POST"])
def api_practice_order():
    p = request.get_json(silent=True) or {}
    try:
        if p.get("entry_price") not in (None, ""):
            if p.get("side") != "buy":
                raise ValueError("only a buy can wait for a price")
            placed = practice_brackets.place_entry(
                p.get("ticker"), p.get("shares"), p.get("entry_price"), p.get("stop_away"), p.get("target_away"),
                client_id=p.get("client_id"), frame=p.get("frame"))
            return jsonify({"waiting" if "until" in placed else "trade": placed})
        trade = practice_trading.order(p.get("side"), p.get("ticker"), p.get("shares"), p.get("client_id"),
                                       stop_away=p.get("stop_away"), target_away=p.get("target_away"))
        if trade["side"] == "buy":
            practice_journal.capture("shares", p.get("client_id"), trade["ticker"], p.get("frame"))
        return jsonify({"trade": trade})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/cancel", methods=["POST"])
def api_practice_cancel():
    p = request.get_json(silent=True) or {}
    try:
        practice_brackets.cancel_entry(p.get("id"))
        return jsonify({"ok": True})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/exits", methods=["POST"])
def api_practice_exits():
    p = request.get_json(silent=True) or {}
    try:
        return jsonify(practice_brackets.set_exits(p.get("ticker"), p.get("stop"), p.get("target")))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/reset", methods=["POST"])
def api_practice_reset():
    p = request.get_json(silent=True) or {}
    try:
        practice_trading.reset(p.get("starting_cash"))
        return jsonify({"ok": True})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


def _events(names: dict[str, str], seconds: float):
    """Server-sent events: the quotes that changed, at most four times a second.
    ``names`` maps what the screen calls a symbol to what is streamed for it."""
    yield "retry: 2000\n\n"
    end = time.monotonic() + seconds
    sent, seq, was, spoke = {}, -1, None, time.monotonic()
    while time.monotonic() < end:
        practice_stream.want(names.values())
        seq = practice_stream.wait(seq, 1.0)
        now = {n: {**q, "live": practice_stream.tradable(s, q)}
               for n, s in names.items() if (q := practice_stream.quote(s))}
        changed = {n: q for n, q in now.items() if sent.get(n) != q}
        state = (practice_stream.healthy() and bool(now), practice_stream.book_rev())
        if changed or state != was:
            yield "data: " + json.dumps({"live": state[0], "rev": state[1], "quotes": changed}) + "\n\n"
            sent, was, spoke = now, state, time.monotonic()
        elif time.monotonic() - spoke > 10:
            yield ": still here\n\n"          # also how a closed screen is noticed
            spoke = time.monotonic()
        time.sleep(PUSH_SECONDS)


@practice_bp.route("/api/practice/stream")
def api_practice_stream():
    """Live prices for ``?symbols=SPY,MES`` pushed as they change."""
    try:
        asked = [practice_trading.clean_ticker(s) for s in request.args.get("symbols", "").split(",")]
        if len(asked) > MAX_SYMBOLS:
            raise ValueError(f"at most {MAX_SYMBOLS} symbols")
        names = {s: practice_futures.current_contract(s) if s in practice_futures.CONTRACTS else s for s in asked}
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)
    if not _viewers.acquire(blocking=False):
        return jsonify({"error": "too many live screens are open"}), 503
    resp = Response(_events(names, STREAM_SECONDS), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    resp.call_on_close(_viewers.release)
    return resp


@practice_bp.route("/api/practice/chart")
def api_practice_chart():
    try:
        symbol, frame = request.args.get("symbol"), request.args.get("frame", "5")
        return jsonify({**practice_charts.candles(symbol, frame), "bigger": practice_charts.bigger(symbol, frame)})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/futures")
def api_practice_futures():
    try:
        return jsonify(practice_futures.view())
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/futures/order", methods=["POST"])
def api_practice_futures_order():
    p = request.get_json(silent=True) or {}
    try:
        closing = p.get("close_only") is True
        if not closing and p.get("entry_price") not in (None, ""):
            placed = practice_futures.place_entry(
                p.get("side"), p.get("root"), p.get("qty"), p.get("entry_price"), p.get("stop_points"),
                p.get("target_points"), client_id=p.get("client_id"), frame=p.get("frame"))
            return jsonify({"waiting" if "until" in placed else "fill": placed})
        fill = practice_futures.order(
            p.get("side"), p.get("root"), p.get("qty"), p.get("stop_points"), p.get("target_points"),
            close_only=closing, client_id=p.get("client_id"))
        if not closing:
            practice_journal.capture("futures", p.get("client_id"), p.get("root"), p.get("frame"))
        return jsonify({"fill": fill})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/futures/cancel", methods=["POST"])
def api_practice_futures_cancel():
    p = request.get_json(silent=True) or {}
    try:
        practice_futures.cancel_entry(p.get("id"))
        return jsonify({"ok": True})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/journal")
def api_practice_journal():
    try:
        return jsonify(practice_journal.view(request.args.get("market")))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@practice_bp.route("/api/practice/journal/note", methods=["POST"])
def api_practice_journal_note():
    p = request.get_json(silent=True) or {}
    try:
        practice_journal.note(p.get("id"), p.get("note"))
        return jsonify({"ok": True})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)
