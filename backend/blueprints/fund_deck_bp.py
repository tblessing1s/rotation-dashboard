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
