"""Wheel-ready badge — does a Fund Deck fund make a good cash-secured put to start
the wheel on? Seven tests, scored on live data. DISPLAY ONLY: zero authority, it
never changes which fund gets the next block or what the Seed bed suggests.

  1. own      it's in your deck (a fund you chose to hold)
  2. liquid   bid–ask on the target put ≤ max(10% of mid, $0.10); open interest ≥ 500
              summed over that expiration's strikes within ±5% of the price
  3. block    one contract (strike × 100) ≤ 30% of investable cash
  4. trend    fund light green/yellow and price above its 200-day average
  5. premium  time value ≥ 0.25% of the strike per week at the target strike
  6. iv       IV rank 30–70 (needs IV history; unknown until then — not scored)
  7. exdiv    no ex-dividend date before the put's expiration

The "target strike" is the put nearest the middle of the fund's light's v2 delta
band on the 5–9 day expiration. Verdicts: READY (every scored test passes),
ALMOST (one non-structural miss), WAIT (trend fails — fine fund, wrong time),
NOT_FOR_PUTS (no weekly options, or a spread over 3× the limit — buy the shares
instead). A merely thin market is an ordinary miss. A put with no live bid reads
"unknown", never a fail.
"""
from __future__ import annotations

import threading
import time
from datetime import date

import config
import csp_flywheel as cf

LABELS = {"own": "A fund you want to own", "liquid": "Liquid weekly options",
          "block": "Block fits your cash", "trend": "Trend: light and 200-day",
          "premium": "Premium worth it", "iv": "Volatility moderate", "exdiv": "No ex-dividend surprise"}
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


def _check(key: str, status: str, detail: str) -> dict:
    return {"key": key, "label": LABELS[key], "status": status, "detail": detail}


def target_put(contracts: list[dict], spot: float, light: str | None, today: date) -> dict | None:
    """The put the badge measures: 5–9 days out (else nearest ≥5), |delta| nearest
    the middle of the light's v2 band. PURE."""
    exp = cf.choose_expiration_v2(contracts, today)
    if not exp:
        return None
    lo, hi = config.PUT_V2_DELTA.get(light or "", config.PUT_V2_DELTA["yellow"])
    want = (lo + hi) / 2
    rows = []
    for c in contracts:
        if c.get("expiration") != exp or not c.get("strike") or c.get("bid") is None or c.get("ask") is None:
            continue
        d = cf._abs_delta(c, spot)
        if d is not None:
            rows.append((abs(d - want), c, d))
    if not rows:
        return None
    _, c, d = min(rows, key=lambda r: r[0])
    return {**c, "abs_delta": d, "expiration": exp}


def assess(*, ticker: str, in_deck: bool, spot: float | None, contracts: list[dict] | None,
           weekly: bool | None, light: dict | None, ma200: float | None, cash: float | None,
           ex_date: str | None, iv_rank: float | None, today: date, quotes_live: bool = True) -> dict:
    """The seven tests for one fund. PURE. ``quotes_live`` False = the market is shut
    (or just opened): bid/ask are stale, so the spread and the premium read "unknown"
    rather than fail — open interest, which doesn't move intraday, is still scored."""
    checks = [_check("own", "pass" if in_deck else "fail",
                     "In your Fund Deck." if in_deck else "Not in your deck.")]
    color = (light or {}).get("color")
    put = target_put(contracts or [], spot, color, today) if (spot and contracts) else None

    # 2. Liquidity — the spread on the put you'd sell, and open interest summed
    # near the money at that expiration (a single strike a week out rarely has
    # much yet, even on SPY). A quote with no bid reads "unknown", not a fail.
    hopeless = False
    if weekly is False:
        hopeless = True
        checks.append(_check("liquid", "fail", "No weekly options — buy the shares directly instead."))
    elif put is None:
        checks.append(_check("liquid", "unknown", "No option chain read yet."))
    elif not put.get("bid") or float(put["bid"]) <= 0 or float(put["ask"]) < float(put["bid"]):
        checks.append(_check("liquid", "unknown",
                             f"{float(put['strike']):g} put has no live bid right now — reads again when the market quotes it."))
    else:
        bid, ask = float(put["bid"]), float(put["ask"])
        mid = (bid + ask) / 2
        spread = ask - bid
        sp_pct = spread / mid * 100
        limit = max(config.WHEEL_SPREAD_MAX_ABS, mid * config.WHEEL_SPREAD_MAX_PCT / 100)
        ok_spread = spread <= limit + 1e-9
        hopeless = spread > limit * config.WHEEL_SPREAD_HOPELESS_X + 1e-9
        band = float(spot) * config.WHEEL_OI_BAND_PCT / 100
        ois = [c.get("open_interest") for c in (contracts or [])
               if c.get("expiration") == put["expiration"] and c.get("strike") is not None
               and abs(float(c["strike"]) - float(spot)) <= band]
        known = [float(x) for x in ois if x is not None]
        oi = sum(known) if known else None
        ok_oi = oi is None or oi >= config.WHEEL_MIN_OPEN_INTEREST
        detail = (f"{float(put['strike']):g} put: ${bid:.2f} × ${ask:.2f} — spread ${spread:.2f} "
                  f"({sp_pct:.0f}% of mid; ≤ ${limit:.2f} wanted)"
                  + (f"; open interest near the money {int(oi):,}" if oi is not None else ""))
        if not ok_oi:
            detail += f" (≥ {config.WHEEL_MIN_OPEN_INTEREST:,} wanted)"
        if not quotes_live:
            # Off-hours quotes are stale or wide: don't judge the spread (or call it hopeless).
            hopeless = False
            detail = (f"Market closed — the bid–ask spread is only a fair read 9:45 ET to the close. "
                      + (f"Open interest near the money {int(oi):,}"
                         + (f" (≥ {config.WHEEL_MIN_OPEN_INTEREST:,} wanted)" if not ok_oi else "") + "."
                         if oi is not None else "Open interest unknown."))
            checks.append(_check("liquid", "fail" if not ok_oi else "unknown", detail))
        else:
            checks.append(_check("liquid", "pass" if (ok_spread and ok_oi) else "fail", detail))

    # 3. Block fits
    if spot and cash:
        block = (float(put["strike"]) if put else float(spot)) * cf.LOT
        pct = block / cash * 100
        checks.append(_check("block", "pass" if pct <= config.WHEEL_BLOCK_MAX_PCT + 1e-9 else "fail",
                             f"One contract ${block:,.0f} = {pct:.0f}% of ${cash:,.0f} "
                             f"(≤{config.WHEEL_BLOCK_MAX_PCT:g}%)."))
    else:
        checks.append(_check("block", "unknown", "Cash or price unknown."))

    # 4. Trend
    if color is None:
        checks.append(_check("trend", "unknown", "No light yet (not enough price history)."))
    else:
        above = (spot >= ma200) if (spot and ma200) else None
        ok = color in ("green", "yellow") and above is not False
        checks.append(_check("trend", "pass" if ok else "fail",
                             f"Light {color} ({(light or {}).get('greens')}/4)"
                             + ("" if above is None else
                                f", {'above' if above else 'below'} its 200-day (${ma200:.2f})") + "."))

    # 5. Premium
    if put is None:
        checks.append(_check("premium", "unknown", "No option chain read yet."))
    elif not quotes_live:
        checks.append(_check("premium", "unknown", "Market closed — premium reads from live quotes, 9:45 ET to the close."))
    else:
        k = float(put["strike"])
        mid = (float(put["bid"]) + float(put["ask"])) / 2
        extrinsic = max(mid - max(k - float(spot), 0.0), 0.0)
        dte = max(1, (date.fromisoformat(str(put["expiration"])[:10]) - today).days)
        mp = cf.min_premium(extrinsic, k, dte)
        checks.append(_check("premium", "pass" if mp["passes"] else "fail",
                             f"{mp['pct_per_week']:.2f}%/week time value at the {k:g} put "
                             f"(Δ {put['abs_delta']:.2f}; minimum {mp['min_pct']:g}%)."))

    # 6. IV rank (not scored until there's history)
    lo, hi = config.WHEEL_IV_RANK_BAND
    if iv_rank is None:
        checks.append(_check("iv", "unknown", "IV rank needs more history — recorded daily from now on."))
    else:
        checks.append(_check("iv", "pass" if lo <= iv_rank <= hi else "warn",
                             f"IV rank {iv_rank:.0f} ({'in' if lo <= iv_rank <= hi else 'outside'} "
                             f"{lo:g}–{hi:g})."))

    # 7. Ex-dividend before expiration
    exp = (put or {}).get("expiration")
    if ex_date and exp and today.isoformat() <= str(ex_date)[:10] <= str(exp)[:10]:
        checks.append(_check("exdiv", "warn", f"Ex-dividend {ex_date} falls before the {exp} expiration."))
    else:
        checks.append(_check("exdiv", "pass", f"Next ex-date {ex_date}." if ex_date else "No ex-date before expiration."))

    scored = [c for c in checks if c["status"] != "unknown"]
    passed = sum(1 for c in scored if c["status"] == "pass")
    misses = [c["key"] for c in scored if c["status"] in ("fail", "warn")]
    status = {c["key"]: c["status"] for c in checks}
    if hopeless:
        verdict = "not_for_puts"
    elif status["trend"] == "fail":
        verdict = "wait"
    elif not misses and status["liquid"] == "pass":
        verdict = "ready"
    elif len(misses) <= 1 and status["liquid"] != "unknown":
        verdict = "almost"
    else:
        verdict = "not_ready"
    return {"ticker": ticker, "verdict": verdict, "passed": passed, "scored": len(scored),
            "checks": checks, "misses": misses,
            "target_put": ({"strike": float(put["strike"]), "expiration": put["expiration"],
                            "abs_delta": round(put["abs_delta"], 2)} if put else None),
            "authority": "none"}


def for_deck(state: dict | None = None, today: date | None = None, fetch=None, now: float | None = None,
             quotes_live: bool = True) -> dict:
    """The badge for every deck fund (chains cached ``WHEEL_CACHE_SECONDS``)."""
    import data_handler
    import fund_deck
    import iv_history
    import logging_handler as log
    import weeklies
    state = state if state is not None else log.load_state()
    today = today or date.today()
    now = now if now is not None else time.monotonic()
    fetch = fetch or cf._fetch_chain
    tickers = [f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]]
    try:
        camps = cf.campaigns(log.derived_executions(state), set(tickers))
        cp = cf.cash_for(state, camps)
        cash = (cp.get("spendable") or 0) + (cp.get("set_aside") or 0) if cp.get("spendable") is not None else None
    except Exception:  # noqa: BLE001 — the block test just reads "unknown"
        cash = None
    out = {}
    for t in tickers:
        with _lock:
            hit = _cache.get(t)
        if hit and now - hit[0] < config.WHEEL_CACHE_SECONDS:
            spot, chain = hit[1]["spot"], hit[1]["chain"]
        else:
            try:
                spot, chain = fetch(t)
            except Exception:  # noqa: BLE001 — that fund's chain tests read "unknown"
                spot, chain = None, []
            with _lock:
                _cache[t] = (now, {"spot": spot, "chain": chain})
        df = data_handler.get_daily(t)
        light = cf.fund_light_for(t, df)
        lv = cf.ma_levels(df, spot) if df is not None else None
        found, wk = weeklies.cached(t)
        try:
            ivr = iv_history.iv_rank(t).get("iv_rank")
        except Exception:  # noqa: BLE001
            ivr = None
        ex = (cf.ex_dividend(t, today) or {}).get("ex_date")
        out[t] = assess(ticker=t, in_deck=True, spot=spot or (lv or {}).get("spot"), contracts=chain,
                        weekly=(wk if found else None), light=light, ma200=(lv or {}).get("ma200"),
                        cash=cash, ex_date=ex, iv_rank=ivr, today=today, quotes_live=quotes_live)
    return {"funds": out, "cash": cash, "quotes_live": quotes_live, "authority": "none"}
