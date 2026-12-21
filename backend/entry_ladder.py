"""entry_ladder — the cost-basis entry planner for a fund (ZERO authority).

Given the cash you have for a position, it tracks the fund's adjusted cost (held
shares + open puts), recommends the NEXT put (the app's own v2 pick), and projects
the remaining steps as a ladder where each step must lower the adjusted cost. Read
only: it never places an order and nothing here feeds a verdict.

The step plan depends on the market light (the worse of the market's and the
fund's own, ``csp_flywheel.put_light``):

  green   fewer, larger steps — up to 2, the blocks split between them, spaced
          ¼ ATR apart (waiting costs more than a dip saves)
  yellow  up to 3 one-block steps, ½ ATR apart
  red     up to 3 one-block steps, 1 ATR apart (a step in a falling market)

A reserve of the budget (default 20%) is never planned. PURE core: ``build_plan``;
``plan`` is the live wrapper.
"""
from __future__ import annotations

import math
from datetime import date

import config

LOT = config.SHARES_PER_LOT
DEFAULT_RESERVE_PCT = 20.0

# PROPOSED_DEFAULT — display/advice only, deliberately not config switches.
LIGHT_PLAN = {
    "green": {"max_steps": 2, "spacing_atr": 0.25, "split": True,
              "text": "Green: fewer, larger steps — the blocks split into two, a quarter-ATR apart."},
    "yellow": {"max_steps": 3, "spacing_atr": 0.5, "split": False,
               "text": "Yellow: up to three one-block steps, half an ATR apart."},
    "red": {"max_steps": 3, "spacing_atr": 1.0, "split": False,
            "text": "Red: up to three one-block steps, a full ATR apart — let the price come to you."},
}


def _tick(price: float) -> float:
    return 0.5 if price >= 25 else 0.25 if price >= 10 else 0.05


def _round_down(x: float, tick: float) -> float:
    return round(math.floor(x / tick + 1e-9) * tick, 2)


def step_sizes(light: str | None, blocks: int) -> list[int]:
    """Contracts per step for ``blocks`` affordable blocks. PURE."""
    cfg = LIGHT_PLAN.get(light or "", LIGHT_PLAN["yellow"])
    if blocks <= 0:
        return []
    if cfg["split"]:
        if blocks == 1:
            return [1]
        first = math.ceil(blocks / 2)
        return [first, blocks - first]
    return [1] * min(cfg["max_steps"], blocks)


def blend(shares: float, cost: float | None, add_shares: float, add_cost: float) -> float:
    """Weighted-average cost after adding ``add_shares`` at ``add_cost``. PURE."""
    if not shares or cost is None:
        return round(add_cost, 4)
    return round((shares * cost + add_shares * add_cost) / (shares + add_shares), 4)


def cost_position(held_shares: int, held_cost: float | None, open_puts: list[dict]) -> tuple[int, float | None]:
    """(shares, adjusted cost) counting each open put as the shares it would deliver at
    strike − premium. PURE."""
    shares, cost = int(held_shares or 0), held_cost
    for p in open_puts:
        n = int(p.get("contracts") or 0) * LOT
        if n:
            cost = blend(shares, cost, n, float(p["strike"]) - float(p.get("premium_per_share") or 0))
            shares += n
    return shares, cost


def build_plan(*, ticker: str, light: str | None, spot: float, atr: float | None,
               held_shares: int, held_cost: float | None, open_puts: list[dict],
               budget: float, reserve_pct: float, next_put: dict | None,
               committed: float = 0.0, entry_day: bool | None = None) -> dict:
    """The plan. ``open_puts``: [{strike, premium_per_share, contracts}] already
    working on the fund. ``committed`` is the collateral those puts already hold
    (taken off the deployable budget). ``next_put`` is the live pick
    ({strike, premium_per_share, effective_cost, expiration}) or None. PURE."""
    cfg = LIGHT_PLAN.get(light or "", LIGHT_PLAN["yellow"])
    # Where the cost stands: held shares, and the open puts as shares-to-come.
    shares, cost = cost_position(held_shares, held_cost, open_puts)
    current = {"held_shares": int(held_shares or 0), "held_cost": held_cost,
               "open_put_contracts": sum(int(p.get("contracts") or 0) for p in open_puts),
               "cost_if_puts_assigned": cost if shares else None, "shares_if_puts_assigned": shares}
    reserve = max(0.0, min(float(reserve_pct), 90.0)) / 100.0
    deployable = round(max(0.0, float(budget) * (1 - reserve) - float(committed or 0)), 2)
    out = {"authority": "none", "ticker": ticker, "light": light, "light_plan": cfg["text"],
           "budget": round(float(budget), 2), "reserve_pct": round(reserve * 100, 1),
           "reserve": round(float(budget) * reserve, 2), "committed": round(float(committed or 0), 2),
           "deployable": deployable, "current": current, "entry_day": entry_day, "steps": []}
    if not next_put:
        out.update(action="none", why="No put on the chain fits right now — nothing to recommend.")
        return out
    strike1 = float(next_put["strike"])
    prem = float(next_put.get("premium_per_share") or 0)
    e1 = float(next_put.get("effective_cost") if next_put.get("effective_cost") is not None else strike1 - prem)
    per = strike1 * LOT
    blocks = int(deployable // per) if per else 0
    sizes = step_sizes(light, blocks)
    lowers = None if cost is None else (e1 < cost - 1e-9)
    out["next"] = {"strike": strike1, "expiration": next_put.get("expiration"), "premium_per_share": round(prem, 2),
                   "effective_entry": round(e1, 2), "contracts": sizes[0] if sizes else 0,
                   "cost_now": cost, "lowers_cost": lowers,
                   "cost_after": blend(shares, cost, (sizes[0] if sizes else 0) * LOT, e1)}
    if not sizes:
        out.update(action="wait", why=(f"Deployable ${deployable:,.0f} (after the {reserve * 100:.0f}% reserve"
                                       f"{' and the puts already working' if committed else ''}) doesn't secure "
                                       f"one ${per:,.0f} contract."))
        return out
    if lowers is False:
        out.update(action="wait", why=(f"Next put would enter at ${e1:.2f}, not below your adjusted cost "
                                       f"${cost:.2f} — it wouldn't pull the average down. Wait for a lower strike."))
    else:
        out.update(action="go", why=(f"Sell {sizes[0]} × {strike1:g} put for ${prem:.2f} — you'd enter at ${e1:.2f}"
                                     + (f", below your adjusted cost ${cost:.2f}." if cost is not None else ".")))
    # The ladder: step 1 is the live pick; later steps are projections that assume the
    # price keeps stepping down by the light's spacing and the premium stays the same.
    run_shares, run_cost, collateral = shares, cost, 0.0
    # Rebuild from the open-put cost so step 1 blends onto it.
    spacing = (atr or 0.0) * cfg["spacing_atr"]
    target = e1
    step_spot = float(spot)
    for i, n in enumerate(sizes):
        if i == 0:
            strike, entry = strike1, e1
        else:
            step_spot = step_spot - (atr or 0.0) * cfg["spacing_atr"]
            target = target - spacing
            strike = _round_down(target + prem, _tick(target + prem))
            entry = round(strike - prem, 2)
            if cost is not None and entry >= (run_cost if run_cost is not None else entry + 1):
                break                                     # would not lower the average
        collateral += strike * LOT * n
        run_cost = blend(run_shares, run_cost, n * LOT, entry)
        run_shares += n * LOT
        out["steps"].append({"step": i + 1, "contracts": n, "strike": strike, "premium_per_share": round(prem, 2),
                             "effective_entry": round(entry, 2), "collateral": round(strike * LOT * n, 2),
                             "adjusted_cost_after": run_cost, "projected": i > 0,
                             "spot_assumed": round(step_spot, 2)})
    planned = sum(s["contracts"] for s in out["steps"])
    all_at_once = blend(shares, cost, planned * LOT, e1)
    out["summary"] = {
        "steps": len(out["steps"]), "contracts": planned, "collateral": round(collateral, 2),
        "cash_left": round(max(0.0, float(budget) - float(committed or 0) - collateral), 2),
        "adjusted_cost_final": run_cost, "break_even": run_cost,
        "call_floor": run_cost,
        "all_at_once_cost": all_at_once,
        "saved_vs_all_at_once_per_share": round(all_at_once - run_cost, 2) if run_cost is not None else None,
        "note": ("Step 1 is today's live put; later steps are projections — they assume the price keeps "
                 "stepping down and the same premium. Your first calls should sit at or above the final adjusted cost."),
    }
    return out


def plan(state: dict, ticker: str, budget: float | None = None, reserve_pct: float | None = None,
         today: date | None = None, fetch_chain=None) -> dict:
    """The live plan for one deck fund. Read-only. ``budget`` is the cash for the
    position; without it, the book's free cash (already net of the puts' set-aside)."""
    import csp_flywheel as cf
    import fund_deck
    import index_roll_rules
    import logging_handler as log
    import swap_opportunities
    t = (ticker or "").upper()
    today = today or date.today()
    tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    if t not in tickers:
        raise ValueError(f"{t} is not on your Fund Deck")
    camps = cf.campaigns(log.derived_executions(state), tickers)
    current = next((c for c in camps if c["ticker"] == t and c["status"] == "open"), None)
    legs = cf.open_legs(current or {})
    open_puts = []
    for p in legs:
        n = int(p.get("contracts") or 0)
        open_puts.append({"strike": float(p["strike"]), "contracts": n,
                          "premium_per_share": (float(p["premium"]) / (n * LOT)) if n else 0.0})
    committed_here = sum(p["strike"] * LOT * p["contracts"] for p in open_puts)
    cash = cf.cash_for(state, camps)
    if budget is None:
        budget = float(cash.get("spendable") or 0.0) + committed_here    # free + what's already tied up here
    ab = index_roll_rules._adjusted_basis(state, t)
    lots = [l for l in swap_opportunities.tax_lots(state).get(t, []) if l.get("price") is not None]
    held = sum(int(l["qty"]) for l in lots)
    market = fund_deck.current_regime()
    spot, chain = (fetch_chain or cf._fetch_chain)(t)
    ver = cf.rules_version(state)
    reentry = cf.is_reentry(camps, t, today)
    spend = float(cash.get("spendable") or 0.0)
    put, bp, err = cf.build_put(t, spot, chain, "weekly", market, today, max(spend, float(spot or 0) * LOT),
                                current, version=ver, reentry=reentry,
                                set_aside=committed_here, committed=0.0, first=not legs)
    light = ((put or {}).get("put_light") or {}).get("used") or (put or {}).get("entry_light") or market
    atr = (bp or {}).get("atr")
    entry_day = cf.entry_window_v2(today, reentry)["open"] if ver == "v2" else None
    rp = DEFAULT_RESERVE_PCT if reserve_pct is None else float(reserve_pct)
    out = build_plan(ticker=t, light=light, spot=float(spot or 0), atr=atr, held_shares=held,
                     held_cost=ab["adjusted"], open_puts=open_puts, budget=float(budget), reserve_pct=rp,
                     next_put=put, committed=committed_here, entry_day=entry_day)
    out["rules_version"] = ver
    out["market_light"] = market
    out["spot"] = round(float(spot), 2) if spot else None
    out["atr"] = atr
    out["put_error"] = err
    if entry_day is False and out.get("action") == "go":
        out["action"] = "wait_day"
        out["why"] = "Not an entry day under the v2 rules (Thursday/Friday, or a re-entry) — this is a preview. " + out["why"]
    return out
