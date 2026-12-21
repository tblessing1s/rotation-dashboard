"""CSP flywheel auto-roll — at 80% captured, roll the put to next week (Travis,
2026-12-02: "entering the CSP can be manual, but exiting/rolling should be
automated; if I capture 80% of the premium I want to roll to the next week").

THIS MODULE PLACES REAL ORDERS when, and only when, ALL of these hold:
  * the operator granted it ("Auto-roll CSPs at 80%", default OFF), and the
    master Autopilot switch is on;
  * live trading is on and the session is not demo (executor.live_transmit);
  * the book is in INDEX_ACCUMULATION mode and Schwab is connected;
  * it is a trading day between 9:45 and 15:45 ET (never the first/last 15 min).

The rule (decisions 2026-12-02):
  * captured = (premium collected − the put's ASK now) / premium collected ≥ 80%;
  * ROLL = ONE two-leg order: buy to close + sell next week's put on the put
    ladder for TODAY's light (green slightly ITM / yellow at / red below — the
    same rules as a manual suggestion), its strike driven by TODAY's recommended
    buy price (strike − premium at or under it), every contract of the put together, ALWAYS for a net credit
    (≥ $0.05). Never a debit, never a defensive roll — a put that goes against
    you just runs to expiry (assignment is the goal);
  * the new strike's extra collateral must fit free cash above the call reserve:
    roll to the highest strike that fits inside the light's window, else CLOSE
    ONLY (buy back, lock the profit, notify — re-entry is manual);
  * a credit below $0.05, or a market mid more than 15% from the model's fair
    value (a stale quote), waits for the next cycle;
  * price: start at the target (the mid), step one tick toward the floor every
    2 minutes, at most 3 steps; unfilled → cancel, notify, retry after 15 minutes;
  * every placement, fill and failure is pushed to the operator; fills are booked
    through executor.book_flywheel_profit_take (both legs, mode "live").

Expiry (decision 2): re-entry after a put expires is MANUAL — the expiry-day
alert says so (alerts.check_put_expiry_day, index-mode wording).
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import config
import csp_flywheel as cf
import logging_handler as log

logger = logging.getLogger("cfm.alerts")
ET = ZoneInfo("America/New_York")
GRANT_KEY = "csp_autoroll_enabled"
ORDERS_KEY = "csp_autoroll_orders"
CAPTURE_PCT = 80.0
STEP_SECONDS = 120
MAX_STEPS = 3
RETRY_COOLDOWN_MIN = 15           # after an unfilled roll gives up, wait this long
COOLDOWN_KEY = "csp_autoroll_cooldown"
WINDOW = ((9, 45), (15, 45))
NEXT_WEEK_DAYS = (1, 10)          # next week's expiration after the old one


# ---------------------------------------------------------------------------
# The grant (default OFF; the master Autopilot switch still rules)
# ---------------------------------------------------------------------------
def granted(state: dict | None = None) -> bool:
    state = state if state is not None else log.load_state()
    return bool((state.get("metadata") or {}).get(GRANT_KEY))


def set_granted(on: bool) -> dict:
    log.mutate_state(lambda st: st.setdefault("metadata", {}).__setitem__(GRANT_KEY, bool(on)))
    return status()


def status(state: dict | None = None) -> dict:
    import autopilot
    import executor
    state = state if state is not None else log.load_state()
    blockers = []
    if not granted(state):
        blockers.append("Auto-roll is off")
    if not autopilot.enabled(state):
        blockers.append("Autopilot (master switch) is off")
    if not executor.live_transmit():
        blockers.append("Live trading is off (or this is demo data)")
    return {"granted": granted(state), "autopilot": autopilot.enabled(state),
            "live": executor.live_transmit(), "active": not blockers, "blockers": blockers,
            "capture_pct": CAPTURE_PCT, "orders": list(_orders(state).values())}


def _cooling(state: dict, key: str, now: datetime) -> bool:
    until = ((state.get("metadata") or {}).get(COOLDOWN_KEY) or {}).get(key)
    return bool(until) and datetime.fromisoformat(until) > now


def _set_cooldown(key: str, until: datetime) -> None:
    def fn(st):
        cd = dict((st.setdefault("metadata", {}).get(COOLDOWN_KEY)) or {})
        cd[key] = until.isoformat()
        st["metadata"][COOLDOWN_KEY] = cd
    log.mutate_state(fn)


def _orders(state: dict) -> dict:
    return dict((state.get("metadata") or {}).get(ORDERS_KEY) or {})


def _save_order(key: str, rec: dict | None) -> None:
    def fn(st):
        orders = dict((st.setdefault("metadata", {}).get(ORDERS_KEY)) or {})
        if rec is None:
            orders.pop(key, None)
        else:
            orders[key] = rec
        st["metadata"][ORDERS_KEY] = orders
    log.mutate_state(fn)


# ---------------------------------------------------------------------------
# The decision (pure)
# ---------------------------------------------------------------------------
def captured_pct(premium_per_share: float, ask: float | None) -> float | None:
    if not premium_per_share or ask is None:
        return None
    return round((premium_per_share - ask) / premium_per_share * 100, 1)


def _session(now: datetime):
    """(now in ET as (h, m), today's close (h, m)) — close None when the market is shut."""
    import market_calendar
    now = now.astimezone(ET)
    return (now.hour, now.minute), market_calendar.close_time(now.date())


def in_window(now: datetime) -> bool:
    """The UNATTENDED window (auto-rolls): 9:45 ET to 15 minutes before the close
    (15:45, or 12:45 on a 1:00 PM early-close day)."""
    t, close = _session(now)
    if close is None:
        return False
    (h1, m1), (h2, m2) = WINDOW
    ch, cm = close
    end = min((h2, m2), (ch - 1, cm + 45) if cm < 15 else (ch, cm - 15))
    return (h1, m1) <= t <= end


def in_tap_window(now: datetime) -> bool:
    """The OPERATOR's window (one-tap entry, Roll at Schwab): 9:45 ET up to the
    close itself (4:00, or 1:00 on an early-close day). An order still working
    at the close expires unfilled and is reported."""
    t, close = _session(now)
    if close is None:
        return False
    return WINDOW[0] <= t < close


def tap_window_text(now: datetime) -> str:
    """'Orders go 9:45–4:00 ET on trading days' (1:00 on an early-close day)."""
    _t, close = _session(now)
    h, m = close or (16, 0)
    early = " (early close today)" if close and close < (16, 0) else ""
    return f"Orders go 9:45–{h - 12 if h > 12 else h}:{m:02d} ET on trading days{early}"


def next_expiration(contracts: list[dict], old_exp: str, monthly: bool) -> str | None:
    old = date.fromisoformat(str(old_exp)[:10])
    exps = sorted({c.get("expiration") for c in contracts if c.get("expiration")})
    out = []
    for e in exps:
        try:
            d = date.fromisoformat(str(e)[:10])
        except ValueError:
            continue
        gap = (d - old).days
        if monthly:
            if 14 <= gap <= 45 and d == cf._third_friday(d.year, d.month):
                out.append(e)
        elif NEXT_WEEK_DAYS[0] <= gap <= NEXT_WEEK_DAYS[1]:
            out.append(e)
    return out[0] if out else None


def plan(put: dict, contracts: list[dict], spot: float, light: str | None, spendable: float | None,
         ticker: str, today: date, monthly: bool = False, target: float | None = None) -> dict:
    """What to do with one open flywheel put right now. PURE.
    Returns {action: hold|roll|close|wait, why, ...}."""
    old = next((c for c in contracts if c.get("expiration") == put["expiration"]
                and abs(float(c.get("strike") or 0) - float(put["strike"])) < 1e-6), None)
    if old is None:
        return {"action": "wait", "why": "The open put isn't in the chain right now."}
    prem_ps = put["premium"] / (100.0 * (put.get("contracts") or 1))
    cap = captured_pct(prem_ps, old.get("ask"))
    if cap is None:
        return {"action": "wait", "why": "No ask quoted on the open put."}
    if cap < CAPTURE_PCT:
        return {"action": "hold", "captured_pct": cap, "why": f"{cap:.0f}% captured — rolls at {CAPTURE_PCT:.0f}%."}
    old_dte = max(1, (date.fromisoformat(put["expiration"][:10]) - today).days)
    # The old leg's quote must be sane against the model, or wait a cycle.
    om = cf._mid(old)
    model_old = cf.model_put_price(spot, old.get("strike"), old_dte, old.get("volatility"))
    exp = next_expiration(contracts, put["expiration"], monthly)
    base = {"captured_pct": cap, "old": {"strike": put["strike"], "expiration": put["expiration"],
                                          "bid": old.get("bid"), "ask": old.get("ask"), "mid": om,
                                          "symbol": old.get("symbol")}}
    new = None
    red_close = light == "red" and bool(getattr(config, "INDEX_SKIP_RED_ENTRIES", False))
    if exp and not red_close:
        n = int(put.get("contracts") or 1)
        # Every contract rolls together: the extra strike must be secured n times.
        extra_cap = (spendable / (100.0 * n)) if spendable is not None else 0.0
        max_strike = float(put["strike"]) + extra_cap
        new = cf.pick_strike(contracts, spot, exp, light, max_strike=max_strike, target=target)
    if new is None:
        tk = cf.tick_size(ticker, old.get("ask") or 0)
        spread = (old.get("ask") or 0) - (old.get("bid") or 0)
        target = cf.round_tick(om, tk, down=False) if om else old.get("ask")
        ceiling = min(old.get("ask") or target, cf.round_tick((om or 0) + spread / 4.0, tk, down=False))
        return {**base, "action": "close", "price": {"target": target, "floor": max(ceiling, target), "tick": tk},
                "red": red_close,
                "why": (f"{cap:.0f}% captured on a RED fund — buying it back to keep the profit instead of "
                        "rolling into a new put (no new entries on red); the cash feeds the next non-red fund.")
                if red_close else ("No next-week put fits your free cash inside today's ladder window — buying "
                        "this one back to lock in the profit. Re-entry is manual.") if exp else
                       "No next-week expiration listed — buying this one back to lock in the profit."}
    price = cf.roll_price(old, new, ticker)
    if not price or not price.get("credit_ok"):
        return {**base, "action": "wait", "why": "The roll wouldn't be a credit of at least $0.05 — waiting."}
    new_dte = max(1, (date.fromisoformat(exp[:10]) - today).days)
    model_new = cf.model_put_price(spot, new.get("strike"), new_dte, new.get("volatility"))
    if model_old and model_new:
        model_net = model_new - model_old
        if model_net > 0 and abs(price["target"] - model_net) / model_net * 100 > cf.MODEL_DEV_MAX_PCT:
            return {**base, "action": "wait",
                    "why": "The quotes are more than 15% from fair value (stale?) — waiting a cycle."}
    return {**base, "action": "roll", "price": price,
            "new": {"strike": float(new["strike"]), "expiration": exp[:10], "symbol": new.get("symbol"),
                    "bid": new.get("bid"), "ask": new.get("ask"), "mid": cf._mid(new),
                    "abs_delta": new.get("abs_delta"), "rung": new.get("rung"),
                    "effective_cost": new.get("effective_cost"), "buy_price": target},
            "why": f"{cap:.0f}% captured — rolling to next week's {float(new['strike']):g} put."}


def step_price(rec: dict) -> float:
    """The next price one tick toward the floor (a roll's credit goes DOWN toward
    its floor; a close's debit goes UP toward its ceiling)."""
    p, tk = rec["price"], rec["price"]["tick"]
    cur = rec["limit"]
    if rec["kind"] == "roll":
        return round(max(p["floor"], cur - tk), 2)
    return round(min(p["floor"], cur + tk), 2)


# ---------------------------------------------------------------------------
# The runner (scheduler tick, per account)
# ---------------------------------------------------------------------------
def _notify(state: dict, title: str, body: str, ticker: str, severity: str = "MEDIUM") -> None:
    try:
        import alerts
        import notifier
        notifier.dispatch([{"type": "INDEX_CSP_AUTOROLL", "severity": severity, "ticker": ticker,
                            "message": title, "action": body, "action_url": "/?tab=Freedom"}],
                          alerts.get_settings(state))
    except Exception as e:  # noqa: BLE001 — a failed push never undoes an order
        logger.warning("csp auto-roll notification failed: %s", e)


def _symbol(ticker: str, leg: dict) -> str:
    import schwab_api
    return leg.get("symbol") or schwab_api.occ_option_symbol(ticker, leg["expiration"], leg["strike"], call=False)


def _place(client, account_hash, rec: dict) -> str | None:
    import schwab_api
    if rec["kind"] == "roll":
        from decimal import Decimal
        order = schwab_api.build_roll_order(int(rec.get("contracts") or 1), rec["old_symbol"], rec["new_symbol"], Decimal(str(rec["limit"])))
    else:
        order = schwab_api.build_single_leg_order("BUY_TO_CLOSE", int(rec.get("contracts") or 1), rec["old_symbol"], rec["limit"])
    resp = client.place_order(account_hash, order) or {}
    return str(resp.get("orderId") or "") or None


def _fill_prices(order: dict, rec: dict) -> tuple[float, float | None]:
    """(debit per share on the old put, premium per share on the new) from the
    broker's execution legs; falls back to the order's net price split at the
    mids recorded at placement."""
    legs = order.get("orderLegCollection") or []
    prices = {}
    for act in order.get("orderActivityCollection") or []:
        for ex in act.get("executionLegs") or []:
            prices[ex.get("legId")] = ex.get("price")
    by_instr = {}
    for i, leg in enumerate(legs):
        px = prices.get(leg.get("legId", i + 1))
        if px is not None:
            by_instr[leg.get("instruction")] = float(px)
    if rec["kind"] == "close":
        return by_instr.get("BUY_TO_CLOSE", float(rec["limit"])), None
    debit = by_instr.get("BUY_TO_CLOSE")
    prem = by_instr.get("SELL_TO_OPEN")
    if debit is None or prem is None:
        filled = float(order.get("price") or rec["limit"])
        debit = float(rec.get("old_mid") or 0.0)
        prem = filled + debit
    return debit, prem


def leg_progress(put: dict, contracts: list[dict], spot: float | None, today: date,
                 ticker: str = "", monthly: bool = False, buy_price: float | None = None,
                 dividend: dict | None = None, earlier: float = 0.0,
                 rolls_left: int | None = None) -> dict:
    """How far one open flywheel put is toward the auto-roll point. PURE.

    Captured is measured exactly as the auto-roll measures it — against the ASK
    (what buying it back would cost now) — plus the mid for reference. Returns the
    put's figures, the quote, captured %/$ and what's left to the CAPTURE_PCT line."""
    n = int(put.get("contracts") or 1)
    prem_total = float(put.get("premium") or 0)
    prem_ps = prem_total / (100.0 * n) if n else 0.0
    exp = str(put.get("expiration") or "")[:10]
    try:
        dte = (date.fromisoformat(exp) - today).days
    except ValueError:
        dte = None
    out = {"ticker": ticker, "strike": float(put.get("strike") or 0), "expiration": exp, "dte": dte,
           "contracts": n, "opened": put.get("opened"), "premium_total": round(prem_total, 2),
           "premium_per_share": round(prem_ps, 4), "target_pct": CAPTURE_PCT,
           "target_dollars": round(prem_total * CAPTURE_PCT / 100.0, 2),
           "spot": round(float(spot), 2) if spot else None}
    if spot:
        out["itm"] = float(spot) < out["strike"]
        out["distance_pct"] = round((float(spot) - out["strike"]) / out["strike"] * 100, 2) if out["strike"] else None
    q = next((c for c in contracts or [] if str(c.get("expiration"))[:10] == exp
              and abs(float(c.get("strike") or 0) - out["strike"]) < 1e-6), None)
    if q is None or q.get("ask") is None:
        return {**out, "status": "no_quote", "captured_pct": None,
                "why": "No live quote on this put right now."}
    ask, bid, mid = float(q["ask"]), q.get("bid"), _mid_of(q)
    cap = captured_pct(prem_ps, ask)
    got = round((prem_ps - ask) * 100 * n, 2)
    out.update({"ask": ask, "bid": bid, "mid": mid, "captured_pct": cap,
                "captured_mid_pct": captured_pct(prem_ps, mid) if mid is not None else None,
                "captured_dollars": got,
                "to_go_dollars": round(max(0.0, out["target_dollars"] - got), 2),
                # The buy-back ask at which it reaches the line.
                "roll_at_ask": round(prem_ps * (1 - CAPTURE_PCT / 100.0), 4)})
    if spot and float(spot) < out["strike"]:
        out["decision"] = roll_or_assign(put, contracts, float(spot), today, ticker, monthly=monthly,
                                         buy_price=buy_price, dividend=dividend, earlier=earlier,
                                         rolls_left=rolls_left)
    if cap is not None and cap >= CAPTURE_PCT:
        out.update(status="ready", why=f"{cap:.0f}% captured — at the {CAPTURE_PCT:.0f}% roll point.")
    elif cap is not None and cap < 0:
        out.update(status="behind", why=f"Worth more than you sold it for right now ({cap:.0f}%).")
    else:
        out.update(status="growing", why=f"{(cap or 0):.0f}% captured — rolls at {CAPTURE_PCT:.0f}% "
                                         f"(when the ask is ${out['roll_at_ask']:.2f} or less).")
    return out


# ---------------------------------------------------------------------------
# Under water: roll it, or let it be assigned? (advisory, zero authority)
# ---------------------------------------------------------------------------
# A roll has to save at least this much per share on what the shares would end
# up costing to be worth another week of waiting with the cash tied up.
ROLL_EDGE_MIN = 0.10
ROLL_EDGE_PCT = 0.3            # ...or this % of the strike, whichever is larger
ROLL_DOWN_FLOOR_PCT = 10.0     # never suggest a strike more than 10% under the fund
ROLL_OUT_MAX_DAYS = 14         # "down and out": at most the week after next — never parks cash for a month
DEEP_LOSS_PCT = 5.0            # the shares would cost this much over today's price -> say so plainly


def roll_or_assign(put: dict, contracts: list[dict], spot: float, today: date, ticker: str = "",
                   monthly: bool = False, buy_price: float | None = None,
                   dividend: dict | None = None, earlier: float = 0.0,
                   rolls_left: int | None = None) -> dict | None:
    """For a put the fund has fallen through (spot below the strike): compare what
    the 100 shares would really cost — strike minus the premium you've collected —
    if you let it be assigned now, vs rolling it to next week at the same strike or
    down to a lower one for a credit. PURE and ADVISORY: it never places anything
    (the auto-roll never rolls a losing put). None when the put isn't in the money.

    * assign:     strike − this put's premium (− a dividend you'd collect by holding
                  the shares through an ex-date before next week's expiration);
    * roll_same:  strike − premium − the roll's net credit (one more week);
    * roll_down:  the lowest next-week strike under yours that still rolls for at
                  least $0.05 credit — new strike − premium − credit; frees cash.
    Recommends the cheapest roll only when it beats assignment by at least
    max(ROLL_EDGE_MIN, ROLL_EDGE_PCT% of the strike) per share; otherwise
    assignment (the shares are the goal).

    ``earlier`` is what the campaign's EARLIER puts netted per share of this put
    (premium − fees − buy-backs; negative after a roll that cost more to close
    than it brought in — ``campaign_earlier``), so every cost here is the whole
    campaign's, not just this put's. ``rolls_left`` 0 (the put already used its
    roll, config.PUT_DEFENSIVE_ROLLS_MAX) leaves assignment as the only choice."""
    k = float(put.get("strike") or 0)
    if not spot or not k or float(spot) >= k:
        return None
    spot = float(spot)
    n = int(put.get("contracts") or 1)
    earlier = float(earlier or 0.0)
    prem_ps = float(put.get("premium") or 0) / (100.0 * n) + earlier
    exp = str(put.get("expiration") or "")[:10]
    no_roll = rolls_left is not None and rolls_left <= 0
    old = next((c for c in contracts or [] if str(c.get("expiration"))[:10] == exp
                and abs(float(c.get("strike") or 0) - k) < 1e-6), None)
    nxt = next_expiration(contracts or [], exp, monthly) if exp else None

    div_note = None
    div_ps = 0.0
    if dividend and dividend.get("ex_date") and dividend.get("amount") and nxt:
        try:
            ex = date.fromisoformat(str(dividend["ex_date"])[:10])
            if date.fromisoformat(exp) < ex <= date.fromisoformat(nxt[:10]):
                div_ps = float(dividend["amount"])
                div_note = (f"Taking the shares now also collects the ${div_ps:.2f} dividend "
                            f"(ex-date {ex.isoformat()}); rolling misses it.")
        except ValueError:
            pass

    assign_cost = round(k - prem_ps - div_ps, 4)
    choices = [{"kind": "assign", "strike": k, "expiration": exp, "credit": None,
                "cost_per_share": assign_cost,
                "vs_market": round(assign_cost - spot, 4),
                "label": f"Let it be assigned at {k:g}"}]
    rolls = []
    if old is not None and nxt and not no_roll:
        for c in contracts:
            if str(c.get("expiration"))[:10] != nxt[:10]:
                continue
            k2 = float(c.get("strike") or 0)
            if k2 > k or k2 < spot * (1 - ROLL_DOWN_FLOOR_PCT / 100.0):
                continue
            pr = cf.roll_price(old, c, ticker)
            if not pr or not pr.get("credit_ok"):
                continue
            cost = round(k2 - prem_ps - pr["target"], 4)
            rolls.append({"kind": "roll_same" if abs(k2 - k) < 1e-6 else "roll_down",
                          "strike": k2, "expiration": nxt[:10], "credit": pr["target"],
                          "floor": pr["floor"], "natural": pr.get("natural"), "tick": pr.get("tick"),
                          "cost_per_share": cost, "vs_market": round(cost - spot, 4),
                          "frees_cash": round((k - k2) * 100 * n, 2),
                          "label": (f"Roll to next week's {k2:g}" if abs(k2 - k) < 1e-6
                                    else f"Roll down to next week's {k2:g}")})
    # Down AND out: later expirations hold more time value, so they can reach a
    # lower strike for a credit. Keep the one that gets the shares cheapest.
    out_rolls = []
    if old is not None and exp and not no_roll:
        exp_d = date.fromisoformat(exp)
        later = sorted({str(c.get("expiration"))[:10] for c in contracts or [] if c.get("expiration")})
        for e in later:
            try:
                gap = (date.fromisoformat(e) - exp_d).days
            except ValueError:
                continue
            if gap <= 0 or gap > ROLL_OUT_MAX_DAYS or (nxt and e == nxt[:10]):
                continue
            weeks = max(1, round(gap / 7))
            for c in contracts:
                if str(c.get("expiration"))[:10] != e:
                    continue
                k2 = float(c.get("strike") or 0)
                if k2 >= k or k2 < spot * (1 - ROLL_DOWN_FLOOR_PCT / 100.0):
                    continue
                pr = cf.roll_price(old, c, ticker)
                if not pr or not pr.get("credit_ok"):
                    continue
                cost = round(k2 - prem_ps - pr["target"], 4)
                out_rolls.append({"kind": "roll_out", "strike": k2, "expiration": e, "weeks": weeks,
                                  "credit": pr["target"], "floor": pr["floor"], "natural": pr.get("natural"),
                                  "tick": pr.get("tick"),
                                  "cost_per_share": cost, "vs_market": round(cost - spot, 4),
                                  "frees_cash": round((k - k2) * 100 * n, 2),
                                  "label": f"Roll down and out to {k2:g} ({e}, {weeks} wk)"})
    same = next((r for r in rolls if r["kind"] == "roll_same"), None)
    down = min((r for r in rolls if r["kind"] == "roll_down"), key=lambda r: r["cost_per_share"], default=None)
    for r in (same, down):
        if r:
            r["weeks"] = 1
    far = min(out_rolls, key=lambda r: (r["cost_per_share"], r["weeks"]), default=None)
    if far and down and far["cost_per_share"] >= down["cost_per_share"]:
        far = None                       # waiting longer has to buy a lower price
    choices += [r for r in (same, down, far) if r]
    rolls = rolls + out_rolls

    # A roll must save the edge for EVERY week it adds; among those that do, the
    # one that gets the shares cheapest wins.
    edge = max(ROLL_EDGE_MIN, k * ROLL_EDGE_PCT / 100.0)
    worth = [r for r in (same, down, far) if r
             and assign_cost - r["cost_per_share"] >= edge * r["weeks"]]
    best_roll = min((r for r in (same, down, far) if r), key=lambda r: r["cost_per_share"], default=None)
    pick_roll = min(worth, key=lambda r: (r["cost_per_share"], r["weeks"]), default=None)
    if pick_roll:
        best_roll = pick_roll
        wk = pick_roll["weeks"]
        pick = pick_roll
        why = (f"{pick_roll['label']} for a ${pick_roll['credit']:.2f} credit: if it's assigned then, "
               f"the shares cost ${pick_roll['cost_per_share']:.2f} — "
               f"${assign_cost - pick_roll['cost_per_share']:.2f}/share less than taking them now "
               f"(${assign_cost:.2f}), for {wk} more week{'s' if wk != 1 else ''} with the cash tied up.")
    else:
        pick = choices[0]
        if no_roll:
            why = (f"This put already used its roll (one per put), so let it be assigned: 100 shares at {k:g}, "
                   f"${assign_cost:.2f} after all the premium in this campaign.")
        elif not rolls:
            why = (f"No roll to next week pays a credit, so let it be assigned: 100 shares at {k:g}, "
                   f"${assign_cost:.2f} after the premium.")
        else:
            why = (f"Let it be assigned: the shares cost ${assign_cost:.2f} after the premium, and the best "
                   f"roll only gets that to ${best_roll['cost_per_share']:.2f} — not worth the extra wait "
                   f"(a roll needs to save ${edge:.2f}/share for each week it adds).")
    if buy_price:
        bp = float(buy_price)
        why += (f" Today's recommended buy price is ${bp:.2f}"
                + (" — taking the shares is within it." if assign_cost <= bp + 1e-9 else
                   f" — assignment is ${assign_cost - bp:.2f} above it."))
    for c in choices:
        c["best"] = c is pick

    # The honest part: once the fund has fallen, the drop is already a loss on
    # paper whichever way you go. A roll trims it with premium; it can't undo it.
    over = round(assign_cost - spot, 4)
    loss = None
    if over > 0:
        pct = over / spot * 100.0
        loss = {"per_share": round(over, 2), "total": round(over * 100 * n, 2), "pct": round(pct, 1),
                "deep": pct >= DEEP_LOSS_PCT}
        if loss["deep"]:
            loss["note"] = (
                f"The fund is {pct:.0f}% below what these shares would cost you — about "
                f"${loss['total']:,.0f} down on paper either way. Rolling doesn't erase that; it only "
                f"adds premium (and time). The price you'd own them at is what the drop has already made it. "
                f"Your other way out: buy this put back (take the loss now) and sell a new put at today's "
                f"recommended price — the same money, a fresh start. If you take the shares, the "
                f"covered calls stay at or above your cost, so they pay you while you wait for a recovery "
                f"(broad index funds have recovered from drops before, but not on a schedule).")
    earlier_note = None
    if abs(earlier) >= 0.005:
        earlier_note = (f"Costs include your earlier puts on this fund since the campaign began: "
                        + (f"+${earlier:.2f}/share of premium they kept." if earlier > 0 else
                           f"−${-earlier:.2f}/share they cost (buying back for more than they were sold for)."))
    return {"recommend": pick["kind"], "why": why, "choices": choices, "dividend_note": div_note,
            "loss": loss, "earlier_per_share": round(earlier, 4), "earlier_note": earlier_note,
            "roll_used": no_roll,
            "edge_per_share": round(edge, 2), "spot": spot, "next_expiration": nxt[:10] if nxt else None,
            "note": ("Auto-roll never rolls a losing put. A roll here goes only on your tap (\"Roll at "
                     "Schwab\"): buy to close this put and sell the new one in ONE order for a net credit — "
                     "never a debit, one roll per put. The numbers move with the fund.")}


def _mid_of(c: dict) -> float | None:
    return cf._mid(c)


CUSHION_THIN_PCT = 1.0          # a cushion under this % of the price reads "thin"


def cushion(put: dict, spot: float | None, today: date, earlier: float = 0.0,
            dividend: dict | None = None) -> dict | None:
    """Which zone an open put is in and how far the fund's price sits above what
    the shares would cost if assigned (strike − this put's premium − the
    campaign's earlier puts, ``campaign_earlier``). PURE, display only.

    * above   — the fund is over the strike: on track to expire;
    * between — under the strike but over the cost: assignment buys below market;
    * under   — under the cost: the shares would cost more than they're worth.
    A dividend whose ex-date falls after today and on/before the expiration drops
    the price by about its amount before expiry, so ``after_dividend`` shows the
    cushion net of it (the zone uses that price)."""
    if not spot:
        return None
    k = float(put.get("strike") or 0)
    n = int(put.get("contracts") or 1)
    if not k or not n:
        return None
    spot = float(spot)
    cost = round(k - float(put.get("premium") or 0) / (100.0 * n) - float(earlier or 0), 4)
    div = None
    exp = str(put.get("expiration") or "")[:10]
    if dividend and dividend.get("ex_date") and dividend.get("amount") and exp:
        ex = str(dividend["ex_date"])[:10]
        if today.isoformat() < ex <= exp:
            div = {"ex_date": ex, "amount": round(float(dividend["amount"]), 4),
                   "estimated": dividend.get("source") == "estimated"}
    eff = spot - (div["amount"] if div else 0.0)
    per = round(spot - cost, 4)
    after = round(eff - cost, 4) if div else None
    use = after if div else per
    zone = "above" if eff >= k else ("between" if use >= 0 else "under")
    pct = round(use / spot * 100.0, 2)
    label = {"above": "Above the strike — on track to expire",
             "between": "Assignment would buy below market",
             "under": "Under your cost — the shares would cost more than they're worth"}[zone]
    return {"zone": zone, "label": label, "cost": round(cost, 2), "strike": k, "spot": round(spot, 2),
            "per_share": round(per, 2), "after_dividend": round(after, 2) if after is not None else None,
            "pct": pct, "total": round(use * 100 * n, 2), "dividend": div,
            "thin": zone != "under" and pct < CUSHION_THIN_PCT}


def campaign_earlier(camp: dict | None, open_contracts: int | None = None) -> float:
    """Per share of the open puts: what the campaign's EARLIER puts netted —
    premium − fees − buy-back debits of closed/expired legs, less the open legs'
    fees (their premium is counted on the put itself). PURE. With one open put
    this makes strike − its premium − earlier == the campaign's basis_if_assigned."""
    if not camp:
        return 0.0
    legs = camp.get("puts") or []
    shut = [p for p in legs if p.get("outcome") != "open"]
    live = [p for p in legs if p.get("outcome") == "open"]
    n = open_contracts if open_contracts is not None else sum(int(p.get("contracts") or 0) for p in live)
    if not n:
        return 0.0
    net = (sum(float(p.get("premium") or 0) - float(p.get("commission") or 0) - float(p.get("debit") or 0)
               for p in shut) - sum(float(p.get("commission") or 0) for p in live))
    return round(net / (100.0 * n), 4)


def _levels(ticker: str, spot, put: dict, cost: float | None = None) -> dict | None:
    """50/200-day averages vs today's price and this put's cost if assigned."""
    try:
        import data_handler
        if cost is None:
            n = int(put.get("contracts") or 1)
            cost = float(put["strike"]) - float(put.get("premium") or 0) / (100.0 * n)
        return cf.ma_levels(data_handler.get_daily(ticker), spot, cost=cost)
    except Exception:  # noqa: BLE001 — display only
        return None


def _dividend(ticker: str) -> dict | None:
    try:
        import index_roll_rules
        return index_roll_rules.dividend_for(ticker)
    except Exception:  # noqa: BLE001 — display only
        return None


def _decision_inputs(ticker: str, spot: float) -> dict:
    """Cadence, today's recommended buy price and the next dividend for the
    roll-or-assign comparison. Each is best-effort (missing = left out)."""
    out = {}
    try:
        import weeklies
        out["monthly"] = weeklies.cached(ticker)[1] is False   # unknown (cold cache) stays weekly
    except Exception:  # noqa: BLE001
        pass
    try:
        import data_handler
        import fund_deck
        df = data_handler.get_daily(ticker)
        light = cf.put_light(fund_deck.current_regime(), cf.fund_light_for(ticker, df))["used"]
        bp = cf.buy_price(df, spot, light)
        out["buy_price"] = (bp or {}).get("price")
    except Exception:  # noqa: BLE001
        pass
    try:
        import index_roll_rules
        out["dividend"] = index_roll_rules.dividend_for(ticker)
    except Exception:  # noqa: BLE001
        pass
    return out


def group_legs(pairs: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    """Open puts on the same fund, strike and expiration as ONE position: contracts
    and premium summed (so the premium per share is the contract-weighted
    average), opened = the earliest fill, and ``lots`` lists each fill. PURE."""
    groups: dict[tuple, dict] = {}
    order: list[tuple] = []
    for t, put in pairs:
        key = (t, round(float(put.get("strike") or 0), 4), str(put.get("expiration") or "")[:10])
        n = int(put.get("contracts") or 1)
        prem = float(put.get("premium") or 0)
        lot = {"contracts": n, "premium_total": round(prem, 2),
               "premium_per_share": round(prem / (100.0 * n), 4) if n else 0.0, "opened": put.get("opened")}
        if key not in groups:
            groups[key] = {**put, "contracts": n, "premium": prem, "lots": [lot]}
            order.append(key)
            continue
        g = groups[key]
        g["contracts"] += n
        g["premium"] += prem
        g["lots"].append(lot)
        if lot["opened"] and (not g.get("opened") or str(lot["opened"]) < str(g["opened"])):
            g["opened"] = lot["opened"]
    return [(k[0], groups[k]) for k in order]


def progress(state: dict | None = None, now: datetime | None = None, fetch=None) -> dict:
    """Every open flywheel put with its live progress toward the roll point, for
    the Seed bed. Read-only: quotes come from the cached chains."""
    import fund_deck
    now = now or datetime.now(ET)
    state = state if state is not None else log.load_state()
    fetch = fetch or cf._fetch_chain
    tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    execs = log.derived_executions(state)
    camps = cf.campaigns(execs, tickers)
    working = _orders(state)
    import config
    import csp_roll
    op_rolls = csp_roll._orders(state)
    open_camp = {c["ticker"]: c for c in camps if c.get("status") == "open"}
    import csp_outcomes
    try:
        pending = csp_outcomes.pending_assignments(state)
    except Exception:  # noqa: BLE001 — display only
        pending = []
    st = status(state)
    chains, puts = {}, []
    legs = group_legs([(c["ticker"], p) for c in camps for p in cf.open_legs(c)])
    for t, put in legs:
        if t not in chains:
            try:
                chains[t] = fetch(t)
            except Exception as e:  # noqa: BLE001 — that fund just shows without a quote
                logger.warning("put progress: %s chain unavailable: %s", t, e)
                chains[t] = (None, [])
        spot, contracts = chains[t]
        camp = open_camp.get(t)
        earlier = campaign_earlier(camp)
        extra = {"earlier": earlier}
        if spot and float(spot) < float(put["strike"]):
            extra.update(_decision_inputs(t, float(spot)))
            used = csp_roll.rolls_used(execs, t, (camp or {}).get("started"))
            extra["rolls_left"] = max(0, config.PUT_DEFENSIVE_ROLLS_MAX - used)
        row = leg_progress(put, contracts, spot, now.date(), t, **extra)
        # One cost on the card: the roll check's when there is one (it nets a dividend you'd collect).
        assign = next((c for c in ((row.get("decision") or {}).get("choices") or [])
                       if c["kind"] == "assign"), None)
        cost = (assign["cost_per_share"] if assign else
                float(put["strike"]) - float(put.get("premium") or 0) / (100.0 * int(put.get("contracts") or 1)) - earlier)
        row["levels"] = _levels(t, spot, put, cost=cost)
        row["earlier_per_share"] = earlier
        exp_s = str(put["expiration"])[:10]
        if exp_s < now.date().isoformat() or (exp_s == now.date().isoformat() and (now.hour, now.minute) >= (16, 0)):
            # Past expiry: nothing to roll — Schwab settles it overnight (assigned or
            # expired). Offer the outcome instead of the roll-or-assign check.
            row.pop("decision", None)
            row["expired"] = True
            row["assignment"] = next((a for a in pending if (a.get("ticker") or "").upper() == t), None)
            itm = bool(spot) and float(spot) < float(put["strike"])
            row.update(status="expired", why=(
                "Expired. Schwab shows it assigned — confirm it below." if row["assignment"] else
                ("Expired in the money, so it's likely assigned. Schwab usually posts that overnight or the next "
                 "morning; it shows here to confirm when it does, or tap below if you already see the shares."
                 if itm else
                 "Expired. It records itself as expired once Schwab's holdings show the put gone.")))
        row["cushion"] = cushion(put, spot, now.date(), earlier, extra.get("dividend") or _dividend(t))
        row["fund_light"] = cf.fund_light_for(t)
        if len(put.get("lots") or []) > 1:
            row["lots"] = sorted(put["lots"], key=lambda x: str(x.get("opened") or ""))
        key = f"{t}|{float(put['strike']):g}|{str(put['expiration'])[:10]}"
        if key in working:
            w = working[key]
            row.update(status="rolling", why=f"Auto-roll order working ({w.get('kind')}) at ${float(w.get('limit') or 0):.2f}.")
        mine = next((r for r in op_rolls.values() if r["ticker"] == t and abs(r["old"]["strike"] - float(put["strike"])) < 1e-6
                     and r["old"]["expiration"] == str(put["expiration"])[:10]), None)
        if mine:
            row["roll_working"] = mine
            row.update(status="rolling", why=(f"Your roll to the {mine['new']['strike']:g} put ({mine['new']['expiration']}) "
                                              f"is working at Schwab for a ${float(mine.get('limit') or 0):.2f} credit."))
        puts.append(row)
    puts.sort(key=lambda r: (str(r["expiration"]), r["ticker"], r["strike"]))
    tot_prem = sum(r["premium_total"] for r in puts)
    tot_got = sum(r.get("captured_dollars") or 0 for r in puts if r.get("captured_pct") is not None)
    return {"puts": puts, "capture_pct": CAPTURE_PCT, "auto_roll": {"granted": st["granted"], "active": st["active"],
            "blockers": st.get("blockers", [])},
            "total_premium": round(tot_prem, 2), "total_captured": round(tot_got, 2),
            "as_of": now.isoformat()}


def run(now: datetime | None = None, client=None) -> list[dict]:
    """One pass for the ACTIVE account. Returns what it did (for logs/tests)."""
    import account_gate
    import executor
    import fund_deck
    import strategy_mode
    now = now or datetime.now(ET)
    state = log.load_state()
    if not (status(state)["active"] and strategy_mode.is_index(state) and in_window(now)):
        return []
    import data_handler
    import accounts
    client = client or data_handler.broker_client()
    account_hash = accounts.broker_hash(client)
    done = []

    # 1. Working orders: fill → book; else walk the price, then give up.
    for key, rec in _orders(state).items():
        try:
            order = client.get_order(account_hash, rec["order_id"]) or {}
        except Exception as e:  # noqa: BLE001
            logger.warning("csp auto-roll: order %s status unavailable: %s", rec.get("order_id"), e)
            continue
        st = str(order.get("status") or "").upper()
        if st == "FILLED":
            debit, prem = _fill_prices(order, rec)
            executor.book_flywheel_profit_take(
                rec["ticker"], rec["old"]["strike"], rec["old"]["expiration"], int(rec.get("contracts") or 1), debit,
                new=rec.get("new") if rec["kind"] == "roll" else None, premium_per_share=prem,
                order_id=rec["order_id"], roll_id=rec["roll_id"])
            log.append_order_journal({"kind": "csp_autoroll_fill", "order_id": rec["order_id"],
                                      "ticker": rec["ticker"], "debit": debit, "premium": prem})
            _save_order(key, None)
            if rec["kind"] == "roll":
                _notify(state, f"{rec['ticker']} put rolled ✅",
                        f"Bought back the {rec['old']['strike']:g} put at ${debit:.2f} and sold next week's "
                        f"{rec['new']['strike']:g} put ({rec['new']['expiration']}) at ${prem:.2f} — "
                        f"${prem - debit:.2f} credit per share.", rec["ticker"])
            else:
                _notify(state, f"{rec['ticker']} put closed ✅",
                        f"Bought back the {rec['old']['strike']:g} put at ${debit:.2f} to lock in the profit. "
                        "No new put fit your cash — enter the next one by hand.", rec["ticker"])
            done.append({"key": key, "result": "filled"})
            continue
        if st in ("CANCELED", "REJECTED", "EXPIRED"):
            _save_order(key, None)
            if st == "REJECTED":
                _notify(state, f"{rec['ticker']} put roll rejected", str(order.get("statusDescription") or
                        "Schwab rejected the order."), rec["ticker"], "HIGH")
            done.append({"key": key, "result": st.lower()})
            continue
        placed = datetime.fromisoformat(rec["placed_at"])
        if (now - placed).total_seconds() < STEP_SECONDS:
            continue
        try:
            client.cancel_order(account_hash, rec["order_id"])
        except Exception as e:  # noqa: BLE001
            logger.warning("csp auto-roll: cancel %s failed: %s", rec["order_id"], e)
            continue
        if rec["steps"] >= MAX_STEPS or rec["limit"] == rec["price"]["floor"]:
            _save_order(key, None)
            _set_cooldown(key, now + timedelta(minutes=RETRY_COOLDOWN_MIN))
            _notify(state, f"{rec['ticker']} put roll didn't fill",
                    f"Tried down to ${rec['limit']:.2f}; cancelled. It will try again next cycle.", rec["ticker"])
            done.append({"key": key, "result": "gave_up"})
            continue
        nxt = {**rec, "limit": step_price(rec), "steps": rec["steps"] + 1,
               "placed_at": now.isoformat(), "order_id": None}
        _save_order(key, nxt)
        oid = _place(client, account_hash, nxt)
        nxt["order_id"] = oid
        _save_order(key, nxt if oid else None)
        log.append_order_journal({"kind": "csp_autoroll_step", "order_id": oid, "ticker": rec["ticker"],
                                  "limit": nxt["limit"], "step": nxt["steps"]})
        done.append({"key": key, "result": "stepped", "limit": nxt["limit"]})

    # 2. Open flywheel puts with no working order: roll / close at 80%.
    state = log.load_state()
    working = _orders(state)
    import csp_roll
    operator_rolls = {r["ticker"] for r in csp_roll._orders(state).values()}
    tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    camps = cf.campaigns(log.derived_executions(state), tickers)
    light = fund_deck.current_regime()
    # Free cash with every open put's collateral set aside: a roll frees its own
    # put's cash, so only the new strike's EXTRA has to fit this.
    spendable = cf.cash_for(state, camps)["spendable"]
    chains = {}
    for c, put in ((c, p) for c in camps for p in cf.open_legs(c)):
        key = f"{c['ticker']}|{put['strike']:g}|{put['expiration']}"
        if key in working or _cooling(state, key, now) or c["ticker"] in operator_rolls:
            continue
        t = c["ticker"]
        try:
            chains[t] = chains.get(t) or cf._fetch_chain(t)
        except Exception as e:  # noqa: BLE001
            logger.warning("csp auto-roll: %s chain unavailable: %s", t, e)
            continue
        spot, contracts = chains[t]
        if not spot:
            continue
        import weeklies
        monthly = weeklies.cached(t)[1] is False   # unknown (cold cache) stays weekly
        try:
            import data_handler
            df = data_handler.get_daily(t)
        except Exception:  # noqa: BLE001
            df = None
        # The worse of the market's light and the fund's own (CFM Symbol Genius).
        t_light = cf.put_light(light, cf.fund_light_for(t, df) if df is not None else None)["used"] or light
        try:
            bp = (cf.buy_price(df, float(spot), t_light) or {}).get("price")
        except Exception:  # noqa: BLE001 — no history: the delta ladder alone picks
            bp = None
        p = plan(put, contracts, float(spot), t_light, spendable, t, now.date(), monthly=monthly, target=bp)
        if p["action"] not in ("roll", "close"):
            done.append({"key": key, "result": p["action"], "why": p["why"]})
            continue
        rec = {"ticker": t, "kind": p["action"], "contracts": int(put.get("contracts") or 1), "roll_id": f"cspr-{uuid.uuid4().hex[:10]}",
               "old": {"strike": float(put["strike"]), "expiration": put["expiration"][:10]},
               "old_symbol": _symbol(t, {**p["old"]}), "old_mid": p["old"].get("mid"),
               "new": p.get("new"), "new_symbol": _symbol(t, p["new"]) if p.get("new") else None,
               "price": p["price"], "limit": p["price"]["target"], "steps": 0,
               "placed_at": now.isoformat(), "order_id": None, "captured_pct": p["captured_pct"]}
        _save_order(key, rec)                      # durable BEFORE the broker call
        try:
            oid = _place(client, account_hash, rec)
        except Exception as e:  # noqa: BLE001
            _save_order(key, None)
            _notify(state, f"{t} put roll failed to send", str(e), t, "HIGH")
            done.append({"key": key, "result": "error", "why": str(e)})
            continue
        rec["order_id"] = oid
        _save_order(key, rec if oid else None)
        if oid and p.get("new") and spendable is not None:   # a second leg's roll must fit what's left
            extra = (float(p["new"]["strike"]) - float(put["strike"])) * cf.LOT * rec["contracts"]
            spendable -= max(0.0, extra)
        log.append_order_journal({"kind": "csp_autoroll_place", "order_id": oid, "ticker": t,
                                  "action": rec["kind"], "limit": rec["limit"], "roll_id": rec["roll_id"],
                                  "old": rec["old"], "new": rec["new"]})
        _notify(state, f"{t} put{' ×' + str(rec['contracts']) if rec['contracts'] > 1 else ''} at {p['captured_pct']:.0f}% — {'rolling' if rec['kind'] == 'roll' else 'closing'}",
                p["why"] + f" Limit ${rec['limit']:.2f} ({'credit' if rec['kind'] == 'roll' else 'debit'}).", t)
        done.append({"key": key, "result": "placed", "kind": rec["kind"], "limit": rec["limit"]})
    return done
