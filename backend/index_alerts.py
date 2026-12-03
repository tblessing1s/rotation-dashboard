"""Index-accumulation alerts (Phase 1, Step 8).

Turns the game's advisory pieces into alert CANDIDATES for alerts.evaluate, which
owns everything else that already exists and keeps its reliability rules: the
per-type on/off settings, de-duplication by fingerprint (one push while a
condition stays true), auto-resolve, the log and the notifier.

NO ALERT EVER TRIGGERS AN EXECUTION (spec, Step 8). Each one says what the rules
see and deep-links to the screen where Travis decides; nothing here imports the
executor, the recommendation engine or autopilot.

Alerts (index mode only — alerts.check_index_game skips legacy books):
* INDEX_ROLL_DUE         — a call is due under the index rules (roll / let it go)
* INDEX_EXDIV_RISK       — the ex-dividend guard flagged a call (≤ 3 trading days: roll it)
* INDEX_EXDIV_WATCH      — the same risk a week out (≤ 7 trading days: plan the roll)
* INDEX_STRIKE_FLOOR     — the cost-basis floor stopped a roll-down
* INDEX_ROLL_ESCALATION  — nothing fits the budget: your call
* INDEX_BLOCK_COMPLETE   — a new 100-share block (within the last 7 days)
* INDEX_ACHIEVEMENT      — any other achievement unlocked (within the last 7 days)
* INDEX_SWAP_OPPORTUNITY — an eligible swap (selling stays manual)
"""
from __future__ import annotations

from datetime import date, datetime, timezone

RECENT_DAYS = 7


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _money(x) -> str:
    return f"${abs(float(x)):,.0f}"


def leg_alerts(advice: dict, make) -> list[dict]:
    out = []
    for a in advice.get("legs", []):
        t = a["ticker"]
        key = f"{a['strike']}|{a.get('expiration') or ''}"
        call = f"{t} {a['strike']} call"
        for b in a.get("binds", []):
            if b.get("kind") == "strike_floor":
                out.append(make(
                    "INDEX_STRIKE_FLOOR", t,
                    f"{call}: the light wants {a['light_target']}, but that's below your cost basis "
                    f"({b.get('floor')}). Holding the floor.",
                    "Roll out in time at the floor, or let the call go if it pays too little. "
                    "Nothing was traded.",
                    {"leg": {k: a.get(k) for k in ("strike", "expiration", "light_target", "floor")}},
                    key=key))
        w = a.get("ex_dividend_watch")
        if w:
            out.append(make(
                "INDEX_EXDIV_WATCH", t,
                f"{call}: ex-dividend {w['ex_date']} in {w['trading_days']} trading days — about "
                f"${w['extrinsic_at_eve']:.2f} of time value expected on the eve vs a ${w['dividend']:.2f} "
                "dividend. It could be called away.",
                f"Plan to roll it before {w['eve']}. Nothing was traded.",
                {"ex_dividend_watch": w}, key=key))
        if not a.get("due"):
            continue
        if a.get("ex_dividend"):
            x = a["ex_dividend"]
            out.append(make(
                "INDEX_EXDIV_RISK", t,
                f"{call}: ex-dividend {x['ex_date']} — about ${x.get('extrinsic_at_eve', x.get('extrinsic_left') or 0):.2f} of time value "
                f"left on the eve vs a ${x['dividend']:.2f} dividend. Early-assignment risk.",
                f"Roll it before {x.get('eve') or 'the ex-date'} or the shares may be called away. Nothing was traded.",
                {"ex_dividend": x}, key=key))
        if a["action"] == "escalate":
            fb = a.get("fallback") or {}
            out.append(make(
                "INDEX_ROLL_ESCALATION", t,
                f"{call}: no roll fits the {_money(a['budget']['amount'])} budget — your call.",
                (f"Fallback: the cheapest roll that avoids assignment ({fb.get('strike')} strike, "
                 f"{fb.get('dte')} days, net {_money(fb.get('net', 0))} "
                 f"{'credit' if (fb.get('net') or 0) >= 0 else 'debit'}). Nothing was traded.")
                if fb else "Decide on Positions. Nothing was traded.",
                {"budget": a["budget"], "fallback": fb}, key=key))
        elif a["action"] in ("roll", "pause"):
            c = a.get("choice") or {}
            what = (f"Roll to the {c.get('strike')} strike, {c.get('dte')} days, for a "
                    f"{_money(c.get('net', 0))} {'credit' if (c.get('net') or 0) >= 0 else 'debit from the reserve'}."
                    if a["action"] == "roll" else
                    "Let it go — the next call would pay below the premium floor.")
            out.append(make(
                "INDEX_ROLL_DUE", t,
                f"{call} is due: {', '.join(a['due_reasons'])}.",
                what + " Nothing was traded.",
                {"choice": c, "action": a["action"]}, key=key))
    return out


def achievement_alerts(ach: dict, make, tab_url, today: date) -> list[dict]:
    out = []
    for x in ach.get("achievements", []):
        d = _day(x.get("date")) if len(str(x.get("date") or "")) == 10 else None
        if not d or (today - d).days > RECENT_DAYS:
            continue
        is_block = x["id"] == "first_block" or x["id"].startswith("block_")
        rec = make("INDEX_BLOCK_COMPLETE" if is_block else "INDEX_ACHIEVEMENT", None,
                   f"{x['title']} {x['detail']}", "See it on the Freedom screen.",
                   {"achievement": x}, key=x["id"])
        rec["action_url"] = tab_url("Freedom")
        out.append(rec)
    return out


def swap_alerts(swaps: dict, make, tab_url) -> list[dict]:
    out = []
    for o in swaps.get("opportunities", []):
        rec = make(
            "INDEX_SWAP_OPPORTUNITY", o["source"],
            f"Swap opportunity: {o['source']} → {o['target']}, +{_money(o['income_change_month'])}/mo, "
            f"one-time ~{_money(o['one_time_cost'])}, pays back in {o['breakeven_months']} months.",
            "Selling is always your manual call — review the lots on the Fund Deck.",
            {"swap": {k: o.get(k) for k in ("source", "target", "sell_qty", "buy_qty",
                                            "income_change_month", "one_time_cost",
                                            "breakeven_months")}},
            key=f"{o['source']}>{o['target']}")
        rec["action_url"] = tab_url("Fund Deck")
        out.append(rec)
    return out


def candidates(state: dict, *, make, tab_url, today: date | None = None) -> list[dict]:
    """All index alerts for this book, built with alerts._alert (``make``)."""
    import fund_deck
    import index_achievements
    import index_metrics
    import index_roll_rules

    today = today or datetime.now(timezone.utc).date()
    deck = fund_deck.deck(state, warm=False)
    metrics = index_metrics.live(state, deck=deck)
    advice = index_roll_rules.live(state, deck=deck, metrics=metrics)
    funds = metrics["funds"]
    ach = index_achievements.achievements(
        state, tickers=list(funds), today=today,
        per_block_monthly={t: f.get("monthly_per_block") for t, f in funds.items()},
        gross_target=metrics["freedom"].get("gross_monthly_target"))
    return (leg_alerts(advice, make)
            + achievement_alerts(ach, make, tab_url, today)
            + swap_alerts(deck.get("swaps") or {}, make, tab_url))
