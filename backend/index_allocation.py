"""Block allocation — where new money goes next (index-accumulation Step 6).

ADVISORY. It names a target fund; nothing is bought without Travis's tap. Cycling
between funds happens ONLY through where new money goes — never by selling.

Stages, in order (settings per book, ``state.metadata.index_allocation``):

0. YOUR PICK (Travis, 2026-12-02) — ``chosen_fund``: the fund the operator chose
   on its card ("Make this my next block"). While set, every new share goes to
   it, ahead of every stage below, until they switch back to automatic (clear
   it). Still advisory: it only names the target.

1. STARTER [TRAVIS_EXTENSION] — until ``starter_blocks`` (default 1) blocks of the
   starter fund exist, every new share goes to it. Travis hasn't picked one yet
   (2026-11-30); while it's unset the dashboard SUGGESTS the fund whose block is
   cheapest (the quickest first block that can carry calls) and labels it so.
2. CORE [PROPOSED_DEFAULT, OFF] — optionally build ``core_blocks`` of
   ``core_fund`` next. Off by default: Travis chose cashflow-only (2026-11-30).
3. ROTATION — each new block goes to the best fund by the scoring mode:
     * ``CASHFLOW`` (default; Travis 2026-11-30): conservative monthly income per
       block (calls + dividends) per dollar of block cost — the spec's
       JUICE_PER_DOLLAR with dividends included;
     * ``DISCOUNT``: % below the 50- (or 200-) day moving average.

One block at a time (agreed 2026-11-30): a fund with a block IN PROGRESS (some
shares, not yet 100) keeps the new money until that block completes, so the
target never flips back and forth on small score changes and paychecks never
scatter across half-built blocks.

DEALS: any deck fund whose block costs at least ``DEAL_THRESHOLD_PCT`` below its
30-day average is listed ("IWM deal: block is 12% off") — information only.
"""
from __future__ import annotations

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT
_KEY = "index_allocation"
MODES = ("CASHFLOW", "DISCOUNT", "TARGET")
DEAL_THRESHOLD_PCT = 10.0          # PROPOSED_DEFAULT (spec)

DEFAULTS = {"chosen_fund": "", "starter_fund": "", "starter_blocks": 1, "core_fund": "", "core_blocks": 0,
            "mode": "CASHFLOW", "discount_ma": 50, "targets": {}}


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def _clean(values: dict, deck_tickers: set[str] | None = None) -> dict:
    out = {}
    for k, v in values.items():
        if k not in DEFAULTS:
            raise ValueError(f"unknown allocation setting: {k}")
        if k in ("chosen_fund", "starter_fund", "core_fund"):
            t = str(v or "").strip().upper()
            if t and deck_tickers is not None and t not in deck_tickers:
                raise ValueError(f"{t} isn't on your Fund Deck — add it there first")
            out[k] = t
        elif k in ("starter_blocks", "core_blocks"):
            try:
                n = int(v)
            except (TypeError, ValueError):
                raise ValueError(f"{k.replace('_', ' ')} must be a whole number") from None
            if not 0 <= n <= 20:
                raise ValueError(f"{k.replace('_', ' ')} must be between 0 and 20")
            out[k] = n
        elif k == "mode":
            m = str(v or "").strip().upper()
            if m not in MODES:
                raise ValueError(f"mode must be one of {', '.join(MODES)}")
            out[k] = m
        elif k == "targets":
            # TARGET mode (Travis, 2026-12-21): each fund's share of the book, in %.
            if not isinstance(v, dict):
                raise ValueError("targets must be {fund: percent}")
            tg = {}
            for tk, pct in v.items():
                t = str(tk or "").strip().upper()
                if not t:
                    continue
                if deck_tickers is not None and t not in deck_tickers:
                    raise ValueError(f"{t} isn't on your Fund Deck — add it there first")
                try:
                    x = float(pct)
                except (TypeError, ValueError):
                    raise ValueError(f"{t}'s target must be a number") from None
                if not 0 <= x <= 100:
                    raise ValueError(f"{t}'s target must be between 0 and 100%")
                if x > 0:
                    tg[t] = round(x, 2)
            if sum(tg.values()) > 100.0001:
                raise ValueError("targets add up to more than 100%")
            out[k] = tg
        elif k == "discount_ma":
            if int(v) not in (50, 200):
                raise ValueError("discount moving average must be 50 or 200")
            out[k] = int(v)
    return out


def resolve(state: dict | None = None) -> dict:
    state = state if state is not None else log.load_state()
    stored = (state.get("metadata") or {}).get(_KEY) or {}
    out = dict(DEFAULTS)
    try:
        out.update(_clean(stored))
    except (ValueError, TypeError):
        pass
    return out


def set_settings(values: dict, deck_tickers: set[str] | None = None) -> dict:
    if not isinstance(values, dict):
        raise ValueError("settings must be an object")
    clean = _clean(values, deck_tickers)

    def _apply(st):
        cur = dict((st.setdefault("metadata", {}).get(_KEY)) or {})
        cur.update(clean)
        st["metadata"][_KEY] = cur

    log.mutate_state(_apply)
    return resolve()


# ---------------------------------------------------------------------------
# The decision (pure)
# ---------------------------------------------------------------------------
def weights(funds: dict[str, dict]) -> dict[str, float]:
    """Each fund's share of the book's fund value, in % (shares × price). PURE."""
    vals = {t: float(f.get("shares") or 0) * float(f.get("price") or 0) for t, f in funds.items()}
    total = sum(vals.values())
    return {t: round(v / total * 100.0, 2) if total else 0.0 for t, v in vals.items()}


def score(fund: dict, mode: str, discounts: dict[str, float | None],
          targets: dict[str, float] | None = None, actual: dict[str, float] | None = None) -> float | None:
    if mode == "DISCOUNT":
        return discounts.get(fund["ticker"])
    if mode == "TARGET":
        # Furthest under its target weight first; a fund with no target never scores.
        tg = (targets or {}).get(fund["ticker"])
        return None if not tg else round(tg - (actual or {}).get(fund["ticker"], 0.0), 4)
    return fund.get("income_per_dollar_month")


def decide(funds: dict[str, dict], settings: dict, *, discounts: dict[str, float | None] | None = None,
           deal_pcts: dict[str, float | None] | None = None) -> dict:
    """Where the next shares go. ``funds`` is index_metrics' per-fund dict (deck
    funds only): shares, blocks_owned, block_cost, dollars_to_next_block,
    shares_to_next_block, monthly_per_block, income_per_dollar_month."""
    discounts = discounts or {}
    mode = settings.get("mode", "CASHFLOW")
    usable = {t: f for t, f in funds.items() if f.get("block_cost")}

    ranking = []
    actual = weights(funds)
    targets = settings.get("targets") or {}
    for t, f in usable.items():
        s = score(f, mode, discounts, targets, actual)
        if s is not None:
            ranking.append({"ticker": t, "score": round(s, 6)})
    ranking.sort(key=lambda r: -r["score"])

    def pick(t, stage, reason, suggested=False):
        f = usable.get(t) or funds.get(t) or {}
        others = [r for r in ranking if r["ticker"] != t]
        mine = next((r["score"] for r in ranking if r["ticker"] == t), None)
        return {"stage": stage, "target": t, "reason": reason, "suggested": suggested,
                "score": mine, "score_mode": mode,
                "runner_up": others[0] if others else None,
                "shares_to_go": f.get("shares_to_next_block"),
                "dollars_to_go": f.get("dollars_to_next_block")}

    out = None
    chosen = settings.get("chosen_fund") or ""
    if chosen and chosen in funds:
        out = pick(chosen, "chosen",
                   f"Your pick: every new share goes to {chosen} until you switch back to automatic.")
    starter = settings.get("starter_fund") or ""
    n_start = int(settings.get("starter_blocks") or 0)
    total_blocks = sum(int(f.get("blocks_owned") or 0) for f in funds.values())
    if out is None and n_start > 0:
        if starter and starter in funds and int(funds[starter].get("blocks_owned") or 0) < n_start:
            out = pick(starter, "starter",
                       f"Starter stage: every new share goes to {starter} until "
                       + (f"{n_start} blocks are complete." if n_start > 1 else "its first block is complete."))
        elif not starter and total_blocks < n_start and usable:
            cheapest = min(usable.values(), key=lambda f: f["block_cost"])
            out = pick(cheapest["ticker"], "starter",
                       f"Starter stage — suggested {cheapest['ticker']}: the cheapest block, so the "
                       f"first calls start soonest. Pick your own starter fund in the settings.",
                       suggested=True)
    core = settings.get("core_fund") or ""
    n_core = int(settings.get("core_blocks") or 0)
    if out is None and core and n_core > 0 and core in funds \
            and int(funds[core].get("blocks_owned") or 0) < n_core:
        out = pick(core, "core", f"Core stage: building {n_core} block{'s' if n_core > 1 else ''} of {core}.")
    if out is None:
        partial = [f for f in usable.values() if 0 < int(f.get("shares") or 0) % LOT]
        if partial:
            f = max(partial, key=lambda x: int(x["shares"]) % LOT)
            out = pick(f["ticker"], "rotation",
                       f"Finishing the {f['ticker']} block in progress ({int(f['shares']) % LOT}/100) "
                       f"before starting another — one block at a time.")
        elif ranking:
            label = ("best income per dollar" if mode == "CASHFLOW"
                     else "furthest under its target weight" if mode == "TARGET"
                     else f"furthest below its {settings.get('discount_ma', 50)}-day average")
            out = pick(ranking[0]["ticker"], "rotation", f"Rotation: {ranking[0]['ticker']} has the {label}.")

    deals = []
    for t, pct in (deal_pcts or {}).items():
        if pct is not None and pct >= DEAL_THRESHOLD_PCT:
            deals.append({"ticker": t, "pct_off": round(pct, 1),
                          "text": f"{t} deal: block is {pct:.0f}% off its 30-day average"})
    deals.sort(key=lambda d: -d["pct_off"])
    return {"authority": "advisory", "next_block": out, "ranking": ranking, "deals": deals,
            "settings": settings, "modes": list(MODES), "deal_threshold_pct": DEAL_THRESHOLD_PCT}


def ma_discounts(frames: dict, window: int) -> dict[str, float | None]:
    """% below the moving average (positive = cheaper than average)."""
    out = {}
    for t, df in frames.items():
        if df is None or len(df) < window:
            out[t] = None
            continue
        c = df["Close"].astype(float)
        ma = float(c.tail(window).mean())
        out[t] = round((ma - float(c.iloc[-1])) / ma * 100, 3) if ma else None
    return out
