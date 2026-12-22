"""Practice trading (play money) — see practice_trading.py. Nothing here can place
a real order."""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from api_common import _err

import practice_charts
import practice_futures
import practice_trading

practice_bp = Blueprint("practice", __name__)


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
        return jsonify({"trade": practice_trading.order(
            p.get("side"), p.get("ticker"), p.get("shares"), p.get("client_id"))})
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


@practice_bp.route("/api/practice/chart")
def api_practice_chart():
    try:
        return jsonify(practice_charts.candles(request.args.get("symbol"), request.args.get("frame", "5")))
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
        return jsonify({"fill": practice_futures.order(
            p.get("side"), p.get("root"), p.get("qty"), p.get("stop_points"), p.get("target_points"),
            close_only=p.get("close_only") is True, client_id=p.get("client_id"))})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)
