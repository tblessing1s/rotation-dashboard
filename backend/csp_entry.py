"""CSP flywheel one-tap entry — "Place at Schwab" for the Seed bed's suggested put,
booked automatically when it fills (Travis, 2026-12-03: "let's do a one tap put
entry … make sure that the entry gets logged automatically when the trade is
successful").

THE OPERATOR'S TAP IS THE AUTHORITY. Nothing here ever places an order on its own:
``place`` runs only from the confirm button, and only for the suggestion as it
stands at that moment. It re-reads the suggestion (a fresh chain) and refuses if
  * the book isn't in INDEX_ACCUMULATION mode, live trading is off / demo, or
    Schwab isn't connected;
  * it's outside 9:45 ET–the close on a trading day (4:00, or 1:00 on an early-close day);
  * the suggestion isn't "sell a put" any more, or moved (another fund, strike or
    week than the one confirmed), or the cash no longer secures it;
  * more contracts than the suggestion sized, or the quote looks stale (mid more
    than 15% BELOW the model — selling cheap) or has no bid/ask. A mid ABOVE the
    model only warns: it favours the seller and the limit never goes below the floor;
  * an entry for that fund is already working.

Price: SELL_TO_OPEN at the suggested limit (the mid), stepping one tick toward the
floor (mid − ¼ spread, never below the bid) every 2 minutes, at most 3 steps;
still unfilled → cancelled and the operator is told (re-entry is another tap).

THE FILL IS BOOKED BY THE APP. ``run`` (the scheduler, every minute, and every
status poll from the UI) checks each working entry at Schwab: a fill — whole or
partial — is booked at once through ``executor.book_flywheel_put_opened``
(put_opened, mode "live", strategy csp_flywheel, the broker order id), at the
broker's execution price, and pushed to the operator. An execution already
carrying that order id is never booked twice.
"""
from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime

import csp_flywheel as cf
import logging_handler as log

logger = logging.getLogger("cfm.alerts")
ORDERS_KEY = "csp_entry_orders"
STEP_SECONDS = 120
MAX_STEPS = 3
# The scheduler's minute tick and the Seed bed's poll both run ``run`` and can land
# together (gunicorn threads): the already-booked check and the booking must be one
# step, or both see "not booked yet" and the fill is logged twice.
_BOOK_LOCK = threading.Lock()


class EntryRefused(ValueError):
    """The tap can't be placed as confirmed (the reason is the message)."""


class SuggestionMoved(EntryRefused):
    """The suggestion changed since the operator reviewed it."""


def _now(now: datetime | None) -> datetime:
    import csp_autoroll
    return now or datetime.now(csp_autoroll.ET)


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


def blockers(state: dict | None = None, now: datetime | None = None) -> list[str]:
    """Why a tap can't place right now (empty = it can)."""
    import csp_autoroll
    import executor
    import schwab_api
    import strategy_mode
    state = state if state is not None else log.load_state()
    out = []
    if not strategy_mode.is_index(state):
        out.append("The book isn't in index mode")
    if not executor.live_transmit():
        out.append("Live trading is off (or this is demo data)")
    elif not schwab_api.configured():
        out.append("Schwab isn't connected")
    if not csp_autoroll.in_tap_window(_now(now)):
        out.append(csp_autoroll.tap_window_text(_now(now)))
    return out


def status(state: dict | None = None, now: datetime | None = None) -> dict:
    state = state if state is not None else log.load_state()
    b = blockers(state, now)
    return {"ready": not b, "blockers": b, "orders": list(_orders(state).values()),
            "step_seconds": STEP_SECONDS, "max_steps": MAX_STEPS}


# ---------------------------------------------------------------------------
# The tap
# ---------------------------------------------------------------------------
def validate(sug: dict, ticker: str, strike: float, expiration: str, contracts: int) -> dict:
    """Check the confirmed ticket against the CURRENT suggestion. PURE. Returns
    the suggested put; raises EntryRefused / SuggestionMoved."""
    # The next block's put, then the puts on other deck funds the leftover cash secures.
    puts = ([sug["put"]] if sug.get("action") == "sell_put" and sug.get("put") else []) + list(sug.get("more") or [])
    if not puts:
        raise EntryRefused(sug.get("why") or sug.get("chain_error") or "There's no put to sell right now.")
    t = str(ticker).upper()
    put = next((p for p in puts if p["ticker"] == t), None)
    if put is None:
        raise SuggestionMoved(f"No {t} put is suggested right now (the cash goes to "
                              f"{', '.join(p['ticker'] for p in puts)}) — review it and tap again.")
    if (abs(float(put["strike"]) - float(strike)) > 1e-6
            or str(put["expiration"])[:10] != str(expiration)[:10]):
        raise SuggestionMoved(f"The suggestion moved to the {put['ticker']} {put['strike']:g} put "
                              f"({put['expiration']}) — review it and tap again.")
    n = int(contracts or 0)
    if n < 1 or n > int(put.get("contracts") or 0):
        raise EntryRefused(f"Contracts must be 1–{put.get('contracts') or 0} (what your cash secures, up to your cap).")
    if put.get("cash_ok") is False:
        raise EntryRefused("Not enough cash above the call reserve to secure it.")
    price = put.get("price") or {}
    if not price.get("target"):
        raise EntryRefused("No usable quote on that put right now.")
    if price.get("model_blocks"):
        raise EntryRefused(price["model_warning"])
    chk = put.get("checks") or {}
    if chk.get("bid") is None or chk.get("ask") is None:
        raise EntryRefused("No bid/ask quoted on that put right now.")
    return put


def place(ticker: str, strike: float, expiration: str, contracts: int, now: datetime | None = None,
          client=None, fetch_chain=None) -> dict:
    """Place the confirmed put at Schwab (SELL_TO_OPEN, limit at the mid). Raises
    EntryRefused when it can't; returns the working-entry record."""
    import accounts
    import data_handler
    import schwab_api
    now = _now(now)
    state = log.load_state()
    b = blockers(state, now)
    if b:
        raise EntryRefused(b[0] + ".")
    t = str(ticker).upper()
    if any(r["ticker"] == t for r in _orders(state).values()):
        raise EntryRefused(f"A {t} put entry is already working — wait for it or cancel it.")
    import csp_roll
    if any(r["ticker"] == t for r in csp_roll._orders(state).values()):
        raise EntryRefused(f"A {t} put roll is working — wait for it to finish first.")
    # The tapped fund's chain is read fresh; the others may come from the short cache.
    fetch_chain = fetch_chain or (lambda x: cf._fetch_chain(x, fresh=str(x).upper() == t))
    sug = cf.suggest(state, today=now.date(), fetch_chain=fetch_chain)
    put = validate(sug, t, strike, expiration, contracts)
    n = int(contracts)
    p = put["price"]
    symbol = put.get("symbol") or schwab_api.occ_option_symbol(t, put["expiration"], put["strike"], call=False)
    eid = f"cspe-{uuid.uuid4().hex[:10]}"
    rec = {"entry_id": eid, "ticker": t, "strike": float(put["strike"]), "expiration": put["expiration"][:10],
           "symbol": symbol, "ordered": n, "contracts": n, "filled": 0, "booked": [],
           "price": {"target": p["target"], "floor": p["floor"], "tick": p["tick"]},
           "limit": p["target"], "steps": 0, "placed_at": now.isoformat(), "order_id": None,
           "canceling": False, "light": sug.get("light"), "rung": put.get("rung"),
           "entry_context": {"rules": put.get("rules"), "market_light": sug.get("light"),
                             "fund_light": (put.get("fund_light") or {}).get("color"),
                             "light": put.get("entry_light") or (put.get("put_light") or {}).get("used"),
                             "abs_delta": put.get("abs_delta"), "iv": put.get("iv"),
                             "spot": put.get("spot"), "buy_price": (sug.get("buy_price") or {}).get("price"),
                             "premium_pct_of_cash": put.get("yield_on_cash_pct")}}
    _save(eid, rec)                                   # durable BEFORE the broker call
    client = client or data_handler.broker_client()
    try:
        oid = _send(client, accounts.broker_hash(client), rec)
    except Exception as e:  # noqa: BLE001
        _save(eid, None)
        raise EntryRefused(f"Schwab didn't take the order: {e}") from e
    if not oid:
        _save(eid, None)
        raise EntryRefused("Schwab accepted the order but returned no order id — check Schwab before trying again.")
    rec["order_id"] = oid
    _save(eid, rec)
    log.append_order_journal({"kind": "csp_entry_place", "order_id": oid, "ticker": t, "entry_id": eid,
                              "strike": rec["strike"], "expiration": rec["expiration"], "contracts": n,
                              "limit": rec["limit"], "stock_price": put.get("spot")})
    return rec


def _send(client, account_hash, rec: dict) -> str | None:
    import schwab_api
    order = schwab_api.build_single_leg_order("SELL_TO_OPEN", int(rec["contracts"]), rec["symbol"], rec["limit"])
    resp = client.place_order(account_hash, order) or {}
    return str(resp.get("orderId") or "") or None


def cancel(entry_id: str, client=None) -> dict:
    """The operator's cancel: ask Schwab to cancel; the next poll books any part
    that filled first and clears the entry (it never re-places)."""
    import accounts
    import data_handler
    rec = _orders(log.load_state()).get(entry_id)
    if not rec:
        raise EntryRefused("That entry isn't working any more.")
    client = client or data_handler.broker_client()
    # Remember the request FIRST: if Schwab refuses the DELETE (rate limit), the
    # watcher keeps asking every pass — and never steps/re-places this entry.
    rec = {**rec, "user_cancel": True}
    _save(entry_id, rec)
    if rec.get("order_id"):
        try:
            client.cancel_order(accounts.broker_hash(client), rec["order_id"])
        except Exception as e:  # noqa: BLE001
            logger.warning("csp entry: cancel %s refused: %s", rec["order_id"], e)
            rec = {**rec, "cancel_error": _friendly(e)}
            _save(entry_id, rec)
            return rec
    rec = {**rec, "canceling": True, "cancel_error": None}
    _save(entry_id, rec)
    return rec


def _friendly(e: Exception) -> str:
    msg = str(e)
    if "429" in msg or "Too many requests" in msg:
        return ("Schwab is limiting requests right now (too many in the last minute). "
                "The cancel is queued and retried automatically every minute until Schwab takes it.")
    return f"Schwab didn't take the cancel yet ({msg[:120]}); it's retried automatically."


# ---------------------------------------------------------------------------
# The watcher (scheduler tick + UI polls)
# ---------------------------------------------------------------------------
def fill(order: dict, fallback: float) -> tuple[int, float]:
    """(contracts filled, average price per share) from Schwab's order."""
    qty = 0.0
    total = 0.0
    for act in order.get("orderActivityCollection") or []:
        for ex in act.get("executionLegs") or []:
            q, px = ex.get("quantity"), ex.get("price")
            if q and px is not None:
                qty += float(q)
                total += float(q) * float(px)
    filled = order.get("filledQuantity")
    n = int(round(float(filled))) if filled is not None else int(round(qty))
    if str(order.get("status") or "").upper() == "FILLED" and not n:
        n = int(round(float(order.get("quantity") or 0)))
    avg = total / qty if qty else float(order.get("price") or fallback)
    return n, round(avg, 4)


def _already_booked(order_id: str) -> int:
    n = 0
    for e in log.load_state().get("executions") or []:
        if e.get("action") == "put_opened" and str(e.get("broker_order_id") or "") == str(order_id):
            n += int(e.get("contracts") or 0)
    return n


def _book(rec: dict, n: int, px: float) -> dict | None:
    """Book n newly filled contracts of the working order (never twice)."""
    import executor
    with _BOOK_LOCK:
        have = _already_booked(rec["order_id"])
        new = n - have
        if new <= 0:
            return None
        res = executor.book_flywheel_put_opened(rec["ticker"], rec["strike"], rec["expiration"], new, px,
                                                order_id=rec["order_id"], entry_id=rec["entry_id"],
                                                entry_context=rec.get("entry_context"))
    log.append_order_journal({"kind": "csp_entry_fill", "order_id": rec["order_id"], "ticker": rec["ticker"],
                              "entry_id": rec["entry_id"], "contracts": new, "premium_per_share": px})
    return {"contracts": new, "premium_per_share": px, "execution_id": res.get("execution_id")}


def _notify(title: str, body: str, ticker: str, severity: str = "MEDIUM") -> None:
    try:
        import alerts
        import notifier
        notifier.dispatch([{"type": "INDEX_CSP_ENTRY", "severity": severity, "ticker": ticker,
                            "message": title, "action": body, "action_url": "/?tab=Freedom"}],
                          alerts.get_settings(log.load_state()))
    except Exception as e:  # noqa: BLE001 — a failed push never undoes an order
        logger.warning("csp entry notification failed: %s", e)


def _desc(rec: dict, n: int | None = None) -> str:
    n = rec["ordered"] if n is None else n
    return f"{rec['ticker']} {rec['strike']:g} put{' ×' + str(n) if n > 1 else ''} ({rec['expiration']})"


def run(now: datetime | None = None, client=None) -> list[dict]:
    """One pass over the ACTIVE account's working entries. Books every fill; walks
    the price; gives up after MAX_STEPS. Returns what it did."""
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
            logger.warning("csp entry: order %s status unavailable: %s", rec.get("order_id"), e)
            continue
        st = str(order.get("status") or "").upper()
        n, px = fill(order, rec["limit"])
        booked = _book(rec, n, px) if n else None
        if booked:
            rec = {**rec, "filled": rec["filled"] + booked["contracts"],
                   "booked": rec["booked"] + [booked]}
        if st == "FILLED":
            _save(key, None)
            total = rec["filled"]
            avg = sum(b["contracts"] * b["premium_per_share"] for b in rec["booked"]) / total if total else px
            _notify(f"{rec['ticker']} put sold ✅",
                    f"Sold the {_desc(rec, total)} at ${avg:.2f} — ${avg * 100 * total:,.0f} premium. "
                    "It's booked in your log.", rec["ticker"])
            done.append({"key": key, "result": "filled", "ticker": rec["ticker"], "contracts": total, "premium_per_share": avg})
            continue
        if st in ("CANCELED", "REJECTED", "EXPIRED"):
            remaining = rec["ordered"] - rec["filled"]
            again = (rec.get("canceling") and not rec.get("user_cancel") and remaining > 0
                     and rec["steps"] < MAX_STEPS and rec["limit"] > rec["price"]["floor"]
                     and csp_autoroll.in_tap_window(now))
            if again:
                nxt = {**rec, "contracts": remaining, "limit": round(max(rec["price"]["floor"],
                                                                         rec["limit"] - rec["price"]["tick"]), 2),
                       "steps": rec["steps"] + 1, "placed_at": now.isoformat(), "order_id": None,
                       "canceling": False}
                _save(key, nxt)
                try:
                    oid = _send(client, account_hash, nxt)
                except Exception as e:  # noqa: BLE001
                    oid = None
                    logger.warning("csp entry: re-place failed: %s", e)
                if oid:
                    nxt["order_id"] = oid
                    _save(key, nxt)
                    log.append_order_journal({"kind": "csp_entry_step", "order_id": oid, "ticker": rec["ticker"],
                                              "entry_id": rec["entry_id"], "limit": nxt["limit"],
                                              "step": nxt["steps"], "contracts": remaining})
                    done.append({"key": key, "result": "stepped", "limit": nxt["limit"]})
                    continue
            _save(key, None)
            part = f" {rec['filled']} of {rec['ordered']} filled and are booked." if rec["filled"] else ""
            if st == "REJECTED":
                _notify(f"{rec['ticker']} put entry rejected",
                        str(order.get("statusDescription") or "Schwab rejected the order.") + part,
                        rec["ticker"], "HIGH")
            elif rec.get("user_cancel"):
                _notify(f"{rec['ticker']} put entry cancelled", "Cancelled at your request." + part, rec["ticker"])
            else:
                _notify(f"{rec['ticker']} put entry didn't fill",
                        f"Tried down to ${rec['limit']:.2f}; cancelled.{part} Tap again to retry.", rec["ticker"])
            done.append({"key": key, "result": "rejected" if st == "REJECTED" else
                         "canceled" if rec.get("user_cancel") else "gave_up" if rec.get("canceling") else st.lower(),
                         "filled": rec["filled"]})
            continue
        # Still working, and the operator asked to cancel but Schwab refused it:
        # ask again (never step or re-place a cancelled entry).
        if rec.get("user_cancel") and not rec.get("canceling"):
            try:
                client.cancel_order(account_hash, rec["order_id"])
                rec = {**rec, "canceling": True, "cancel_error": None}
            except Exception as e:  # noqa: BLE001
                logger.warning("csp entry: cancel %s refused again: %s", rec["order_id"], e)
                rec = {**rec, "cancel_error": _friendly(e)}
            _save(key, rec)
            done.append({"key": key, "result": "working", "filled": rec["filled"]})
            continue
        # Still working: step the price (cancel first; the next poll re-places).
        placed = datetime.fromisoformat(rec["placed_at"])
        if not rec.get("canceling") and (now - placed).total_seconds() >= STEP_SECONDS:
            try:
                client.cancel_order(account_hash, rec["order_id"])
                rec = {**rec, "canceling": True}
            except Exception as e:  # noqa: BLE001
                logger.warning("csp entry: cancel %s failed: %s", rec["order_id"], e)
        if booked or rec.get("canceling") != orders[key].get("canceling"):
            _save(key, rec)
        done.append({"key": key, "result": "working", "filled": rec["filled"]})
    return done


# ---------------------------------------------------------------------------
# Fills booked twice (the race fixed by _BOOK_LOCK): find and remove the extra
# ---------------------------------------------------------------------------
def duplicate_fills(executions: list[dict], journal: list[dict]) -> list[dict]:
    """One-tap entries booked for MORE contracts than their Schwab order was for.
    PURE. The order size comes from the order journal (each placement and price
    step records its order id and contracts); an order the journal doesn't know is
    never flagged. ``extra_ids`` are the newest entries covering the surplus —
    voiding them leaves exactly what filled."""
    ordered = {}
    for j in journal or []:
        if j.get("kind") in ("csp_entry_place", "csp_entry_step") and j.get("order_id"):
            ordered[str(j["order_id"])] = int(j.get("contracts") or 0)
    by_order: dict[str, list[dict]] = {}
    for e in executions or []:
        oid = str(e.get("broker_order_id") or "")
        if e.get("action") == "put_opened" and oid and not e.get("excluded") and oid in ordered:
            by_order.setdefault(oid, []).append(e)
    out = []
    for oid, rows in by_order.items():
        booked = sum(int(e.get("contracts") or 0) for e in rows)
        surplus = booked - ordered[oid]
        if surplus <= 0:
            continue
        extra = []
        for e in sorted(rows, key=lambda e: (str(e.get("date") or ""), str(e.get("id") or "")), reverse=True):
            n = int(e.get("contracts") or 0)
            if n <= surplus:
                extra.append(e["id"])
                surplus -= n
            if surplus <= 0:
                break
        if not extra:
            continue
        r0 = rows[0]
        out.append({"order_id": oid, "ticker": r0.get("ticker"), "strike": r0.get("strike"),
                    "expiration": r0.get("expiration"), "ordered": ordered[oid], "booked": booked,
                    "extra_ids": extra})
    return out


def find_duplicates(state: dict | None = None) -> list[dict]:
    state = state if state is not None else log.load_state()
    return duplicate_fills(state.get("executions") or [], log.order_journal_entries())


def remove_duplicate(order_id: str) -> dict:
    """Void the extra entries of one order booked twice (soft delete — the record
    stays for audit and can be restored from History)."""
    import executor
    hit = next((d for d in find_duplicates() if d["order_id"] == str(order_id)), None)
    if not hit:
        raise EntryRefused("That order isn't booked more than once (anymore).")
    return executor.void_executions(hit["extra_ids"],
                                    f"duplicate booking of Schwab order {order_id} "
                                    f"({hit['booked']} booked, {hit['ordered']} ordered)")
