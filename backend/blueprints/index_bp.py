"""Index-accumulation ledger (Phase 1, Step 2): contributions, doodads, their
compensating reversals, and the derived ledger view. Every write appends one
event to the execution log; nothing is edited in place."""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from api_common import _err

import index_ledger
import logging_handler as log

index_bp = Blueprint("index", __name__)


def _write(fn):
    try:
        entry = fn(request.get_json(silent=True) or {})
        return jsonify({"entry": entry, "ledger": index_ledger.ledger(log.load_state())})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/ledger", methods=["GET"])
def api_index_ledger():
    try:
        return jsonify(index_ledger.ledger(log.load_state()))
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/contribution", methods=["POST"])
def api_index_contribution():
    return _write(lambda p: index_ledger.log_contribution(p.get("amount"), p.get("date"), p.get("note", ""),
                                                          p.get("kind", "paycheck")))


@index_bp.route("/api/index/doodad", methods=["POST"])
def api_index_doodad():
    return _write(lambda p: index_ledger.log_doodad(p.get("amount"), p.get("note", ""), p.get("date")))


@index_bp.route("/api/index/reverse", methods=["POST"])
def api_index_reverse():
    return _write(lambda p: index_ledger.reverse_entry(p.get("id", ""), p.get("reason", "")))


@index_bp.route("/api/index/metrics", methods=["GET"])
def api_index_metrics():
    """Step 3 block metrics — SHADOW, zero authority (index_metrics.py)."""
    try:
        import index_metrics
        return jsonify(index_metrics.live())
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/reserve", methods=["GET"])
def api_index_reserve():
    """Step 4 roll-up reserve — derived from the log, never entered."""
    try:
        import rollup_reserve
        return jsonify(rollup_reserve.summary(log.load_state()))
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/roll-advice", methods=["GET"])
def api_index_roll_advice():
    """Step 5 index roll rules — ADVISORY / SHADOW (index_roll_rules.py)."""
    try:
        import index_roll_rules
        return jsonify(index_roll_rules.live())
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/allocation/settings", methods=["POST"])
def api_index_allocation_settings():
    """Step 6 allocation settings for this book: starter fund/blocks, optional core
    fund/blocks, scoring mode (CASHFLOW | DISCOUNT), discount moving average."""
    payload = request.get_json(silent=True) or {}
    try:
        import fund_deck
        import index_allocation
        deck_tickers = {f["ticker"] for g in fund_deck.fund_sets() for f in g["funds"]}
        return jsonify({"settings": index_allocation.set_settings(payload.get("values", payload),
                                                                  deck_tickers)})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/game", methods=["GET"])
def api_index_game():
    """Step 7 — the Cashflow game screen in one read (game.py). Advisory: its
    cards only open existing flows; nothing here acts."""
    try:
        import game
        return jsonify(game.view())
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/forecast", methods=["GET", "POST"])
def api_index_forecast():
    """The 'what if' forecast (index_forecast.py): GET runs the book's own numbers;
    POST {inputs: {...}} overrides any of them. An estimate — decides nothing."""
    try:
        import index_forecast
        defaults = index_forecast.defaults_from_book()
        raw = (request.get_json(silent=True) or {}).get("inputs", {}) if request.method == "POST" else {}
        out = index_forecast.forecast(raw, defaults)
        out["defaults"] = defaults
        return jsonify(out)
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)
