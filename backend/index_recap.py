"""Saturday recap — the flywheel's week in one push and one 📬 card (display only,
ZERO authority; never imported by the decision path — guarded in test_game).

Built from the scoreboard twice: as of the Friday that closed the week and as of
the Friday before it (the execution log cut at that date). The difference is the
week:
  * premium earned — flywheel put premium (net) and realized covered calls;
  * blocks gained — each 100-share block that completed this week;
  * % of each fund's blocks paid by premium, and how far it moved;
  * free shares (all premium ÷ today's price) and the change;
  * Monday's move — the Cash stage of the flywheel: sell N puts of the next
    block's fund, or how much more cash one contract needs.

Sent once per account per week (Saturday from 9:00 ET); the latest recap is
kept in metadata so the Freedom inbox shows it through Monday.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import logging_handler as log

KEY = "index_weekly_recap"
CARD_DAYS = 3                 # Saturday → Monday


def week_of(today: date) -> tuple[date, date]:
    """(Monday, Friday) of the week a Saturday/Sunday recap covers — the latest
    full trading week ending on or before ``today``."""
    friday = today - timedelta(days=(today.weekday() - 4) % 7)
    return friday - timedelta(days=4), friday


def _cut(state: dict, through: date) -> dict:
    """The log as it stood at the end of ``through`` (state otherwise unchanged)."""
    import index_scoreboard
    # The scoreboard's own clock (an assignment counts on its assignment date, a
    # dividend on its pay date), so the cut and the blocks agree.
    keep = []
    for e in state.get("executions") or []:
        d = index_scoreboard._when(e) or index_scoreboard._day(e.get("date"))
        if d is None or d <= through:
            keep.append(e)
    return {**state, "executions": keep}


def _fund_paid(sb: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for b in sb.get("blocks") or []:
        if not b.get("held"):
            continue
        f = out.setdefault(b["ticker"], {"cost": 0.0, "premium": 0.0, "blocks": 0})
        f["cost"] += b["cost"] or 0.0
        f["premium"] += b["premium"] or 0.0
        f["blocks"] += 1
    for f in out.values():
        f["paid_pct"] = round(f["premium"] / f["cost"] * 100, 2) if f["cost"] else None
    return out


def recap(now_sb: dict, prior_sb: dict, cash_stage: dict | None, week: tuple[date, date]) -> dict:
    """The week as the difference of two scoreboards. PURE."""
    t1, t0 = now_sb.get("totals") or {}, prior_sb.get("totals") or {}
    d = lambda k: round((t1.get(k) or 0.0) - (t0.get(k) or 0.0), 2)  # noqa: E731
    seen = {(b["ticker"], b["n"]) for b in prior_sb.get("blocks") or []}
    new_blocks = [{"ticker": b["ticker"], "n": b["n"], "how": b["how"], "complete": b["complete"]}
                  for b in now_sb.get("blocks") or [] if (b["ticker"], b["n"]) not in seen]
    p1, p0 = _fund_paid(now_sb), _fund_paid(prior_sb)
    funds = []
    for t in sorted(p1):
        was = (p0.get(t) or {}).get("paid_pct")
        now = p1[t]["paid_pct"]
        funds.append({"ticker": t, "blocks": p1[t]["blocks"], "paid_pct": now,
                      "change_pts": round(now - was, 2) if now is not None and was is not None else None})
    cash = cash_stage or {}
    a = cash.get("action")
    monday = ({"label": a["label"], "fund": cash.get("fund"), "contracts": cash.get("contracts")} if a else
              {"label": cash.get("note") or "Nothing to start Monday — the wheel is turning.",
               "fund": cash.get("fund"), "contracts": 0})
    out = {
        "authority": "display",
        "week": {"from": week[0].isoformat(), "to": week[1].isoformat()},
        "premium": {"puts": d("put_premium"), "calls": d("call_premium"), "total": d("premium")},
        "blocks_gained": new_blocks,
        "blocks_total": t1.get("blocks_done") or 0,
        "funds": funds,
        "free_shares": t1.get("free_shares"), "free_shares_change": d("free_shares"),
        "monday": monday,
    }
    out["lines"] = lines(out)
    return out


def lines(r: dict) -> list[str]:
    p = r["premium"]
    out = [f"💰 ${p['total']:,.0f} premium this week (puts ${p['puts']:,.0f} · calls ${p['calls']:,.0f})"]
    g = r["blocks_gained"]
    out.append(f"🧱 +{len(g)} block{'s' if len(g) != 1 else ''} — "
               + ", ".join(f"{b['ticker']} #{b['n']}{' (from a put)' if b['how'] == 'assigned' else ''}" for b in g)
               if g else f"🧱 No new block this week ({r['blocks_total']} total)")
    for f in r["funds"]:
        ch = f["change_pts"]
        out.append(f"📈 {f['ticker']}: {f['paid_pct'] or 0:.1f}% of {f['blocks']} block{'s' if f['blocks'] != 1 else ''} "
                   f"paid by premium" + (f" ({'+' if ch >= 0 else ''}{ch:.1f} pts)" if ch else ""))
    if r.get("free_shares") is not None:
        out.append(f"🎁 {r['free_shares']:.1f} free shares"
                   + (f" (+{r['free_shares_change']:.1f})" if r.get("free_shares_change") else ""))
    out.append(f"➡️ Monday: {r['monday']['label']}")
    return out


def build(state: dict | None = None, today: date | None = None) -> dict:
    """This account's recap for the latest full week."""
    import game
    import index_scoreboard
    state = state if state is not None else log.load_state()
    today = today or date.today()
    week = week_of(today)
    view = game.view(state, today)
    now_sb = view.get("scoreboard") or {}
    tickers = {b["ticker"] for b in now_sb.get("blocks") or []} | {f["ticker"] for f in now_sb.get("funds") or []}
    prices = {f["ticker"]: f.get("price") for f in now_sb.get("funds") or [] if f.get("price")}
    try:
        import fund_deck
        tickers |= {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    except Exception:  # noqa: BLE001
        pass
    # Both sides cut at a Friday: the week is exactly Monday..Friday.
    now_sb = index_scoreboard.scoreboard(_cut(state, week[1]), tickers, prices, week[1])
    prior = index_scoreboard.scoreboard(_cut(state, week[0] - timedelta(days=1)), tickers, prices, week[0])
    cash = ((view.get("flywheel") or {}).get("stages") or {}).get("cash")
    return recap(now_sb, prior, cash, week)


def send_if_due(now: datetime) -> dict | None:
    """Saturday from 9:00 ET: build, store and push the recap once per week."""
    if now.weekday() != 5 or now.hour < 9:
        return None
    state = log.load_state()
    week = week_of(now.date())
    if ((state.get("metadata") or {}).get(KEY) or {}).get("week", {}).get("to") == week[1].isoformat():
        return None
    r = build(state, now.date())
    r["sent_at"] = now.isoformat()
    log.mutate_state(lambda st: st.setdefault("metadata", {}).__setitem__(KEY, r))
    try:
        import alerts
        import notifier
        notifier.dispatch([{"type": "INDEX_WEEKLY_RECAP", "severity": "MEDIUM", "ticker": None,
                            "message": f"Your week: ${r['premium']['total']:,.0f} premium, "
                                       f"+{len(r['blocks_gained'])} block{'s' if len(r['blocks_gained']) != 1 else ''}",
                            "action": "\n".join(r["lines"][1:]), "action_url": "/?tab=Freedom"}],
                          alerts.get_settings(state))
    except Exception as e:  # noqa: BLE001 — the stored card still shows it
        log.logger.warning("weekly recap push failed: %s", e)
    return r


def card(state: dict, today: date) -> dict | None:
    """The 📬 card for the latest recap, Saturday through Monday."""
    r = (state.get("metadata") or {}).get(KEY)
    if not r:
        return None
    try:
        to = date.fromisoformat(r["week"]["to"])
    except (KeyError, ValueError):
        return None
    if not (0 <= (today - to).days <= CARD_DAYS):
        return None
    return {"id": f"recap-{r['week']['to']}", "kind": "recap", "urgent": False,
            "title": f"Your week: ${r['premium']['total']:,.0f} premium, +{len(r['blocks_gained'])} "
                     f"block{'s' if len(r['blocks_gained']) != 1 else ''}",
            "body": " · ".join(r["lines"][1:]),
            "lines": r["lines"][1:],
            "cta": {"type": "scene", "scene": "farm", "label": "Open the Farm"}}
