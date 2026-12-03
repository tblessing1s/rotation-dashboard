"""Flywheel nudges — display/notify only, ZERO authority (never imported by the
decision path; guarded in test_game). Nothing here trades.

* CASH READY (``cash_ready_step`` / ``check_cash_ready``): one push the first
  time free cash (cash − puts' set-aside − call reserve) secures at least one
  contract of the next block's put, so a paycheck or a call's premium doesn't sit
  until the app is opened. It re-arms only after the cash drops below one
  contract again (or a put is sold), so it never repeats while nothing changed.
  Scheduler: every 15 minutes, 8:00–20:00 ET weekdays, index mode.

* EXPIRY-DAY PLAN (``expiry_plan``): on a put's last two days (Thursday and
  Friday for a weekly), what is likely to happen — in the money: likely
  assigned, the shares and blocks you'd own and the first calls Monday; out of
  the money: likely expires, the cash it frees and next week's put; within 1% of
  the strike: too close to call, both outcomes. A 📬 card per put and a badge on
  the Farm's Puts stage.
"""
from __future__ import annotations

from datetime import date, datetime

import logging_handler as log

LOT = 100
KEY = "flywheel_cash_ready"
CLOSE_PCT = 1.0          # within 1% above the strike: too close to call


# ---------------------------------------------------------------------------
# Cash ready
# ---------------------------------------------------------------------------
def cash_ready_step(prev: dict | None, *, fund: str | None, secured: int, busy: bool,
                    today: date) -> tuple[dict, bool]:
    """(new record, push?) — push on the step from "can't secure one contract"
    to "can". PURE."""
    prev = prev or {}
    if not fund or busy or secured < 1:
        return {"fund": fund, "secured": 0, "armed": True, "as_of": today.isoformat()}, False
    armed = prev.get("armed", True) or prev.get("fund") != fund
    rec = {"fund": fund, "secured": secured, "armed": False, "as_of": today.isoformat(),
           "since": prev.get("since") if not armed else today.isoformat()}
    return rec, bool(armed)


def check_cash_ready(today: date | None = None) -> dict | None:
    """The ACTIVE account: compute, store, and push once when cash crosses."""
    import csp_flywheel as cf
    import fund_deck
    import index_metrics
    state = log.load_state()
    today = today or date.today()
    m = index_metrics.live(state)
    fund = (m.get("next_block") or {}).get("target")
    price = ((m.get("funds") or {}).get(fund) or {}).get("price") if fund else None
    tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    camps = cf.campaigns(log.derived_executions(state), tickers)
    pic = cf.cash_for(state, camps)
    free = pic.get("spendable")
    per = price * LOT if price else None
    cur = next((c for c in camps if c["ticker"] == fund and c.get("status") == "open"), None)
    room = max(0, cf.max_contracts(state) - cf.open_contracts(cur))
    secured = min(int(free // per), room) if (per and free is not None) else 0
    working = ((state.get("metadata") or {}).get("csp_entry_orders") or {}).values()
    busy = room == 0 or any(w.get("ticker") == fund for w in working)
    prev = (state.get("metadata") or {}).get(KEY)
    rec, push = cash_ready_step(prev, fund=fund, secured=secured, busy=busy, today=today)
    if rec != prev:
        log.mutate_state(lambda st: st.setdefault("metadata", {}).__setitem__(KEY, rec))
    if not push:
        return None
    msg = f"Your cash now secures {secured} {fund} put{'s' if secured > 1 else ''}"
    try:
        import alerts
        import notifier
        notifier.dispatch([{"type": "INDEX_CASH_READY", "severity": "MEDIUM", "ticker": fund,
                            "message": msg,
                            "action": (f"${free:,.0f} is free above the call reserve and your puts' set-aside "
                                       f"(${per:,.0f} a contract). Open the Seed bed to sell it."),
                            "action_url": "/?tab=Freedom"}], alerts.get_settings(state))
    except Exception as e:  # noqa: BLE001 — the stored record still shows it
        log.logger.warning("cash-ready push failed: %s", e)
    return {**rec, "message": msg, "free": free}


# ---------------------------------------------------------------------------
# Expiry-day plan
# ---------------------------------------------------------------------------
def _in_window(today: date, exp: date) -> bool:
    return 0 <= (exp - today).days <= 1          # Thursday + Friday for a weekly


def expiry_plan(*, camps: list[dict], prices: dict[str, float | None], blocks_owned: dict[str, int],
                today: date) -> list[dict]:
    """One plan per flywheel put in its last two days. PURE, advisory."""
    import csp_flywheel as cf
    out = []
    for c, p in ((c, p) for c in camps for p in cf.open_legs(c)):
        try:
            exp = date.fromisoformat(str(p.get("expiration"))[:10])
        except ValueError:
            continue
        if not _in_window(today, exp):
            continue
        t, k, n = c["ticker"], float(p["strike"]), int(p.get("contracts") or 0)
        spot = prices.get(t)
        cushion = round((spot - k) / k * 100, 2) if spot else None
        if cushion is None:
            likely = "unknown"
        elif cushion < 0:
            likely = "assigned"
        elif cushion <= CLOSE_PCT:
            likely = "close"
        else:
            likely = "expires"
        net = round(float(c.get("net_premium") or 0), 2)
        basis = round(k - net / (LOT * n), 2) if n else None
        owned = int(blocks_owned.get(t) or 0)
        if_assigned = {"shares": n * LOT, "blocks_after": owned + n, "cash_used": round(k * LOT * n, 2),
                       "basis": basis, "monday": f"Sell {n} first call{'s' if n > 1 else ''} on the new "
                                                 f"{t} block{'s' if n > 1 else ''} (strike at or above ${basis:,.2f})"
                       if basis is not None else None}
        if_expires = {"cash_freed": round(k * LOT * n, 2), "premium_kept": net,
                      "monday": f"Sell next week's {t} put (the Seed bed suggests it)"}
        when = "today" if exp == today else "tomorrow" if (exp - today).days == 1 else exp.isoformat()
        head = {"assigned": f"{t} {k:g} put: likely ASSIGNED {when}",
                "close": f"{t} {k:g} put: too close to call {when}",
                "expires": f"{t} {k:g} put: likely EXPIRES {when}",
                "unknown": f"{t} {k:g} put expires {when}"}[likely]
        lines = []
        if spot:
            lines.append(f"{t} ${spot:,.2f} vs strike ${k:,.2f} "
                         f"({'+' if cushion >= 0 else ''}{cushion:.1f}%)")
        if likely in ("assigned", "close", "unknown"):
            lines.append(f"If assigned: +{n * LOT} shares → {owned + n} {t} block{'s' if owned + n != 1 else ''}, "
                         f"basis ${basis:,.2f}; Monday: {_lc(if_assigned['monday'].split(' (')[0])}.")
        if likely in ("expires", "close", "unknown"):
            lines.append(f"If it expires: keep ${net:,.0f}, ${if_expires['cash_freed']:,.0f} freed; "
                         f"Monday: sell next week's put.")
        out.append({"ticker": t, "strike": k, "expiration": exp.isoformat(), "contracts": n,
                    "spot": spot, "cushion_pct": cushion, "likely": likely, "title": head, "lines": lines,
                    "if_assigned": if_assigned, "if_expires": if_expires})
    return out


def _lc(x: str) -> str:
    return x[:1].lower() + x[1:] if x else x


def expiry_cards(plans: list[dict]) -> list[dict]:
    return [{"id": f"expiry-{p['ticker']}-{p['expiration']}-{p['strike']:g}", "kind": "expiry",
             "urgent": p["likely"] in ("assigned", "close"), "title": p["title"],
             "body": " · ".join(p["lines"]), "lines": p["lines"],
             "cta": {"type": "scene", "scene": "farm", "label": "Open the Farm"}} for p in plans]
