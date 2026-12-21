"""One-tap calls from the Farm — turn the index roll rules' advice (model-priced)
into a CONCRETE order on the live chain, for the operator to confirm.

Advisory only: this module never places anything. The Farm shows the resolved
ticket; on the operator's confirm the frontend sends ``payload`` through the
ordinary order path (``executor.execute`` → ``roll_short`` / ``sell_short``,
mode live), which re-prices both legs off fresh quotes at send time, applies
every existing gate, and BOOKS THE FILL ITSELF (``order_status`` — the placing
screen's poll, or the scheduler's ``settle_pending_orders`` sweep when nobody is
watching). So a one-tap call is logged automatically when it fills, exactly like
a call placed from the roll ticket.

* ROLL — a due call (``advise_leg`` action "roll"): buy back the open call at
  its mid, sell the advice's choice snapped to the chain: the listed expiration
  nearest the choice's days-to-expiry (always later than the old one), and the
  listed strike nearest the choice's strike (ties go up). Every contract of the
  leg rolls together. Credit or (reserve-paid) debit, as the advice budgeted.
* FIRST — blocks without a call (``first_call``): sell the light's strike,
  snapped UP to a listed strike (it is floored at the adjusted basis), on the
  suggested expiration (or the next listed one), one contract per block the
  coverage rule wants covered.
Anything else (hold, pause, escalate, resting) returns why, and no payload.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT


def _mid(c: dict | None) -> float | None:
    if not c:
        return None
    b, a = c.get("bid"), c.get("ask")
    if b is not None and a is not None and a > 0:
        return round((float(b) + float(a)) / 2, 2)
    m = c.get("mark")
    return round(float(m), 2) if m is not None else None


def _quote(c: dict) -> dict:
    return {"strike": float(c["strike"]), "expiration": str(c["expiration"])[:10], "dte": c.get("dte"),
            "bid": c.get("bid"), "ask": c.get("ask"), "mid": _mid(c), "symbol": c.get("symbol")}


def split(spot, strike, premium, basis=None) -> dict | None:
    """A call's premium split, per share. PURE.

    * intrinsic — how far in the money (spot − strike): price you're paid now for
      shares you'd hand over at the strike; it's protection, not income;
    * extrinsic — the time value: what you actually EARN if the call runs to expiry
      (worthless or called away);
    * protects_to — the whole premium is the cushion: the price the fund can fall
      to before you're worse off than not writing the call (spot − premium);
    * if_called — strike + premium − your cost: the per-share result if the shares
      are called away (only with a cost basis)."""
    if spot is None or strike is None or premium is None:
        return None
    spot, strike, premium = float(spot), float(strike), float(premium)
    intrinsic = max(spot - strike, 0.0)
    extrinsic = max(premium - intrinsic, 0.0)
    out = {"intrinsic": round(intrinsic, 2), "extrinsic": round(extrinsic, 2), "premium": round(premium, 2),
           "protects_to": round(spot - premium, 2),
           "protection_pct": round(premium / spot * 100.0, 2) if spot else None,
           "extrinsic_pct": round(extrinsic / spot * 100.0, 2) if spot else None}
    if basis:
        out["if_called"] = round(strike + premium - float(basis), 2)
    return out


def _exp(v) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def resolve_roll(leg: dict, chain: list[dict], today: date) -> dict:
    """A due call's roll on the live chain. PURE."""
    t = leg["ticker"]
    if leg.get("action") != "roll" or not leg.get("choice"):
        why = {"hold": "Not due yet — it keeps growing.",
               "pause": "The rules say let this call go (the next premium is below the floor).",
               "escalate": "No roll fits the budget — your call; use the full ticket.",
               "let_go": ("Red and about break-even if called: the rules let this call be assigned "
                          "instead of rolling — the cash then feeds the next non-red fund. "
                          "Use the full ticket if you'd rather keep the shares.")}.get(
                   leg.get("action"), "No roll suggested.")
        return {"ok": False, "kind": "roll", "ticker": t, "why": why, "flags": leg.get("flags") or []}
    old_exp = str(leg["expiration"])[:10]
    old = next((c for c in chain if str(c.get("expiration"))[:10] == old_exp
                and abs(float(c.get("strike") or 0) - float(leg["strike"])) < 1e-6), None)
    if old is None or _mid(old) is None:
        return {"ok": False, "kind": "roll", "ticker": t, "why": "The open call isn't quoted right now."}
    choice = leg["choice"]
    want = today.toordinal() + int(choice.get("dte") or 7)
    later = sorted({str(c["expiration"])[:10] for c in chain
                    if _exp(c.get("expiration")) and str(c["expiration"])[:10] > old_exp})
    if not later:
        return {"ok": False, "kind": "roll", "ticker": t, "why": "No later expiration is listed."}
    exp = min(later, key=lambda e: (abs(_exp(e).toordinal() - want), e))
    rows = [c for c in chain if str(c.get("expiration"))[:10] == exp and _mid(c) is not None]
    if not rows:
        return {"ok": False, "kind": "roll", "ticker": t, "why": f"Nothing quoted for {exp}."}
    k = float(choice["strike"])
    new = min(rows, key=lambda c: (abs(float(c["strike"]) - k), -float(c["strike"])))
    n = int(leg.get("contracts") or 1)
    frm, to = _quote(old), _quote(new)
    to["dte"] = (_exp(exp) - today).days
    net = round(to["mid"] - frm["mid"], 2)
    spot = leg.get("spot")
    to["split"] = split(spot, to["strike"], to["mid"], leg.get("cost_basis"))
    frm["split"] = split(spot, frm["strike"], frm["mid"])
    return {
        "ok": True, "kind": "roll", "ticker": t, "contracts": n, "from": frm, "to": to,
        "net_per_share": net, "net_total": round(net * LOT * n, 2),
        "direction": "credit" if net >= 0 else "debit",
        "advice": {"strike": k, "dte": choice.get("dte"), "branch": leg.get("branch")},
        "why": leg.get("due_reasons") or [], "flags": leg.get("flags") or [],
        "payload": {"action": "roll_short", "ticker": t, "contracts": n,
                    "from_strike": frm["strike"], "from_expiration": frm["expiration"],
                    "close_price_per_share": frm["mid"],
                    "to_strike": to["strike"], "to_expiration": to["expiration"], "to_dte": to["dte"],
                    "premium_per_share": to["mid"], "stock_price": leg.get("spot"),
                    "roll_reason": "extrinsic-captured" if any("captured" in r for r in leg.get("due_reasons") or [])
                    else "scheduled", "source": "farm_one_tap"},
    }


def _below_cost_flag(fc: dict, pick: dict, spot: float | None) -> list[str]:
    """Red writes in the money even under cost: say what that protects and what
    being called away would lock in, at the live mid."""
    basis = fc.get("adjusted_basis")
    if not fc.get("floor_waived") or not basis or float(pick["strike"]) >= float(basis):
        return []
    net = float(pick["strike"]) + float(pick["mid"])
    out = (f"Red light: in the money below your ${float(basis):.2f} cost for protection. "
           f"The ${float(pick['mid']):.2f} premium cushions a drop")
    if spot:
        out += f" to about ${float(spot) - float(pick['mid']):.2f}"
    gap = net - float(basis)
    out += (f"; if called away you'd sell for about ${net:.2f}/share — "
            + (f"${-gap:.2f} below your cost." if gap < 0 else f"${gap:.2f} over your cost."))
    return [out]


def resolve_first(fc: dict, coverage: dict | None, chain: list[dict], ticker: str, spot: float | None,
                  today: date) -> dict:
    """First call(s) for blocks without one, on the live chain. PURE."""
    cov = coverage or {}
    n = min(int(fc.get("uncovered_blocks") or 0),
            max(0, int(cov.get("suggested_calls", fc.get("suggested_calls", 0)) or 0)
                - int(cov.get("calls_open") or 0)))
    if n <= 0:
        return {"ok": False, "kind": "first", "ticker": ticker,
                "why": "The coverage rule leaves these blocks free to run (strong uptrend)."}
    target_exp = str(fc["expiration"])[:10]
    exps = sorted({str(c["expiration"])[:10] for c in chain if str(c.get("expiration"))[:10] >= target_exp})
    if not exps:
        return {"ok": False, "kind": "first", "ticker": ticker, "why": f"Nothing listed on or after {target_exp}."}
    exp = exps[0]
    k = float(fc["strike"])
    rows = sorted((c for c in chain if str(c.get("expiration"))[:10] == exp and _mid(c) is not None
                   and float(c["strike"]) >= k - 1e-6), key=lambda c: float(c["strike"]))
    if not rows:
        return {"ok": False, "kind": "first", "ticker": ticker, "why": f"No quoted strike at or above {k:g}."}
    pick = _quote(rows[0])
    pick["dte"] = (_exp(exp) - today).days
    pick["split"] = split(spot, pick["strike"], pick["mid"], fc.get("adjusted_basis"))
    return {
        "ok": True, "kind": "first", "ticker": ticker, "contracts": n, "to": pick,
        "net_per_share": pick["mid"], "net_total": round(pick["mid"] * LOT * n, 2), "direction": "credit",
        "advice": {"strike": k, "expiration": target_exp, "floor_binds": fc.get("floor_binds"),
                   "adjusted_basis": fc.get("adjusted_basis"), "floor_waived": fc.get("floor_waived")},
        "why": [f"{n} block{'s' if n > 1 else ''} without a call"],
        "flags": ((["Ex-dividend inside this call's life — it could be called away early."]
                   if fc.get("ex_dividend_risk") else []) + _below_cost_flag(fc, pick, spot)),
        "payload": {"action": "sell_short", "ticker": ticker, "contracts": n, "strike": pick["strike"],
                    "expiration": exp, "dte": pick["dte"], "premium_per_share": pick["mid"],
                    "stock_price": spot, "source": "farm_one_tap"},
    }


def _chain(ticker: str) -> tuple[float | None, list[dict]]:
    import option_chain
    import schwab_api
    return schwab_api.parse_call_chain(option_chain._fetch_chain(ticker, refresh=True))


def ticket(ticker: str, kind: str, strike: float | None = None, expiration: str | None = None,
           state: dict | None = None, advice: dict | None = None, chain_fn=None,
           today: date | None = None) -> dict:
    """The concrete one-tap order for a Farm plot (read-only)."""
    import executor
    import index_roll_rules
    t = str(ticker).upper()
    state = state if state is not None else log.load_state()
    today = today or datetime.now(timezone.utc).date()
    advice = advice if advice is not None else index_roll_rules.live(state)
    spot, chain = (chain_fn or _chain)(t)
    if kind == "roll":
        legs = [l for l in advice.get("legs", []) if l["ticker"] == t]
        if strike is not None:
            legs = [l for l in legs if abs(float(l["strike"]) - float(strike)) < 1e-6
                    and (expiration is None or str(l.get("expiration"))[:10] == str(expiration)[:10])]
        leg = next((l for l in legs if l.get("action") == "roll"), legs[0] if legs else None)
        if leg is None:
            raise ValueError(f"no open {t} call to roll")
        out = resolve_roll(leg, chain, today)
    elif kind == "first":
        fc = (advice.get("first_calls") or {}).get(t)
        if not fc:
            raise ValueError(f"every {t} block already has a call")
        cov = next((c for c in advice.get("coverage", []) if c["ticker"] == t), None)
        out = resolve_first(fc, cov, chain, t, spot, today)
    else:
        raise ValueError("kind must be roll or first")
    out["live"] = executor.live_transmit()
    out["spot"] = spot
    return out
