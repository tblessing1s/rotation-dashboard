"""Freedom forecast — a "what if" simulator (Travis, 2026-12-01).

Plays a plan forward month by month: paychecks (and yearly bonuses) buy shares,
whole 100-share blocks pay conservative income (calls + dividends), and that
income is reinvested — so new blocks earn income that buys more blocks. The same
plan is also run WITHOUT reinvesting, so the gap between the two lines is exactly
what compounding adds.

Honest by construction (a projection, not a promise — every number is labelled
an estimate):
* income per block is today's CONSERVATIVE figure (index_metrics), never a best
  week; it only grows if a price-growth assumption is entered (premiums and
  dividends scale with the price, so the yield per dollar stays the same);
* reinvested income is reduced by the tax rate first (a taxable account);
* the call reserve fills first: each month, cash tops it up to RESERVE_TARGET_PCT
  of the block value before buying shares (Travis's reserve-first rule);
* only whole blocks earn income; leftover cash and partial shares carry over;
* contributions are never counted as income.

PURE: no state, no providers — the API fills the defaults from the live book.
"""
from __future__ import annotations

import math

import config

LOT = config.SHARES_PER_LOT
MAX_MONTHS = 600                      # 50 years
DEFAULT_MONTHS = 360                  # 30 years
DEFAULT_BONUS_MONTHS = (6, 12)        # PROPOSED_DEFAULT: one mid-year, one year-end


def _num(v, default, lo, hi, label):
    if v is None or v == "":
        return default
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number") from None
    if not math.isfinite(x) or x < lo or x > hi:
        raise ValueError(f"{label} must be between {lo:g} and {hi:g}")
    return x


def clean_inputs(raw: dict, defaults: dict) -> dict:
    """Merge user overrides onto the book's defaults, validated."""
    d = {**defaults, **{k: v for k, v in (raw or {}).items() if v is not None and v != ""}}
    out = {
        "start_blocks": int(_num(d.get("start_blocks"), 0, 0, 10_000, "Starting blocks")),
        "start_partial_shares": int(_num(d.get("start_partial_shares"), 0, 0, 99, "Partial shares")),
        "start_cash": _num(d.get("start_cash"), 0.0, 0, 1e9, "Starting cash"),
        "block_cost": _num(d.get("block_cost"), None, 1, 1e8, "Block cost"),
        "income_per_block": _num(d.get("income_per_block"), None, 0, 1e7, "Income per block"),
        "contribution_per_paycheck": _num(d.get("contribution_per_paycheck"), 0.0, 0, 1e7,
                                          "Contribution per paycheck"),
        "paychecks_per_month": int(_num(d.get("paychecks_per_month"), 2, 0, 5, "Paychecks per month")),
        "bonuses_per_year": int(_num(d.get("bonuses_per_year"), 0, 0, 12, "Bonuses per year")),
        "typical_bonus": _num(d.get("typical_bonus"), 0.0, 0, 1e8, "Typical bonus"),
        "reinvest_pct": _num(d.get("reinvest_pct"), 100.0, 0, 100, "Reinvested %"),
        "tax_rate_pct": _num(d.get("tax_rate_pct"), 25.0, 0, 60, "Tax rate"),
        "price_growth_pct_yr": _num(d.get("price_growth_pct_yr"), 0.0, -20, 30, "Price growth"),
        "reserve_target_pct": _num(d.get("reserve_target_pct"), 2.0, 0, 20, "Reserve target"),
        "months": int(_num(d.get("months"), DEFAULT_MONTHS, 12, MAX_MONTHS, "Months")),
        "target_monthly": _num(d.get("target_monthly"), None, 0, 1e8, "Freedom target"),
        "fund": str(d.get("fund") or "").upper(),
        # Buying blocks with cash-secured puts (csp_flywheel) instead of shares:
        # cash builds to one contract's collateral, the put pays this weekly rate
        # (% of the strike) until assigned at this chance per week.
        "use_csp": str(d.get("use_csp")).strip().lower() in ("1", "true", "yes", "on"),
        "put_weekly_pct": _num(d.get("put_weekly_pct"), 0.0, 0, 5, "Put premium per week"),
        "put_assign_pct": _num(d.get("put_assign_pct"), 45.0, 5, 100, "Weekly assignment chance"),
    }
    if out["block_cost"] is None or out["income_per_block"] is None:
        raise ValueError("pick a fund with price and income data (or enter a block cost and income per block)")
    return out


def _bonus_months(per_year: int) -> set[int]:
    if per_year <= 0:
        return set()
    if per_year == 2:
        return set(DEFAULT_BONUS_MONTHS)
    step = 12 / per_year
    return {int(round(step * (i + 1))) or 12 for i in range(per_year)}


def simulate(p: dict, reinvest: bool = True) -> list[dict]:
    """Month-by-month path. Month 0 is today."""
    growth_m = (1 + p["price_growth_pct_yr"] / 100) ** (1 / 12)
    price = p["block_cost"] / LOT
    yield_m = p["income_per_block"] / p["block_cost"]        # monthly income per $ of block
    shares = p["start_blocks"] * LOT + p["start_partial_shares"]
    cash = p["start_cash"]
    reserve = 0.0
    contributed = income_total = reinvested_total = put_total = 0.0
    reinvested_month = 0.0
    use_csp = bool(p.get("use_csp")) and p.get("put_weekly_pct", 0) > 0
    put_weeks = 100.0 / p.get("put_assign_pct", 45.0)      # expected weeks of premium per block
    keep = (p["reinvest_pct"] / 100.0) if reinvest else 0.0
    after_tax = 1 - p["tax_rate_pct"] / 100.0
    bonus_months = _bonus_months(p["bonuses_per_year"])
    pay = p["contribution_per_paycheck"] * p["paychecks_per_month"]
    rows = []

    def snap(m):
        blocks = int(shares // LOT)
        return {"month": m, "blocks": blocks, "shares": int(shares),
                "passive": round(blocks * LOT * price * yield_m, 2),
                "block_cost": round(price * LOT, 2), "reserve": round(reserve, 2),
                "contributed": round(contributed, 2), "income_received": round(income_total, 2),
                "reinvested": round(reinvested_total, 2), "reinvested_month": round(reinvested_month, 2),
                "put_premium": round(put_total, 2)}

    rows.append(snap(0))
    for m in range(1, p["months"] + 1):
        blocks = int(shares // LOT)
        income = blocks * LOT * price * yield_m                    # pre-tax, this month
        income_total += income
        add = pay + (p["typical_bonus"] if (m % 12 or 12) in bonus_months else 0.0)
        contributed += add
        reinvested_month = income * after_tax * keep
        reinvested_total += reinvested_month
        cash += add + reinvested_month
        # Reserve first: top up to its target before any shares are bought.
        target = p["reserve_target_pct"] / 100.0 * blocks * LOT * price
        top = min(cash, max(0.0, target - reserve))
        reserve += top
        cash -= top
        if use_csp:
            # Puts: one contract at a time once cash covers its collateral; the
            # premium for the expected weeks before assignment arrives first, then
            # the 100 shares at the strike (taken as today's price — no discount
            # assumed). Partial shares are never bought on the way.
            while price > 0 and cash >= price * LOT:
                prem = price * LOT * p["put_weekly_pct"] / 100.0 * put_weeks
                put_total += prem
                cash += prem * after_tax - price * LOT
                shares += LOT
        else:
            buy = int(cash // price) if price > 0 else 0
            shares += buy
            cash -= buy * price
        price *= growth_m
        rows.append(snap(m))
    return rows


def _first(rows, line):
    return next((r["month"] for r in rows if line and r["passive"] >= line), None)


def forecast(raw: dict, defaults: dict) -> dict:
    raw = dict(raw or {})
    # Picking another fund brings its live block cost and income per block,
    # unless those were typed in explicitly.
    pick = str(raw.get("fund") or "").upper()
    if pick and pick in (defaults.get("funds") or {}):
        for k in ("block_cost", "income_per_block", "put_weekly_pct"):
            if raw.get(k) in (None, "") and defaults["funds"][pick].get(k) is not None:
                raw[k] = defaults["funds"][pick][k]
    p = clean_inputs(raw, defaults)
    a = simulate(p, reinvest=True)
    b = simulate(p, reinvest=False)
    # With puts on, the same plan buying shares directly — what the puts add.
    csp_effect = None
    if p.get("use_csp") and p.get("put_weekly_pct", 0) > 0:
        base = simulate({**p, "use_csp": False}, reinvest=True)
        tgt = p.get("target_monthly")
        csp_effect = {
            "put_premium_total": a[-1]["put_premium"],
            "put_premium_10y": a[min(len(a) - 1, 120)]["put_premium"],
            "expected_weeks_per_block": round(100.0 / p["put_assign_pct"], 1),
            "freedom_with_puts": _first(a, tgt), "freedom_buying_shares": _first(base, tgt),
            "blocks_end_with_puts": a[-1]["blocks"], "blocks_end_buying_shares": base[-1]["blocks"],
        }
    lines = {"half_nut": config.MILESTONE_HALF_NUT, "quit_safe": config.MILESTONE_QUIT_SAFE,
             "freedom": p["target_monthly"]}
    ms = {k: {"line": v, "with_reinvest": _first(a, v), "without_reinvest": _first(b, v)}
          for k, v in lines.items() if v}
    years = [{"year": r["month"] // 12, "blocks": r["blocks"], "passive": r["passive"],
              "blocks_no_reinvest": b[r["month"]]["blocks"], "passive_no_reinvest": b[r["month"]]["passive"],
              "contributed": r["contributed"], "income_received": r["income_received"]}
             for r in a if r["month"] % 12 == 0]
    speed = compounding_speed(p, a, b)
    for y in years:
        y.update(speed["by_year"].get(y["year"], {}))
    return {"authority": "none", "estimate": True, "inputs": p,
            "with_reinvest": a, "without_reinvest": b, "milestones": ms, "years": years,
            "speed": {k: v for k, v in speed.items() if k != "by_year"},
            "postcards": postcards(p, a, ms, speed),
            "csp": csp_effect,
            "note": ("A projection at today's conservative income per block — not a promise. Markets, "
                     "premiums and dividends will vary.")}


def _months_per_block(shares_bought: float) -> float | None:
    """How long one 100-share block took to buy that year, in months."""
    return round(12 * LOT / shares_bought, 1) if shares_bought > 0 else None


def compounding_speed(p: dict, a: list[dict], b: list[dict]) -> dict:
    """How compounding speeds the game up, year by year.

    * money_in: what bought shares that year — your paychecks/bonuses vs the
      blocks' own (after-tax) income;
    * months_per_block: how long one block took to buy that year (actual shares
      bought, so the reserve top-up is already counted), with and without
      reinvesting — the reinvesting one shrinks, the other stays flat;
    * snowball: the first month the blocks' reinvested income alone is at least
      your average monthly contribution — from there the blocks buy more of
      themselves than your paychecks do.
    """
    by_year = {}
    for y in range(1, p["months"] // 12 + 1):
        e, s = a[y * 12], a[(y - 1) * 12]
        eb, sb = b[y * 12], b[(y - 1) * 12]
        by_year[y] = {
            "from_paychecks": round(e["contributed"] - s["contributed"], 2),
            "from_income": round(e["reinvested"] - s["reinvested"], 2),
            "months_per_block": _months_per_block(e["shares"] - s["shares"]),
            "months_per_block_no_reinvest": _months_per_block(eb["shares"] - sb["shares"]),
        }
    avg_in = (p["contribution_per_paycheck"] * p["paychecks_per_month"]
              + p["typical_bonus"] * p["bonuses_per_year"] / 12)
    snow = (next((r["month"] for r in a[1:] if r["reinvested_month"] >= avg_in), None)
            if avg_in > 0 else None)
    first = by_year.get(1, {}).get("months_per_block")
    marks = []
    for y in (1, 5, 10, 15, 20, 25, 30, 40, 50):
        row = by_year.get(y)
        if row and row["months_per_block"]:
            marks.append({"year": y, "months_per_block": row["months_per_block"],
                          "months_per_block_no_reinvest": row["months_per_block_no_reinvest"],
                          "times_faster": round(first / row["months_per_block"], 1) if first else None})
    return {"by_year": by_year, "snowball_month": snow,
            "avg_monthly_contribution": round(avg_in, 2), "marks": marks}


def _money(x: float) -> str:
    return f"${x:,.0f}"


def postcards(p: dict, a: list[dict], ms: dict, speed: dict) -> list[dict]:
    """Notes from "future you" at each big moment of the reinvesting path —
    for excitement and planning, nothing else."""
    cards = []

    def add(month, icon, title, text, key):
        if month is not None and 0 < month <= p["months"]:
            cards.append({"key": key, "month": month, "icon": icon, "title": title, "text": text})

    start = a[0]["blocks"]
    nxt = next((r for r in a if r["blocks"] > start), None)
    if nxt:
        add(nxt["month"], "🧱", "Next block lands",
            f"Block #{nxt['blocks']} is yours — it starts paying about "
            f"{_money(p['income_per_block'])}/mo on its own.", "next_block")
    for n in (10, 25, 50, 100, 250):
        if n > start:
            r = next((r for r in a if r["blocks"] >= n), None)
            if r:
                add(r["month"], "🏆", f"{n} blocks", f"{r['blocks']} blocks working for you — "
                    f"{_money(r['passive'])}/mo of income every month.", f"blocks_{n}")
    words = {"half_nut": ("🚩", "Half the bills covered",
                          "Your blocks pay about half of what life costs. Every raise from here is optional."),
             "quit_safe": ("🛟", "Quit-safe", "Enough income to walk away from a bad job without panic."),
             "freedom": ("🏁", "FREEDOM", "Work is optional. Your blocks pay your whole after-tax target.")}
    for k, (icon, title, text) in words.items():
        m = (ms.get(k) or {}).get("with_reinvest")
        if m:
            add(m, icon, title, f"{text} ({_money(ms[k]['line'])}/mo)", k)
    snow = speed.get("snowball_month")
    if snow:
        add(snow, "❄️", "Snowball point",
            "Your blocks now buy more shares each month than your paychecks do.", "snowball")
    monthly = next((y for y, row in sorted(speed["by_year"].items())
                    if row["months_per_block"] and row["months_per_block"] <= 1), None)
    if monthly and monthly > 1:
        add(monthly * 12, "⚡", "A block every month",
            "New blocks now arrive faster than once a month.", "monthly_block")
    target = p.get("target_monthly")
    if target:
        r = next((r for r in a if r["passive"] >= 2 * target), None)
        if r:
            add(r["month"], "🌴", "Double freedom",
                "Twice your target — room for the big dreams, or giving it away.", "double_freedom")
    cards.sort(key=lambda c: (c["month"], c["key"]))
    return cards


def needed_contribution(raw: dict, defaults: dict, by_month: int, goal: str = "freedom") -> dict:
    """The smallest per-paycheck amount that reaches ``goal`` (reinvesting) by
    ``by_month`` — the plan's other inputs held as they are."""
    by_month = int(by_month)
    if by_month < 1:
        raise ValueError("pick a goal date in the future")

    def hit(amount):
        out = forecast({**(raw or {}), "contribution_per_paycheck": amount,
                        "months": max(by_month, 12)}, defaults)
        m = (out["milestones"].get(goal) or {}).get("with_reinvest")
        return m is not None and m <= by_month

    if hit(0):
        return {"goal": goal, "by_month": by_month, "per_paycheck": 0.0, "reachable": True}
    hi = 1_000_000.0
    if not hit(hi):
        return {"goal": goal, "by_month": by_month, "per_paycheck": None, "reachable": False}
    lo = 0.0
    while hi - lo > 5:
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if hit(mid) else (mid, hi)
    return {"goal": goal, "by_month": by_month, "per_paycheck": float(math.ceil(hi / 10) * 10),
            "reachable": True}


PLAN_KEYS = ("fund", "start_blocks", "start_cash", "use_csp", "put_weekly_pct", "put_assign_pct", "contribution_per_paycheck", "bonuses_per_year", "typical_bonus",
             "reinvest_pct", "tax_rate_pct", "price_growth_pct_yr", "income_per_block", "months")
MAX_PLANS = 6


def clean_plan(plan: dict) -> dict:
    name = str((plan or {}).get("name") or "").strip()[:40]
    if not name:
        raise ValueError("give the plan a name")
    inputs = {k: v for k, v in ((plan or {}).get("inputs") or {}).items()
              if k in PLAN_KEYS and v is not None and v != ""}
    return {"name": name, "inputs": inputs}


def compare(plans: list[dict], defaults: dict) -> list[dict]:
    """Each saved plan's headline numbers, side by side."""
    rows = []
    for pl in plans:
        try:
            out = forecast(pl.get("inputs") or {}, defaults)
        except ValueError as e:
            rows.append({"name": pl.get("name"), "error": str(e)})
            continue
        a, ms, p = out["with_reinvest"], out["milestones"], out["inputs"]
        at = lambda yr: a[min(len(a) - 1, yr * 12)]  # noqa: E731
        rows.append({
            "name": pl.get("name"), "inputs": pl.get("inputs") or {},
            "per_paycheck": p["contribution_per_paycheck"], "bonus_per_year": p["typical_bonus"] * p["bonuses_per_year"],
            "fund": p["fund"],
            "freedom_month": (ms.get("freedom") or {}).get("with_reinvest"),
            "half_nut_month": (ms.get("half_nut") or {}).get("with_reinvest"),
            "snowball_month": out["speed"]["snowball_month"],
            "blocks_10y": at(10)["blocks"], "passive_10y": at(10)["passive"],
            "blocks_20y": at(20)["blocks"], "passive_20y": at(20)["passive"],
        })
    done = [r for r in rows if r.get("freedom_month") is not None]
    if done:
        best = min(r["freedom_month"] for r in done)
        for r in done:
            r["fastest"] = r["freedom_month"] == best
    return rows


def income_split(fund_metrics: dict) -> dict:
    """The income per block, split: covered-call premium vs dividends (both per
    block per month), and where the call figure came from — so a low number can
    be traced to the part pulling it down."""
    wk = fund_metrics.get("conservative_weekly_juice_per_block")
    calls = round(float(wk) * config.WEEKS_PER_MONTH, 2) if wk is not None else None
    div = fund_metrics.get("monthly_dividend_per_block")
    return {"calls_per_block": calls,
            "dividends_per_block": round(float(div), 2) if div is not None else 0.0,
            "calls_source": fund_metrics.get("juice_source"),
            "dividends_source": fund_metrics.get("dividend_basis"),
            "realized_weeks": fund_metrics.get("realized_weeks_held"),
            "depth": fund_metrics.get("depth"),
            "cadence": fund_metrics.get("cadence")}


def _put_rates(state: dict) -> dict:
    try:
        import fund_deck
        d = fund_deck.deck(state, warm=False)
    except Exception:  # noqa: BLE001 — no rate means the put option just stays off
        return {}, {}
    out, buys = {}, {}
    for g in d.get("sets") or []:
        for deed in g.get("deeds") or []:
            cad = deed.get("min_cadence") or "monthly"
            pct = (((deed.get("rent") or {}).get("yellow") or {}).get(cad) or {}).get("typical_wk_pct")
            if pct is not None:
                out[deed["ticker"]] = round(float(pct), 4)
            if deed.get("buy_price"):
                buys[deed["ticker"]] = deed["buy_price"]
    return out, buys


def _chosen(state: dict) -> str:
    try:
        import index_allocation
        return index_allocation.resolve(state).get("chosen_fund") or ""
    except Exception:  # noqa: BLE001 — display only
        return ""


def defaults_from_book(state: dict | None = None) -> dict:
    """The live book's numbers as the starting inputs."""
    import fund_deck
    import index_allocation  # noqa: F401  (the metrics' next-block pick)
    import index_metrics
    import logging_handler as log
    state = state if state is not None else log.load_state()
    m = index_metrics.live(state)
    settings = fund_deck.resolve(state)
    nb = m.get("next_block") or {}
    fund = nb.get("target")
    f = (m.get("funds") or {}).get(fund) or {}
    owned = int(m.get("blocks_owned_total") or 0)
    passive = float(m.get("conservative_monthly_passive") or 0)
    funds = {t: {"block_cost": x.get("block_cost"), "income_per_block": x.get("monthly_per_block"),
                 "weeklies": x.get("cadence") == "weekly", **income_split(x)}
             for t, x in (m.get("funds") or {}).items() if x.get("block_cost") and x.get("monthly_per_block")}
    # A near-the-money put pays about what a near-the-money call does: each fund's
    # typical yellow-light premium (% of price per week) at its shortest cycle.
    rates, buys = _put_rates(state)
    for t, rate in rates.items():
        if t in funds:
            funds[t]["put_weekly_pct"] = rate
    for t, bp in buys.items():
        if t in funds:
            funds[t]["buy_price"] = bp
    # Today's blocks are a mix of funds; express them in the chosen fund's terms
    # so the starting passive matches the live figure.
    start_blocks = owned
    # Cash at Schwab today (live when connected; the last known value otherwise).
    # The plan tops the call reserve up from it first, like real life.
    try:
        import account_gate
        c = account_gate.resolve_operating_cash(state)
        cash_amount, cash_source = round(float(c.get("amount") or 0), 2), c.get("source")
    except Exception:  # noqa: BLE001 — a forecast never fails on a cash read
        cash_amount, cash_source = 0.0, None
    income = f.get("monthly_per_block")
    return {
        "fund": fund,
        # The operator's pick for the next block ("" = automatic) — the fund the
        # forecast starts on whenever one is set (next_block follows it).
        "chosen_fund": _chosen(state),
        "start_blocks": start_blocks,
        "start_partial_shares": int(100 - (nb.get("shares_to_go") or 100)) if nb else 0,
        "start_cash": cash_amount,
        "start_cash_source": cash_source,
        "block_cost": f.get("block_cost"),
        "income_per_block": income,
        "current_passive": round(passive, 2),
        "contribution_per_paycheck": settings.get("contribution_per_paycheck") or 0.0,
        "paychecks_per_month": settings.get("paychecks_per_month") or 2,
        "bonuses_per_year": settings.get("bonuses_per_year") or 0,
        "typical_bonus": settings.get("typical_bonus") or 0.0,
        "tax_rate_pct": settings.get("tax_rate_pct"),
        "reinvest_pct": 100.0,
        "price_growth_pct_yr": 0.0,
        "reserve_target_pct": 2.0,
        "use_csp": False,
        "put_weekly_pct": (funds.get(fund) or {}).get("put_weekly_pct"),
        "put_assign_pct": 45.0,
        "months": DEFAULT_MONTHS,
        "target_monthly": (m.get("freedom") or {}).get("gross_monthly_target"),
        "funds": funds,
    }
