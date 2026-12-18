"""Operator put roll — "Roll at Schwab" for an under-water flywheel put
(Travis, 2026-12-08: "I want the application to be able to do the trade for me
to schwab").

THE OPERATOR'S TAP IS THE AUTHORITY. Nothing here places an order on its own:
``place`` runs only from the confirm button, for one of the rolls the Seed bed's
roll-or-assign check (``csp_autoroll.roll_or_assign``) is offering at that
moment. The auto-roll still never rolls a losing put. It re-reads the put's row
on a fresh chain and refuses if
  * the book isn't in index mode, live trading is off / demo, Schwab isn't
    connected, or it's outside 9:45 ET–the close (``csp_entry.blockers``);
  * the put isn't open, isn't under water any more, or that roll isn't on offer
    (409 — review and tap again);
  * it isn't the WHOLE position (every contract at that strike and expiration);
  * the credit is under $0.05 — never a debit — or the new strike is higher;
  * the put's campaign already used its roll (config.PUT_DEFENSIVE_ROLLS_MAX,
    the Rules Spec's "one roll, then take assignment");
  * a roll, a one-tap entry or an auto-roll order is already working on the fund.

Order: ONE two-leg NET_CREDIT ticket (buy to close the old put, sell to open the
new) at the mid-to-mid credit, one tick toward the floor every 2 minutes (3
steps, never under $0.05), then cancelled. Every fill — partial too — is booked
automatically through ``executor.book_flywheel_defensive_roll`` by the
scheduler's minute tick and the UI's poll, never twice per order id.
"""
from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime

import config
import csp_flywheel as cf
import logging_handler as log

logger = logging.getLogger(__name__)

ORDERS_KEY = "csp_roll_orders"
STEP_SECONDS = 120
MAX_STEPS = 3
_BOOK_LOCK = threading.Lock()


class RollRefused(ValueError):
    """The tap can't be placed as confirmed (the reason is the message)."""


class RollMoved(RollRefused):
    """The offer changed since the operator looked — review and tap again (409)."""


def _now(now: datetime | None) -> datetime:
    import csp_entry
    return csp_entry._now(now)


def _orders(state: dict) -> dict:
    return dict((state.get("metadata") or {}).get(ORDERS_KEY) or {})


def _save(key: str, rec: dict | None) -> None:
    def fn(st):
        orders = dict((st.setdefault("metadata", {}).get(ORDERS_KEY)) or {})
        if rec is None:
            orders.pop(key, None)
        else:
            orders[key] = rec
        st["metadata"][ORDERS_KEY] = orders
    log.mutate_state(fn)


def _eq(a, b) -> bool:
    return abs(float(a) - float(b)) < 1e-6


def rolls_used(executions: list[dict], ticker: str, since: str | None) -> int:
    """Operator rolls already made in this put campaign (distinct roll ids on
    put_closed events tagged roll_kind "defensive", on or after its start). PURE."""
    t = ticker.upper()
    ids = {e.get("roll_id") or e.get("id") for e in executions
           if e.get("action") == "put_closed" and e.get("roll_kind") == "defensive"
           and str(e.get("ticker") or "").upper() == t
           and (not since or str(e.get("date") or "")[:10] >= since)}
    return len(ids)


def validate(row: dict | None, new_strike: float, new_expiration: str, contracts: int,
             used: int) -> dict:
    """Check the confirmed roll against the put's CURRENT row. PURE. Returns the
    chosen roll; raises RollRefused / RollMoved."""
    if not row:
        raise RollRefused("That put isn't open any more.")
    if used >= config.PUT_DEFENSIVE_ROLLS_MAX:
        raise RollRefused("This put already used its roll (one per put, then take assignment) — "
                          "let it be assigned, or buy it back.")
    dec = row.get("decision")
    if not dec:
        raise RollMoved(f"The fund is back above the {row['strike']:g} strike — there's nothing to roll "
                        "now. Review it and tap again if that changes.")
    choice = next((c for c in dec.get("choices") or [] if c.get("kind") != "assign"
                   and _eq(c["strike"], new_strike) and str(c["expiration"])[:10] == str(new_expiration)[:10]),
                  None)
    if choice is None:
        offered = [c["label"] for c in dec.get("choices") or [] if c.get("kind") != "assign"]
        raise RollMoved("That roll isn't on offer any more"
                        + (f" (now: {'; '.join(offered)})" if offered else " — no roll pays a credit now")
                        + ". Review it and tap again.")
    if float(choice["strike"]) > float(row["strike"]) + 1e-6:
        raise RollRefused("A roll only goes to the same strike or lower.")
    if (choice.get("credit") or 0) < cf.MIN_ROLL_CREDIT - 1e-9:
        raise RollRefused(f"It has to roll for at least a ${cf.MIN_ROLL_CREDIT:.2f} credit — never a debit.")
    if int(contracts or 0) != int(row.get("contracts") or 0):
        raise RollRefused(f"Roll all {row.get('contracts')} contracts together — the whole position goes on one order.")
    return choice


def status(state: dict | None = None, now: datetime | None = None) -> dict:
    import csp_entry
    state = state if state is not None else log.load_state()
    b = csp_entry.blockers(state, now)
    return {"ready": not b, "blockers": b, "orders": list(_orders(state).values()),
            "rolls_max": config.PUT_DEFENSIVE_ROLLS_MAX, "step_seconds": STEP_SECONDS, "max_steps": MAX_STEPS}


def place(ticker: str, strike: float, expiration: str, new_strike: float, new_expiration: str,
          contracts: int, now: datetime | None = None, client=None, fetch=None, progress=None) -> dict:
    """Place the confirmed roll at Schwab (one NET_CREDIT two-leg order at the
    mid-to-mid credit). Raises RollRefused when it can't; returns the working record."""
    import accounts
    import csp_autoroll
    import csp_entry
    import data_handler
    now = _now(now)
    state = log.load_state()
    b = csp_entry.blockers(state, now)
    if b:
        raise RollRefused(b[0] + ".")
    t = str(ticker).upper()
    exp = str(expiration)[:10]
    if any(r["ticker"] == t for r in _orders(state).values()):
        raise RollRefused(f"A {t} roll is already working — wait for it or cancel it.")
    if any(r["ticker"] == t for r in csp_entry._orders(state).values()):
        raise RollRefused(f"A {t} put entry is working — wait for it to finish first.")
    if any(r["ticker"] == t for r in csp_autoroll._orders(state).values()):
        raise RollRefused(f"The auto-roll has a {t} order working — wait for it to finish first.")

    # A fresh chain for this fund; others may come from the short cache.
    fetch = fetch or (lambda x: cf._fetch_chain(x, fresh=str(x).upper() == t))
    prog = (progress or csp_autoroll.progress)(state, now, fetch)
    row = next((r for r in prog.get("puts") or [] if r["ticker"] == t and _eq(r["strike"], strike)
                and str(r["expiration"])[:10] == exp), None)
    camp = next((c for c in cf.campaigns(log.derived_executions(state)) if c["ticker"] == t
                 and c["status"] == "open"), None)
    used = rolls_used(log.derived_executions(state), t, (camp or {}).get("started"))
    choice = validate(row, new_strike, new_expiration, contracts, used)

    _spot, chain = fetch(t)
    old_c = next((c for c in chain or [] if str(c.get("expiration"))[:10] == exp and _eq(c["strike"], strike)), None)
    new_c = next((c for c in chain or [] if str(c.get("expiration"))[:10] == choice["expiration"]
                  and _eq(c["strike"], choice["strike"])), None)
    if old_c is None or new_c is None:
        raise RollRefused("No live quote on one of the two puts right now.")
    pr = cf.roll_price(old_c, new_c, t)
    if not pr or not pr.get("credit_ok"):
        raise RollMoved("The credit dropped under $0.05 since you looked — review it and tap again.")
    n = int(contracts)
    rid = f"cspd-{uuid.uuid4().hex[:10]}"
    rec = {"roll_id": rid, "ticker": t, "kind": "roll", "choice": choice["kind"], "label": choice.get("label"),
           "old": {"strike": float(strike), "expiration": exp},
           "new": {"strike": float(choice["strike"]), "expiration": choice["expiration"]},
           "old_symbol": csp_autoroll._symbol(t, {"strike": float(strike), "expiration": exp,
                                                   "symbol": old_c.get("symbol")}),
           "new_symbol": csp_autoroll._symbol(t, {"strike": float(choice["strike"]),
                                                   "expiration": choice["expiration"],
                                                   "symbol": new_c.get("symbol")}),
           "old_mid": cf._mid(old_c), "new_mid": cf._mid(new_c),
           "ordered": n, "contracts": n, "filled": 0, "booked": [],
           "price": {"target": pr["target"], "floor": pr["floor"], "tick": pr["tick"]},
           "limit": pr["target"], "steps": 0, "placed_at": now.isoformat(), "order_id": None,
           "canceling": False, "cost_per_share": choice.get("cost_per_share")}
    _save(rid, rec)                                   # durable BEFORE the broker call
    client = client or data_handler.broker_client()
    try:
        oid = csp_autoroll._place(client, accounts.broker_hash(client), rec)
    except Exception as e:  # noqa: BLE001
        _save(rid, None)
        raise RollRefused(f"Schwab didn't take the order: {e}") from e
    if not oid:
        _save(rid, None)
        raise RollRefused("Schwab accepted the order but returned no order id — check Schwab before trying again.")
    rec["order_id"] = oid
    _save(rid, rec)
    log.append_order_journal({"kind": "csp_roll_place", "order_id": oid, "ticker": t, "roll_id": rid,
                              "contracts": n, "limit": rec["limit"], "old": rec["old"], "new": rec["new"]})
    return rec


def cancel(roll_id: str, client=None) -> dict:
    """The operator's cancel: ask Schwab to cancel; the next poll books any part
    that filled first and clears the roll (it never re-places)."""
    import accounts
    import csp_entry
    import data_handler
    rec = _orders(log.load_state()).get(roll_id)
    if not rec:
        raise RollRefused("That roll isn't working any more.")
    client = client or data_handler.broker_client()
    rec = {**rec, "user_cancel": True}
    _save(roll_id, rec)
    if rec.get("order_id"):
        try:
            client.cancel_order(accounts.broker_hash(client), rec["order_id"])
        except Exception as e:  # noqa: BLE001
            logger.warning("csp roll: cancel %s refused: %s", rec["order_id"], e)
            rec = {**rec, "cancel_error": csp_entry._friendly(e)}
            _save(roll_id, rec)
            return rec
    rec = {**rec, "canceling": True, "cancel_error": None}
    _save(roll_id, rec)
    return rec


# ---------------------------------------------------------------------------
# The watcher (scheduler tick + UI polls)
# ---------------------------------------------------------------------------
def filled_contracts(order: dict, rec: dict) -> int:
    """Contracts of the two-leg order that have filled (Schwab's filledQuantity
    is per spread, not per leg)."""
    f = order.get("filledQuantity")
    n = int(round(float(f))) if f is not None else 0
    if str(order.get("status") or "").upper() == "FILLED" and not n:
        n = int(round(float(order.get("quantity") or rec.get("contracts") or 0)))
    return n


def open_lots(ticker: str, strike: float, expiration: str) -> list[int]:
    """The open fills at that strike/expiration, newest first — the order
    ``csp_flywheel.campaigns`` matches put_closed events in."""
    t = ticker.upper()
    legs = [p for c in cf.campaigns(log.derived_executions(log.load_state())) if c["ticker"] == t
            for p in cf.open_legs(c)
            if _eq(p.get("strike") or 0, strike) and str(p.get("expiration"))[:10] == str(expiration)[:10]]
    return [int(p.get("contracts") or 0) for p in reversed(legs)]


def _already_booked(order_id: str) -> int:
    return sum(int(e.get("contracts") or 0) for e in log.load_state().get("executions") or []
               if e.get("action") == "put_opened" and e.get("roll_kind") == "defensive"
               and str(e.get("broker_order_id") or "") == str(order_id))


def _book(rec: dict, n: int, order: dict) -> dict | None:
    """Book n filled contracts of the working roll order (never twice)."""
    import csp_autoroll
    import executor
    with _BOOK_LOCK:
        new = n - _already_booked(rec["order_id"])
        if new <= 0:
            return None
        debit, prem = csp_autoroll._fill_prices(order, rec)
        executor.book_flywheel_defensive_roll(
            rec["ticker"], rec["old"]["strike"], rec["old"]["expiration"], new, debit,
            rec["new"]["strike"], rec["new"]["expiration"], prem, order_id=rec["order_id"],
            roll_id=rec["roll_id"], lots=open_lots(rec["ticker"], rec["old"]["strike"], rec["old"]["expiration"]))
    log.append_order_journal({"kind": "csp_roll_fill", "order_id": rec["order_id"], "ticker": rec["ticker"],
                              "roll_id": rec["roll_id"], "contracts": new, "debit": debit, "premium": prem})
    return {"contracts": new, "debit_per_share": debit, "premium_per_share": prem}


def _notify(title: str, body: str, ticker: str, severity: str = "MEDIUM") -> None:
    try:
        import alerts
        import notifier
        notifier.dispatch([{"type": "INDEX_CSP_ROLL", "severity": severity, "ticker": ticker,
                            "message": title, "action": body, "action_url": "/?tab=Freedom"}],
                          alerts.get_settings(log.load_state()))
    except Exception as e:  # noqa: BLE001 — a failed push never undoes an order
        logger.warning("csp roll notification failed: %s", e)


def _desc(rec: dict) -> str:
    return (f"{rec['ticker']} {rec['old']['strike']:g} put → {rec['new']['strike']:g} "
            f"({rec['new']['expiration']})")


def run(now: datetime | None = None, client=None) -> list[dict]:
    """One pass over the ACTIVE account's working rolls. Books every fill; walks
    the credit toward its floor; gives up after MAX_STEPS. Returns what it did."""
    import accounts
    import csp_autoroll
    import data_handler
    now = _now(now)
    orders = _orders(log.load_state())
    if not orders:
        return []
    client = client or data_handler.broker_client()
    account_hash = accounts.broker_hash(client)
    done = []
    for key, rec in orders.items():
        if not rec.get("order_id"):
            continue
        try:
            order = client.get_order(account_hash, rec["order_id"]) or {}
        except Exception as e:  # noqa: BLE001
            logger.warning("csp roll: order %s status unavailable: %s", rec.get("order_id"), e)
            continue
        st = str(order.get("status") or "").upper()
        n = filled_contracts(order, rec)
        booked = _book(rec, n, order) if n else None
        if booked:
            rec = {**rec, "filled": rec["filled"] + booked["contracts"], "booked": rec["booked"] + [booked]}
        if st == "FILLED" and rec["filled"] >= rec["ordered"]:
            _save(key, None)
            last = rec["booked"][-1] if rec["booked"] else {}
            credit = (last.get("premium_per_share") or 0) - (last.get("debit_per_share") or 0)
            _notify(f"{rec['ticker']} put rolled ✅",
                    f"Rolled the {_desc(rec)} ×{rec['ordered']} for a ${credit:.2f} credit per share. "
                    "It's booked in your log.", rec["ticker"])
            done.append({"key": key, "result": "filled", "ticker": rec["ticker"], "contracts": rec["filled"]})
            continue
        if st in ("FILLED", "CANCELED", "REJECTED", "EXPIRED"):
            remaining = rec["ordered"] - rec["filled"]
            again = (st != "FILLED" and rec.get("canceling") and not rec.get("user_cancel") and remaining > 0
                     and rec["steps"] < MAX_STEPS and rec["limit"] > rec["price"]["floor"]
                     and csp_autoroll.in_tap_window(now))
            if again:
                nxt = {**rec, "contracts": remaining,
                       "limit": round(max(rec["price"]["floor"], rec["limit"] - rec["price"]["tick"]), 2),
                       "steps": rec["steps"] + 1, "placed_at": now.isoformat(), "order_id": None,
                       "canceling": False}
                _save(key, nxt)
                try:
                    oid = csp_autoroll._place(client, account_hash, nxt)
                except Exception as e:  # noqa: BLE001
                    oid = None
                    logger.warning("csp roll: re-place failed: %s", e)
                if oid:
                    nxt["order_id"] = oid
                    _save(key, nxt)
                    log.append_order_journal({"kind": "csp_roll_step", "order_id": oid, "ticker": rec["ticker"],
                                              "roll_id": rec["roll_id"], "limit": nxt["limit"],
                                              "step": nxt["steps"], "contracts": remaining})
                    done.append({"key": key, "result": "stepped", "limit": nxt["limit"]})
                    continue
            _save(key, None)
            part = (f" {rec['filled']} of {rec['ordered']} rolled and are booked; the rest stay as they were."
                    if rec["filled"] else " Nothing changed — your put is still open.")
            if st == "REJECTED":
                _notify(f"{rec['ticker']} put roll rejected",
                        str(order.get("statusDescription") or "Schwab rejected the order.") + part,
                        rec["ticker"], "HIGH")
            elif rec.get("user_cancel"):
                _notify(f"{rec['ticker']} put roll cancelled", "Cancelled at your request." + part, rec["ticker"])
            else:
                _notify(f"{rec['ticker']} put roll didn't fill",
                        f"Tried down to a ${rec['limit']:.2f} credit; cancelled.{part} Tap again to retry.",
                        rec["ticker"])
            done.append({"key": key, "result": "rejected" if st == "REJECTED" else
                         "canceled" if rec.get("user_cancel") else "gave_up" if rec.get("canceling") else st.lower(),
                         "filled": rec["filled"]})
            continue
        if rec.get("user_cancel") and not rec.get("canceling"):
            import csp_entry
            try:
                client.cancel_order(account_hash, rec["order_id"])
                rec = {**rec, "canceling": True, "cancel_error": None}
            except Exception as e:  # noqa: BLE001
                logger.warning("csp roll: cancel %s refused again: %s", rec["order_id"], e)
                rec = {**rec, "cancel_error": csp_entry._friendly(e)}
            _save(key, rec)
            done.append({"key": key, "result": "working", "filled": rec["filled"]})
            continue
        placed = datetime.fromisoformat(rec["placed_at"])
        if not rec.get("canceling") and (now - placed).total_seconds() >= STEP_SECONDS:
            try:
                client.cancel_order(account_hash, rec["order_id"])
                rec = {**rec, "canceling": True}
            except Exception as e:  # noqa: BLE001
                logger.warning("csp roll: cancel %s failed: %s", rec["order_id"], e)
        if booked or rec.get("canceling") != orders[key].get("canceling"):
            _save(key, rec)
        done.append({"key": key, "result": "working", "filled": rec["filled"]})
    return done
