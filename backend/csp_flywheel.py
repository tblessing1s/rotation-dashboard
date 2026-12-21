"""CSP flywheel — get paid while waiting to buy an index fund (Travis, 2026-12-02).

Index mode's put strategy, SEPARATE from the covered-call engine and from both
existing put mechanisms (the single-stock CSP-entry route and the dry-powder
sleeve — different purpose, different strike rules, different risk posture; see
docs/audit/index-accumulation-phase0.md):

    cash ──sell a put──▶ premium ──assigned──▶ 100 shares = one block
      ▲                                              │
      └──────────── call premium ◀── covered calls ◀─┘

SUGGESTIONS ONLY. Nothing here places, books or cancels anything. The operator
places the put at Schwab (or logs it) and books its outcome through the existing
put events (put_opened / put_closed / put_assigned), which this module only READS.

Rules (Travis):
* the fund is the next block's fund (your ⭐ pick, else the automatic one);
* expiry: next weekly by default, monthly optional (a fund without weeklies uses
  monthly);
* strike by the market light — the put LADDER (see LADDER): green slightly ITM
  (≤3% above, |delta| ~0.60), yellow at/just below (~0.45), red below (~0.35);
  never deep ITM (nothing more than 3% above the price);
* contracts: as many as free cash above the call reserve secures (strike × 100
  each, no margin) — NO cap (Travis 2026-12-03: "I don't want a max on the amount
  of blocks or contracts"); a fund with a put open is offered another put while free
  cash secures one — each put's contracts on ONE order, rolled together;
* CSPs in every light (Travis, 2026-12-02: "we already know we want the shares —
  get them at a discount"); one put at a time;
* a recommended limit price (target = mid, a floor, the model's fair value);
* at 80% captured the put rolls to next week's (csp_autoroll.py, when granted);
* not assigned → the next week's put; assigned → the shares join the blocks
  (index_ledger counts put_assigned shares) and the calls take over.

Checks: bid-ask spread (warn over $0.10 or 10% of the premium), open interest at
the strike (warn under 100), and days to the next ex-dividend date (puts are
usually assigned AFTER the ex-date, not before; ETF ex-dates are often missing
from providers, so the next one is estimated from the fund's dividend history
and labelled so).

Tracking: each put's premium, commission and outcome, grouped into CAMPAIGNS (the
run of puts on one fund up to an assignment), with total premium and the
ADJUSTED cost basis = strike − premiums collected (after commissions and any
buy-back debits) per share. That adjusted basis is a DISPLAY figure: the
permanent record keeps assigned shares at the STRIKE and the premium as income
(the HARD_CFM_RULE in executor._put_assigned) — approved 2026-12-02.
"""
from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta

import config
import math

STRATEGY = "csp_flywheel"
LOT = config.SHARES_PER_LOT
DELTA_MIN, DELTA_MAX, DELTA_TARGET = 0.40, 0.50, 0.45
ATM_TOLERANCE_PCT = 0.5      # "at the money" = within 0.5% below the price
JUST_BELOW_PCT = 3.0          # a strike more than 3% under the price is not "just below"
SPREAD_MAX_DOLLARS = 0.10
SPREAD_MAX_PCT_OF_PREMIUM = 10.0
MIN_OPEN_INTEREST = 100
WEEKLY_DTE = (1, 10)          # the next weekly expiration
MONTHLY_DTE = (14, 45)        # the next monthly expiration
PUT_EVENTS = ("put_opened", "put_closed", "put_assigned")


def size(spendable: float | None, strike: float) -> dict:
    """How many contracts to suggest. PURE. As many as free cash secures (strike ×
    100 each) — no cap; at least 1 (a shortfall shows as need_cash)."""
    per = strike * LOT
    fits = int(spendable // per) if (spendable is not None and per > 0) else None
    n = max(1, fits) if fits is not None else 1
    return {"contracts": n, "fits": fits, "limited_by": "cash" if fits is not None else "unknown"}


# ---------------------------------------------------------------------------
# Picking the put (pure)
# ---------------------------------------------------------------------------
def _third_friday(y: int, m: int) -> date:
    d = date(y, m, 15)
    while d.weekday() != 4:
        d += timedelta(days=1)
    return d


def choose_expiration(contracts: list[dict], cadence: str, today: date) -> str | None:
    """The entry week's weekly (Mon–Wed: this week, Thu+: next week) or the next
    standard monthly (14–45 days)."""
    exps = sorted({c.get("expiration") for c in contracts if c.get("expiration")})
    days = {}
    for e in exps:
        try:
            days[e] = (date.fromisoformat(str(e)[:10]) - today).days
        except ValueError:
            continue
    if cadence == "monthly":
        lo, hi = MONTHLY_DTE
        monthly = [e for e, n in days.items() if lo <= n <= hi
                   and date.fromisoformat(e[:10]) == _third_friday(int(e[:4]), int(e[5:7]))]
        pool = monthly or [e for e, n in days.items() if lo <= n <= hi]
    else:
        # A new put's week (market_calendar.entry_weekly_expiration): Mon–Wed this
        # week's weekly, Thursday or later next week's — the listed expiration on
        # that date, else the first one after it (never a daily before it).
        import market_calendar
        target = market_calendar.entry_weekly_expiration(today)
        tn = (target - today).days
        lo, hi = WEEKLY_DTE
        pool = [e for e, n in days.items() if tn <= n <= max(hi, tn + 6)]
    return min(pool, key=lambda e: days[e]) if pool else None


def _mid(c: dict) -> float | None:
    bid, ask = c.get("bid"), c.get("ask")
    if bid is not None and ask is not None and ask >= bid and ask > 0:
        return round((bid + ask) / 2, 4)
    return c.get("mark")


def _abs_delta(c: dict, spot: float) -> float | None:
    import indicators
    mid = _mid(c)
    d, _iv = indicators.put_greeks(spot, c.get("strike"), c.get("dte"), mid,
                                   reported_iv=c.get("volatility"))
    if d is None and c.get("delta") is not None:
        d = c.get("delta")
    return round(abs(float(d)), 4) if d is not None else None


# The put ladder mirrors the covered-call ladder (Travis, 2026-12-02: "we know we
# want the shares — get them at a discount with CSPs" in every light):
#   GREEN  slightly ITM (≤3% ABOVE the price), |delta| ~0.60 — likely assigned;
#          the extra premium is the discount on a block that keeps rising;
#   YELLOW at / just below (≤3% below), |delta| ~0.45;
#   RED    below (≤5% below), |delta| ~0.35 — a bigger discount while it falls.
# Never deep ITM: nothing more than 3% above the price, ever.
LADDER = {
    "green": {"band": (0.55, 0.65), "target": 0.60, "above_pct": 3.0, "below_pct": 0.0},
    "yellow": {"band": (0.40, 0.50), "target": 0.45, "above_pct": 0.0, "below_pct": 3.0},
    "red": {"band": (0.30, 0.40), "target": 0.35, "above_pct": 0.0, "below_pct": 5.0},
}


# ---------------------------------------------------------------------------
# The recommended BUY price for the shares (Travis, 2026-12-02) — "a price I'm
# happy to pay", from the fund's own chart, by the market light:
#   GREEN  about today's price (or its 10-day average if lower) — it's rising;
#   YELLOW the lower of the 20-day average and today − ½ ATR — a normal week's dip;
#   RED    the lower of the 50-day average and today − 1 ATR — a deeper discount.
# It DRIVES the strike: the put whose strike − premium (what you pay if assigned)
# lands closest to, without going over, this price.
# ---------------------------------------------------------------------------
BUY_PRICE_RULES = {
    "green": {"ma": 10, "atr_mult": 0.0, "label": "about today's price (10-day average if lower)"},
    "yellow": {"ma": 20, "atr_mult": 0.5, "label": "lower of the 20-day average and today − ½ ATR"},
    "red": {"ma": 50, "atr_mult": 1.0, "label": "lower of the 50-day average and today − 1 ATR"},
}


def buy_price(df, spot: float | None, light: str | None) -> dict | None:
    """The recommended buy price for one fund today. None without price history."""
    import indicators
    if df is None or getattr(df, "empty", True):
        return None
    spot = float(spot) if spot else indicators.last(df)
    if not spot:
        return None
    key = light if light in BUY_PRICE_RULES else "yellow"
    rule = BUY_PRICE_RULES[key]
    ma = indicators.sma(df, rule["ma"])
    atr = indicators.atr(df) if len(df) > config.ATR_WINDOW else None
    pull = spot - rule["atr_mult"] * atr if (atr is not None and rule["atr_mult"]) else spot
    candidates = {"today": spot, f"{rule['ma']}-day average": ma,
                  ("today − ATR" if rule["atr_mult"] == 1 else "today − ½ ATR") if rule["atr_mult"] else "today": pull}
    vals = {k: float(v) for k, v in candidates.items() if v}
    basis, price = min(vals.items(), key=lambda kv: kv[1])
    return {"price": round(price, 2), "basis": basis, "light": key, "rule": rule["label"],
            "ma": round(ma, 2) if ma else None, "atr": round(atr, 2) if atr else None,
            "spot": round(spot, 2), "discount_pct": round((spot - price) / spot * 100, 2)}


def ma_levels(df, spot: float | None, cost: float | None = None) -> dict | None:
    """The fund's 50- and 200-day moving averages against today's price — how far
    it is from the levels a pullback most often stalls at — and, given ``cost``
    (what the shares would cost you if assigned), where that sits against them.
    PURE, display only. None without enough history for the 50-day."""
    import indicators
    if df is None or getattr(df, "empty", True):
        return None
    spot = float(spot) if spot else indicators.last(df)
    m50 = indicators.sma(df, 50)
    if not spot or not m50:
        return None
    m200 = indicators.sma(df, 200) if len(df) >= 200 else None

    def gap(ma):
        return round((ma - spot) / spot * 100.0, 1) if ma else None      # −4.0 = 4% under today

    out = {"spot": round(spot, 2), "ma50": round(float(m50), 2), "ma200": round(float(m200), 2) if m200 else None,
           "ma50_pct": gap(m50), "ma200_pct": gap(m200),
           "above_50": spot >= m50, "above_200": (spot >= m200) if m200 else None,
           "trend": ("up" if m50 >= m200 else "down") if m200 else None}
    if m200 is None:
        read = (f"Above its 50-day average (${m50:.2f}, {abs(gap(m50)):.1f}% below)." if spot >= m50 else
                f"Below its 50-day average (${m50:.2f}). Not enough history for the 200-day.")
    elif spot >= m50 and spot >= m200:
        lo, hi = sorted([(m50, "50-day"), (m200, "200-day")], reverse=True)
        read = (f"Above both averages{' in an uptrend' if m50 >= m200 else ''}. On a pullback the "
                f"{lo[1]} (${lo[0]:.2f}, {abs(gap(lo[0])):.1f}% below) is the first level that often "
                f"holds, then the {hi[1]} (${hi[0]:.2f}, {abs(gap(hi[0])):.1f}% below).")
    elif spot < m50 and spot >= m200:
        read = (f"Below its 50-day (${m50:.2f}) but above its 200-day — the 200-day (${m200:.2f}, "
                f"{abs(gap(m200)):.1f}% below) is the next level to watch.")
    elif spot >= m50:
        read = (f"Back above its 50-day (${m50:.2f}) but still under its 200-day (${m200:.2f}, "
                f"{gap(m200):.1f}% above) — a long-term downtrend until it clears that.")
    else:
        read = (f"Below both averages (50-day ${m50:.2f}, 200-day ${m200:.2f}) — no average under the "
                f"price to lean on, so a drop can run further. Be choosy about the strike.")
    if cost:
        c = float(cost)
        under = [nm for ma, nm in ((m50, "50-day"), (m200, "200-day")) if ma and c <= ma]
        over = [nm for ma, nm in ((m50, "50-day"), (m200, "200-day")) if ma and c > ma]
        out["cost"] = round(c, 2)
        out["cost_under"] = under
        if under and not over:
            read += f" Your cost if assigned (${c:.2f}) is under both averages — a price the fund has been above."
        elif under:
            read += f" Your cost if assigned (${c:.2f}) is under the {under[0]} but above the {over[0]}."
        else:
            read += f" Your cost if assigned (${c:.2f}) is above both averages."
    out["read"] = read
    out["note"] = "Averages are guides where pullbacks often pause — not floors."
    return out


# ---------------------------------------------------------------------------
# Each fund's OWN light — the CFM Symbol Genius lights (symbol_genius): close vs
# the 50-day, 50-day vs 200-day, Parabolic SAR, 10-day momentum; 4/4 green =
# GREEN, 3 = YELLOW, ≤2 = RED. A put follows the WORSE of the market light and
# the fund's light, so a fund falling on its own gets the red rung (a low put)
# even on a green market day.
# ---------------------------------------------------------------------------
LIGHT_RANK = {"red": 0, "yellow": 1, "green": 2}
LIGHT_LABELS = {"close_vs_ma": "above its 50-day", "structure": "50-day above 200-day",
                "sar": "SAR under the price", "momentum": "10-day momentum up"}


def fund_light(df) -> dict | None:
    """The fund's Symbol Genius light: color, greens of 4, and each light. PURE.
    None without price history."""
    import symbol_genius
    if df is None or getattr(df, "empty", True):
        return None
    r = symbol_genius.compute(df)
    lights = {k: (r["lights"].get(k) or {}).get("signal") for k in symbol_genius.LIGHT_KEYS}
    return {"color": r["color"], "greens": r["greens"], "insufficient": r["insufficient"],
            "lights": [{"key": k, "label": LIGHT_LABELS.get(k, k), "signal": s} for k, s in lights.items()]}


def put_light(market: str | None, fund: dict | str | None) -> dict:
    """Which light a put on this fund follows: the worse of the market's and the
    fund's own. PURE. ``used`` is the light; ``source`` says which set it."""
    f = fund.get("color") if isinstance(fund, dict) else fund
    m = market if market in LIGHT_RANK else None
    f = f if f in LIGHT_RANK else None
    if f is None and m is None:
        return {"used": None, "market": market, "fund": None, "source": "none"}
    if f is None or (m is not None and LIGHT_RANK[m] <= LIGHT_RANK[f]):
        return {"used": m, "market": m, "fund": f, "source": "market"}
    return {"used": f, "market": m, "fund": f, "source": "fund"}


def fund_light_for(ticker: str, df=None) -> dict | None:
    """``fund_light`` from the cached daily bars (best-effort, never raises)."""
    try:
        if df is None:
            import data_handler
            df = data_handler.get_daily(ticker)
        return fund_light(df)
    except Exception:  # noqa: BLE001 — display/ladder input; missing = market light alone
        return None


def rung(light: str | None) -> dict:
    return LADDER.get(light or "", LADDER["yellow"])


def pick_strike(contracts: list[dict], spot: float, expiration: str, light: str | None = None,
                max_strike: float | None = None, target: float | None = None) -> dict | None:
    """The ladder rung for this light: strikes inside its price window (never more
    than 3% above the price), |delta| closest to its target inside its band — else
    the closest to the band still inside the window. ``max_strike`` caps the
    strike (a roll whose extra collateral must fit your free cash)."""
    r = rung(light)
    lo_k = spot * (1 - r["below_pct"] / 100.0)
    hi_k = spot * (1 + r["above_pct"] / 100.0)
    if r["above_pct"] == 0:
        hi_k = spot
    if r["below_pct"] == 0:
        lo_k = spot * (1 - ATM_TOLERANCE_PCT / 100.0)   # green may fall back to at-the-money
    rows = []
    for c in contracts:
        k = c.get("strike")
        if c.get("expiration") != expiration or not k:
            continue
        if not (lo_k - 1e-9 <= k <= hi_k + 1e-9):
            continue
        if max_strike is not None and k > max_strike + 1e-9:
            continue
        mid = _mid(c)
        if not mid or mid <= 0:
            continue
        rows.append({**c, "premium_per_share": mid, "abs_delta": _abs_delta(c, spot)})
    if not rows:
        return None
    dmin, dmax = r["band"]
    in_band = [x for x in rows if x["abs_delta"] is not None and dmin <= x["abs_delta"] <= dmax]
    if target:
        # The recommended buy price drives it: what you'd pay if assigned
        # (strike − premium) closest to the target without going over — in the
        # light's delta band when possible, else anywhere in its window; if
        # nothing gets under the target, the one closest above it.
        for x in rows:
            x["effective_cost"] = round(float(x["strike"]) - x["premium_per_share"], 4)
        for pool in (in_band, rows):
            under = [x for x in pool if x["effective_cost"] <= target + 1e-9]
            if under:
                best = max(under, key=lambda x: (x["effective_cost"], -abs(
                    (x["abs_delta"] if x["abs_delta"] is not None else r["target"]) - r["target"])))
                best.update(in_delta_band=bool(in_band) and best in in_band, under_target=True,
                            rung=light if light in LADDER else "yellow")
                return best
        best = min(in_band or rows, key=lambda x: x["effective_cost"])
        best.update(in_delta_band=bool(in_band) and best in in_band, under_target=False,
                    rung=light if light in LADDER else "yellow")
        return best
    pool = in_band or [x for x in rows if x["abs_delta"] is not None] or rows
    if r["above_pct"] > 0 and not in_band:
        # Green with nothing in band: prefer a strike at/above the price.
        above = [x for x in pool if x["strike"] >= spot - 1e-9]
        pool = above or pool

    def dist(x):
        return abs((x["abs_delta"] if x["abs_delta"] is not None else r["target"]) - r["target"])
    best = min(pool, key=lambda x: (dist(x), -x["strike"]))
    best["in_delta_band"] = bool(in_band)
    best["rung"] = light if light in LADDER else "yellow"
    return best


# ---------------------------------------------------------------------------
# Put entry v2 (Index Accumulation Rules Spec, 2026-12-04) — pure pieces.
# The book's switch (``rules_version``) picks v1 (everything above) or v2.
# ---------------------------------------------------------------------------
RULES_KEY = "index_rules_version"
LIGHT_ORDER = ("green", "yellow", "red")


def rules_version(state: dict | None) -> str:
    v = ((state or {}).get("metadata") or {}).get(RULES_KEY)
    return v if v in config.INDEX_RULES_VERSIONS else config.INDEX_RULES_DEFAULT


def set_rules_version(v: str) -> dict:
    import logging_handler as log
    if v not in config.INDEX_RULES_VERSIONS:
        raise ValueError(f"version must be one of {', '.join(config.INDEX_RULES_VERSIONS)}")
    log.mutate_state(lambda st: st.setdefault("metadata", {}).__setitem__(RULES_KEY, v))
    return {"version": v, "versions": list(config.INDEX_RULES_VERSIONS)}


def entry_window_v2(today: date, reentry: bool = False) -> dict:
    """Routine entries Thursday/Friday; a re-entry (a put on the fund just ended)
    any day. PURE."""
    routine = today.weekday() in config.PUT_V2_ENTRY_WEEKDAYS
    if routine:
        return {"open": True, "kind": "routine", "why": None}
    if reentry:
        return {"open": True, "kind": "reentry", "why": None}
    nxt = today + timedelta(days=(config.PUT_V2_ENTRY_WEEKDAYS[0] - today.weekday()) % 7)
    return {"open": False, "kind": "routine", "next_day": nxt.isoformat(),
            "why": (f"Routine put entries are Thursday or Friday (5–9 days out). The next one is "
                    f"{nxt.strftime('%A %b %d')}; here's the put it would sell today.")}


RED_TRANCHE_KEY = "index_red_tranche"


def red_tranche_enabled(state: dict | None) -> bool:
    """Per-book switch (default OFF): step into a red fund you already hold."""
    return bool(((state or {}).get("metadata") or {}).get(RED_TRANCHE_KEY))


RED_TRANCHE_NEW_KEY = "index_red_tranche_new"


def red_tranche_new_enabled(state: dict | None) -> bool:
    """Sub-switch (default OFF): the red tranche may also START a red fund the book
    doesn't hold yet — its first put is one contract, like every step."""
    return bool(((state or {}).get("metadata") or {}).get(RED_TRANCHE_NEW_KEY))


def set_red_tranche(on: bool | None = None, new: bool | None = None) -> dict:
    import logging_handler as log

    def fn(st):
        md = st.setdefault("metadata", {})
        if on is not None:
            md[RED_TRANCHE_KEY] = bool(on)
        if new is not None:
            md[RED_TRANCHE_NEW_KEY] = bool(new)
    log.mutate_state(fn)
    st = log.load_state()
    return {"red_tranche": red_tranche_enabled(st), "red_tranche_new": red_tranche_new_enabled(st)}


def _recent_put_opens(camps: list[dict], ticker: str, today: date, days: int) -> list[date]:
    out = []
    since = today - timedelta(days=days)
    for c in camps:
        if c.get("ticker") != ticker:
            continue
        for leg in c.get("puts") or []:
            try:
                d = date.fromisoformat(str(leg.get("opened") or "")[:10])
            except ValueError:
                continue
            if d >= since:
                out.append(d)
    return out


def red_tranche_gate(*, today: date, opened: list[date], effective_cost: float | None,
                     cost_now: float | None, max_steps: int, spacing_days: int) -> str | None:
    """Why a red-tranche step must wait, or None when it may go. PURE.
    ``opened``: dates puts were opened on the fund inside the window."""
    if len(opened) >= max_steps:
        return (f"{len(opened)} puts opened on it in the last {config.INDEX_RED_TRANCHE_WINDOW_DAYS} days — "
                f"that's the {max_steps}-step limit; it waits for the light to turn yellow or the window to pass.")
    if opened and (today - max(opened)).days < spacing_days:
        nxt = max(opened) + timedelta(days=spacing_days)
        return f"one red step a week — the next is {nxt.strftime('%a %b %d')} or later."
    if cost_now is not None and effective_cost is not None and effective_cost >= cost_now - 1e-9:
        return (f"it would enter at ${effective_cost:.2f}, not below your adjusted cost ${cost_now:.2f} — "
                "it wouldn't pull the average down.")
    return None


def red_tranche_puts(state: dict, metrics: dict, camps: list[dict], pending: list[dict], market: str | None,
                     today: date, free: float | None, *, version: str, set_aside: float, committed: float,
                     fetch_chain=None) -> dict:
    """The red tranche: one-contract puts on RED deck funds the book already holds
    (shares, an open put or an assignment waiting). Returns {"puts": [...], "waits":
    [{ticker, why}]}. Read-only; the puts ride the ordinary one-tap entry. See
    ``config.INDEX_RED_TRANCHE_*``."""
    import entry_ladder
    import fund_deck
    import index_roll_rules
    import swap_opportunities
    out: dict = {"puts": [], "waits": []}
    if not red_tranche_enabled(state) or free is None:
        return out
    deck = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    lots = swap_opportunities.tax_lots(state)
    pend = {str(a.get("ticker") or "").upper() for a in pending or []}
    for t in fund_order(metrics, deck):
        if entry_light(t, market) != "red":
            continue
        current = next((c for c in camps if c["ticker"] == t and c["status"] == "open"), None)
        legs = open_legs(current or {})
        held = sum(int(l["qty"]) for l in lots.get(t, []))
        owned = held >= LOT or bool(legs) or t in pend
        if not owned and not red_tranche_new_enabled(state):
            continue                                   # a fund you don't hold stays blocked (unless "new funds" is on)
        if t in pend:
            continue                                   # an assignment waiting is settled first
        reentry = is_reentry(camps, t, today)
        if version == "v2" and not entry_window_v2(today, reentry)["open"]:
            out["waits"].append({"ticker": t, "why": "not an entry day (Thursday/Friday, or a re-entry)."})
            continue
        try:
            spot, chain = (fetch_chain or _fetch_chain)(t)
        except Exception:  # noqa: BLE001 — skip a fund whose chain won't load
            continue
        put, bp, err = build_put(t, spot, chain, "weekly", market, today, free, current, version=version,
                                 reentry=reentry, set_aside=set_aside, committed=committed, first=False)
        if not put:
            out["waits"].append({"ticker": t, "why": err or "no put fits on the chain."})
            continue
        n_legs = [{"strike": float(p["strike"]), "contracts": int(p.get("contracts") or 0),
                   "premium_per_share": (float(p["premium"]) / (int(p["contracts"]) * LOT)) if p.get("contracts") else 0.0}
                  for p in legs]
        adj = index_roll_rules._adjusted_basis(state, t)["adjusted"]
        shares_now, cost_now = entry_ladder.cost_position(held, adj, n_legs)
        why = red_tranche_gate(today=today, opened=_recent_put_opens(camps, t, today, config.INDEX_RED_TRANCHE_WINDOW_DAYS),
                               effective_cost=put["effective_cost"], cost_now=cost_now,
                               max_steps=config.INDEX_RED_TRANCHE_MAX_STEPS,
                               spacing_days=config.INDEX_RED_TRANCHE_SPACING_DAYS)
        if why:
            out["waits"].append({"ticker": t, "why": why})
            continue
        strike, prem = float(put["strike"]), float(put["premium_per_share"])
        cash_req = round(strike * LOT, 2)
        if version == "v2":
            sz = size_v2(free, set_aside, strike, "red", committed, first=False)
            if sz["contracts"] < 1:
                out["waits"].append({"ticker": t, "why": f"red light: at most {sz['cap_pct']:g}% of free cash goes to puts, and that's used."})
                continue
        elif free - committed < cash_req:
            out["waits"].append({"ticker": t, "why": f"one contract needs ${cash_req:,.0f} of free cash."})
            continue
        put.update(contracts=1, premium_total=round(prem * LOT, 2), cash_required=cash_req, cash_ok=True,
                   basis_if_assigned=round(strike - prem - ((current or {}).get("net_premium") or 0) / LOT, 2))
        put["red_tranche"] = {"step": len(_recent_put_opens(camps, t, today, config.INDEX_RED_TRANCHE_WINDOW_DAYS)) + 1,
                              "max_steps": config.INDEX_RED_TRANCHE_MAX_STEPS, "cost_now": cost_now,
                              "new_fund": not owned,
                              "cost_after": entry_ladder.blend(shares_now, cost_now, LOT, put["effective_cost"])}
        put["cadence"] = "weekly"
        put["buy_price"] = bp
        out["puts"].append(put)
        committed += cash_req
    return out


def is_reentry(camps: list[dict], ticker: str, today: date) -> bool:
    """A put on this fund expired, was closed or was rolled away in the last
    PUT_V2_REENTRY_WINDOW_DAYS — its cash re-enters any day. PURE."""
    since = today - timedelta(days=config.PUT_V2_REENTRY_WINDOW_DAYS)
    for c in camps:
        if c.get("ticker") != ticker:
            continue
        for leg in c.get("puts") or []:
            if leg.get("outcome") in ("expired", "closed"):
                try:
                    if date.fromisoformat(str(leg.get("closed") or "")[:10]) >= since:
                        return True
                except ValueError:
                    continue
    return False


def choose_expiration_v2(contracts: list[dict], today: date, reentry: bool = False) -> str | None:
    """Routine: the expiration 5–9 days out (the following week's). Re-entry, or
    none in that window: the nearest at least 5 days out. PURE."""
    days = {}
    for e in {c.get("expiration") for c in contracts if c.get("expiration")}:
        try:
            days[e] = (date.fromisoformat(str(e)[:10]) - today).days
        except ValueError:
            continue
    lo, hi = config.PUT_V2_DTE
    window = [e for e, n in days.items() if lo <= n <= hi]
    if window and not reentry:
        return min(window, key=lambda e: days[e])
    later = [e for e, n in days.items() if n >= config.PUT_V2_REENTRY_MIN_DTE]
    return min(later, key=lambda e: days[e]) if later else None


def step_down(light: str | None, iv_rank: float | None) -> dict:
    """High IV rank moves the put one row down (green→yellow→red; red stays red).
    Off until PUT_V2_IV_STEPDOWN_ENABLED. PURE."""
    light = light if light in LIGHT_ORDER else "yellow"
    on = config.PUT_V2_IV_STEPDOWN_ENABLED
    high = iv_rank is not None and iv_rank > config.PUT_V2_IV_RANK_THRESHOLD
    used = LIGHT_ORDER[min(2, LIGHT_ORDER.index(light) + 1)] if (on and high) else light
    return {"light": used, "stepped": used != light, "enabled": on, "iv_rank": iv_rank, "high": high}


def pick_strike_v2(contracts: list[dict], spot: float, expiration: str, light: str | None,
                   target: float | None = None) -> tuple[dict | None, str | None]:
    """The v2 strike. PURE. Returns (pick, reason-if-none).
    GREEN: the strike nearest the price. YELLOW/RED: the HIGHEST strike whose
    strike − premium is at or under the buy price (``target``); with no price
    history, the strike nearest the middle of the light's delta band. The delta
    band is a check, never the picker."""
    light = light if light in config.PUT_V2_DELTA else "yellow"
    dlo, dhi = config.PUT_V2_DELTA[light]
    rows = []
    for c in contracts:
        k = c.get("strike")
        if c.get("expiration") != expiration or not k:
            continue
        mid = _mid(c)
        if not mid or mid <= 0:
            continue
        x = {**c, "premium_per_share": mid, "abs_delta": _abs_delta(c, spot)}
        x["effective_cost"] = round(float(k) - mid, 4)
        x["in_delta_band"] = x["abs_delta"] is not None and dlo <= x["abs_delta"] <= dhi
        rows.append(x)
    if not rows:
        return None, "No put on that expiration has a usable quote."
    if light == "green":
        best = min(rows, key=lambda x: (abs(float(x["strike"]) - spot), float(x["strike"])))
        best.update(rung="green", under_target=None)
        return best, None
    if target:
        under = [x for x in rows if x["effective_cost"] <= target + 1e-9]
        if not under:
            low = min(rows, key=lambda x: x["effective_cost"])
            return None, (f"No strike gets the shares to the buy price ${target:.2f} — the lowest "
                          f"quoted is the {float(low['strike']):g} at ${low['effective_cost']:.2f}.")
        best = max(under, key=lambda x: float(x["strike"]))
        best.update(rung=light, under_target=True)
        return best, None
    mid_d = (dlo + dhi) / 2
    with_d = [x for x in rows if x["abs_delta"] is not None]
    if not with_d:
        return None, "No buy price and no deltas on the chain to place the strike."
    best = min(with_d, key=lambda x: (abs(x["abs_delta"] - mid_d), -float(x["strike"])))
    best.update(rung=light, under_target=None)
    return best, None


def min_premium(extrinsic: float, strike: float, dte: int) -> dict:
    """Time value as % of the strike per week vs the minimum. PURE."""
    pct = (extrinsic / strike * 100.0 * 7.0 / max(1, dte)) if strike else 0.0
    m = config.PUT_V2_MIN_TIME_VALUE_PCT_WEEK
    return {"pct_per_week": round(pct, 3), "min_pct": m, "passes": pct + 1e-9 >= m,
            "enforced": config.PUT_V2_MIN_PREMIUM_ENFORCED}


def size_v2(free: float | None, set_aside: float, strike: float, light: str | None,
            committed: float = 0.0, first: bool = True) -> dict:
    """Contracts under the light's cap of free cash, ALL funds together: total put
    collateral (already set aside + earlier puts in this suggestion + this one)
    stays within cap × (free + set aside). One contract is always allowed when
    free cash covers exactly one (the first put only). PURE."""
    per = strike * LOT
    cap = config.PUT_V2_CASH_CAP.get(light or "", config.PUT_V2_CASH_CAP["yellow"])
    if free is None or per <= 0:
        return {"contracts": 1, "fits": None, "limited_by": "unknown", "cap_pct": cap * 100}
    avail = max(0.0, free - committed)
    base = free + float(set_aside or 0)
    budget = max(0.0, cap * base - float(set_aside or 0) - committed)
    fits = int(avail // per)
    n = min(fits, int(budget // per))
    exception = False
    if n == 0 and first and fits == 1:
        n, exception = 1, True
    return {"contracts": n, "fits": fits, "cap_pct": round(cap * 100, 1), "budget": round(budget, 2),
            "limited_by": ("single_contract" if exception else "cap" if n < fits else "cash"),
            "single_contract_exception": exception}


def atm_iv(contracts: list[dict], spot: float, expiration: str | None) -> float | None:
    """Implied volatility (percent) of the put nearest the price. PURE."""
    rows = [c for c in contracts if c.get("volatility") and (expiration is None or c.get("expiration") == expiration)]
    if not rows or not spot:
        return None
    try:
        return float(min(rows, key=lambda c: abs(float(c["strike"]) - spot))["volatility"])
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# The recommended price (Travis, 2026-12-02)
# ---------------------------------------------------------------------------
PENNY_TICKERS = {"SPY", "QQQ", "IWM"}
MODEL_DEV_MAX_PCT = 15.0


def tick_size(ticker: str, price: float) -> float:
    """Option price increment: penny-pilot names trade in $0.01; others $0.01
    under $3 and $0.05 from $3."""
    return 0.01 if (ticker or "").upper() in PENNY_TICKERS or price < 3 else 0.05


def round_tick(x: float, tick: float, down: bool = True) -> float:
    import math
    n = x / tick
    n = math.floor(n + 1e-9) if down else math.ceil(n - 1e-9)
    return round(n * tick, 2)


def model_put_price(spot: float, strike: float, dte: int, iv_pct: float | None,
                    dividend: float | None = None, ex_days: int | None = None) -> float | None:
    """Black–Scholes put value from the chain's implied volatility. A dividend
    whose ex-date falls on or before the expiration comes off the price first
    (escrowed-dividend model): the shares drop by about the dividend on the
    ex-date, so the put is worth about that much more — ignoring it read a fund
    going ex-dividend this week (SCHD/EEM in December) as quoted far above fair."""
    import indicators
    if not (spot and strike and dte and iv_pct) or iv_pct <= 0:
        return None
    s = float(spot)
    if dividend and ex_days is not None and 0 <= ex_days <= dte:
        s -= float(dividend) * math.exp(-config.RISK_FREE_RATE * ex_days / 365.0)
    try:
        return round(indicators._bs_put_price(s, float(strike), max(dte, 1) / 365.0,
                                              config.RISK_FREE_RATE, float(iv_pct) / 100.0), 4)
    except Exception:  # noqa: BLE001
        return None


def entry_price(c: dict, spot: float, dte: int, ticker: str, dividend: dict | None = None,
                today: date | None = None) -> dict:
    """Selling a put: target = the mid; floor = mid − ¼ of the spread (never
    below the bid); the natural is the bid; plus the model's fair value and a
    warning when the market mid is more than 15% away from it. Only a mid BELOW
    the model (selling cheap on a possibly stale quote) blocks the one-tap entry
    (``model_blocks``); a mid above it is a warning — the model's volatility input
    was the usual culprit (EEM/SCHD, December 2026), and it stopped real entries."""
    bid, ask = c.get("bid"), c.get("ask")
    mid = _mid(c)
    if mid is None:
        return {}
    tk = tick_size(ticker, mid)
    spread = (ask - bid) if (bid is not None and ask is not None) else 0.0
    target = round_tick(mid, tk, down=True)
    floor = max(bid or 0.0, round_tick(mid - spread / 4.0, tk, down=False))
    div_amt, ex_days, div_used = None, None, None
    if dividend and dividend.get("ex_date") and dividend.get("amount"):
        try:
            ex_days = (date.fromisoformat(str(dividend["ex_date"])[:10]) - (today or date.today())).days
            div_amt = float(dividend["amount"])
        except (TypeError, ValueError):
            div_amt, ex_days = None, None
        if div_amt and ex_days is not None and 0 <= ex_days <= dte:
            div_used = {"amount": round(div_amt, 4), "ex_date": str(dividend["ex_date"])[:10],
                        "source": dividend.get("source")}
    model = model_put_price(spot, c.get("strike"), dte, c.get("volatility"),
                            div_amt if div_used else None, ex_days if div_used else None)
    dev = round((mid - model) / model * 100, 1) if model else None
    iv = c.get("volatility")
    iv_txt = f" (model uses Schwab's {float(iv):.0f}% volatility)" if iv else ""
    warning, blocks = None, False
    if dev is not None and dev > MODEL_DEV_MAX_PCT:
        # The market pays MORE than the model: in the seller's favour. Usually the
        # model's volatility input is low, not the quote — so warn, never refuse
        # (the tap re-reads a fresh quote, and the limit never goes below the floor).
        warning = (f"The market mid is {dev:.0f}% above the model's fair value{iv_txt}. Selling above "
                   "the model is in your favour; check the bid/ask at Schwab matches before you tap.")
    elif dev is not None and dev < -MODEL_DEV_MAX_PCT:
        # The market pays LESS than the model: you'd sell cheap on a possibly stale quote.
        warning = (f"The market mid is {abs(dev):.0f}% below the model's fair value{iv_txt} — the quote "
                   "may be stale; check it before trading.")
        blocks = True
    return {"target": target, "floor": round(min(floor, target), 2), "natural": bid, "tick": tk,
            "model": round(model, 2) if model is not None else None, "model_dev_pct": dev,
            "model_iv": float(iv) if iv else None, "model_dividend": div_used,
            "model_warning": warning, "model_blocks": blocks}


def _dividend_for(ticker: str, today: date) -> dict | None:
    """The next dividend (cache-only) for the model price; None when unknown."""
    try:
        import index_roll_rules
        return index_roll_rules.dividend_for(ticker, today)
    except Exception:  # noqa: BLE001 — the model just prices without it
        return None


def roll_price(old: dict, new: dict, ticker: str) -> dict:
    """A roll's net credit: target = new mid − old mid; floor = target − ½ of the
    two legs' combined spread, never below a $0.05 credit."""
    om, nm = _mid(old), _mid(new)
    if om is None or nm is None:
        return {}
    net = nm - om
    tk = tick_size(ticker, max(nm, om))
    spread = sum((x.get("ask") or 0) - (x.get("bid") or 0) for x in (old, new))
    target = round_tick(net, tk, down=True)
    floor = max(MIN_ROLL_CREDIT, round_tick(net - spread / 2.0, tk, down=False))
    return {"target": target, "floor": round(min(floor, target), 2), "tick": tk,
            "natural": round((new.get("bid") or 0) - (old.get("ask") or 0), 2),
            "credit_ok": target >= MIN_ROLL_CREDIT}


MIN_ROLL_CREDIT = 0.05


def checks_for(c: dict) -> dict:
    """Spread and open-interest checks for one contract."""
    bid, ask, prem = c.get("bid"), c.get("ask"), c.get("premium_per_share")
    spread = round(ask - bid, 2) if bid is not None and ask is not None else None
    spread_pct = round(spread / prem * 100, 1) if spread is not None and prem else None
    oi = c.get("open_interest")
    try:
        oi = int(oi) if oi is not None else None
    except (TypeError, ValueError):
        oi = None
    warnings = []
    if spread is None:
        warnings.append("No bid/ask quoted — check the spread before trading.")
    elif spread > SPREAD_MAX_DOLLARS or (spread_pct is not None and spread_pct > SPREAD_MAX_PCT_OF_PREMIUM):
        warnings.append(f"Wide spread: ${spread:.2f} ({spread_pct:.0f}% of the premium) — "
                        f"over ${SPREAD_MAX_DOLLARS:.2f} or {SPREAD_MAX_PCT_OF_PREMIUM:.0f}%. "
                        "Use a limit order at the mid or skip.")
    if oi is None:
        warnings.append("Open interest unknown at this strike.")
    elif oi < MIN_OPEN_INTEREST:
        warnings.append(f"Thin market: open interest {oi} (under {MIN_OPEN_INTEREST}).")
    return {"bid": bid, "ask": ask, "spread": spread, "spread_pct_of_premium": spread_pct,
            "open_interest": oi, "warnings": warnings}


# ---------------------------------------------------------------------------
# Ex-dividend (provider, else estimated from history)
# ---------------------------------------------------------------------------
def estimate_next_ex_date(ex_dates: list[str], today: date) -> str | None:
    """Project the next ex-date from past ones (median gap). PURE."""
    ds = sorted({date.fromisoformat(str(x)[:10]) for x in ex_dates if x})
    if len(ds) < 2:
        return None
    gap = statistics.median((b - a).days for a, b in zip(ds, ds[1:]))
    if gap < 20:
        return None
    nxt = ds[-1]
    while nxt <= today:
        nxt += timedelta(days=gap)
    return nxt.isoformat()


def ex_dividend(ticker: str, today: date | None = None) -> dict:
    today = today or date.today()
    ex, source = None, "unknown"
    try:
        import dividends
        ev = dividends.cached_dividend(ticker) or {}
        if ev.get("ex_date") and ev["ex_date"] >= today.isoformat():
            ex, source = ev["ex_date"], "provider"
    except Exception:  # noqa: BLE001
        pass
    if ex is None:
        try:
            import dividend_history
            with dividend_history._lock:
                rec = dividend_history._read().get(ticker.upper()) or {}
            ex = estimate_next_ex_date([e.get("ex_date") for e in rec.get("events") or []], today)
            source = "estimated" if ex else "unknown"
        except Exception:  # noqa: BLE001
            ex = None
    days = (date.fromisoformat(ex) - today).days if ex else None
    return {"ex_date": ex, "days": days, "source": source,
            "note": "Puts are usually assigned AFTER the ex-dividend date, not before — "
                    "the dividend goes to whoever owns the shares on the ex-date."}


# ---------------------------------------------------------------------------
# Early-assignment watch (#6) — display/notify only, never a trade
# ---------------------------------------------------------------------------
EARLY_HIGH_MIN = 0.05      # $/share of time value at or under which exercise is likely
EARLY_WATCH_MIN = 0.15


def early_assignment(*, strike: float, expiration: str, spot: float | None, mid: float | None,
                     today: date, ex_date: str | None = None, dividend: float | None = None) -> dict:
    """How likely the open put is to be exercised BEFORE expiration. PURE.

    A put's holder gains by exercising early when it is in the money and its
    remaining time value is worth less than the interest they'd earn on the strike
    cash received now (carry = strike × r × days left / 365). An upcoming ex-dividend
    date before expiration HOLDS them off: the dividend drops the price on the
    ex-date, which the put gains, so they wait until after it. Early assignment is
    not a loss for the flywheel — the block arrives sooner and all premium is kept —
    so this only warns (have the cash; confirm it; plant the first call)."""
    out = {"level": "none", "strike": strike, "expiration": expiration, "spot": spot, "mid": mid,
           "ex_date": ex_date, "dividend": dividend}
    if not spot or not strike:
        return {**out, "level": "unknown", "why": "No price for the fund right now."}
    try:
        exp = date.fromisoformat(str(expiration)[:10])
    except ValueError:
        return {**out, "level": "unknown", "why": "Unreadable expiration."}
    days = (exp - today).days
    intrinsic = max(float(strike) - float(spot), 0.0)
    out.update(days_left=days, intrinsic=round(intrinsic, 2))
    if intrinsic <= 0 or days <= 0:
        return {**out, "why": "Out of the money — no reason to exercise early."
                if intrinsic <= 0 else "Expires today."}
    if mid is None:
        return {**out, "level": "unknown", "why": "No quote on the put right now."}
    extrinsic = max(float(mid) - intrinsic, 0.0)
    carry = float(strike) * config.RISK_FREE_RATE * days / 365.0
    out.update(extrinsic=round(extrinsic, 2), carry=round(carry, 2))
    ex_ahead = bool(ex_date) and today.isoformat() < str(ex_date) <= exp.isoformat()
    if ex_ahead:
        return {**out, "level": "low",
                "why": (f"In the money by ${intrinsic:.2f}, but the ex-dividend date {ex_date} comes first — "
                        "put holders usually wait until after it (the dividend drop helps their put). "
                        "Watch from the day after.")}
    if extrinsic <= max(carry, EARLY_HIGH_MIN):
        level = "high"
    elif extrinsic <= max(2 * carry, EARLY_WATCH_MIN):
        level = "watch"
    else:
        level = "low"
    why = {"high": (f"In the money by ${intrinsic:.2f} with only ${extrinsic:.2f} of time value left "
                    f"(the holder earns about ${carry:.2f} of interest by exercising now) — the shares may "
                    f"arrive before {exp.isoformat()}."),
           "watch": (f"In the money by ${intrinsic:.2f}; ${extrinsic:.2f} of time value left — getting close "
                     "to where exercising early pays the holder."),
           "low": f"In the money by ${intrinsic:.2f}, but ${extrinsic:.2f} of time value keeps it alive."}[level]
    return {**out, "level": level, "why": why,
            "what_to_do": ("Nothing to trade: the cash is already set aside and you keep all the premium. "
                           "If Schwab assigns it, confirm the assignment and plant the first call.")
            if level in ("high", "watch") else None}


def quote_for(contracts: list[dict], strike: float, expiration: str) -> float | None:
    """The mid of one put in a parsed chain."""
    c = next((x for x in contracts if str(x.get("expiration"))[:10] == str(expiration)[:10]
              and abs(float(x.get("strike") or 0) - float(strike)) < 1e-6), None)
    return _mid(c) if c else None


def dividend_amount(ticker: str) -> float | None:
    try:
        import dividends
        a = (dividends.cached_dividend(ticker) or {}).get("amount")
        return float(a) if a else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Campaigns (pure over the derived execution log)
# ---------------------------------------------------------------------------
def campaigns(executions: list[dict], tickers: set[str] | None = None) -> list[dict]:
    """Group put events into campaigns: the run of puts on one fund up to (and
    including) an assignment. Counts flywheel-tagged puts, and untagged puts on
    deck funds (puts adopted from Schwab carry no tag)."""
    by_ticker: dict[str, dict] = {}
    done: list[dict] = []
    events = sorted((e for e in executions if e.get("action") in PUT_EVENTS),
                    key=lambda e: (str(e.get("date") or ""), str(e.get("id") or "")))
    for e in events:
        t = str(e.get("ticker") or "").upper()
        strat = e.get("strategy")
        if strat and strat != STRATEGY:
            continue
        if not strat and tickers is not None and t not in tickers:
            continue
        camp = by_ticker.get(t)
        if camp is None:
            camp = by_ticker[t] = {"ticker": t, "puts": [], "status": "open",
                                   "started": str(e.get("date") or "")[:10]}
        a = e.get("action")
        if a == "put_opened":
            camp["puts"].append({
                "id": e.get("id"), "opened": str(e.get("date") or "")[:10],
                "strike": float(e.get("strike") or 0), "expiration": e.get("expiration"),
                "contracts": int(e.get("contracts") or 0),
                "premium": round(float(e.get("premium_total") or 0), 2),
                "commission": round(float(e.get("commission") or 0), 2),
                "debit": 0.0, "outcome": "open"})
            continue
        leg = next((p for p in reversed(camp["puts"]) if p["outcome"] == "open"
                    and abs(p["strike"] - float(e.get("strike") or 0)) < 1e-6
                    and str(p["expiration"]) == str(e.get("expiration"))), None)
        if leg is None:
            continue
        n_ev = int(e.get("contracts") or 0)
        if a == "put_closed" and 0 < n_ev < leg["contracts"]:
            # Part of a lot closed (a partly filled roll or buy-back): split it, so
            # the rest stays open with its share of the premium.
            frac = n_ev / leg["contracts"]
            part = {**leg, "contracts": n_ev, "premium": round(leg["premium"] * frac, 2),
                    "commission": round(leg["commission"] * frac, 2)}
            leg.update(contracts=leg["contracts"] - n_ev, premium=round(leg["premium"] - part["premium"], 2),
                       commission=round(leg["commission"] - part["commission"], 2))
            camp["puts"].append(part)
            leg = part
        leg["commission"] = round(leg["commission"] + float(e.get("commission") or 0), 2)
        if a == "put_closed":
            leg["debit"] = round(float(e.get("debit_total") or 0), 2)
            leg["outcome"] = "expired" if e.get("reason") == "expired_worthless" else "closed"
            leg["auto"] = e.get("booked_by") == "auto_expiry"
            leg["closed"] = str(e.get("date") or "")[:10]
        else:
            leg["outcome"] = "assigned"
            leg["closed"] = str(e.get("assignment_date") or e.get("date") or "")[:10]
            camp["status"] = "assigned"
            camp["assigned_strike"] = leg["strike"]
            camp["shares"] = int(e.get("shares_received") or leg["contracts"] * LOT)
            done.append(_finish(camp))
            del by_ticker[t]
    return done + [_finish(c) for c in by_ticker.values()]


def _finish(c: dict) -> dict:
    prem = sum(p["premium"] for p in c["puts"])
    fees = sum(p["commission"] for p in c["puts"])
    debit = sum(p["debit"] for p in c["puts"])
    net = round(prem - fees - debit, 2)
    c.update({"premium_total": round(prem, 2), "commission_total": round(fees, 2),
              "debit_total": round(debit, 2), "net_premium": net,
              "open_put": next((p for p in c["puts"] if p["outcome"] == "open"), None),
              "open_puts": [p for p in c["puts"] if p["outcome"] == "open"]})
    if c["status"] == "assigned":
        shares = c.get("shares") or LOT
        c["adjusted_cost_basis"] = round(c["assigned_strike"] - net / shares, 4)
    else:
        op = c["open_put"] or (c["puts"][-1] if c["puts"] else None)
        if op:
            shares = (op["contracts"] or 1) * LOT
            c["basis_if_assigned"] = round(op["strike"] - net / shares, 4)
    return c


def put_credit(executions: list[dict], ticker: str, tickers: set[str] | None = None) -> dict:
    """Net put premium from this fund's ASSIGNED campaigns — the premium that
    bought its blocks at a discount. The flywheel's covered calls use it to
    lower the strike floor from the log's basis (assigned shares at the strike)
    to the ADJUSTED basis (strike − premiums). Display/advice only."""
    t = (ticker or "").upper()
    done = [c for c in campaigns(executions, tickers) if c["ticker"] == t and c["status"] == "assigned"]
    return {"credit": round(sum(c["net_premium"] for c in done), 2),
            "shares": sum(int(c.get("shares") or LOT) for c in done),
            "campaigns": len(done),
            "last_assigned": max((str(c["puts"][-1].get("closed") or "") for c in done), default=None)}


# ---------------------------------------------------------------------------
# The suggestion
# ---------------------------------------------------------------------------
def decide_action(light: str | None, open_put: dict | None, cash_ok: bool | None) -> tuple[str, str]:
    """(action, why). PURE. CSPs in every light (the ladder picks the strike);
    one put at a time; cash for one contract first."""
    if open_put:
        return "wait", (f"Your {open_put['strike']:g} put is open until {open_put['expiration']}. "
                        "It rolls itself at 80% captured (if auto-roll is on); if it expires, sell "
                        "next week's; if assigned, the shares join your blocks.")
    if cash_ok is False:
        return "need_cash", "Not enough cash above the call reserve to secure one contract yet."
    why = {"green": "🟢 Green: a slightly in-the-money put — likely assigned, and its extra premium "
                    "is your discount on a block that's rising.",
           "red": "🔴 Red: a put below the price — get paid, and buy at a bigger discount if it keeps falling.",
           }.get(light, "🟡 Sell a put at or just below the price — get paid while you wait to buy at a discount.")
    return "sell_put", why


def _attach_red_tranche(out: dict, state, m, camps, pending, light, today, spendable, version, aside, fetch_chain) -> None:
    """Add the red tranche (switch on) to the suggestion: its puts join ``more`` — so the
    one-tap entry validates them like any other — and its waits show why a step isn't offered."""
    if not red_tranche_enabled(state):
        return
    committed = sum(float(p.get("cash_required") or 0) for p in
                    ([out["put"]] if out.get("action") == "sell_put" and out.get("put") else []) + list(out.get("more") or []))
    rt = red_tranche_puts(state, m, camps, pending, light, today, spendable, version=version, set_aside=aside,
                          committed=committed, fetch_chain=fetch_chain)
    out["red_tranche"] = {"enabled": True, "waits": rt["waits"], "puts": [p["ticker"] for p in rt["puts"]]}
    out["more"] = list(out.get("more") or []) + rt["puts"]


def suggest(state: dict | None = None, cadence: str = "weekly", today: date | None = None,
            fetch_chain=None) -> dict:
    """The flywheel's current suggestion for the next block's fund. Read-only."""
    import fund_deck
    import index_metrics
    import logging_handler as log
    import strategy_mode
    state = state if state is not None else log.load_state()
    today = today or date.today()
    m = index_metrics.live(state)
    nb = m.get("next_block") or {}
    fund = nb.get("target")
    deck_tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    camps = campaigns(log.derived_executions(state), deck_tickers)
    light = fund_deck.current_regime()
    # No new entries on red: the money feeds the next non-red fund.
    pick = entry_fund(m, deck_tickers, light) if fund else {"fund": None, "skipped": [], "all_red": False}
    red_skipped = pick["skipped"]
    if fund and pick["fund"] != fund:
        fund = pick["fund"]
    try:
        import csp_outcomes
        pending = csp_outcomes.pending_assignments(state)
    except Exception:  # noqa: BLE001
        pending = []
    out = {"authority": "none", "strategy": STRATEGY, "light": light, "fund": fund,
           "pending_assignments": pending,
           "chosen": nb.get("stage") == "chosen", "cadence": cadence, "campaigns": camps,
           "ladder": LADDER,
           "rules": {"delta": [DELTA_MIN, DELTA_MAX], "spread_max": SPREAD_MAX_DOLLARS,
                     "spread_max_pct": SPREAD_MAX_PCT_OF_PREMIUM, "min_open_interest": MIN_OPEN_INTEREST}}
    out["red_skipped"] = red_skipped
    out["next_block_fund"] = nb.get("target")
    if not fund and pick.get("all_red"):
        names = ", ".join(x["ticker"] for x in red_skipped)
        out.update(action="red_wait", why=(
            f"🔴 Every fund is red ({names}) — no new puts until one turns yellow (back above its "
            "50-day). Your cash waits and keeps earning; puts and calls you already have carry on."))
        if red_tranche_enabled(state):
            out["cash"] = cash_for(state, camps)
            out["more"] = []
            _attach_red_tranche(out, state, m, camps, pending, light, today, out["cash"]["spendable"],
                                rules_version(state), float(out["cash"].get("set_aside") or 0), fetch_chain)
            if out["red_tranche"]["puts"]:
                out["why"] += " A red-tranche step is available on a fund you hold (below)."
        return out
    if not fund:
        out.update(action="none", why="Add funds to your deck to get a suggestion.")
        return out
    current = next((c for c in camps if c["ticker"] == fund and c["status"] == "open"), None)
    open_put = (current or {}).get("open_put")
    deed = ((m.get("funds") or {}).get(fund) or {})
    weeklies = deed.get("cadence") == "weekly"
    use_cad = cadence if (cadence == "monthly" or weeklies) else "monthly"
    out["cadence"] = use_cad
    out["ex_dividend"] = ex_dividend(fund, today)
    out["cash"] = cash_for(state, camps)
    spendable = out["cash"]["spendable"]
    price = deed.get("price")
    est_cash_ok = (spendable >= price * LOT) if (spendable is not None and price) else None
    held = open_contracts(current)
    # No cap: a put already open on the fund doesn't stop another while free cash
    # (after every open put's set-aside) secures one — the suggestion is then one
    # MORE put on the same fund.
    adding = bool(open_put) and est_cash_ok is not False
    action, why = decide_action(light, None if adding else open_put, est_cash_ok)
    if adding:
        why = f"You have {held} {fund} contract{'s' if held != 1 else ''} working; your free cash secures more. " + why
    if red_skipped:
        names = ", ".join(x["ticker"] for x in red_skipped)
        why = (f"🔴 {names} {'is' if len(red_skipped) == 1 else 'are'} red — no new puts there until "
               f"yellow, so this money feeds {fund}. ") + why
    out.update(action=action, why=why, current_campaign=current, adding=adding, open_contracts=held)
    out["fund_light"] = fund_light_for(fund)
    if open_put:
        try:
            spot0, chain0 = (fetch_chain or _fetch_chain)(fund)
            mid = quote_for(chain0, open_put["strike"], open_put["expiration"])
        except Exception:  # noqa: BLE001 — the watch is best-effort
            spot0, mid = price, None
        out["early_assignment"] = early_assignment(
            strike=open_put["strike"], expiration=open_put["expiration"], spot=spot0 or price, mid=mid,
            today=today, ex_date=(out.get("ex_dividend") or {}).get("ex_date"),
            dividend=dividend_amount(fund))
    version = rules_version(state)
    out["rules"] = version
    aside = float((out["cash"] or {}).get("set_aside") or 0)
    if action == "wait":
        # spendable already has every open put's collateral set aside.
        out["more"] = more_puts(state, m, camps, pending, light, today, spendable, skip={fund},
                                fetch_chain=fetch_chain, version=version, set_aside=aside)
        _attach_red_tranche(out, state, m, camps, pending, light, today, spendable, version, aside, fetch_chain)
        return out
    window = None
    if version == "v2":
        reentry = is_reentry(camps, fund, today)
        window = entry_window_v2(today, reentry)
        out["entry_window"] = window
    # Sell a put (or need cash): read the chain for the concrete contract.
    try:
        spot, contracts = (fetch_chain or _fetch_chain)(fund)
    except Exception as e:  # noqa: BLE001 — a chain outage is a missing suggestion, not an error page
        out["put"] = None
        out["chain_error"] = str(e)
        return out
    put, bp, err = build_put(fund, spot or price, contracts, use_cad, light, today, spendable, current,
                             version=version, reentry=bool(window and window["kind"] == "reentry"),
                             set_aside=aside)
    out["buy_price"] = bp
    if put and (put.get("put_light") or {}).get("source") == "fund" and out["action"] == "sell_put":
        fl = put["fund_light"]
        out["why"] = (decide_action(put["put_light"]["used"], None, True)[1]
                      + f" The market is {light or 'unknown'}, but {fund} itself is "
                      f"{fl['color']} ({fl['greens']}/4 CFM lights green), so the put follows {fund}'s light.")
    if not put:
        out["put"] = None
        out["chain_error"] = err
        return out
    out["put"] = put
    if open_put:
        put["sizing"] = {**put["sizing"], "held": held}
    if version == "v2" and window and not window["open"] and out["action"] == "sell_put":
        # Not an entry day: show what it would sell, place nothing.
        out["preview"], out["put"] = put, None
        out["action"], out["why"] = "wait_day", window["why"]
        out["more"] = []
        return out
    if put.get("blocked_by") == "cap":
        cap = put["sizing"].get("cap_pct")
        out["action"], out["why"] = "at_cap", (
            f"{(put.get('entry_light') or 'this').capitalize()} light: at most {cap:g}% of free cash goes to "
            f"puts, and your open puts already use that. The rest stays free for lower strikes.")
    elif put["cash_ok"] is False:
        out["action"], out["why"] = "need_cash", (
            f"One contract needs ${put['cash_per_contract']:,.0f} of cash; you have "
            f"${spendable:,.0f} above the call reserve.")
    elif version == "v2":
        out["more"] = more_puts(state, m, camps, pending, light, today, spendable, skip={fund},
                                fetch_chain=fetch_chain, version=version, set_aside=aside,
                                committed=put["cash_required"])
    else:
        out["more"] = more_puts(state, m, camps, pending, light, today, spendable - put["cash_required"]
                                if spendable is not None else None, skip={fund}, fetch_chain=fetch_chain)
    _attach_red_tranche(out, state, m, camps, pending, light, today, spendable, version, aside, fetch_chain)
    return out


def entry_light(ticker: str, market: str | None, fund_light=None) -> str | None:
    """The light a NEW put on this fund would follow (worse of market and fund)."""
    fl = fund_light if fund_light is not None else fund_light_for(ticker)
    return put_light(market, fl)["used"]


def entry_fund(metrics: dict, deck_tickers, market: str | None, lights=None) -> dict:
    """Which fund new money feeds: the next block's fund unless its light is red,
    then the next NON-red fund in allocation order (``config.INDEX_SKIP_RED_ENTRIES``).
    ``lights`` maps ticker -> light (tests); else each fund's is read. Returns
    {fund, target, skipped: [{ticker, light}], all_red}."""
    order = fund_order(metrics, deck_tickers)
    target = (metrics.get("next_block") or {}).get("target")
    if not getattr(config, "INDEX_SKIP_RED_ENTRIES", False):
        return {"fund": target, "target": target, "skipped": [], "all_red": False}
    skipped = []
    for t in order:
        lt = (lights or {}).get(t) if lights is not None else entry_light(t, market)
        if lt == "red":
            skipped.append({"ticker": t, "light": lt})
            continue
        return {"fund": t, "target": target, "skipped": skipped, "all_red": False}
    return {"fund": None, "target": target, "skipped": skipped, "all_red": bool(order)}


def fund_order(metrics: dict, deck_tickers) -> list[str]:
    """The deck in the order cash should go: the next block's fund, then the
    allocation ranking, then any other deck fund (alphabetical). PURE."""
    nb = (metrics.get("next_block") or {}).get("target")
    ranked = [r["ticker"] for r in ((metrics.get("allocation") or {}).get("ranking") or [])]
    out: list[str] = []
    for t in [nb, *ranked, *sorted(deck_tickers)]:
        if t and t in deck_tickers and t not in out:
            out.append(t)
    return out


def more_puts(state: dict, metrics: dict, camps: list[dict], pending: list[dict], light: str | None,
              today: date, free: float | None, skip=(), fetch_chain=None, *, version: str = "v1",
              set_aside: float = 0.0, committed: float = 0.0) -> list[dict]:
    """Puts on OTHER deck funds with the cash left after the next block's put. Each
    fund gets its own put, sized to what is still free (no cap on contracts or on
    how many funds), in allocation order; a fund with an open flywheel put or an
    assignment waiting is skipped, and so is one that what's left can't secure a
    contract of at today's price. Read-only, like ``suggest``."""
    import fund_deck
    if free is None or free <= 0:
        return []
    deck = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    busy = {c["ticker"] for c in camps if open_legs(c)}
    busy |= {str(a.get("ticker") or "").upper() for a in pending or []}
    out: list[dict] = []
    skip_red = getattr(config, "INDEX_SKIP_RED_ENTRIES", False)
    for t in fund_order(metrics, deck):
        if t in skip or t in busy:
            continue
        if skip_red and entry_light(t, light) == "red":
            continue                                   # no new entries on red
        deed = (metrics.get("funds") or {}).get(t) or {}
        price = deed.get("price")
        left = free - committed if version == "v2" else free
        if not price or left < price * LOT:          # can't secure one contract — try a cheaper fund
            continue
        cad = "weekly" if deed.get("cadence") == "weekly" else "monthly"
        try:
            spot, chain = (fetch_chain or _fetch_chain)(t)
        except Exception:  # noqa: BLE001 — skip a fund whose chain won't load
            continue
        current = next((c for c in camps if c["ticker"] == t and c["status"] == "open"), None)
        if version == "v2":
            # v2: only on an entry day for this fund, inside the light's cap of ALL free cash.
            reentry = is_reentry(camps, t, today)
            if not entry_window_v2(today, reentry)["open"]:
                continue
            put, bp, _err = build_put(t, spot or price, chain, cad, light, today, free, current,
                                      version=version, reentry=reentry, set_aside=set_aside,
                                      committed=committed, first=False)
            if not put or not put["cash_ok"]:
                continue
            put["cadence"] = cad
            put["buy_price"] = bp
            out.append(put)
            committed += put["cash_required"]
            continue
        put, bp, _err = build_put(t, spot or price, chain, cad, light, today, free, current)
        if not put or not put["cash_ok"]:
            continue
        put["cadence"] = cad
        put["buy_price"] = bp
        out.append(put)
        free -= put["cash_required"]
    return out


def _iv_for(fund: str, contracts: list[dict], spot: float, exp: str | None) -> dict:
    """Today's at-the-money IV (recorded once a day) and its rank, best-effort."""
    out = {"iv_now": None, "iv_rank": None, "days": 0}
    try:
        import iv_history
        now = atm_iv(contracts, spot, exp)
        if now is not None:
            iv_history.record(fund, now)
        r = iv_history.iv_rank(fund, now)
        out.update(iv_now=r.get("iv_now"), iv_rank=r.get("iv_rank"), days=r.get("days") or 0)
    except Exception:  # noqa: BLE001 — IV is an input to an off-by-default rule
        pass
    return out


def build_put(fund: str, spot: float | None, contracts: list[dict], cadence: str, light: str | None,
              today: date, spendable: float | None, current: dict | None = None, *,
              version: str = "v1", reentry: bool = False, set_aside: float = 0.0,
              committed: float = 0.0, first: bool = True):
    """One fund's concrete put on its chain: (put, buy_price, error).
    ``version`` "v2" runs the Rules Spec's put entry (expiration 5–9 days out,
    green at the price, highest strike under the buy price, cash caps)."""
    v2 = version == "v2"
    try:
        import data_handler
        df = data_handler.get_daily(fund)
    except Exception:  # noqa: BLE001 — no history: the market light and delta ladder alone pick
        df = None
    fl = fund_light_for(fund, df) if df is not None else None
    pl = put_light(light, fl)
    light = pl["used"] or light
    iv = sd = None
    if v2:
        exp = (choose_expiration(contracts, cadence, today) if cadence == "monthly"
               else choose_expiration_v2(contracts, today, reentry))
        iv = _iv_for(fund, contracts, spot, exp) if spot else {"iv_now": None, "iv_rank": None, "days": 0}
        sd = step_down(light, iv["iv_rank"] if iv["days"] >= config.PUT_V2_IV_MIN_OBS else None)
        light = sd["light"]
    else:
        exp = choose_expiration(contracts, cadence, today)
    try:
        bp = buy_price(df, spot, light)
    except Exception:  # noqa: BLE001
        bp = None
    if v2:
        if not (exp and spot):
            return None, bp, "No expiration at least 5 days out on the chain."
        pick, why = pick_strike_v2(contracts, spot, exp, light,
                                   target=None if light == "green" else (bp or {}).get("price"))
        if not pick:
            return None, bp, why
    else:
        pick = pick_strike(contracts, spot, exp, light, target=(bp or {}).get("price")) if (exp and spot) else None
        if not pick:
            return None, bp, "No put at or just below the price with a usable quote."
    strike = float(pick["strike"])
    prem = float(pick["premium_per_share"])
    dte = max(1, (date.fromisoformat(exp[:10]) - today).days)
    sz = (size_v2(spendable, set_aside, strike, light, committed, first) if v2
          else size(spendable, strike))
    n = max(1, sz["contracts"])
    cash_req = round(strike * LOT * n, 2)
    # Yield counts only the time value: an in-the-money (green) put's intrinsic part
    # is not income — it comes back as the higher price you pay if assigned.
    extrinsic = max(prem - max(strike - float(spot), 0.0), 0.0)
    weekly_pct = extrinsic / strike * 100 * 7 / dte
    put = {
        "rung": pick.get("rung"), "itm": strike > spot,
        "effective_cost": round(strike - prem, 2),
        "under_buy_price": pick.get("under_target"),
        "effective_vs_spot_pct": round((strike - prem - float(spot)) / float(spot) * 100, 2),
        "price": entry_price(pick, float(spot), dte, fund, _dividend_for(fund, today), today),
        "ticker": fund, "strike": strike, "expiration": exp[:10], "dte": dte, "contracts": n,
        "symbol": pick.get("symbol"),
        "sizing": sz, "cash_per_contract": round(strike * LOT, 2),
        "premium_per_share": round(prem, 2), "premium_total": round(prem * LOT * n, 2),
        "abs_delta": pick.get("abs_delta"), "in_delta_band": pick.get("in_delta_band"),
        "spot": round(float(spot), 2), "below_spot_pct": round((spot - strike) / spot * 100, 2),
        # Intrinsic (an in-the-money green put) is part of the premium, not a "yield".
        "cash_required": cash_req,
        "cash_ok": (spendable >= cash_req) if spendable is not None else None,
        "extrinsic_per_share": round(extrinsic, 2),
        "intrinsic_per_share": round(max(strike - float(spot), 0.0), 2),
        "yield_on_cash_pct": round(extrinsic / strike * 100, 2),
        "weekly_yield_pct": round(weekly_pct, 3),
        "annualized_yield_pct": round(weekly_pct * 365 / 7, 1),
        "basis_if_assigned": round(strike - prem - ((current or {}).get("net_premium") or 0) / (LOT * n), 2),
        "checks": checks_for(pick),
        "fund_light": fl, "put_light": pl,
        "rules": "v2" if v2 else "v1",
    }
    if v2:
        put["cash_ok"] = (sz["contracts"] >= 1) if spendable is not None else None
        if sz["contracts"] < 1:
            put["blocked_by"] = sz["limited_by"]
        put["min_premium"] = min_premium(extrinsic, strike, dte)
        put["iv"] = {**(iv or {}), "step_down": sd, "min_obs": config.PUT_V2_IV_MIN_OBS}
        put["delta_band"] = list(config.PUT_V2_DELTA.get(light, config.PUT_V2_DELTA["yellow"]))
        put["entry_light"] = light
        put["reentry"] = reentry
    try:
        put["levels"] = ma_levels(df, float(spot), cost=put["effective_cost"])
    except Exception:  # noqa: BLE001 — display only
        put["levels"] = None
    return put, bp, None


CHAIN_TTL_SECONDS = 30
_chain_cache: dict[str, tuple[float, tuple]] = {}


def open_legs(camp: dict) -> list[dict]:
    """Every open put of an open campaign (a fund can carry more than one, up to
    the operator's max contracts). PURE."""
    if camp.get("status") != "open":
        return []
    legs = camp.get("open_puts")
    if legs is None:
        legs = [camp["open_put"]] if camp.get("open_put") else []
    return list(legs)


def open_contracts(camp: dict | None) -> int:
    return sum(int(p.get("contracts") or 0) for p in open_legs(camp or {}))


def set_aside(camps: list[dict], working: list[dict] | None = None) -> dict:
    """Cash securing the flywheel's puts: each open put (strike × 100 × contracts)
    plus each one-tap entry still working at Schwab (its unfilled contracts). PURE."""
    items = []
    for c in camps:
        for p in open_legs(c):
            n = int(p.get("contracts") or 0)
            items.append({"ticker": c["ticker"], "strike": float(p["strike"]), "contracts": n,
                          "expiration": p.get("expiration"), "kind": "open",
                          "collateral": round(float(p["strike"]) * LOT * n, 2)})
    for w in working or []:
        n = max(0, int(w.get("contracts") or 0))
        if n and w.get("order_id") and not w.get("canceling"):
            items.append({"ticker": w["ticker"], "strike": float(w["strike"]), "contracts": n,
                          "expiration": w.get("expiration"), "kind": "working",
                          "collateral": round(float(w["strike"]) * LOT * n, 2)})
    return {"total": round(sum(i["collateral"] for i in items), 2), "items": items}


def cash_picture(*, amount: float | None, source: str | None, reserve: float, aside: dict,
                 fields: dict | None = None, error: str | None = None) -> dict:
    """Cash for the flywheel, with the puts' collateral SET ASIDE. PURE.

    ``amount`` is the operating cash (Schwab's cash available for trading, else
    the manual value). Schwab may already hold back cash securing a short put —
    then cashBalance − cashAvailableForTrading covers the collateral and nothing
    is subtracted twice; otherwise (the manual value, or Schwab not holding it)
    the collateral comes off here. free = cash − set aside − call reserve."""
    f = fields or {}
    out = {"amount": amount, "source": source, "reserve": round(reserve, 2),
           "set_aside": aside["total"], "set_aside_items": aside["items"], "held_by_broker": False,
           "total": amount, "spendable": None,
           # Why new money may not show yet: Schwab couldn't be read (the last cash it
           # reported is used), or Schwab hasn't released a deposit / sale for trading.
           "error": error if source != "schwab" else None, "account": f.get("account"),
           "pending_deposits": round(f["pendingDeposits"], 2) if (f.get("pendingDeposits") or 0) > 0 else None,
           "unsettled": round(f["unsettledCash"], 2) if (f.get("unsettledCash") or 0) > 0 else None}
    if amount is None:
        return out
    bal, avail = f.get("cashBalance"), f.get("cashAvailableForTrading")
    held = (source == "schwab" and aside["total"] > 0 and bal is not None and avail is not None
            and bal - avail >= aside["total"] * 0.99)
    if held:
        out.update(held_by_broker=True, total=round(bal, 2))
        free = amount
    else:
        out["total"] = round(amount, 2)
        free = amount - aside["total"]
    out["spendable"] = round(max(0.0, free - reserve), 2)
    out["after_set_aside"] = round(free, 2)
    return out


def cash_for(state: dict, camps: list[dict] | None = None) -> dict:
    """The live cash picture for this book (Schwab when connected)."""
    import account_gate
    import fund_deck
    import logging_handler as log
    import strategy_mode
    cash = account_gate.resolve_operating_cash(state)
    reserve = float(strategy_mode.position_management_reserve(state))
    if camps is None:
        tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
        camps = campaigns(log.derived_executions(state), tickers)
    working = list(((state.get("metadata") or {}).get("csp_entry_orders") or {}).values())
    fields = {}
    if cash.get("source") == "schwab":
        try:
            import data_handler
            fields = data_handler.broker_client().cash_fields()
        except Exception:  # noqa: BLE001 — without them the collateral is subtracted here
            fields = {}
    amt = float(cash["amount"]) if cash.get("amount") is not None else None
    return cash_picture(amount=amt, source=cash.get("source"), reserve=reserve,
                        aside=set_aside(camps, working), fields=fields, error=cash.get("error"))


def _fetch_chain(ticker: str, fresh: bool = False):
    """The fund's put chain, cached ``CHAIN_TTL_SECONDS`` per ticker (Schwab's
    request budget is shared by the whole app; a Seed bed load reads up to four
    chains). ``fresh`` bypasses the cache — a placement re-reads its own put."""
    import time
    import data_handler
    import schwab_api
    t = ticker.upper()
    hit = _chain_cache.get(t)
    if not fresh and hit and time.monotonic() - hit[0] < CHAIN_TTL_SECONDS:
        return hit[1]
    today = datetime.now()
    payload = data_handler.client().get_option_chain(
        t, strike_count=40, from_date=today.strftime("%Y-%m-%d"),
        to_date=(today + timedelta(days=MONTHLY_DTE[1] + 2)).strftime("%Y-%m-%d"))
    out = schwab_api.parse_put_chain(payload)
    _chain_cache[t] = (time.monotonic(), out)
    return out


def flywheel_stage(camps: list[dict], fund: str | None, blocks_owned: int) -> str:
    """Where the wheel is for display: cash → put → shares → calls."""
    cur = next((c for c in camps if c["ticker"] == fund and c["status"] == "open"), None)
    if cur and open_legs(cur):
        return "put"
    if blocks_owned:
        return "calls"
    return "cash"
