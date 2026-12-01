"""Paycheck detection (Travis, 2026-12-01): money that lands at Schwab becomes a
one-tap contribution in the Freedom game instead of something to type in.

transaction_ingest recognizes incoming cash deposits on the Schwab feed and keeps
them open in ``state.ingestion.deposit_proposals``. This module turns them into
inbox items with a best guess — paycheck or bonus — and books one only when the
operator taps it (``log_deposit``), through the same index_ledger contribution
event a hand-typed paycheck uses. ``dismiss_deposit`` marks a deposit as not a
contribution (a transfer, a refund). Either way the Schwab transaction id goes
into the ingestion dedupe ledger, so it is never offered twice.

Nothing here trades or sells; it only offers to log money that arrived.
"""
from __future__ import annotations

from datetime import datetime

import logging_handler as log

SOURCE_DEPOSIT = "deposit_contribution"
SOURCE_DISMISSED = "deposit_dismissed"
DUPLICATE_WINDOW_DAYS = 4


def _date(v) -> str | None:
    return str(v)[:10] if v else None


def guess_kind(amount: float, settings: dict) -> str:
    """Paycheck unless it looks like a bonus: near the typical bonus, or well
    above a normal paycheck."""
    per = float(settings.get("contribution_per_paycheck") or 0)
    bonus = float(settings.get("typical_bonus") or 0)
    if bonus and amount >= 0.6 * bonus and (not per or amount > 1.5 * per):
        return "bonus"
    if per and amount >= 2.5 * per:
        return "bonus"
    return "paycheck"


def _logged_contributions(state: dict) -> list[dict]:
    import index_ledger
    execs = state.get("executions") or []
    reversed_ids = {e.get("reverses_id") for e in execs if e.get("action") == index_ledger.REVERSAL}
    return [e for e in execs if e.get("action") == index_ledger.CONTRIBUTION and e.get("id") not in reversed_ids]


def _possible_duplicate(dep: dict, contributions: list[dict]) -> str | None:
    """A hand-logged contribution of the same amount within a few days."""
    d = _date(dep.get("time"))
    if not d:
        return None
    try:
        day = datetime.strptime(d, "%Y-%m-%d")
    except ValueError:
        return None
    for c in contributions:
        try:
            cday = datetime.strptime(_date(c.get("date")) or "", "%Y-%m-%d")
        except ValueError:
            continue
        if abs(float(c.get("amount") or 0) - dep["amount"]) < 0.01 and abs((cday - day).days) <= DUPLICATE_WINDOW_DAYS:
            return c.get("id")
    return None


def open_deposits(state: dict) -> list[dict]:
    """Deposits waiting for a tap, newest first, each with a guessed kind."""
    import fund_deck
    import transaction_ingest
    done = transaction_ingest.ingested_ids(state)
    settings = dict(fund_deck.resolve(state))
    contribs = _logged_contributions(state)
    if not settings.get("contribution_per_paycheck"):
        # No paycheck amount set: your usual logged paycheck stands in for it.
        pays = sorted(float(c.get("amount") or 0) for c in contribs
                      if str(c.get("kind") or "paycheck") == "paycheck")
        if pays:
            settings["contribution_per_paycheck"] = pays[len(pays) // 2]
    out = []
    for d in (state.get("ingestion") or {}).get("deposit_proposals") or []:
        if d.get("transaction_id") in done:
            continue
        out.append({**d, "date": _date(d.get("time")),
                    "guess": guess_kind(float(d.get("amount") or 0), settings),
                    "possible_duplicate": _possible_duplicate(d, contribs)})
    out.sort(key=lambda d: d.get("date") or "", reverse=True)
    return out


def _find(state: dict, transaction_id: str) -> dict:
    hit = next((d for d in open_deposits(state) if d["transaction_id"] == str(transaction_id)), None)
    if hit is None:
        raise ValueError("that deposit is not waiting (already logged or dismissed?)")
    return hit


def log_deposit(transaction_id: str, kind: str | None = None) -> dict:
    """Book a Schwab deposit as a paycheck/bonus contribution (one tap)."""
    import index_ledger
    import transaction_ingest
    dep = _find(log.load_state(), transaction_id)
    entry = index_ledger.log_contribution(
        dep["amount"], date=dep["date"], kind=kind or dep["guess"],
        note=f"Schwab deposit ({dep.get('type', '').replace('_', ' ').lower()})")

    def _mark(state):
        transaction_ingest.record_ingested(state, dep["transaction_id"], source=SOURCE_DEPOSIT,
                                           execution_ids=[entry.get("id")])
    log.mutate_state(_mark)
    return entry


def dismiss_deposit(transaction_id: str) -> dict:
    """Not a contribution (a transfer, a refund…): never offered again."""
    import transaction_ingest
    dep = _find(log.load_state(), transaction_id)

    def _mark(state):
        transaction_ingest.record_ingested(state, dep["transaction_id"], source=SOURCE_DISMISSED)
    log.mutate_state(_mark)
    return {"dismissed": dep["transaction_id"]}
