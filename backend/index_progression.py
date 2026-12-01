"""Game progression — XP, levels, weekly quests and the badge collection.

Like the achievements, everything here is REPLAYED from the log on every read and
never stored: a correction or reversal changes it automatically, and nothing can
be hand-edited. Zero authority — it decides nothing.

DESIGN RULE: points reward only behaviour the strategy wants — saving (paydays),
building blocks, collecting income (calls + dividends), rolling for credits and
leaving the reserve alone. Selling, swapping, trade count and roll-up debits earn
NOTHING, so the game can never nudge toward churn or risk.

XP (each source is a ledger fact):
  * +500 per block completed, +250 for the first block in a new fund
  * +1 per $10 contributed
  * +1 per $1 of realized call income (net, positive closes only)
  * +2 per $1 of dividends received
  * +25 per roll that netted a credit
  * +10 per week without drawing on the roll-up reserve (since the first call)
  * milestones: half-nut +2,000, quit-safe +5,000, Out of the Rat Race +10,000
  * weekly quest bonuses (below)
Levels: level L needs 250 x L x (L + 1) total XP.

WEEKLY QUESTS (the current ISO week; past weeks' completions are bonus XP):
  * Payday — log a contribution (only in weeks that hold the 15th or month-end)
  * Builder — buy shares toward a block
  * Collector — earn call income or a dividend
  * Steady hands — no reserve draw (only once you're writing calls)
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT

XP = {"block": 500, "first_fund_block": 250, "per_10_contributed": 1, "per_call_dollar": 1,
      "per_dividend_dollar": 2, "credit_roll": 25, "steady_week": 10,
      "half_nut": 2000, "quit_safe": 5000, "rat_race": 10000,
      "payday_space": 150, "dividend_space": 250, "bonus_to_work": 200}
# A work bonus is "put to work" when index shares are bought within this many days
# after it arrives (Travis gets two a year) — the reward is for investing it.
BONUS_TO_WORK_DAYS = 14
QUESTS = (
    {"id": "payday", "title": "Payday", "goal": "Log this payday's contribution", "xp": 50},
    {"id": "builder", "title": "Builder", "goal": "Add shares toward your next block", "xp": 75},
    {"id": "collector", "title": "Collector", "goal": "Earn call income or a dividend", "xp": 50},
    {"id": "steady", "title": "Steady hands", "goal": "Don't touch the roll-up reserve", "xp": 25},
)
TITLES = ((1, "Paycheck Player"), (5, "Block Builder"), (10, "Income Engineer"),
          (15, "Cashflow Captain"), (20, "Freedom Seeker"), (30, "Free Agent"))


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _wk(d: date) -> tuple[int, int]:
    return d.isocalendar()[:2]


# --- Board special spaces (Travis, 2026-12-01) --------------------------------------
# Every 3rd block is a PAYDAY space and every 5th a DIVIDEND BONUS space (15, 30…
# are both). A space's bonus is COLLECTED only when real money built it:
#   payday   — a contribution was logged in the 14 days up to the block's completion
#              (one paycheck cycle: the 15th and month-end);
#   dividend — an index fund paid a dividend in the 90 days up to it (one quarter).
# Otherwise it's MISSED (no XP). Both reward saving and income, never trading.
PAYDAY_EVERY = 3
DIVIDEND_EVERY = 5
PAYDAY_WINDOW_DAYS = 14
DIVIDEND_WINDOW_DAYS = 90


def special_kinds(block_number: int) -> list[str]:
    out = []
    if block_number > 0 and block_number % PAYDAY_EVERY == 0:
        out.append("payday")
    if block_number > 0 and block_number % DIVIDEND_EVERY == 0:
        out.append("dividend")
    return out


def money_dates(state: dict, tickers) -> dict[str, list[date]]:
    """Dates of contributions and of index-fund dividends (by pay date)."""
    want = {t.upper() for t in tickers}
    gone = {e.get("reverses_id") for e in state.get("executions", [])
            if e.get("action") == "index_entry_reversal"}
    contrib = [_day(e.get("date")) for e in state.get("executions", [])
               if e.get("action") == "contribution" and e.get("id") not in gone
               and not e.get("excluded")]
    divs = [_day(e.get("pay_date") or e.get("date")) for e in log.derived_executions(state)
            if e.get("action") == "dividend_income" and str(e.get("ticker") or "").upper() in want]
    return {"payday": sorted(d for d in contrib if d), "dividend": sorted(d for d in divs if d)}


def special_status(kind: str, completed: date | None, dates: dict[str, list[date]]) -> str:
    """'collected' / 'missed' for a completed block's special space."""
    if completed is None:
        return "missed"
    window = PAYDAY_WINDOW_DAYS if kind == "payday" else DIVIDEND_WINDOW_DAYS
    lo = completed - timedelta(days=window)
    return "collected" if any(lo <= d <= completed for d in dates.get(kind, [])) else "missed"


def level_for(xp: int) -> dict:
    lvl = 0
    while 250 * (lvl + 1) * (lvl + 2) <= xp:
        lvl += 1
    level = lvl + 1
    floor = 250 * lvl * (lvl + 1)
    nxt = 250 * level * (level + 1)
    title = [t for n, t in TITLES if level >= n][-1]
    return {"level": level, "title": title, "xp": xp, "level_floor": floor, "next_level_at": nxt,
            "progress_pct": round((xp - floor) / (nxt - floor) * 100, 1)}


def payday_dates(year: int, month: int) -> list[date]:
    """Travis is paid around the 15th and the 30th (the last day in February). A
    payday on a weekend lands the Friday before."""
    last = (date(year, month, 28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    out = []
    for day in (15, min(30, last.day)):
        d = date(year, month, day)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        out.append(d)
    return out


def _has_payday(week_start: date) -> bool:
    week = {week_start + timedelta(days=i) for i in range(7)}
    months = {(d.year, d.month) for d in week}
    return any(p in week for y, m in months for p in payday_dates(y, m))


def weekly_facts(state: dict, tickers=None) -> dict[tuple, dict]:
    """Per ISO week: contributions, share buys, call income, dividends, credit rolls,
    reserve draws. With ``tickers`` (the deck's index funds), only those funds'
    buys, income and rolls count — the game is about index blocks, like the block
    metrics; contributions always count."""
    want = {t.upper() for t in tickers} if tickers else None
    import rollup_reserve
    facts: dict[tuple, dict] = {}

    def f(d):
        return facts.setdefault(_wk(d), {"contributed": 0.0, "bought": 0, "calls": 0.0,
                                         "dividends": 0.0, "credit_rolls": 0, "draws": 0})
    gone = {e.get("reverses_id") for e in state.get("executions", [])
            if e.get("action") == "index_entry_reversal"}
    for e in state.get("executions", []):
        if e.get("action") == "contribution" and e.get("id") not in gone and not e.get("excluded"):
            d = _day(e.get("date"))
            if d:
                f(d)["contributed"] += float(e.get("amount") or 0)
    for e in log.derived_executions(state):
        a = e.get("action")
        if want is not None and str(e.get("ticker") or "").upper() not in want:
            continue
        d = _day(e.get("pay_date") if a == "dividend_income" else e.get("date"))
        if not d:
            continue
        if a == "buy_shares":
            f(d)["bought"] += int(e.get("qty") or 0)
        elif a == "close_short":
            net = log.close_economics(e)[2]
            if net > 0:
                f(d)["calls"] += net
        elif a == "dividend_income":
            f(d)["dividends"] += float(e.get("amount") or 0)
    for r in (state.get("roll_ledger") or {}).get("rolls", []):
        if want is not None and str(r.get("ticker") or "").upper() not in want:
            continue
        d = _day(r.get("date"))
        if d and r.get("net") is not None and float(r["net"]) >= 0:
            f(d)["credit_rolls"] += 1
    for m in rollup_reserve.replay(state)["moves"]:
        if want is not None and m.get("ticker") and m["ticker"] not in want:
            continue
        d = _day(m["date"])
        if d and m["kind"] == "roll_up_paid":
            f(d)["draws"] += 1
    return facts


def quests_for(week_start: date, facts: dict, writing_calls: bool) -> list[dict]:
    w = facts.get(_wk(week_start), {})
    out = []
    for q in QUESTS:
        if q["id"] == "payday" and not _has_payday(week_start):
            continue
        if q["id"] == "steady" and not writing_calls:
            continue
        done = {"payday": w.get("contributed", 0) > 0, "builder": w.get("bought", 0) > 0,
                "collector": (w.get("calls", 0) + w.get("dividends", 0)) > 0,
                "steady": w.get("draws", 0) == 0}[q["id"]]
        out.append({**q, "done": bool(done)})
    return out


def progression(state: dict, *, achievements: dict, tickers, groups: list[dict] | None = None,
                gauge_pct: float | None = None, today: date | None = None) -> dict:
    """XP, level, this week's quests and the badge collection. PURE given inputs."""
    import index_achievements
    today = today or datetime.now(timezone.utc).date()
    want = {t.upper() for t in tickers}
    facts = weekly_facts(state, want)
    first_call = min((_day(e.get("date")) for e in log.derived_executions(state)
                      if e.get("action") == "sell_short" and _day(e.get("date"))
                      and str(e.get("ticker") or "").upper() in want), default=None)

    # --- XP ledger (every line traceable to a fact) ---
    lines = []
    blocks = index_achievements.block_events(state, tickers)
    for b in blocks:
        lines.append(("block", XP["block"], b["date"]))
        if b["fund_block"] == 1:
            lines.append(("first_fund_block", XP["first_fund_block"], b["date"]))
    tot = {"contributed": 0.0, "calls": 0.0, "dividends": 0.0}
    credit_rolls = steady = 0
    for wk, w in facts.items():
        for k in tot:
            tot[k] += w[k]
        credit_rolls += w["credit_rolls"]
    if first_call:
        wk = first_call - timedelta(days=first_call.weekday())
        while wk <= today:
            if facts.get(_wk(wk), {}).get("draws", 0) == 0:
                steady += 1
            wk += timedelta(weeks=1)
    lines.append(("contributions", int(tot["contributed"] // 10) * XP["per_10_contributed"], None))
    lines.append(("call_income", int(tot["calls"]) * XP["per_call_dollar"], None))
    lines.append(("dividends", int(tot["dividends"]) * XP["per_dividend_dollar"], None))
    lines.append(("credit_rolls", credit_rolls * XP["credit_roll"], None))
    lines.append(("steady_weeks", steady * XP["steady_week"], None))
    for a in achievements.get("achievements", []):
        if a["id"] in ("half_nut", "quit_safe", "rat_race"):
            lines.append((a["id"], XP[a["id"]], a["date"]))

    # Quest bonuses for every completed week before this one.
    start_weeks = [w for w in facts]
    quest_xp = 0
    if start_weeks:
        y, n = min(start_weeks)
        wk = date.fromisocalendar(y, n, 1)
        this_week = today - timedelta(days=today.weekday())
        while wk < this_week:
            calls_on = bool(first_call and wk >= first_call - timedelta(days=first_call.weekday()))
            quest_xp += sum(q["xp"] for q in quests_for(wk, facts, calls_on) if q["done"])
            wk += timedelta(weeks=1)
    lines.append(("quests", quest_xp, None))

    # Bonuses put to work: index shares bought within BONUS_TO_WORK_DAYS of a bonus.
    import index_ledger
    gone = {e.get("reverses_id") for e in state.get("executions", [])
            if e.get("action") == "index_entry_reversal"}
    bonus_days = sorted(_day(e.get("date")) for e in state.get("executions", [])
                        if e.get("action") == "contribution" and e.get("id") not in gone
                        and not e.get("excluded") and index_ledger.contribution_kind(e) == "bonus"
                        and _day(e.get("date")))
    buy_days = [_day(e.get("date")) for e in log.derived_executions(state)
                if e.get("action") == "buy_shares" and str(e.get("ticker") or "").upper() in want]
    bonuses_worked = 0
    for bd in bonus_days:
        if any(d and bd <= d <= bd + timedelta(days=BONUS_TO_WORK_DAYS) for d in buy_days):
            bonuses_worked += 1
            lines.append(("bonus_to_work", XP["bonus_to_work"], bd.isoformat()))

    # Board bonuses: special spaces collected by the blocks actually built.
    dates = money_dates(state, want)
    for b in blocks:
        for kind in special_kinds(b["book_block"]):
            if special_status(kind, _day(b["date"]), dates) == "collected":
                lines.append((f"{kind}_space", XP[f"{kind}_space"], b["date"]))
    xp = int(sum(v for _, v, _ in lines))

    this_week = today - timedelta(days=today.weekday())
    calls_on = bool(first_call and this_week >= first_call - timedelta(days=first_call.weekday()))
    quests = quests_for(this_week, facts, calls_on)

    # --- Badge collection (locked badges show their progress) ---
    n_blocks = blocks[-1]["book_block"] if blocks else 0
    import index_ledger
    owned_groups = set()
    held = index_ledger.owned_shares(state)
    for g in groups or []:
        if any(held.get(f["ticker"], 0) >= LOT for f in g.get("funds", [])):
            owned_groups.add(g.get("key"))
    core_sets = {"sp500", "ndx", "r2k"}
    # Freedom badges keep the best month-end reached (a dip doesn't re-lock them);
    # the caller passes that best figure as ``gauge_pct``.
    best_gauge = max(gauge_pct or 0.0, 0.0)
    streak = achievements.get("streaks", {})
    rr = achievements.get("rat_race", {})
    badges = []

    def badge(bid, name, icon, have, need, group):
        badges.append({"id": bid, "name": name, "icon": icon, "group": group,
                       "progress": min(have, need), "target": need, "unlocked": have >= need})
    for n in (1, 5, 10, 25, 50):
        badge(f"blocks_{n}", f"{n} block{'s' if n > 1 else ''}", "▦", n_blocks, n, "Blocks")
    badge("trifecta", "Index trifecta (S&P + Nasdaq + Russell)", "◆",
          len(owned_groups & core_sets), 3, "Blocks")
    for n in (100, 1000, 10000):
        badge(f"div_{n}", f"${n:,} in dividends", "$", int(tot["dividends"]), n, "Income")
    for n in (1000, 10000, 50000):
        badge(f"calls_{n}", f"${n:,} in call income", "↻", int(tot["calls"]), n, "Income")
    for n in (10, 25, 50, 75, 100):
        badge(f"freedom_{n}", f"{n}% to freedom", "◎", int(best_gauge), n, "Freedom")
    for n in (4, 12, 26):
        badge(f"credit_{n}", f"{n}-week credit-roll streak", "🔥",
              int(streak.get("credit_roll_weeks") or 0), n, "Streaks")
    badge("bonus_1", "Bonus put to work", "🎁", bonuses_worked, 1, "Income")
    badge("bonus_4", "4 bonuses put to work", "🎁", bonuses_worked, 4, "Income")
    badge("rat_race", "Out of the Rat Race", "★", int(rr.get("run") or 0), int(rr.get("needed") or 3),
          "Freedom")

    recent_bonus = next((bd for bd in reversed(bonus_days)
                         if (today - bd).days <= BONUS_TO_WORK_DAYS), None)
    return {"authority": "none", **level_for(xp),
            "bonuses_put_to_work": bonuses_worked,
            "recent_bonus": recent_bonus.isoformat() if recent_bonus else None,
            "xp_lines": [{"source": s, "xp": v, "date": d} for s, v, d in lines if v],
            "quests": quests, "quests_done": sum(q["done"] for q in quests),
            "badges": badges, "badges_unlocked": sum(b["unlocked"] for b in badges),
            "rules": {"xp": XP, "never_rewarded": ["selling", "swaps", "number of trades",
                                                     "roll-up debits"]}}
