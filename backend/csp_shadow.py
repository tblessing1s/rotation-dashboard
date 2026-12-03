"""Shadow check (#5) of the CSP flywheel's two tunable rules — the 80% roll point
and the put ladder — replayed over the fund's own daily history. ZERO authority:
display only, never imported by the decision path (test_game's guard), and no
switch here changes what csp_flywheel / csp_autoroll do. Graduating a different
threshold or ladder is a reviewed code change, like every shadow metric.

The replay (pure; ``replay``):
* the market light for each past day is recomputed from SPY's history with the
  app's own four-light rules + dwell (``regime_genius.compute_trace``);
* each week a put is sold at that day's close on the next weekly (Friday)
  expiration, the strike picked by the variant's target |delta| for that light,
  kept inside the ladder's window (never more than 3% in the money);
* option prices come from Black–Scholes (Schwab serves no historical chains),
  with implied vol = the fund's 20-day realized vol × ``IV_RV_RATIO``;
* every leg pays ``SLIPPAGE`` per share (half a typical spread) and
  ``COMMISSION`` per contract, so rolling more often is not free;
* captured % is checked at each daily close (the live auto-roll checks every
  minute, so it reaches the threshold sooner and at a slightly better price);
  a roll goes to the week after the old expiration and only for a ≥ $0.05 net
  credit, like the real one;
* at expiration a close below the strike is an assignment (100 shares at the
  strike); a new put is sold that day either way.

Real prices (``real_prices``): each put the flywheel actually sold on this fund is
priced by the same model on its open day (that day's close, the same vol) and
set against the premium it really got; the volatility that the real premium
implies, over realized, is the fund's REAL iv/realized ratio. With at least
``MIN_REAL_FILLS`` fills the replay is run again at that ratio ("calibrated"), so
the verdict can be read on real prices instead of the 1.15 guess.

Variants: roll at 50 / 65 / 80 (live) / 90 % or hold to expiry on today's ladder;
and the ladder (green 0.60 / yellow 0.45 / red 0.35, live) against a flat 0.30,
0.45 and 0.50 at the 80% roll. Reported per contract.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import config

IV_RV_RATIO = 1.15          # implied vol usually prices above realized
SLIPPAGE = 0.02             # $/share per leg (half of a ~$0.04 spread)
COMMISSION = 0.65           # $/contract per leg
MIN_ROLL_CREDIT = 0.05
WARMUP = 60                 # bars before the first trade (the light's slow MA, vol)
THRESHOLDS = (50, 65, 80, 90, None)
LIVE_THRESHOLD = 80
LADDERS = {
    "ladder": {"label": "Light ladder (live)", "green": 0.60, "yellow": 0.45, "red": 0.35},
    "flat_30": {"label": "Flat 0.30 (further out)", "green": 0.30, "yellow": 0.30, "red": 0.30},
    "flat_45": {"label": "Flat 0.45", "green": 0.45, "yellow": 0.45, "red": 0.45},
    "flat_50": {"label": "Flat 0.50 (at the money)", "green": 0.50, "yellow": 0.50, "red": 0.50},
}
MAX_ITM_PCT = 3.0
MIN_REAL_FILLS = 3
_cache: dict[tuple, tuple] = {}


def _bs(S, K, T, sigma):
    import indicators
    return indicators._bs_put_price(S, K, max(T, 1e-6), config.RISK_FREE_RATE, sigma)


def _delta(S, K, T, sigma):
    import indicators
    d = indicators.bs_put_delta(S, K, max(T, 1e-6), config.RISK_FREE_RATE, sigma)
    return abs(d) if d is not None else None


def pick(spot: float, T: float, sigma: float, target: float) -> float:
    """The grid strike whose model |delta| is closest to ``target``, never more
    than MAX_ITM_PCT above the price. PURE."""
    step = 1.0 if spot >= 50 else 0.5
    hi = math.floor(spot * (1 + MAX_ITM_PCT / 100) / step) * step
    lo = math.floor(spot * 0.85 / step) * step
    best, bd = hi, 9.0
    k = lo
    while k <= hi + 1e-9:
        d = _delta(spot, k, T, sigma)
        if d is not None and abs(d - target) < bd:
            best, bd = k, abs(d - target)
        k += step
    return round(best, 2)


def _fridays(dates: list[date]) -> list[int | None]:
    """For each day, the index of the last trading day on/before the next Friday
    at least one day out (the next weekly expiration)."""
    out = []
    for i, d in enumerate(dates):
        days = (4 - d.weekday()) % 7 or 7
        fri = d + timedelta(days=days)
        j = i
        while j + 1 < len(dates) and dates[j + 1] <= fri:
            j += 1
        out.append(j if j > i and dates[j] <= fri and (fri - dates[j]).days < 4 else None)
    return out


def _after(dates: list[date], exp_idx: int) -> int | None:
    """The weekly expiration after the one at ``exp_idx``."""
    d = dates[exp_idx]
    fri = d + timedelta(days=((4 - d.weekday()) % 7) or 7)
    j = exp_idx
    while j + 1 < len(dates) and dates[j + 1] <= fri:
        j += 1
    return j if j > exp_idx and (fri - dates[j]).days < 4 else None


def replay(dates: list[date], closes: list[float], lights: list[str | None], vols: list[float | None],
           threshold: float | None, ladder: dict) -> dict:
    """One variant over the series. PURE. Per contract (100 shares)."""
    n = len(dates)
    fri = _fridays(dates)
    net = 0.0
    collateral_weeks = 0.0
    rolls = expiries = assigned = trades = 0
    buys: list[dict] = []
    camp = 0.0                                   # net premium on the current campaign
    i = WARMUP

    def open_put(day, exp_idx):
        nonlocal net, trades
        S, sig = closes[day], vols[day]
        T = (dates[exp_idx] - dates[day]).days / 365.0
        target = ladder.get(lights[day] or "yellow", ladder["yellow"])
        K = pick(S, T, sig, target)
        prem = _bs(S, K, T, sig) - SLIPPAGE
        net_leg = prem * 100 - COMMISSION
        net += net_leg
        trades += 1
        return {"K": K, "prem": prem, "exp": exp_idx, "day": day}

    put = None
    while i < n - 1:
        if put is None:
            if vols[i] is None or fri[i] is None:
                i += 1
                continue
            put = open_put(i, fri[i])
            camp += put["prem"] * 100 - COMMISSION
        j = i + 1
        while j <= put["exp"]:
            collateral_weeks += put["K"] * 100 / 5.0          # one trading day of collateral
            if j == put["exp"]:
                if closes[j] < put["K"]:
                    assigned += 1
                    eff = put["K"] - camp / 100
                    buys.append({"date": dates[j].isoformat(), "strike": put["K"],
                                 "effective": round(eff, 2), "spot": round(closes[j], 2),
                                 "vs_spot_pct": round((eff - closes[j]) / closes[j] * 100, 2)})
                    camp = 0.0
                else:
                    expiries += 1
                put = None
                i = j
                break
            sig = vols[j]
            if threshold is not None and sig:
                T = (dates[put["exp"]] - dates[j]).days / 365.0
                value = _bs(closes[j], put["K"], T, sig)
                captured = (1 - value / put["prem"]) * 100 if put["prem"] > 0 else 0
                nxt = _after(dates, put["exp"])
                if captured >= threshold and nxt is not None:
                    debit = value + SLIPPAGE
                    S = closes[j]
                    T2 = (dates[nxt] - dates[j]).days / 365.0
                    K2 = pick(S, T2, sig, ladder.get(lights[j] or "yellow", ladder["yellow"]))
                    prem2 = _bs(S, K2, T2, sig) - SLIPPAGE
                    if prem2 - debit >= MIN_ROLL_CREDIT:
                        cost = debit * 100 + COMMISSION
                        net -= cost
                        camp -= cost
                        rolls += 1
                        trades += 1
                        put = open_put(j, nxt)
                        camp += put["prem"] * 100 - COMMISSION
            j += 1
        if put is not None:                       # the data ended mid-put
            break
    weeks = max(0.0, (n - WARMUP) / 5.0)
    avg_coll = collateral_weeks / max(weeks, 1e-9) if weeks else None
    yld = (net / avg_coll / weeks * 100) if (avg_coll and weeks) else None
    # The true result vs buying at the market: premium, less what each assignment
    # paid ABOVE that day's price (an in-the-money put's intrinsic comes back here).
    edge = net + sum((b["spot"] - b["strike"]) * 100 for b in buys)
    eyld = (edge / avg_coll / weeks * 100) if (avg_coll and weeks) else None
    return {"net_premium": round(net, 2), "edge": round(edge, 2),
            "edge_weekly_pct": round(eyld, 3) if eyld is not None else None,
            "edge_annual_pct": round(eyld * 52, 1) if eyld is not None else None, "weeks": round(weeks, 1) if weeks else 0,
            "weekly_yield_pct": round(yld, 3) if yld is not None else None,
            "annual_yield_pct": round(yld * 52, 1) if yld is not None else None,
            "rolls": rolls, "expired": expiries, "assigned": assigned, "trades": trades,
            "avg_vs_spot_pct": round(sum(b["vs_spot_pct"] for b in buys) / len(buys), 2) if buys else None,
            "buys": buys}


def _series(df_fund, df_spy):
    """Aligned (dates, closes, lights, implied vols) from the two daily frames."""
    import indicators
    import regime_genius
    spy = df_spy.copy()
    lights_by_day: dict[date, str | None] = {}
    prior: list[str] = []
    for k in range(len(spy)):
        d = spy.index[k].date()
        if k < WARMUP - 10:
            continue
        try:
            reg = regime_genius.compute_trace(spy.iloc[:k + 1], None, None, prior).get("published_regime")
        except Exception:  # noqa: BLE001
            reg = None
        lights_by_day[d] = reg
        if reg:
            prior.append(reg)
    dates, closes, lights, vols = [], [], [], []
    for k in range(len(df_fund)):
        d = df_fund.index[k].date()
        dates.append(d)
        closes.append(float(df_fund["Close"].iloc[k]))
        lights.append(lights_by_day.get(d))
        hv = indicators.hist_vol(df_fund.iloc[:k + 1]) if k >= 21 else None
        vols.append(hv / 100 * IV_RV_RATIO if hv else None)
    return dates, closes, lights, vols


def real_results(campaigns: list[dict]) -> dict:
    """What actually happened to the flywheel's puts (log), for the comparison."""
    legs = [p for c in campaigns for p in c["puts"]]
    closed = [p for p in legs if p["outcome"] == "closed"]
    caught = [(p["premium"] - p["debit"]) / p["premium"] * 100 for p in closed if p["premium"]]
    return {"puts": len(legs), "rolled_or_closed": len(closed),
            "expired": sum(p["outcome"] == "expired" for p in legs),
            "assigned": sum(p["outcome"] == "assigned" for p in legs),
            "open": sum(p["outcome"] == "open" for p in legs),
            "avg_captured_on_close_pct": round(sum(caught) / len(caught), 1) if caught else None}


def check(ticker: str, df_fund=None, df_spy=None, today: date | None = None, campaigns=None) -> dict:
    """The shadow report for one fund (cached per fund per day)."""
    today = today or datetime.now(timezone.utc).date()
    key = (ticker, today.isoformat())
    if df_fund is None and key in _cache:
        cached, series = _cache[key]
        return _with_real(cached, campaigns, series)
    import data_handler
    df_fund = df_fund if df_fund is not None else data_handler.get_daily(ticker)
    df_spy = df_spy if df_spy is not None else data_handler.get_daily(config.GENIUS_INDEX_SYMBOL)
    out = {"authority": "none", "shadow": True, "ticker": ticker, "as_of": today.isoformat(),
           "assumptions": {"iv_vs_realized": IV_RV_RATIO, "slippage_per_share": SLIPPAGE,
                           "commission_per_contract": COMMISSION, "checked": "daily closes"}}
    if df_fund is None or df_spy is None or len(df_fund) < WARMUP + 20:
        out["error"] = "Not enough price history to replay yet."
        return out
    series = _series(df_fund, df_spy)
    dates, closes, lights, vols = series
    rows, ladders = _variants(dates, closes, lights, vols)
    start = dates[WARMUP] if len(dates) > WARMUP else None
    seen = [l for l in lights[WARMUP:] if l]
    out.update({
        "period": {"from": start.isoformat() if start else None, "to": dates[-1].isoformat(),
                   "weeks": round((len(dates) - WARMUP) / 5.0, 1),
                   "light_days": {c: seen.count(c) for c in ("green", "yellow", "red")}},
        "thresholds": rows, "ladders": ladders,
        "verdict": _verdict(rows, ladders),
    })
    _cache[key] = (out, series)
    return _with_real(out, campaigns, series)


def _variants(dates, closes, lights, vols) -> tuple[list[dict], list[dict]]:
    live = LADDERS["ladder"]
    rows = []
    for thr in THRESHOLDS:
        r = replay(dates, closes, lights, vols, thr, live)
        rows.append({"id": f"roll_{thr or 'expiry'}", "label": f"Roll at {thr}%" if thr else "Hold to expiry",
                     "threshold": thr, "live": thr == LIVE_THRESHOLD, **{k: v for k, v in r.items() if k != "buys"}})
    ladders = []
    for lid, lad in LADDERS.items():
        r = replay(dates, closes, lights, vols, LIVE_THRESHOLD, lad)
        ladders.append({"id": lid, "label": lad["label"], "live": lid == "ladder",
                        **{k: v for k, v in r.items() if k != "buys"}})
    return rows, ladders


def implied_vol(price: float, S: float, K: float, T: float) -> float | None:
    """The volatility at which the model put is worth ``price`` (bisection). PURE."""
    if not price or price <= 0 or T <= 0 or S <= 0:
        return None
    lo, hi = 0.01, 3.0
    if price < _bs(S, K, T, lo) or price > _bs(S, K, T, hi):
        return None                               # below intrinsic-ish, or absurd
    for _ in range(60):
        mid = (lo + hi) / 2
        if _bs(S, K, T, mid) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def real_prices(campaigns: list[dict], ticker: str, dates: list[date], closes: list[float],
                vols: list[float | None]) -> dict:
    """Each real flywheel put on ``ticker`` against the model's price on its open
    day (that day's close and vol). PURE. Per share."""
    fills = []
    for c in campaigns or []:
        if c.get("ticker") != ticker:
            continue
        for p in c.get("puts") or []:
            try:
                d = date.fromisoformat(str(p.get("opened"))[:10])
                exp = date.fromisoformat(str(p.get("expiration"))[:10])
            except ValueError:
                continue
            n = int(p.get("contracts") or 0)
            if not n or not p.get("premium"):
                continue
            k = next((i for i in range(len(dates) - 1, -1, -1) if dates[i] <= d), None)
            if k is None or vols[k] is None:
                continue
            S, K, T = closes[k], float(p["strike"]), max((exp - d).days, 1) / 365.0
            actual = p["premium"] / (100 * n)
            model = _bs(S, K, T, vols[k])
            iv = implied_vol(actual, S, K, T)
            rv = vols[k] / IV_RV_RATIO
            fills.append({"opened": d.isoformat(), "strike": K, "expiration": exp.isoformat(), "contracts": n,
                          "spot": round(S, 2), "actual": round(actual, 2), "model": round(model, 2),
                          "diff": round(actual - model, 2),
                          "iv_vs_realized": round(iv / rv, 2) if iv and rv else None,
                          "outcome": p.get("outcome")})
    if not fills:
        return {"fills": [], "n": 0, "enough": False}
    act = sum(f["actual"] for f in fills) / len(fills)
    mod = sum(f["model"] for f in fills) / len(fills)
    ratios = sorted(f["iv_vs_realized"] for f in fills if f["iv_vs_realized"])
    med = (ratios[len(ratios) // 2] if len(ratios) % 2 else
           (ratios[len(ratios) // 2 - 1] + ratios[len(ratios) // 2]) / 2) if ratios else None
    return {"fills": fills, "n": len(fills), "avg_actual": round(act, 2), "avg_model": round(mod, 2),
            # + : the model priced puts richer than the market paid (it flatters selling).
            "model_vs_real_pct": round((mod - act) / act * 100, 1) if act else None,
            "iv_vs_realized": round(med, 2) if med else None,
            "enough": len(ratios) >= MIN_REAL_FILLS}


def _with_real(out: dict, campaigns, series=None) -> dict:
    # The log changes during the day; the replay doesn't — attach it fresh.
    if campaigns is None:
        return out
    res = {**out, "real": real_results(campaigns)}
    if series is None:
        return res
    dates, closes, lights, vols = series
    rp = real_prices(campaigns, out["ticker"], dates, closes, vols)
    res["real_prices"] = rp
    if rp["enough"] and rp["iv_vs_realized"]:
        ratio = rp["iv_vs_realized"]
        ck = (out["ticker"], out["as_of"], ratio)
        if ck not in _cache:
            scaled = [v / IV_RV_RATIO * ratio if v else None for v in vols]
            rows, ladders = _variants(dates, closes, lights, scaled)
            _cache[ck] = ({"iv_vs_realized": ratio, "thresholds": rows, "ladders": ladders,
                           "verdict": _verdict(rows, ladders)}, None)
        res["calibrated"] = _cache[ck][0]
    return res


def _verdict(rows: list[dict], ladders: list[dict]) -> dict:
    """Plain-language read of the replay. Display only."""
    def best(xs):
        ok = [x for x in xs if x["edge_weekly_pct"] is not None]
        return max(ok, key=lambda x: x["edge_weekly_pct"]) if ok else None
    live = next((r for r in rows if r["live"]), None)
    top = best(rows)
    out = {}
    if live and top and live["edge_weekly_pct"] is not None:
        gap = top["edge_weekly_pct"] - live["edge_weekly_pct"]
        out["threshold"] = ("80% did best in this replay." if top["live"] or gap < 0.01 else
                            f"{top['label']} came out {gap * 52:.1f} points a year ahead of 80% in this "
                            f"replay ({top['edge_annual_pct']}% vs {live['edge_annual_pct']}%).")
        out["threshold_better"] = None if (top["live"] or gap < 0.01) else top["id"]
    lv = next((x for x in ladders if x["live"]), None)
    lt = best(ladders)
    if lv and lt and lv["edge_weekly_pct"] is not None:
        gap = lt["edge_weekly_pct"] - lv["edge_weekly_pct"]
        disc = lv.get("avg_vs_spot_pct")
        out["ladder_better"] = None if (lt["live"] or gap < 0.01) else lt["id"]
        out["ladder"] = (("The light ladder came out ahead" if lt["live"] or gap < 0.01 else
                          f"{lt['label']} came out {gap * 52:.1f} points a year ahead of the ladder")
                         + (f"; the ladder bought {lv['assigned']} block{'s' if lv['assigned'] != 1 else ''} "
                            f"at {disc:+.1f}% vs the price that day." if disc is not None else "."))
    out["note"] = ("A small sample on model prices — a nudge to look, not a reason to change. "
                   "Nothing here changes what the flywheel does.")
    return out
