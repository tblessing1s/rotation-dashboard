"""Strategy mode (index-accumulation Phase 1, Step 1): which rulebook this book
runs — SINGLE_STOCK_LEGACY (default, unchanged) or INDEX_ACCUMULATION. See
strategy_mode.py for what the index mode never evaluates."""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from api_common import _err

import strategy_mode

strategy_bp = Blueprint("strategy", __name__)


@strategy_bp.route("/api/strategy-mode", methods=["GET"])
def api_strategy_mode():
    try:
        return jsonify(strategy_mode.describe())
    except Exception as e:  # noqa: BLE001
        return _err(e)


@strategy_bp.route("/api/strategy-mode", methods=["POST"])
def api_strategy_mode_set():
    payload = request.get_json(silent=True) or {}
    try:
        strategy_mode.set_mode(payload.get("mode"))
        return jsonify(strategy_mode.describe())
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)
