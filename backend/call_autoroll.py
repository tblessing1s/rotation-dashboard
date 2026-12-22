"""Covered-call auto-roll — the mirror of the put auto-roll (csp_autoroll), for the
flywheel's covered calls (Travis, 2026-12-03: "do all of these").

THIS MODULE PLACES REAL ORDERS when, and only when, ALL of these hold:
  * the operator granted it ("Auto-roll covered calls", default OFF, its OWN switch —
    separate from the put auto-roll), and the master Autopilot switch is on;
  * live trading is on and the session is not demo (executor.live_transmit);
  * the book is in INDEX_ACCUMULATION mode;
  * it is a trading day between 9:45 and 15:45 ET (csp_autoroll.in_window).

The rule:
  * a call is rolled only when the index roll rules say it is DUE (advise_leg action
    "roll") because its time value is CAPTURED or because it is at its last day(s)
    to expiry (Travis, 2026-12-22: a call with no time value left never reads as
    captured, and he wants it rolled without a tap) — never an ex-dividend or
    defensive roll, never one the rules hold, pause, escalate or let go (those stay
    the operator's call);
  * the roll is the one-tap ticket the operator would see (call_ticket.ticket: the
    rules' choice snapped to the live chain) and goes through the ORDINARY order
    path (executor.execute → roll_short: ONE two-leg order, re-priced at the live
    mids, every gate), for a NET CREDIT of at least $0.05 — the executor refuses at
    send time if the live mids pay less (``min_net_credit``) or flip to a debit;
  * one attempt per call per COOLDOWN_MIN; an unfilled order is cancelled by the
    stale-order sweep and the fill is booked by settle_pending_orders, exactly like
    a ticket the operator sent; never while that fund already has an order working.
Every placement is pushed to the operator.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta

import logging_handler as log

logger = logging.getLogger("cfm.alerts")
GRANT_KEY = "call_autoroll_enabled"
COOLDOWN_KEY = "call_autoroll_cooldown"
LAST_KEY = "call_autoroll_last"
MIN_CREDIT = 0.05
COOLDOWN_MIN = 30


def granted(state: dict | None = None) -> bool:
    state = state if state is not None else log.load_state()
    return bool((state.get("metadata") or {}).get(GRANT_KEY))


def set_granted(on: bool) -> dict:
    log.mutate_state(lambda st: st.setdefault("metadata", {}).__setitem__(GRANT_KEY, bool(on)))
    return status()


def status(state: dict | None = None) -> dict:
    import autopilot
    import executor
    import strategy_mode
    state = state if state is not None else log.load_state()
    blockers = []
    if not granted(state):
        blockers.append("Call auto-roll is off")
    if not autopilot.enabled(state):
        blockers.append("Autopilot (master switch) is off")
    if not executor.live_transmit():
        blockers.append("Live trading is off (or this is demo data)")
    if not strategy_mode.is_index(state):
        blockers.append("Not in index mode")
    return {"granted": granted(state), "autopilot": autopilot.enabled(state),
            "live": executor.live_transmit(), "active": not blockers, "blockers": blockers,
            "min_credit": MIN_CREDIT, "last": (state.get("metadata") or {}).get(LAST_KEY) or []}


def _leg_key(leg: dict) -> str:
    return f"{leg['ticker']}|{float(leg['strike']):g}|{str(leg.get('expiration'))[:10]}"


def captured_due(leg: dict) -> bool:
    """Due because the time value is captured OR the call is at its last day(s) to
    expiry, and for no other reason (an ex-dividend roll stays the operator's). PURE."""
    reasons = [str(r) for r in leg.get("due_reasons") or []]
    if leg.get("action") != "roll" or any("ex-dividend" in r for r in reasons):
        return False
    return any("captured" in r or "to expiry" in r for r in reasons)


def decide(leg: dict, ticket: dict) -> tuple[bool, str]:
    """(go, why). PURE: a captured-due leg whose live ticket is a credit ≥ $0.05."""
    if not captured_due(leg):
        return False, "not due for an automatic roll"
    if not ticket.get("ok") or not ticket.get("payload"):
        return False, ticket.get("why") or "no ticket"
    if ticket.get("direction") != "credit":
        return False, "would be a debit — the operator's call"
    if (ticket.get("net_per_share") or 0) < MIN_CREDIT:
        return False, f"credit under ${MIN_CREDIT:.2f}"
    return True, "due; credit roll"


def _cooling(state: dict, key: str, now: datetime) -> bool:
    until = ((state.get("metadata") or {}).get(COOLDOWN_KEY) or {}).get(key)
    return bool(until) and datetime.fromisoformat(until) > now


def _remember(key: str, now: datetime, entry: dict) -> None:
    def fn(st):
        md = st.setdefault("metadata", {})
        cd = dict(md.get(COOLDOWN_KEY) or {})
        cd[key] = (now + timedelta(minutes=COOLDOWN_MIN)).isoformat()
        md[COOLDOWN_KEY] = cd
        md[LAST_KEY] = ([entry] + list(md.get(LAST_KEY) or []))[:10]
    log.mutate_state(fn)


def _notify(state: dict, title: str, body: str, ticker: str, severity: str = "MEDIUM") -> None:
    try:
        import alerts
        import notifier
        notifier.dispatch([{"type": "INDEX_CALL_AUTOROLL", "severity": severity, "ticker": ticker,
                            "message": title, "action": body, "action_url": "/?tab=Freedom"}],
                          alerts.get_settings(state))
    except Exception as e:  # noqa: BLE001
        logger.warning("call auto-roll notification failed: %s", e)


def run(now: datetime | None = None, ticket_fn=None, execute_fn=None) -> list[dict]:
    """One pass for the ACTIVE account. Returns what it did."""
    import call_ticket
    import csp_autoroll
    import executor
    import index_roll_rules
    now = now or datetime.now(csp_autoroll.ET)
    state = log.load_state()
    if not (status(state)["active"] and csp_autoroll.in_window(now)):
        return []
    advice = index_roll_rules.live(state)
    working = {str(r.get("ticker") or "").upper() for r in (state.get("pending_orders") or {}).values()}
    done = []
    for leg in advice.get("legs") or []:
        if not captured_due(leg):
            continue
        key = _leg_key(leg)
        t = leg["ticker"]
        if t in working or _cooling(state, key, now):
            continue
        try:
            tk = (ticket_fn or call_ticket.ticket)(t, "roll", strike=leg["strike"],
                                                   expiration=leg.get("expiration"), state=state, advice=advice)
        except Exception as e:  # noqa: BLE001
            logger.warning("call auto-roll: no ticket for %s: %s", key, e)
            continue
        go, why = decide(leg, tk)
        if not go:
            done.append({"key": key, "result": "skip", "why": why})
            continue
        payload = {**tk["payload"], "client_order_ref": f"car-{uuid.uuid4().hex[:12]}",
                   "min_net_credit": MIN_CREDIT, "source": "call_autoroll"}
        entry = {"at": now.isoformat(), "ticker": t, "from": tk["from"]["strike"], "to": tk["to"]["strike"],
                 "to_expiration": tk["to"]["expiration"], "contracts": tk["contracts"],
                 "net_per_share": tk["net_per_share"]}
        try:
            res = (execute_fn or executor.execute)(payload)
        except Exception as e:  # noqa: BLE001 — refused at send time (credit floor, quotes, a gate)
            _remember(key, now, {**entry, "result": "refused", "why": str(e)[:200]})
            done.append({"key": key, "result": "refused", "why": str(e)})
            continue
        working.add(t)
        _remember(key, now, {**entry, "result": "placed", "order_id": (res or {}).get("order_id")})
        _notify(state, f"{t} call auto-roll placed",
                f"Rolling {tk['contracts']} {t} {tk['from']['strike']:g} call → {tk['to']['strike']:g} "
                f"({tk['to']['expiration']}) for about ${tk['net_per_share']:.2f}/share credit. "
                "It's logged when it fills; unfilled orders are cancelled and retried later.", t)
        done.append({"key": key, "result": "placed", "order_id": (res or {}).get("order_id")})
    return done
