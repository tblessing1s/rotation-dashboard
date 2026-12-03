"""Game achievements (index-accumulation Step 7) — REPLAYED from the log, never
stored as flags.

Every call rebuilds the list from the derived executions, so replaying twice gives
the same answer, and a compensating event (a ``txn_correction``, a reversal, an
excluded fill) revokes an achievement simply by changing the history it is derived
from. Nothing here is written anywhere.

* Blocks — the first block ever, every new block (#2, #3, …), and the first block in
  each fund. A block counts when a fund's replayed share count first reaches a new
  multiple of 100.
* Puts (the CSP flywheel) — the first cash-secured put sold, and every assignment
  (a put that bought shares at your price).
* Half-nut ($2,150/mo) and quit-safe ($7,500/mo) — the first month-end whose
  CONSERVATIVE passive income reached each line.
* Streaks (current, in weeks) — consecutive weeks in which every roll netted a
  credit (and there was at least one), and weeks without drawing on the roll-up
  reserve (since the first call).
* OUT OF THE RAT RACE — conservative passive income at or above the grossed-up
  freedom target at ``RAT_RACE_MONTHS`` consecutive month-ends. It uses the
  conservative per-block rates only — never a best week, a mean or unrealized
  premium. A month below the line resets the streak.

Month-end passive income = sum over deck funds of (whole blocks held at that
month-end x today's conservative monthly income per block). Past months are
valued at today's per-block rates — the number the gauge already trusts — so the
history moves only when blocks are added or removed.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT
RAT_RACE_MONTHS = 3           # PROPOSED_DEFAULT (spec)


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _month_end(y: int, m: int) -> date:
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def block_events(state: dict, tickers) -> list[dict]:
    """Every time a deck fund's whole-block count rose to a new high, in order."""
    import index_metrics
    tickers = {t.upper() for t in tickers}
    out, best, total_best = [], {}, 0
    events = index_metrics.share_events(state)
    merged = sorted(((d, t, delta) for t, evs in events.items() if t in tickers
                     for d, delta in evs), key=lambda x: x[0])
    held: dict[str, int] = {}
    for d, t, delta in merged:
        held[t] = max(0, held.get(t, 0) + delta)
        blocks = held[t] // LOT
        while blocks > best.get(t, 0):
            best[t] = best.get(t, 0) + 1
            total_best += 1                     # blocks ever built, in order
            out.append({"date": d.isoformat(), "ticker": t, "fund_block": best[t],
                        "book_block": total_best})
    return out


def monthly_passive(state: dict, per_block_monthly: dict[str, float | None],
                    today: date) -> list[dict]:
    """[{month, passive}] from the first index block's month through this month."""
    import index_metrics
    events = {t: e for t, e in index_metrics.share_events(state).items() if t in per_block_monthly}
    firsts = [evs[0][0] for evs in events.values() if evs]
    if not firsts:
        return []
    y, m = min(firsts).year, min(firsts).month
    rows = []
    while (y, m) <= (today.year, today.month):
        end = min(_month_end(y, m), today)
        passive = 0.0
        for t, evs in events.items():
            rate = per_block_monthly.get(t)
            if rate:
                passive += index_metrics.blocks_on(evs, end) * rate
        rows.append({"month": f"{y}-{m:02d}", "passive": round(passive, 2), "complete": end < today})
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return rows


def streaks(state: dict, today: date) -> dict:
    """Current credit-roll streak and weeks-without-reserve-draw streak, in weeks."""
    import rollup_reserve
    rolls = (state.get("roll_ledger") or {}).get("rolls", [])
    week_net: dict[tuple, list[float]] = {}
    for r in rolls:
        d = _day(r.get("date"))
        if d and r.get("net") is not None:
            week_net.setdefault(d.isocalendar()[:2], []).append(float(r["net"]))
    credit = 0
    wk = today - timedelta(days=today.weekday())
    # The current week counts only once it has a roll; otherwise start last week.
    if today.isocalendar()[:2] not in week_net:
        wk -= timedelta(weeks=1)
    while True:
        nets = week_net.get(wk.isocalendar()[:2])
        if not nets or any(n < 0 for n in nets):
            break
        credit += 1
        wk -= timedelta(weeks=1)

    draws = {(_day(m["date"]).isocalendar()[:2]) for m in rollup_reserve.replay(state)["moves"]
             if m["kind"] == "roll_up_paid" and _day(m["date"])}
    first_call = min((_day(e.get("date")) for e in log.derived_executions(state)
                      if e.get("action") == "sell_short" and _day(e.get("date"))), default=None)
    no_draw = 0
    if first_call:
        wk = today - timedelta(days=today.weekday())
        while wk >= first_call - timedelta(days=first_call.weekday()):
            if wk.isocalendar()[:2] in draws:
                break
            no_draw += 1
            wk -= timedelta(weeks=1)
    return {"credit_roll_weeks": credit, "no_reserve_draw_weeks": no_draw}


def rat_race(months: list[dict], target: float | None) -> dict:
    """Out of the Rat Race: the conservative passive line at or above ``target`` for
    RAT_RACE_MONTHS consecutive COMPLETED months (the current month counts once it
    ends). Returns the current run and when it was first unlocked, if ever."""
    if not target:
        return {"unlocked": False, "run": 0, "needed": RAT_RACE_MONTHS, "since": None}
    run, since, first = 0, None, None
    for r in [m for m in months if m["complete"]]:
        if r["passive"] >= target:
            run += 1
            since = since or r["month"]
            if run >= RAT_RACE_MONTHS and first is None:
                first = r["month"]
        else:
            run, since = 0, None
    return {"unlocked": run >= RAT_RACE_MONTHS, "run": run, "needed": RAT_RACE_MONTHS,
            "first_unlocked": first, "since": since}


def achievements(state: dict, *, tickers, per_block_monthly: dict[str, float | None],
                 gross_target: float | None, today: date | None = None) -> dict:
    """The full list, rebuilt from history. PURE given its inputs."""
    today = today or datetime.now(timezone.utc).date()
    out = []
    blocks = block_events(state, tickers)
    seen_funds = set()
    for b in blocks:
        if b["book_block"] == 1 and not any(a["id"] == "first_block" for a in out):
            out.append({"id": "first_block", "title": "First block!", "date": b["date"],
                        "detail": f"100 shares of {b['ticker']} — your first calls can start."})
        elif b["book_block"] > 1:
            out.append({"id": f"block_{b['book_block']}", "title": f"Block #{b['book_block']}",
                        "date": b["date"], "detail": f"{b['ticker']} block {b['fund_block']}."})
        if b["ticker"] not in seen_funds:
            seen_funds.add(b["ticker"])
            out.append({"id": f"first_{b['ticker']}", "title": f"First {b['ticker']} block",
                        "date": b["date"], "detail": f"{b['ticker']} joins your portfolio."})
    import index_progression
    legs = sorted(index_progression.put_legs(state, tickers), key=lambda p: str(p.get("opened") or ""))
    if legs:
        p = legs[0]
        out.append({"id": "first_put", "title": "First put sold!", "date": p["opened"],
                    "detail": f"{p['ticker']} ${p['strike']:g} put — your cash is working for shares."})
    for p in sorted((p for p in legs if p["outcome"] == "assigned"), key=lambda p: str(p.get("closed") or "")):
        n = int(p.get("shares") or p["contracts"] * LOT)
        out.append({"id": f"assigned_{p['ticker']}_{p['closed']}_{p['strike']:g}", "title": "Put assigned!",
                    "date": p["closed"], "kind": "put",
                    "detail": f"{n} {p['ticker']} shares bought at ${p['strike']:g}, paid for partly by premium."})
    months = monthly_passive(state, per_block_monthly, today)
    for key, line, title in (("half_nut", config.MILESTONE_HALF_NUT, "Half-nut"),
                             ("quit_safe", config.MILESTONE_QUIT_SAFE, "Quit-safe")):
        hit = next((m for m in months if m["passive"] >= line), None)
        if hit:
            out.append({"id": key, "title": f"{title} reached", "date": hit["month"],
                        "detail": f"${line:,.0f}/mo of conservative passive income."})
    rr = rat_race(months, gross_target)
    if rr["unlocked"]:
        out.append({"id": "rat_race", "title": "Out of the Rat Race!", "date": rr["first_unlocked"],
                    "detail": f"{RAT_RACE_MONTHS} months in a row at your freedom number."})
    return {"authority": "none", "achievements": out, "streaks": streaks(state, today),
            "rat_race": rr, "monthly_passive": months[-12:],
            "blocks_total": blocks[-1]["book_block"] if blocks else 0}
