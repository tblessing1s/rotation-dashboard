"""Alert engine — the conditions an operator with a day job cannot watch for.

Each condition is one evaluator: a pure-ish function over (state, cached market
data) that returns zero or more candidate alerts. ``run`` evaluates everything,
dedups against the *active* set persisted in state.json (a condition fires once
when it trips, not on every scheduled run), auto-resolves conditions that have
cleared, appends fired alerts to the capped log, and hands only the NEW alerts
to the notifier. All market inputs come from the parquet cache / state, so the
engine works identically in demo mode and offline.

Rule provenance for each condition is carried on the alert record (``rule``):
HARD_CFM_RULE conditions restate a CFM discipline; PROPOSED_DEFAULT ones are
operational guards with tunable thresholds (see config.py).
"""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
import data_handler
import earnings
import indicators
import kill_switch
import logging_handler as log
import notifier
import position_types
import schwab_api

ET = ZoneInfo("America/New_York")

# type -> (severity, rule provenance)
ALERT_TYPES = {
    # The one INFORMATIONAL alert. Everything else here is a condition that became
    # true and wants an action; this is a scheduled read of the book, fired once a
    # day. LOW so it sorts under every real alert in a batched notification.
    "DAILY_OUTLOOK": ("LOW", "Operator digest — the daily read of regime, price, strike distance and DTE. Carries NO rule and demands no action."),
    "WEEKLY_SUMMARY": ("LOW", "Operator digest — Saturday-morning read of the trading week just finished (net juice captured, by ticker). Carries NO rule and demands no action."),
    "MONTHLY_SUMMARY": ("LOW", "Operator digest — 1st-of-the-month read of the calendar month that just closed (payout, juice, year-to-date). Carries NO rule and demands no action."),
    "KILL_SWITCH_SPY": ("CRITICAL", "HARD_CFM_RULE: RS3M vs SPY negative on confirmed close -> exit within 1-2 days"),
    "CIRCUIT_BREAKER": ("CRITICAL", "HARD_CFM_RULE: line-in-the-sand exit price stored at entry"),
    "DELTA_UNCOVERED": ("HIGH", "HARD_CFM_RULE: more calls sold than owned 100-share lots (or, on a legacy diagonal, a LEAP that no longer covers the short)"),
    "SHARES_UNCOVERED": ("MEDIUM", "PROPOSED_DEFAULT: owned 100-share lots carry no call (a legged roll, an entry before the first call, or a last call bought back before the exit) -> every stock move in the gap is raw P&L, not juice; re-cover or exit now"),
    "DEFEND_POSITION": ("HIGH", "HARD_CFM_RULE: underlying closed below the short strike -> defensive roll-down"),
    "SHORT_APPROACHING_ATM": ("MEDIUM", "PROPOSED_DEFAULT: short strike still OTM but within SHORT_ATM_APPROACH_PCT of spot -> assignment risk rising before DEFEND_POSITION would trip"),
    "WHIPSAW_EXIT": ("CRITICAL", "HARD_CFM_RULE: defend whipsaw (too many roll-downs / too much cumulative drag) -> exit, not another defend"),
    "ASSIGNMENT_RISK": ("HIGH", "HARD_CFM_RULE: short extrinsic below the coming dividend invites early assignment"),
    "TOKEN_EXPIRY": ("HIGH", "PROPOSED_DEFAULT: Schwab refresh token dies at ~7 days; re-auth by day 5"),
    "BUYBACK_75": ("MEDIUM", "HARD_CFM_RULE: 75% of the sale premium captured with >2 DTE -> roll early"),
    "EARNINGS_WINDOW": ("MEDIUM", "HARD_CFM_RULE: roll deep-ITM or exit before the report"),
    "EARNINGS_DATE_STALE": ("MEDIUM", "PROPOSED_DEFAULT: a held name's earnings date hasn't refreshed recently (or providers disagree) -> the guardrail may be running blind"),
    "EXPIRY_FRIDAY": ("MEDIUM", "HARD_CFM_RULE: weekly shorts are rolled, never left to expire unmanaged"),
    "PUT_GATE_FAILURE": ("HIGH", "HARD_CFM_RULE: a structural exit signal fired on a name holding an open put -> close the put, never roll it (a put roll is a debit and a Martingale structure)"),
    "PUT_EXPIRY_ACTION": ("HIGH", "HARD_CFM_RULE: a put expires today -> decide before the close; 'nobody looked' is itself the failure, so a mandatory date-specific check backs this up"),
    "PUT_ASSIGNED": ("HIGH", "HARD_CFM_RULE: a put assignment was detected -> book it so the collateral becomes shares and the covered-call machinery engages"),
    "PUT_ACTIVITY_UNRECOGNIZED": ("CRITICAL", "HARD_CFM_RULE: unrecognized broker activity on a put-holding symbol -> could be an undetected assignment leaving shares uncovered and invisible; classify by hand"),
    "PUT_COLLATERAL_BREACH": ("HIGH", "PROPOSED_DEFAULT: put collateral pushed deployed capital past the cap"),
    "DATA_STALE": ("MEDIUM", "PROPOSED_DEFAULT: cached OHLCV older than expected on a market day"),
    "LEAP_ROLL_DUE": ("HIGH", "PROPOSED_DEFAULT: LEAP DTE below the floor or extrinsic runway too short -> roll the long leg"),
    "CAPITAL_BURN": ("HIGH", "PROPOSED_DEFAULT: weekly juice not covering LEAP decay -> the flywheel is running backwards"),
    "JUICE_INADEQUATE": ("MEDIUM", "HARD_CFM_RULE: trailing weekly juice below the strategy's income target while capital is intact -> reassess/redeploy"),
    "BOOK_CORRELATION": ("MEDIUM", "PROPOSED_DEFAULT: two open underlyings too correlated / beta-adjusted book delta too concentrated -> the 1/sector diversification is thinner than it looks"),
    "DELTA_VELOCITY": ("MEDIUM", "PROPOSED_DEFAULT: LEAP delta bleeding fast while still above the 0.50 floor"),
    "SHORT_STOCK_DETECTED": ("CRITICAL", "HARD_CFM_RULE: assignment created short stock against the LEAP -> buy back the stock, never exercise the LEAP"),
    "RECONCILE_DIRTY": ("HIGH", "HARD_CFM_RULE: state.json diverged from the broker account -> freeze the position, resolve before trading it"),
    "ROLL_LEG_IMBALANCE": ("CRITICAL", "HARD_CFM_RULE: a spread roll reported a leg-imbalanced fill -> freeze the position, reconcile against the broker; never auto-correct"),
    "ORDER_FILLED_DURING_CANCEL": ("CRITICAL", "HARD_CFM_RULE: an order filled while being cancelled -> the position is unexpectedly LIVE; reconcile the fill, do not resubmit, confirm delta coverage"),
    "ORDER_PARTIAL_FILL_CANCELED": ("CRITICAL", "HARD_CFM_RULE: a partial fill remained after a cancel -> possibly unbalanced position; freeze for review and re-check delta coverage; never auto-fix"),
    "ORDER_STATE_UNKNOWN": ("CRITICAL", "HARD_CFM_RULE: an order's broker state is unknown (cancel failed, may still be working) -> hard-lock the position; no resubmit until resolved"),
    "ORDER_RESUBMIT_EXHAUSTED": ("HIGH", "PROPOSED_DEFAULT: a position hit MAX_RESUBMIT_ATTEMPTS this session -> stop resubmitting; reprice or reassess the entry manually"),
    "CROSS_BOOK_DUPLICATE": ("HIGH", "HARD_CFM_RULE: the same Schwab order or transaction is booked in more than one account's book -> a trade belongs to exactly one account; void the copy in the book it does not belong to"),
    "POSITION_DRIFT": ("HIGH", "HARD_CFM_RULE: a position's shares or short calls differ from what the trade log implies, and Schwab doesn't confirm the log's version -> review before trusting the position; the app never rebuilds it without Schwab agreeing"),
    "HISTORY_DIVERGED": ("HIGH", "HARD_CFM_RULE: the book's fills disagree with Schwab's own transactions (a booked fill Schwab never made, a Schwab fill the book is missing, or a wrong price/size) -> correct the book before trusting its ledgers"),
    "RECONCILE_STALE": ("MEDIUM", "PROPOSED_DEFAULT: reconciliation has not run successfully within the expected window -> the safety check is silent"),
    "SNAPSHOT_DATA_QUALITY": ("LOW", "PROPOSED_DEFAULT: >25% of an entry-context snapshot's tracked fields came back null (stale/unavailable) -> the entry telemetry for calibration is thin, not a trade blocker"),
    "REGIME_CHANGE": ("MEDIUM", "HARD_CFM_RULE: the published (dwell-adjusted) market regime transitioned -> re-check entry posture; raw four-light flaps are suppressed by the yellow dwell"),
    # Index accumulation (Step 8) — index mode only (index_alerts.py). Every one is
    # a notification: none places, queues or authorizes anything.
    "INDEX_ROLL_DUE": ("MEDIUM", "TRAVIS_EXTENSION: the index roll rules say a call is due -> roll it (or let it go) within the budget; the existing roll flow does the trade"),
    "INDEX_EXDIV_RISK": ("HIGH", "PROPOSED_DEFAULT: within 3 trading days of an ex-dividend date a call's time value expected on the eve is below the dividend -> early-assignment risk, roll it"),
    "INDEX_EXDIV_WATCH": ("MEDIUM", "TRAVIS_EXTENSION: within 7 trading days of an ex-dividend date an in-the-money call's time value expected on the eve is below the dividend -> plan the roll before the eve"),
    "INDEX_STRIKE_FLOOR": ("LOW", "PROPOSED_DEFAULT: the cost-basis strike floor stopped a roll-down -> rolled out in time (or paused) instead; logged for review"),
    "INDEX_ROLL_ESCALATION": ("HIGH", "TRAVIS_EXTENSION: no roll fits the budget (credit, then the reserve) -> your call; the fallback is the cheapest roll that avoids assignment"),
    "INDEX_BLOCK_COMPLETE": ("LOW", "TRAVIS_EXTENSION: a 100-share block was completed -> it can carry a call now"),
    "INDEX_ACHIEVEMENT": ("LOW", "TRAVIS_EXTENSION: a game achievement was unlocked"),
    "INDEX_SWAP_OPPORTUNITY": ("LOW", "TRAVIS_EXTENSION: an eligible swap (long-term or loss shares, a full lot, better cash flow inside the payback limit, wash-sale safe) -> selling stays a manual decision"),
    "PAYOUT_READY": ("MEDIUM", "PROPOSED_DEFAULT: the last short of the month has closed (or the calendar month ended) with net income earned -> the monthly payout can be finalized and withdrawn"),
    "EXTRINSIC_ABOVE_ENTRY": ("LOW", "PROPOSED_DEFAULT: a short's remaining extrinsic rose materially above what it was sold for (a vol/IV event) -> the leg is underwater on time value; the payout capture meter floors this at 0% and hides it"),
    "RECOMMENDATION": ("HIGH", "HARD_CFM_RULE: the engine committed to an actionable recommendation BEFORE the operator acts -> execute or dismiss with a coded reason (never ignore silently)"),
    "TRUST_COVERAGE_MISS": ("HIGH", "HARD_CFM_RULE: an operator action had NO matching open recommendation -> the engine failed to commit first; the trust evidence for that action type is void until investigated"),
    "ORDER_FIDELITY_FAIL": ("HIGH", "HARD_CFM_RULE: a live order lifecycle failed a fidelity check (illegal transition / slippage / orphan leg / unconfirmed cancel) -> the execution layer did not behave exactly as specified"),
    # Scan-pipeline transitions (nightly diff — inform, never act). The operator
    # decides; these just surface what changed overnight, deep-linked to the row.
    "SCAN_NEW_READY": ("MEDIUM", "PROPOSED_DEFAULT: a name became READY (the full L1-L4 gate now clears) that was not READY yesterday"),
    "SCAN_DEGRADED": ("MEDIUM", "PROPOSED_DEFAULT: a watched name rolled over (base TOPPING/DECLINING, inst DISTRIBUTING, or RS FADING/FALLING) -> re-check the name"),
    "SCAN_PIPELINE_ENTRANT": ("LOW", "PROPOSED_DEFAULT: a name newly reads BASING + early institutional interest -> a fresh entrant to watch build a base"),
    "SCAN_SECTOR_SLOT_OPEN": ("MEDIUM", "PROPOSED_DEFAULT: a sector position exited and a bench/ready name is waiting in that now-free sector (one-position-per-sector) -> the slot the diversification cap held is available"),
}

# The scan-transition alert types deep-link to the SCAN TAB. They used to open
# that name's row in the full-universe scorecard; the scorecard view is gone from
# the UI (the sweep, the rejection log and the gate telemetry that read it are
# not), so the link lands on the scan surface that remains — Ready to Enter —
# rather than naming a row nothing can show.
_SCAN_ACTIONS = {
    "SCAN_NEW_READY", "SCAN_DEGRADED",
    "SCAN_PIPELINE_ENTRANT", "SCAN_SECTOR_SLOT_OPEN",
}


# Alert -> deep link into the app. Roll-type alerts open the roll ticket for the
# ticker (RollModal already pre-selects the policy strike); the rest focus the
# affected position card so the operator lands on it, not the tab. The value:
# the decision engine already decided — the tap shouldn't make you rebuild it.
_ROLL_ACTIONS = {
    "BUYBACK_75": "75%-rule",
    "EXPIRY_FRIDAY": "scheduled",
    "DEFEND_POSITION": "defend",
    "ASSIGNMENT_RISK": "defend",
    "EARNINGS_WINDOW": "earnings",
    "INDEX_ROLL_DUE": "index-rules",
    "INDEX_EXDIV_RISK": "ex-dividend",
    "INDEX_EXDIV_WATCH": "ex-dividend",
    "INDEX_STRIKE_FLOOR": "strike-floor",
    "INDEX_ROLL_ESCALATION": "your-call",
}
_FOCUS_ACTIONS = {
    "KILL_SWITCH_SPY", "CIRCUIT_BREAKER", "SHORT_STOCK_DETECTED",
    "DELTA_UNCOVERED", "DELTA_VELOCITY", "LEAP_ROLL_DUE", "CAPITAL_BURN", "RECONCILE_DIRTY",
    "WHIPSAW_EXIT", "JUICE_INADEQUATE", "EARNINGS_DATE_STALE", "ROLL_LEG_IMBALANCE",
    "EXTRINSIC_ABOVE_ENTRY", "RECOMMENDATION", "TRUST_COVERAGE_MISS",
    "ORDER_FIDELITY_FAIL", "SHORT_APPROACHING_ATM",
    "SHARES_UNCOVERED",
}


def _account_param() -> str:
    """``&account=<id>`` for a deep link, once the dashboard holds more than one
    book. An alert is raised against ONE account's positions, so the tap has to
    land on that account — otherwise a push about the IRA opens whichever book
    the phone last had active and prefills a ticket on the wrong one. Omitted on
    a single-account install so links stay exactly as they were."""
    try:
        import accounts
        if len(accounts.list_accounts(include_archived=True)) <= 1:
            return ""
        from urllib.parse import quote
        return f"&account={quote(accounts.active_id())}"
    except Exception:  # noqa: BLE001 — a registry hiccup must not break alerting
        return ""


def _action_url(type_: str, ticker: str | None) -> str | None:
    if not ticker:
        return None
    from urllib.parse import quote
    t = quote(ticker)
    acct = _account_param()
    if type_ in _ROLL_ACTIONS:
        return f"/?action=roll&ticker={t}&reason={quote(_ROLL_ACTIONS[type_])}{acct}"
    if type_ in _FOCUS_ACTIONS:
        return f"/?action=focus&ticker={t}{acct}"
    if type_ in _SCAN_ACTIONS:
        # No ticker: there is no per-name universe row to focus any more, and a
        # parameter nothing consumes is just cruft in the operator's URL bar.
        return f"/?tab=Scan{acct}"
    return None


def _tab_action_url(tab: str) -> str:
    """A ticker-less deep link that opens one tab (the game screen, the Fund Deck)."""
    from urllib.parse import quote
    return f"/?tab={quote(tab)}{_account_param()}"


def _payout_action_url() -> str:
    """Payout alerts carry no ticker — they deep-link to the Payouts page so the
    tap lands on the finalize/mark-paid card, not the app root."""
    return f"/?tab=Payouts{_account_param()}"


def _alert(type_: str, ticker: str | None, message: str, action: str,
           data: dict | None = None, key: str = "") -> dict:
    severity, rule = ALERT_TYPES[type_]
    fingerprint = "|".join(x for x in (type_, ticker or "", key) if x)
    return {
        "type": type_, "severity": severity, "rule": rule,
        "ticker": ticker, "message": message, "action": action,
        "data": data or {}, "fingerprint": fingerprint,
        "action_url": _action_url(type_, ticker),
    }


def _open_positions(state: dict) -> list[dict]:
    return [p for p in state.get("positions", []) if p.get("status") != "closed"]


def _last_close(ticker: str) -> float | None:
    return indicators.last(data_handler.get_daily(ticker))


def _short_sold_per_share(sc: dict) -> float | None:
    contracts = int(sc.get("contracts") or 0)
    total = sc.get("entry_premium_total")
    if total is None or not contracts:
        return None
    return float(total) / (contracts * 100)


def _short_expiry(sc: dict, today: date) -> date | None:
    exp = sc.get("expiration")
    if exp:
        try:
            return datetime.strptime(str(exp)[:10], "%Y-%m-%d").date()
        except ValueError:
            pass
    dte = sc.get("dte")
    return today + timedelta(days=int(dte)) if dte is not None else None


# ---------------------------------------------------------------------------
# Condition evaluators — each returns a list of candidate alerts.
# ---------------------------------------------------------------------------
def check_kill_switch(state: dict) -> list[dict]:
    out = []
    for ev in kill_switch.evaluate_all(state):
        t = ev["ticker"]
        # The RS3M-vs-Sector exit-now alert was removed 2026-08-21
        # (docs/decision-2026-08-21-remove-sector-rs.md). SPY is the only
        # relative-strength exit alert now.
        if ev.get("rs3m_vs_spy") is not None and ev["rs3m_vs_spy"] < 0:
            out.append(_alert(
                "KILL_SWITCH_SPY", t,
                f"{t} RS3M vs SPY negative on close ({ev['rs3m_vs_spy']}%).",
                f"Exit {t} within 1-2 days (confirm on close).", {"kill_switch": ev}))
    return out


def check_delta_uncovered(state: dict) -> list[dict]:
    import dividends  # deferred: continuous dividend yield for delta-adjustment
    import position_manager
    out = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        price = _last_close(t)
        # A dividend payer's true call delta is lower (delta = e^(-qT)·N(d1)), and
        # the effect is larger on the long-dated LEAP than on the weekly short —
        # so q=0 systematically OVER-states long coverage relative to the short and
        # can suppress a DELTA_UNCOVERED alert that should fire. Thread the real q
        # through both legs of the coverage comparison. [R3(b)]
        q, q_src = dividends.q_with_source(t)
        # The rule itself is the shared pure core (also consumed by the
        # recommendation engine off frozen snapshot inputs) — never fork it.
        cov = position_manager.delta_coverage(p, price, q=q)
        if not cov["assessable"]:
            continue  # no priceable long leg — can't assess coverage
        if cov["floor_breach"]:
            out.append(_alert(
                "DELTA_UNCOVERED", t,
                f"{t} LEAP delta {cov['min_leg_delta']:.2f} is below the {config.LEAP_DELTA_FLOOR:.2f} floor.",
                "The LEAP no longer tracks the stock — roll it down/out or exit the position.",
                {"leap_delta": cov["min_leg_delta"], "q": round(q, 4), "q_source": q_src}, key="floor"))
        if cov["inverted"]:
            # SHARES base: "inverted" is a literal naked short — more calls written
            # than owned 100-share lots. Say that, rather than the diagonal's
            # delta-vs-delta phrasing, so the fix named is the one that applies.
            if cov.get("position_type") == position_types.SHARES:
                summary = (f"{t} has {cov['short_contracts']} call(s) sold against "
                           f"{cov['coverable_lots']} owned lot(s) — NAKED.")
                action = ("Buy back the uncovered call(s) or add shares — a call beyond "
                          "your owned lots is unlimited upside risk.")
            else:
                summary = (f"{t} short delta {cov['short_delta']:.2f} exceeds long delta "
                           f"{cov['long_delta']:.2f} (across {cov['long_contracts']} long contract(s)).")
                action = "The diagonal is net-short deltas — roll the short up/out or deepen the LEAP."
            out.append(_alert(
                "DELTA_UNCOVERED", t, summary, action,
                {"long_delta": cov["long_delta"], "short_delta": cov["short_delta"],
                 "q": round(q, 4), "q_source": q_src},
                key="inverted"))
    return out


def check_shares_uncovered(state: dict) -> list[dict]:
    """A SHARES position with full lots and no call on them — the coverage gap a
    legged roll / entry / exit leaves open. Keyed on when the gap opened, so it
    fires once per gap (not once per run) and a later gap fires again. The gap's
    stock move so far is shown, but nothing here blocks or gates anything."""
    import coverage_gaps
    import position_manager
    out = []
    for p in _open_positions(state):
        if not position_types.is_shares(p):
            continue
        cov = position_manager.delta_coverage(p, None)
        lots = int(cov.get("coverable_lots") or 0)
        shorts = int(cov.get("short_contracts") or 0)
        if lots <= shorts:
            continue
        t = p.get("ticker", "")
        gaps = coverage_gaps.for_ticker(state, t, live_price=_last_close(t))
        open_w = gaps["summary"]["open"] or {}
        since = open_w.get("start_time")
        kind = open_w.get("kind")
        n = lots - shorts
        what = {"roll": "since the call was bought back",
                "entry": "since the shares were bought",
                "expiry": "since the call expired"}.get(kind, "")
        summary = f"{t}: {n} lot(s) ({n * config.SHARES_PER_LOT} shares) have NO call on them {what}".rstrip() + "."
        if open_w.get("gap_pnl") is not None:
            summary += f" Uncovered stock move so far: {open_w['gap_pnl']:+,.0f}."
        out.append(_alert(
            "SHARES_UNCOVERED", t, summary,
            ("Sell the replacement call now (or sell the shares if you are exiting) — "
             "don't shop the next strike while uncovered. Roll as one two-leg ticket next time."),
            {"uncovered_lots": n, "since": since, "kind": kind,
             "gap_pnl": open_w.get("gap_pnl")},
            key=str(since or "unknown")))
    return out


def check_buyback_75(state: dict) -> list[dict]:
    out = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        for sc in p.get("short_calls", []):
            sold = _short_sold_per_share(sc)
            current = sc.get("current_bid")
            dte = sc.get("dte")
            if not sold or current is None or dte is None or dte <= config.BUYBACK_MIN_DTE:
                continue
            decayed = 1 - float(current) / sold
            if decayed >= config.BUYBACK_DECAY_PCT:
                out.append(_alert(
                    "BUYBACK_75", t,
                    f"{t} short {sc.get('strike')} has decayed {decayed * 100:.0f}% "
                    f"(sold {sold:.2f}, now {float(current):.2f}) with {dte} DTE.",
                    "Roll early to capture juice — buy it back and sell the next week now.",
                    {"strike": sc.get("strike"), "decayed_pct": round(decayed * 100, 1),
                     "sold": round(sold, 2), "current": float(current), "dte": dte},
                    key=f"{sc.get('strike')}:{sc.get('open_date')}"))
    return out


def check_defend_position(state: dict) -> list[dict]:
    import screening
    import strike_policy

    out = []
    regime_status = None
    for p in _open_positions(state):
        t = p.get("ticker", "")
        close = _last_close(t)
        if close is None:
            continue
        shorts = p.get("short_calls", [])
        # Close-confirmed rule: only positions whose short strike the last daily
        # close sits below are candidates. Skip (and don't spend a live quote on)
        # anything the close hasn't breached.
        if not any(sc.get("strike") is not None and close < float(sc["strike"]) for sc in shorts):
            continue
        # ...but the operator acts on the live price, so a stock that closed below
        # the strike and has since recovered above it intraday isn't breached now.
        # Require the live price below the strike too before flagging a defend.
        live = data_handler.live_price(t)
        price = live if live is not None else close
        atr_val = indicators.atr(data_handler.get_daily(t))
        for sc in shorts:
            strike = sc.get("strike")
            if strike is None or close >= float(strike) or price >= float(strike):
                continue
            sp = None
            if atr_val:
                if regime_status is None:
                    regime_status = screening.regime().get("status")
                sp = strike_policy.suggest_strike(price, atr_val, regime_status)
            suggestion = sp["strike"] if sp else None
            headline = (
                f"{t} at {live:.2f} (last close {close:.2f}), below the short strike {strike}."
                if live is not None and abs(live - close) >= 0.005
                else f"{t} closed at {close:.2f}, below the short strike {strike}.")
            out.append(_alert(
                "DEFEND_POSITION", t,
                headline,
                (f"Defensive roll-down: new strike ≈ {suggestion} "
                 f"({sp['atr_mult']:g}×ATR / {sp['itm_pct'] * 100:g}% ITM floor, "
                 f"{sp['posture']} posture)." if sp
                 else "Defensive roll-down: roll to a strike further below price."),
                {"price": round(price, 2), "last_close": round(close, 2),
                 "live_price": round(live, 2) if live is not None else None,
                 "short_strike": strike,
                 "suggested_strike": suggestion, "atr": round(atr_val, 2) if atr_val else None,
                 "atr_mult": sp["atr_mult"] if sp else None,
                 "itm_pct": sp["itm_pct"] if sp else None,
                 "posture": sp["posture"] if sp else None},
                key=str(strike)))
    return out


def check_approaching_atm(state: dict) -> list[dict]:
    """This structure sells the short BELOW spot (deep ITM by design), so the
    risk direction is the stock falling DOWN toward the strike, not rising up
    through it. Still at/above the strike (DEFEND_POSITION hasn't tripped), but
    the close has drifted within SHORT_ATM_APPROACH_PCT of it -> the ITM cushion
    is thinning before there's anything to defend. Uses the same close-confirmed
    read as DEFEND_POSITION and hands off the moment the strike is actually
    breached (that's DEFEND_POSITION's territory, never both on one short)."""
    out = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        close = _last_close(t)
        if not close:
            continue
        for sc in p.get("short_calls", []):
            strike = sc.get("strike")
            if strike is None or close < float(strike):
                continue
            distance_pct = (close - float(strike)) / close * 100.0
            if distance_pct > config.SHORT_ATM_APPROACH_PCT:
                continue
            out.append(_alert(
                "SHORT_APPROACHING_ATM", t,
                (f"{t} closed at {close:.2f}, only {distance_pct:.1f}% above the "
                 f"short strike {strike} — the ITM cushion is thinning."),
                "Still above the strike, but getting close — if it slips below, the "
                "base position stops being covered at this level. Watch it into the "
                "close; a roll may be worth getting ahead of.",
                {"last_close": round(close, 2), "strike": strike,
                 "distance_pct": round(distance_pct, 2),
                 "threshold_pct": config.SHORT_ATM_APPROACH_PCT},
                key=str(strike)))
    return out


def check_whipsaw_exit(state: dict) -> list[dict]:
    """Cumulative defend-whipsaw guard: a position taking roll-down after
    roll-down in a slow grind bleeds via drag while neither the RS kill switch
    nor the price circuit breaker trips. Fires when too many defensive rolls
    landed in the trailing window OR cumulative roll drag has passed a fraction
    of the position's capital — recommend EXIT, not another defend."""
    import position_manager
    out = []
    rolls = (state.get("roll_ledger") or {}).get("rolls", [])
    for p in _open_positions(state):
        t = p.get("ticker", "")
        ws = position_manager.whipsaw_status(p, rolls)
        if not ws["tripped"]:
            continue
        out.append(_alert(
            "WHIPSAW_EXIT", t,
            f"{t} is in a defend whipsaw — " + "; ".join(ws["reasons"]) + ".",
            "Stop defending — the roll-down spiral is bleeding the position while the "
            "kill switch and circuit breaker stay quiet. EXIT and redeploy the capital; "
            "another roll-down just locks a lower strike.",
            ws, key="whipsaw"))
    return out


def check_circuit_breaker(state: dict) -> list[dict]:
    """The circuit breaker trips on WHICHEVER comes first — a 15% drop from
    entry, 3 closes below the 50-day MA, a close below the 200-day MA, or the
    operator's line-in-the-sand. circuit_breaker.py owns the rule; this just
    turns a breached verdict into the CRITICAL alert."""
    import circuit_breaker
    out = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        verdict = circuit_breaker.evaluate(p)
        if not verdict.get("tripped"):
            continue
        price = verdict.get("price")
        at = f" at {price:.2f}" if price is not None else ""
        out.append(_alert(
            "CIRCUIT_BREAKER", t,
            f"{t}{at} — {verdict['headline']}.",
            verdict["suggested_action"],
            verdict))
    return out


def check_earnings_window(state: dict) -> list[dict]:
    out = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        try:
            earn = earnings.next_earnings(t)
        except Exception:  # noqa: BLE001 — earnings lookup must not sink the run
            continue
        if earn.get("warning"):
            out.append(_alert(
                "EARNINGS_WINDOW", t,
                f"{t} reports earnings in {earn['days_until']}d ({earn['date']}).",
                "Roll the short deep-ITM for protection or exit before the report.",
                {"earnings": earn}, key=str(earn.get("date"))))
    return out


def check_earnings_date_stale(state: dict) -> list[dict]:
    """The earnings guardrail runs on a date from a free-tier calendar that's
    often wrong or late-updated, and a wrong date fails silently. Flag a held
    name whose earnings date hasn't refreshed within EARNINGS_STALE_DAYS (nightly
    maintenance refreshes held names daily, so a stale date means the refresh path
    is broken) OR whose providers disagree — so the silence itself pages."""
    if config.demo_enabled():  # ops condition about the real calendar, not the demo store
        return []
    out = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        try:
            info = earnings.cached_earnings(t)  # non-fetching read
        except Exception:  # noqa: BLE001 — a cache read must not sink the run
            continue
        stale, conflict = info.get("stale"), info.get("conflict")
        if not stale and not conflict:
            continue
        if conflict:
            msg = (f"{t} earnings date disagrees between providers "
                   f"(Alpha Vantage {info.get('av_date')} vs Schwab {info.get('schwab_date')}).")
            action = ("Confirm the real report date before the cycle spans it — a wrong date "
                      "silently disarms the earnings guardrail. Set an override if needed.")
        else:
            msg = (f"{t} earnings date hasn't refreshed in > {config.EARNINGS_STALE_DAYS}d "
                   f"(last {info.get('fetched_at') or 'never'}).")
            action = ("Refresh it (nightly maintenance / GET /api/earnings?refresh=1) and check "
                      "the provider — a stale date can let you roll into a report unprotected.")
        out.append(_alert(
            "EARNINGS_DATE_STALE", t, msg, action,
            {"earnings": info}, key="conflict" if conflict else "stale"))
    return out


def _model_extrinsic_for_assignment(ticker: str, S: float, K: float,
                                    dte: int | None) -> tuple[float, str] | None:
    """A q-aware Black-Scholes extrinsic for a short call, for the assignment
    escalation when there is NO live quote (off-hours right before ex-div — the
    exact window a dividend-capture assignment is most likely, and the window the
    quote-based path goes silent). Volatility is EXOGENOUS (the underlying's
    hist_vol from cached bars) so the dividend yield q genuinely moves the
    extrinsic — a mark-implied vol would absorb q and cancel it. Returns
    (extrinsic_per_share, q_source) or None when unpriceable. Offline/pure. [R3(a)]"""
    import dividends  # deferred: continuous dividend yield
    if dte is None or dte <= 0:
        return None
    df = data_handler.get_daily(ticker)
    if df is None:
        return None
    hv = indicators.hist_vol(df)
    if not hv:
        return None
    sigma = hv / 100.0
    T = dte / 365.0
    q, q_src = dividends.q_with_source(ticker)
    price = indicators._bs_call_price(S, K, T, config.RISK_FREE_RATE, sigma, q)
    extrinsic = max(price - max(S - K, 0.0), 0.0)
    return round(extrinsic, 4), q_src


def check_assignment_risk(state: dict) -> list[dict]:
    """Early-assignment risk. The base trigger is an EXTRINSIC one: an ITM short
    whose remaining time value has collapsed below ASSIGNMENT_EXTRINSIC_FLOOR is
    assignable any time (the counterparty forfeits nothing by exercising), no
    ex-date required. The coming dividend is an ESCALATION: extrinsic below the
    dividend before ex-div makes early exercise rational on a specific date. At
    most one alert per short — the dividend escalation preempts the bare floor."""
    out = []
    today = datetime.now(ET).date()
    for p in _open_positions(state):
        t = p.get("ticker", "")
        price = _last_close(t)
        if price is None:
            continue
        div = p.get("dividend") or {}
        ex_date, amount = div.get("ex_date"), div.get("amount")
        ex = None
        if ex_date and amount:
            try:
                ex = datetime.strptime(str(ex_date)[:10], "%Y-%m-%d").date()
            except ValueError:
                ex = None
            if ex is not None and ex < today:
                ex = None  # already gone ex — no longer a dividend-capture trigger
        for sc in p.get("short_calls", []):
            strike, current, dte = sc.get("strike"), sc.get("current_bid"), sc.get("dte")
            if strike is None:
                continue
            itm = price > float(strike)
            expiry = _short_expiry(sc, today)
            intrinsic = max(price - float(strike), 0.0)

            # Extrinsic for the assignment decision. Prefer the LIVE quote — the
            # market already prices the coming dividend into the bid. When there is
            # NO quote (off-hours, exactly when a dividend-capture assignment is
            # most likely), fall back to a q-aware Black-Scholes extrinsic so the
            # dividend escalation doesn't go silent; q=0 there overstates the
            # extrinsic and MISSES the trigger. The base floor stays quote-only. [R3(a)]
            if current is not None:
                extrinsic = max(float(current) - intrinsic, 0.0)
                extrinsic_source, q_src = "quote", "quote"
            else:
                fb = _model_extrinsic_for_assignment(t, price, float(strike),
                                                     dte if dte is not None
                                                     else ((expiry - today).days if expiry else None))
                if fb is None:
                    continue
                extrinsic, q_src = fb
                extrinsic_source = "model"

            # Escalation: the short spans a dividend its extrinsic no longer covers.
            if (ex is not None and amount is not None and expiry is not None
                    and ex <= expiry and extrinsic < float(amount)):
                out.append(_alert(
                    "ASSIGNMENT_RISK", t,
                    (f"{t} short {strike} extrinsic {extrinsic:.2f}/sh is below the "
                     f"{float(amount):.2f} dividend going ex {ex_date}."),
                    ("Roll the short before the ex-div date (or accept assignment: the short "
                     "is covered by a LEAP, not stock, so assignment creates SHORT STOCK that "
                     "owes the dividend — usually roll)."),
                    {"strike": strike, "extrinsic": round(extrinsic, 2), "trigger": "dividend",
                     # The spec's named condition, as a first-class code on the
                     # dividend-triggered variant. It is NOT a separate alert TYPE:
                     # this is the same condition the extrinsic-vs-dividend guard has
                     # always raised, and forking the taxonomy would double-alert the
                     # operator for one event. ASSIGNMENT_RISK already carries HIGH
                     # severity and routes to the defensive roll ticket.
                     "code": "EARLY_ASSIGNMENT_RISK",
                     "dividend": float(amount), "ex_date": ex_date,
                     "extrinsic_source": extrinsic_source, "q_source": q_src},
                    key=f"{strike}:{ex_date}"))
                continue

            # Base: an ITM short with near-zero extrinsic is assignable any time.
            # Quote-only — a model extrinsic near zero for a deep-ITM leg is
            # expected and not itself an assignment signal.
            if (extrinsic_source == "quote" and itm and dte is not None and dte > 0
                    and extrinsic < config.ASSIGNMENT_EXTRINSIC_FLOOR):
                out.append(_alert(
                    "ASSIGNMENT_RISK", t,
                    (f"{t} short {strike} extrinsic {extrinsic:.2f}/sh has collapsed below "
                     f"the {config.ASSIGNMENT_EXTRINSIC_FLOOR:.2f} floor (deep ITM, {dte} DTE) "
                     f"— assignable any time, no ex-div required."),
                    ("Roll the short up/out to re-establish time value (or accept assignment "
                     "deliberately: the short is covered by a LEAP, not stock, so assignment "
                     "creates SHORT STOCK — never exercise the LEAP to cover)."),
                    {"strike": strike, "extrinsic": round(extrinsic, 2), "trigger": "extrinsic",
                     "floor": config.ASSIGNMENT_EXTRINSIC_FLOOR, "dte": dte},
                    key=f"{strike}:extrinsic"))
    return out


def check_extrinsic_above_entry(state: dict) -> list[dict]:
    """A short whose remaining extrinsic has risen materially ABOVE what it was
    sold for — a vol/IV event that leaves the leg underwater on time value. The
    payout-side capture meter clamps/floors this case to 0% captured (correct for
    income accounting — an IV spike must not book as negative income), which hides
    it from the defend view. This LOW-severity alert is the "you are underwater on
    the leg because vol spiked" event the clamp previously swallowed. Uses the
    UNFLOORED quote extrinsic (never the clamped capture figure). Deduped per short
    (fires once, auto-resolves when extrinsic falls back)."""
    out = []
    thresh = config.EXTRINSIC_ABOVE_ENTRY_ALERT_PCT / 100.0
    for p in _open_positions(state):
        t = p.get("ticker", "")
        price = _last_close(t)
        if price is None:
            continue
        for sc in p.get("short_calls", []):
            strike, current = sc.get("strike"), sc.get("current_bid")
            entry_extrinsic = sc.get("entry_extrinsic_per_share")
            if strike is None or current is None or not entry_extrinsic:
                continue
            entry_extrinsic = float(entry_extrinsic)
            if entry_extrinsic <= 0:
                continue
            intrinsic = max(price - float(strike), 0.0)
            current_extrinsic = max(float(current) - intrinsic, 0.0)
            over_pct = (current_extrinsic / entry_extrinsic - 1.0) * 100.0
            if current_extrinsic > entry_extrinsic * (1.0 + thresh):
                out.append(_alert(
                    "EXTRINSIC_ABOVE_ENTRY", t,
                    (f"{t} short {strike} extrinsic {current_extrinsic:.2f}/sh is "
                     f"{over_pct:.0f}% above the {entry_extrinsic:.2f}/sh sold at entry "
                     f"— a vol/IV event; the leg is underwater on time value."),
                    ("Informational — the capture meter floors this at 0%. Watch the "
                     "leg; if it persists, the buyback/roll math is worse than the "
                     "'% captured' number implies."),
                    {"strike": strike, "current_extrinsic": round(current_extrinsic, 2),
                     "entry_extrinsic": round(entry_extrinsic, 2),
                     "over_pct": round(over_pct, 1),
                     "threshold_pct": config.EXTRINSIC_ABOVE_ENTRY_ALERT_PCT},
                    key=f"{strike}:{sc.get('expiration') or sc.get('dte')}"))
    return out


def check_expiry_friday(state: dict) -> list[dict]:
    out = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        for sc in p.get("short_calls", []):
            dte = sc.get("dte")
            if dte is not None and dte <= config.EXPIRY_WARN_DTE:
                out.append(_alert(
                    "EXPIRY_FRIDAY", t,
                    f"{t} short {sc.get('strike')} expires in {dte} day(s) and is not rolled.",
                    "Roll to next week (or let it expire deliberately and sell the next short).",
                    {"strike": sc.get("strike"), "dte": dte},
                    key=f"{sc.get('strike')}:{sc.get('expiration') or dte}"))
    return out


def check_token_expiry(state: dict) -> list[dict]:
    if config.demo_enabled():  # ops condition about the real provider, not the demo store
        return []
    status = schwab_api.token_status()
    if not status.get("present") or status.get("daysLeft") is None:
        return []
    days_left = float(status["daysLeft"])
    age_days = schwab_api.REFRESH_TOKEN_TTL_DAYS - days_left
    if age_days < config.TOKEN_WARN_AGE_DAYS:
        return []
    return [_alert(
        "TOKEN_EXPIRY", None,
        f"Schwab refresh token is {age_days:.1f} days old — {max(days_left, 0):.1f} days left.",
        "Re-authorize now (Schwab card -> Reconnect) before market data goes dark.",
        {"token": status}, key=str(status.get("mintedAt")))]


def check_data_stale(state: dict) -> list[dict]:
    if config.demo_enabled():  # demo cache is synthetic; staleness is meaningless
        return []
    now = datetime.now(ET)
    if now.weekday() >= 5:  # weekend — an old cache is expected
        return []
    age = data_handler.cache_age_hours(config.BENCHMARK)
    if age is None or age <= config.DATA_STALE_HOURS:
        return []
    return [_alert(
        "DATA_STALE", None,
        f"Cached OHLCV for {config.BENCHMARK} is {age:.0f}h old on a market day.",
        "Check provider health (Settings → Data health) — kill-switch math is running on stale data.",
        {"symbol": config.BENCHMARK, "cache_age_hours": age},
        key=now.strftime("%Y-%m-%d"))]


def _cur_iso_week() -> str:
    now = datetime.now(ET)
    y, w, _ = now.isocalendar()
    return f"{y}-W{w:02d}"


def _completed_week_juice(state: dict, ticker: str) -> list[float]:
    """Net juice per COMPLETED week for a ticker (oldest→newest) from the derived
    theta ledger — the weekly series behind the juice-vs-burn maintenance check."""
    cur = _cur_iso_week()
    rows = [r for r in (state.get("theta_ledger") or {}).get("weeks", [])
            if r.get("ticker") == ticker and r.get("week", "") < cur]
    rows.sort(key=lambda r: r["week"])
    return [float(r.get("net_juice") or 0) for r in rows]


def check_leap_roll_due(state: dict) -> list[dict]:
    """The long leg needs rolling: DTE below the floor OR extrinsic runway worth
    less than a few weeks of juice (leap_policy.roll_policy)."""
    import leap_policy
    out = []
    for p in _open_positions(state):
        # No LEAP gate: the income hurdle is structure-agnostic (the juice comes
        # from the weekly short call either way), and gating it here left every
        # shares position — the only structure the app can now open — silently
        # exempt from the one alert that catches quiet underperformance.
        t = p.get("ticker", "")
        import dividends  # deferred: continuous dividend yield for burn/roll math
        health = leap_policy.leap_health(p, q=dividends.yield_for(p.get("ticker", "")))
        if not health.get("roll_due"):
            continue
        est = leap_policy.roll_cost_estimate(t, position=p, state=state)
        debit = est.get("net_debit")
        reserve_ok = est.get("reserve_ok")
        note = "" if reserve_ok is not False else " (⚠ breaches the 2×ATR cash reserve)"
        out.append(_alert(
            "LEAP_ROLL_DUE", t,
            (f"{t} LEAP roll due — " + "; ".join(health["roll_reasons"]) + "."),
            (f"Roll the LEAP into a fresh ~{config.LEAP_TARGET_DTE}-DTE / "
             f"~{config.LEAP_TARGET_DELTA:.2f}-delta long"
             + (f"; est. net debit ${debit:,.0f}{note}." if debit is not None else ".")),
            {"leap_dte": health.get("leap_dte"),
             "extrinsic_weeks_remaining": health.get("leap_extrinsic_weeks_remaining"),
             "reasons": health["roll_reasons"], "roll_cost": est},
            key="roll"))
    return out


def check_capital_burn(state: dict) -> list[dict]:
    """Weekly juice has not covered the LEAP's own decay for
    MAINTENANCE_NEGATIVE_WEEKS consecutive completed weeks — the diagonal is
    losing time value faster than the shorts collect it. Uses the current BS
    weekly burn as the decay proxy across those recent weeks (burn moves slowly
    week to week)."""
    import leap_policy
    out = []
    for p in _open_positions(state):
        # No LEAP gate: the income hurdle is structure-agnostic (the juice comes
        # from the weekly short call either way), and gating it here left every
        # shares position — the only structure the app can now open — silently
        # exempt from the one alert that catches quiet underperformance.
        t = p.get("ticker", "")
        import dividends  # deferred: continuous dividend yield for burn/roll math
        health = leap_policy.leap_health(p, q=dividends.yield_for(p.get("ticker", "")))
        burn = health.get("leap_weekly_burn")
        if burn is None:
            continue
        weekly = _completed_week_juice(state, t)
        n = config.MAINTENANCE_NEGATIVE_WEEKS
        if len(weekly) < n:
            continue
        recent = weekly[-n:]
        if all(j - burn < 0 for j in recent):
            shortfall = round(burn - (sum(recent) / len(recent)), 2)
            out.append(_alert(
                "CAPITAL_BURN", t,
                (f"{t} juice has not covered LEAP decay for {n} weeks "
                 f"(avg ${sum(recent) / len(recent):,.0f}/wk vs ${burn:,.0f}/wk burn)."),
                "The flywheel is running backwards — roll the LEAP deeper/longer "
                "or reassess the position; check juice adequacy.",
                {"trailing_avg_weekly_juice": health.get("trailing_avg_weekly_juice"),
                 "leap_weekly_burn": burn, "shortfall_per_week": shortfall,
                 "weeks": n, "recent_weekly_juice": recent},
                key="burn"))
    return out


def check_juice_inadequate(state: dict) -> list[dict]:
    """Ongoing juice-vs-target check. Juice adequacy is gated once at entry, but
    if IV collapses mid-cycle a position can keep rolling while its realized
    weekly juice falls below the strategy's income target. This owns the wide band
    between "still covers LEAP theta" (self-funding — capital_burn owns the
    below-theta extreme) and "no longer clears the income target": the position
    quietly underperforms while its capital is still intact to redeploy. Warms up
    once there are enough completed weeks of trailing juice."""
    import leap_policy
    out = []
    for p in _open_positions(state):
        # No LEAP gate: the income hurdle is structure-agnostic (the juice comes
        # from the weekly short call either way), and gating it here left every
        # shares position — the only structure the app can now open — silently
        # exempt from the one alert that catches quiet underperformance.
        t = p.get("ticker", "")
        import dividends  # deferred: continuous dividend yield for burn/roll math
        health = leap_policy.leap_health(p, q=dividends.yield_for(p.get("ticker", "")))
        if health.get("juice_adequate") is not False:  # None (warming up) / True -> skip
            continue
        if health.get("maintenance_status") == "burning":  # capital_burn owns this regime
            continue
        yld, tgt = health.get("weekly_juice_yield_pct"), health.get("juice_target_pct")
        if yld is None or tgt is None:
            continue
        # Name the capital the yield is measured against — "% of LEAP capital" on
        # a shares position would be a wrong number with a wrong label.
        capital = ("share capital" if health.get("juice_capital_basis") == "spot_x_shares"
                   else "LEAP capital")
        # A SHARES position only reaches here (juice_adequate False) by missing
        # BOTH the strategy's income ambition and the lower inflation floor
        # (leap_policy.leap_health), so say so — this is a stronger signal than
        # "below the strategy's target" alone once that floor is set.
        inflation_floor = health.get("inflation_juice_floor_pct")
        bar_note = (f"below both the {tgt:g}% income target and the "
                    f"{inflation_floor:g}% inflation-beating floor" if inflation_floor is not None
                    else f"below the {tgt:g}% income target")
        out.append(_alert(
            "JUICE_INADEQUATE", t,
            (f"{t} trailing weekly juice is {yld:g}% of {capital}, {bar_note} "
             f"(last {config.JUICE_TRAILING_WEEKS} completed weeks)."),
            ("This position still funds its own decay but no longer clears the strategy's "
             "income target — roll to a better strike/week, or redeploy the capital into a "
             "candidate that pays before it erodes."),
            {"weekly_juice_yield_pct": yld, "juice_target_pct": tgt,
             "inflation_juice_floor_pct": inflation_floor,
             "juice_capital": health.get("juice_capital"),
             "juice_capital_basis": health.get("juice_capital_basis"),
             "trailing_avg_weekly_juice": health.get("trailing_avg_weekly_juice"),
             "trailing_weeks": config.JUICE_TRAILING_WEEKS,
             "maintenance_status": health.get("maintenance_status")},
            key="income"))
    return out


def check_delta_velocity(state: dict) -> list[dict]:
    """LEAP delta has dropped more than DELTA_VELOCITY_DROP over the last
    DELTA_VELOCITY_WINDOW sessions while still ABOVE the 0.50 floor (below the
    floor, DELTA_UNCOVERED owns it — don't double-fire). A warning tier, not a
    directive: points at the kill-switch / circuit-breaker panels."""
    import leap_policy
    out = []
    for p in _open_positions(state):
        # No LEAP gate: the income hurdle is structure-agnostic (the juice comes
        # from the weekly short call either way), and gating it here left every
        # shares position — the only structure the app can now open — silently
        # exempt from the one alert that catches quiet underperformance.
        t = p.get("ticker", "")
        import dividends  # deferred: continuous dividend yield for burn/roll math
        health = leap_policy.leap_health(p, q=dividends.yield_for(p.get("ticker", "")))
        vel = health.get("delta_velocity") or {}
        drop, end = vel.get("drop"), vel.get("end")
        leap_delta = health.get("leap_delta")
        if drop is None or end is None or leap_delta is None:
            continue
        if leap_delta <= config.LEAP_DELTA_FLOOR:  # floor alert owns this regime
            continue
        if drop > config.DELTA_VELOCITY_DROP:
            to_floor = round(leap_delta - config.LEAP_DELTA_FLOOR, 4)
            out.append(_alert(
                "DELTA_VELOCITY", t,
                (f"{t} LEAP delta fell {drop:.2f} over {vel['window']} sessions "
                 f"({vel['start']:.2f}→{vel['end']:.2f}), {to_floor:.2f} above the "
                 f"{config.LEAP_DELTA_FLOOR:.2f} floor."),
                "Delta is bleeding fast — review the kill-switch and circuit-breaker "
                "panels; a LEAP roll-down may be needed before the floor is hit.",
                {"start_delta": vel["start"], "end_delta": vel["end"],
                 "window": vel["window"], "drop": drop,
                 "distance_to_floor": to_floor},
                key="velocity"))
    return out


def _open_recon_diffs(state: dict) -> list[dict]:
    """Still-open diffs from the last reconciliation report (unresolved, unacked,
    non-benign). Empty when the last run failed or the report is clean."""
    import reconcile
    report = (state.get("reconciliation") or {}).get("last") or {}
    if not report.get("broker_ok"):
        return []
    return [d for d in report.get("diffs", []) if reconcile._diff_open(d)]


def check_short_stock_detected(state: dict) -> list[dict]:
    """Assignment happened: the broker holds SHORT STOCK against an open LEAP.
    Highest severity, its OWN fingerprint so it escalates even when
    RECONCILE_DIRTY has already fired for the same ticker."""
    import reconcile
    out = []
    for d in _open_recon_diffs(state):
        if d["classification"] != reconcile.SHORT_STOCK_DETECTED:
            continue
        t = d["ticker"]
        out.append(_alert(
            "SHORT_STOCK_DETECTED", t,
            (f"{t}: {d['broker_qty']} short shares detected against an open LEAP — "
             f"assignment likely occurred."),
            ("Assignment likely occurred. Do NOT exercise the LEAP to cover — buy back "
             "the short stock or close the position. Exercising forfeits all remaining "
             "LEAP extrinsic."),
            {"diff": d}, key=d["id"]))
    return out


def check_reconcile_dirty(state: dict) -> list[dict]:
    """state.json diverged from the broker on at least one non-benign diff. One
    alert per frozen ticker; the payload carries the per-diff one-liners."""
    import reconcile
    by_ticker: dict[str, list[dict]] = {}
    for d in _open_recon_diffs(state):
        by_ticker.setdefault(d["ticker"], []).append(d)
    out = []
    for t, diffs in by_ticker.items():
        # Non-short-stock diffs still fire RECONCILE_DIRTY; the short-stock ones
        # ALSO get SHORT_STOCK_DETECTED. Keep the count honest — include all.
        lines = [d["summary"] for d in diffs]
        classes = sorted({d["classification"] for d in diffs})
        out.append(_alert(
            "RECONCILE_DIRTY", t,
            f"{t}: reconciliation found {len(diffs)} unresolved diff(s) — " + "; ".join(lines),
            "Position frozen for review — resolve each diff (book expiry / record an "
            "adjustment / acknowledge) before trading it again.",
            {"diffs": diffs, "classifications": classes},
            key="|".join(d["id"] for d in diffs)))
    return out


def check_cross_book_duplicate(state: dict) -> list[dict]:
    """The daily cross-book check (cross_book.py) found broker ids this book
    shares with another book. One alert per duplicated broker id."""
    import cross_book
    out = []
    for d in cross_book.open_duplicates(state):
        labels = d.get("labels") or {}
        where = "; ".join(f"{labels.get(a, a)}: {', '.join(e)}" for a, e in d["books"].items())
        out.append(_alert(
            "CROSS_BOOK_DUPLICATE", None,
            f"Schwab {d['kind']} {d['broker_id']} is booked in {len(d['books'])} books — {where}.",
            "A broker trade belongs to exactly one account: void the copy in the book it doesn't "
            "belong to (History → raw log), and check each book's Schwab account number.",
            {"duplicate": d}, key=d["id"]))
    return out


def check_position_drift(state: dict) -> list[dict]:
    """position_heal HELD a drifted position part (the log's version isn't
    confirmed by Schwab's last holdings) — one alert per ticker."""
    import position_heal
    by_ticker: dict[str, list[dict]] = {}
    for d in position_heal.held(state):
        by_ticker.setdefault(d["ticker"], []).append(d)
    out = []
    for t, ds in sorted(by_ticker.items()):
        parts = "; ".join(
            f"{d['part'].replace('_', ' ')}: position {d['mirror']}, trade log {d['log']}, "
            f"Schwab {d['broker'] if d['broker'] is not None else 'unknown'}" for d in ds)
        out.append(_alert(
            "POSITION_DRIFT", t, f"{t}: position differs from the trade log — {parts}",
            "History → raw log: fix the trade log (void / adopt / correct) until it matches "
            "Schwab, or use Rebuild from log if the log is right. Run Reconcile now afterwards.",
            {"drift": ds}, key="|".join(f"{d['part']}:{d['mirror']}:{d['log']}" for d in ds)))
    return out


def check_history_diverged(state: dict) -> list[dict]:
    """The daily trade-history audit (history_audit.py) found unexplained
    differences between this book's fills and Schwab's transactions. One alert
    per ticker; acknowledged findings don't count."""
    import history_audit
    by_ticker: dict[str, list[dict]] = {}
    for f in history_audit.open_findings(state):
        by_ticker.setdefault(f.get("ticker") or "", []).append(f)
    out = []
    for t, fs in sorted(by_ticker.items()):
        kinds = sorted({f["kind"] for f in fs})
        out.append(_alert(
            "HISTORY_DIVERGED", t or None,
            f"{t or 'Book'}: {len(fs)} fill(s) disagree with Schwab — " + "; ".join(
                f["summary"] for f in fs[:3]) + ("…" if len(fs) > 3 else ""),
            "Open Settings → Trade history vs Schwab: void a fill Schwab never made, adopt a "
            "missing one, or correct the price — or acknowledge it with a reason.",
            {"findings": fs, "kinds": kinds},
            key="|".join(sorted(f["id"] for f in fs))))
    return out


def check_book_correlation(state: dict) -> list[dict]:
    """Two positions can satisfy the 1-per-sector cap while being ~0.9 correlated
    (e.g. a mega-cap in XLK and one in XLC) — the book is really one bet. Warn on
    high trailing correlation between open underlyings, or when the beta-adjusted
    book delta says the 'spread' is one directional bet. Book-level (no ticker)."""
    import portfolio_risk
    conc = portfolio_risk.concentration(state)
    if not conc.get("warn"):
        return []
    out = []
    for hp in conc.get("high_correlation_pairs", []):
        out.append(_alert(
            "BOOK_CORRELATION", None,
            (f"{hp['a']} and {hp['b']} are {hp['correlation']:.2f} correlated — the book's "
             f"1-per-sector diversification is thinner than it looks."),
            "Two open underlyings move together, so a single shock hits both — trim or "
            "avoid adding more correlated exposure.",
            {"pair": hp, "correlation_threshold": conc.get("correlation_threshold")},
            key=f"corr:{hp['a']}:{hp['b']}"))
    lev, bar = conc.get("beta_adj_leverage"), conc.get("beta_adj_leverage_threshold")
    if lev is not None and bar is not None and lev >= bar:
        out.append(_alert(
            "BOOK_CORRELATION", None,
            (f"Beta-adjusted book delta is {lev:g}× deployed capital — the book is "
             f"effectively one directional (index-beta) bet."),
            "Beta-adjusted delta concentration is high: the positions aren't diversifying — "
            "reassess sizing / net directional exposure.",
            {"net_beta_adj_delta_dollars": conc.get("net_beta_adj_delta_dollars"),
             "beta_adj_leverage": lev, "threshold": bar}, key="leverage"))
    return out


def check_roll_leg_imbalance(state: dict) -> list[dict]:
    """A spread roll reported a leg-imbalanced fill (one leg filled, the other
    did not). The executor froze the position and stamped the incident onto the
    position's ``review``; surface it as a CRITICAL alert so the operator
    reconciles against the broker before trading it. Never auto-corrected."""
    out = []
    for p in _open_positions(state):
        review = p.get("review") or {}
        if "ROLL_LEG_IMBALANCE" not in (review.get("classifications") or []):
            continue
        info = review.get("leg_imbalance") or {}
        t = (p.get("ticker") or "").upper()
        out.append(_alert(
            "ROLL_LEG_IMBALANCE", t,
            f"{t}: {review.get('summary') or 'roll leg-imbalanced fill — position frozen.'}",
            "Reconcile the position against the broker and resolve the freeze — the "
            "roll filled one leg without the other; do not trade it until squared.",
            {"leg_imbalance": info},
            key=str(info.get("order_id") or "")))
    return out


def check_reconcile_stale(state: dict) -> list[dict]:
    """Reconciliation hasn't run successfully within RECONCILE_STALE_HOURS while
    Schwab is connected and positions are open. Silence is itself a failure
    signal (the positions call failing, the scheduler wedged, etc.)."""
    if config.demo_enabled():  # ops condition about the real provider / scheduler
        return []
    if not schwab_api.configured():
        return []
    open_pos = _open_positions(state)
    if not open_pos:
        return []
    recon = state.get("reconciliation") or {}
    last_success = recon.get("last_success")
    age_h = None
    if last_success:
        try:
            ts = datetime.strptime(str(last_success)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            age_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600.0
        except ValueError:
            age_h = None
    if last_success and age_h is not None and age_h <= config.RECONCILE_STALE_HOURS:
        return []
    detail = (f"last successful run {age_h:.0f}h ago" if age_h is not None
              else "no successful run recorded")
    return [_alert(
        "RECONCILE_STALE", None,
        f"Position reconciliation is stale — {detail} (threshold {config.RECONCILE_STALE_HOURS}h).",
        "Check the Schwab connection and the scheduler — the state-vs-broker safety "
        "check is not running. Trigger it from Settings → Data health (Reconcile now).",
        {"last_success": last_success, "age_hours": round(age_h, 1) if age_h is not None else None},
        key="stale")]


_REGIME_MSG = {
    "green": "entries re-enabled — the tape is confirmed green.",
    "yellow": "caution — chop/transition; verdicts are a ranking, not entry signals.",
    "red": "new entries are BLOCKED — manage open positions only.",
}


def check_regime_change(state: dict) -> list[dict]:
    """Fire once when the PUBLISHED (dwell-adjusted) market regime transitions vs
    the last persisted trading day. Reads only the published regime, so raw
    four-light flaps that the yellow dwell suppresses never fire. Keyed on the
    transition so each distinct change dedups to a single alert and a later
    identical transition can fire again once the prior one has resolved."""
    try:
        import regime_history
        import screening
    except Exception:  # noqa: BLE001 — regime modules unavailable -> nothing to check
        return []
    reg = screening.regime() or {}
    cur = reg.get("published_regime")
    if cur is None:
        return []
    today = datetime.now(ET).date().isoformat()
    prev_rec = regime_history.latest(before=today)
    if not prev_rec:  # cold start — no prior day to transition from
        return []
    prev = prev_rec.get("published_regime")
    if not prev or prev == cur:
        return []
    tail = _REGIME_MSG.get(cur, "")
    return [_alert(
        "REGIME_CHANGE", None,
        f"Market regime {prev.upper()} → {cur.upper()}: {tail}",
        "Re-check entry posture on the Overview tab.",
        {"from": prev, "to": cur, "raw_condition": reg.get("raw_condition"),
         "lights": {k: (v or {}).get("signal") for k, v in (reg.get("lights") or {}).items()},
         "secondary": {"breadth_diverging": (reg.get("secondary") or {}).get("breadth", {}).get("diverging"),
                       "vix_elevated": (reg.get("secondary") or {}).get("vix", {}).get("elevated")}},
        key=f"{prev}->{cur}")]


def check_payout_ready(state: dict) -> list[dict]:
    """A month's payout can be finalized — its last short of the month has closed
    (no open short still expires in it) or the calendar month has ended — and it
    hasn't been finalized yet. Fires once per month (keyed on the month) and
    auto-resolves the moment it's finalized. Scoped to the current + previous
    month so it reminds without spamming the whole back-history."""
    import payouts
    pending = payouts.pending_finalization(state)
    if not pending:
        return []
    trigger = ("its last short of the month has closed"
               if pending["reason"] == "last_short_closed"
               else "the month has closed")
    burn = pending.get("leap_burn") or 0
    repaid = pending.get("intrinsic_repaid") or 0
    parts = []
    if burn:
        parts.append(f"${burn:,.2f} LEAP burn")
    if repaid:
        parts.append(f"${repaid:,.2f} intrinsic repaid")
    breakdown = (f" (${pending['net_juice']:,.2f} juice − " + " − ".join(parts) + ")"
                 if parts else "")
    a = _alert(
        "PAYOUT_READY", None,
        (f"{pending['label']} payout ready: ${pending['net_payout']:,.2f} leftover"
         f"{breakdown} — {trigger}. Finalize it and withdraw."),
        "Open Payouts to finalize this month and mark it paid.",
        {"month": pending["month"], "net_juice": pending["net_juice"],
         "leap_burn": burn, "intrinsic_repaid": repaid,
         "net_payout": pending["net_payout"], "reason": pending["reason"]},
        key=pending["month"])
    a["action_url"] = _payout_action_url()
    return [a]


def check_trust_coverage_miss(state: dict) -> list[dict]:
    """A manual action with no matching open recommendation — the loudest trust
    failure (the engine did not commit before the operator acted). Reads the
    DERIVED recommendation_resolutions; windowed so ancient misses stop paging
    while remaining on the scoreboard forever."""
    out = []
    cutoff = (datetime.now(ET) - timedelta(days=config.TRUST_ALERT_WINDOW_DAYS)).date().isoformat()
    for res in state.get("recommendation_resolutions", []) or []:
        if res.get("status") != "COVERAGE_MISS":
            continue
        if str(res.get("at") or "")[:10] < cutoff:
            continue
        if res.get("acknowledged"):
            continue  # classified by the operator — stays on the board, stops paging
        t = res.get("ticker")
        execs = ",".join(str(x) for x in res.get("execution_ids") or [])
        out.append(_alert(
            "TRUST_COVERAGE_MISS", t,
            f"{t} {res.get('action_type')} executed with NO matching recommendation "
            f"(execution {execs}).",
            "Investigate on the Trust Scoreboard: the engine must commit before the "
            "operator acts, or the automation evidence is void.",
            {"resolution": res}, key=execs))
    return out


def check_order_fidelity_fail(state: dict, now: datetime | None = None) -> list[dict]:
    """A graded order lifecycle failed a fidelity check. Reads the DERIVED
    order_fidelity ledger; each failing ticket pages once (keyed by order id).

    ``now`` is injectable (defaults to the ET wall clock) so a test can pin the
    same instant it graded the fidelity records against — otherwise a fixed-date
    fixture ages out of the TRUST_ALERT_WINDOW_DAYS window as real time advances.
    The alert registry calls this with ``state`` only, so the default is unchanged."""
    out = []
    now = now or datetime.now(ET)
    cutoff = (now - timedelta(days=config.TRUST_ALERT_WINDOW_DAYS)).date().isoformat()
    for rec in (state.get("order_fidelity") or {}).values():
        if rec.get("pass") is not False:
            continue
        if str(rec.get("graded_at") or "")[:10] < cutoff:
            continue
        failed = [f"{name}: {chk.get('defect')}"
                  for name, chk in (rec.get("checks") or {}).items()
                  if chk.get("status") == "FAIL"]
        out.append(_alert(
            "ORDER_FIDELITY_FAIL", rec.get("ticker"),
            f"Order {rec.get('order_id')} ({rec.get('intent')}) failed fidelity: "
            f"{'; '.join(failed) or 'unknown defect'}.",
            "Review the order on the Trust Scoreboard; reconcile against the broker "
            "before trading this position again.",
            {"fidelity": {k: rec.get(k) for k in ("order_id", "intent", "state", "paper")},
             "failed_checks": failed},
            key=str(rec.get("order_id"))))
    return out




# ---------------------------------------------------------------------------
# Cash-secured put monitoring (CSP Stage 2 §2.2)
# ---------------------------------------------------------------------------
def check_put_regate(state: dict) -> list[dict]:
    """A STRUCTURAL break on a name holding an open put -> close the put.

    The daily re-gate. ``position_manager.put_regate`` owns the decision and reads
    the four structural signals from the modules that own THEM (circuit_breaker,
    kill_switch); this turns a close recommendation into the alert.

    A close below MA21 cannot reach this, and neither can the 8/21 cross — see
    ``scan_verdict.PUT_CLOSE_TRIGGERS``. The alert fires on a broken thesis, not on
    a name trading where the put wanted it to trade."""
    import position_manager
    out = []
    for p in _open_positions(state):
        if not (p.get("short_puts") or []):
            continue
        t = p.get("ticker", "")
        try:
            advice = position_manager.put_regate(p)
        except Exception:  # noqa: BLE001 — a re-gate miss never kills the pass
            continue
        if advice.get("action") != "close":
            continue
        why = ", ".join(advice.get("blocked_by") or [])
        out.append(_alert(
            "PUT_GATE_FAILURE", t,
            f"{t} — the entry rules would refuse this name today ({why}).",
            (f"CLOSE the {t} put. Do NOT accept assignment, and do NOT roll it — "
             f"a put roll is a debit and a Martingale structure; close instead."),
            advice, key=f"regate:{why}"))
    return out


def check_put_expiry_day(state: dict) -> list[dict]:
    """A put expiring TODAY needs a decision before the close.

    Unlike every other condition here this one is also driven by a MANDATORY
    date-specific check in the scheduler (``alert_scheduler._maybe_expiry_check``),
    because "nobody looked" is itself the failure on expiry day."""
    import position_manager
    import strategy_mode
    today = date.today().isoformat()
    index = strategy_mode.is_index(state)
    out = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        for leg in p.get("short_puts") or []:
            if str(leg.get("expiration") or "")[:10] != today:
                continue
            if index:
                # Index mode's put flywheel: assignment IS the goal (the block), and
                # re-entry after a worthless expiry is the operator's (decision
                # 2026-12-02) — so the expiry-day page says exactly that.
                out.append(_alert(
                    "PUT_EXPIRY_ACTION", t,
                    f"{t} {leg.get('strike')}P expires TODAY.",
                    f"If it finishes in the money you're assigned 100 shares — a new block, and the "
                    f"calls take over. If it expires worthless, log it and sell next week's put on the "
                    f"Farm (entering is manual).",
                    {"strike": leg.get("strike"), "expiration": leg.get("expiration"),
                     "contracts": leg.get("contracts"), "flywheel": True},
                    key=f"expiry:{today}:{leg.get('strike')}"))
                continue
            try:
                advice = position_manager.put_regate(p)
            except Exception:  # noqa: BLE001
                advice = {"action": "unknown"}
            close_it = advice.get("action") == "close"
            action = (f"CLOSE the {t} put before the bell — the entry rules would "
                      f"refuse this name today." if close_it else
                      f"Let the {t} put assign if it finishes ITM — the name still "
                      f"passes the entry rules, so assignment is a good entry.")
            out.append(_alert(
                "PUT_EXPIRY_ACTION", t,
                f"{t} {leg.get('strike')}P expires TODAY — decision required before the close.",
                action,
                {"strike": leg.get("strike"), "expiration": leg.get("expiration"),
                 "contracts": leg.get("contracts"), "regate": advice},
                key=f"expiry:{today}:{leg.get('strike')}"))
    return out


def check_put_assignment_detected(state: dict) -> list[dict]:
    """An assignment (or an UNRECOGNIZED transaction) on a put-holding symbol.

    The unrecognized case is the one that matters. If an assignment is not
    detected, the application believes it holds cash and collateral while the
    account holds 100 shares and no put — the covered-call machinery never engages
    and the shares sit uncovered with nothing on screen saying so."""
    report = (state.get("ingestion") or {}).get("last") or {}
    out = []
    for prop in report.get("assignment_proposals") or []:
        t = prop.get("ticker", "")
        out.append(_alert(
            "PUT_ASSIGNED", t,
            f"{t} — a put assignment was detected at the broker.",
            (f"Book it: the collateral becomes {prop.get('shares') or 100} shares at "
             f"the strike, and the covered-call machinery takes over from there."),
            prop, key=f"assign:{prop.get('transaction_id')}"))
    for row in report.get("unrecognized_put_activity") or []:
        t = row.get("ticker", "")
        out.append(_alert(
            "PUT_ACTIVITY_UNRECOGNIZED", t,
            f"{t} — unrecognized '{row.get('type')}' broker activity on a symbol holding an open put.",
            ("Classify it by hand. It may be an assignment the recognizer did not "
             "know the type string for; do NOT assume it is benign."),
            row, key=f"unrecognized:{row.get('transaction_id')}"))
    return out


def check_put_collateral_breach(state: dict) -> list[dict]:
    """Open put collateral has pushed deployed capital past the cap."""
    import position_manager
    deployed = position_manager.deployed_capital(state)
    if deployed <= config.MAX_DEPLOYED_CAPITAL:
        return []
    collateral = (state.get("put_ledger") or {}).get("open_collateral") or 0
    if not collateral:
        return []
    return [_alert(
        "PUT_COLLATERAL_BREACH", None,
        (f"Deployed capital {deployed:,.0f} is over the {config.MAX_DEPLOYED_CAPITAL:,.0f} "
         f"cap, with {collateral:,.0f} of it put collateral."),
        "Do not open another position. Reduce collateral or wait for a put to resolve.",
        {"deployed": deployed, "cap": config.MAX_DEPLOYED_CAPITAL,
         "put_collateral": collateral})]


def _leg_outlook(ticker: str, leg: dict, spot: float | None, kind: str,
                 today) -> str:
    """One short leg as a phone-readable line: strike, which side of it we are,
    and how long is left.

    The sign convention is the same for both sides but means opposite things, so
    the wording differs rather than the arithmetic. A covered call is sold ITM ON
    PURPOSE — spot ABOVE the strike is the design, and spot falling THROUGH it is
    the defend trigger. A cash-secured put is the mirror: spot BELOW the strike is
    assignment territory.
    """
    strike = leg.get("strike")
    exp = str(leg.get("expiration") or "")[:10]
    dte = leg.get("dte")
    if dte is None and exp:
        try:
            dte = (datetime.strptime(exp, "%Y-%m-%d").date() - today).days
        except (TypeError, ValueError):
            dte = None

    if strike is None or spot is None:
        gap = "distance unknown"
    else:
        diff = float(spot) - float(strike)
        pct = abs(diff) / float(spot) * 100 if spot else None
        pct_txt = f"{pct:.1f}%" if pct is not None else "?"
        if kind == "call":
            gap = (f"{pct_txt} ITM cushion" if diff > 0
                   else f"{pct_txt} BELOW strike — defend zone" if diff < 0
                   else "AT the strike")
        else:
            gap = (f"{pct_txt} clear of assignment" if diff > 0
                   else f"{pct_txt} through the strike — assignment likely" if diff < 0
                   else "AT the strike")

    dte_txt = "expires TODAY" if dte == 0 else (f"{dte}d left" if dte is not None else "DTE unknown")
    label = "call" if kind == "call" else "put"
    return f"{label} {strike} · {gap} · {dte_txt}"


def check_daily_outlook(state: dict) -> list[dict]:
    """The once-a-day read of the book: regime, spot, distance to strike, DTE.

    NOT a condition — a scheduled digest. It rides the existing dedup rather than
    growing a second delivery path: the fingerprint carries TODAY'S DATE, so the
    alert is new once per day (fires, and pushes, at the first slot of the day),
    stays active all day refreshing its numbers, and resolves when the date rolls.
    No new scheduler, no new channel, no new notifier.

    It carries severity LOW and no rule, because it demands nothing. Every other
    evaluator here fires because something needs doing; this one fires because the
    operator asked to be told where things stand.
    """
    import screening
    today = date.today()
    try:
        reg = screening.regime()
    except Exception:  # noqa: BLE001 — a digest must never break the alert run
        reg = {}
    color = (reg.get("published_regime") or reg.get("status") or "unknown").upper()
    lights = reg.get("lights") or {}
    greens = sum(1 for v in lights.values()
                 if isinstance(v, dict) and v.get("signal") == "green")
    head = f"Regime {color}" + (f" ({greens}/4 lights)" if lights else "")

    lines = []
    for p in _open_positions(state):
        t = p.get("ticker", "")
        spot = _last_close(t)
        legs = [(leg, "call") for leg in (p.get("short_calls") or [])]
        legs += [(leg, "put") for leg in (p.get("short_puts") or [])]
        spot_txt = f"${spot:.2f}" if spot is not None else "price unavailable"
        if not legs:
            lines.append(f"{t} {spot_txt} · no open short")
            continue
        for leg, kind in legs:
            lines.append(f"{t} {spot_txt} · " + _leg_outlook(t, leg, spot, kind, today))

    body = head + (" — " + " | ".join(lines) if lines else " — no open positions.")
    return [_alert(
        "DAILY_OUTLOOK", None, body,
        "Nothing required — this is the daily read, not a trigger.",
        {"regime": color, "lights_green": greens, "positions": len(lines),
         "date": today.isoformat()},
        # THE DATE IS THE KEY. Without it the digest fires once, ever, and then
        # only refreshes last_seen — the dedup would silently turn a daily report
        # into a one-off.
        key=today.isoformat())]


def check_weekly_summary(state: dict) -> list[dict]:
    """Saturday-morning read of the trading week that just finished: net juice
    captured, broken out by ticker.

    Same shape as check_daily_outlook: an informational digest riding the
    existing dedup rather than a second delivery path. It self-gates on the
    weekday (Saturday only) because alert_scheduler's Mon-Fri due_slots never
    calls alerts.run() on a weekend — the scheduler adds its own Saturday
    trigger (alert_scheduler._maybe_weekly_monthly_summary), but this gate is
    what keeps the digest from firing on the wrong day if alerts.run() is ever
    invoked some other way (POST /api/alerts/run, a manual/test call). The
    fingerprint carries the ISO week, so it fires once per week and resolves
    when the week rolls.
    """
    now = datetime.now(ET)
    if now.weekday() != 5:  # Saturday only
        return []
    y, w, _ = now.isocalendar()
    week_key = f"{y}-W{w:02d}"
    ledger = state.get("theta_ledger") or {}
    week_juice = round(float((ledger.get("totals") or {}).get("this_week") or 0), 2)
    rows = sorted(
        (r for r in (ledger.get("weeks") or []) if r.get("week") == week_key),
        key=lambda r: r.get("net_juice", 0), reverse=True)
    lines = [f"{r['ticker']} ${r.get('net_juice', 0):,.2f}" for r in rows]
    body = (f"Week {week_key}: ${week_juice:,.2f} net juice captured"
            + (" — " + ", ".join(lines) if lines else " — no closes this week."))
    return [_alert(
        "WEEKLY_SUMMARY", None, body,
        "Nothing required — this is the weekly read, not a trigger.",
        {"week": week_key, "net_juice": week_juice, "closes": len(rows)},
        key=week_key)]


def check_monthly_summary(state: dict) -> list[dict]:
    """1st-of-the-month read of the calendar month that just closed: payout,
    juice, and year-to-date total.

    Same digest pattern as check_daily_outlook/check_weekly_summary. Reuses
    payouts.view() rather than re-deriving so this number can never disagree
    with the Payouts tab. Reports ``previous`` — the month that just ended,
    not the in-progress ``current`` one — since this fires on the 1st, when
    `previous` has finished settling (its last short closed, or the month
    simply ran out) but may not be finalized/paid yet. Fingerprint carries the
    month, so it fires once and resolves when the month rolls.

    The juice/burn/intrinsic-repaid breakdown mirrors check_payout_ready's:
    LEAP burn (and intrinsic repayment) only appear in the message when
    nonzero. The shares-primary strategy holds no LEAP, so a current book
    reads $0 burn and the parenthetical simply doesn't mention it — it isn't
    a stat this strategy needs, not a zero worth stating.
    """
    now = datetime.now(ET)
    if now.day != 1:
        return []
    import payouts
    view = payouts.view(state)
    prev = view.get("previous") or {}
    month = prev.get("month")
    if not month:
        return []
    payout = prev.get("payout_amount") or 0
    juice = prev.get("net_juice") or 0
    burn = prev.get("leap_burn") or 0
    repaid = prev.get("intrinsic_repaid") or 0
    ytd = (view.get("totals") or {}).get("ytd") or 0
    parts = []
    if burn:
        parts.append(f"${burn:,.2f} LEAP burn")
    if repaid:
        parts.append(f"${repaid:,.2f} intrinsic repaid")
    breakdown = (f" (${juice:,.2f} juice − " + " − ".join(parts) + ")"
                 if parts else "")
    body = (f"{prev.get('label') or month}: ${payout:,.2f} payout{breakdown} · "
            f"status {prev.get('status')} · ${ytd:,.2f} YTD")
    a = _alert(
        "MONTHLY_SUMMARY", None, body,
        "Nothing required — this is the monthly read, not a trigger.",
        {"month": month, "payout_amount": payout, "net_juice": juice,
         "leap_burn": burn, "intrinsic_repaid": repaid,
         "status": prev.get("status"), "ytd": ytd},
        key=month)
    a["action_url"] = _payout_action_url()
    return [a]


def check_index_game(state: dict) -> list[dict]:
    """Index-accumulation alerts (Step 8) — index mode only, so legacy books see
    nothing new. The evaluation lives in index_alerts (which reads the advisory
    modules); here it only becomes alert records. No alert ever acts."""
    import strategy_mode
    if not strategy_mode.is_index(state):
        return []
    import index_alerts
    return index_alerts.candidates(state, make=_alert, tab_url=_tab_action_url)


EVALUATORS = [
    check_index_game,
    check_daily_outlook,
    check_weekly_summary,
    check_monthly_summary,
    check_kill_switch,
    check_circuit_breaker,
    check_put_regate,
    check_put_expiry_day,
    check_put_assignment_detected,
    check_put_collateral_breach,
    check_whipsaw_exit,
    check_delta_uncovered,
    check_shares_uncovered,
    check_defend_position,
    check_approaching_atm,
    check_buyback_75,
    check_assignment_risk,
    check_extrinsic_above_entry,
    check_earnings_window,
    check_earnings_date_stale,
    check_expiry_friday,
    check_token_expiry,
    check_data_stale,
    check_leap_roll_due,
    check_capital_burn,
    check_juice_inadequate,
    check_delta_velocity,
    check_short_stock_detected,
    check_reconcile_dirty,
    check_reconcile_stale,
    check_history_diverged,
    check_position_drift,
    check_cross_book_duplicate,
    check_roll_leg_imbalance,
    check_book_correlation,
    check_regime_change,
    check_payout_ready,
    check_trust_coverage_miss,
    check_order_fidelity_fail,
]


# ---------------------------------------------------------------------------
# Settings, dedup and the run loop
# ---------------------------------------------------------------------------
def get_settings(state: dict) -> dict:
    s = (state.get("alerts") or {}).get("settings") or {}
    return {
        "enabled": s.get("enabled") or {},      # type -> bool, missing = enabled
        "channels": s.get("channels") or {},    # channel name -> bool, missing = enabled
        "dry_run": s.get("dry_run") if s.get("dry_run") is not None
                   else config.alerts_dry_run_default(),
    }


# Evaluators that recommend EXITING a position. strategy_mode INDEX_ACCUMULATION
# never evaluates them (never sells on its own); legacy runs every one unchanged.
INDEX_MODE_BYPASSED = (check_kill_switch, check_whipsaw_exit, check_circuit_breaker,
                       check_juice_inadequate)


def evaluate(state: dict) -> list[dict]:
    """All candidate alerts for the current state. One evaluator failing (e.g. a
    provider hiccup inside kill_switch) never sinks the others."""
    enabled = get_settings(state)["enabled"]
    candidates = []
    import strategy_mode
    skip = INDEX_MODE_BYPASSED if strategy_mode.is_index(state) else ()
    for fn in EVALUATORS:
        if fn in skip:
            continue   # index mode: the single-stock exit rule is never evaluated
        try:
            for a in fn(state):
                if enabled.get(a["type"], True):
                    candidates.append(a)
        except Exception as e:  # noqa: BLE001 — keep evaluating the rest
            notifier.logger.error("alert evaluator %s failed: %s", fn.__name__, e)
    return candidates


_run_lock = threading.Lock()


def record_event(type_: str, ticker: str | None, message: str,
                 data: dict | None = None, key: str = "", notify: bool = True) -> dict | None:
    """Append a ONE-OFF, point-in-time alert to the log (not the dedup ``active``
    set, so the auto-resolve pass never touches it) and notify. Unlike the
    condition evaluators, this records an event that happened once rather than a
    condition that keeps firing — used by snapshot capture for the data-quality
    alert. Best-effort and fully swallowed on error: telemetry must never break
    its caller (SNAPSHOT_NEVER_BLOCKS_EXECUTION). Returns the record or None."""
    try:
        with _run_lock:
            state = log.load_state()
            alerts_state = state.setdefault("alerts", {})
            log_list = alerts_state.setdefault("log", [])
            now = log.utcnow()
            record = {**_alert(type_, ticker, message, "", data=data, key=key),
                      "id": f"alert_{len(log_list) + 1:04d}",
                      "first_seen": now, "last_seen": now,
                      "status": "event", "acknowledged": False}
            log_list.append(record)
            del log_list[:-config.ALERT_LOG_MAX]
            log.save_state(state)
        if notify:
            try:
                notifier.dispatch([record], get_settings(state), dry_run=False)
            except Exception:  # noqa: BLE001 — delivery failure never propagates
                pass
        return record
    except Exception:  # noqa: BLE001 — recording an event must never raise
        return None


def run(notify: bool = True, dry_run: bool | None = None) -> dict:
    """One evaluator pass: evaluate -> dedup -> persist -> notify new alerts.

    Safe to call repeatedly (scheduler, HTTP trigger, restarts): an already-active
    fingerprint only refreshes last_seen. Serialized so a scheduled run and a
    manual HTTP trigger can't interleave their read-modify-write on state.
    Returns a summary for the API/UI.
    """
    with _run_lock:
        return _run_locked(notify, dry_run)


def _run_locked(notify: bool, dry_run: bool | None) -> dict:
    state = log.load_state()
    alerts_state = state.setdefault("alerts", {})
    active: dict = alerts_state.setdefault("active", {})
    log_list: list = alerts_state.setdefault("log", [])
    settings = get_settings(state)
    if dry_run is None:
        dry_run = settings["dry_run"]

    now = log.utcnow()
    candidates = evaluate(state)
    current_fps = {a["fingerprint"] for a in candidates}

    new_alerts = []
    for a in candidates:
        fp = a["fingerprint"]
        if fp in active:
            active[fp]["last_seen"] = now
            active[fp]["data"] = a["data"]  # refresh the numbers behind the alert
            continue
        record = {**a, "id": f"alert_{len(log_list) + 1:04d}",
                  "first_seen": now, "last_seen": now,
                  "status": "active", "acknowledged": False}
        active[fp] = record
        log_list.append(record)
        new_alerts.append(record)

    # Conditions that stopped firing resolve automatically.
    resolved = []
    for fp in list(active.keys()):
        if fp not in current_fps:
            rec = active.pop(fp)
            rec["status"] = "resolved"
            rec["resolved_at"] = now
            resolved.append(rec)
            for entry in log_list:  # mirror resolution onto the log entry
                if entry.get("id") == rec.get("id"):
                    entry.update({"status": "resolved", "resolved_at": now})
                    break

    del log_list[:-config.ALERT_LOG_MAX]  # cap history, keep newest
    alerts_state["last_run"] = {"at": now, "evaluated": len(candidates),
                                "fired": len(new_alerts), "resolved": len(resolved),
                                "dry_run": bool(dry_run)}
    log.save_state(state)

    delivery = notifier.dispatch(new_alerts, settings, dry_run=dry_run) if notify else []
    return {"at": now, "fired": new_alerts, "resolved": resolved,
            "active_count": len(active), "delivery": delivery, "dry_run": bool(dry_run)}


def sample_alert(state: dict | None = None) -> dict:
    """A realistic "this position needs attention" alert, for a delivery check.

    Modelled on the book's own positions so the operator sees exactly what a
    real page looks like: the first open position with a short call gets an
    expiry-style roll alert (deep-linked to ITS roll ticket, like EXPIRY_FRIDAY);
    an open position without a short gets a focus link; an empty book gets a
    portfolio-scope sample with no link. The record is marked ``test`` so the
    subject line says TEST and it is NEVER persisted — nothing here touches the
    active set, the log or dedup.
    """
    state = state or log.load_state()
    ticker, strike = None, None
    for p in _open_positions(state):
        if p.get("short_calls"):
            ticker, strike = p.get("ticker"), p["short_calls"][0].get("strike")
            break
    if ticker is None:
        opened = _open_positions(state)
        ticker = opened[0].get("ticker") if opened else None
    if ticker and strike is not None:
        link_type, message = "EXPIRY_FRIDAY", (
            f"TEST — this is what a position alert looks like: {ticker} short {strike} "
            f"expires in 1 day(s) and is not rolled.")
    elif ticker:
        link_type, message = "KILL_SWITCH_SPY", (
            f"TEST — this is what a position alert looks like: {ticker} needs attention.")
    else:
        link_type, message = None, (
            "TEST — this is what a position alert looks like. No open position yet, "
            "so this sample carries no ticker.")
    return {
        "type": "TEST_DELIVERY", "severity": "HIGH", "test": True,
        "rule": "Delivery check — not a condition. Sent through the SAME channels, "
                "settings and dry-run switch a real alert would use.",
        "ticker": ticker, "message": message,
        "action": "Tap the notification: it should open the dashboard on this position.",
        "data": {"strike": strike}, "fingerprint": "TEST_DELIVERY",
        "action_url": _action_url(link_type, ticker) if link_type else None,
    }


def test_delivery() -> dict:
    """Push one sample position alert through the REAL delivery path.

    The "Send test" push button proves the phone is wired, but it bypasses the
    operator settings — a book with dry-run on, or the webpush channel switched
    off, passes that test and then silently swallows the real alert a week
    later. This check goes through ``notifier.dispatch`` with the persisted
    settings, so the report says what would ACTUALLY happen to a real page:
    which channels delivered, which failed and why, or that dry-run / no
    configured channel diverted it to the server log. Persists nothing.
    """
    state = log.load_state()
    settings = get_settings(state)
    sample = sample_alert(state)
    delivery = notifier.dispatch([sample], settings, dry_run=settings["dry_run"])
    delivered = [d["channel"] for d in delivery if d.get("ok") and d["channel"] != "log"]
    failed = [d for d in delivery if not d.get("ok")]
    channels = {ch.name: {"configured": ch.configured(),
                          "enabled": settings["channels"].get(ch.name) is not False}
                for ch in notifier.CHANNELS}
    if settings["dry_run"]:
        verdict = ("Dry run is ON — a real alert would be written to the server log "
                   "and NOT delivered. Turn dry run off to receive alerts.")
    elif delivered:
        verdict = f"Delivered via {', '.join(delivered)}."
    elif failed:
        verdict = "Delivery FAILED on every channel: " + "; ".join(
            f"{d['channel']}: {d.get('error', 'unknown error')}" for d in failed)
    else:
        verdict = ("No channel is configured and enabled — a real alert would only "
                   "reach the server log. Enable push on this device (or set up email/ntfy).")
    return {"alert": sample, "delivery": delivery, "delivered": delivered,
            "dry_run": bool(settings["dry_run"]), "channels": channels,
            "ok": bool(delivered), "verdict": verdict}


def acknowledge(alert_id: str) -> dict:
    """Mark one alert SEEN. The condition stays active (and keeps refreshing its
    numbers) until it clears on its own; acknowledging only says the operator
    has read it, so it leaves the bell count and the unseen list."""
    state = log.load_state()
    alerts_state = state.setdefault("alerts", {})
    hit = None
    for rec in alerts_state.get("active", {}).values():
        if rec.get("id") == alert_id:
            rec["acknowledged"] = True
            hit = rec
    for rec in alerts_state.get("log", []):
        if rec.get("id") == alert_id:
            rec["acknowledged"] = True
            hit = hit or rec
    if not hit:
        raise ValueError(f"unknown alert id '{alert_id}'")
    log.save_state(state)
    return hit


def acknowledge_all() -> dict:
    """Mark every active alert SEEN in one write — the "I've read the bell" tap.
    Returns how many flipped; already-seen alerts are left alone."""
    state = log.load_state()
    alerts_state = state.setdefault("alerts", {})
    flipped = []
    for rec in alerts_state.get("active", {}).values():
        if not rec.get("acknowledged"):
            rec["acknowledged"] = True
            flipped.append(rec.get("id"))
    if flipped:
        ids = set(flipped)
        for rec in alerts_state.get("log", []):
            if rec.get("id") in ids:
                rec["acknowledged"] = True
        log.save_state(state)
    return {"acknowledged": len(flipped), "ids": flipped,
            "unacknowledged_count": 0,
            "active_count": len(alerts_state.get("active", {}))}


def update_settings(patch: dict) -> dict:
    state = log.load_state()
    alerts_state = state.setdefault("alerts", {})
    settings = alerts_state.setdefault("settings", {})
    if "enabled" in patch:
        settings.setdefault("enabled", {}).update(
            {k: bool(v) for k, v in (patch["enabled"] or {}).items() if k in ALERT_TYPES})
    if "channels" in patch:
        settings.setdefault("channels", {}).update(
            {k: bool(v) for k, v in (patch["channels"] or {}).items()})
    if "dry_run" in patch:
        settings["dry_run"] = bool(patch["dry_run"]) if patch["dry_run"] is not None else None
    log.save_state(state)
    return get_settings(state)


def view(state: dict | None = None) -> dict:
    state = state or log.load_state()
    alerts_state = state.get("alerts") or {}
    # Unseen first, then by severity, then oldest first — the list reads as
    # "what's new" on top and "still true, already read" underneath.
    active = sorted(alerts_state.get("active", {}).values(),
                    key=lambda a: (bool(a.get("acknowledged")),
                                   notifier.SEVERITY_ORDER.get(a.get("severity"), 9),
                                   a.get("first_seen", "")))
    return {
        "active": active,
        # The bell badge counts only what the operator has NOT read yet; an
        # acknowledged condition that is still true stays in `active` but no
        # longer demands attention.
        "unacknowledged_count": sum(1 for a in active if not a.get("acknowledged")),
        "log": list(reversed(alerts_state.get("log", []))),  # newest first for the UI
        "settings": get_settings(state),
        "last_run": alerts_state.get("last_run"),
        "types": {k: {"severity": v[0], "rule": v[1]} for k, v in ALERT_TYPES.items()},
    }
