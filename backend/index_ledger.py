"""Index-accumulation ledger events (Phase 1, Step 2).

The execution log stays the single append-only ground truth. Step 2 adds:

* ``contribution`` — external cash Travis adds (paydays). Never income.
* ``doodad_logged`` — an optional note of a big personal expense. INFORMATIONAL
  ONLY: no income, block, reserve or freedom figure ever reads it.
* ``index_entry_reversal`` — the undo path: a compensating event naming the entry
  it cancels (``reverses_id``). Nothing is edited or deleted in place.
* ``buy_shares`` / ``buy_write`` in index mode carry a ``funding_source`` — where
  the cash came from. THE MARTINGALE GUARD [HARD_CFM_RULE]: shares are never
  funded from roll-down intrinsic (it is a deferred obligation, not money earned).
* Dividends reuse the existing ``dividend_income`` event (per-share, shares,
  ex-date, pay-date) — no duplicate type.

Every total here is DERIVED on read from the log, bucketed with
``logging_handler.bucket_datetime`` like the theta ledger and Payouts, and never
persisted. The reserve-first split of each contribution is applied when the
position-management reserve is derived (Step 4).
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

import config
import logging_handler as log

CONTRIBUTION = "contribution"
DOODAD = "doodad_logged"
REVERSAL = "index_entry_reversal"
LEDGER_ACTIONS = (CONTRIBUTION, DOODAD)

# Where a share purchase's cash came from. Roll-down intrinsic is deliberately
# absent and named in FORBIDDEN so a mistyped or hand-built payload gets the
# Martingale-guard message rather than a generic "unknown".
FUNDING_SOURCES = ("contribution", "extrinsic", "dividend", "reserve_excess", "swap_proceeds")
FORBIDDEN_SOURCES = ("intrinsic", "roll_down_intrinsic", "roll_credit", "rollup_reserve",
                     "reserve")
DEFAULT_FUNDING_SOURCE = "contribution"
MAX_AMOUNT = 10_000_000.0


class MartingaleGuard(ValueError):
    """A share purchase tried to spend roll-down intrinsic."""


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _amount(v, label: str) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number") from None
    if not math.isfinite(x) or x <= 0 or x > MAX_AMOUNT:
        raise ValueError(f"{label} must be more than $0 and at most ${MAX_AMOUNT:,.0f}")
    return round(x, 2)


def _when(v) -> str:
    """An ISO timestamp for the entry: the given date (YYYY-MM-DD, noon UTC so it
    buckets to that calendar day everywhere) or now."""
    if v in (None, ""):
        return log.utcnow()
    try:
        d = datetime.strptime(str(v)[:10], "%Y-%m-%d")
    except ValueError:
        raise ValueError("date must be YYYY-MM-DD") from None
    if d.date() > datetime.now(timezone.utc).date():
        raise ValueError("date can't be in the future")
    return d.strftime("%Y-%m-%dT12:00:00Z")


def validate_funding_source(source, *, cost: float | None, state: dict) -> str:
    """The Martingale guard. Returns the normalized source or raises."""
    s = str(source or "").strip().lower()
    if s in FORBIDDEN_SOURCES:
        raise MartingaleGuard(
            "Martingale guard: share purchases can never be funded from roll-down "
            "intrinsic or the roll-up reserve — that money is owed back when the "
            "price recovers. Use contributions, realized extrinsic, dividends, swap "
            "proceeds, or released reserve excess.")
    if s not in FUNDING_SOURCES:
        raise ValueError(f"funding_source must be one of {', '.join(FUNDING_SOURCES)}")
    if s == "reserve_excess":
        import strategy_mode
        excess = strategy_mode.reserve_excess(state)
        if cost is None or cost > excess + 1e-6:
            raise ValueError(
                f"only ${excess:,.2f} of reserve excess is released right now — it is "
                "freed when the reserve exceeds the roll-up exposure for 2 weekly closes")
    return s


# ---------------------------------------------------------------------------
# Writes (each one appended event; the log is never edited)
# ---------------------------------------------------------------------------
# What kind of contribution: a regular PAYCHECK (around the 15th and the 30th) or
# a work BONUS (Travis: two a year). Bonuses are real money for blocks but are kept
# OUT of the regular inflow run-rate, so one lump can't make the next-block ETA
# look faster than the steady pace (the conservative reading).
CONTRIBUTION_KINDS = ("paycheck", "bonus")


def log_contribution(amount, date=None, note: str = "", kind: str = "paycheck") -> dict:
    kind = str(kind or "paycheck").strip().lower()
    if kind not in CONTRIBUTION_KINDS:
        raise ValueError(f"contribution kind must be one of {', '.join(CONTRIBUTION_KINDS)}")
    return log.append_execution({
        "action": CONTRIBUTION, "ticker": "", "amount": _amount(amount, "Contribution"),
        "date": _when(date), "note": str(note or "").strip()[:200], "kind": kind})


def contribution_kind(e: dict) -> str:
    """A contribution's kind; entries logged before kinds existed are paychecks."""
    k = str(e.get("kind") or "paycheck").lower()
    return k if k in CONTRIBUTION_KINDS else "paycheck"


def log_doodad(amount, note: str = "", date=None) -> dict:
    return log.append_execution({
        "action": DOODAD, "ticker": "", "amount": _amount(amount, "Amount"),
        "date": _when(date), "note": str(note or "").strip()[:200]})


def reverse_entry(entry_id: str, reason: str) -> dict:
    """Cancel a contribution or doodad with a compensating event."""
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("a reason is required to reverse an entry")
    state = log.load_state()
    target = next((e for e in state.get("executions", []) if e.get("id") == entry_id), None)
    if target is None or target.get("action") not in LEDGER_ACTIONS:
        raise ValueError(f"{entry_id} is not a contribution or doodad entry")
    if entry_id in _reversed_ids(state.get("executions", [])):
        raise ValueError(f"{entry_id} is already reversed")
    return log.append_execution({"action": REVERSAL, "ticker": "", "reverses_id": entry_id,
                                 "reason": reason[:200]})


def owned_shares(state: dict) -> dict[str, int]:
    """Shares held per ticker, replayed from the DERIVED executions (never the
    position mirror). Counts every share-moving event, put assignments included."""
    held: dict[str, int] = {}
    for e in log.derived_executions(state):
        t = str(e.get("ticker") or "").upper()
        a = e.get("action")
        if a == "buy_shares":
            delta = int(e.get("qty") or 0)
        elif a == "put_assigned":
            delta = int(e.get("shares_received") or 0)
        elif a in ("sell_shares", "close_shares_assigned"):
            delta = -int(e.get("qty") or 0)
        elif a == "adjustment" and (e.get("instrument_type") or "").upper() == "EQUITY":
            delta = int(round(float(e.get("quantity_delta") or 0)))
        else:
            continue
        held[t] = max(0, held.get(t, 0) + delta)
    return held


# ---------------------------------------------------------------------------
# Derived views (pure, on read)
# ---------------------------------------------------------------------------
def _reversed_ids(execs) -> set[str]:
    return {e.get("reverses_id") for e in execs if e.get("action") == REVERSAL}


def _bucket_keys(e: dict) -> tuple[str | None, str | None]:
    when = log.bucket_datetime(e)
    if not when:
        return None, None
    iso = when.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}", when.strftime("%Y-%m")


def ledger(state: dict) -> dict:
    """Contributions, doodads and share purchases by funding source — totals, by
    ISO week and by calendar month. Reversed entries drop out entirely."""
    execs = [e for e in state.get("executions", [])
             if not e.get("excluded") and not e.get("reversed_by")]
    gone = _reversed_ids(execs)
    out = {"contributions": {"records": [], "total": 0.0, "by_week": {}, "by_month": {},
                             "by_kind": {k: 0.0 for k in CONTRIBUTION_KINDS},
                             "by_week_kind": {k: {} for k in CONTRIBUTION_KINDS}},
           "doodads": {"records": [], "total": 0.0},
           "share_buys": {"by_funding_source": {}, "unattributed": 0.0}}
    for e in execs:
        a = e.get("action")
        if a not in LEDGER_ACTIONS or e.get("id") in gone:
            continue
        amt = float(e.get("amount") or 0)
        rec = {"id": e.get("id"), "date": str(e.get("date") or "")[:10], "amount": amt,
               "note": e.get("note") or ""}
        if a == CONTRIBUTION:
            c = out["contributions"]
            kind = contribution_kind(e)
            rec["kind"] = kind
            c["records"].append(rec)
            c["total"] += amt
            c["by_kind"][kind] = round(c["by_kind"][kind] + amt, 2)
            wk, mo = _bucket_keys(e)
            if wk:
                c["by_week"][wk] = round(c["by_week"].get(wk, 0.0) + amt, 2)
                c["by_month"][mo] = round(c["by_month"].get(mo, 0.0) + amt, 2)
                bk = c["by_week_kind"][kind]
                bk[wk] = round(bk.get(wk, 0.0) + amt, 2)
        else:
            out["doodads"]["records"].append(rec)
            out["doodads"]["total"] += amt
    for e in log.derived_executions(state):
        if e.get("action") not in ("buy_shares",):
            continue
        cost = float(e.get("execution_total") or 0)
        src = e.get("funding_source")
        if src:
            b = out["share_buys"]["by_funding_source"]
            b[src] = round(b.get(src, 0.0) + cost, 2)
        else:
            out["share_buys"]["unattributed"] = round(out["share_buys"]["unattributed"] + cost, 2)
    out["contributions"]["total"] = round(out["contributions"]["total"], 2)
    out["doodads"]["total"] = round(out["doodads"]["total"], 2)
    out["funding_sources"] = list(FUNDING_SOURCES)
    return out
