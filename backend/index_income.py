"""Index income statement (Step 3b, shown on the Step 7 game screen).

Weekly and monthly rows for the deck funds — what the blocks actually PAID:
realized call income (net of any ITM->OTM intrinsic the close had to cover, the
theta ledger's conservative line) + dividends received. Contributions are shown
beside income but never counted as income. Everything is bucketed with
``logging_handler.bucket_datetime`` (dividends by pay date), so it can never
disagree with History or Payouts, and is derived on read — never stored.

Returns per row (Travis, 2026-11-30 — "both"):
* yield on cost   = income annualized / cost basis of the shares held at the end
                    of the period (rises the longer a block is held);
* yield on value  = income annualized / market value at the end of the period
                    (last stock price on the log at or before then).
Annualized with 365/7 weeks per year and 12 months per year.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import logging_handler as log

WEEKS_SHOWN = 12
MONTHS_SHOWN = 12


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _week_key(d: date) -> str:
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _month_end(y: int, m: int) -> date:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return nxt - timedelta(days=1)


def _holdings_on(execs: list[dict], tickers: set[str], d: date) -> tuple[float, float]:
    """(cost basis, market value) of the deck-fund shares held at the end of ``d``:
    weighted-average cost, valued at the last stock price on the log by then."""
    shares: dict[str, int] = {}
    cost: dict[str, float] = {}
    px: dict[str, float] = {}
    for e in execs:
        ed = _day(e.get("assignment_date") if e.get("action") == "put_assigned" else e.get("date"))
        if not ed or ed > d:
            continue
        t = str(e.get("ticker") or "").upper()
        if t not in tickers:
            continue
        a = e.get("action")
        p = e.get("stock_price") or (e.get("price_per_share") if a == "buy_shares" else None)
        if p:
            px[t] = float(p)
        if a == "buy_shares":
            q = int(e.get("qty") or 0)
            shares[t] = shares.get(t, 0) + q
            cost[t] = cost.get(t, 0.0) + float(e.get("price_per_share") or 0) * q
        elif a == "put_assigned":
            q = int(e.get("shares_received") or 0)
            shares[t] = shares.get(t, 0) + q
            cost[t] = cost.get(t, 0.0) + float(e.get("cost_basis_per_share") or 0) * q
        elif a in ("sell_shares", "close_shares_assigned"):
            q = int(e.get("qty") or 0)
            if shares.get(t):
                avg = cost[t] / shares[t]
                take = min(q, shares[t])
                shares[t] -= take
                cost[t] -= avg * take
    basis = sum(cost.get(t, 0.0) for t in shares if shares[t] > 0)
    value = sum(shares[t] * px.get(t, 0.0) for t in shares if shares[t] > 0)
    return round(basis, 2), round(value, 2)


def statement(state: dict, tickers, today: date | None = None) -> dict:
    """Weekly and monthly income rows for ``tickers`` (the deck funds)."""
    today = today or datetime.now(timezone.utc).date()
    tickers = {t.upper() for t in tickers}
    execs = sorted(log.derived_executions(state), key=log._history_order_key)
    melt = log.intrinsic_melt_by_close(execs)

    weeks: dict[str, dict] = {}
    months: dict[str, dict] = {}

    def add(key_w, key_m, field, amt):
        for book, key in ((weeks, key_w), (months, key_m)):
            if key:
                row = book.setdefault(key, {"calls": 0.0, "dividends": 0.0, "contributions": 0.0,
                                            "shares_bought": 0.0})
                row[field] += amt

    for i, e in enumerate(execs):
        a = e.get("action")
        t = str(e.get("ticker") or "").upper()
        when = log.bucket_datetime(e)
        if a == "dividend_income":
            when = _day(e.get("pay_date")) or (when.date() if when else None)
            when = datetime(when.year, when.month, when.day) if when else None
        if not when:
            continue
        wk, mo = _week_key(when.date() if isinstance(when, datetime) else when), when.strftime("%Y-%m")
        if a == "close_short" and t in tickers:
            add(wk, mo, "calls", log.close_economics(e)[2] - melt.get(i, 0.0))
        elif a == "dividend_income" and t in tickers:
            add(wk, mo, "dividends", float(e.get("amount") or 0))
        elif a == "buy_shares" and t in tickers:
            add(wk, mo, "shares_bought", float(e.get("execution_total") or 0))

    gone = {e.get("reverses_id") for e in state.get("executions", [])
            if e.get("action") == "index_entry_reversal"}
    for e in state.get("executions", []):
        if e.get("action") == "contribution" and e.get("id") not in gone and not e.get("excluded"):
            w = log.bucket_datetime(e)
            if w:
                add(_week_key(w.date()), w.strftime("%Y-%m"), "contributions", float(e.get("amount") or 0))

    def finish(key, row, end: date, per_year: float):
        income = row["calls"] + row["dividends"]
        basis, value = _holdings_on(execs, tickers, end)
        return {"period": key, "calls": round(row["calls"], 2), "dividends": round(row["dividends"], 2),
                "income": round(income, 2), "contributions": round(row["contributions"], 2),
                "shares_bought": round(row["shares_bought"], 2),
                "cost_basis": basis, "market_value": value,
                "yield_on_cost_pct": round(income * per_year / basis * 100, 2) if basis else None,
                "yield_on_value_pct": round(income * per_year / value * 100, 2) if value else None}

    week_rows = []
    start = today - timedelta(days=today.weekday())
    for i in range(WEEKS_SHOWN):
        ws = start - timedelta(weeks=i)
        key = _week_key(ws)
        week_rows.append(finish(key, weeks.get(key, {"calls": 0.0, "dividends": 0.0, "contributions": 0.0,
                                                     "shares_bought": 0.0}),
                                min(ws + timedelta(days=6), today), 365 / 7))
    month_rows = []
    y, m = today.year, today.month
    for _ in range(MONTHS_SHOWN):
        key = f"{y}-{m:02d}"
        month_rows.append(finish(key, months.get(key, {"calls": 0.0, "dividends": 0.0, "contributions": 0.0,
                                                       "shares_bought": 0.0}),
                                 min(_month_end(y, m), today), 12))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return {"weeks": week_rows, "months": month_rows,
            "note": "Calls are realized and net of intrinsic covered; contributions are not income."}
