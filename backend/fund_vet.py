"""fund_vet — "is this a fund that works for the put/call wheel?" when you add one
to the Fund Deck (ZERO authority: it warns, it never blocks a save or feeds a
verdict). Three questions, read live:

  weeklies    does it list weekly expirations? (monthly-only can't run the weekly
              cycle; unknown is a warning, not a pass)
  liquidity   the put you'd sell: bid–ask spread and open interest near the money
              (the same tests as the Wheel-ready badge, ``wheel_ready.assess``). The
              spread is only judged during trading hours (9:45 ET to the close);
              off-hours it reads "unknown" and the card says when to re-check
  volatility  rated from at-the-money implied vol (with realized vol, IV rank and
              the weekly time value it pays alongside):
                low       IV < 15%   thin premium (SCHD-like) — safe but slow cash flow
                moderate  15–28%     the sweet spot: steady premium, calm swings
                elevated  28–45%     rich premium, bigger swings — size smaller
                high      > 45%      gap risk — premium is paying for it

Verdicts: GOOD_FIT (weeklies + liquid + moderate/elevated), CHECK (something
unknown, thin or at an extreme), POOR_FIT (no weeklies, or a spread over 3× the
limit). Read-only, advice only. PURE core: ``assess``; ``vet`` is the live wrapper.
"""
from __future__ import annotations

from datetime import date

import config

# PROPOSED_DEFAULT — advice only, deliberately not config switches.
VOL_BANDS = ((15.0, "low"), (28.0, "moderate"), (45.0, "elevated"))   # above the last = "high"
VOL_TEXT = {
    "low": "Low volatility — premium is thin, so cash flow is slow (steady price, though).",
    "moderate": "Moderate volatility — the sweet spot: steady premium without wild swings.",
    "elevated": "Elevated volatility — richer premium, but bigger swings; size steps smaller.",
    "high": "High volatility — the premium is paying for gap risk; keep steps small and cash deep.",
}


def rate_volatility(iv: float | None, realized: float | None = None) -> dict:
    """Rate from at-the-money IV (percent); realized vol stands in when no IV is
    quoted. PURE."""
    basis, used = ("implied", iv) if iv is not None else (("realized", realized) if realized is not None else (None, None))
    if used is None:
        return {"rating": None, "basis": None, "iv": iv, "realized": realized,
                "text": "No implied or realized volatility available yet."}
    rating = next((name for cap, name in VOL_BANDS if used < cap), "high")
    out = {"rating": rating, "basis": basis, "value": round(float(used), 1), "iv": iv, "realized": realized,
           "text": VOL_TEXT[rating]}
    if iv is not None and realized:
        ratio = iv / realized
        out["iv_vs_realized"] = round(ratio, 2)
        out["premium_vs_realized"] = ("rich — options pay more than the fund has been moving" if ratio >= 1.2 else
                                      "cheap — options pay less than the fund has been moving" if ratio <= 0.8 else
                                      "fair — priced about in line with recent movement")
    return out


def assess(*, ticker: str, weekly: bool | None, wheel: dict, iv: float | None, realized: float | None,
           iv_rank: float | None, quotes_live: bool = True) -> dict:
    """Combine the three questions into one verdict. ``wheel`` is the result of
    ``wheel_ready.assess``. PURE."""
    by = {c["key"]: c for c in wheel.get("checks", [])}
    if weekly is True:
        wk = {"status": "pass", "detail": "Weekly options are listed."}
    elif weekly is False:
        wk = {"status": "fail", "detail": "Monthly options only — it can't run the weekly cycle."}
    else:
        wk = {"status": "warn", "detail": "Couldn't confirm weekly options (no chain read) — check before relying on it."}
    liq = by.get("liquid", {"status": "unknown", "detail": "No option chain read yet."})
    liq = {"status": liq["status"], "detail": liq["detail"]}
    vol = rate_volatility(iv, realized)
    if iv_rank is not None:
        vol["iv_rank"] = round(float(iv_rank), 0)
    prem = by.get("premium")
    hopeless = wheel.get("verdict") == "not_for_puts" and weekly is not False
    reasons: list[str] = []
    if weekly is False:
        verdict = "poor_fit"
        reasons.append("no weekly options")
    elif hopeless:
        verdict = "poor_fit"
        reasons.append("the bid–ask spread is far too wide")
    else:
        ok_vol = vol["rating"] in ("moderate", "elevated")
        if wk["status"] == "pass" and liq["status"] == "pass" and ok_vol:
            verdict = "good_fit"
        else:
            verdict = "check"
            if wk["status"] != "pass":
                reasons.append("weeklies unconfirmed")
            if liq["status"] == "fail":
                reasons.append("options look thin")
            elif liq["status"] == "unknown":
                reasons.append("the spread can only be judged 9:45 ET to the close — re-check then"
                               if not quotes_live else "liquidity unknown right now")
            if vol["rating"] is None:
                reasons.append("volatility unknown")
            elif not ok_vol:
                reasons.append(f"volatility is {vol['rating']}")
    text = {"good_fit": "Looks like a good fit for the wheel.",
            "check": "Worth a closer look: " + ", ".join(reasons) + ".",
            "poor_fit": "Poor fit for the wheel: " + ", ".join(reasons) + "."}[verdict]
    return {"ticker": ticker, "verdict": verdict, "text": text, "weeklies": wk, "liquidity": liq,
            "volatility": vol, "premium": ({"status": prem["status"], "detail": prem["detail"]} if prem else None),
            "target_put": wheel.get("target_put"), "quotes_live": quotes_live, "authority": "none"}


def vet(ticker: str, today: date | None = None, fetch=None, weekly_lookup=None,
        quotes_live: bool | None = None) -> dict:
    """Read the fund live and assess it. Reads the chain and daily bars; never writes.
    Outside trading hours (``market_calendar.quotes_reliable``) the bid–ask spread is
    not judged — it reads "unknown" and the card says when to re-check."""
    import csp_flywheel as cf
    import data_handler
    import fund_deck
    import indicators
    import iv_history
    import wheel_ready
    t = (ticker or "").strip().upper()
    if not fund_deck._TICKER_RE.match(t):
        raise ValueError(f"'{t or '(blank)'}' is not a valid ticker")
    today = today or date.today()
    if quotes_live is None:
        import market_calendar
        quotes_live = market_calendar.quotes_reliable()
    if weekly_lookup is None:
        import weeklies
        weekly_lookup = weeklies.has_weeklies
    try:
        weekly = weekly_lookup(t)
    except Exception:  # noqa: BLE001 — unknown, not a fail
        weekly = None
    try:
        spot, chain = (fetch or cf._fetch_chain)(t)
    except Exception:  # noqa: BLE001
        spot, chain = None, []
    try:
        df = data_handler.get_daily(t)
    except Exception:  # noqa: BLE001
        df = None
    spot = spot or (indicators.last(df) if df is not None else None)
    light = cf.fund_light_for(t, df) if df is not None else None
    exp = cf.choose_expiration_v2(chain, today) if chain else None
    iv = cf.atm_iv(chain, float(spot), exp) if (chain and spot) else None
    realized = indicators.hist_vol(df) if df is not None else None
    try:
        ivr = iv_history.iv_rank(t, iv).get("iv_rank")
    except Exception:  # noqa: BLE001
        ivr = None
    wheel = wheel_ready.assess(ticker=t, in_deck=False, spot=spot, contracts=chain, weekly=weekly, light=light,
                               ma200=None, cash=None, ex_date=None, iv_rank=ivr, today=today,
                               quotes_live=quotes_live)
    return assess(ticker=t, weekly=weekly, wheel=wheel, iv=iv, realized=realized, iv_rank=ivr,
                  quotes_live=quotes_live)
