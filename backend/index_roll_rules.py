"""Index roll rules (index-accumulation Phase 1, Step 5) — ADVISORY, SHADOW FIRST.

For every open call on an index fund this computes what the index rulebook WOULD
do, side by side with whatever the existing engine does. It places nothing and is
read by no decision path; graduating any of it is a reviewed code change. Every
bind (strike floor, rally escalation) is appended to a log for review.

Rules (Travis's decisions, 2026-11-29/30):

* STRIKE DEPTH from the market light — GREEN writes OTM (spot + 0.5 ATR), YELLOW
  slightly ITM (spot - 0.5 ATR), RED deeper ITM (spot - 1.0 ATR)
  (``config.INDEX_STRIKE_DEPTH_ATR``). Moves inside the 0.25 ATR deadband are
  ignored.
* STRIKE FLOOR — a roll-DOWN never goes below the fund's cost basis (+ an ATR
  offset, default 0). When it binds the call rolls out in time at the floor, or is
  paused if that doesn't pay the premium floor. Every bind is logged.
* ROLL BUDGET (accepted 2026-11-30) — the most a roll may cost:
      min( this block's share of the reserve,
           4 weeks of this block's conservative premium,
           25% of the reserve per week, less what this week already spent )
* RALLY LADDER — the highest strike up to the light's target whose net cost fits
  the budget, out to 6 weeks; a credit always fits. (a) credit roll, (b) reserve-
  paid debit, (c) nothing fits -> escalate to Travis (logged), with the cheapest
  roll that avoids assignment noted as the fallback.
* EX-DIVIDEND GUARD — within 3 trading days of an ex-date, a call whose remaining
  time value is below the dividend is flagged for a roll (early-assignment risk).
* COVERAGE (accepted, shadow) — skip writing when the premium is below 0.10% of
  the block's value per week; in a strong GREEN uptrend, a fund with 2+ blocks
  keeps calls on only half of them (changes only at roll time).

Premiums are MODEL estimates (Black-Scholes at trailing realized vol, the same
engine as the Fund Deck), not live quotes — this is a shadow comparison.
"""
from __future__ import annotations

import json
import math
import os
import threading
from datetime import date, datetime, timedelta, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT
DEADBAND_ATR = config.ROLL_TARGET_DEADBAND_ATR_MULT          # 0.25 (existing)
FLOOR_ATR_OFFSET = 0.0                 # PROPOSED_DEFAULT (spec): floor = basis + offset x ATR
BUDGET_PAYBACK_WEEKS = 4               # accepted 2026-11-30
BUDGET_WEEKLY_PCT = 25.0               # accepted 2026-11-30: % of the reserve per week
MAX_ROLL_OUT_WEEKS = 6                 # accepted 2026-11-30
PREMIUM_FLOOR_WK_PCT = 0.10            # accepted 2026-11-30: % of block value per week
STRONG_TREND_COVERAGE_PCT = 50.0       # accepted 2026-11-30 (shadow)
EX_DIV_WINDOW_TRADING_DAYS = 3         # spec: roll it (due)
EX_DIV_WATCH_TRADING_DAYS = 7          # Travis 2026-12-03: an earlier heads-up (not due yet)
_lock = threading.Lock()


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _round_strike(x: float) -> float:
    return round(x * 2) / 2


def trading_days_until(d: date, today: date) -> int:
    n, cur = 0, today
    while cur < d:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            n += 1
    return n


# ---------------------------------------------------------------------------
# Pure pieces
# ---------------------------------------------------------------------------
def light_target(spot: float, atr: float, light: str | None) -> float:
    mult = config.INDEX_STRIKE_DEPTH_ATR.get(light or "", config.INDEX_STRIKE_DEPTH_ATR["yellow"])
    return _round_strike(spot + mult * atr)


def floor_waived(light: str | None) -> bool:
    """RED writes in the money for protection, even below cost
    (``config.INDEX_RED_ITM_BELOW_COST``)."""
    return light == "red" and bool(getattr(config, "INDEX_RED_ITM_BELOW_COST", False))


def breakeven_floor(*, floor: float | None, target: float, light: str | None, spot: float,
                    basis: float | None, dte: int, sigma: float, q: float = 0.0) -> float | None:
    """YELLOW: the lowest strike between the light's target and the cost floor whose
    strike + (model) premium still covers the cost — so being called is break-even
    or better (``config.INDEX_YELLOW_BREAKEVEN_FLOOR``). Other lights, or nothing
    qualifies: the plain floor. PURE."""
    if (light != "yellow" or floor is None or not basis or target >= floor
            or not getattr(config, "INDEX_YELLOW_BREAKEVEN_FLOOR", False)):
        return floor
    s = _round_strike(target)
    while s < floor - 1e-9:
        if s + call_value(spot, s, max(1, int(dte)), sigma, q) >= float(basis) - 1e-9:
            return s
        s = round(s + 0.5, 2)
    return floor


def call_strike(*, spot: float, atr: float, sigma: float, q: float, light: str | None,
                basis: float | None, dte: int) -> dict:
    """The index rules' strike for a NEW call (first call, or what the option chain
    screen suggests): the light's target, floored at the cost — red waives the
    floor, yellow may use the break-even floor. PURE."""
    target = light_target(spot, atr, light)
    floor = strike_floor(basis, atr)
    waived = floor_waived(light) and floor is not None
    eff = None if waived else breakeven_floor(floor=floor, target=target, light=light, spot=spot,
                                              basis=basis, dte=dte, sigma=sigma, q=q)
    strike = max(target, eff) if eff is not None else target
    return {"strike": strike, "light_target": target, "floor": floor, "floor_waived": waived,
            "breakeven_floor": eff if (eff is not None and floor is not None and eff < floor) else None,
            "floor_binds": eff is not None and eff > target}


LIGHT_RULE_TEXT = {"green": "price + ½ ATR (out of the money)",
                   "yellow": "price − ½ ATR (slightly in the money)",
                   "red": "price − 1 ATR (in the money, for protection)"}


def screen_call_strike(state: dict, ticker: str, spot: float, atr: float, market_light: str | None,
                       df=None, dte: int = 7) -> dict:
    """The index rules' call strike for the option chain screen, so it never
    disagrees with the Farm: the worse of the market light and the fund's own,
    the light's target, the cost floor (red waived, yellow break-even)."""
    import indicators
    light = market_light
    try:
        import csp_flywheel
        light = csp_flywheel.put_light(market_light, csp_flywheel.fund_light_for(ticker, df))["used"] or market_light
    except Exception:  # noqa: BLE001 — the market light alone
        pass
    sigma = ((indicators.hist_vol(df) or 0) / 100.0) if df is not None else 0.0
    basis = _adjusted_basis(state, ticker)["adjusted"]
    pick = call_strike(spot=spot, atr=atr, sigma=sigma or 0.2, q=0.0, light=light, basis=basis, dte=dte)
    lt = light if light in LIGHT_RULE_TEXT else "yellow"
    label = f"Index rules · {lt}: {LIGHT_RULE_TEXT[lt]}"
    if pick["floor_waived"] and basis and pick["strike"] < basis:
        label += f" — below your ${basis:.2f} cost (red)"
    elif pick["breakeven_floor"] is not None:
        label += f" — strike + premium covers your ${basis:.2f} cost"
    elif pick["floor_binds"]:
        label += f" — raised to your ${basis:.2f} cost"
    return {**pick, "light": lt, "basis": basis, "label": label,
            "atr_mult": config.INDEX_STRIKE_DEPTH_ATR.get(lt)}


def strike_floor(cost_basis: float | None, atr: float) -> float | None:
    if not cost_basis:
        return None
    return math.ceil((cost_basis + FLOOR_ATR_OFFSET * atr) * 2) / 2


def call_value(spot: float, strike: float, dte: int, sigma: float, q: float = 0.0) -> float:
    import indicators
    if dte <= 0:
        return max(spot - strike, 0.0)
    return indicators._bs_call_price(spot, strike, dte / 365.0, config.RISK_FREE_RATE, sigma, q)


def budget(*, reserve: float, block_share: float, weekly_premium_block: float | None,
           spent_this_week: float, contracts: int) -> dict:
    """The roll budget for one leg (all its contracts)."""
    share = max(0.0, reserve) * block_share
    payback = (weekly_premium_block or 0.0) * BUDGET_PAYBACK_WEEKS * contracts
    weekly = max(0.0, max(0.0, reserve) * BUDGET_WEEKLY_PCT / 100.0 - spent_this_week)
    amt = max(0.0, min(share, payback, weekly))
    binding = min((("reserve_share", share), ("payback", payback), ("weekly_cap", weekly)),
                  key=lambda x: x[1])[0]
    return {"amount": round(amt, 2), "reserve_share": round(share, 2),
            "payback_limit": round(payback, 2), "weekly_remaining": round(weekly, 2),
            "binding": binding}


def best_roll(*, spot: float, sigma: float, q: float, current_strike: float, buyback: float,
              contracts: int, target: float, floor: float | None, budget_amt: float,
              cadence_days: int, ex_guard: tuple[int, float] | None = None) -> dict:
    """Search strikes between the current strike and the light's target (never
    below the floor) and expirations of 1..MAX_ROLL_OUT_WEEKS cycles. Returns the
    choice by the ladder and every candidate considered."""
    lo, hi = sorted((current_strike, target))
    if floor is not None:
        # The floor cuts off strikes below cost basis on the way DOWN only; it
        # never lifts the search above the call's current strike.
        lo = max(lo, min(floor, current_strike))
        hi = max(hi, lo)
    strikes = []
    k = _round_strike(lo)
    while k <= hi + 1e-9:
        strikes.append(k)
        k = _round_strike(k + 0.5)
    if not strikes:
        strikes = [_round_strike(max(current_strike, floor or current_strike))]
    step = max(7, cadence_days)
    dtes = [d for d in range(step, MAX_ROLL_OUT_WEEKS * 7 + 1, step)] or [7]
    cands = []
    for k in strikes:
        for dte in dtes:
            prem = call_value(spot, k, dte, sigma, q)
            intrinsic = max(spot - k, 0.0)
            net = (prem - buyback) * LOT * contracts
            clears = None
            if ex_guard:
                # The new call must still be worth more than the dividend on the eve.
                eve_off, div = ex_guard
                left = call_value(spot, k, max(dte - eve_off, 0), sigma, q) - intrinsic
                clears = left >= div
            cands.append({"strike": k, "dte": dte, "premium_ps": round(prem, 3), "clears_exdiv": clears,
                          "extrinsic_ps": round(max(prem - intrinsic, 0.0), 3),
                          "net": round(net, 2),
                          "extrinsic_per_week": round(max(prem - intrinsic, 0.0) * LOT * contracts
                                                      * 7 / dte, 2)})
    fits = [c for c in cands if c["net"] >= -budget_amt - 1e-9]
    if ex_guard and any(c["clears_exdiv"] for c in fits):
        fits = [c for c in fits if c["clears_exdiv"]]
    want_up = target > current_strike
    if fits:
        key = ((lambda c: (c["strike"], c["net"] >= 0, c["extrinsic_per_week"])) if want_up
               else (lambda c: (-abs(c["strike"] - target), c["extrinsic_per_week"])))
        choice = max(fits, key=key)
        branch = "a_credit" if choice["net"] >= 0 else "b_reserve_debit"
    else:
        choice, branch = None, "c_escalate"
    fallback = min(cands, key=lambda c: (-c["net"], -c["strike"])) if cands else None
    return {"choice": choice, "branch": branch, "fallback": fallback,
            "candidates": len(cands)}


# ---------------------------------------------------------------------------
# Ex-dividend early assignment on CALLS (Travis, 2026-12-03, flywheel #1)
# ---------------------------------------------------------------------------
def ex_eve(ex: date) -> date:
    """The last weekday before the ex-date — the day an in-the-money call's holder
    exercises to own the shares (and the dividend) on the ex-date."""
    d = ex - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def extrinsic_at(*, spot: float, strike: float, sigma: float, q: float, days_left: int,
                 now_days_left: int, now_extrinsic: float | None = None) -> float:
    """Time value the call is expected to have with ``days_left`` to go, same spot.
    With a live time value, the model's decay ratio scales it (keeps the market's
    level); otherwise the model's own figure. PURE."""
    intrinsic = max(spot - strike, 0.0)
    later = max(call_value(spot, strike, max(days_left, 0), sigma, q) - intrinsic, 0.0)
    if now_extrinsic is None:
        return later
    now = max(call_value(spot, strike, max(now_days_left, 0), sigma, q) - intrinsic, 0.0)
    return now_extrinsic * (later / now) if now > 1e-9 else min(now_extrinsic, later)


def exdiv_risk(*, spot: float, strike: float, expiration: date | None, sigma: float, q: float,
               dividend: dict | None, today: date, extrinsic_now: float | None = None) -> dict | None:
    """Early-assignment risk of an in-the-money CALL from an upcoming dividend. PURE.

    A call holder exercises on the EVE of the ex-date when the time value they'd
    give up is less than the dividend they'd collect. So the test is the time value
    expected on the eve (decayed from today's) against the dividend. Levels by
    trading days to the ex-date: ≤ EX_DIV_WINDOW → "high" (roll it now);
    ≤ EX_DIV_WATCH → "watch" (plan the roll). None when there is no risk."""
    if not (dividend and dividend.get("ex_date") and dividend.get("amount") and expiration):
        return None
    ex = _day(dividend["ex_date"])
    div = float(dividend["amount"])
    if not ex or not (today < ex <= expiration) or spot <= strike or div <= 0:
        return None
    eve = ex_eve(ex)
    if eve < today:
        return None
    dte = (expiration - today).days
    at_eve = extrinsic_at(spot=spot, strike=strike, sigma=sigma, q=q,
                          days_left=(expiration - eve).days, now_days_left=dte, now_extrinsic=extrinsic_now)
    if at_eve >= div:
        return None
    td = trading_days_until(ex, today)
    level = "high" if td <= EX_DIV_WINDOW_TRADING_DAYS else "watch" if td <= EX_DIV_WATCH_TRADING_DAYS else None
    if level is None:
        return None
    return {"level": level, "ex_date": ex.isoformat(), "eve": eve.isoformat(), "trading_days": td,
            "dividend": round(div, 4), "source": dividend.get("source"),
            "extrinsic_left": round(extrinsic_now, 3) if extrinsic_now is not None else None,
            "extrinsic_at_eve": round(at_eve, 3), "intrinsic": round(spot - strike, 2)}


def dividend_for(ticker: str, today: date | None = None) -> dict:
    """The next dividend for a call's ex-date guard: the provider's when it has a
    future ex-date, else the ex-date estimated from the fund's payout history (ETF
    ex-dates are often missing from providers) with its last payment as the
    amount. Cache-only reads."""
    today = today or _today()
    out = {"ex_date": None, "amount": None, "source": "none"}
    try:
        import dividends
        d = dividends.cached_dividend(ticker) or {}
        if d.get("ex_date") and str(d["ex_date"])[:10] > today.isoformat():
            out = {"ex_date": str(d["ex_date"])[:10], "amount": d.get("amount"), "source": d.get("source")}
    except Exception:  # noqa: BLE001
        pass
    try:
        import csp_flywheel
        import dividend_history
        with dividend_history._lock:
            rec = dividend_history._read().get(ticker.upper()) or {}
        events = dividend_history.split_adjust(rec.get("events") or [], rec.get("splits"))
        past = sorted((e for e in events if e.get("ex_date") and e.get("amount")),
                      key=lambda e: str(e["ex_date"]))
        if not out["ex_date"]:
            ex = csp_flywheel.estimate_next_ex_date([e["ex_date"] for e in past], today)
            if ex:
                out = {"ex_date": ex, "amount": None, "source": "estimated"}
        if out["ex_date"] and not out.get("amount") and past:
            out["amount"] = float(past[-1]["amount"])
    except Exception:  # noqa: BLE001
        pass
    return out


def strong_uptrend(df, atr: float | None, light: str | None) -> bool:
    """GREEN, close above a rising 20-day average, and up at least 2 ATR% in 4 weeks."""
    if light != "green" or df is None or len(df) < 41 or not atr:
        return False
    c = df["Close"].astype(float)
    ma = c.rolling(20).mean()
    last = float(c.iloc[-1])
    gain_pct = (last / float(c.iloc[-21]) - 1) * 100
    atr_pct = atr / last * 100
    return bool(last > ma.iloc[-1] and ma.iloc[-1] > ma.iloc[-6] and gain_pct >= 2 * atr_pct)


# ---------------------------------------------------------------------------
# One leg
# ---------------------------------------------------------------------------
def advise_leg(leg: dict, *, ticker: str, spot: float, atr: float, sigma: float, q: float,
               light: str | None, cost_basis: float | None, mark: float | None,
               entry_extrinsic: float | None, dividend: dict | None, cadence: str,
               weekly_premium_block: float | None, reserve: float, block_share: float,
               spent_this_week: float, today: date, earlier_calls_ps: float = 0.0) -> dict:
    """The index rulebook's advice for one open call. PURE.

    ``earlier_calls_ps`` is what the block's EARLIER calls netted per share (sold −
    bought back) since the shares arrived; with this call's premium it gives the
    result if the shares are called (``if_called``)."""
    k = float(leg["strike"])
    contracts = int(leg.get("contracts") or 0)
    exp = _day(leg.get("expiration"))
    dte = max(0, (exp - today).days) if exp else None
    intrinsic = max(spot - k, 0.0)
    buyback = mark if mark is not None else call_value(spot, k, dte or 0, sigma, q)
    extrinsic_left = max(buyback - intrinsic, 0.0)
    captured = (1 - extrinsic_left / entry_extrinsic) * 100 if entry_extrinsic else None

    target = light_target(spot, atr, light)
    floor_level = strike_floor(cost_basis, atr)
    waived = floor_waived(light) and floor_level is not None
    floor = None if waived else floor_level
    if floor is not None and light == "yellow":
        floor = breakeven_floor(floor=floor, target=target, light=light, spot=spot, basis=cost_basis,
                                dte=config.FUND_DECK_CADENCE_DAYS.get(cadence, 7), sigma=sigma, q=q)
    flags, binds = [], []
    if waived and target < floor_level:
        flags.append(f"Red light: the strike may go below your (adjusted) cost {floor_level} for protection — "
                     f"if called away you'd sell for about the strike plus the premium.")

    floored_target = target
    if target < k and floor is not None and target < floor:
        # The floor only stops a roll-DOWN going below cost basis; it never turns
        # one into a roll-up. A call already at/below the floor rolls OUT in time at
        # its own strike (or is paused if that doesn't pay).
        floored_target = min(k, max(floor, target))
        binds.append({"kind": "strike_floor", "light_target": target, "floor": floor,
                      "cost_basis": cost_basis})
        flags.append(f"Strike floor: won't roll below your (adjusted) cost basis {floor} — "
                     + (f"target {target} raised to {floored_target}" if floored_target > target and floored_target < k
                        else f"roll out in time at {k} instead of down to {target}"))

    within_deadband = abs(floored_target - k) <= DEADBAND_ATR * atr
    due_reasons = []
    if captured is not None and captured >= config.ROLL_EXTRINSIC_CAPTURED_PCT:
        due_reasons.append(f"{captured:.0f}% of the time value captured")
    if dte is not None and dte <= config.EXPIRY_WARN_DTE:
        due_reasons.append(f"{dte} day(s) to expiry")

    exdiv = exdiv_watch = None
    risk = exdiv_risk(spot=spot, strike=k, expiration=exp, sigma=sigma, q=q, dividend=dividend,
                      today=today, extrinsic_now=extrinsic_left)
    ex_guard = None
    if risk and risk["level"] == "high":
        exdiv = risk
        ex_guard = ((_day(risk["eve"]) - today).days, risk["dividend"])
        due_reasons.append("ex-dividend assignment risk")
        flags.append(f"Ex-dividend {risk['ex_date']}: about ${risk['extrinsic_at_eve']:.2f} of time value "
                     f"left on the eve vs a ${risk['dividend']:.2f} dividend — roll before "
                     f"{risk['eve']} or the shares may be called away")
    elif risk:
        exdiv_watch = risk
        flags.append(f"Heads-up: ex-dividend {risk['ex_date']} in {risk['trading_days']} trading days — "
                     f"about ${risk['extrinsic_at_eve']:.2f} of time value expected on the eve vs a "
                     f"${risk['dividend']:.2f} dividend. Plan to roll before {risk['eve']}.")

    b = budget(reserve=reserve, block_share=block_share, weekly_premium_block=weekly_premium_block,
               spent_this_week=spent_this_week, contracts=contracts)
    cadence_days = config.FUND_DECK_CADENCE_DAYS.get(cadence, 7)
    plan = best_roll(spot=spot, sigma=sigma, q=q, current_strike=k, buyback=buyback,
                     contracts=contracts, target=floored_target if not within_deadband else k,
                     floor=floor, budget_amt=b["amount"], cadence_days=cadence_days, ex_guard=ex_guard)

    block_value = spot * LOT * contracts
    premium_floor = PREMIUM_FLOOR_WK_PCT / 100.0 * block_value
    action = "hold"
    choice = plan["choice"]
    if exdiv and choice is not None and choice.get("clears_exdiv") is False:
        flags.append("No roll within the budget gets past the dividend — even rolled, an early "
                     "assignment stays possible. Your call: roll anyway, or accept it.")
    # If called away: strike + every call premium the block earned − the cost.
    prem_ps = leg.get("premium_per_share")
    if_called = (round(k + float(prem_ps) + float(earlier_calls_ps or 0) - float(cost_basis), 4)
                 if (prem_ps is not None and cost_basis) else None)
    let_go = (due_reasons and light == "red" and intrinsic > 0 and if_called is not None
              and if_called >= -float(getattr(config, "INDEX_RED_LET_GO_TOLERANCE", 0.10)) - 1e-9)
    if let_go:
        # Red, in the money, about break-even or better if called: don't pay to keep
        # a falling fund — let the shares go; the cash feeds the next non-red fund.
        action = "let_go"
        flags.append(f"Red and in the money: let it be called at {k:g} — about "
                     f"{'+' if if_called >= 0 else '−'}${abs(if_called):.2f}/share vs your cost. "
                     "The cash goes to the next non-red fund.")
    elif due_reasons:
        if choice is None:
            action = "escalate"
            binds.append({"kind": "rally_escalation", "target": floored_target,
                          "budget": b["amount"], "fallback": plan["fallback"]})
            flags.append("No roll fits the budget — your call. Fallback: the cheapest roll that "
                         "avoids assignment, if the reserve can pay it.")
        elif choice["extrinsic_per_week"] < premium_floor:
            action = "pause"
            flags.append(f"Premium ${choice['extrinsic_per_week']:.0f}/wk is below the "
                         f"{PREMIUM_FLOOR_WK_PCT}%/wk floor (${premium_floor:.0f}) — let this call go, "
                         "don't write another")
        else:
            action = "roll"
    return {
        "ticker": ticker, "strike": k, "contracts": contracts, "cost_basis": cost_basis,
        "expiration": exp.isoformat() if exp else None, "dte": dte,
        "spot": round(spot, 2), "light": light, "atr": round(atr, 3),
        "extrinsic_left_ps": round(extrinsic_left, 3),
        "intrinsic_ps": round(intrinsic, 3),
        "captured_pct": round(captured, 1) if captured is not None else None,
        "light_target": target, "floor": floor_level, "floor_waived": waived, "target": floored_target,
        "within_deadband": within_deadband,
        "due": bool(due_reasons), "due_reasons": due_reasons,
        "action": action, "branch": plan["branch"] if (due_reasons and action != "let_go") else None,
        "choice": choice if (due_reasons and action != "let_go") else None,
        "if_called": round(if_called, 2) if if_called is not None else None,
        "fallback": plan["fallback"] if action == "escalate" else None,
        "budget": b, "ex_dividend": exdiv, "ex_dividend_watch": exdiv_watch, "flags": flags, "binds": binds,
        "premium_floor_week": round(premium_floor, 2),
    }


# ---------------------------------------------------------------------------
# The book
# ---------------------------------------------------------------------------
def _cost_basis(state: dict, ticker: str) -> float | None:
    """Weighted-average cost of the fund's open purchase lots (the log, not the
    mirror). Per-block assignment of lots to calls can refine this later."""
    import swap_opportunities
    lots = [l for l in swap_opportunities.tax_lots(state).get(ticker, []) if l.get("price") is not None]
    n = sum(l["qty"] for l in lots)
    return round(sum(l["qty"] * l["price"] for l in lots) / n, 4) if n else None


def _adjusted_basis(state: dict, ticker: str) -> dict:
    """The fund's cost basis for the strike floor: the log's weighted-average lot
    cost, less the net premium of the put campaigns that bought blocks by
    assignment (the CSP flywheel, 2026-12-02) — strike − premiums, spread over the
    shares held. Without flywheel assignments it is the plain basis."""
    basis = _cost_basis(state, ticker)
    if basis is None:
        return {"basis": None, "adjusted": None, "put_credit": 0.0}
    try:
        import csp_flywheel
        import fund_deck
        tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        pc = csp_flywheel.put_credit(log.derived_executions(state), ticker, tickers)
    except Exception:  # noqa: BLE001 — no credit known: the plain basis
        pc = {"credit": 0.0}
    held = sum(int(l["qty"]) for l in __import__("swap_opportunities").tax_lots(state).get(ticker, [])) or 0
    credit = float(pc.get("credit") or 0)
    adjusted = round(basis - credit / held, 4) if (held and credit > 0) else basis
    return {"basis": basis, "adjusted": max(adjusted, 0.0), "put_credit": round(credit, 2)}


def _earlier_call_credit_ps(state: dict, ticker: str, open_legs: list[dict]) -> float:
    """What the fund's CLOSED calls netted per share held (premium sold − paid to
    buy back) since its oldest open lot arrived. Open legs' premium is excluded
    (each is counted on its own leg). Best-effort: 0 when unknown."""
    try:
        import swap_opportunities
        lots = swap_opportunities.tax_lots(state).get(ticker, [])
        held = sum(int(l["qty"]) for l in lots)
        if not held:
            return 0.0
        since = min(str(l.get("date") or "") for l in lots)
        sold = paid = 0.0
        for e in log.derived_executions(state):
            if str(e.get("ticker") or "").upper() != ticker or str(e.get("date") or "")[:10] < since:
                continue
            if e.get("action") == "sell_short":
                sold += float(e.get("premium_total") or 0)
            elif e.get("action") == "close_short" and e.get("close_price_per_share") is not None:
                paid += float(e["close_price_per_share"]) * int(e.get("contracts") or 0) * LOT
        still_open = sum(float(l.get("entry_premium_total") or 0) for l in open_legs)
        return round((sold - paid - still_open) / held, 4)
    except Exception:  # noqa: BLE001 — advisory input
        return 0.0


def first_call(*, spot: float, atr: float, sigma: float, q: float, light: str | None,
               adjusted_basis: float | None, cadence: str, today: date,
               dividend: dict | None = None) -> dict:
    """The first covered call for a block with none (e.g. fresh from a put
    assignment): the light's strike (green OTM / yellow, red ITM), never below the
    ADJUSTED basis — so a call can't lock in a loss on shares the puts bought at a
    discount — on the next weekly (or monthly) expiration. Model premium. PURE."""
    import market_calendar
    if cadence == "monthly":
        # The next standard monthly (3rd Friday) at least a week out.
        y, mth = today.year, today.month
        while True:
            exp = date(y, mth, 15)
            while exp.weekday() != 4:
                exp += timedelta(days=1)
            if exp > today + timedelta(days=7):
                break
            y, mth = (y + 1, 1) if mth == 12 else (y, mth + 1)
    else:
        exp = market_calendar.entry_weekly_expiration(today)   # Mon–Wed this week, Thu+ next
    dte = max(1, (exp - today).days)
    pick = call_strike(spot=spot, atr=atr, sigma=sigma, q=q, light=light, basis=adjusted_basis, dte=dte)
    target, floor, waived, strike = pick["light_target"], pick["floor"], pick["floor_waived"], pick["strike"]
    prem = call_value(spot, strike, dte, sigma, q)
    extrinsic = max(prem - max(spot - strike, 0.0), 0.0)
    # An in-the-money first call over an ex-date: warn before it's sold (any level).
    risk = None
    if dividend and dividend.get("ex_date") and dividend.get("amount"):
        ex = _day(dividend["ex_date"])
        if ex and today < ex <= exp and spot > strike:
            eve = ex_eve(ex)
            at_eve = extrinsic_at(spot=spot, strike=strike, sigma=sigma, q=q,
                                  days_left=(exp - eve).days, now_days_left=dte)
            if at_eve < float(dividend["amount"]):
                risk = {"ex_date": ex.isoformat(), "eve": eve.isoformat(),
                        "dividend": float(dividend["amount"]), "extrinsic_at_eve": round(at_eve, 3)}
    below = None
    if waived and adjusted_basis and strike < float(adjusted_basis):
        # What the protection costs if the shares are called away (model premium).
        below = {"protects_to": round(spot - prem, 2),
                 "if_called_per_share": round(strike + prem - float(adjusted_basis), 2)}
    return {"strike": strike, "light_target": target, "floor": floor, "adjusted_basis": adjusted_basis,
            "ex_dividend_risk": risk, "floor_waived": waived, "below_cost": below,
            "floor_binds": pick["floor_binds"], "breakeven_floor": pick["breakeven_floor"],
            "expiration": exp.isoformat(), "dte": dte, "cadence": cadence,
            "premium_per_share": round(prem, 2), "extrinsic_per_share": round(extrinsic, 2),
            "intrinsic_per_share": round(max(spot - strike, 0.0), 2),
            "protects_to": round(spot - prem, 2),
            "premium_total": round(prem * LOT, 2), "estimate": True}


def _spent_this_week(state: dict, today: date) -> float:
    import rollup_reserve
    wk = today.isocalendar()[:2]
    return sum(-m["amount"] for m in rollup_reserve.replay(state)["moves"]
               if m["kind"] == "roll_up_paid" and _day(m["date"])
               and _day(m["date"]).isocalendar()[:2] == wk)


def advise(state: dict, *, market: dict, light: str | None, today: date | None = None) -> dict:
    """Advice for every open call on a deck fund. ``market`` maps ticker ->
    {spot, atr, sigma, q, df, mark_by_strike, dividend, cadence, weekly_premium_block}."""
    import executor
    import fund_deck
    import rollup_reserve

    today = today or _today()
    held = fund_deck.owned_shares(state)
    reserve = rollup_reserve.summary(state, today)["balance"]
    spent = _spent_this_week(state, today)
    covered_value = {}
    legs_by_t = {}
    for t in market:
        legs = [l for l in executor.replay_short_calls(t, state) if int(l.get("contracts") or 0) > 0]
        legs_by_t[t] = legs
        c = sum(int(l["contracts"]) for l in legs)
        blocks = min(held.get(t, 0) // LOT, c)
        if market[t].get("spot"):
            covered_value[t] = blocks * LOT * market[t]["spot"]
    total_cov = sum(covered_value.values()) or 0.0

    out, coverage, first_calls = [], [], {}
    market_light = light
    lights = {}
    for t, m in market.items():
        if not m.get("spot") or not m.get("atr") or not m.get("sigma"):
            continue
        # Calls follow the WORSE of the market's light and the fund's own (as puts
        # do): a red fund writes red calls on a green market day.
        light = market_light
        if m.get("fund_light"):
            import csp_flywheel
            light = csp_flywheel.put_light(market_light, m["fund_light"])["used"] or market_light
        lights[t] = light
        ab = _adjusted_basis(state, t)
        basis = ab["adjusted"]
        earlier_calls = _earlier_call_credit_ps(state, t, legs_by_t[t])
        c_total = sum(int(l["contracts"]) for l in legs_by_t[t]) or 1
        for leg in legs_by_t[t]:
            share = (covered_value.get(t, 0.0) / total_cov * int(leg["contracts"]) / c_total
                     if total_cov else 0.0)
            out.append(advise_leg(
                leg, ticker=t, spot=m["spot"], atr=m["atr"], sigma=m["sigma"], q=m.get("q", 0.0),
                light=light, cost_basis=basis,
                mark=(m.get("mark_by_strike") or {}).get(float(leg["strike"])),
                entry_extrinsic=leg.get("entry_extrinsic_per_share"),
                dividend=m.get("dividend"), cadence=m.get("cadence", "weekly"),
                weekly_premium_block=m.get("weekly_premium_block"),
                reserve=reserve, block_share=share, spent_this_week=spent, today=today,
                earlier_calls_ps=earlier_calls))
        blocks = held.get(t, 0) // LOT
        strong = strong_uptrend(m.get("df"), m.get("atr"), light)
        want = (math.floor(blocks * STRONG_TREND_COVERAGE_PCT / 100) if (strong and blocks >= 2)
                else blocks)
        have = sum(int(l["contracts"]) for l in legs_by_t[t])
        if blocks > have:
            first_calls[t] = {**first_call(spot=m["spot"], atr=m["atr"], sigma=m["sigma"], q=m.get("q", 0.0),
                                           light=light, adjusted_basis=basis, cadence=m.get("cadence", "weekly"),
                                           today=today, dividend=m.get("dividend")),
                              "light": light,
                              "cost_basis": ab["basis"], "put_credit": ab["put_credit"],
                              "uncovered_blocks": blocks - have, "suggested_calls": want}
        coverage.append({"ticker": t, "blocks": blocks, "calls_open": have,
                         "strong_uptrend": strong, "suggested_calls": want,
                         "note": ("strong GREEN uptrend: leave half the blocks free to run — "
                                  "don't re-write the extra calls when they come due"
                                  if strong and blocks >= 2 and have > want else None)})
    return {"authority": "none", "shadow": True, "as_of": today.isoformat(), "light": market_light,
            "fund_lights": lights,
            "reserve": reserve, "spent_this_week": round(spent, 2),
            "legs": out, "coverage": coverage, "first_calls": first_calls,
            "rules": {"depth_atr": config.INDEX_STRIKE_DEPTH_ATR, "deadband_atr": DEADBAND_ATR,
                      "floor_atr_offset": FLOOR_ATR_OFFSET, "payback_weeks": BUDGET_PAYBACK_WEEKS,
                      "weekly_budget_pct": BUDGET_WEEKLY_PCT, "max_roll_out_weeks": MAX_ROLL_OUT_WEEKS,
                      "premium_floor_wk_pct": PREMIUM_FLOOR_WK_PCT,
                      "strong_trend_coverage_pct": STRONG_TREND_COVERAGE_PCT,
                      "ex_div_window_trading_days": EX_DIV_WINDOW_TRADING_DAYS}}


def cap_cost(state: dict, tickers=None) -> dict:
    """SHADOW measure of the coverage rule (accepted 2026-11-30). For every closed
    call: upside given away = max(0, stock at close - max(strike, stock at open)) x
    contracts x 100, against the time value it earned (net juice). cap_cost =
    given away - earned: above 0 means the call cost more upside than it paid.
    Grouped by the market light on the day the call was written (regime_history),
    so "would half coverage in GREEN have paid?" can be read off after a few months."""
    try:
        import regime_history
        light_by_day = {r.get("date"): r.get("published_regime") for r in regime_history.series()}
    except Exception:  # noqa: BLE001 — the light is a grouping label only
        light_by_day = {}
    want = {t.upper() for t in tickers} if tickers else None
    opens: dict[tuple, list[dict]] = {}
    out: dict[str, dict] = {}
    for e in sorted(log.derived_executions(state), key=log._history_order_key):
        t = str(e.get("ticker") or "").upper()
        if want is not None and t not in want:
            continue
        key = (t, log._strike_key(e.get("strike")))
        if e.get("action") == "sell_short":
            opens.setdefault(key, []).append(e)
        elif e.get("action") == "close_short" and opens.get(key):
            o = opens[key].pop(0)
            k = float(e.get("strike") or 0)
            s_open, s_close = o.get("stock_price"), e.get("stock_price")
            if s_open is None or s_close is None:
                continue
            c = int(e.get("contracts") or 0)
            given = max(0.0, float(s_close) - max(k, float(s_open))) * c * LOT
            earned = log.close_economics(e)[2]
            light = light_by_day.get(str(o.get("date") or "")[:10]) or "unknown"
            g = out.setdefault(light, {"calls": 0, "given_away": 0.0, "earned": 0.0, "cap_cost": 0.0})
            g["calls"] += 1
            g["given_away"] = round(g["given_away"] + given, 2)
            g["earned"] = round(g["earned"] + earned, 2)
            g["cap_cost"] = round(g["given_away"] - g["earned"], 2)
    return {"authority": "none", "by_light": out}


def binds_path() -> str:
    """The append-only review log of rule binds (outside state.json, like the other
    shadow telemetry stores)."""
    return os.path.join(config.DATA_DIR, "index_roll_binds.jsonl")


def record_binds(advice: dict, path: str | None = None) -> int:
    """Append each bind to the review log, once per (day, ticker, strike, kind).
    Returns how many new lines were written. Best-effort; never raises."""
    path = path or binds_path()
    try:
        with _lock:
            seen = set()
            if os.path.exists(path):
                with open(path) as f:
                    for line in f:
                        try:
                            r = json.loads(line)
                            seen.add((r["date"], r["ticker"], r["strike"], r["kind"]))
                        except (ValueError, KeyError):
                            continue
            n = 0
            with open(path, "a") as f:
                for leg in advice.get("legs", []):
                    for b in leg.get("binds", []):
                        key = (advice["as_of"], leg["ticker"], leg["strike"], b["kind"])
                        if key in seen:
                            continue
                        seen.add(key)
                        f.write(json.dumps({"date": advice["as_of"], "ticker": leg["ticker"],
                                            "strike": leg["strike"], "light": advice.get("light"),
                                            **b}, default=str) + "\n")
                        n += 1
            return n
    except Exception:  # noqa: BLE001 — telemetry never breaks its caller
        return 0


def read_binds(limit: int = 100, path: str | None = None) -> list[dict]:
    path = path or binds_path()
    if not os.path.exists(path):
        return []
    with open(path) as f:
        rows = [json.loads(l) for l in f if l.strip()]
    return rows[-limit:]


def cadence_for(weeklies: bool | None) -> str:
    """Monthly only when the fund is KNOWN to have no weeklies. Unknown (the
    in-process weeklies cache is cold after a restart) stays weekly: the call
    ticket snaps to the first expiration actually listed on or after the target,
    so a fund without weeklies still lands on its monthly — but one with them is
    never pushed a month out just because the cache hadn't warmed."""
    return "monthly" if weeklies is False else "weekly"


def _fund_light(ticker: str, df):
    try:
        import csp_flywheel
        return csp_flywheel.fund_light_for(ticker, df)
    except Exception:  # noqa: BLE001 — missing = the market light alone
        return None


def live(state: dict | None = None, deck: dict | None = None, metrics: dict | None = None) -> dict:
    """advise() wired to cached bars, quotes, the mirror's marks and the deck."""
    import data_handler
    import dividends
    import fund_deck
    import index_metrics
    import indicators

    state = state if state is not None else log.load_state()
    deck = deck or fund_deck.deck(state, warm=False)
    light = deck.get("regime")
    deeds = {x["ticker"]: x for s in deck["sets"] for x in s["deeds"]}
    metrics = metrics or index_metrics.live(state, deck=deck)
    market = {}
    for t, deed in deeds.items():
        df = data_handler.get_daily(t)
        if df is None or df.empty:
            continue
        q = data_handler.latest_quote(t) or {}
        spot = float(q.get("price") or df["Close"].iloc[-1])
        pos = log.find_position(state, t) or {}
        marks = {}
        for sc in pos.get("short_calls", []) or []:
            v = sc.get("current_bid") if sc.get("current_bid") is not None else sc.get("current_cost")
            if v is not None and sc.get("strike") is not None:
                marks[float(sc["strike"])] = float(v)
        hv = indicators.hist_vol(df)
        yld = dividends.cached_annual_yield_pct(t, state)
        market[t] = {"spot": spot, "atr": indicators.atr(df), "sigma": (hv or 0) / 100.0,
                     "q": (yld or 0) / 100.0, "df": df, "mark_by_strike": marks,
                     "dividend": dividend_for(t), "fund_light": _fund_light(t, df),
                     "cadence": cadence_for(deed.get("weeklies")),
                     "weekly_premium_block": (metrics["funds"].get(t) or {}).get(
                         "conservative_weekly_juice_per_block")}
    advice = advise(state, market=market, light=light)
    record_binds(advice)
    advice["recent_binds"] = read_binds(20)
    advice["cap_cost"] = cap_cost(state, tickers=list(deeds))
    return advice
