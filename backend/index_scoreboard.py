"""Flywheel scoreboard (#3) — how fast the wheel turns and how much of each block
premium paid for. Display only, ZERO authority (never imported by the decision
path; guarded in test_game), derived on read from the execution log.

A BLOCK is 100 shares of a deck fund. Shares are numbered in the order they
arrived (buys and put assignments, by date): block 1 is shares 1–100 of that
fund, block 2 shares 101–200, and so on. Its COST is what those shares cost (an
assigned block at the strike, as the log keeps it); it is COMPLETE on the day its
100th share arrived. Shares that left (sold / called away) are taken
first-in-first-out, so a block is gone once every one of its shares has left.

PREMIUM attributed to a block:
* PUTS — a flywheel campaign's net premium (premium − commission − buy-back
  debits) rides on the shares its assignment delivered. A campaign that is still
  running is a head start on the fund's next block.
* CALLS — each realized covered call (``close_short``, net of intrinsic the close
  had to cover, the same line as the income statement) is split evenly across the
  fund's blocks held that day.
Dividends are shown beside it but are not premium.

``paid_pct`` = premium / block cost. FREE SHARES = all premium ÷ today's price —
the shares premium has bought outright.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT
ACQUIRE = ("buy_shares", "put_assigned")
DISPOSE = ("sell_shares", "close_shares_assigned")


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _when(e: dict) -> date | None:
    a = e.get("action")
    if a == "put_assigned":
        return _day(e.get("assignment_date") or e.get("date"))
    if a == "dividend_income":
        return _day(e.get("pay_date") or e.get("date"))
    w = log.bucket_datetime(e)
    return w.date() if isinstance(w, datetime) else _day(e.get("date"))


def _weeks(a: date | None, b: date | None) -> float | None:
    return round((b - a).days / 7, 1) if a and b else None


def scoreboard(state: dict, tickers, prices: dict[str, float] | None = None,
               today: date | None = None) -> dict:
    import csp_flywheel
    today = today or datetime.now(timezone.utc).date()
    tickers = {str(t).upper() for t in tickers}
    prices = {str(k).upper(): v for k, v in (prices or {}).items()}
    execs = sorted(log.derived_executions(state), key=log._history_order_key)
    melt = log.intrinsic_melt_by_close(execs)

    # Flywheel campaigns -> put premium on the assignment, head start otherwise.
    camps = csp_flywheel.campaigns(execs, tickers)
    by_assign: dict[tuple, dict] = {}
    head_start: dict[str, dict] = {}
    for c in camps:
        if c["status"] == "assigned":
            last = c["puts"][-1]
            by_assign[(c["ticker"], round(float(last["strike"]), 4), str(last["expiration"]))] = c
        elif c["puts"]:
            head_start[c["ticker"]] = {"net_premium": c["net_premium"], "puts": len(c["puts"]),
                                       "started": c["started"]}

    funds: dict[str, dict] = {t: {"lots": [], "out": [], "calls": [], "divs": 0.0} for t in tickers}
    for i, e in enumerate(execs):
        t = str(e.get("ticker") or "").upper()
        if t not in funds:
            continue
        a, d = e.get("action"), _when(e)
        if not d:
            continue
        f = funds[t]
        if a == "buy_shares":
            q = int(e.get("qty") or 0)
            if q > 0:
                f["lots"].append({"date": d, "qty": q, "price": float(e.get("price_per_share") or 0),
                                  "how": "bought", "put_premium": 0.0, "since": d})
        elif a == "put_assigned":
            q = int(e.get("shares_received") or 0)
            c = by_assign.get((t, round(float(e.get("strike") or 0), 4), str(e.get("expiration"))))
            if q > 0:
                f["lots"].append({"date": d, "qty": q, "price": float(e.get("cost_basis_per_share")
                                                                       or e.get("strike") or 0),
                                  "how": "assigned", "put_premium": c["net_premium"] if c else 0.0,
                                  "since": min(_day(c["started"]) or d, d) if c else d,
                                  "puts": len(c["puts"]) if c else 0})
        elif a in DISPOSE:
            q = int(e.get("qty") or e.get("shares") or 0)
            if q > 0:
                f["out"].append((d, q))
        elif a == "close_short":
            amt = log.close_economics(e)[2] - melt.get(i, 0.0)
            f["calls"].append((d, amt))
        elif a == "dividend_income":
            f["divs"] += float(e.get("amount") or 0)

    blocks: list[dict] = []
    totals = {"put_premium": 0.0, "call_premium": 0.0, "dividends": 0.0, "free_shares": 0.0}
    per_fund = []
    for t in sorted(funds):
        f = funds[t]
        f["lots"].sort(key=lambda x: x["date"])
        # Share ranges -> blocks.
        fb: list[dict] = []
        pos = 0
        for lot in f["lots"]:
            left = lot["qty"]
            while left > 0:
                idx = pos // LOT
                take = min(left, LOT - pos % LOT)
                if idx == len(fb):
                    fb.append({"ticker": t, "n": idx + 1, "cost": 0.0, "put_premium": 0.0,
                               "shares": 0, "start": lot["since"], "complete": None, "how": set(),
                               "puts": 0})
                b = fb[idx]
                b["cost"] += take * lot["price"]
                b["put_premium"] += lot["put_premium"] * take / lot["qty"]
                b["shares"] += take
                b["start"] = min(b["start"], lot["since"])
                b["how"].add(lot["how"])
                b["puts"] = max(b["puts"], lot.get("puts", 0))
                if b["shares"] == LOT:
                    b["complete"] = lot["date"]
                left -= take
                pos += take
        # Shares out, first-in-first-out -> the day each block was fully gone.
        gone_through = 0
        for d, q in sorted(f["out"]):
            gone_through += q
            for b in fb:
                if b["complete"] and b.get("gone") is None and gone_through >= b["n"] * LOT:
                    b["gone"] = d
        full = [b for b in fb if b["complete"]]
        # Calls split across the blocks held that day.
        loose = 0.0
        for d, amt in f["calls"]:
            held = [b for b in full if b["complete"] <= d and (b.get("gone") is None or b["gone"] > d)]
            if not held:
                loose += amt
                continue
            for b in held:
                b["call_premium"] = b.get("call_premium", 0.0) + amt / len(held)
        prev = None
        for b in full:
            prem = b["put_premium"] + b.get("call_premium", 0.0)
            how = "assigned" if b["how"] == {"assigned"} else "bought" if b["how"] == {"bought"} else "mixed"
            row = {"ticker": t, "n": b["n"], "how": how, "complete": b["complete"].isoformat(),
                   "cost": round(b["cost"], 2), "put_premium": round(b["put_premium"], 2),
                   "call_premium": round(b.get("call_premium", 0.0), 2), "premium": round(prem, 2),
                   "paid_pct": round(prem / b["cost"] * 100, 1) if b["cost"] else None,
                   "weeks_to_build": _weeks(b["start"], b["complete"]),
                   "weeks_since_last": _weeks(prev, b["complete"]),
                   "puts_sold": b["puts"], "held": b.get("gone") is None,
                   "weeks_held": _weeks(b["complete"], b.get("gone") or today)}
            prev = b["complete"]
            blocks.append(row)
        put_all = sum(c["net_premium"] for c in camps if c["ticker"] == t)
        call_all = sum(a for _, a in f["calls"])
        px = prices.get(t)
        free = (put_all + call_all) / px if px else None
        partial = fb[-1] if fb and not fb[-1]["complete"] else None
        hs = head_start.get(t)
        per_fund.append({
            "ticker": t, "blocks": sum(1 for b in full if b.get("gone") is None),
            "put_premium": round(put_all, 2), "call_premium": round(call_all, 2),
            "unattributed_calls": round(loose, 2), "dividends": round(f["divs"], 2),
            "free_shares": round(free, 2) if free is not None else None, "price": px,
            "next_block": {"shares": partial["shares"] if partial else 0,
                           "head_start": hs["net_premium"] if hs else 0.0,
                           "puts_so_far": hs["puts"] if hs else 0} if (partial or hs) else None})
        totals["put_premium"] += put_all
        totals["call_premium"] += call_all
        totals["dividends"] += f["divs"]
        if free is not None:
            totals["free_shares"] += free

    blocks.sort(key=lambda b: (b["complete"], b["ticker"], b["n"]))
    done = sorted(_day(b["complete"]) for b in blocks)
    gaps = [(b - a).days / 7 for a, b in zip(done, done[1:])]
    recent = gaps[-4:]
    paid = [b["paid_pct"] for b in blocks if b["paid_pct"] is not None and b["held"]]
    premium = totals["put_premium"] + totals["call_premium"]
    return {
        "authority": "display",
        "blocks": blocks,
        "funds": [f for f in per_fund if f["blocks"] or f["put_premium"] or f["call_premium"] or f["next_block"]],
        "totals": {
            "premium": round(premium, 2),
            "put_premium": round(totals["put_premium"], 2),
            "call_premium": round(totals["call_premium"], 2),
            "dividends": round(totals["dividends"], 2),
            "free_shares": round(totals["free_shares"], 2),
            "blocks_done": len(blocks),
            "avg_paid_pct": round(sum(paid) / len(paid), 1) if paid else None,
            "weeks_per_block": round(sum(gaps) / len(gaps), 1) if gaps else None,
            "weeks_per_block_recent": round(sum(recent) / len(recent), 1) if recent else None,
            "assigned_blocks": sum(1 for b in blocks if b["how"] == "assigned"),
        },
        "weekly": weekly(camps, [(d, a) for f in funds.values() for d, a in f["calls"]],
                         [_day(b["complete"]) for b in blocks], today),
        "note": "Premium = flywheel put premium (net) + realized covered calls (net of intrinsic "
                "covered). Dividends are shown beside it, not counted as premium.",
    }


WEEKS_SHOWN = 16


def weekly(camps: list[dict], calls: list[tuple], block_days: list, today: date,
           n: int = WEEKS_SHOWN) -> list[dict]:
    """Premium per week (Monday-keyed), the same lines as the totals: each flywheel
    put's premium − commission on the day it opened, its buy-back debit on the day
    it closed; each realized covered call on its day. Plus the blocks completed
    that week and a trailing 4-week average of the total. PURE."""
    from datetime import timedelta
    monday = lambda d: d - timedelta(days=d.weekday())  # noqa: E731
    this = monday(today)
    weeks = [this - timedelta(weeks=k) for k in range(n - 1, -1, -1)]
    row = {w: {"puts": 0.0, "calls": 0.0, "blocks": 0} for w in weeks}
    for c in camps:
        for p in c.get("puts") or []:
            d = _day(p.get("opened"))
            if d and monday(d) in row:
                row[monday(d)]["puts"] += float(p.get("premium") or 0) - float(p.get("commission") or 0)
            d2 = _day(p.get("closed"))
            if d2 and p.get("debit") and monday(d2) in row:
                row[monday(d2)]["puts"] -= float(p["debit"])
    for d, amt in calls:
        if d and monday(d) in row:
            row[monday(d)]["calls"] += float(amt)
    for d in block_days:
        if d and monday(d) in row:
            row[monday(d)]["blocks"] += 1
    out, totals = [], []
    for w in weeks:
        r = row[w]
        tot = r["puts"] + r["calls"]
        totals.append(tot)
        last4 = totals[-4:]
        out.append({"week": w.isoformat(), "puts": round(r["puts"], 2), "calls": round(r["calls"], 2),
                    "total": round(tot, 2), "blocks": r["blocks"],
                    "avg4": round(sum(last4) / len(last4), 2), "current": w == this})
    return out
