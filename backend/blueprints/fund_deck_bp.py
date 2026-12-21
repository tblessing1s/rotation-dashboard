"""Fund deck (index-accumulation Step 0.5) — a READ-ONLY comparison page of the
index funds' "title deed" cards, plus its few editable settings. Nothing here
places an order or feeds a decision (see fund_deck.py)."""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from api_common import _err

import fund_deck

fund_deck_bp = Blueprint("fund_deck", __name__)


@fund_deck_bp.route("/api/fund-deck", methods=["GET"])
def api_fund_deck():
    try:
        return jsonify(fund_deck.deck())
    except Exception as e:  # noqa: BLE001
        return _err(e)


@fund_deck_bp.route("/api/fund-deck/wheel-ready", methods=["GET"])
def api_fund_deck_wheel_ready():
    """The Wheel-ready badge for every deck fund (wheel_ready.py; display only)."""
    try:
        import market_calendar
        import wheel_ready
        return jsonify(wheel_ready.for_deck(quotes_live=market_calendar.quotes_reliable()))
    except Exception as e:  # noqa: BLE001
        return _err(e)


@fund_deck_bp.route("/api/fund-deck/vet", methods=["GET"])
def api_fund_deck_vet():
    """Does a ticker suit the wheel? Weeklies, liquidity and a volatility rating,
    read live (fund_vet.py; advice only — it never blocks a save)."""
    try:
        import fund_vet
        return jsonify(fund_vet.vet(request.args.get("ticker", "")))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@fund_deck_bp.route("/api/fund-deck/settings", methods=["GET"])
def api_fund_deck_settings():
    try:
        return jsonify({"settings": fund_deck.describe_settings()})
    except Exception as e:  # noqa: BLE001
        return _err(e)


@fund_deck_bp.route("/api/fund-deck/settings", methods=["POST"])
def api_fund_deck_settings_save():
    payload = request.get_json(silent=True) or {}
    try:
        fund_deck.set_settings(payload.get("values", payload))
        return jsonify({"settings": fund_deck.describe_settings()})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@fund_deck_bp.route("/api/fund-deck/funds", methods=["POST"])
def api_fund_deck_funds_save():
    """Replace this book's fund list: {sets: [{name, color, funds: [{ticker, role}]}]}."""
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify({"fund_list": fund_deck.set_fund_sets(payload.get("sets"))})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@fund_deck_bp.route("/api/fund-deck/funds/reset", methods=["POST"])
def api_fund_deck_funds_reset():
    """Put this book's deck back to the default shortlist."""
    try:
        return jsonify({"fund_list": fund_deck.reset_fund_sets()})
    except Exception as e:  # noqa: BLE001
        return _err(e)
