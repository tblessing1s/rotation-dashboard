"""Fund deck — "title deed" cards for the index funds (index-accumulation Step 0.5).

A READ-ONLY comparison page. Each fund on the book's deck (its edited list, else
``config.FUND_DECK_SETS``) gets a deed:
its block price (100 shares), the income one block pays ("rent": call premium at
each cadence and strike depth, plus dividends), trailing typical figures, option
liquidity, risk, what Travis owns, how many paychecks the next block takes, and how
many blocks freedom would take if every block were this fund.

ZERO AUTHORITY
--------------
Nothing here places, gates, ranks for, or blocks anything. No caller in the
decision path imports this module; it feeds a page and nothing else. The figures
are MODEL estimates (Black-Scholes at trailing realized vol from daily bars — the
same engine and inputs as ``account_gate.juice_estimate`` / ``juice_capacity``),
not achieved fills, and every one is labelled that way.

WHAT IS MODELLED
----------------
For every daily bar in the trailing window: spot S, the 9-bar Wilder ATR and the
20-bar realized vol (the same definitions as ``indicators.atr`` /
``indicators.hist_vol``). The short call's strike is ``spot + depth x ATR`` per
``config.INDEX_STRIKE_DEPTH_ATR`` (GREEN OTM, YELLOW slightly ITM, RED deeper ITM —
Travis's decided mapping), priced at each ``config.FUND_DECK_CADENCE_DAYS`` cadence
with the fund's dividend yield as q (a dividend lowers a call's value, so this is
the conservative side). Only the EXTRINSIC counts as income [HARD_CFM_RULE]; it is
normalized to a 7-calendar-day week (``x 7 / DTE``) and to a month with
``config.WEEKS_PER_MONTH`` (365/7/12).

"Typical" is the MEDIAN over each window (never the mean or the best week), and the
headline figure needs ``config.CAPACITY_MIN_OBS`` observations or it is None.

The dividend leg is the quoted trailing annual yield (``dividends``) applied to
today's price — the same basis the scan uses. A trailing-12-month per-share series
does not exist in this tree yet (audit §5); the basis is reported, not assumed.
"""
from __future__ import annotations

import math
import re
import statistics
import threading

import numpy as np
import pandas as pd

import config
import logging_handler as log

_KEY = "fund_deck_settings"
DEPTHS = ("green", "yellow", "red")

# key -> (label, kind, min, max, help, default_fn)
SETTINGS = {
    "contribution_per_paycheck": (
        "Contribution per paycheck", "money", 0.0, 1_000_000.0,
        "What you add to the account each payday. Used only to estimate how many "
        "paychecks the next block takes; never counted as income.",
        lambda: None),
    "paychecks_per_month": (
        "Paychecks per month", "int", 1, 5,
        "You're paid on the 15th and the 30th, so 2.",
        lambda: int(config.FUND_DECK_DEFAULT_PAYCHECKS_PER_MONTH)),
    "freedom_target_annual_after_tax": (
        "Freedom target (per year, after tax)", "money", 0.0, 10_000_000.0,
        "What you need each year after tax to leave the Rat Race.",
        lambda: float(config.FUND_DECK_DEFAULT_FREEDOM_AFTER_TAX)),
    "tax_rate_pct": (
        "Effective tax rate (estimate)", "pct", 0.0, 60.0,
        "Used to gross the after-tax target up to the pre-tax income the blocks must "
        "pay. 0 for a Roth IRA.",
        lambda: float(config.FUND_DECK_DEFAULT_TAX_RATE_PCT)),
    "bonuses_per_year": (
        "Work bonuses per year", "int", 0, 12,
        "Lump-sum bonuses you expect each year. They never count in the regular pace; "
        "with a typical amount below, a separate 'with bonuses' estimate is shown.",
        lambda: 2),
    "typical_bonus": (
        "Typical bonus (after tax, optional)", "money", 0.0, 10_000_000.0,
        "Roughly what one bonus adds. Leave blank to keep every estimate paycheck-only.",
        lambda: None),
    "lt_tax_rate_pct": (
        "Long-term capital-gains rate (estimate)", "pct", 0.0, 40.0,
        "Tax on gains from shares held more than a year — used to price a swap.",
        lambda: float(config.FUND_DECK_DEFAULT_LT_TAX_RATE_PCT)),
    "swap_breakeven_months": (
        "Swap must pay back within (months)", "int", 1, 60,
        "A swap is only shown when the extra income repays its one-time cost this fast.",
        lambda: int(config.FUND_DECK_DEFAULT_SWAP_BREAKEVEN_MONTHS)),
}


# ---------------------------------------------------------------------------
# Settings (per book, state.metadata — the autopilot_params pattern)
# ---------------------------------------------------------------------------
def defaults() -> dict:
    return {k: spec[-1]() for k, spec in SETTINGS.items()}


def _coerce(key: str, value):
    label, kind, lo, hi, _help, _d = SETTINGS[key]
    if value is None or (isinstance(value, str) and not value.strip()):
        if key in ("contribution_per_paycheck", "typical_bonus"):
            return None                      # "not set" is a real, distinct state
        raise ValueError(f"{label} is required")
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number")
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number") from None
    if not math.isfinite(num):
        raise ValueError(f"{label} must be a number")
    if kind == "int":
        if num != int(num):
            raise ValueError(f"{label} must be a whole number")
        num = int(num)
    if not (lo <= num <= hi):
        raise ValueError(f"{label} must be between {lo:g} and {hi:g}")
    return round(num, 2) if kind in ("money", "pct") else num


def _merged(stored: dict | None) -> dict:
    out = defaults()
    for k, v in (stored or {}).items():
        if k in SETTINGS:
            try:
                out[k] = _coerce(k, v)
            except ValueError:
                pass            # a bad stored value falls back to the default
    return out


def resolve(state: dict | None = None) -> dict:
    state = state if state is not None else log.load_state()
    return _merged((state.get("metadata") or {}).get(_KEY))


def set_settings(values: dict) -> dict:
    """Validate and save a partial dict of settings for THIS book."""
    if not isinstance(values, dict):
        raise ValueError("settings must be an object")
    clean = {}
    for k, v in values.items():
        if k not in SETTINGS:
            raise ValueError(f"unknown setting: {k}")
        clean[k] = _coerce(k, v)

    def _apply(st):
        stored = dict(st.setdefault("metadata", {}).get(_KEY) or {})
        stored.update(clean)
        st["metadata"][_KEY] = {k: v for k, v in stored.items() if k in SETTINGS}

    log.mutate_state(_apply)
    return resolve()


def describe_settings(state: dict | None = None) -> list[dict]:
    values = resolve(state)
    dflt = defaults()
    return [{"key": k, "label": label, "kind": kind, "min": lo, "max": hi,
             "help": help_, "value": values[k], "default": dflt[k]}
            for k, (label, kind, lo, hi, help_, _d) in SETTINGS.items()]


# ---------------------------------------------------------------------------
# The fund list (per book, editable; config.FUND_DECK_SETS is the default)
# ---------------------------------------------------------------------------
_FUNDS_KEY = "fund_deck_sets"
_TICKER_RE = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")


def default_sets() -> list[dict]:
    return [{"key": g["key"], "name": g["name"], "color": g["color"],
             "funds": [{"ticker": t, "role": r} for t, r in g["funds"]]}
            for g in config.FUND_DECK_SETS]


def validate_sets(raw) -> list[dict]:
    """Normalize and validate an edited fund list. Raises ValueError with a message
    the page can show. Tickers are upper-cased; a ticker may appear only once
    across the whole deck."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("the deck needs at least one group")
    out, seen, keys = [], set(), set()
    for i, g in enumerate(raw):
        if not isinstance(g, dict):
            raise ValueError("each group must be an object")
        name = str(g.get("name") or "").strip()
        if not name or len(name) > 40:
            raise ValueError(f"group {i + 1} needs a name (up to 40 characters)")
        color = str(g.get("color") or "slate").strip().lower()
        if color not in config.FUND_DECK_COLORS:
            raise ValueError(f"{name}: color must be one of {', '.join(config.FUND_DECK_COLORS)}")
        key = str(g.get("key") or "").strip() or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        base, n = key or f"group-{i + 1}", 2
        while key in keys or not key:
            key, n = f"{base}-{n}", n + 1
        keys.add(key)
        funds = []
        for f in g.get("funds") or []:
            f = f if isinstance(f, dict) else {"ticker": f}
            t = str(f.get("ticker") or "").strip().upper()
            if not _TICKER_RE.match(t):
                raise ValueError(f"'{t or '(blank)'}' is not a valid ticker")
            if t in seen:
                raise ValueError(f"{t} is on the deck twice")
            role = str(f.get("role") or "other").strip().lower()
            if role not in config.FUND_DECK_ROLES:
                raise ValueError(f"{t}: role must be one of {', '.join(config.FUND_DECK_ROLES)}")
            seen.add(t)
            funds.append({"ticker": t, "role": role})
        out.append({"key": key, "name": name, "color": color, "funds": funds})
    if not seen:
        raise ValueError("the deck needs at least one fund")
    if len(seen) > config.FUND_DECK_MAX_FUNDS:
        raise ValueError(f"the deck holds at most {config.FUND_DECK_MAX_FUNDS} funds")
    return out


def fund_sets(state: dict | None = None) -> list[dict]:
    """This book's fund list: its saved edit, else the default shortlist. A stored
    list that no longer validates falls back to the default rather than breaking
    the page."""
    state = state if state is not None else log.load_state()
    stored = (state.get("metadata") or {}).get(_FUNDS_KEY)
    if stored:
        try:
            return validate_sets(stored)
        except ValueError:
            pass
    return default_sets()


def set_fund_sets(raw) -> list[dict]:
    clean = validate_sets(raw)
    log.mutate_state(lambda st: st.setdefault("metadata", {}).__setitem__(_FUNDS_KEY, clean))
    return clean


def reset_fund_sets() -> list[dict]:
    log.mutate_state(lambda st: (st.setdefault("metadata", {}).pop(_FUNDS_KEY, None), None)[1])
    return default_sets()


# ---------------------------------------------------------------------------
# Pure model — a function of the frame and the yield only
# ---------------------------------------------------------------------------
def _atr_series(df: pd.DataFrame, window: int = config.ATR_WINDOW) -> pd.Series:
    """Wilder ATR at every bar — the same recursion as ``indicators.atr``, whose
    value at bar i depends only on bars <= i, so indexing this series equals calling
    ``indicators.atr`` on ``df.iloc[:i+1]``."""
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()],
                   axis=1).max(axis=1)
    out = tr.ewm(alpha=1 / window, min_periods=window, adjust=False).mean()
    out[np.arange(len(out)) < window] = np.nan   # indicators.atr needs window+1 bars
    return out


def _hv_series(df: pd.DataFrame, window: int = 20) -> pd.Series:
    """Annualized realized vol (decimal) at every bar — ``indicators.hist_vol``'s
    definition (std of the last ``window`` daily log returns x sqrt(252))."""
    c = df["Close"].astype(float)
    rets = np.log(c / c.shift(1))
    return rets.rolling(window).std(ddof=1) * np.sqrt(252)


def _strike(spot: float, atr_value: float, depth_mult: float) -> float:
    return round((spot + depth_mult * atr_value) * 2) / 2


def weekly_juice_pct(spot: float, atr_value: float, sigma: float, depth: str,
                     dte: int, q: float = 0.0) -> float | None:
    """Model extrinsic of one short call as % of spot per 7-calendar-day week."""
    import indicators
    if not (spot and spot > 0 and atr_value and atr_value > 0 and sigma and sigma > 0
            and dte and dte > 0):
        return None
    k = _strike(spot, atr_value, config.INDEX_STRIKE_DEPTH_ATR[depth])
    if k <= 0:
        return None
    price = indicators._bs_call_price(spot, k, dte / 365.0, config.RISK_FREE_RATE,
                                      sigma, q)
    extrinsic = max(price - max(spot - k, 0.0), 0.0)
    return extrinsic / spot * (7.0 / dte) * 100.0


def juice_series(df: pd.DataFrame | None, annual_div_pct: float | None,
                 max_obs: int | None = None) -> dict:
    """{depth: {cadence: [weekly_pct, ...]}} over the trailing ``max_obs`` bars,
    oldest first. Bars without a priceable input (warm-up) are skipped."""
    max_obs = max_obs or max(config.FUND_DECK_WINDOWS.values())
    out = {d: {c: [] for c in config.FUND_DECK_CADENCE_DAYS} for d in DEPTHS}
    if df is None or df.empty or len(df) < config.ATR_WINDOW + 2:
        return out
    q = (annual_div_pct or 0.0) / 100.0
    closes = df["Close"].astype(float).to_numpy()
    atrs = _atr_series(df).to_numpy()
    hvs = _hv_series(df).to_numpy()
    for i in range(max(0, len(df) - max_obs), len(df)):
        s, a, v = closes[i], atrs[i], hvs[i]
        if not (np.isfinite(s) and np.isfinite(a) and np.isfinite(v)):
            continue
        for d in DEPTHS:
            for c, dte in config.FUND_DECK_CADENCE_DAYS.items():
                pct = weekly_juice_pct(float(s), float(a), float(v), d, dte, q)
                if pct is not None:
                    out[d][c].append(pct)
    return out


def _median_tail(values: list[float], n: int) -> float | None:
    """Median of the newest ``n`` values, or None with fewer than ``n`` — a window
    the history can't fill is UNMEASURED, never a short-sample number."""
    if len(values) < n:
        return None
    return float(statistics.median(values[-n:]))


def _max_drawdown_pct(closes: pd.Series) -> float | None:
    if closes is None or len(closes) < 2:
        return None
    peak = closes.cummax()
    dd = (closes / peak - 1.0).min()
    return None if pd.isna(dd) else round(float(dd) * 100, 1)


def owned_shares(state: dict) -> dict[str, int]:
    """Shares held per ticker, replayed from the log — lives in index_ledger (a
    ledger replay the executor's coverage check also needs; the deck itself has
    zero authority and is never imported by the decision path)."""
    import index_ledger
    return index_ledger.owned_shares(state)


def gross_monthly_target(settings: dict) -> float | None:
    """The pre-tax monthly income the after-tax freedom target needs."""
    annual = settings.get("freedom_target_annual_after_tax")
    rate = float(settings.get("tax_rate_pct") or 0.0) / 100.0
    if not annual or rate >= 1.0:
        return None
    return annual / (1.0 - rate) / 12.0


def build_deed(ticker: str, df: pd.DataFrame | None, annual_div_pct: float | None,
               *, shares_owned: int, settings: dict, weeklies: bool | None,
               weeklies_known: bool, div_history: dict | None = None) -> dict:
    """One fund's deed card. PURE — every input is passed in."""
    lot = config.SHARES_PER_LOT
    deed = {"ticker": ticker, "model": "estimate", "data_ok": False,
            "weeklies": weeklies, "weeklies_known": weeklies_known,
            "dividend_yield_pct": annual_div_pct,
            "dividend_known": annual_div_pct is not None}
    if df is None or df.empty:
        deed["why"] = "no price history yet"
        return deed
    closes = df["Close"].astype(float)
    spot = float(closes.iloc[-1])
    deed.update({"data_ok": True, "price": round(spot, 2),
                 "price_date": str(df.index[-1])[:10],
                 "block_price": round(spot * lot, 2)})

    # Price: 30-calendar-day average close and the "deal" discount against it.
    try:
        last_day = pd.Timestamp(df.index[-1])
        recent = closes[pd.to_datetime(df.index) > last_day - pd.Timedelta(days=30)]
    except Exception:  # noqa: BLE001 — a non-date index falls back to 21 bars
        recent = closes.tail(21)
    avg30 = float(recent.mean()) if len(recent) else None
    deed["block_price_30d_avg"] = round(avg30 * lot, 2) if avg30 else None
    deed["deal_pct"] = (round((avg30 - spot) / avg30 * 100, 1) if avg30 else None)

    # Risk.
    hv = _hv_series(df).iloc[-1]
    deed["volatility_pct"] = None if pd.isna(hv) else round(float(hv) * 100, 1)
    deed["max_drawdown_1y_pct"] = _max_drawdown_pct(closes.tail(252))

    # Dividends per block: the fund's real average over the last full years when
    # its history is known (dividend_history), else today's quoted yield.
    avg = (div_history or {}).get("avg_annual_per_share")
    if avg:
        div_month = avg * lot / 12.0
        deed.update({"dividend_source": "avg_history",
                     "dividend_avg_annual_per_share": avg,
                     "dividend_avg_years": (div_history or {}).get("years_used"),
                     "dividend_ttm_per_share": (div_history or {}).get("ttm_per_share"),
                     "dividend_by_year": (div_history or {}).get("by_year"),
                     "dividend_avg_yield_pct": round(avg / spot * 100, 2),
                     "dividend_known": True})
        if annual_div_pct is None:
            annual_div_pct = round(avg / spot * 100, 4)   # also feeds the call model's q
    else:
        div_month = (annual_div_pct / 100.0 * spot * lot / 12.0
                     if annual_div_pct is not None else None)
        deed["dividend_source"] = "quoted_yield" if div_month is not None else "unknown"
    deed["dividend_per_block_month"] = round(div_month, 2) if div_month is not None else None

    # Which expiration cycles this fund can actually trade. A fund without
    # weeklies only lists the standard monthly (3rd-Friday) expirations, so its
    # shortest cycle is the ~4-week call — its premium is spread across those
    # weeks (calls_per_block_week) rather than pretending to a weekly it can't
    # sell. Only CONFIRMED weeklies unlock the weekly/bi-weekly cycles: an
    # unknown status counts as monthly, the conservative side — the same rule
    # index_metrics and swap_opportunities already use for the income figures.
    available = list(config.FUND_DECK_CADENCE_DAYS) if weeklies is True else ["monthly"]
    deed["available_cadences"] = available
    deed["min_cadence"] = available[0]
    # Price change over the last year (history, shown beside the income return).
    deed["price_change_1y_pct"] = (round((spot / float(closes.iloc[-252]) - 1) * 100, 1)
                                   if len(closes) >= 252 and float(closes.iloc[-252]) > 0 else None)
    block = spot * lot
    div_pct_yr = round(div_month * 12 / block * 100, 2) if div_month is not None and block else None

    # Rent: per depth x cadence, typical (median) model call income per block.
    series = juice_series(df, annual_div_pct)
    target = gross_monthly_target(settings)
    min_obs = config.CAPACITY_MIN_OBS
    rent = {}
    for d in DEPTHS:
        rent[d] = {}
        for c in config.FUND_DECK_CADENCE_DAYS:
            vals = series[d][c]
            windows = {w: _median_tail(vals, n) for w, n in config.FUND_DECK_WINDOWS.items()}
            # Headline "typical": the median over everything up to the 52-week
            # window, once there are at least CAPACITY_MIN_OBS observations.
            typical = (float(statistics.median(vals)) if len(vals) >= min_obs else None)
            wk = typical / 100.0 * spot * lot if typical is not None else None
            mo = wk * config.WEEKS_PER_MONTH if wk is not None else None
            total = (mo + (div_month or 0.0)) if mo is not None else None
            weeks = config.FUND_DECK_CADENCE_DAYS[c] / 7.0
            calls_pct_yr = round(mo * 12 / block * 100, 2) if mo is not None and block else None
            rent[d][c] = {
                "available": c in available,
                "weeks_per_cycle": weeks,
                "calls_per_cycle": round(wk * weeks, 2) if wk is not None else None,
                "calls_pct_yr": calls_pct_yr,
                "dividend_pct_yr": div_pct_yr,
                "income_pct_yr": (round((calls_pct_yr or 0) + (div_pct_yr or 0), 2)
                                  if calls_pct_yr is not None else None),
                "obs": len(vals),
                "estimated": len(vals) < min_obs,
                "current_wk_pct": round(vals[-1], 4) if vals else None,
                "typical_wk_pct": round(typical, 4) if typical is not None else None,
                "windows_wk_pct": {w: (round(v, 4) if v is not None else None)
                                   for w, v in windows.items()},
                "calls_per_block_week": round(wk, 2) if wk is not None else None,
                "calls_per_block_month": round(mo, 2) if mo is not None else None,
                "total_per_block_month": round(total, 2) if total is not None else None,
                "yield_on_block_pct_yr": (round(total * 12 / (spot * lot) * 100, 2)
                                          if total is not None else None),
                "blocks_to_freedom": (math.ceil(target / total)
                                      if target and total and total > 0 else None),
            }
    deed["rent"] = rent

    # Holdings and the next block.
    owned = int(shares_owned or 0)
    to_next = lot - (owned % lot)
    dollars = to_next * spot
    contrib = settings.get("contribution_per_paycheck")
    per_month = settings.get("paychecks_per_month") or 0
    paychecks = math.ceil(dollars / contrib) if contrib else None
    deed.update({
        "shares_owned": owned,
        "blocks_owned": owned // lot,
        "shares_to_next_block": to_next,
        "dollars_to_next_block": round(dollars, 2),
        "paychecks_to_next_block": paychecks,
        "months_to_next_block": (round(paychecks / per_month, 1)
                                 if paychecks is not None and per_month else None),
    })
    return deed


# ---------------------------------------------------------------------------
# Page payload
# ---------------------------------------------------------------------------
_warming = threading.Lock()


def _warm(tickers: list[str]) -> None:
    """Fill the cold caches (bars, weeklies, dividend yield) off the request path."""
    def run():
        if not _warming.acquire(blocking=False):
            return
        try:
            import data_handler
            import dividend_history
            import dividends
            import weeklies
            for t in tickers:
                try:
                    data_handler.get_daily(t)
                    weeklies.has_weeklies(t)
                    dividends.yield_for(t)
                    dividend_history.refresh(t)
                except Exception:  # noqa: BLE001 — warming is best-effort
                    pass
        finally:
            _warming.release()
    threading.Thread(target=run, name="fund-deck-warm", daemon=True).start()


def _buy_price(df, light):
    """The recommended buy price for the shares at today's light (csp_flywheel)."""
    try:
        import csp_flywheel
        return csp_flywheel.buy_price(df, None, light)
    except Exception:  # noqa: BLE001 — display sugar on the card
        return None


def _chosen_fund(state: dict) -> str:
    try:
        import index_allocation
        return index_allocation.resolve(state).get("chosen_fund") or ""
    except Exception:  # noqa: BLE001 — the pick is display sugar on the deck
        return ""


def current_regime() -> str | None:
    try:
        import screening
        return (screening.regime() or {}).get("status")
    except Exception:  # noqa: BLE001 — the light is a display default, never required
        return None


def deck(state: dict | None = None, *, warm: bool = True) -> dict:
    """Every deed, grouped by color set, plus the settings and the regime default."""
    import alpha_vantage
    import data_handler
    import dividend_history
    import dividends
    import weeklies

    state = state if state is not None else log.load_state()
    av = alpha_vantage.configured()
    settings = resolve(state)
    held = owned_shares(state)
    cold: list[str] = []
    sets = []
    groups = fund_sets(state)
    regime_now = current_regime()
    for group in groups:
        deeds = []
        for fund in group["funds"]:
            t = fund["ticker"]
            df = data_handler.get_daily(t)
            q = dividends.cached_annual_yield_pct(t, state)
            found, wk = weeklies.cached(t)
            hist = dividend_history.cached_summary(t)
            if (df is None or df.empty or q is None or not found
                    or (av and not dividend_history.is_fresh(t))):
                cold.append(t)
            deed = build_deed(t, df, q, shares_owned=held.get(t, 0),
                              settings=settings, weeklies=wk, weeklies_known=found,
                              div_history=hist)
            deed["role"] = fund["role"]
            try:
                import csp_flywheel
                deed["light"] = csp_flywheel.fund_light_for(t, df)
                deed["put_light"] = csp_flywheel.put_light(regime_now, deed["light"])
            except Exception:  # noqa: BLE001 — display sugar on the card
                deed["light"], deed["put_light"] = None, None
            deed["buy_price"] = _buy_price(df, (deed["put_light"] or {}).get("used") or regime_now)
            deeds.append(deed)
        sets.append({"key": group["key"], "name": group["name"],
                     "color": group["color"], "deeds": deeds})
    if warm and cold:
        _warm(cold)
    regime = regime_now
    depth = regime if regime in DEPTHS else "yellow"
    try:
        import swap_opportunities
        swaps = swap_opportunities.find(
            state, groups, {d["ticker"]: d for s in sets for d in s["deeds"]}, settings, depth)
    except Exception as e:  # noqa: BLE001 — the swap line is optional; never break the deck
        swaps = {"opportunities": [], "notes": {}, "error": str(e), "authority": "none"}
    return {
        "swaps": swaps,
        "sets": sets,
        "fund_list": groups,
        "fund_list_is_default": groups == default_sets(),
        "roles": list(config.FUND_DECK_ROLES),
        "colors": list(config.FUND_DECK_COLORS),
        "max_funds": config.FUND_DECK_MAX_FUNDS,
        "settings": describe_settings(state),
        "gross_monthly_target": (round(gross_monthly_target(settings), 2)
                                 if gross_monthly_target(settings) else None),
        "regime": regime,
        # The fund the operator picked for their next block (index_allocation),
        # so each card can show / change it. "" = automatic.
        "chosen_fund": _chosen_fund(state),
        "default_depth": depth,
        "depths": {d: config.INDEX_STRIKE_DEPTH_ATR[d] for d in DEPTHS},
        "cadences": dict(config.FUND_DECK_CADENCE_DAYS),
        "windows": dict(config.FUND_DECK_WINDOWS),
        "min_obs": config.CAPACITY_MIN_OBS,
        "weeks_per_month": round(config.WEEKS_PER_MONTH, 4),
        "warming": cold if warm else [],
        "authority": "none",
    }
