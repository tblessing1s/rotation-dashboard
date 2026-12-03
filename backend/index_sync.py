"""Schwab sync view for the Freedom game (Travis, 2026-12-01: "it's connected to
my Schwab account, so it should know how much I have").

READ-ONLY, zero authority. It puts side by side what the BOOK knows (the
execution log — the single source of truth) and what SCHWAB reports:

* cash — the live Schwab balance via account_gate.resolve_operating_cash (the
  same read the entry gate uses; falls back to the last known value);
* index-fund shares — the book's replayed shares vs the last fresh
  reconciliation snapshot (state.reconciliation.last.broker_view);
* trades Schwab saw that the book hasn't booked yet — the open ingestion
  proposals on index funds, which the operator adopts in Settings → Data health.

It never writes an execution: a difference is shown with the fix (adopt the
trade), never patched (NO_AUTO_REMEDIATION).
"""
from __future__ import annotations

from datetime import datetime, timezone

import config
import logging_handler as log


def deck_tickers(state: dict) -> list[str]:
    import fund_deck
    out = []
    for s in fund_deck.fund_sets(state):
        for f in s.get("funds") or []:
            t = str(f.get("ticker") or "").upper()
            if t and t not in out:
                out.append(t)
    return out


def _broker_snapshot(state: dict, now: datetime | None = None) -> dict:
    rep = (state.get("reconciliation") or {}).get("last") or {}
    view = rep.get("broker_view")
    as_of = rep.get("as_of")
    if not rep.get("broker_ok") or view is None:
        return {"ok": False, "as_of": as_of, "fresh": False, "shares": {}}
    fresh = False
    try:
        t = datetime.strptime(str(as_of)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        fresh = ((now or datetime.now(timezone.utc)) - t).total_seconds() / 3600 <= float(config.RECONCILE_STALE_HOURS)
    except (TypeError, ValueError):
        pass
    shares: dict[str, int] = {}
    for i in view:
        if i.get("instrument_type") == "EQUITY":
            u = str(i.get("underlying") or "").upper()
            shares[u] = shares.get(u, 0) + int(round(float(i.get("quantity") or 0)))
    return {"ok": True, "as_of": as_of, "fresh": fresh, "shares": shares}


def status(state: dict, cash: dict | None = None, now: datetime | None = None) -> dict:
    """The side-by-side. ``cash`` is injectable for tests (else a live read)."""
    import index_ledger
    import schwab_api
    import strategy_mode
    if cash is None:
        import account_gate
        cash = account_gate.resolve_operating_cash(state)
    demo = bool(config.demo_enabled())
    connected = (not demo) and bool(schwab_api.configured())
    reserve = float(strategy_mode.position_management_reserve(state))
    amount = cash.get("amount")
    # The same picture as the Farm's Cash card: the cash securing open puts (and
    # working put entries) is set aside too, not just the call reserve.
    pic = None
    try:
        import csp_flywheel as cf
        import fund_deck
        camps = cf.campaigns(log.derived_executions(state),
                             {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]})
        working = list(((state.get("metadata") or {}).get("csp_entry_orders") or {}).values())
        fields = {}
        if cash.get("source") == "schwab":
            try:
                import data_handler
                fields = data_handler.broker_client().cash_fields()
            except Exception:  # noqa: BLE001
                fields = {}
        pic = cf.cash_picture(amount=float(amount) if amount is not None else None, source=cash.get("source"),
                              reserve=reserve, aside=cf.set_aside(camps, working), fields=fields,
                              error=cash.get("error"))
    except Exception:  # noqa: BLE001 — the Bank never fails on the put picture
        pic = None
    if pic and amount is not None:
        spendable = pic["spendable"]
        put_aside = 0.0 if pic["held_by_broker"] else pic["set_aside"]
    else:
        spendable = max(0.0, float(amount) - reserve) if amount is not None else None
        put_aside = 0.0

    tickers = deck_tickers(state)
    book = index_ledger.owned_shares(state)
    snap = _broker_snapshot(state, now)
    props = [p for p in ((state.get("ingestion") or {}).get("proposals") or [])
             if str(p.get("ticker") or "").upper() in tickers]
    pending = {}
    for p in props:
        t = str(p.get("ticker")).upper()
        pending[t] = pending.get(t, 0) + 1

    rows = []
    for t in sorted(set(tickers) & (set(book) | set(snap["shares"]))):
        b = int(book.get(t) or 0)
        s = snap["shares"].get(t) if snap["ok"] else None
        if not b and not s:
            continue
        rows.append({"ticker": t, "book_shares": b, "schwab_shares": s,
                     "difference": (s - b) if s is not None else None,
                     "pending_trades": pending.get(t, 0)})
    mismatches = [r for r in rows if r["difference"]]
    return {
        "authority": "none",
        "demo": demo,
        "connected": connected,
        "cash": {"amount": amount, "source": cash.get("source"), "error": cash.get("error"),
                 "reserve": round(reserve, 2),
                 "put_set_aside": round(put_aside, 2),
                 "put_set_aside_total": (pic or {}).get("set_aside") or 0.0,
                 "held_by_broker": bool((pic or {}).get("held_by_broker")),
                 "pending_deposits": (pic or {}).get("pending_deposits"),
                 "spendable": round(spendable, 2) if spendable is not None else None},
        "holdings": rows,
        "holdings_as_of": snap["as_of"],
        "holdings_fresh": snap["fresh"],
        "holdings_known": snap["ok"],
        "pending_trades": len(props),
        "in_sync": snap["ok"] and not mismatches and not props,
        "mismatches": len(mismatches),
    }
