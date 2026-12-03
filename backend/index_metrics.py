"""Index-accumulation block metrics (Phase 1, Step 3) — SHADOW, ZERO AUTHORITY.

Every number is derived on read from the execution log (the derived theta and
dividend ledgers, the replayed share count, the contribution events) plus the
Fund Deck's model, and is never persisted. Nothing here gates, ranks, places or
alerts; it feeds a debug page until Travis has checked it against his broker
statements (rollout: ~14 days in shadow).

Per fund:
* blocks_owned = floor(shares / 100); shares and dollars to the next block at the
  latest quote.
* conservative weekly call income per block — the REALIZED median once the fund
  has ``config.CAPACITY_MIN_OBS`` weeks of block-holding history, measured over
  the fund's own call cycle (weekly, or 4-week buckets for a monthly-call fund, so
  lumpy monthly income isn't read as zero weeks); before that, the Fund Deck's
  MODEL median at the current light's strike depth, labelled "estimated".
* monthly dividend per block — trailing-12-month booked dividends per share x 100
  / 12 once a year of dividends is on the log, else the quoted yield.
* monthly per block = weekly x ``config.WEEKS_PER_MONTH`` (365/7/12) + dividend.

Book-wide:
* conservative_monthly_passive = sum over funds of blocks x monthly per block
  (whole blocks only — the conservative reading) + PUT INCOME: the flywheel's
  cash-secured put premium (net of commissions and buy-backs), the trailing
  ``INFLOW_WEEKS`` average x weeks per month (Travis 2026-12-03: "can this entire
  freedom include CSP"). It needs no blocks, so it counts from the first put.
* weekly realized extrinsic (this week, trailing average, per block).
* weekly_inflow = trailing ``INFLOW_WEEKS`` average of realized extrinsic +
  dividends + contributions (the cash that can build blocks).
* the next-block target (cashflow-only, Travis 2026-11-30: best monthly income per
  dollar of block cost), its ETA in weeks, and the freedom gauge against the
  grossed-up after-tax target.
"""
from __future__ import annotations

import math
import statistics
from datetime import date, datetime, timedelta, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT
INFLOW_WEEKS = 8          # PROPOSED_DEFAULT (spec: trailing 8-week average)
REALIZED_WINDOW_WEEKS = 52


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _week_key(d: date) -> str:
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Replays from the log
# ---------------------------------------------------------------------------
def share_events(state: dict) -> dict[str, list[tuple[date, int]]]:
    """Dated share-count changes per ticker (the same event set as
    fund_deck.owned_shares), oldest first."""
    out: dict[str, list[tuple[date, int]]] = {}
    for e in sorted(log.derived_executions(state), key=log._history_order_key):
        t = str(e.get("ticker") or "").upper()
        a = e.get("action")
        if a == "buy_shares":
            delta = int(e.get("qty") or 0)
        elif a == "put_assigned":
            delta = int(e.get("shares_received") or 0)
        elif a in ("sell_shares", "close_shares_assigned"):
            delta = -int(e.get("qty") or 0)
        elif a == "adjustment" and (e.get("instrument_type") or "").upper() == "EQUITY":
            delta = int(round(float(e.get("quantity_delta") or 0)))
        else:
            continue
        d = _day(e.get("assignment_date") if a == "put_assigned" else e.get("date"))
        if d and delta:
            out.setdefault(t, []).append((d, delta))
    return out


def blocks_on(events: list[tuple[date, int]], d: date) -> int:
    held = 0
    for day, delta in events:
        if day > d:
            break
        held = max(0, held + delta)
    return held // LOT


def weekly_realized(state: dict) -> dict[str, dict[str, float]]:
    """{ticker: {ISO week: realized extrinsic $}} from the derived theta ledger —
    net of any ITM->OTM intrinsic the week had to cover (the conservative line)."""
    out: dict[str, dict[str, float]] = {}
    for r in (state.get("theta_ledger") or {}).get("weeks", []):
        wk = r.get("week")
        if not wk or wk == log.UNDATED:
            continue
        v = r.get("net_juice_after_intrinsic", r.get("net_juice")) or 0.0
        t = str(r.get("ticker") or "").upper()
        out.setdefault(t, {})[wk] = out.get(t, {}).get(wk, 0.0) + float(v)
    return out


def weekly_dividends(state: dict) -> tuple[dict[str, float], dict[str, list[dict]]]:
    """({ISO week: dividend $}, {ticker: [records]}) keyed by pay date."""
    by_week: dict[str, float] = {}
    by_ticker: dict[str, list[dict]] = {}
    for r in (state.get("dividend_ledger") or {}).get("records", []):
        e = next((x for x in state.get("executions", []) if x.get("id") == r.get("id")), {})
        d = _day(e.get("pay_date") or r.get("date"))
        if d:
            wk = _week_key(d)
            by_week[wk] = by_week.get(wk, 0.0) + float(r.get("amount") or 0)
        by_ticker.setdefault(str(r.get("ticker") or "").upper(), []).append(
            {**r, "pay_day": d, "per_share": r.get("per_share")})
    return by_week, by_ticker


# ---------------------------------------------------------------------------
# Per-fund figures
# ---------------------------------------------------------------------------
def weekly_put_income(executions: list[dict], tickers) -> dict[str, float]:
    """{ISO week: net put premium $} for the CSP flywheel's puts. PURE. Premium
    less commission lands in the week the put was sold; a buy-back's debit in the
    week it was closed (an expiry or assignment costs nothing more)."""
    import csp_flywheel
    out: dict[str, float] = {}
    for c in csp_flywheel.campaigns(executions, set(tickers)):
        for p in c["puts"]:
            d = _day(p.get("opened"))
            if d:
                k = _week_key(d)
                out[k] = out.get(k, 0.0) + float(p["premium"]) - float(p.get("commission") or 0)
            dc = _day(p.get("closed"))
            if dc and p.get("debit"):
                k = _week_key(dc)
                out[k] = out.get(k, 0.0) - float(p["debit"])
    return {k: round(v, 2) for k, v in out.items()}


def first_call_dates(state: dict) -> dict[str, date]:
    """The first day a call was sold on each ticker — when its blocks joined the
    call program."""
    out: dict[str, date] = {}
    for e in log.derived_executions(state):
        if e.get("action") == "sell_short":
            t = str(e.get("ticker") or "").upper()
            d = _day(e.get("date"))
            if d and (t not in out or d < out[t]):
                out[t] = d
    return out


def realized_weekly_per_block(events, realized_by_week: dict[str, float], cadence_weeks: int,
                              today: date, since: date | None = None) -> tuple[float | None, int]:
    """Median realized call income per block per week over the trailing window,
    in buckets of the fund's call cycle. Only weeks in which a block was held AND
    the fund was in the call program (on/after its first call, ``since``) count; a
    held week with no income after that counts as 0 (the conservative reading).
    Returns (median or None, number of qualifying weeks)."""
    if since is None:
        return None, 0
    weeks = []
    start = max(_week_start(today) - timedelta(weeks=REALIZED_WINDOW_WEEKS - 1), _week_start(since))
    w = start
    while w <= _week_start(today):
        end = w + timedelta(days=6)
        b = blocks_on(events, min(end, today))
        if b > 0:
            weeks.append((w, b, realized_by_week.get(_week_key(w), 0.0)))
        w += timedelta(weeks=1)
    held = len(weeks)
    if held < config.CAPACITY_MIN_OBS:
        return None, held
    step = max(1, cadence_weeks)
    vals = []
    for i in range(0, len(weeks) - step + 1, step):
        chunk = weeks[i:i + step]
        income = sum(c[2] for c in chunk)
        block_weeks = sum(c[1] for c in chunk)
        vals.append(income / block_weeks)
    return (float(statistics.median(vals)) if vals else None), held


def dividend_month_per_block(records: list[dict], deed: dict, today: date) -> tuple[float | None, str]:
    dated = [r for r in records if r.get("pay_day")]
    if dated and min(r["pay_day"] for r in dated) <= today - timedelta(days=365):
        ttm = sum(float(r.get("per_share") or 0) for r in dated
                  if r["pay_day"] > today - timedelta(days=365))
        return round(ttm * LOT / 12.0, 2), "booked_ttm"
    v = deed.get("dividend_per_block_month") if deed else None
    if v is None:
        return None, "unknown"
    return float(v), (deed.get("dividend_source") or "quoted_yield")


def fund_metrics(ticker: str, *, shares: int, price: float | None, price_source: str,
                 deed: dict | None, events, realized_by_week, div_records, depth: str,
                 today: date, first_call: date | None = None) -> dict:
    deed = deed or {}
    cadence = "weekly" if deed.get("weeklies") else "monthly"
    cadence_weeks = config.FUND_DECK_CADENCE_DAYS[cadence] // 7
    blocks = shares // LOT
    to_next = LOT - (shares % LOT)
    real, held_weeks = realized_weekly_per_block(events, realized_by_week, cadence_weeks, today,
                                                 since=first_call)
    model = (((deed.get("rent") or {}).get(depth) or {}).get(cadence) or {}).get("calls_per_block_week")
    if real is not None:
        # Conservative: never above the model — a lucky run of fills must not
        # inflate the freedom figure (spec: no optimistic inputs).
        if model is not None and float(model) < real:
            weekly, source = float(model), "realized_capped_at_model"
        else:
            weekly, source = real, "realized"
    elif model is not None:
        weekly, source = float(model), "estimated"
    else:
        weekly, source = None, "unknown"
    div, div_basis = dividend_month_per_block(div_records, deed, today)
    monthly = (weekly * config.WEEKS_PER_MONTH + (div or 0.0)) if weekly is not None else None
    block_cost = price * LOT if price else None
    return {
        "ticker": ticker, "shares": shares, "blocks_owned": blocks,
        "shares_to_next_block": to_next,
        "dollars_to_next_block": round(to_next * price, 2) if price else None,
        "price": price, "price_source": price_source, "block_cost": round(block_cost, 2) if block_cost else None,
        "cadence": cadence, "depth": depth,
        "conservative_weekly_juice_per_block": round(weekly, 2) if weekly is not None else None,
        "juice_source": source, "realized_weeks_held": held_weeks,
        "realized_weekly_per_block": round(real, 2) if real is not None else None,
        "model_weekly_per_block": round(float(model), 2) if model is not None else None,
        "monthly_dividend_per_block": div, "dividend_basis": div_basis,
        "monthly_per_block": round(monthly, 2) if monthly is not None else None,
        "monthly_passive": round(blocks * monthly, 2) if monthly is not None else None,
        "income_per_dollar_month": (round(monthly / block_cost, 6)
                                    if monthly is not None and block_cost else None),
    }


# ---------------------------------------------------------------------------
# The book
# ---------------------------------------------------------------------------
def compute(state: dict, *, deeds: dict[str, dict], prices: dict[str, tuple[float | None, str]],
            depth: str, settings: dict, today: date | None = None,
            alloc_settings: dict | None = None, discounts: dict | None = None) -> dict:
    """Every Step 3 metric. PURE given its inputs (the caller supplies the deck's
    deeds and the latest prices)."""
    import fund_deck
    import index_ledger

    today = today or _today()
    events = share_events(state)
    held = fund_deck.owned_shares(state)
    realized = weekly_realized(state)
    div_by_week, div_by_ticker = weekly_dividends(state)

    # Only the deck's index funds are blocks in this plan; anything else held
    # (e.g. single stocks from the legacy book) is listed but never counted.
    tickers = sorted(deeds)
    others = [{"ticker": t, "shares": n} for t, n in sorted(held.items())
              if n > 0 and t not in deeds]
    first_calls = first_call_dates(state)
    funds = {}
    for t in tickers:
        price, src = prices.get(t, (None, "none"))
        if price is None and deeds.get(t, {}).get("price"):
            price, src = float(deeds[t]["price"]), "last_close"
        funds[t] = fund_metrics(t, shares=held.get(t, 0), price=price, price_source=src,
                                deed=deeds.get(t), events=events.get(t, []),
                                realized_by_week=realized.get(t, {}),
                                div_records=div_by_ticker.get(t, []), depth=depth, today=today,
                                first_call=first_calls.get(t))

    owned = [f for f in funds.values() if f["blocks_owned"] > 0]
    passive_blocks = sum(f["monthly_passive"] or 0.0 for f in owned)
    incomplete = [f["ticker"] for f in owned if f["monthly_passive"] is None]

    # Weekly realized extrinsic and the inflow that builds blocks.
    this_wk = _week_key(today)
    window = [_week_key(_week_start(today) - timedelta(weeks=i)) for i in range(INFLOW_WEEKS)]
    ext_by_week: dict[str, float] = {}
    for t_, per_t in realized.items():
        if t_ not in deeds:
            continue
        for wk, v in per_t.items():
            ext_by_week[wk] = ext_by_week.get(wk, 0.0) + v
    led = index_ledger.ledger(state)["contributions"]
    pay_by_week = led["by_week_kind"]["paycheck"]
    bonus_by_week = led["by_week_kind"]["bonus"]
    kind_of = {e.get("id"): index_ledger.contribution_kind(e) for e in state.get("executions", [])
               if e.get("action") == "contribution"}
    import rollup_reserve
    reserve = rollup_reserve.summary(state, today)
    # Reserve-first: the part of each contribution that topped the reserve up
    # can't build blocks, so the inflow counts only what was left over.
    # Each top-up is charged to the contribution that paid it (paycheck or bonus).
    topup_by_week: dict[str, dict[str, float]] = {"paycheck": {}, "bonus": {}}
    for m in rollup_reserve.replay(state)["moves"]:
        if m["kind"] == "contribution_topup" and _day(m["date"]):
            wk = _week_key(_day(m["date"]))
            book = topup_by_week[kind_of.get(m.get("id"), "paycheck")]
            book[wk] = book.get(wk, 0.0) + m["amount"]
    put_by_week = weekly_put_income(log.derived_executions(state), tickers)
    put_win = sum(put_by_week.get(w, 0.0) for w in window)
    put_monthly = max(0.0, put_win / INFLOW_WEEKS * config.WEEKS_PER_MONTH)
    passive = passive_blocks + put_monthly
    ext_win = sum(ext_by_week.get(w, 0.0) for w in window)
    div_win = sum(div_by_week.get(w, 0.0) for w in window)
    con_win = sum(pay_by_week.get(w, 0.0) for w in window)
    top_win = sum(topup_by_week["paycheck"].get(w, 0.0) for w in window)
    bonus_win = sum(bonus_by_week.get(w, 0.0) for w in window)
    bonus_top_win = sum(topup_by_week["bonus"].get(w, 0.0) for w in window)
    # The REGULAR run-rate: call income + put income + dividends + paychecks (after
    # their reserve top-ups). Bonuses are lumps — shown beside it, never averaged in.
    inflow = (ext_win + put_win + div_win + con_win - top_win) / INFLOW_WEEKS
    total_blocks = sum(f["blocks_owned"] for f in funds.values())

    # Next block: the Step 6 allocation picker (starter -> core -> rotation, one
    # block at a time; cashflow-only scoring by default).
    import index_allocation
    alloc = index_allocation.decide(
        funds, alloc_settings or dict(index_allocation.DEFAULTS), discounts=discounts,
        deal_pcts={t: (deeds.get(t) or {}).get("deal_pct") for t in funds})
    nb = alloc["next_block"]
    target = funds.get(nb["target"]) if nb else None
    eta = (round(target["dollars_to_next_block"] / inflow, 1)
           if target and target["dollars_to_next_block"] and inflow > 0 else None)
    # Planned (labelled, optional): the same pace plus the typical yearly bonuses
    # spread over the year — only when Travis has entered a typical bonus.
    typical_bonus = settings.get("typical_bonus")
    per_year = int(settings.get("bonuses_per_year") or 0)
    bonus_weekly = (float(typical_bonus) * per_year / (365 / 7)) if typical_bonus and per_year else 0.0
    planned_inflow = inflow + bonus_weekly
    eta_planned = (round(target["dollars_to_next_block"] / planned_inflow, 1)
                   if bonus_weekly and target and target["dollars_to_next_block"] and planned_inflow > 0
                   else None)

    gross = fund_deck.gross_monthly_target(settings)
    gap = max(0.0, (gross or 0.0) - passive) if gross else None
    to_freedom = (0 if gap == 0 else math.ceil(gap / target["monthly_per_block"])
                  if gap and target and target["monthly_per_block"] else None)

    return {
        "authority": "none", "shadow": True, "as_of": today.isoformat(),
        "depth": depth, "weeks_per_month": round(config.WEEKS_PER_MONTH, 4),
        "funds": funds,
        "other_holdings": others,
        "blocks_owned_total": total_blocks,
        "conservative_monthly_passive": round(passive, 2),
        "passive_from_blocks": round(passive_blocks, 2),
        "put_income": {"monthly": round(put_monthly, 2), "weeks": INFLOW_WEEKS,
                       "window_total": round(put_win, 2), "this_week": round(put_by_week.get(this_wk, 0.0), 2),
                       "note": f"Cash-secured put premium, net — the trailing {INFLOW_WEEKS}-week average."},
        "passive_incomplete_for": incomplete,
        "weekly_extrinsic_realized": {
            "this_week": round(ext_by_week.get(this_wk, 0.0), 2),
            "trailing_avg": round(ext_win / INFLOW_WEEKS, 2),
            "trailing_avg_per_block": (round(ext_win / INFLOW_WEEKS / total_blocks, 2)
                                       if total_blocks else None),
        },
        "weekly_inflow": {
            "average": round(inflow, 2), "weeks": INFLOW_WEEKS,
            "extrinsic": round(ext_win, 2), "puts": round(put_win, 2), "dividends": round(div_win, 2),
            "contributions": round(con_win, 2),
            "reserve_topups": round(top_win, 2),
            "bonuses": round(bonus_win, 2),
            "bonus_reserve_topups": round(bonus_top_win, 2),
            "bonuses_left_for_shares": round(max(0.0, bonus_win - bonus_top_win), 2),
            "planned_with_bonuses": round(planned_inflow, 2) if bonus_weekly else None,
            "note": "Paychecks, call and put income and dividends only — bonuses are extra, never averaged in.",
        },
        "reserve": {k: reserve[k] for k in ("balance", "target", "target_pct", "shortfall",
                                            "exposure", "exposure_by_ticker", "coverage_pct",
                                            "excess_now", "excess_released",
                                            "roll_down_intrinsic_total", "moves")},
        "next_block": ({**nb,
                        "runner_up": (nb["runner_up"] or {}).get("ticker"),
                        "runner_up_score": (nb["runner_up"] or {}).get("score"),
                        "eta_weeks": eta,
                        "eta_weeks_with_bonuses": eta_planned} if nb else None),
        "allocation": {k: alloc[k] for k in ("ranking", "deals", "settings", "modes",
                                             "deal_threshold_pct")},
        "freedom": {
            "target_annual_after_tax": settings.get("freedom_target_annual_after_tax"),
            "tax_rate_pct": settings.get("tax_rate_pct"),
            "gross_monthly_target": round(gross, 2) if gross else None,
            "gauge_pct": round(passive / gross * 100, 2) if gross else None,
            "gap_monthly": round(gap, 2) if gap is not None else None,
            "blocks_to_freedom": to_freedom,
            "milestones": {"half_nut": config.MILESTONE_HALF_NUT,
                           "quit_safe": config.MILESTONE_QUIT_SAFE},
        },
    }


def live(state: dict | None = None, deck: dict | None = None) -> dict:
    """compute() wired to the live inputs: the Fund Deck's deeds (cache-first, no
    warming) and the latest quotes."""
    import data_handler
    import fund_deck

    state = state if state is not None else log.load_state()
    d = deck or fund_deck.deck(state, warm=False)
    deeds = {x["ticker"]: x for s in d["sets"] for x in s["deeds"]}
    prices = {}
    for t in deeds:
        try:
            q = data_handler.latest_quote(t) or {}
        except Exception:  # noqa: BLE001 — a quote miss falls back to the last close
            q = {}
        prices[t] = (float(q["price"]), "quote") if q.get("price") else (None, "none")
    import index_allocation
    alloc_settings = index_allocation.resolve(state)
    frames = {t: data_handler.get_daily(t) for t in deeds}
    discounts = index_allocation.ma_discounts(frames, int(alloc_settings.get("discount_ma", 50)))
    return compute(state, deeds=deeds, prices=prices, depth=d["default_depth"],
                   settings=fund_deck.resolve(state), alloc_settings=alloc_settings,
                   discounts=discounts)
