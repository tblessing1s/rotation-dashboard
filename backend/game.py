"""The Cashflow game screen (index-accumulation Step 7) — one read of everything.

The dashboard watches and computes; Travis decides. This module assembles the
game view from the pieces built in Steps 0.5-6 and adds the DECISION CARDS. A card
never acts: its call-to-action opens an existing flow (the order ticket, the roll
on Positions, the Fund Deck) where Travis taps. Nothing here is stored — every
figure, card and achievement is rebuilt from the log on each read.

Cards (the "turn"):
* accumulate — cash above the reserve can buy shares of the next-block target;
* deal       — a deck fund is at least 10% below its 30-day average;
* roll       — the index rules say a call is due (roll, let it go, or your call),
               including the ex-dividend guard;
* swap       — an eligible swap opportunity (manual sell only; Travis 2026-11-30);
* light      — the market light changed in the last few days (strike depth moves);
* celebrate  — an achievement in the last 7 days.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT
CELEBRATE_DAYS = 7
LIGHT_CHANGE_DAYS = 3


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def block_cards(state: dict, funds: dict[str, dict], legs_by_ticker: dict[str, list]) -> list[dict]:
    """One card per whole block: fund, conservative monthly income, the call on it
    (open calls assigned to blocks in order), and its cost basis (small print)."""
    import index_roll_rules
    cards = []
    for t, f in sorted(funds.items()):
        n = int(f.get("blocks_owned") or 0)
        if not n:
            continue
        legs = []
        for leg in legs_by_ticker.get(t, []):
            legs += [leg] * int(leg.get("contracts") or 0)
        basis = index_roll_rules._cost_basis(state, t)
        for i in range(n):
            leg = legs[i] if i < len(legs) else None
            cards.append({
                "ticker": t, "block": i + 1,
                "monthly": f.get("monthly_per_block"),
                "income_source": f.get("juice_source"),
                "call": ({"strike": leg.get("strike"), "expiration": leg.get("expiration")}
                         if leg else None),
                "cost_basis": basis,
            })
    return cards


def decision_cards(*, metrics: dict, advice: dict, swaps: dict, achievements: dict,
                   spendable: float | None, light_change: dict | None, today: date,
                   bonus: dict | None = None) -> list[dict]:
    cards = []
    nb0 = metrics.get("next_block")
    f0 = (metrics.get("funds") or {}).get(nb0["target"]) if nb0 else None
    if bonus and nb0 and f0 and f0.get("price"):
        topup = float(bonus.get("reserve_topup") or 0.0)
        usable = max(0.0, bonus["amount"] - topup)
        shares = int(usable // f0["price"])
        to_go = int(nb0.get("shares_to_go") or 0)
        finishes = shares >= to_go > 0
        extra = shares - to_go if finishes else 0
        cards.append({
            "id": f"bonus-{bonus['date']}", "kind": "bonus", "urgent": False,
            "title": f"Bonus round: ${bonus['amount']:,.0f} arrived",
            "body": ((f"${topup:,.0f} of it topped up the call reserve first, leaving ${usable:,.0f}: "
                      if topup > 0 else "")
                     + f"about {shares} {nb0['target']} shares — "
                     + (f"enough to finish the block ({to_go} to go) with {extra} toward the next."
                        if finishes else f"{to_go - shares} short of finishing the block.")
                     + " Put it to work within 2 weeks for +200 XP."),
            "cta": {"type": "ticket", "ticker": nb0["target"], "label": "Open ticket"}})
    nb = metrics.get("next_block")
    f = (metrics.get("funds") or {}).get(nb["target"]) if nb else None
    if nb and f and f.get("price") and spendable and spendable >= f["price"]:
        n = min(int(nb.get("shares_to_go") or 0), int(spendable // f["price"]))
        if n > 0:
            cards.append({"id": f"accumulate-{nb['target']}", "kind": "accumulate",
                          "title": f"Buy {n} {nb['target']} share{'s' if n > 1 else ''}",
                          "body": (f"{nb['reason']} About ${n * f['price']:,.0f} of your "
                                   f"${spendable:,.0f} cash above the reserve. "
                                   f"{nb['shares_to_go']} shares finish the block."),
                          "cta": {"type": "ticket", "ticker": nb["target"], "label": "Open ticket"}})
    for d in (metrics.get("allocation") or {}).get("deals", []):
        cards.append({"id": f"deal-{d['ticker']}", "kind": "deal", "title": d["text"],
                      "body": "A cheaper block than usual. Buying is still your call.",
                      "cta": {"type": "ticket", "ticker": d["ticker"], "label": "Open ticket"}})
    for a in advice.get("legs", []):
        w = a.get("ex_dividend_watch")
        if w and not a.get("due"):
            # Heads-up a week out: an in-the-money call over an ex-date (not due yet).
            cards.append({"id": f"exdiv-watch-{a['ticker']}-{a['strike']}-{a['expiration']}", "kind": "roll",
                          "title": f"{a['ticker']} {a['strike']} call: ex-dividend {w['ex_date']} ahead",
                          "body": (f"In the money by ${w['intrinsic']:.2f}. About ${w['extrinsic_at_eve']:.2f} of time "
                                   f"value is expected on {w['eve']} vs a ${w['dividend']:.2f} dividend"
                                   + (" (estimated from its history)" if w.get("source") == "estimated" else "")
                                   + " — its holder could call the shares away that day. Plan to roll it "
                                   f"before {w['eve']}; the roll advice turns due 3 trading days out."),
                          "urgent": False,
                          "cta": {"type": "roll", "ticker": a["ticker"], "label": "Manage on Positions"}})
        if not a.get("due"):
            continue
        what = {"roll": "Roll it", "pause": "Let it go — don't re-write",
                "escalate": "Your call — nothing fits the budget"}.get(a["action"], a["action"])
        body = "; ".join(a["due_reasons"]).capitalize() + "."
        if a.get("choice"):
            c = a["choice"]
            cost = f"${c['net']:,.0f} credit" if c["net"] >= 0 else f"${-c['net']:,.0f} debit from the reserve"
            body += f" Index rules: {c['strike']} strike, {c['dte']} days, {cost}."
        body += "".join(f" {x}" for x in a.get("flags", []))
        cards.append({"id": f"roll-{a['ticker']}-{a['strike']}-{a['expiration']}", "kind": "roll",
                      "title": f"{a['ticker']} {a['strike']} call: {what}", "body": body,
                      "urgent": bool(a.get("ex_dividend")) or a["action"] == "escalate",
                      "cta": {"type": "roll", "ticker": a["ticker"], "label": "Manage on Positions"}})
    for o in swaps.get("opportunities", []):
        cards.append({"id": f"swap-{o['source']}-{o['target']}", "kind": "swap",
                      "title": f"Swap opportunity: {o['source']} → {o['target']}",
                      "body": (f"+${o['income_change_month']:,.0f}/mo, one-time ~${o['one_time_cost']:,.0f}, "
                               f"pays back in {o['breakeven_months']} months. Selling is always "
                               "your manual call."),
                      "cta": {"type": "tab", "tab": "Fund Deck", "label": "See the details"}})
    if light_change:
        depth = {"green": "out of the money", "yellow": "near the money", "red": "in the money"}
        cards.append({"id": f"light-{light_change['date']}", "kind": "light",
                      "title": f"Market light turned {light_change['to'].upper()}",
                      "body": (f"From {light_change['from']}. New calls will be written "
                               f"{depth.get(light_change['to'], '')} at the next roll."),
                      "cta": None})
    for a in achievements.get("achievements", []):
        d = _day(a["date"]) if len(str(a["date"])) == 10 else None
        if d and (today - d).days <= CELEBRATE_DAYS:
            cards.append({"id": f"ach-{a['id']}", "kind": "celebrate", "title": a["title"],
                          "body": a["detail"], "cta": None})
    order = {"roll": 0, "bonus": 1, "accumulate": 1, "swap": 2, "deal": 3, "light": 4, "celebrate": 5}
    cards.sort(key=lambda c: (not c.get("urgent"), order.get(c["kind"], 9)))
    return cards


# --- The Option Field: weekly calls as crops -----------------------------------------
FIELD_STAGES = ((25.0, "sprout"), (50.0, "leafy"), (80.0, "grain"))


def option_field(*, funds: dict[str, dict], legs_by_ticker: dict[str, list], advice: dict,
                 harvest_this_week: float, harvest_streak: int) -> dict:
    """One plot per whole block; a call on it is a crop that grows as its time value
    decays. Status comes from the index roll rules — nothing here decides:
      growing (sprout/leafy/grain by % of time value captured), ready (due: roll it,
      or let it go), frost (ex-dividend risk), storm (your call: nothing fits the
      budget), resting (the coverage rule leaves this block free to run), empty
      (no call — a block that could carry one). PURE."""
    by_leg = {(a["ticker"], float(a["strike"]), a.get("expiration")): a for a in advice.get("legs", [])}
    cover = {c["ticker"]: c for c in advice.get("coverage", [])}
    firsts = advice.get("first_calls") or {}
    plots = []
    for t, f in sorted(funds.items()):
        n = int(f.get("blocks_owned") or 0)
        if not n:
            continue
        crops = []
        for leg in legs_by_ticker.get(t, []):
            crops += [leg] * int(leg.get("contracts") or 0)
        keep = (cover.get(t) or {}).get("suggested_calls", n)
        for i in range(n):
            plot = {"ticker": t, "block": i + 1}
            leg = crops[i] if i < len(crops) else None
            if leg is None:
                plot.update({"status": "resting" if i >= keep else "empty"})
                if i < keep and firsts.get(t):
                    plot["first_call"] = firsts[t]
                plots.append(plot)
                continue
            exp = str(leg.get("expiration") or "")[:10] or None
            a = by_leg.get((t, float(leg.get("strike") or 0), exp)) or {}
            captured = a.get("captured_pct")
            entry = float(leg.get("entry_extrinsic_per_share") or 0)
            crop_value = round(entry * config.SHARES_PER_LOT, 2)
            if a.get("action") == "let_go":
                status = "letgo"                 # red + about break-even: let it be called
            elif a.get("ex_dividend"):
                status = "frost"
            elif a.get("action") == "escalate":
                status = "storm"
            elif a.get("due"):
                status = "ready"
            else:
                pct = captured or 0.0
                status = next((name for cap, name in FIELD_STAGES if pct < cap), "grain")
            plot.update({
                "status": status, "strike": leg.get("strike"), "expiration": exp,
                "dte": a.get("dte"), "captured_pct": captured,
                "crop_value": crop_value,
                "grown": round(crop_value * max(0.0, min(100.0, captured or 0.0)) / 100, 2),
                "advice": a.get("action"), "reasons": a.get("due_reasons") or [],
                "exdiv_ahead": (a.get("ex_dividend_watch") or {}).get("ex_date"),
                # Now: the protection in the price vs the time value still to earn.
                "intrinsic_ps": a.get("intrinsic_ps"), "extrinsic_left_ps": a.get("extrinsic_left_ps"),
                "flags": a.get("flags") or [], "if_called": a.get("if_called"),
            })
            plots.append(plot)
    count = {}
    for p in plots:
        count[p["status"]] = count.get(p["status"], 0) + 1
    return {"plots": plots, "counts": count, "harvest_this_week": round(harvest_this_week, 2),
            "harvest_streak_weeks": harvest_streak}


def harvest_streak(realized_by_week: dict[str, float], today: date) -> int:
    """Consecutive weeks (ending last week, or this week once it has income) with
    realized call income on the index funds."""
    def key(d):
        iso = d.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    wk = today - timedelta(days=today.weekday())
    if realized_by_week.get(key(wk), 0) <= 0:
        wk -= timedelta(weeks=1)
    n = 0
    while realized_by_week.get(key(wk), 0) > 0:
        n += 1
        wk -= timedelta(weeks=1)
    return n


MAX_BOARD_SPACES = 150


def board(state: dict, *, funds: dict[str, dict], next_block: dict | None, blocks_needed: int | None,
          gross_target: float | None, colors: dict[str, str]) -> dict:
    """The board path from the Rat Race to Freedom: one space per block needed.

    Owned spaces are the blocks held now, in the order they were completed, colored
    by their fund's deck group. The space after them carries the player token and
    the in-progress block's share count. Future spaces assume the next-block target
    fund. Milestone flags sit on the space whose block lifts conservative passive
    income past half-nut, quit-safe and the freedom number. PURE given inputs."""
    import index_achievements
    import index_progression
    dates = index_progression.money_dates(state, list(funds))
    held_blocks = {t: int(f.get("blocks_owned") or 0) for t, f in funds.items()}
    events = index_achievements.block_events(state, list(funds))
    used: dict[str, int] = {}
    owned = []
    for e in events:
        t = e["ticker"]
        if used.get(t, 0) < held_blocks.get(t, 0):
            used[t] = used.get(t, 0) + 1
            owned.append({"kind": "owned", "ticker": t, "date": e["date"]})
    # Blocks held but not seen as a completion event (e.g. adopted history).
    for t, n in held_blocks.items():
        for _ in range(n - used.get(t, 0)):
            owned.append({"kind": "owned", "ticker": t, "date": None})

    # Blocks a cash-secured put delivered (an assignment on the completion day) wear
    # a 🌱, and the token's space shows any put working on the target fund.
    assigned_on = set()
    seeds: dict[str, int] = {}
    try:
        for p in index_progression.put_legs(state, list(funds)):
            if p["outcome"] == "assigned" and p.get("closed"):
                assigned_on.add((p["ticker"], str(p["closed"])[:10]))
            elif p["outcome"] == "open":
                seeds[p["ticker"]] = seeds.get(p["ticker"], 0) + int(p["contracts"] or 0)
    except Exception:  # noqa: BLE001 — the markers are decoration; the board never fails on them
        pass
    for sp in owned:
        sp["via_put"] = (sp["ticker"], str(sp.get("date") or "")[:10]) in assigned_on

    target = (next_block or {}).get("target")
    t_rate = (funds.get(target) or {}).get("monthly_per_block") if target else None
    total = max(blocks_needed or 0, len(owned) + 1)
    total = min(total, MAX_BOARD_SPACES)
    spaces, passive = [], 0.0
    lines = [("Half-nut", config.MILESTONE_HALF_NUT), ("Quit-safe", config.MILESTONE_QUIT_SAFE)]
    if gross_target:
        lines.append(("Freedom", gross_target))
    hit = set()
    have = 100 - int((next_block or {}).get("shares_to_go") or 100) if next_block else 0
    for i in range(total):
        if i < len(owned):
            sp = dict(owned[i])
            rate = (funds.get(sp["ticker"]) or {}).get("monthly_per_block")
        else:
            current = i == len(owned)
            sp = {"kind": "current" if current else "future", "ticker": target,
                  "progress": have if current else 0}
            if current and seeds.get(target):
                sp["put_contracts"] = seeds[target]
            rate = t_rate
        passive += rate or 0.0
        sp["index"] = i + 1
        sp["color"] = colors.get(sp.get("ticker") or "", "slate")
        sp["specials"] = []
        for kind in index_progression.special_kinds(i + 1):
            if sp["kind"] == "owned":
                status = index_progression.special_status(kind, _day(sp.get("date")), dates)
            else:
                status = "in_play" if sp["kind"] == "current" else "ahead"
            sp["specials"].append({"kind": kind, "status": status,
                                   "xp": index_progression.XP[f"{kind}_space"]})
        sp["passive_after"] = round(passive, 2) if rate else None
        flags = []
        for name, line in lines:
            if name not in hit and rate and passive >= line:
                hit.add(name)
                flags.append({"name": name, "monthly": round(line, 2)})
        sp["milestones"] = flags
        spaces.append(sp)
    return {"spaces": spaces, "owned": len(owned), "total": total,
            "truncated": bool(blocks_needed and blocks_needed > MAX_BOARD_SPACES),
            "estimated_future": t_rate is not None, "target": target,
            "via_put": sum(1 for sp in owned if sp.get("via_put")),
            "special_rules": {"payday_every": index_progression.PAYDAY_EVERY,
                              "dividend_every": index_progression.DIVIDEND_EVERY,
                              "payday_window_days": index_progression.PAYDAY_WINDOW_DAYS,
                              "dividend_window_days": index_progression.DIVIDEND_WINDOW_DAYS,
                              "payday_xp": index_progression.XP["payday_space"],
                              "dividend_xp": index_progression.XP["dividend_space"]}}


def _index_weekly_realized(state: dict, tickers) -> dict[str, float]:
    import index_metrics
    out: dict[str, float] = {}
    for t, weeks in index_metrics.weekly_realized(state).items():
        if t in tickers:
            for wk, v in weeks.items():
                out[wk] = out.get(wk, 0.0) + v
    return out


def _recent_bonus(state: dict, today: date) -> dict | None:
    """The latest bonus contribution in the last 2 weeks, if any."""
    import index_ledger
    import index_progression
    import rollup_reserve
    recs = [r for r in index_ledger.ledger(state)["contributions"]["records"] if r.get("kind") == "bonus"]
    for r in reversed(recs):
        d = _day(r.get("date"))
        if d and 0 <= (today - d).days <= index_progression.BONUS_TO_WORK_DAYS:
            topup = sum(m["amount"] for m in rollup_reserve.replay(state)["moves"]
                        if m["kind"] == "contribution_topup" and m.get("id") == r["id"])
            return {"date": r["date"], "amount": float(r["amount"]), "reserve_topup": round(topup, 2)}
    return None


def recent_light_change(today: date) -> dict | None:
    try:
        import regime_history
        rows = [r for r in regime_history.series() if r.get("published_regime")]
    except Exception:  # noqa: BLE001 — an informational card only
        return None
    for i in range(len(rows) - 1, 0, -1):
        if rows[i]["published_regime"] != rows[i - 1]["published_regime"]:
            d = _day(rows[i].get("date"))
            if d and (today - d).days <= LIGHT_CHANGE_DAYS:
                return {"date": d.isoformat(), "from": rows[i - 1]["published_regime"],
                        "to": rows[i]["published_regime"]}
            return None
    return None


def _next_friday(d: date) -> date:
    return d + timedelta(days=(4 - d.weekday()) % 7)


def idle_cash_nudge(*, short_by: float | None, fund: str | None, camps: list[dict], inflow: dict,
                    today: date) -> dict | None:
    """When the cash can't secure one contract of the next block's put yet: how long
    it has sat with no put working, and when the money coming in should cover it.
    PURE, advisory.

      idle_days — days since the last flywheel put closed or was assigned with no
                  put open since (None when a put is open or none was ever sold);
      weeks/eta — short_by ÷ the weekly inflow (paychecks + call income +
                  dividends, the trailing average), the Friday of that week;
      paychecks — paydays between now and then at the paycheck cadence (median
                  gap of the last paycheck dates), when there are at least two."""
    if not short_by or short_by <= 0 or not fund:
        return None
    if any(_open_legs(c) for c in camps):
        idle_since = None
    else:
        ends = [p.get("closed") for c in camps for p in c.get("puts") or [] if p.get("closed")]
        idle_since = max(ends) if ends else None
    idle_days = (today - date.fromisoformat(idle_since[:10])).days if idle_since else None
    weekly = float(inflow.get("weekly") or 0)
    first = not any(c.get("ticker") == fund for c in camps)
    out = {"short_by": round(short_by, 2), "idle_since": idle_since, "idle_days": idle_days,
           "weekly_inflow": round(weekly, 2), "first": first, "weeks": None, "eta": None, "paychecks": None}
    if weekly > 0:
        weeks = math.ceil(short_by / weekly)
        eta = _next_friday(today + timedelta(days=7 * (weeks - 1)))
        out.update(weeks=weeks, eta=eta.isoformat())
        pays = sorted({d for d in inflow.get("paydays") or [] if d})
        if len(pays) >= 2:
            ds = [date.fromisoformat(d[:10]) for d in pays[-6:]]
            gap = sorted((b - a).days for a, b in zip(ds, ds[1:]))[(len(ds) - 2) // 2]
            if gap >= 5:
                nxt, n = ds[-1], 0
                while True:
                    nxt += timedelta(days=gap)
                    if nxt > eta:
                        break
                    if nxt > today:
                        n += 1
                out["paychecks"] = n
    what = f"{'first' if first else 'next'} {fund} put"
    if out["eta"]:
        when = date.fromisoformat(out["eta"]).strftime("%b %-d")
        lead = (f"{out['paychecks']} more paycheck{'s' if out['paychecks'] != 1 else ''}"
                if out["paychecks"] else f"~{out['weeks']} week{'s' if out['weeks'] != 1 else ''} of inflow")
        label = f"{lead} → {what} ~{when}."
    else:
        label = f"No regular inflow yet to project the {what}."
    if idle_days and idle_days >= 7:
        label = f"Cash idle {idle_days} days. " + label
    out["label"] = label
    return out


def _open_legs(c: dict) -> list[dict]:
    """Every open put of an open flywheel campaign (``csp_flywheel.open_legs``
    without the import — this module stays pure). PURE."""
    if c.get("status") != "open":
        return []
    legs = c.get("open_puts")
    return list(legs) if legs is not None else ([c["open_put"]] if c.get("open_put") else [])


def flywheel_stages(*, cash: float | None, reserve: float | None, spendable: float | None,
                    fund: str | None, fund_price: float | None,
                    camps: list[dict], pending_assignments: list[dict], early_watch: dict,
                    working_entries: list[dict], funds: dict[str, dict], field: dict,
                    light: str | None, order: list[str] | None = None,
                    inflow: dict | None = None, today: date | None = None,
                    cash_pic: dict | None = None) -> dict:
    """What sits at each stage of the flywheel right now, and where the operator
    can act. PURE, advisory: every "action" only points at the Farm section that
    does it (the Seed bed or the Option Field); nothing here trades.

      cash   — free cash above the call reserve and how many contracts of the next
               block's put it secures (at today's price; the Seed bed sizes the
               real strike), then what is left spread over the other deck funds
               in ``order`` (one put each, no cap on contracts or funds, skipping funds with a put);
      puts   — open flywheel puts: contracts, cash they hold, premium at work;
      blocks — blocks owned, and blocks that could carry a call but don't;
      calls  — covered calls working, how many are due to roll / frosted /
               stormy, and this week's harvest."""
    LOTN = config.SHARES_PER_LOT
    open_puts = [dict(p, ticker=c["ticker"]) for c in camps for p in _open_legs(c)]
    put_on_fund = any(p["ticker"] == fund for p in open_puts)
    # No cap on contracts: a fund with a put open takes more while free cash secures them.
    held = sum(int(p.get("contracts") or 0) for p in open_puts if p["ticker"] == fund)
    per = round(fund_price * LOTN, 2) if fund_price else None
    secured = int((spendable or 0) // per) if per else 0
    cash_stage = {"amount": round(cash, 2) if cash is not None else None,
                  "reserve": round(reserve, 2) if reserve is not None else None,
                  "spendable": round(spendable, 2) if spendable is not None else None,
                  "fund": fund, "cash_per_contract": per, "contracts": secured,
                  "short_by": round(per - (spendable or 0), 2) if per and not secured else None,
                  "held": held,
                  "set_aside": (cash_pic or {}).get("set_aside") or 0.0,
                  "set_aside_items": (cash_pic or {}).get("set_aside_items") or [],
                  "held_by_broker": bool((cash_pic or {}).get("held_by_broker")),
                  "source": (cash_pic or {}).get("source"), "error": (cash_pic or {}).get("error"),
                  "account": (cash_pic or {}).get("account"),
                  "pending_deposits": (cash_pic or {}).get("pending_deposits"),
                  "unsettled": (cash_pic or {}).get("unsettled"),
                  "action": None}
    # Cash left after the next block's put goes to the other deck funds.
    left = (spendable or 0) - secured * (per or 0)
    busy = {p["ticker"] for p in open_puts} | {fund}
    spread = []
    if (put_on_fund or secured) and spendable is not None:
        for t in order or []:
            px = (funds.get(t) or {}).get("price")
            if t in busy or not px or left < px * LOTN:
                continue
            n = int(left // (px * LOTN))
            spread.append({"fund": t, "contracts": n, "cash_per_contract": round(px * LOTN, 2)})
            left -= n * px * LOTN
    cash_stage["spread"] = spread
    more = [f"{s['contracts']} {s['fund']}" for s in spread]
    if working_entries:
        cash_stage["note"] = "A put order is working at Schwab."
    elif put_on_fund and secured:
        cash_stage["note"] = f"You have {held} {fund} contract{'s' if held != 1 else ''} working."
        cash_stage["action"] = {"label": f"Add {' + '.join([f'{secured} {fund}', *more])} put"
                                         f"{'s' if secured > 1 or more else ''}",
                                "target": "seedbed"}
    elif put_on_fund:
        cash_stage["note"] = (f"Your {fund} put{'s are' if held != 1 else ' is'} working; "
                              f"${cash_stage['short_by'] or 0:,.0f} more adds another contract.")
        if more:
            cash_stage["action"] = {"label": f"Sell {' + '.join(more)} put{'s' if len(more) > 1 or spread[0]['contracts'] > 1 else ''}",
                                    "target": "seedbed"}
    elif secured and fund:
        cash_stage["action"] = {"label": f"Sell {' + '.join([f'{secured} {fund}', *more])} put"
                                         f"{'s' if secured > 1 or more else ''}",
                                "target": "seedbed"}
    elif per and spendable is not None:
        cash_stage["note"] = f"${cash_stage['short_by']:,.0f} more frees up one {fund} contract."
        nudge = idle_cash_nudge(short_by=cash_stage["short_by"], fund=fund, camps=camps,
                                inflow=inflow or {}, today=today or date.today())
        if nudge:
            cash_stage["nudge"] = nudge
            cash_stage["note"] += " " + nudge["label"]

    puts_stage = {"open": [{k: p.get(k) for k in ("ticker", "strike", "expiration", "contracts", "premium")}
                           for p in open_puts],
                  "contracts": sum(int(p.get("contracts") or 0) for p in open_puts),
                  "collateral": round(sum(float(p["strike"]) * LOTN * int(p.get("contracts") or 0)
                                          for p in open_puts), 2),
                  "premium": round(sum(float(p.get("premium") or 0) for p in open_puts), 2),
                  "working_orders": len(working_entries), "action": None}
    early = [r for r in (early_watch or {}).values() if r.get("level") == "high"]
    if pending_assignments:
        a = pending_assignments[0]
        puts_stage["action"] = {"label": f"Confirm {a.get('ticker')} assignment", "target": "seedbed"}
    elif early:
        puts_stage["action"] = {"label": f"{early[0].get('ticker')} put may be assigned early",
                                "target": "seedbed", "tone": "warn"}

    plots = field.get("plots") or []
    owned = {t: int(f.get("blocks_owned") or 0) for t, f in funds.items() if f.get("blocks_owned")}
    empty = [p for p in plots if p.get("status") == "empty"]
    blocks_stage = {"owned": sum(owned.values()), "by_fund": owned,
                    "uncovered": len(empty), "resting": sum(1 for p in plots if p.get("status") == "resting"),
                    "action": None}
    if empty:
        blocks_stage["action"] = {"label": f"Sell {len(empty)} first call{'s' if len(empty) > 1 else ''}",
                                  "target": "field"}

    calls = [p for p in plots if p.get("strike") is not None]
    need = {k: sum(1 for p in calls if p.get("status") == k) for k in ("ready", "frost", "storm")}
    caps = [p["captured_pct"] for p in calls if p.get("captured_pct") is not None]
    calls_stage = {"working": len(calls), "ready": need["ready"], "frost": need["frost"],
                   "storm": need["storm"],
                   "avg_captured_pct": round(sum(caps) / len(caps), 1) if caps else None,
                   "harvest_this_week": field.get("harvest_this_week"), "action": None}
    todo = need["ready"] + need["frost"] + need["storm"]
    if todo:
        calls_stage["action"] = {"label": f"Roll {todo} call{'s' if todo > 1 else ''}", "target": "field",
                                 "tone": "warn" if need["frost"] else None}
    stages = {"cash": cash_stage, "puts": puts_stage, "blocks": blocks_stage, "calls": calls_stage}
    return {"authority": "advisory", "light": light, "stages": stages,
            "actions": sum(1 for v in stages.values() if v.get("action"))}


def _csp_brief(state, metrics, light, spendable, today) -> dict:
    """The put flywheel at a glance for the Farm (no option-chain call here — the
    Farm's put panel fetches the live suggestion itself)."""
    try:
        import csp_flywheel
        import fund_deck
        tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        camps = csp_flywheel.campaigns(log.derived_executions(state), tickers)
        fund = (metrics.get("next_block") or {}).get("target")
        owned = int(metrics.get("blocks_owned_total") or 0)
        return {"campaigns": camps, "fund": fund, "light": light,
                "stage": csp_flywheel.flywheel_stage(camps, fund, owned),
                "premium_total": round(sum(c["net_premium"] for c in camps), 2)}
    except Exception:  # noqa: BLE001 — the game never fails on the put panel
        return {"campaigns": [], "fund": None, "light": light, "stage": "cash", "premium_total": 0.0}


FIRST_CALL_CARD_DAYS = 14


def _called_away_cards(state) -> list[dict]:
    """Shares that LEFT at Schwab on a deck fund with a short call — almost always a
    call assigned (red's let-go, or an ITM call at expiry). One tap books it
    (``executor.record_called_away``: the call dropped with its premium kept, the
    shares sold at the strike); then the cash feeds the next non-red fund. The
    proposal comes from the last reconciliation — never auto-booked."""
    try:
        import fund_deck
        import reconcile
        tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        report = (state.get("reconciliation") or {}).get("last") or {}
        open_ids = {d["id"] for d in report.get("diffs") or [] if reconcile._diff_open(d)}
    except Exception:  # noqa: BLE001
        return []
    cards = []
    for r in report.get("suggested_resolutions") or []:
        if r.get("kind") != "record_called_away" or r.get("diff_id") not in open_ids:
            continue
        t = str(r.get("ticker") or "").upper()
        if t not in tickers:
            continue
        cards.append({"id": f"called-{r['diff_id']}", "kind": "csp", "urgent": True,
                      "title": f"{t} shares were called away?",
                      "body": (f"Schwab shows fewer {t} shares than your log. If your covered call was "
                               "assigned, confirm it: the call closes with its premium kept and the shares "
                               "sell at the strike. The cash then feeds your next non-red fund."),
                      "cta": {"type": "called_away", "diff_id": r["diff_id"], "ticker": t,
                              "label": "Confirm called away"}})
    return cards


def _first_call_cards(state, advice, today) -> list[dict]:
    """The flywheel's handoff: a put was ASSIGNED in the last two weeks and the
    fund has a block with no call — suggest that block's first covered call, its
    strike never below the adjusted basis (strike − put premiums)."""
    firsts = (advice or {}).get("first_calls") or {}
    if not firsts:
        return []
    try:
        import csp_flywheel
        import fund_deck
        tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        execs = log.derived_executions(state)
    except Exception:  # noqa: BLE001
        return []
    cards = []
    for t, fc in sorted(firsts.items()):
        pc = csp_flywheel.put_credit(execs, t, tickers)
        when = pc.get("last_assigned")
        try:
            recent = when and (today - date.fromisoformat(when[:10])).days <= FIRST_CALL_CARD_DAYS
        except ValueError:
            recent = False
        if not recent:
            continue
        n = max(1, int(fc.get("uncovered_blocks") or 1))
        floor_note = (f" — the {fc['light_target']:g} the light wants is under your adjusted basis "
                      f"${fc['adjusted_basis']:.2f}, so it's raised to {fc['strike']:g}"
                      if fc.get("floor_binds") else "")
        cards.append({
            "id": f"first-call-{t}-{when}", "kind": "csp", "urgent": True,
            "title": f"🎉 {t} put assigned — plant its first call",
            "body": (f"You own {'a new ' + t + ' block' if n == 1 else f'{n} {t} blocks without a call'} "
                     f"at an adjusted ${fc['adjusted_basis']:.2f}/share "
                     f"(strike − ${pc['credit']:,.0f} of put premium). Sell "
                     f"{'the' if n == 1 else f'{n} ×'} {fc['strike']:g} call "
                     f"expiring {fc['expiration']} — about ${fc['premium_per_share']:.2f}/share "
                     f"(${fc['premium_total'] * n:,.0f}) by the model{floor_note}."
                     + (f" ⚠️ Ex-dividend {fc['ex_dividend_risk']['ex_date']} falls inside this call and it "
                        f"would be in the money with little time value left — it could be called away on "
                        f"{fc['ex_dividend_risk']['eve']}. Pick a strike above the price or the week after "
                        "the ex-date." if fc.get("ex_dividend_risk") else "")),
            "cta": {"type": "ticket", "ticker": t, "label": f"Open the {t} ticket"}})
    return cards


def _csp_cards(state, metrics, light, spendable, today) -> list[dict]:
    """Inbox nudges from the put flywheel: an open put about to expire (log how it
    ended), or — light red/yellow, no put open, cash for one contract — sell one."""
    brief = _csp_brief(state, metrics, light, spendable, today)
    fund = brief["fund"]
    cards = []
    # Schwab already reported an assignment: one tap books it.
    try:
        import csp_outcomes
        for a in csp_outcomes.pending_assignments(state):
            cards.append({"id": f"csp-assigned-{a['transaction_id']}", "kind": "csp", "urgent": True,
                          "title": f"Schwab shows your {a['ticker']} {float(a.get('strike') or 0):g} put was assigned",
                          "body": "Confirm it and the 100 shares join your blocks — then plant their first call.",
                          "cta": {"type": "adopt_assignment", "transaction_id": a["transaction_id"],
                                  "ticker": a["ticker"], "label": "Confirm & sell its first call"}})
    except Exception:  # noqa: BLE001
        pass
    assigned_now = {c["cta"]["ticker"] for c in cards}
    try:
        cards += [c for c in csp_outcomes.watch_cards(state) if c["cta"]["ticker"] not in assigned_now]
    except Exception:  # noqa: BLE001
        pass
    cur = next((c for c in brief["campaigns"] if c["ticker"] == fund and c["status"] == "open"), None)
    op = (cur or {}).get("open_put")
    if op:
        try:
            days = (date.fromisoformat(str(op["expiration"])[:10]) - today).days
        except ValueError:
            days = None
        if days is not None and days <= 0 and fund not in assigned_now:
            cards.append({"id": f"csp-outcome-{fund}-{op['expiration']}", "kind": "csp", "urgent": True,
                          "title": f"{fund} {op['strike']:g} put expired {op['expiration']}: how did it end?",
                          "body": "Log it as expired (then sell next week's put) or assigned (the 100 "
                                  "shares join your blocks).",
                          "cta": {"type": "scene", "scene": "farm", "label": "Log the outcome", "ticker": fund}})
        return cards
    price = ((metrics.get("funds") or {}).get(fund) or {}).get("price")
    if fund and light in ("red", "yellow") and price and spendable is not None \
            and spendable >= price * config.SHARES_PER_LOT:
        cards.append({"id": f"csp-sell-{fund}-{today.isoformat()}", "kind": "csp",
                      "title": f"Sell a put on {fund} — get paid while you wait",
                      "body": f"The light is {light}: a cash-secured put at or just below the price "
                              f"pays you now and buys the block at a discount if assigned. One contract "
                              f"needs about ${price * config.SHARES_PER_LOT:,.0f}.",
                      "cta": {"type": "scene", "scene": "farm", "label": "See the put", "ticker": fund}})
    return cards


def _deposits(state: dict) -> list[dict]:
    try:
        import index_deposits
        return index_deposits.open_deposits(state)
    except Exception:  # noqa: BLE001 — the game never fails on the deposit inbox
        return []


def _stages(state, metrics, funds, field, light, cash, reserve, spendable, today=None,
            cash_pic=None) -> dict | None:
    try:
        import index_ledger
        import csp_flywheel
        import csp_outcomes
        import fund_deck
        tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        fund = (metrics.get("next_block") or {}).get("target")
        meta = state.get("metadata") or {}
        return flywheel_stages(
            cash=cash, reserve=reserve, spendable=spendable, fund=fund,
            fund_price=(funds.get(fund) or {}).get("price") if fund else None,
            camps=csp_flywheel.campaigns(log.derived_executions(state), tickers),
            pending_assignments=csp_outcomes.pending_assignments(state),
            early_watch=meta.get(csp_outcomes.WATCH_KEY) or {},
            working_entries=list((meta.get("csp_entry_orders") or {}).values()),
            funds=funds, field=field, light=light,
            order=csp_flywheel.fund_order(metrics, tickers),
            inflow={"weekly": (metrics.get("weekly_inflow") or {}).get("average"),
                    "paydays": [r["date"] for r in index_ledger.ledger(state)["contributions"]["records"]
                                if r.get("kind") == "paycheck"]},
            today=today, cash_pic=cash_pic)
    except Exception as e:  # noqa: BLE001 — the game never fails on this panel
        return {"error": str(e)}


def _expiry(state, funds, today) -> list[dict]:
    """The expiry-day plan for each flywheel put in its last two days (display)."""
    try:
        import csp_flywheel
        import flywheel_nudges
        import fund_deck
        tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        camps = csp_flywheel.campaigns(log.derived_executions(state), tickers)
        return flywheel_nudges.expiry_plan(
            camps=camps, prices={t: f.get("price") for t, f in funds.items()},
            blocks_owned={t: int(f.get("blocks_owned") or 0) for t, f in funds.items()}, today=today)
    except Exception:  # noqa: BLE001 — the game never fails on this
        return []


def _expiry_cards(plans) -> list[dict]:
    import flywheel_nudges
    return flywheel_nudges.expiry_cards(plans)


def _with_expiry(plans, fw):
    if isinstance(fw, dict) and "stages" in fw:
        fw["stages"]["puts"]["expiry"] = plans
    return fw


def _recap_card(state, today) -> list[dict]:
    try:
        import index_recap
        c = index_recap.card(state, today)
        return [c] if c else []
    except Exception:  # noqa: BLE001 — the inbox never fails on the recap
        return []


def _scoreboard(state, tickers, funds, today) -> dict | None:
    """The flywheel scoreboard (display only); a failure never takes the game down."""
    import index_scoreboard
    try:
        return index_scoreboard.scoreboard(state, tickers, {t: f.get("price") for t, f in funds.items()},
                                           today)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def _feeding(state, metrics, light, spendable, field, cards, today) -> dict | None:
    """The Farm's feeding plan (best-effort: a failure hides the card, nothing else)."""
    try:
        import csp_flywheel
        import feeding_plan
        import fund_deck
        funds = metrics["funds"]
        deck = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        lights = {t: csp_flywheel.entry_light(t, light) for t in funds}
        entry = csp_flywheel.entry_fund(metrics, deck, light, lights=lights)
        camps = csp_flywheel.campaigns(log.derived_executions(state), deck)
        legs = [p for c in camps for p in _open_legs(c)]
        monday = today.toordinal() - today.weekday()
        this_week = sum(1 for c in camps for p in c.get("puts") or []
                        if p.get("opened") and date.fromisoformat(str(p["opened"])[:10]).toordinal() >= monday)
        return feeding_plan.build(funds=funds, settings=(metrics.get("allocation") or {}).get("settings") or {},
                                  lights=lights, entry=entry, spendable=spendable, field=field,
                                  open_puts=len(legs), puts_this_week=this_week,
                                  inbox=len(cards), today=today)
    except Exception as e:  # noqa: BLE001
        log.logger.warning("feeding plan unavailable: %s", e)
        return None


def view_fast(state: dict | None = None, today: date | None = None) -> dict:
    """``view`` for a human who is waiting: ONE batched quote request to refresh the
    stale quotes, then everything is read from cache (bars of any age, recent
    quotes, the last market regime) — the request never calls a provider per fund.
    Without this the page spent its whole 45 s fetch deadline on Schwab round-trips."""
    import data_handler
    import fund_deck
    state = state if state is not None else log.load_state()
    try:
        tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        tickers |= {str(p.get("ticker") or "").upper() for p in state.get("positions", [])
                    if p.get("status") != "closed"}
        data_handler.prime_quotes(sorted(t for t in tickers if t))
    except Exception as e:  # noqa: BLE001 — priming is an optimisation
        log.logger.warning("game view quote priming failed: %s", e)
    with data_handler.cached_reads():
        return view(state, today)


def view(state: dict | None = None, today: date | None = None) -> dict:
    import account_gate
    import executor
    import fund_deck
    import index_achievements
    import index_income
    import index_ledger
    import index_metrics
    import index_roll_rules
    import strategy_mode

    state = state if state is not None else log.load_state()
    today = today or datetime.now(timezone.utc).date()
    deck = fund_deck.deck(state, warm=False)
    metrics = index_metrics.live(state, deck=deck)
    advice = index_roll_rules.live(state, deck=deck, metrics=metrics)
    funds = metrics["funds"]
    tickers = list(funds)
    fr = metrics["freedom"]
    per_block = {t: f.get("monthly_per_block") for t, f in funds.items()}
    ach = index_achievements.achievements(state, tickers=tickers, per_block_monthly=per_block,
                                          gross_target=fr.get("gross_monthly_target"), today=today)
    import index_progression
    gross = fr.get("gross_monthly_target")
    best_pct = max([fr.get("gauge_pct") or 0.0] +
                   [m["passive"] / gross * 100 for m in ach.get("monthly_passive", []) if gross])
    prog = index_progression.progression(state, achievements=ach, tickers=tickers,
                                         groups=fund_deck.fund_sets(state), gauge_pct=best_pct,
                                         today=today)
    owned = metrics["blocks_owned_total"]
    to_free = fr.get("blocks_to_freedom")
    cash_amt = reserve = cash_pic = None
    try:
        import csp_flywheel
        cash_pic = csp_flywheel.cash_for(state)
        reserve = cash_pic["reserve"]
        cash_amt = cash_pic["total"]
        spendable = cash_pic["spendable"] if cash_pic.get("amount") else None
    except Exception:  # noqa: BLE001
        spendable = None
    legs_by_t = {t: [l for l in executor.replay_short_calls(t, state) if int(l.get("contracts") or 0) > 0]
                 for t in tickers}
    field = option_field(funds=funds, legs_by_ticker=legs_by_t, advice=advice,
                         harvest_this_week=metrics["weekly_extrinsic_realized"]["this_week"],
                         harvest_streak=harvest_streak(_index_weekly_realized(state, tickers), today))
    inflow = metrics["weekly_inflow"]["average"]
    doodads = []
    for d in index_ledger.ledger(state)["doodads"]["records"][-10:]:
        days = round(d["amount"] / inflow * 7) if inflow > 0 else None
        doodads.append({**d, "pushed_back_days": days})
    try:
        import position_manager
        secondary = {"account_value": position_manager.account_value(state)}
    except Exception as e:  # noqa: BLE001 — the collapsed secondary view is best-effort
        secondary = {"account_value": None, "error": str(e)}
    secondary["light"] = deck.get("regime")
    expiry = _expiry(state, funds, today)
    cards = (_called_away_cards(state) + _recap_card(state, today) + _expiry_cards(expiry)
             + _first_call_cards(state, advice, today) + _csp_cards(state, metrics, deck.get("regime"), spendable, today)
             + decision_cards(metrics=metrics, advice=advice, swaps=deck.get("swaps") or {},
                              achievements=ach, spendable=spendable,
                              light_change=recent_light_change(today), today=today,
                              bonus=_recent_bonus(state, today)))
    return {
        "authority": "advisory",
        "strategy_mode": strategy_mode.get(state),
        "as_of": today.isoformat(),
        "freedom": {
            **fr,
            "passive": metrics["conservative_monthly_passive"],
            "blocks_owned": owned,
            "blocks_needed": (owned + to_free) if to_free is not None else None,
            "half_nut": config.MILESTONE_HALF_NUT, "quit_safe": config.MILESTONE_QUIT_SAFE,
        },
        "statement": {
            "passive_monthly": metrics["conservative_monthly_passive"],
            "calls_monthly": round(sum((f.get("conservative_weekly_juice_per_block") or 0)
                                       * config.WEEKS_PER_MONTH * f["blocks_owned"]
                                       for f in funds.values()), 2),
            "dividends_monthly": round(sum((f.get("monthly_dividend_per_block") or 0) * f["blocks_owned"]
                                           for f in funds.values()), 2),
            "puts_monthly": (metrics.get("put_income") or {}).get("monthly", 0.0),
            "target_monthly": fr.get("gross_monthly_target"),
            "gap_monthly": fr.get("gap_monthly"),
            "blocks": [{"ticker": t, "blocks": f["blocks_owned"], "monthly_per_block": f["monthly_per_block"]}
                       for t, f in funds.items() if f["blocks_owned"]],
        },
        "income": index_income.statement(state, tickers, today),
        "block_cards": block_cards(state, funds, legs_by_t),
        "field": field,
        "flywheel": _with_expiry(expiry, _stages(state, metrics, funds, field, deck.get("regime"), cash_amt,
                            float(reserve) if reserve is not None else None, spendable, today,
                            cash_pic)),
        "board": board(state, funds=funds, next_block=metrics.get("next_block"),
                       blocks_needed=(owned + to_free) if to_free is not None else None,
                       gross_target=fr.get("gross_monthly_target"),
                       colors={f["ticker"]: g["color"] for g in fund_deck.fund_sets(state)
                               for f in g["funds"]}),
        "next_block": metrics.get("next_block"),
        "deals": (metrics.get("allocation") or {}).get("deals", []),
        # Schwab deposits waiting for a tap (paycheck / bonus / not a contribution).
        "deposits": _deposits(state),
        "csp": _csp_brief(state, metrics, deck.get("regime"), spendable, today),
        "cards": cards,
        "feeding": _feeding(state, metrics, deck.get("regime"), spendable, field, cards, today),
        "scoreboard": _scoreboard(state, tickers, funds, today),
        "achievements": ach,
        "progression": prog,
        "doodads": doodads,
        "reserve": metrics.get("reserve"),
        "weekly_inflow": metrics["weekly_inflow"],
        "spendable_cash": round(spendable, 2) if spendable is not None else None,
        "other_holdings": metrics.get("other_holdings", []),
        "secondary": secondary,
    }
