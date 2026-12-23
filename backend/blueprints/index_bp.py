"""Index-accumulation ledger (Phase 1, Step 2): contributions, doodads, their
compensating reversals, and the derived ledger view. Every write appends one
event to the execution log; nothing is edited in place."""
from __future__ import annotations

import os
import threading
import time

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


@index_bp.route("/api/index/rules", methods=["GET"])
def api_index_rules():
    """The playbook in force, in plain words (Settings → Automation)."""
    import feeding_plan
    return jsonify({"rules": feeding_plan.rules_in_force()})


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


# One computed game screen per account, shared by every open tab for a short while and
# recomputed at once when the book's state file changes (any booking, tap or edit).
# Single-flight: tabs that arrive while it is being computed wait for that result
# instead of each starting their own (each used to cost provider calls).
_game_cache: dict[str, tuple[tuple, float, dict]] = {}
_game_locks: dict[str, threading.Lock] = {}
_game_locks_guard = threading.Lock()


def _game_state_key(path: str) -> tuple:
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (None, None)


def cached_game_view(compute=None, now=time.monotonic) -> dict:
    import config
    if compute is None:
        import game
        compute = game.view_fast
    path = config.active_state_path()
    ttl = float(config.GAME_VIEW_CACHE_SECONDS or 0)

    def fresh():
        hit = _game_cache.get(path)
        if hit and ttl > 0 and hit[0] == _game_state_key(path) and now() - hit[1] < ttl:
            return hit[2]
        return None

    got = fresh()
    if got is not None:
        return got
    with _game_locks_guard:
        lock = _game_locks.setdefault(path, threading.Lock())
    with lock:
        got = fresh()                     # another tab finished while we waited
        if got is not None:
            return got
        key = _game_state_key(path)
        payload = compute()
        _game_cache[path] = (key, now(), payload)
        return payload


@index_bp.route("/api/index/game", methods=["GET"])
def api_index_game():
    """Step 7 — the Cashflow game screen in one read (game.py). Advisory: its
    cards only open existing flows; nothing here acts. Served from cache for
    ``GAME_VIEW_CACHE_SECONDS`` (and recomputed the moment the book changes)."""
    try:
        return jsonify(cached_game_view())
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


def _deposits_reply():
    import index_deposits
    return jsonify({"deposits": index_deposits.open_deposits(log.load_state())})


@index_bp.route("/api/index/deposits")
def api_index_deposits():
    """Schwab deposits waiting to be logged as a paycheck or bonus (or dismissed)."""
    try:
        return _deposits_reply()
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/deposits/log", methods=["POST"])
def api_index_deposit_log():
    """One tap: book a Schwab deposit as a contribution. {transaction_id, kind}."""
    try:
        import index_deposits
        body = request.get_json(silent=True) or {}
        entry = index_deposits.log_deposit(body.get("transaction_id"), body.get("kind"))
        out = _deposits_reply().get_json()
        out["entry"] = entry
        return jsonify(out)
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/deposits/dismiss", methods=["POST"])
def api_index_deposit_dismiss():
    """Not a contribution (a transfer, a refund): never offered again."""
    try:
        import index_deposits
        index_deposits.dismiss_deposit((request.get_json(silent=True) or {}).get("transaction_id"))
        return _deposits_reply()
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/progress")
def api_index_csp_progress():
    """Every open flywheel put and how far it is toward the 80% roll point
    (csp_autoroll.progress). Read-only."""
    try:
        import csp_autoroll
        return jsonify(csp_autoroll.progress())
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp")
def api_index_csp():
    """The CSP flywheel's suggestion for the next block's fund, plus the put
    campaigns. ?cadence=weekly|monthly. Suggestions only — csp_flywheel.py."""
    try:
        import csp_flywheel
        cadence = request.args.get("cadence", "weekly")
        if cadence not in ("weekly", "monthly"):
            raise ValueError("cadence must be weekly or monthly")
        out = csp_flywheel.suggest(log.load_state(), cadence=cadence)
        try:
            import csp_entry
            out["duplicates"] = csp_entry.find_duplicates()
        except Exception:  # noqa: BLE001 — the check never breaks the Seed bed
            out["duplicates"] = []
        return jsonify(out)
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/ladder")
def api_index_csp_ladder():
    """Cost-basis entry planner for one deck fund (entry_ladder.py): your adjusted
    cost, the next put to sell and the step ladder for a budget. ?ticker=&budget=
    &reserve= (percent). Read-only, zero authority."""
    try:
        import entry_ladder
        ticker = (request.args.get("ticker") or "").strip().upper()
        if not ticker:
            raise ValueError("ticker is required")
        def num(k):
            v = request.args.get(k)
            if v in (None, ""):
                return None
            f = float(v)
            if f < 0:
                raise ValueError(f"{k} can't be negative")
            return f
        return jsonify(entry_ladder.plan(log.load_state(), ticker, budget=num("budget"), reserve_pct=num("reserve")))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/duplicates/remove", methods=["POST"])
def api_index_csp_duplicate_remove():
    """Void the extra entries of a one-tap put order that was booked twice
    ({order_id}). Soft delete: restorable from History."""
    try:
        import csp_entry
        oid = (request.get_json(silent=True) or {}).get("order_id")
        if not oid:
            raise ValueError("send {order_id}")
        return jsonify(csp_entry.remove_duplicate(str(oid)))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/assignment", methods=["POST"])
def api_index_csp_assignment():
    """One tap: confirm an assignment Schwab reported ({transaction_id}) — books
    put_assigned at the strike (csp_outcomes.adopt_assignment)."""
    try:
        import csp_outcomes
        tid = (request.get_json(silent=True) or {}).get("transaction_id")
        if not tid:
            raise ValueError("transaction_id is required")
        return jsonify(csp_outcomes.adopt_assignment(str(tid)))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/shadow")
def api_index_csp_shadow():
    """Shadow check of the 80% roll point and the put ladder (csp_shadow.py) for
    ?ticker= (default: the next block's fund). Zero authority — display only."""
    try:
        import csp_flywheel
        import csp_shadow
        import fund_deck
        import index_metrics
        st = log.load_state()
        t = (request.args.get("ticker") or "").upper() or \
            ((index_metrics.live(st).get("next_block") or {}).get("target"))
        if not t:
            raise ValueError("no fund to check — add funds to your deck")
        deck = {f["ticker"] for g in fund_deck.fund_sets(st) for f in g["funds"]}
        camps = csp_flywheel.campaigns(log.derived_executions(st), deck)
        return jsonify(csp_shadow.check(t, campaigns=camps))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/autoroll", methods=["GET", "POST"])
def api_index_csp_autoroll():
    """The CSP auto-roll grant (POST {enabled: bool}) and its live status: what
    would block it, and any order it is working. Turning it on lets the app place
    real roll orders unattended (csp_autoroll.py)."""
    try:
        import csp_autoroll
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            if "enabled" not in body:
                raise ValueError("send {enabled: true|false}")
            return jsonify(csp_autoroll.set_granted(bool(body["enabled"])))
        return jsonify(csp_autoroll.status())
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/rules", methods=["GET", "POST"])
def api_index_csp_rules():
    """Which put-entry rules this book runs (POST {version: "v1"|"v2"}): v1 = the
    rules before the Rules Spec, v2 = the spec's put entry. Entries stay manual
    either way."""
    try:
        import config
        import csp_flywheel
        import logging_handler as log
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            if "red_tranche" in body or "red_tranche_new" in body:   # the red-tranche switches (default off)
                csp_flywheel.set_red_tranche(
                    bool(body["red_tranche"]) if "red_tranche" in body else None,
                    bool(body["red_tranche_new"]) if "red_tranche_new" in body else None)
                if "version" not in body:
                    body = {"version": csp_flywheel.rules_version(log.load_state())}
            out = csp_flywheel.set_rules_version(str(body.get("version") or ""))
            out["red_tranche"] = csp_flywheel.red_tranche_enabled(log.load_state())
            out["red_tranche_new"] = csp_flywheel.red_tranche_new_enabled(log.load_state())
            return jsonify(out)
        st = log.load_state()
        return jsonify({"version": csp_flywheel.rules_version(st),
                        "versions": list(config.INDEX_RULES_VERSIONS),
                        "red_tranche": csp_flywheel.red_tranche_enabled(st),
                        "red_tranche_new": csp_flywheel.red_tranche_new_enabled(st)})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/calls/autoroll", methods=["GET", "POST"])
def api_index_call_autoroll():
    """The covered-call auto-roll grant (POST {enabled: bool}) and its status. On,
    the app places REAL credit rolls unattended for calls due at their capture
    point (call_autoroll.py)."""
    try:
        import call_autoroll
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            if "enabled" not in body:
                raise ValueError("send {enabled: true|false}")
            return jsonify(call_autoroll.set_granted(bool(body["enabled"])))
        return jsonify(call_autoroll.status())
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/entry", methods=["GET", "POST"])
def api_index_csp_entry():
    """One-tap flywheel put entry (csp_entry.py). GET: whether a tap can place now,
    and the working entries (each GET also checks them at Schwab and books any
    fill). POST {ticker, strike, expiration, contracts}: the operator's confirmed
    tap — re-validated against the current suggestion, then placed at Schwab."""
    try:
        import csp_entry
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            for k in ("ticker", "strike", "expiration", "contracts"):
                if body.get(k) in (None, ""):
                    raise ValueError(f"missing {k}")
            try:
                rec = csp_entry.place(body["ticker"], float(body["strike"]), str(body["expiration"]),
                                      int(body["contracts"]))
            except csp_entry.SuggestionMoved as e:
                return _err(e, 409)
            return jsonify({"placed": rec, **csp_entry.status()})
        events = []
        try:
            events = csp_entry.run()
        except Exception as e:  # noqa: BLE001 — a status read never fails on a poll error
            events = [{"result": "error", "why": str(e)}]
        return jsonify({**csp_entry.status(), "events": events})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/entry/cancel", methods=["POST"])
def api_index_csp_entry_cancel():
    """Cancel a working one-tap entry ({entry_id}); a part that filled first is still booked."""
    try:
        import csp_entry
        body = request.get_json(silent=True) or {}
        csp_entry.cancel(str(body.get("entry_id") or ""))
        return jsonify(csp_entry.status())
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/roll", methods=["GET", "POST"])
def api_index_csp_roll():
    """"Roll at Schwab" for an under-water flywheel put (csp_roll.py). GET: whether
    a tap can place now and the working rolls (each GET also checks them at Schwab
    and books any fill). POST {ticker, strike, expiration, new_strike,
    new_expiration, contracts}: the operator's confirmed tap — re-validated against
    the put's current roll-or-assign offer, then placed as one credit order."""
    try:
        import csp_roll
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            for k in ("ticker", "strike", "expiration", "new_strike", "new_expiration", "contracts"):
                if body.get(k) in (None, ""):
                    raise ValueError(f"missing {k}")
            try:
                rec = csp_roll.place(body["ticker"], float(body["strike"]), str(body["expiration"]),
                                     float(body["new_strike"]), str(body["new_expiration"]),
                                     int(body["contracts"]))
            except csp_roll.RollMoved as e:
                return _err(e, 409)
            return jsonify({"placed": rec, **csp_roll.status()})
        events = []
        try:
            events = csp_roll.run()
        except Exception as e:  # noqa: BLE001 — a status read never fails on a poll error
            events = [{"result": "error", "why": str(e)}]
        return jsonify({**csp_roll.status(), "events": events})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/csp/roll/cancel", methods=["POST"])
def api_index_csp_roll_cancel():
    """Cancel a working roll ({roll_id}); a part that filled first is still booked."""
    try:
        import csp_roll
        body = request.get_json(silent=True) or {}
        csp_roll.cancel(str(body.get("roll_id") or ""))
        return jsonify(csp_roll.status())
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/calls/ticket")
def api_index_call_ticket():
    """The Farm's one-tap call: ?ticker=&kind=roll|first[&strike=&expiration=] ->
    the suggested roll / first call resolved on the live chain, with the order
    payload the operator confirms (call_ticket.py). Read-only; placing it goes
    through /api/execute like any call, and the fill is booked automatically."""
    try:
        import call_ticket
        a = request.args
        k = a.get("strike")
        return jsonify(call_ticket.ticket(a.get("ticker") or "", a.get("kind") or "",
                                          strike=float(k) if k else None,
                                          expiration=a.get("expiration") or None))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/recap")
def api_index_recap():
    """The flywheel's weekly recap (index_recap.py): the one sent on Saturday, or
    ?fresh=1 to build the latest full week now. Display only."""
    try:
        import index_recap
        st = log.load_state()
        stored = (st.get("metadata") or {}).get(index_recap.KEY)
        if request.args.get("fresh") or not stored:
            return jsonify(index_recap.build(st))
        return jsonify(stored)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/sync")
def api_index_sync():
    """What the book knows vs what Schwab reports (cash, index-fund shares, trades
    waiting to be adopted). Read-only — index_sync.py."""
    try:
        import index_sync
        return jsonify(index_sync.status(log.load_state()))
    except Exception as e:  # noqa: BLE001
        return _err(e)


@index_bp.route("/api/index/forecast/goal", methods=["POST"])
def api_index_forecast_goal():
    """What per-paycheck amount reaches the goal by a date? {inputs, by_month, goal}."""
    try:
        import index_forecast
        body = request.get_json(silent=True) or {}
        defaults = index_forecast.defaults_from_book()
        return jsonify(index_forecast.needed_contribution(
            body.get("inputs") or {}, defaults, body.get("by_month") or 0, body.get("goal") or "freedom"))
    except (ValueError, TypeError) as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


def _plans(state):
    return list(((state.get("metadata") or {}).get("forecast_plans")) or [])


@index_bp.route("/api/index/forecast/plans", methods=["GET", "POST", "DELETE"])
def api_index_forecast_plans():
    """Saved what-if plans (planning only) and their side-by-side comparison.
    POST {name, inputs} saves (same name replaces); DELETE ?name= removes."""
    try:
        import index_forecast
        if request.method == "POST":
            plan = index_forecast.clean_plan(request.get_json(silent=True) or {})

            def _save(state):
                plans = [p for p in _plans(state) if p.get("name") != plan["name"]]
                if len(plans) >= index_forecast.MAX_PLANS:
                    raise ValueError(f"up to {index_forecast.MAX_PLANS} plans — delete one first")
                plans.append(plan)
                state.setdefault("metadata", {})["forecast_plans"] = plans
            log.mutate_state(_save)
        elif request.method == "DELETE":
            name = request.args.get("name") or ""

            def _drop(state):
                state.setdefault("metadata", {})["forecast_plans"] = [
                    p for p in _plans(state) if p.get("name") != name]
            log.mutate_state(_drop)
        plans = _plans(log.load_state())
        defaults = index_forecast.defaults_from_book()
        return jsonify({"plans": plans, "compare": index_forecast.compare(plans, defaults),
                        "max": index_forecast.MAX_PLANS})
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)
