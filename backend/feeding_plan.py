"""The FEEDING PLAN (Travis, 2026-12-21) — the repeatable routine on one card:
where the next dollar goes, each fund's weight vs its target, how much cash until
the next put, and this week's checklist. Plus the rules in force, in plain words.

ADVISORY, zero authority: it only reads what the allocation, the lights and the
Farm already decided. Nothing here trades.
"""
from __future__ import annotations

from datetime import date

import config

LOT = config.SHARES_PER_LOT


def rules_in_force() -> list[dict]:
    """The playbook the app follows, as it is configured right now."""
    out = [
        {"topic": "Lights", "text": "Every fund follows the WORSE of the market's light and its own "
                                    "(4 checks: above the 50-day, 50 above 200, SAR, 10-day momentum)."},
        {"topic": "New money", "text": "Feeds the fund furthest under its target (or the allocation's pick); "
                                       "puts sell on Thursday/Friday for next week, at the light's strike."},
    ]
    if getattr(config, "INDEX_SKIP_RED_ENTRIES", False):
        out.append({"topic": "Red funds", "text": "No new puts. New money skips to the next non-red fund; "
                                                  "if every fund is red, the cash waits and earns interest."})
        out.append({"topic": "Red puts", "text": "A put at 80% profit on a red fund is bought back to keep the "
                                                 "profit instead of rolling into a new put."})
    out += [
        {"topic": "Puts", "text": "At 80% captured they roll to next week for a credit. Under water: at most "
                                  f"{config.PUT_DEFENSIVE_ROLLS_MAX} credit roll, never a debit, then take the shares."},
        {"topic": "Calls · green", "text": "Out of the money (price + ½ ATR), never below your cost; in a strong "
                                           "uptrend half the blocks stay uncovered to run."},
        {"topic": "Calls · yellow", "text": "Slightly in the money (price − ½ ATR)"
                                            + ("; may sit below cost only when strike + premium still covers it."
                                               if getattr(config, "INDEX_YELLOW_BREAKEVEN_FLOOR", False)
                                               else ", never below your cost.")},
    ]
    if getattr(config, "INDEX_RED_ITM_BELOW_COST", False):
        out.append({"topic": "Calls · red", "text": "In the money (price − 1 ATR) for protection, even below your "
                                                    "cost — the premium is the cushion."})
    out += [
        {"topic": "Roll or let go", "text": "A due call rolls to keep the block on green/yellow. On red, if being "
                                            "called lands within "
                                            f"${getattr(config, 'INDEX_RED_LET_GO_TOLERANCE', 0.10):.2f}/share of "
                                            "break-even or better, it's let go and the cash moves on."},
        {"topic": "Ex-dividend", "text": "An in-the-money call whose time value would fall below the dividend "
                                         "is rolled before the eve (❄️)."},
        {"topic": "Automation", "text": "Auto-rolls only ever roll for a credit; new puts and first calls "
                                        "always need your tap."},
    ]
    return out


def build(*, funds: dict[str, dict], settings: dict, lights: dict[str, str | None], entry: dict,
          spendable: float | None, field: dict, open_puts: int, puts_this_week: int,
          inbox: int, today: date) -> dict:
    """The card's data. PURE."""
    import index_allocation
    actual = index_allocation.weights(funds)
    targets = settings.get("targets") or {}
    rows = []
    for t, f in funds.items():
        tg = targets.get(t)
        rows.append({"ticker": t, "light": lights.get(t), "weight_pct": actual.get(t, 0.0),
                     "target_pct": tg, "gap_pct": round(tg - actual.get(t, 0.0), 2) if tg else None,
                     "blocks": int(f.get("blocks_owned") or 0), "price": f.get("price"),
                     "block_cost": f.get("block_cost")})
    rows.sort(key=lambda r: (-(r["gap_pct"] if r["gap_pct"] is not None else -1e9), r["ticker"]))

    fund = entry.get("fund")
    price = (funds.get(fund) or {}).get("price") if fund else None
    per = round(float(price) * LOT, 2) if price else None
    secured = int((spendable or 0) // per) if per else 0
    next_dollar = {"fund": fund, "skipped_red": entry.get("skipped") or [], "all_red": entry.get("all_red"),
                   "cash_per_contract": per, "spendable": spendable, "contracts": secured,
                   "short_by": round(per - (spendable or 0), 2) if (per and not secured) else None}

    counts = field.get("counts") or {}
    checklist = []
    if next_dollar["all_red"]:
        checklist.append({"id": "put", "label": "Sell a put", "state": "skip",
                          "detail": "Every fund is red — the cash waits."})
    elif secured:
        checklist.append({"id": "put", "label": f"Sell the {fund} put in the Seed bed", "state": "todo",
                          "detail": f"Your cash secures {secured} contract{'s' if secured > 1 else ''}."})
    else:
        checklist.append({"id": "put", "label": "Sell a put", "state": "done" if puts_this_week else "wait",
                          "detail": (f"{puts_this_week} sold this week." if puts_this_week else
                                     f"${next_dollar['short_by']:,.0f} more cash for a {fund} contract."
                                     if next_dollar["short_by"] and fund else "Waiting on cash.")})
    empty = int(counts.get("empty") or 0)
    checklist.append({"id": "first_calls", "label": "Plant first calls on new blocks",
                      "state": "todo" if empty else "done",
                      "detail": f"{empty} block{'s' if empty != 1 else ''} without a call." if empty
                      else "Every block that should carry a call has one."})
    due = int(counts.get("ready") or 0) + int(counts.get("frost") or 0) + int(counts.get("storm") or 0)
    checklist.append({"id": "rolls", "label": "Roll due calls", "state": "todo" if due else "done",
                      "detail": (f"{due} call{'s' if due != 1 else ''} due (auto-roll takes credit rolls)."
                                 if due else "Nothing due.")})
    letgo = int(counts.get("letgo") or 0)
    if letgo:
        checklist.append({"id": "letgo", "label": "Red calls being let go", "state": "info",
                          "detail": f"{letgo} — nothing to do; confirm the called-away card when it comes."})
    checklist.append({"id": "inbox", "label": "Clear the 📬 inbox", "state": "todo" if inbox else "done",
                      "detail": f"{inbox} card{'s' if inbox != 1 else ''} waiting." if inbox else "Empty."})
    if today.day <= 7:
        checklist.append({"id": "review", "label": "Monthly review (10 min)", "state": "todo",
                          "detail": "Weights vs targets, time value vs ~0.5%/week, upside given away vs earned."})
    return {"authority": "none", "funds": rows, "next_dollar": next_dollar, "targets_set": bool(targets),
            "mode": settings.get("mode"), "open_puts": open_puts, "checklist": checklist,
            "rules": rules_in_force()}
