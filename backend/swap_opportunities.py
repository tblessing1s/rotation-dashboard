"""Swap opportunities — the Fund Deck's quiet "you could move this block" line.

A swap is Travis MANUALLY selling shares of one deck fund to buy a full lot of
another. This module only FINDS one; it never sells, never queues an order and
feeds no decision. Selling stays a manual act (Travis, 2026-11-30).

A swap is shown only when EVERY rule holds:

1. Tax-light shares — each share sold is from a purchase held MORE than a year
   (long-term) or currently worth less than it cost (a loss).
2. The sale buys at least one full lot of the target — enough to complete
   Travis's next 100-share block of it (a partial holding counts toward it).
3. Cash flow improves — the target's typical monthly income (calls + dividends)
   beats what the sold shares earned, and the gain repays the one-time cost
   (tax + trading cost) within the breakeven window.
4. No call is left uncovered — shares beyond the uncovered ones are sold in whole
   blocks, each with its call bought back (proceeds then = the strike, the share
   above it going to the buy-back).
5. Wash-sale guard for LOSS shares — the target must track a different index, and
   the source must not have been bought in the last 30 days (the page also warns
   that the 30 days after are off-limits). When loss shares are blocked, the
   search retries with long-term shares only.

Income figures are the deck's conservative medians (fund_deck), each fund at its
own call cadence (weekly when it lists weeklies, else monthly). Tax uses the
book's estimate rates; a realized loss is reported but never counted as a credit.
Lots are tracked per purchase and earlier sales are assumed FIFO — Travis picks
the named lots at Schwab (specific-lot ID).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _today() -> date:
    return datetime.now(timezone.utc).date()


# ---------------------------------------------------------------------------
# Tax lots, replayed from the derived executions
# ---------------------------------------------------------------------------
def tax_lots(state: dict) -> dict[str, list[dict]]:
    """Open purchase lots per ticker: [{date, qty, price}] oldest first. Sales,
    assignments and negative equity adjustments consume lots FIFO. A positive
    adjustment opens a lot whose cost is unknown (price None)."""
    execs = sorted(log.derived_executions(state), key=log._history_order_key)
    lots: dict[str, list[dict]] = {}

    def consume(t, q):
        queue = lots.get(t, [])
        while q > 0 and queue:
            take = min(q, queue[0]["qty"])
            queue[0]["qty"] -= take
            q -= take
            if queue[0]["qty"] <= 0:
                queue.pop(0)

    for e in execs:
        t = str(e.get("ticker") or "").upper()
        a = e.get("action")
        if a == "buy_shares":
            q = int(e.get("qty") or 0)
            if q > 0:
                lots.setdefault(t, []).append({
                    "date": str(e.get("date") or "")[:10], "qty": q,
                    "price": float(e["price_per_share"]) if e.get("price_per_share") is not None else None})
        elif a == "put_assigned":
            q = int(e.get("shares_received") or 0)
            if q > 0:
                lots.setdefault(t, []).append({
                    "date": str(e.get("assignment_date") or e.get("date") or "")[:10], "qty": q,
                    "price": float(e["cost_basis_per_share"]) if e.get("cost_basis_per_share") is not None else None})
        elif a in ("sell_shares", "close_shares_assigned"):
            consume(t, int(e.get("qty") or 0))
        elif a == "adjustment" and (e.get("instrument_type") or "").upper() == "EQUITY":
            d = int(round(float(e.get("quantity_delta") or 0)))
            if d > 0:
                lots.setdefault(t, []).append({"date": str(e.get("date") or "")[:10],
                                               "qty": d, "price": None})
            elif d < 0:
                consume(t, -d)
    return {t: q for t, q in lots.items() if q}


def last_buy_date(state: dict, ticker: str) -> date | None:
    days = [_day(e.get("assignment_date") or e.get("date"))
            for e in log.derived_executions(state)
            if str(e.get("ticker") or "").upper() == ticker
            and e.get("action") in ("buy_shares", "put_assigned")]
    days = [d for d in days if d]
    return max(days) if days else None


def itm_call_dates(state: dict, ticker: str) -> list[date]:
    """Dates an in-the-money call was SOLD on this ticker — a deep-ITM covered call
    can suspend the shares' holding period ("unqualified covered call")."""
    out = []
    for e in log.derived_executions(state):
        if (str(e.get("ticker") or "").upper() == ticker and e.get("action") == "sell_short"
                and e.get("stock_price") is not None and e.get("strike") is not None
                and float(e["stock_price"]) > float(e["strike"])):
            d = _day(e.get("date"))
            if d:
                out.append(d)
    return out


def classify_lot(lot: dict, spot: float, today: date) -> str | None:
    """'loss', 'long_term', or None (short-term gain / unknown cost — not tax-light)."""
    if lot.get("price") is None:
        return None
    if spot < lot["price"]:
        return "loss"
    d = _day(lot.get("date"))
    if d and (today - d).days >= config.SWAP_LONG_TERM_DAYS:
        return "long_term"
    return None


# ---------------------------------------------------------------------------
# One candidate swap
# ---------------------------------------------------------------------------
def same_index(a: dict, b: dict) -> bool:
    """Conservative: two funds in the same deck group track the same index unless
    exactly one of them is the group's different-index tax partner."""
    return a["group"] == b["group"] and ((a["role"] == "partner") == (b["role"] == "partner"))


def _fund_income(deed: dict, depth: str) -> dict | None:
    cadence = "weekly" if deed.get("weeklies") else "monthly"
    r = ((deed.get("rent") or {}).get(depth) or {}).get(cadence) or {}
    calls = r.get("calls_per_block_month")
    if calls is None:
        return None
    div = deed.get("dividend_per_block_month")
    return {"cadence": cadence, "calls_per_block_month": float(calls),
            "dividend_per_share_month": (float(div) / LOT) if div is not None else 0.0,
            "dividend_known": div is not None}


def _proceeds(qty: int, spot: float, free: int, strikes: list[float]) -> tuple[float, int] | None:
    """Cash from selling ``qty`` shares when ``free`` are uncovered and the rest
    carry calls at ``strikes`` (one per 100 shares, highest strike closed first).
    Covered shares go in whole blocks; returns (proceeds, calls_closed) or None
    when ``qty`` would split a covered block."""
    if qty <= free:
        return qty * spot, 0
    extra = qty - free
    if extra % LOT:
        return None
    blocks = extra // LOT
    if blocks > len(strikes):
        return None
    cash = free * spot + sum(LOT * min(spot, k) for k in sorted(strikes, reverse=True)[:blocks])
    return cash, blocks


def evaluate(source: dict, target: dict, *, lots: list[dict], held: int, target_held: int,
             call_strikes: list[float], settings: dict, depth: str, today: date,
             last_source_buy: date | None, itm_dates: list[date]) -> dict:
    """Evaluate ONE source -> target swap. PURE. Returns {ok, ...} where ok=False
    carries a plain-English ``why``."""
    s_deed, t_deed = source["deed"], target["deed"]
    out = {"source": s_deed["ticker"], "target": t_deed["ticker"], "ok": False}
    spot, t_price = s_deed.get("price"), t_deed.get("price")
    s_inc, t_inc = _fund_income(s_deed, depth), _fund_income(t_deed, depth)
    if not spot or not t_price or s_inc is None or t_inc is None:
        out["why"] = "not enough price/income history yet"
        return out

    tagged = []
    for lot in lots:
        kind = classify_lot(lot, spot, today)
        if kind:
            tagged.append({**lot, "kind": kind})
    if not tagged:
        out["why"] = "no shares held over a year or at a loss"
        return out

    wash_reason = None
    if any(l["kind"] == "loss" for l in tagged):
        if same_index(source, target):
            wash_reason = f"{t_deed['ticker']} tracks the same index (wash-sale risk on loss shares)"
        elif last_source_buy and (today - last_source_buy).days <= config.SWAP_WASH_SALE_DAYS:
            ok_on = last_source_buy + timedelta(days=config.SWAP_WASH_SALE_DAYS + 1)
            wash_reason = (f"{s_deed['ticker']} was bought {last_source_buy.isoformat()} — loss "
                           f"shares are wash-sale-safe from {ok_on.isoformat()}")
    attempts = [tagged]
    if wash_reason:
        lt_only = [l for l in tagged if l["kind"] == "long_term"]
        attempts = [lt_only] if lt_only else []
    if not attempts:
        out["why"] = wash_reason
        return out

    need = LOT - (target_held % LOT)
    cost_pct = config.SWAP_TRADING_COST_PCT / 100.0
    need_cash = need * t_price * (1 + cost_pct)
    free = max(0, held - LOT * len(call_strikes))

    chosen = None
    for pool in attempts:
        # Loss shares first (biggest loss per share), then long-term with the
        # smallest gain — the least tax for the cash raised.
        pool = sorted(pool, key=lambda l: (l["kind"] != "loss", spot - l["price"]))
        avail = sum(l["qty"] for l in pool)
        for q in range(1, avail + 1):
            got = _proceeds(q, spot, free, call_strikes)
            if got and got[0] * (1 - cost_pct) >= need_cash:
                chosen = (pool, q, got)
                break
        if chosen:
            break
    if not chosen:
        out["why"] = (wash_reason or
                      f"tax-light {s_deed['ticker']} shares can't fund a full {t_deed['ticker']} lot yet "
                      f"(needs about ${need_cash:,.0f})")
        return out

    pool, qty, (proceeds, calls_closed) = chosen
    sell_lots, left, tax, loss, flag_itm = [], qty, 0.0, 0.0, False
    lt_rate = float(settings.get("lt_tax_rate_pct") or 0) / 100.0
    for l in pool:
        if left <= 0:
            break
        take = min(left, l["qty"])
        gain = (spot - l["price"]) * take
        if l["kind"] == "long_term":
            tax += max(gain, 0.0) * lt_rate
            d = _day(l["date"])
            if d and any(x >= d for x in itm_dates):
                flag_itm = True
        else:
            loss += -gain
        sell_lots.append({"date": l["date"], "qty": take, "price": round(l["price"], 2),
                          "kind": l["kind"], "gain": round(gain, 2)})
        left -= take

    trading = (qty * spot + need * t_price) * cost_pct
    lost_blocks = held // LOT - (held - qty) // LOT
    new_blocks = (target_held + need) // LOT - target_held // LOT
    lost = lost_blocks * s_inc["calls_per_block_month"] + qty * s_inc["dividend_per_share_month"]
    gained = new_blocks * t_inc["calls_per_block_month"] + need * t_inc["dividend_per_share_month"]
    gain_mo = gained - lost
    one_time = tax + trading
    breakeven = (0.0 if one_time <= 0 else one_time / gain_mo) if gain_mo > 0 else None
    limit = int(settings.get("swap_breakeven_months") or config.FUND_DECK_DEFAULT_SWAP_BREAKEVEN_MONTHS)

    out.update({
        "sell_qty": qty, "sell_lots": sell_lots, "calls_to_close": calls_closed,
        "buy_qty": need, "proceeds": round(proceeds, 2),
        "leftover_cash": round(proceeds * (1 - cost_pct) - need * t_price * (1 + cost_pct), 2),
        "tax_estimate": round(tax, 2), "loss_realized": round(loss, 2),
        "trading_cost": round(trading, 2), "one_time_cost": round(one_time, 2),
        "income_lost_month": round(lost, 2), "income_gained_month": round(gained, 2),
        "income_change_month": round(gain_mo, 2),
        "breakeven_months": round(breakeven, 1) if breakeven is not None else None,
        "blocks_change": {s_deed["ticker"]: -lost_blocks, t_deed["ticker"]: new_blocks},
        "cadence": {s_deed["ticker"]: s_inc["cadence"], t_deed["ticker"]: t_inc["cadence"]},
        "dividends_known": s_inc["dividend_known"] and t_inc["dividend_known"],
        "same_index": same_index(source, target),
        "used_loss_shares": any(l["kind"] == "loss" for l in sell_lots),
        "holding_period_flag": flag_itm,
        "wash_note": wash_reason,
    })
    if gain_mo <= 0:
        out["why"] = f"{t_deed['ticker']} would not earn more than the {s_deed['ticker']} shares sold"
    elif breakeven is not None and breakeven > limit:
        out["why"] = f"pays back in {breakeven:.0f} months (limit {limit})"
    else:
        out["ok"] = True
    return out


def find(state: dict, groups: list[dict], deeds: dict[str, dict], settings: dict,
         depth: str, today: date | None = None) -> dict:
    """Every qualifying swap from a fund Travis owns to another deck fund, best
    (fastest payback, then biggest income gain) first, plus a one-line reason for
    each owned fund that has none."""
    today = today or _today()
    lots = tax_lots(state)
    funds = {}
    for g in groups:
        for f in g["funds"]:
            if f["ticker"] in deeds:
                funds[f["ticker"]] = {"group": g["key"], "role": f["role"],
                                      "deed": deeds[f["ticker"]]}
    held = {t: sum(l["qty"] for l in q) for t, q in lots.items()}
    found, notes = [], {}
    for s_t, src in funds.items():
        if held.get(s_t, 0) <= 0 or not src["deed"].get("data_ok"):
            continue
        try:
            import executor
            strikes = []
            for leg in executor.replay_short_calls(s_t, state):
                strikes += [float(leg["strike"])] * int(leg.get("contracts") or 0)
        except Exception:  # noqa: BLE001 — unknown calls: treat every share as covered
            strikes = [float("inf")] * (held[s_t] // LOT)
        best_miss = None
        for t_t, tgt in funds.items():
            if t_t == s_t or not tgt["deed"].get("data_ok"):
                continue
            r = evaluate(src, tgt, lots=lots.get(s_t, []), held=held[s_t],
                         target_held=held.get(t_t, 0), call_strikes=strikes,
                         settings=settings, depth=depth, today=today,
                         last_source_buy=last_buy_date(state, s_t),
                         itm_dates=itm_call_dates(state, s_t))
            if r["ok"]:
                found.append(r)
            elif best_miss is None or "pays back" in r.get("why", ""):
                best_miss = r
        if not any(o["source"] == s_t for o in found) and best_miss:
            notes[s_t] = best_miss.get("why")
    found.sort(key=lambda o: (o["breakeven_months"], -o["income_change_month"]))
    return {"opportunities": found, "notes": notes, "depth": depth,
            "as_of": today.isoformat(), "authority": "none"}
