"""Execute CFM actions (buy_leap / sell_short / close_short) and auto-log them.

Every execution captures the stock price + premium at the moment of execution
and appends an immutable record to state.json, from which the theta ledger and
extrinsic-payback meters are derived. Live order transmission to Schwab is
gated behind the CFM_LIVE_TRADING env flag; with it off (the default) the action
is captured and logged against live market prices but no order is sent — the
honest paper path. Position state updates identically either way.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import config
import fetch_budget
import data_handler
import execution_gate
import income_profile
import indicators
import logging_handler as log
import order_lifecycle as olc
import order_pricing
import position_types
import schwab_api
import sector_data
import session
import spread_monitor
import units

VALID_ACTIONS = {"buy_leap", "sell_short", "close_short", "close_leap", "roll_short",
                 "roll_leap", "open_position_atomic", "close_position_atomic", "adjustment",
                 # Shares-primary base leg (schema v20). buy_shares/sell_shares book the
                 # real-share base; close_shares_assigned books a called-away exit at the
                 # short strike (a clean delivery of owned shares — see _close_shares_assigned).
                 "buy_shares", "sell_shares", "close_shares_assigned",
                 # Covered one-ticket orders: shares + call(s) on ONE net order so
                 # the stock is never held without its call between two fills —
                 # buy_write (entry) and unwind_covered (exit). See _covered.
                 "buy_write", "unwind_covered",
                 # Cash-secured put lifecycle (schema v22, Stage 1 — TRACK). Three
                 # append-only typed events, NO order path: a put is opened
                 # manually at the broker and booked here, exactly like an
                 # `adjustment`. Order placement is Stage 3, behind a flag that
                 # does not exist yet.
                 "put_opened", "put_closed", "put_assigned",
                 # Held-share cash dividend, booked as its OWN income event (kept out of
                 # the juice/theta ledger — derived into state['dividend_ledger']).
                 "dividend_income"}

# Actions REJECTED on a frozen (needs_review) position — new risk cannot be added
# to a position whose state is unverified. Closing actions (close_short,
# close_leap, close_position_atomic) are deliberately NOT here: a freeze must
# never trap the operator in a position during a kill-switch event — exiting is
# safe in either state of the world. ``adjustment`` is the resolution path, also
# allowed. See docs/reconciliation.md.
FROZEN_BLOCKED_ACTIONS = {"buy_leap", "sell_short", "roll_short", "roll_leap",
                          "open_position_atomic", "buy_shares", "buy_write"}

# LEAP-opening actions retired by the shares-primary migration (schema v20). With
# shares as the active base leg the LEAP diagonal is read-only LEGACY: existing
# history renders and prices from the immutable log, but no NEW LEAP may be opened,
# added to, or rolled. These are rejected up-front — config.LEGACY_LEAP_READONLY
# is a hard True in production. Closing legacy LEAPs (close_leap /
# close_position_atomic) is NOT here — winding a legacy position down must always
# stay possible. See position_types.py.
LEGACY_LEAP_OPEN_ACTIONS = {"buy_leap", "roll_leap", "open_position_atomic"}


class BrokerNotConnected(ValueError):
    """Live trading is on, but THIS book has no Schwab grant to send the order
    with. Refused rather than booked: the old fall-through recorded the order as
    a live fill the instant it was submitted — a roll that never reached Schwab
    then read as "rolled" while the old call stayed open and was assigned."""

    def __init__(self, action: str, connection: str | None = None):
        self.action = action
        self.connection = connection
        super().__init__(
            f"{action} not sent — live trading is on but this account has no Schwab "
            "connection. Nothing was booked. Reconnect Schwab for this account "
            "(Settings → Accounts), or turn live trading off to record a trade "
            "you placed at Schwab yourself.")


class LegacyLeapBlocked(ValueError):
    """A NEW LEAP-opening action (buy_leap / roll_leap / open_position_atomic) was
    attempted while the shares-primary migration has the LEAP diagonal in read-only
    LEGACY mode (config.LEGACY_LEAP_READONLY). The active base leg is now real
    shares — use buy_shares to establish it. Existing legacy positions still render,
    price, close, and roll their SHORT leg; only opening/adding/rolling the LEAP
    long is refused. A ValueError so the API surfaces it as an HTTP 400 (a real,
    pre-submission validation stop), consistent with other unknown/invalid actions."""

    def __init__(self, action: str):
        self.action = action
        super().__init__(
            f"'{action}' is disabled — the LEAP diagonal is read-only legacy under the "
            f"shares-primary migration; no new LEAP may be opened, added to, or rolled. "
            f"Establish the base leg with buy_shares instead.")


class PositionFrozenError(RuntimeError):
    """A new-risk action was attempted on a position frozen by reconciliation
    (needs_review). The API surfaces this as HTTP 409 (distinct from the 400
    gate-rejection) with the diff summary in the body. Closing actions bypass
    this — a freeze protects against acting on wrong state, but exiting is safe."""

    def __init__(self, ticker: str, review: dict | None):
        self.ticker = ticker
        self.review = review or {}
        summary = self.review.get("summary") or "state is unverified against the broker"
        super().__init__(
            f"{ticker} is frozen for review — {summary}. New entries/rolls are blocked "
            f"until the reconciliation diff is resolved; closing the position is still allowed.")


class ExecutionWindowError(RuntimeError):
    """The market-settle execution gate blocked or deferred an order (settle window,
    close blackout, or off-hours). The API surfaces this as HTTP 409 with the
    machine-readable ``reason`` and an ``executable_at`` so the UI can stage the
    recommendation as PENDING_SETTLE and show a countdown. CANCEL is never gated,
    and this never fires for a genuine gap-emergency DEFENSE/EXIT (which the gate
    unlocks). Enforcement is governed by config.market_settle_gate_enabled()."""

    def __init__(self, ticker: str, gate_action: str, verdict) -> None:
        self.ticker = ticker
        self.gate_action = gate_action
        self.reason = verdict.reason
        self.executable_at = verdict.executable_at
        self.emergency_path = verdict.emergency_path
        at = verdict.executable_at.isoformat() if verdict.executable_at else "the next session"
        super().__init__(
            f"{ticker} {gate_action} is deferred by the market-settle gate "
            f"({verdict.reason}); executable at {at}. Alerts still fired — the "
            f"recommendation is staged and can be pre-approved for auto-release.")


class SpreadAckRequiredError(RuntimeError):
    """The spread-quality check found the current spread abnormally wide (> the
    trailing baseline * SPREAD_QUALITY_MULT). Execution is not blocked by time here,
    but the operator must explicitly acknowledge the estimated excess slippage
    (payload ``spread_ack: true``) before the order transmits. Never raised on the
    emergency path (a kill-switch exit is informed, not stopped)."""

    def __init__(self, ticker: str, verdict) -> None:
        self.ticker = ticker
        self.current_spread = verdict.current_spread
        self.baseline_spread = verdict.baseline_spread
        self.est_excess_slippage_usd = verdict.est_excess_slippage_usd
        super().__init__(
            f"{ticker}: spread {verdict.current_spread:.2f} is wide vs the trailing "
            f"baseline {verdict.baseline_spread:.2f} (~${verdict.est_excess_slippage_usd:.0f} "
            f"est. excess slippage). Acknowledge to proceed.")


# Why a roll happened — the whipsaw ledger key. Unrecognized values fall back to
# "scheduled" so the ledger enum stays clean for later calibration.
ROLL_REASONS = {"scheduled", "75%-rule", "defend", "earnings", "kill-switch-exit",
                "extrinsic-captured"}   # the engine's early juice-capture roll

# Why a cycle ended — a CODED reason (exit_reasons.ExitReason) logged on the
# close_leap execution and carried onto the derived cycle record. Validated at
# the execute() boundary (see _validate_exit_reason); OPERATOR_DISCRETION
# requires a typed exit_note. The coded enum replaced the old free-text set so
# calibration can bucket outcomes by why they ended.

# Schwab order instruction per single-leg CFM action (option legs are calls;
# equity legs are the shares base). The equity instructions are LIVE_VERIFY —
# the option builders use BUY_TO_OPEN/SELL_TO_CLOSE, but Schwab's equity order
# schema is believed to use plain "BUY"/"SELL". These are used only to build a
# previewOrder payload today (never transmitted); confirm against a live
# previewOrder capture before any equity order is placed (see schwab_api).
INSTRUCTION = {
    "buy_leap": "BUY_TO_OPEN",
    "sell_short": "SELL_TO_OPEN",
    "close_short": "BUY_TO_CLOSE",
    "close_leap": "SELL_TO_CLOSE",
    "buy_shares": "BUY",          # LIVE_VERIFY equity instruction
    "sell_shares": "SELL",        # LIVE_VERIFY equity instruction
    # Cash-secured put (Stage 3). Same verbs as the short CALL leg — the side is
    # carried by the OCC symbol's C/P flag, not by the instruction.
    "put_opened": "SELL_TO_OPEN",
    "put_closed": "BUY_TO_CLOSE",
}

# Actions whose contract is a PUT. The ONE place the option side is decided.
#
# `schwab_api.occ_option_symbol` defaults `call=True` and its docstring says "CFM
# trades calls" — true until Stage 3. A missed `call=False` there does not fail
# loudly: it builds a VALID symbol for the WRONG instrument and sells a call
# against a position that has no shares to cover it. Deriving the side from this
# set at the single placement site is what makes that unrepresentable rather than
# merely unlikely.
PUT_ACTIONS = frozenset({"put_opened", "put_closed", "put_assigned"})


# The shares base actions. Whether they can reach the broker is now a FLAG, not a
# permanent property — see `non_transmitting_actions()`.
EQUITY_ACTIONS = frozenset({"buy_shares", "sell_shares"})
# Stock + call on one ticket. They carry an equity leg, so they transmit only
# under the same EQUITY_ORDER_PLACEMENT_ENABLED flag + mandatory preview.
COVERED_ACTIONS = frozenset({"buy_write", "unwind_covered"})


def _transmits(action: str) -> bool:
    """Will THIS call actually send an order to the broker?

    Decides whether the spot is re-quoted at order time or the operator's supplied
    number is kept (see `_capture_price`). It mirrors the dispatch's own branches
    rather than approximating them: a booking that never leaves the app must keep
    the operator's price, and an order that does must not book a stale one.

    It derives live-ness itself rather than taking `mode`, because the price is
    captured EARLIER in `execute` than `mode` is assigned — and a predicate that
    silently read an undefined name would be a worse bug than the one it fixes.
    """
    if not live_transmit() or not schwab_api.configured():
        return False
    return _is_order(action)


def _is_order(action: str) -> bool:
    """Is ``action`` one the dispatch SENDS to the broker on a connected live
    book (as opposed to a booking that never leaves the app)? The connection
    half of `_transmits`, split out so a live book that CAN'T reach Schwab can
    be told apart from one that simply has nothing to send."""
    if action == "close_shares_assigned":
        # An assignment is an EVENT the operator books after the fact — no order
        # is sent, so the price at the assignment (the operator's, or the strike)
        # is the right one, and the no-spot-no-order guard must not refuse it.
        return False
    if action in EQUITY_ACTIONS or action in COVERED_ACTIONS:
        return config.EQUITY_ORDER_PLACEMENT_ENABLED
    if action in PUT_ACTIONS:
        # An assignment is an EVENT, not an order — nothing is transmitted, and
        # the operator's price for a fill that already happened is the right one.
        return (action != "put_assigned") and config.CSP_ORDER_PLACEMENT_ENABLED
    return True


def non_transmitting_actions() -> frozenset:
    """Actions that CANNOT reach the broker right now, whatever the live-trading
    switch says. Computed, not constant: equity placement is gated on
    `config.EQUITY_ORDER_PLACEMENT_ENABLED`, so this shrinks to empty when that is
    on and the dispatch below will transmit.

    The UI reads this (served by /api/live-trading) rather than duplicating the
    rule, so a confirmation dialog can never promise a transmit the dispatch will
    not perform — nor refuse to promise one it will."""
    return (frozenset() if config.EQUITY_ORDER_PLACEMENT_ENABLED
            else EQUITY_ACTIONS | COVERED_ACTIONS)


def live_enabled() -> bool:
    """Whether live trading is switched on — via the CFM_LIVE_TRADING env override
    or the persisted UI toggle (config.live_trading_enabled). This alone does NOT
    mean an order will transmit; see live_transmit() for the demo-safe gate."""
    return config.live_trading_enabled()


def live_transmit() -> bool:
    """Whether an executed order may actually be transmitted to the broker.

    Two independent switches must BOTH allow it: CFM_LIVE_TRADING must be on, AND
    the session must NOT be in demo/paper mode. Demo mode swaps in a synthetic
    price feed and a separate paper book (config.active_state_path), so placing a
    real order from a demo session would trade the LIVE account against fake
    prices — a hard safety no. This is the single choke point the entire
    live-order path is gated on; ``mode`` is derived from it, so a demo session
    always records the honest logged/paper path and never reaches the broker."""
    return live_enabled() and not config.demo_enabled()


def _order_account_hash(client) -> str:
    """The Schwab account hash every order/preview/cancel for THIS book goes to.

    One Schwab login can reach several linked accounts, and the dashboard runs one
    book per account (accounts.py), so the destination must come from the ACTIVE
    account's binding — not from "whichever account happens to be first". An
    unbound account keeps the historical first-linked-account behaviour, so a
    single-account install is unchanged; a bound one that isn't linked raises
    rather than routing the order to the wrong account.
    """
    import accounts
    return accounts.broker_hash(client)


def _assert_transmit_allowed(action: str) -> None:
    """Defense-in-depth broker-boundary guard: refuse to place a real order from a
    demo/paper session even if a caller reached here without the mode check.
    execute() already downgrades a demo session to the logged path, so this is a
    backstop that guarantees the invariant can't be bypassed by a future path."""
    if config.demo_enabled():
        raise schwab_api.SchwabError(
            f"Refusing to place a live {action} order in demo/paper mode — "
            "switch to Live data to trade the real account.")


# ---------------------------------------------------------------------------
# Market-settle execution gate (time-of-day order discipline)
# ---------------------------------------------------------------------------
def _gate_now(now: datetime | None) -> datetime:
    """Normalize the injected clock to a UTC-aware datetime (defaulting to the wall
    clock only when nothing is injected — every gated test injects one)."""
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)


def _build_gap_context(ticker: str, payload: dict,
                       sess: "session.SessionState") -> execution_gate.GapContext:
    """Assemble the gap-emergency inputs for a DEFENSE/EXIT_KILL inside the settle
    window, from data the layer already has (daily bars + a live quote — no new
    polling). FAIL-CLOSED per the audit: the overnight gap-vs-ATR is the one
    computable leg; the opening-range-low break is genuinely unavailable (passed
    False), and two-sided-print duration is proxied by elapsed session time pending
    tick-level tracking. All CFM orders are LIMIT, so is_limit_order is True."""
    adverse_gap_atr = None
    try:
        df = data_handler.get_daily(ticker)
        prior_close = indicators.last(df)
        atr_val = indicators.atr(df) if df is not None else None
        current = _capture_price(ticker, payload.get("stock_price"))[0]
        if (prior_close is not None and atr_val and atr_val > 0
                and current is not None):
            # Adverse (against the long LEAP) direction is DOWN: gap magnitude in
            # ATR units, floored at 0 (a favorable up-gap is not an emergency).
            adverse_gap_atr = max(0.0, float(prior_close) - float(current)) / float(atr_val)
    except Exception:  # noqa: BLE001 — a data hiccup must never fabricate an unlock
        adverse_gap_atr = None
    return execution_gate.GapContext(
        adverse_gap_atr=adverse_gap_atr,
        broke_opening_range_low=False,               # unavailable -> not satisfied
        two_sided_print_minutes=sess.minutes_since_open,  # elapsed-session proxy
        is_limit_order=True,                          # CFM only ever sends LIMIT
    )


def _evaluate_execution_window(action: str, ticker: str, payload: dict,
                               now: datetime) -> "execution_gate.WindowVerdict | None":
    """Compute the gate verdict for an ``execute`` action (always computed, even
    when enforcement is off, so the result can be surfaced for staging/countdown).
    Returns ``None`` for ungated paths (adjustment / CANCEL)."""
    gate_action = execution_gate.classify_action(action, payload)
    if gate_action is None or gate_action == execution_gate.GateAction.CANCEL:
        return None
    sess = session.session_state(now)
    gap = None
    if (gate_action in (execution_gate.GateAction.DEFENSE, execution_gate.GateAction.EXIT_KILL)
            and sess.is_open
            and (sess.minutes_since_open or 0.0) < config.MARKET_SETTLE_MINUTES):
        gap = _build_gap_context(ticker, payload, sess)
    return execution_gate.execution_window(gate_action, now, sess, gap)


def _enforce_execution_window(action: str, ticker: str, payload: dict,
                              now: datetime) -> "execution_gate.WindowVerdict | None":
    """The gate checkpoint in the shared execution path. Refuses a blocked order
    (ExecutionWindowError) when enforcement is enabled; on the emergency path it
    stamps ``emergency_path`` onto the payload so the immutable execution record is
    tagged for post-hoc review. Cancels and adjustments are never gated."""
    verdict = _evaluate_execution_window(action, ticker, payload, now)
    if verdict is None:
        return None
    if verdict.emergency_path:
        payload["emergency_path"] = True
        payload["gate_reason"] = verdict.reason
    if config.market_settle_gate_enabled() and not verdict.allowed:
        raise ExecutionWindowError(ticker, execution_gate.classify_action(action, payload), verdict)
    return verdict


def _enforce_spread_quality(ticker: str, payload: dict, verdict) -> None:
    """The independent spread-quality gate (Design §5). When the current spread is
    abnormally wide vs the trailing baseline, require an explicit acknowledge
    (payload ``spread_ack``) — except on the emergency path, where the warning is
    surfaced but never blocks. Never blocks when enforcement is off or there is no
    baseline. The spread inputs are read from the payload (``current_spread`` /
    ``bid``+``ask``) so the check stays offline-testable; the traded contract's
    spread is also recorded to build the baseline (no new polling)."""
    if not config.market_settle_gate_enabled():
        return
    emergency = bool(verdict and verdict.emergency_path)
    symbol = (payload.get("option_symbol") or payload.get("short_option_symbol")
              or ticker or "").strip().upper()
    current = payload.get("current_spread")
    if current is None:
        current = spread_monitor.spread_of(payload.get("bid"), payload.get("ask"))
    state = log.load_state()
    base = spread_monitor.baseline(state, symbol)
    # Record this observation for the trailing baseline (from the already-fetched
    # quote), then persist.
    if spread_monitor.record(state, symbol, payload.get("bid"), payload.get("ask")) is not None:
        log.save_state(state)
    if current is None or base is None:
        return  # no baseline yet, or nothing to compare -> never fabricate/block
    contracts = int(payload.get("contracts") or 0) or 1
    sq = execution_gate.spread_quality(current, base, contracts, emergency_path=emergency)
    payload["spread_warning"] = sq.warning
    payload["spread_excess_usd"] = sq.est_excess_slippage_usd
    if sq.requires_ack and not payload.get("spread_ack"):
        raise SpreadAckRequiredError(ticker, sq)


class StaleQuoteError(ValueError):
    """A live single-leg order could not be priced from a FRESH quote at send time —
    the re-read quote was missing / one-sided / crossed / stale. We refuse to
    transmit a limit derived from the operator's minutes-old chain snapshot;
    re-quoting and re-pricing at placement is the invariant. Surfaces as HTTP 400
    (a real pre-submission validation stop); retry once the quote refreshes."""

    def __init__(self, action: str, symbol: str, reason: str):
        self.action = action
        self.symbol = symbol
        self.reason = reason
        super().__init__(
            f"Can't send {action} for {symbol} — {reason}. The order is priced off a "
            f"fresh quote at send time, not the chain snapshot; retry once it updates.")


class StockPriceUnavailable(ValueError):
    """A transmitting order could not capture the underlying's price. The spot
    at the order is what the fill's extrinsic split is booked against — an order
    that leaves without one books a permanent hole in the juice ledger — so the
    app refuses to send it (the same discipline as refusing a stale option
    quote) rather than transmitting and hoping."""

    def __init__(self, action: str, ticker: str, price_source: str):
        self.action, self.ticker, self.price_source = action, ticker, price_source
        super().__init__(
            f"Refusing to place {action} {ticker}: no underlying quote could be "
            f"captured (source: {price_source or 'unavailable'}). The fill's "
            "intrinsic/extrinsic split needs the stock price at the order. "
            "Re-open the ticket for a fresh quote and send again.")


class ResubmitLockedError(RuntimeError):
    """A new LIVE order for a position intent was blocked by the resubmission gate
    (order_lifecycle: NO_RESUBMIT_BEFORE_TERMINAL / MAX_RESUBMIT_ATTEMPTS). The API
    surfaces this as HTTP 409. This gate is IN ADDITION to — never a replacement
    for — the Level-5 account gate, the kill switch, and the reconciliation freeze."""

    def __init__(self, intent_key: str, reason: str):
        self.intent_key = intent_key
        self.reason = reason
        super().__init__(
            f"An order for {intent_key} can't be sent yet — {reason}. The prior order "
            "must be confirmed terminal at the broker (and its fill reconciled) first.")


# The per-position resubmission gate covers ENTRY intents (this task's scope). The
# roll/exit paths have their own freeze/leg-imbalance lifecycle and are untouched.
# The ENTRY intents guarded by the resubmission lock: no second live order for the
# same position-intent until the first is confirmed terminal at the broker, capped
# at MAX_RESUBMIT_ATTEMPTS.
#
# `buy_shares` and `put_opened` were missing. Both are entry intents — `buy_shares`
# is the shares-primary REPLACEMENT for the locked `buy_leap` — and for a
# non-locked action `_guard_resubmit` returns before even the belt-and-suspenders
# "is an order still pending?" check. So a retry after an unfilled order could
# place a SECOND live order while the first was still working, and both could
# fill. That is the exact hazard the gate exists to prevent, and it was open on
# the two newest order paths.
_LOCKED_INTENTS = {"buy_leap", "sell_short", "open_position_atomic",
                   "buy_shares", "put_opened"}


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _intent_key(ticker: str, action: str) -> str:
    return f"{(ticker or '').upper()}:{action}"


def _guard_resubmit(ticker: str, action: str) -> None:
    """Enforce the resubmission gate before a LIVE placement. Raises
    ResubmitLockedError when a prior order for this intent isn't cleanly terminal
    and reconciled at the broker, or the per-session attempt cap is hit.

    HARD_CFM_RULE NO_RESUBMIT_BEFORE_TERMINAL is asserted here, not merely
    consulted — the flag existing-and-True is the invariant; the decision itself is
    order_lifecycle.check_resubmit (the single source of the rule)."""
    if action not in _LOCKED_INTENTS or not config.NO_RESUBMIT_BEFORE_TERMINAL:
        return
    key = _intent_key(ticker, action)
    lock = log.get_order_lock(key)
    allowed, reason = olc.check_resubmit(lock, config.MAX_RESUBMIT_ATTEMPTS)
    if not allowed:
        # Attempt cap exhausted is an alerted, terminal stop (do not keep crossing).
        if (lock and int(lock.get("attempts") or 0) >= config.MAX_RESUBMIT_ATTEMPTS
                and olc.is_terminal(lock.get("state"))):
            _alert_order("ORDER_RESUBMIT_EXHAUSTED", ticker,
                         f"{ticker} {action}: {reason}. The app has stopped resubmitting "
                         "this order — reprice or reassess the entry manually.",
                         data={"intent": key, "attempts": lock.get("attempts")})
        log.logger.warning("resubmit gate blocked %s: %s", key, reason)
        raise ResubmitLockedError(key, reason)
    # Belt-and-suspenders: a crash could leave a pending broker order with no lock.
    # Never place a second order for an intent that still has a live pending order.
    for oid, rec in log.list_pending_orders().items():
        if (rec.get("ticker") or "").upper() == (ticker or "").upper() and rec.get("action") == action:
            raise ResubmitLockedError(key, f"order {oid} for this position is still pending at the broker")


def _record_placement(ticker: str, action: str, order_id: str, **extra) -> None:
    """After a confirmed live placement: append the SUBMITTED->WORKING event and,
    for a gated entry intent, (re)acquire the per-position lock — one placement is
    one resubmit attempt, counted for MAX_RESUBMIT_ATTEMPTS."""
    key = _intent_key(ticker, action)
    attempts = 0
    if action in _LOCKED_INTENTS:
        prior = log.get_order_lock(key) or {}
        attempts = int(prior.get("attempts") or 0) + 1
        log.save_order_lock(key, {
            "intent": key, "ticker": (ticker or "").upper(), "action": action,
            "order_id": str(order_id), "state": olc.WORKING,
            "reconciled": False, "attempts": attempts, "at": log.utcnow(),
        })
    log.append_order_event({
        "order_id": str(order_id), "ticker": (ticker or "").upper(), "action": action,
        "intent": key, "prior_state": olc.SUBMITTED, "new_state": olc.WORKING,
        "raw_status": "SUBMITTED", "attempt": attempts, **extra,
    })
    # The durable copy (outside state.json) of what this order was sent as —
    # above all the underlying price captured for it. See order_journal_path.
    log.append_order_journal({
        "event": "placed", "order_id": str(order_id), "ticker": (ticker or "").upper(),
        "action": action, "attempt": attempts, **extra,
    })


def _settle_order(order_id: str, rec: dict, coded_state: str, raw: str, **extra) -> None:
    """Append a lifecycle transition to ``coded_state`` and update the intent lock.
    Terminal + clean states (CANCELED/REJECTED/EXPIRED/FILLED) mark the lock
    reconciled so a fresh order is allowed; review/unknown states leave it blocking."""
    ticker = rec.get("ticker") or ""
    action = rec.get("action") or rec.get("kind") or ""
    key = _intent_key(ticker, action)
    prior = None
    lock = log.get_order_lock(key)
    if lock is not None:
        prior = lock.get("state")
        updated = dict(lock)
        updated["state"] = coded_state
        updated["reconciled"] = coded_state in olc.RESUBMIT_OK_STATES
        updated["order_id"] = str(order_id)
        updated["at"] = log.utcnow()
        log.save_order_lock(key, updated)
    log.append_order_event({
        "order_id": str(order_id), "ticker": (ticker or "").upper(), "action": action,
        "intent": key, "prior_state": prior, "new_state": coded_state,
        "raw_status": raw, **extra,
    })


def _alert_order(type_: str, ticker: str, message: str, data: dict | None = None) -> None:
    """Fire a high-priority order-lifecycle alert through the existing engine.
    Best-effort: an alert failure must never unwind an already-committed fill."""
    try:
        import alerts
        alerts.record_event(type_, ticker, message, data=data, notify=True)
    except Exception as e:  # noqa: BLE001 — alerting is best-effort
        log.logger.error("order alert %s failed for %s: %s", type_, ticker, e)


def _order_filled_qty(order: dict) -> tuple[float, float]:
    """(filled, ordered) contract counts for an order. Prefers the order-level
    filledQuantity/quantity fields; falls back to summing execution-leg quantities
    as a coarse "some filled" signal. Schwab's exact partial-fill fields are a
    LIVE-VERIFY item, so the mapping is deliberately conservative."""
    ordered = _num(order.get("quantity"))
    filled = order.get("filledQuantity")
    if filled is not None:
        return _num(filled), ordered
    total = 0.0
    for act in order.get("orderActivityCollection", []) or []:
        for leg in act.get("executionLegs", []) or []:
            total += _num(leg.get("quantity"))
    return total, ordered


def _capture_price(ticker: str, supplied: float | None,
                   *, at_order_time: bool = False) -> tuple[float | None, str]:
    """The underlying spot to stamp on an execution, and where it came from.

    THIS NUMBER IS THE JUICE LEDGER. A short leg's entry extrinsic is
    `premium - max(spot - strike, 0)` (`_short_extrinsic`), and CFM's covered call
    is deliberately ITM, so intrinsic is almost always positive and the spot goes
    into the juice figure DOLLAR FOR DOLLAR. A spot that is $0.50 stale makes the
    recorded extrinsic $0.50/share wrong — $50 on one contract — and that error
    lands in the theta ledger and the payback maths permanently, because the
    execution log is append-only.

    `supplied` is normally the UI's chain snapshot, and `option_chain._CHAIN_TTL`
    is 300 seconds. Trusting it unconditionally (as this did) meant a real order
    could book its extrinsic against a FIVE-MINUTE-OLD spot.

    So the two callers are separated:

      * ``at_order_time=True`` — a real order is being placed or has just filled.
        The spot is re-quoted NOW and the snapshot is only a fallback. Executing
        from the app instead of the broker exists precisely to capture this
        instant; taking the operator's stale number would throw away the reason
        the order was routed through here at all.
      * default — a manual booking of a fill that already happened. The operator's
        number is the better one; a live quote would be a DIFFERENT moment than
        the fill being recorded, and would corrupt what it was meant to preserve.
    """
    if at_order_time:
        q = data_handler.fresh_quote(ticker)   # never a cached display quote
        if q and q.get("price") is not None:
            return q["price"], q.get("source") or "schwab"
        if supplied is not None:
            # Say so in the record rather than silently passing it off as fresh:
            # `price_source` is what makes a suspect extrinsic auditable later.
            return float(supplied), "supplied_stale_quote_unavailable"
        return None, "unavailable"
    if supplied is not None:
        return float(supplied), "supplied"
    q = data_handler.latest_quote(ticker)
    if q:
        return q["price"], q["source"]
    return None, "unavailable"


def _require_fill_spot(action: str, ticker: str, stock_price, price_source: str) -> None:
    """The one checkpoint every transmitting order passes: no captured underlying
    price, no order. See StockPriceUnavailable."""
    if stock_price is None:
        raise StockPriceUnavailable(action, ticker, price_source)


# Keys that carry an execution's stock-price provenance from the pending record
# through the commit payload onto the immutable execution.
_SPOT_PROVENANCE_KEYS = ("stock_price_at_placement", "stock_price_at_fill",
                         "stock_price_source", "stock_price_captured_at", "fill_time")


def _parse_broker_time(value) -> datetime | None:
    """Schwab timestamps look like ``2026-09-02T14:27:03+0000`` (no colon in
    the offset) or end in ``Z``; either parses here, anything else is None."""
    if not value:
        return None
    s = str(value).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    if len(s) >= 5 and s[-5] in "+-" and s[-3] != ":" and s[-4:].isdigit():
        s = s[:-2] + ":" + s[-2:]
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _order_fill_time(order: dict) -> datetime | None:
    """When the broker says the order filled: the latest execution-leg time,
    else the order's closeTime, else unknown."""
    latest = None
    for act in (order or {}).get("orderActivityCollection") or []:
        for leg in act.get("executionLegs") or []:
            t = _parse_broker_time(leg.get("time"))
            if t and (latest is None or t > latest):
                latest = t
    return latest or _parse_broker_time((order or {}).get("closeTime"))


def _stamp_fill_spot(rec: dict, order: dict | None) -> dict:
    """Decide THE stock price a fill is booked against, and record where it came
    from, on the pending record before it commits.

    The extrinsic split belongs to the instant the contract traded. So:
      * a fill the poll is observing NOW (within FILL_SPOT_MAX_AGE_SECONDS of the
        broker's fill time, or with no fill time at all) is re-quoted now;
      * an older fill (a re-poll of an order left behind, the startup sweep) keeps
        the placement-time capture — a quote from a different moment would be
        worse than the one taken seconds before the order went out;
      * a fill that ends up with neither is booked anyway (it happened) but the
        record says so, and the operator is alerted to supply the price.
    Every outcome stamps stock_price_at_placement / _at_fill / _source /
    _captured_at and the broker fill time onto the record."""
    ticker = (rec.get("ticker") or "").upper()
    placed_px = rec.get("stock_price")
    placed_src = rec.get("price_source") or "unknown"
    now = datetime.now(timezone.utc)
    fill_at = _order_fill_time(order or {})
    fill_age = (now - fill_at).total_seconds() if fill_at else 0.0
    max_age = float(config.FILL_SPOT_MAX_AGE_SECONDS)

    quote_px, quote_src = None, None
    if abs(fill_age) <= max_age:
        try:
            q = data_handler.fresh_quote(ticker)   # the fill's own moment, never a cached one
        except Exception as e:  # noqa: BLE001 — a quote failure falls back, never blocks a fill
            log.logger.warning("fill spot re-quote failed for %s: %s", ticker, e)
            q = None
        if q and q.get("price") is not None:
            quote_px, quote_src = float(q["price"]), (q.get("source") or "schwab")

    if quote_px is not None:
        chosen, source, captured_at = quote_px, f"fill_quote:{quote_src}", now.isoformat()
    elif placed_px is not None:
        placed_at = _parse_broker_time(rec.get("placed_at"))
        stale = (fill_at is not None and placed_at is not None
                 and abs((fill_at - placed_at).total_seconds()) > max_age)
        chosen = float(placed_px)
        source = f"{'placement_stale' if stale else 'placement'}:{placed_src}"
        captured_at = rec.get("placed_at")
        if stale:
            _alert_order(
                "ORDER_FILL_STOCK_PRICE_STALE", ticker,
                f"{ticker} {rec.get('action') or rec.get('kind')} filled at "
                f"{fill_at.isoformat()} but its stock price is the placement capture "
                f"from {rec.get('placed_at')} — check the extrinsic split on the execution.",
                data={"order_id": rec.get("order_id"), "stock_price": chosen})
    else:
        chosen, source, captured_at = None, "unavailable", None
        _alert_order(
            "ORDER_FILL_NO_STOCK_PRICE", ticker,
            f"{ticker} {rec.get('action') or rec.get('kind')} filled with NO underlying "
            "price captured — the extrinsic split is unverified. Supply the stock price "
            "at the fill on the execution.",
            data={"order_id": rec.get("order_id")})

    rec["stock_price_at_placement"] = placed_px
    rec["stock_price_at_fill"] = quote_px
    rec["stock_price"] = chosen
    rec["stock_price_source"] = source
    rec["stock_price_captured_at"] = captured_at
    rec["fill_time"] = fill_at.isoformat() if fill_at else None
    return rec


def _ensure_position(state: dict, ticker: str) -> dict:
    p = log.find_position(state, ticker)
    if p:
        return p
    p = {
        "ticker": ticker.upper(),
        "sector": sector_data.sector_for(ticker) or "",
        "entry_date": log.utcnow()[:10],
        "status": "active",
        # Base-leg discriminator (schema v20). None here resolves to LEGACY via
        # position_types.of; the builder's apply() stamps the concrete type
        # (buy_shares -> SHARES, buy_leap -> LEAP_PMCC_LEGACY) on the first leg.
        "position_type": None,
        # Income-profile discriminator (schema v21). JUICE_ENGINE is the CFM
        # default; a DIVIDEND_COMPOUNDER is stamped from the entry payload by
        # _buy_shares. Absence resolves to JUICE_ENGINE (income_profile.of), so the
        # dividend sleeve is entered only by an explicit tag, never by omission.
        "income_profile": income_profile.JUICE_ENGINE,
        "leap": None,
        "leap_legs": [],
        "shares": {"count": 0, "cost_basis_per_share": None, "cap": config.SHARE_CAP,
                   "pct_to_cap": 0, "acquisition_records": []},
        "short_calls": [],
        "kill_switch": {},
        "thesis": {"fundamentals": "", "intact": True},
        "delta_history": [],  # nightly {date, leap_delta} snapshots (delta velocity)
        "planned_exit_dte": config.PLANNED_EXIT_DTE,  # LEAP exit target; burn math keys off this
    }
    state["positions"].append(p)
    return p


def execute(payload: dict, now: datetime | None = None) -> dict:
    """Order flow keeps the FULL retry budget, even though a human is waiting.

    Every other HTTP request runs under the bounded interactive budget (see
    fetch_budget.py) so a dead provider degrades to cached data instead of
    hanging the dashboard. Execution is the one place that trade is wrong: the
    reads here price and verify an order that moves money, and a quote quietly
    served from this morning's cache is worse than an operator waiting. So this
    whole path opts back into patience, deliberately.
    """
    with fetch_budget.patient():
        return _execute(payload, now)


def _execute(payload: dict, now: datetime | None = None) -> dict:
    action = (payload.get("action") or "").strip()
    ticker = (payload.get("ticker") or "").strip().upper()
    if action not in VALID_ACTIONS:
        raise ValueError(f"unknown action '{action}' (expected one of {sorted(VALID_ACTIONS)})")
    if not ticker:
        raise ValueError("ticker is required")

    # Shares-primary migration (schema v20): the LEAP diagonal is read-only legacy.
    # Refuse any NEW LEAP-opening action BEFORE the freeze/gate/price machinery — a
    # retired structure should never reach an order path. Closing/rolling the SHORT
    # leg and closing the LEAP long stay allowed so legacy positions can wind down.
    if config.LEGACY_LEAP_READONLY and action in LEGACY_LEAP_OPEN_ACTIONS:
        raise LegacyLeapBlocked(action)

    # Reconciliation freeze: reject new-risk actions on a position whose state is
    # unverified against the broker (checked BEFORE the account gate so a freeze
    # wins over a gate rejection). Closing actions + adjustments fall through.
    if action in FROZEN_BLOCKED_ACTIONS:
        _enforce_not_frozen(ticker)

    # Compensating adjustment (a reconciliation resolution) — its own path: an
    # immutable execution + a position holding correction, no gate/price capture.
    if action == "adjustment":
        return _adjustment(payload, ticker)

    # Held-share cash dividend — an income booking, not a trade: no gate, no price
    # capture, no order. Recorded as its own event and derived into dividend_ledger.
    if action == "dividend_income":
        return _dividend_income(payload, ticker)

    # Cash-secured put lifecycle (schema v22, Stage 1 — TRACK). Booked BEFORE the
    # execution-window and spread gates deliberately: those gate ORDER PLACEMENT,
    # and none of these three places an order. `put_opened` records a fill that
    # already happened at the broker; `put_assigned` records an event the operator
    # did not choose at all. Gating either on a time-of-day window would refuse to
    # write down something that has already occurred, which is how a state file
    # starts disagreeing with an account.
    #
    # They DO sit after the freeze check above: a position under reconciliation
    # review still accepts a booking that explains the divergence.
    if action in PUT_ACTIONS:
        strike = payload.get("strike")
        contracts = int(payload.get("contracts") or 0)
        stock_price, price_source = _capture_price(
            ticker, payload.get("stock_price"),
            at_order_time=_transmits(action))
        # An ASSIGNMENT is never placed — it is an event the operator did not
        # choose. It books directly whatever the flag says.
        if action == "put_assigned":
            return _put_assigned(payload, ticker, strike, contracts, stock_price)

        # PLACEMENT (Stage 3) — gated three ways, all of which must be true.
        # With the flag off this branch is dead and the behaviour below is
        # byte-identical to Stage 1: a booking of a fill that already happened.
        if (config.CSP_ORDER_PLACEMENT_ENABLED and live_transmit()
                and schwab_api.configured()):
            expiration = _norm_exp(payload.get("expiration"))
            _require_fill_spot(action, ticker, stock_price, price_source)
            _enforce_put_ticket_gates(payload, ticker, strike, expiration, contracts)
            # From here the put uses the EXISTING machinery unchanged: the same
            # market-settle window, the same spread gate, the same resubmission
            # lock, the same place -> poll -> commit lifecycle, the same
            # reconciliation. Nothing on that path is call-specific except the
            # option side, which PUT_ACTIONS decides at the one placement site.
            gate_verdict = _enforce_execution_window(action, ticker, payload,
                                                     _gate_now(now))
            _enforce_spread_quality(ticker, payload, gate_verdict)
            return _place_live(payload, ticker, action, contracts, strike,
                               stock_price, price_source)

        if action == "put_opened":
            return _put_opened(payload, ticker, strike, contracts, stock_price)
        return _put_closed(payload, ticker, strike, contracts, stock_price)

    # A live book that can't reach Schwab must not silently book the order as
    # if it filled — refuse before anything is priced, gated or written.
    if live_transmit() and _is_order(action) and not schwab_api.configured():
        raise BrokerNotConnected(action)

    contracts = int(payload.get("contracts") or 0)
    strike = payload.get("strike")
    # A transmitting session re-quotes the spot NOW rather than trusting the UI's
    # chain snapshot (up to 5 minutes old) — see _capture_price. This is the whole
    # reason for executing from the app instead of the broker: the extrinsic split
    # is only as good as the spot captured at the moment of the order.
    stock_price, price_source = _capture_price(
        ticker, payload.get("stock_price"), at_order_time=_transmits(action))
    # An order that will actually be sent must carry the underlying's price: the
    # fill is booked against it (see _stamp_fill_spot) and the execution log is
    # append-only, so a missing spot here is a permanent hole in the juice ledger.
    if _transmits(action):
        _require_fill_spot(action, ticker, stock_price, price_source)

    # Level 5 gate (Account & Juice) — entry only. A blocking failure stops the
    # entry unless the payload carries an explicit override_reason, which is
    # recorded on the immutable execution (see _buy_leap / _buy_shares). Applies to
    # the atomic open too — it establishes the same LEAP long.
    #
    # SHARES (schema v21): buy_shares was NOT gated before — the tuple below listed
    # only the LEAP-opening actions, so a shares entry reached the book with cash
    # reserve, position limit, capital cap, sector concentration and the
    # earnings-in-cycle block all unenforced, and _buy_shares read an
    # ``_account_gate`` key nothing ever set (its override record logged an empty
    # failed_checks list as a result). Now that shares ARE the active base leg that
    # gap is the whole gate, so buy_shares runs the same gate on a lot basis.
    if action in ("buy_leap", "open_position_atomic"):
        _enforce_account_gate(payload, ticker, contracts)
    elif action in ("buy_shares", "buy_write"):
        import strategy_mode
        _st = log.load_state()
        if strategy_mode.is_index(_st):
            # Index mode: every share purchase names its funding source, and the
            # Martingale guard refuses roll-down intrinsic (index_ledger). Then no
            # position / sector / capital / share caps; whole shares and no margin
            # only (strategy_mode.index_entry_gate).
            import index_ledger
            _px = payload.get("price_per_share")
            _px = float(_px) if _px is not None else (float(stock_price) if stock_price else None)
            try:
                _q = int(payload.get("qty") or payload.get("shares") or 0)
            except (TypeError, ValueError):
                _q = 0
            payload["_funding_source"] = index_ledger.validate_funding_source(
                payload.get("funding_source") or index_ledger.DEFAULT_FUNDING_SOURCE,
                cost=(_px * _q) if (_px and _q) else None, state=_st)
            _stash_and_enforce_gate(
                payload, strategy_mode.index_entry_gate(_st, action, payload, stock_price))
        else:
            _enforce_shares_account_gate(payload, ticker, stock_price)

    if action in ("sell_short", "sell_shares"):
        import strategy_mode
        _cst = log.load_state()
        if strategy_mode.is_index(_cst):
            _enforce_index_coverage(_cst, action, payload, ticker, contracts)

    state = log.load_state()
    position = _ensure_position(state, ticker)

    # Ordering invariant: never close the LONG leg while a short is still open —
    # that leaves a naked short call. A single-leg close_leap is REJECTED (no
    # override) when an open short remains; the operator must exit both legs
    # atomically (close_position_atomic) or close/roll the short first. Legit
    # single-leg closes (short already expired/closed, shares-only) still pass.
    if action == "close_leap" and (position.get("short_calls") or []):
        raise ValueError(
            "Refusing single-leg close_leap while an open short remains — it would "
            "leave a naked short call. Use close_position_atomic to exit both legs "
            "on one ticket, or close/roll the short first.")

    # Coded exit reason (+ typed note for OPERATOR_DISCRETION) — validated here,
    # at the operator-facing boundary, so a bad reason is rejected BEFORE any
    # order is placed. Normalizes payload["exit_reason"]/["exit_note"] in place.
    if action in ("close_leap", "close_position_atomic", "unwind_covered"):
        _validate_exit_reason(payload)

    # Market-settle execution gate (time-of-day order discipline) — the single
    # shared checkpoint every placement traverses (supervised approval today, the
    # future-automation switch tomorrow). Cancels never reach here; adjustments
    # returned above. Runs BEFORE any order is staged/placed. The independent
    # spread-quality gate runs second, informed by the window verdict (a genuine
    # gap-emergency exit is informed of a wide spread but never blocked by it).
    _gate_verdict = _enforce_execution_window(action, ticker, payload, _gate_now(now))
    _enforce_spread_quality(ticker, payload, _gate_verdict)

    # Persist the shell position before recording the fill — on a FRESH copy.
    # ``state`` above was loaded before the execution-window / spread gates, which
    # fetch from the broker; saving that copy here would overwrite anything
    # written to the store in the meantime (another order's fill, a reconciliation
    # report).
    log.mutate_state(lambda s: _ensure_position(s, ticker))

    mode = "live" if live_transmit() else "logged"

    if action == "open_position_atomic":
        return _open_position_atomic(payload, ticker, contracts, stock_price, mode, price_source)
    if action == "roll_short":
        return _roll_short(payload, ticker, contracts, stock_price, mode, price_source)
    if action == "roll_leap":
        return _roll_leap(payload, ticker, stock_price, mode, price_source)
    if action == "close_position_atomic":
        return _close_position_atomic(payload, ticker, stock_price, mode, price_source)
    if action == "close_shares_assigned":
        return _commit_assignment(payload, ticker, strike, contracts, stock_price, mode, price_source)

    if action in COVERED_ACTIONS:
        return _covered(payload, ticker, action, stock_price, mode, price_source)

    # Shares base actions. Placement is gated on EQUITY_ORDER_PLACEMENT_ENABLED
    # (default false); with the flag off they book as the logged path exactly as
    # before, previewing the order for inspection but transmitting nothing.
    if action in EQUITY_ACTIONS:
        if (config.EQUITY_ORDER_PLACEMENT_ENABLED and mode == "live"
                and schwab_api.configured()):
            return _place_equity_live(payload, ticker, action, contracts,
                                      stock_price, price_source)
        return _commit_shares(payload, ticker, action, contracts, strike, stock_price, price_source, mode)

    # Live single-leg orders go to the broker and resolve asynchronously (place ->
    # poll -> fill/cancel); they're committed to state only once they actually
    # fill. Everything else (paper, or live without Schwab configured) commits
    # immediately as the honest logged path.
    if mode == "live" and schwab_api.configured():
        return _place_live(payload, ticker, action, contracts, strike, stock_price, price_source)
    return _commit(payload, ticker, action, contracts, strike, stock_price, price_source, mode)


def _enforce_not_frozen(ticker: str) -> None:
    """Raise PositionFrozenError if the ticker's position is frozen for review."""
    state = log.load_state()
    p = log.find_position(state, ticker)
    if p and p.get("needs_review"):
        raise PositionFrozenError(ticker, p.get("review"))


# ---------------------------------------------------------------------------
# Reconciliation resolution paths (compensating adjustment / expiry booking / ack)
# ---------------------------------------------------------------------------
def _strike_eq(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-6
    except (TypeError, ValueError):
        return False


def _adjustable_option_leg(position: dict, strike) -> bool:
    """True when an OPTION adjustment at ``strike`` has an existing leg to act
    on (a short call matched by strike, or — when strike is None — any LEAP).
    An adjustment can only correct a leg the position already tracks; it can
    never invent one, so a broker leg state has ZERO record of (an
    UNEXPECTED_AT_BROKER diff with no matching position leg) is not this
    tool's job — that is what ``rebuild_position_from_broker`` is for."""
    for sc in position.get("short_calls") or []:
        if strike is not None and _strike_eq(sc.get("strike"), strike):
            return True
    legs = log.leap_legs(position)
    return any(strike is None or _strike_eq(l.get("strike"), strike) for l in legs)


def _apply_adjustment(position: dict, itype: str, strike, qty_delta: int) -> None:
    """Apply a compensating quantity_delta (signed) to the identified leg. This
    is the operator committing truth forward — never auto-correction. The
    caller (``_adjustment``) has already verified a target leg exists."""
    if itype == "EQUITY":
        shares = position.setdefault("shares", {"count": 0, "cap": config.SHARE_CAP})
        new_count = int(shares.get("count") or 0) + qty_delta
        shares["count"] = new_count
        # Mirror _reduce_shares: a compensating adjustment that empties the
        # shares with no option legs left closes the position too. Without
        # this, correcting a shares diff to zero left the position "open"
        # forever with nothing left to close it — the position kept showing
        # in the app even after the divergence itself was fixed.
        if (new_count == 0 and not log.leap_legs(position)
                and not (position.get("short_calls") or [])):
            position["status"] = "closed"
        return
    if itype == "OPTION":
        # A short call is stored with a positive contract count but is SHORT, so
        # its signed quantity is -contracts; applying the delta toward zero closes
        # it. Match a short by strike first, else fall to the LEAP (long call).
        for sc in list(position.get("short_calls") or []):
            if strike is not None and _strike_eq(sc.get("strike"), strike):
                new_signed = -int(sc.get("contracts") or 0) + qty_delta
                if new_signed >= 0:
                    position["short_calls"] = [x for x in position["short_calls"] if x is not sc]
                else:
                    sc["contracts"] = -new_signed
                return
        legs = log.leap_legs(position)
        leap = next((l for l in legs if strike is None or _strike_eq(l.get("strike"), strike)), None)
        if leap is not None:
            new = int(leap.get("contracts") or 0) + qty_delta
            if new <= 0:
                legs.remove(leap)
                position["leap_legs"] = legs
                position["leap"] = legs[0] if legs else None
                shares = position.get("shares") or {}
                if not legs and not position.get("short_calls") and int(shares.get("count") or 0) == 0:
                    position["status"] = "closed"
            else:
                leap["contracts"] = new
            return
    # Unreachable given the caller's pre-check, but never silently invent a leg.
    raise ValueError(f"adjustment found no {itype} leg at strike {strike!r} to correct")


def _adjustment(payload: dict, ticker: str) -> dict:
    """Record a compensating ``adjustment`` execution (append-only) and apply the
    holding correction. Required fields: instrument_type, quantity_delta, reason.
    An optional linked_diff_id ties it to the reconciliation diff it resolves (and
    marks that diff resolved, lifting the freeze once the position is clean)."""
    import reconcile

    itype = (payload.get("instrument_type") or "").upper()
    qty_delta = payload.get("quantity_delta")
    reason = (payload.get("reason") or "").strip()
    if qty_delta is None:
        raise ValueError("adjustment requires quantity_delta (signed)")
    if not reason:
        raise ValueError("adjustment requires a typed reason")
    if itype not in ("EQUITY", "OPTION"):
        raise ValueError("adjustment requires instrument_type EQUITY or OPTION")
    qty_delta = int(round(float(qty_delta)))
    strike = payload.get("strike")
    price = payload.get("price")
    linked = payload.get("linked_diff_id")

    # Validate BEFORE appending the immutable execution record: an adjustment
    # only corrects a leg the position already tracks (toward zero). A broker
    # leg state has no record of at all (an UNEXPECTED_AT_BROKER diff with
    # nothing to match) can't be created this way — silently marking such a
    # diff "resolved" without actually adding the leg would leave real broker
    # risk untracked. Refuse up front rather than leave an orphan log entry
    # that claims a correction which never touched the position.
    state = log.load_state()
    position = log.find_position(state, ticker)
    if position is None:
        raise ValueError(f"no {ticker} position in state to adjust — for a leg the "
                         "broker holds that state has no record of at all, use "
                         "reconcile/rebuild-position instead of an adjustment")
    if itype == "OPTION" and not _adjustable_option_leg(position, strike):
        raise ValueError(f"no existing {ticker} OPTION leg at strike {strike!r} to adjust — "
                         "an adjustment can only correct a leg already tracked; a leg the "
                         "broker holds that state doesn't track needs reconcile/rebuild-position, "
                         "not an adjustment")

    mode = "live" if live_transmit() else "logged"
    execution = {
        "ticker": ticker, "action": "adjustment",
        "instrument": payload.get("instrument"), "instrument_type": itype,
        "strike": strike, "quantity_delta": qty_delta,
        "price": float(price) if price is not None else None,
        "reason": reason, "linked_diff_id": linked, "mode": mode,
    }
    stored = log.append_execution(execution)

    state = log.load_state()
    position = log.find_position(state, ticker)
    if position is not None:
        _apply_adjustment(position, itype, strike, qty_delta)
    if linked:
        try:
            reconcile.mark_diff_resolved(state, linked, "adjustment",
                                         {"execution_id": stored["id"]})
        except ValueError:
            pass  # diff already rolled off the latest report — the execution still stands
    log.recompute_derived(state)
    log.save_state(state)
    return {"success": True, "status": "adjusted", "execution_id": stored["id"],
            "timestamp": stored["date"], "mode": mode, "execution": stored}


def resolve_expiry(diff_id: str) -> dict:
    """One-click resolution for an EXPIRED_WORTHLESS_PENDING diff: book a
    close_short at $0.00 with reason ``expired_worthless``, timestamped to the
    expiry date, and clear the diff. Append-only — history is corrected forward."""
    import reconcile

    state = log.load_state()
    _report, diff = reconcile._find_diff(state, diff_id)
    if diff is None:
        raise ValueError(f"unknown diff id {diff_id!r} in the latest reconciliation report")
    if diff["classification"] != reconcile.EXPIRED_WORTHLESS_PENDING:
        raise ValueError(
            f"resolve_expiry only applies to EXPIRED_WORTHLESS_PENDING diffs "
            f"(diff {diff_id} is {diff['classification']}); use an adjustment instead")
    ticker = diff["ticker"]
    strike = diff["strike"]
    contracts = abs(int(diff.get("expected_qty") or 0))
    expiry = diff.get("expiry")
    stock_price = diff.get("expiry_close")

    close_payload = {"ticker": ticker, "strike": strike, "contracts": contracts,
                     "close_price_per_share": 0.0, "stock_price": stock_price}
    execution, apply = _close_short(close_payload, ticker, strike, contracts, stock_price)
    execution["mode"] = "live" if live_transmit() else "logged"
    execution["reason"] = "expired_worthless"
    # Where the close's stock price came from: the cached close on expiry day
    # (the diff carries it) — the instant this contract stopped trading.
    execution["stock_price_source"] = "expiry_close" if stock_price is not None else "unavailable"
    execution["linked_diff_id"] = diff_id
    if expiry:
        execution["date"] = f"{str(expiry)[:10]}T20:00:00Z"  # timestamp to expiry day
    stored = log.append_execution(execution)

    state = log.load_state()
    position = log.find_position(state, ticker)
    if position is not None:
        apply(position)
    reconcile.mark_diff_resolved(state, diff_id, "resolve_expiry", {"execution_id": stored["id"]})
    log.recompute_derived(state)
    log.save_state(state)
    return {"success": True, "status": "resolved", "execution_id": stored["id"],
            "timestamp": stored["date"], "diff_id": diff_id, "execution": stored}


def record_called_away(diff_id: str, strike=None, expiration: str | None = None) -> dict:
    """One-click resolution for a covered call that was ASSIGNED: shares reduced at the
    broker (an EQUITY share-reduction diff) means the owned shares were delivered at the
    short call's strike. Books the same two records a manual called-away does
    (``_commit_assignment``: the short call dropped with the full premium kept, then the
    CALLED_AWAY share sale at the strike with realized P&L against the lot basis), dated
    to the expiration, and clears the share diff plus the call's own MISSING diff.

    Operator-initiated only — never auto-booked [NO_AUTO_REMEDIATION]. The short call
    is read from that report's call diff for the ticker; ``strike`` / ``expiration`` pick
    it when more than one candidate exists. Direct commit (not ``execute``), like
    ``resolve_expiry``, so it works while the position is frozen — which is exactly the
    state a share-count mismatch puts it in."""
    import reconcile

    state = log.load_state()
    report, diff = reconcile._find_diff(state, diff_id)
    if diff is None:
        raise ValueError(f"unknown diff id {diff_id!r} in the latest reconciliation report")
    if diff.get("instrument_type") != reconcile.EQUITY or not reconcile._is_share_reduction(diff):
        raise ValueError(
            f"record_called_away only applies to a share-reduction diff on an EQUITY line "
            f"(diff {diff_id} is {diff.get('classification')} on {diff.get('instrument_type')}); "
            "use an adjustment instead")
    if diff.get("resolution"):
        # A second click (or a retry) must never book the delivery twice.
        raise ValueError(f"diff {diff_id} is already {diff['resolution'].get('status', 'resolved')}")
    ticker = diff["ticker"]
    gone = int(round(float(diff.get("expected_qty") or 0) - float(diff.get("broker_qty") or 0)))
    lot = int(config.SHARES_PER_LOT)
    if gone <= 0 or gone % lot:
        raise ValueError(f"{gone} shares left the account — not a whole number of {lot}-share "
                         "call lots; resolve it with an adjustment instead")
    contracts = gone // lot
    held = int(((log.find_position(state, ticker) or {}).get("shares") or {}).get("count") or 0)
    if held < gone:
        raise ValueError(f"the book holds only {held} {ticker} shares, fewer than the {gone} that "
                         "left the account — correct the share count first")

    # The call that was assigned: this report's call diffs for the ticker (missing at the
    # broker, or reduced), narrowed by the operator's strike / expiration when given.
    cands = [d for d in (report.get("diffs") or [])
             if d.get("ticker") == ticker and d.get("instrument_type") == reconcile.OPTION
             and d.get("put_call") == reconcile.CALL
             and d.get("classification") in (reconcile.MISSING_AT_BROKER, reconcile.QUANTITY_MISMATCH)]
    if strike is not None:
        cands = [d for d in cands if _strike_eq(d.get("strike"), strike)]
    if expiration:
        cands = [d for d in cands if str(d.get("expiry") or "")[:10] == str(expiration)[:10]]
    call = cands[0] if len(cands) == 1 else None
    if call is not None:
        use_strike, use_exp = call.get("strike"), call.get("expiry")
    else:
        position = log.find_position(state, ticker)
        shorts = [sc for sc in ((position or {}).get("short_calls") or [])
                  if (strike is None or _strike_eq(sc.get("strike"), strike))
                  and (not expiration or str(sc.get("expiration") or "")[:10] == str(expiration)[:10])]
        if len(shorts) != 1:
            raise ValueError("can't tell which short call was assigned — pass the strike (and "
                             "expiration) of the call that was called away")
        use_strike, use_exp = shorts[0].get("strike"), shorts[0].get("expiration")
    if use_strike is None:
        raise ValueError("the assigned call's strike is unknown — pass it explicitly")

    day = str(use_exp or log.utcnow())[:10]
    payload = {"date": f"{day}T20:00:00Z"}
    stock_price = (call or {}).get("expiry_close")
    mode = "live" if live_transmit() else "logged"
    res = _commit_assignment(payload, ticker, use_strike, contracts, stock_price, mode,
                             "reconciliation")

    state = log.load_state()
    for d in [diff] + cands[:1]:
        try:
            reconcile.mark_diff_resolved(state, d["id"], "record_called_away",
                                         {"execution_ids": res.get("execution_ids")})
        except ValueError:
            pass            # rolled off the latest report — the booking still stands
    log.recompute_derived(state)
    log.save_state(state)
    _heal_positions([ticker])
    return {"success": True, "status": "resolved", "ticker": ticker, "strike": use_strike,
            "contracts": contracts, "shares": gone, "execution_ids": res.get("execution_ids"),
            "realized_pnl": res.get("realized_pnl"), "diff_id": diff_id}


def adopt_broker_trade(proposal_id: str, stock_price=None) -> dict:
    """Adopt one out-of-band broker trade (a transaction-ingestion proposal) into
    state.json (spec §4, Option B). Human-gated: the operator confirms the
    proposal; the app never auto-books it (NO_AUTO_REMEDIATION).

    Every economic field (contracts, per-share fill price, expiry/strike) is taken
    VERBATIM from the broker transaction record (INGESTION_IS_GROUND_TRUTH) — this
    function synthesizes nothing but the intrinsic/extrinsic split (which needs an
    underlying price; a cached close for the trade day is used when available, else
    the split degrades to all-extrinsic without inventing a market datum). Each
    ingested leg is appended as an immutable execution tagged ``source:
    broker_manual`` + its Schwab ``transaction_id``, and the matching position
    mutation is applied through the SAME builders the app's own fills use. The
    transaction ids are then recorded in the dedupe ledger so re-running ingestion
    never re-books them.
    """
    import transaction_ingest as ingest

    state = log.load_state()
    proposals = (state.get("ingestion") or {}).get("proposals") or []
    proposal = next((p for p in proposals if p.get("proposal_id") == proposal_id), None)
    if proposal is None:
        raise ValueError(f"unknown or already-adopted ingestion proposal {proposal_id!r}")

    ticker = proposal.get("ticker")
    if not ticker:
        raise ValueError(f"proposal {proposal_id} has no resolvable underlying — cannot adopt")
    legs = proposal.get("legs") or []

    # One broker fill, one book: refuse a trade another book already holds
    # (CONFIRMED LIVE — one account's trades were adopted into another's book).
    import cross_book
    elsewhere = cross_book.held_elsewhere(
        list(proposal.get("transaction_ids") or []) + [l.get("transaction_id") for l in legs],
        proposal.get("order_id"))
    if elsewhere:
        raise ValueError(
            f"proposal {proposal_id} is already booked in {elsewhere['label']} "
            f"({elsewhere['broker_id'].replace(':', ' ')}, {', '.join(elsewhere['execution_ids'])}) — "
            "a broker trade belongs to exactly one account. Check each book's Schwab "
            "account number in Settings → Accounts.")

    # Where the stock price for the extrinsic split comes from, in order: the
    # operator's number; the app's own order journal when this "out-of-band"
    # order was in fact placed from the app (its fill got lost from the store,
    # not from the journal); else the cached close for the trade day.
    spot_source = "supplied" if stock_price is not None else None
    if stock_price is None and proposal.get("order_id"):
        journal = log.order_journal_lookup(str(proposal["order_id"]))
        if journal and journal.get("stock_price") is not None:
            stock_price = float(journal["stock_price"])
            spot_source = f"order_journal:{journal.get('stock_price_source') or 'app'}"

    # Defense-in-depth against the duplicate-leg defect: state may have changed
    # since the proposal was surfaced (a matching fill got booked, or the operator
    # already reconciled). If every leg now corresponds to an execution the app
    # already holds, this proposal is stale — refuse rather than double-book, and
    # point at reconciliation (the broker-verified correction path).
    if ingest._group_already_booked(legs, ingest.existing_execution_keys(state)):
        # Drop the stale proposal so it stops being offered.
        ing = state.setdefault("ingestion", {"last": None, "proposals": []})
        ing["proposals"] = [p for p in (ing.get("proposals") or [])
                            if p.get("proposal_id") != proposal_id]
        for tid in {t for leg in legs for t in ([leg.get("transaction_id")] if leg.get("transaction_id") else [])}:
            ingest.record_ingested(state, tid, source=ingest.SOURCE_APP,
                                   order_id=proposal.get("order_id"))
        log.save_state(state)
        raise ValueError(
            f"proposal {proposal_id} is already booked in state — refusing to duplicate it. "
            "Run reconciliation to verify against the broker.")
    # Put legs are the CSP flywheel's and are booked by its own lifecycle; this
    # path only knows calls, LEAPs and shares, and used to book a sold put as a
    # short CALL. Refuse rather than mislabel it.
    if any(l.get("asset_type") == "OPTION" and l.get("put_call") == ingest.reconcile.PUT for l in legs):
        raise ValueError(
            f"proposal {proposal_id} is a PUT trade — puts aren't adopted here (this path would book "
            "it as a covered call). If the app placed it, it's already in your log; otherwise log it "
            "from the Farm's Seed bed.")
    # A multi-leg out-of-band order (e.g. a manual roll) is booked as one linked
    # logical action so it lands in the roll ledger like an atomic roll.
    roll_group_id = _next_roll_id(state) if len(legs) > 1 else None

    # Close legs first so a roll's replacement short can recover the extrinsic it
    # is replacing before the old leg is dropped (mirrors the atomic-roll order).
    ordered = sorted(legs, key=lambda l: 0 if _leg_is_close(l) else 1)
    stored_ids: list[str] = []
    txn_ids: list[str] = []
    for leg in ordered:
        action = _adopt_action_for_leg(leg)
        if action is None:
            continue  # equity/assignment legs are surfaced but booked via adjustment, not here
        payload = _adopt_payload_for_leg(leg, ticker, action, stock_price, roll_group_id, proposal)
        strike = payload.get("strike")
        contracts = int(payload.get("contracts") or 0)
        px = payload.get("stock_price")
        execution, position_update = _build_leg(payload, ticker, action, strike, contracts, px)
        execution["mode"] = "live"  # it happened at the REAL account (just not app-transmitted)
        # CONFIRMED LIVE: none of the _build_leg builders set "date" — they're
        # normally called at the moment of a real fill, where log.append_
        # execution's setdefault("date", utcnow()) is exactly right. Adoption
        # is the opposite case: the trade happened whenever the BROKER filled
        # it, days or weeks before the operator gets around to adopting it.
        # Leaving this unset stamped every adopted execution with today's date
        # — silently misattributing its juice to today's per-week/per-month
        # bucket instead of the real one it happened in (logging_handler.
        # bucket_datetime reads this same "date" field for both the theta
        # ledger and Payouts). The broker's own transaction time is right
        # here on the proposal.
        execution["date"] = proposal.get("time") or log.utcnow()
        execution["price_source"] = "broker_transaction"
        execution["fill_assumption"] = "broker"
        execution["source"] = ingest.SOURCE_BROKER_MANUAL
        execution["transaction_id"] = leg.get("transaction_id")
        execution["broker_order_id"] = proposal.get("order_id")
        execution["stock_price_source"] = (
            spot_source or ("cached_close" if px is not None else "unavailable"))
        # Stamp the expiry on the adopted execution (the short builders don't carry
        # it) so a later reversal / reconcile can match the exact leg.
        if payload.get("expiration") and not execution.get("expiration"):
            execution["expiration"] = payload["expiration"]
        _stamp_roll_linkage(execution, payload)
        stored = log.append_execution(execution)
        stored_ids.append(stored["id"])
        if leg.get("transaction_id"):
            txn_ids.append(leg["transaction_id"])

        state = log.load_state()
        position = _ensure_position(state, ticker)
        position_update(position)
        # An adopted close/sell can be the leg that empties a position (e.g.
        # the final sell_shares of a full exit) — same cleanup _commit already
        # does after every normal fill, so adoption doesn't leave a stale
        # empty shell on the Positions tab needing a manual "clear" afterward.
        _close_if_empty(position)
        log.recompute_derived(state)
        log.save_state(state)

    # Record the dedupe ledger + drop the adopted proposal, then re-run reconcile
    # freeze evaluation (adoption may clear or reveal a divergence).
    state = log.load_state()
    for tid in txn_ids:
        ingest.record_ingested(state, tid, source=ingest.SOURCE_BROKER_MANUAL,
                               order_id=proposal.get("order_id"),
                               execution_ids=stored_ids, proposal_id=proposal_id)
    ing = state.setdefault("ingestion", {"last": None, "proposals": []})
    ing["proposals"] = [p for p in (ing.get("proposals") or [])
                        if p.get("proposal_id") != proposal_id]
    log.save_state(state)
    _heal_positions([ticker])
    return {"success": True, "status": "adopted", "proposal_id": proposal_id,
            "stock_price": stock_price, "stock_price_source": spot_source,
            "execution_ids": stored_ids, "transaction_ids": txn_ids,
            "source": ingest.SOURCE_BROKER_MANUAL}


def _leg_is_close(leg: dict) -> bool:
    eff = (leg.get("position_effect") or "").upper()
    if eff == "CLOSING":
        return True
    if eff == "OPENING":
        return False
    return (leg.get("amount") or 0) > 0  # BUY (positive) with no effect -> treat as a close (buyback)


def _adopt_action_for_leg(leg: dict):
    """Map one broker leg to an app action, or None for a leg not booked here.

    CONFIRMED LIVE (2026-09-24): this used to return None for every non-OPTION
    leg — a plain share buy/sell was "surfaced but booked via adjustment, not
    here," except nothing else ever booked it either (an adjustment needs a
    reconciliation diff to attach to, which a same-value transaction never
    creates). Adopting an equity-only proposal silently created ZERO
    executions while the proposal still dropped off the list and the call
    still returned success=True — a real out-of-band share sale, with its
    real price already captured by ingestion, vanished exactly like it was
    never adopted at all. Shares-primary (CLAUDE.md) means a plain buy_shares/
    sell_shares leg is exactly as real a fill as an option leg; it gets the
    same treatment."""
    if leg.get("asset_type") == "EQUITY":
        return "buy_shares" if (leg.get("amount") or 0) > 0 else "sell_shares"
    if leg.get("asset_type") != "OPTION":
        return None
    buying = (leg.get("amount") or 0) > 0
    if _leg_is_close(leg):
        return "close_short" if buying else "close_leap"
    return "buy_leap" if buying else "sell_short"


def _adopt_payload_for_leg(leg, ticker, action, stock_price, roll_group_id, proposal) -> dict:
    """Build the commit payload for one adopted broker leg, economics verbatim
    from the broker record. ``price`` is per-share for options; buy_leap/close_leap
    store per-contract dollars, so those are ×100."""
    import reconcile
    contracts = int(abs(leg.get("amount") or 0))
    price = float(leg.get("price") or 0)
    strike = leg.get("strike")
    expiry = leg.get("expiry")
    if action in ("buy_shares", "sell_shares"):
        # A share leg's fill price IS the underlying price at that moment —
        # no intrinsic/extrinsic split to derive, unlike an option leg.
        qty = int(abs(leg.get("amount") or 0))
        total = abs(float(leg.get("cost") or 0)) or price * qty
        return {"ticker": ticker, "qty": qty, "price_per_share": price,
               "execution_total": round(total, 2), "stock_price": price}
    # Best-effort underlying price for the intrinsic/extrinsic split (no new
    # provider call): a cached close for the trade day, else the caller-supplied
    # value, else None. Never hand-entered.
    px = stock_price
    if px is None and expiry:
        try:
            px = reconcile.cached_close_on(ticker, str(leg.get("time") or "")[:10])
        except Exception:  # noqa: BLE001
            px = None
    payload: dict = {"ticker": ticker, "strike": strike, "contracts": contracts,
                     "expiration": expiry, "stock_price": px}
    if action == "sell_short":
        payload["premium_per_share"] = price
    elif action == "close_short":
        payload["close_price_per_share"] = price
    elif action == "buy_leap":
        payload["execution_price"] = round(units.leap_per_contract(price), 2)
    elif action == "close_leap":
        payload["close_price"] = round(units.leap_per_contract(price), 2)
        payload["exit_reason"] = "OPERATOR_DISCRETION"
        payload["exit_note"] = "adopted out-of-band broker close (transaction ingestion)"
    if roll_group_id is not None:
        payload["roll_group_id"] = roll_group_id
        payload["roll_leg"] = "close" if _leg_is_close(leg) else "open"
        payload["roll_reason"] = "broker_manual_roll"
    return payload


def derive_stock_price_from_call(strike, premium_per_share, extrinsic_per_share) -> float:
    """Back out the underlying price from a call's premium + extrinsic (spec: a
    manual roll where the operator captured the new leg's premium and extrinsic).

    premium = intrinsic + extrinsic, intrinsic = max(stock − strike, 0). So
    intrinsic = premium − extrinsic and, when that is positive (the call was ITM),
    stock = strike + intrinsic. An at/out-of-the-money call (intrinsic ≈ 0) can't
    pin the underlying above the strike — it returns the strike as the best lower
    bound (the caller is warned)."""
    intrinsic = max(float(premium_per_share) - float(extrinsic_per_share), 0.0)
    return round(float(strike) + intrinsic, 4)


def record_manual_roll(ticker: str, from_strike, buyback_per_share, to_strike,
                       premium_per_share, stock_price, *, to_expiration=None,
                       from_expiration=None, from_contracts: int = 1, to_contracts: int = 1,
                       from_diff_id: str | None = None, to_diff_id: str | None = None,
                       reason: str | None = None, when: str | None = None) -> dict:
    """Record an already-executed out-of-band roll (buy-to-close ``from_strike`` +
    sell-to-open ``to_strike``) into state, economics from the operator's captured
    fills + the roll-time underlying price. The builders compute BOTH legs'
    extrinsic from ``stock_price`` (extrinsic = fill − max(stock − strike, 0)), so
    nothing is hand-entered beyond the fills you saw at the broker. Booked as one
    linked roll, tagged ``source: broker_manual``, mode ``live`` (it happened at the
    real account) but NEVER transmitted. Optionally clears the reconcile diffs it
    resolves.

    ``when`` is the ROLL'S OWN real broker date (e.g. "2026-09-16"), not today —
    CONFIRMED LIVE alongside the identical gap in adopt_broker_trade: leaving it
    unset falls back to log.append_execution's setdefault("date", utcnow()), so
    a roll recorded today for something that happened weeks ago would otherwise
    silently misattribute its juice to today's per-week bucket. Defaults to
    today only when the roll genuinely happened just now."""
    import reconcile
    import transaction_ingest as ingest

    if stock_price is None:
        raise ValueError("stock_price is required (derive it from the new leg via "
                         "derive_stock_price_from_call, or read it off the broker)")
    state = log.load_state()
    roll_group_id = _next_roll_id(state)
    reason = (reason or f"manual (out-of-band) roll {from_strike}->{to_strike} recorded from broker fills").strip()

    legs = [
        ("close_short", {"ticker": ticker, "strike": from_strike, "contracts": int(from_contracts),
                         "close_price_per_share": float(buyback_per_share), "stock_price": float(stock_price),
                         "expiration": from_expiration, "roll_group_id": roll_group_id,
                         "roll_leg": "close", "roll_reason": "broker_manual_roll"}),
        ("sell_short", {"ticker": ticker, "strike": to_strike, "contracts": int(to_contracts),
                        "premium_per_share": float(premium_per_share), "stock_price": float(stock_price),
                        "expiration": to_expiration, "roll_group_id": roll_group_id,
                        "roll_leg": "open", "roll_reason": "broker_manual_roll"}),
    ]
    stored_ids: list[str] = []
    for action, payload in legs:  # close first so the open can't be dropped by the close
        execution, apply = _build_leg(payload, ticker, action, payload["strike"],
                                      payload["contracts"], payload["stock_price"])
        execution["mode"] = "live"
        if when:
            execution["date"] = when
        execution["price_source"] = "broker_manual_roll"
        execution["fill_assumption"] = "broker"
        execution["source"] = ingest.SOURCE_BROKER_MANUAL
        execution["reason"] = reason
        _stamp_roll_linkage(execution, payload)
        stored = log.append_execution(execution)
        stored_ids.append(stored["id"])
        state = log.load_state()
        position = _ensure_position(state, ticker)
        apply(position)
        log.recompute_derived(state)
        log.save_state(state)

    # Clear the reconcile diffs this roll resolves (if the caller linked them).
    state = log.load_state()
    for diff_id, exec_id in ((from_diff_id, stored_ids[0]), (to_diff_id, stored_ids[-1])):
        if diff_id:
            try:
                reconcile.mark_diff_resolved(state, diff_id, "manual_roll", {"execution_id": exec_id})
            except ValueError:
                pass
    log.save_state(state)
    return {"success": True, "status": "recorded", "roll_group_id": roll_group_id,
            "execution_ids": stored_ids, "stock_price": float(stock_price)}


def rebuild_position_from_broker(ticker: str, broker_legs: list | None = None,
                                 legs: list | None = None, dry_run: bool = False,
                                 reason: str | None = None,
                                 diff_ids: list | None = None) -> dict:
    """Reconciliation repair: REPLACE a position's derived short_calls + leap_legs
    with the broker's actual holdings (ground truth), restoring each leg's
    economics (entry extrinsic / cost basis) from the immutable execution log —
    matched by strike and, when two legs share a strike, by nearest trade price
    (e.g. two 179 weeklies at 5.10 vs 9.45). This is the clean way out of an
    accumulated tangle: instead of stacking more adjustments, set the legs to what
    the broker holds and pull the real economics back from the log. Append-only
    ``position_rebuild`` marker for audit; derived ledgers then recompute.

    ``broker_legs`` may be supplied (offline tests / a captured view); otherwise
    the live broker positions are fetched for ``ticker``. ``diff_ids`` (confirm
    step only) marks the named reconciliation diffs resolved once the rebuilt
    legs are saved — since a rebuild replaces the whole leg set (rather than a
    single compensating quantity_delta) it doesn't correspond to one linked
    diff the way ``adjustment`` does, so the caller names every diff it clears."""
    import reconcile

    ticker = (ticker or "").upper()
    state = log.load_state()
    position = log.find_position(state, ticker)
    if position is None:
        raise ValueError(f"no {ticker} position in state to rebuild")

    # 1) Determine the proposed legs — either the operator's edited legs (confirm
    #    step, authoritative) or a proposal computed from broker truth + the log.
    if legs is not None:
        proposal = [dict(s) for s in legs]
    else:
        if broker_legs is None:
            demo = config.demo_enabled()
            accounts = reconcile._demo_broker_accounts() if demo else reconcile.data_handler_client_accounts()
            # Scope to THIS book's own bound Schwab account, exactly like
            # run_reconciliation does — parse_broker_positions with no account
            # number reads the FIRST node in the login's response, which on a
            # multi-account login can be a DIFFERENT account than the one this
            # book trades. Hit live: a rebuild on one book pulled a sibling
            # account's leg (a different strike entirely) instead of this
            # book's own position.
            account_number = None if demo else schwab_api.bound_account_number()
            broker_legs = [i for i in reconcile.parse_broker_positions(accounts, account_number)
                           if (i.get("underlying") or "").upper() == ticker]
        if not broker_legs and not diff_ids:
            # No diff_ids means this is exploratory (an operator browsing a dry
            # run, not resolving a specific diff the report already confirmed) —
            # fail closed rather than risk an empty result from a broker/network
            # glitch reading as "broker holds nothing, wipe the position." With
            # diff_ids the caller already has a reconciliation report saying the
            # broker holds nothing for this ticker; an empty proposal here is the
            # correct rebuild (fully closed at the broker), not a data problem.
            raise ValueError(f"broker holds no {ticker} legs — nothing to rebuild "
                             "(if you expected legs, confirm Schwab is connected)")
        proposal = []
        for leg in broker_legs:
            if leg["instrument_type"] != reconcile.OPTION:
                continue  # equity/assignment handled separately; never invented here
            strike = leg["strike"]
            qty = int(round(float(leg["quantity"])))
            expiry = leg.get("expiry")
            avg = leg.get("avg_price")
            if qty < 0:  # short call
                econ = _match_short_econ(state, ticker, strike, avg)
                premium = float(avg) if avg is not None else econ["premium_per_share"]
                entry_price = econ.get("stock_price")
                proposal.append({"leg_type": "short", "strike": strike, "contracts": abs(qty),
                                 "expiration": expiry, "premium_per_share": round(premium, 4),
                                 "entry_price": entry_price,
                                 "entry_extrinsic_per_share": _short_extrinsic(premium, entry_price, strike),
                                 "econ_source": econ.get("source")})
            elif qty > 0:  # long call (LEAP)
                econ = _match_leap_econ(state, ticker, strike, avg)
                cost_pc = units.leap_per_contract(avg) if avg is not None else econ["price_per_contract"]
                entry_price = econ.get("stock_price")
                proposal.append({"leg_type": "leap", "strike": strike, "contracts": qty,
                                 "expiration": expiry, "cost_per_contract": round(cost_pc, 2),
                                 "entry_price": entry_price,
                                 "extrinsic_per_contract": _leap_extrinsic_pc(cost_pc, entry_price, strike),
                                 "econ_source": econ.get("source")})

        # With no entry price, _short_extrinsic / _leap_extrinsic_pc can't split
        # premium from intrinsic and silently degrade to "the whole premium is
        # extrinsic" — badly overstating it for anything sold/bought in-the-money.
        # That's a fine ASSUMPTION to show an operator reviewing a dry run (who
        # can supply the real entry price before confirming), but the auto,
        # one-shot path (``legs`` not supplied, straight to a write — the
        # "Schwab is correct" button) has no review step, so it must never save
        # a silently-inflated number: refuse and point at the reviewable path.
        if not dry_run:
            unresolved = [f"{s['leg_type']} {s['strike']}" for s in proposal
                         if s.get("entry_price") in (None, "")]
            if unresolved:
                raise ValueError(
                    f"can't one-shot rebuild {ticker} — no confident entry price in the log for: "
                    + ", ".join(unresolved) + "; without it, extrinsic can't be split from intrinsic and "
                    "would be overstated for any leg sold/bought in-the-money. Use \"Show advanced\" "
                    "instead — it lets you review and set the entry price before saving.")

    # 2) Dry run: return the proposal for the operator to review/correct (e.g. an
    #    entry extrinsic the log recorded wrong). NOTHING is written.
    if dry_run:
        return {"success": True, "status": "proposed", "ticker": ticker, "legs": proposal}

    # 3) Confirm: build the stored legs from the (possibly edited) proposal.
    new_shorts, new_leaps = [], []
    for s in proposal:
        c = int(s.get("contracts") or 0)
        if not c:
            continue
        entry_price = s.get("entry_price")
        if s.get("leg_type") == "short":
            prem = float(s.get("premium_per_share") or 0)
            # Extrinsic is COMPUTED from the total premium and the entry price
            # (premium − intrinsic), the same way the app's builders derive it; a
            # directly-supplied extrinsic is used only when no entry price is given.
            ext = (_short_extrinsic(prem, entry_price, s["strike"])
                   if entry_price not in (None, "") else float(s.get("entry_extrinsic_per_share") or 0))
            new_shorts.append({
                "strike": s["strike"], "contracts": c, "open_date": log.utcnow()[:10],
                "expiration": s.get("expiration"), "entry_stock_price": entry_price,
                "entry_extrinsic_per_share": round(ext, 4),
                "entry_premium_total": round(prem * c * 100, 2),
                "current_bid": prem, "current_cost": round(prem * c * 100, 2), "rebuilt": True})
        else:
            ppc = float(s.get("cost_per_contract") or 0)
            epc = (_leap_extrinsic_pc(ppc, entry_price, s["strike"])
                   if entry_price not in (None, "") else float(s.get("extrinsic_per_contract") or 0))
            new_leaps.append({
                "strike": s["strike"], "contracts": c, "cost_basis": round(ppc * c, 2),
                "current_bid": round(ppc * c, 2), "expiration": s.get("expiration"),
                "entry_stock_price": entry_price, "entry_date": log.utcnow()[:10],
                "extrinsic": round(epc * c, 2), "extrinsic_at_entry": round(epc * c, 2),
                "extrinsic_collected_to_date": 0, "rebuilt": True})

    prior = {"short_calls": position.get("short_calls"), "leap_legs": log.leap_legs(position)}
    reason = (reason or f"rebuild {ticker} legs from broker truth").strip()
    log.append_execution({
        "ticker": ticker, "action": "position_rebuild", "mode": "live",
        "reason": reason, "source": "reconcile",
        "detail": {"shorts": [(s["strike"], s["contracts"], s["expiration"]) for s in new_shorts],
                   "leaps": [(l["strike"], l["contracts"], l["expiration"]) for l in new_leaps],
                   "prior_short_count": len(prior["short_calls"] or []),
                   "prior_leap_count": len(prior["leap_legs"] or [])}})
    state = log.load_state()  # re-load so the marker's recompute sees the new legs
    position = log.find_position(state, ticker)
    position["short_calls"] = new_shorts
    position["leap_legs"] = new_leaps
    position["leap"] = new_leaps[0] if new_leaps else None
    # CONFIRMED LIVE: replacing the legs alone left a position "open" in the
    # Positions tab (positions_view filters purely on status != "closed") even
    # after a rebuild cleared its last stray leg to empty — this is the one
    # rebuild path that never re-derived status (rebuild_shares_from_log /
    # rebuild_short_calls_from_log both already do). Mirrors their check.
    position["status"] = "closed" if (
        not new_shorts and not new_leaps
        and not int((position.get("shares") or {}).get("count") or 0)
        and not (position.get("short_puts") or [])
    ) else "active"
    log.recompute_derived(state)
    import reconcile as _rec
    skipped_equity = []
    for diff_id in (diff_ids or []):
        # This rebuild REPLACES short_calls/leap_legs only — it never reads or
        # writes position["shares"] (equity/assignment is handled separately;
        # see the broker_legs loop above). Marking an EQUITY diff resolved here
        # would be a lie: the stale share count is untouched and the divergence
        # still stands, just with its freeze silently lifted. Leave it open so
        # the operator resolves it with an adjustment or close_shares_assigned.
        _found_report, _diff = _rec._find_diff(state, diff_id)
        if _diff is not None and _diff.get("instrument_type") == _rec.EQUITY:
            skipped_equity.append(diff_id)
            continue
        try:
            _rec.mark_diff_resolved(state, diff_id, "position_rebuild",
                                    {"execution_id": None})
        except ValueError:
            pass  # diff already rolled off the latest report — the rebuild still stands
    _rec.reevaluate_freezes(state)
    log.save_state(state)
    return {"success": True, "status": "rebuilt", "ticker": ticker,
            "short_calls": new_shorts, "leap_legs": new_leaps,
            "skipped_equity_diffs": skipped_equity}


def _short_extrinsic(premium, entry_price, strike) -> float:
    """A short call's entry extrinsic = total premium − intrinsic, where intrinsic
    = max(entry_price − strike, 0). With no entry price the premium can't be split,
    so it degrades to all-extrinsic (the operator supplies the entry price to fix
    it). This is the same derivation the sell_short builder uses."""
    if entry_price in (None, ""):
        return round(float(premium), 4)
    intrinsic = max(float(entry_price) - float(strike), 0.0)
    return round(max(float(premium) - intrinsic, 0.0), 4)


def _leap_extrinsic_pc(cost_per_contract, entry_price, strike) -> float:
    """A LEAP's entry extrinsic PER CONTRACT = per-contract cost − intrinsic, where
    intrinsic = max(entry_price − strike, 0) × 100 (per-share × 100). Mirrors the
    buy_leap builder."""
    if entry_price in (None, ""):
        return round(float(cost_per_contract), 2)
    intrinsic = max(float(entry_price) - float(strike), 0.0) * 100
    return round(max(float(cost_per_contract) - intrinsic, 0.0), 2)


def _match_short_econ(state: dict, ticker: str, strike, avg_price) -> dict:
    """Best entry inputs for a broker short at ``strike`` from the immutable
    sell_short log: prefer the execution whose premium is nearest the broker's
    trade price AND that carries an entry stock price (so the extrinsic can be
    computed). Returns the premium + the entry stock price; the caller computes
    the extrinsic (premium − intrinsic) rather than trusting a stored value."""
    cands = [e for e in state.get("executions") or []
             if e.get("action") == "sell_short" and (e.get("ticker") or "").upper() == ticker
             and _strike_eq(e.get("strike"), strike)
             and not e.get("excluded") and not e.get("reversed_by")]  # voided/undone are not truth
    def score(e):
        prem = float(e.get("premium_per_share") or 0)
        near = abs(prem - float(avg_price)) if avg_price is not None else 0
        no_stock = 0 if e.get("stock_price") is not None else 1   # prefer legs with an entry price
        no_prem = 0 if prem else 1                                # and a real (non-zero) premium
        return near + no_stock * 0.01 + no_prem * 0.02
    best = min(cands, key=score) if cands else None
    if best is None:
        return {"premium_per_share": float(avg_price or 0), "stock_price": None,
                "source": "no log match — enter the entry price"}
    return {"premium_per_share": float(best.get("premium_per_share") or avg_price or 0),
            "stock_price": best.get("stock_price"),
            "source": best.get("id")}


def _match_leap_econ(state: dict, ticker: str, strike, avg_price) -> dict:
    """Best entry inputs for a broker LEAP at ``strike`` from the immutable
    buy_leap log: the execution whose per-contract cost is nearest the broker's
    trade price (×100). Returns per-contract cost + the entry stock price; the
    caller computes the extrinsic (cost − intrinsic)."""
    cands = [e for e in state.get("executions") or []
             if e.get("action") == "buy_leap" and (e.get("ticker") or "").upper() == ticker
             and _strike_eq(e.get("strike"), strike)
             and not e.get("excluded") and not e.get("reversed_by")]  # voided/undone are not truth
    target = units.leap_per_contract(avg_price) if avg_price is not None else None
    def score(e):
        ppc = float(e.get("execution_price") or 0)
        no_stock = 0 if e.get("stock_price") is not None else 1
        return (abs(ppc - target) if target is not None else 0) + no_stock * 0.01
    best = min(cands, key=score) if cands else None
    if best is None:
        return {"price_per_contract": units.leap_per_contract(avg_price or 0), "stock_price": None,
                "source": "no log match — enter the entry price"}
    return {"price_per_contract": float(best.get("execution_price") or (target or 0)),
            "stock_price": best.get("stock_price"), "source": best.get("id")}


def set_position_legs(ticker: str, legs: list, reason: str | None = None) -> dict:
    """THE single-spot editor: directly replace a position's short_calls + leap_legs
    with the operator-provided legs. Each leg's extrinsic is computed from its total
    premium and entry price (premium − intrinsic), the same math the builders use —
    so the operator only enters what they actually see (strike, contracts, expiry,
    premium/cost, entry price). Creates the position shell if none exists.
    Append-only ``position_rebuild`` marker for audit; derived ledgers recompute."""
    ticker = (ticker or "").upper()
    if not ticker:
        raise ValueError("ticker is required")
    new_shorts, new_leaps = _legs_from_specs(legs or [])

    state = log.load_state()
    _ensure_position(state, ticker)  # create the shell if needed
    log.save_state(state)

    log.append_execution({
        "ticker": ticker, "action": "position_rebuild", "mode": "live",
        "reason": (reason or f"manual edit of {ticker} legs").strip(), "source": "manual_edit",
        "detail": {"shorts": len(new_shorts), "leaps": len(new_leaps)}})

    state = log.load_state()
    position = _ensure_position(state, ticker)
    position["short_calls"] = new_shorts
    position["leap_legs"] = new_leaps
    position["leap"] = new_leaps[0] if new_leaps else None
    position["status"] = "open" if (new_leaps or new_shorts) else position.get("status", "open")
    log.recompute_derived(state)
    import reconcile
    reconcile.reevaluate_freezes(state)
    log.save_state(state)
    return {"success": True, "status": "saved", "ticker": ticker,
            "short_calls": new_shorts, "leap_legs": new_leaps}


# Everything that moves the share count — the same list index_ledger.owned_shares
# replays. An EQUITY adjustment counts too (an OPTION one does not).
_SHARE_ACTIONS = ("buy_shares", "put_assigned", "sell_shares", "close_shares_assigned",
                  "adjustment")


def _replay_shares(execs: list[dict]) -> dict:
    """The shares dict a full DATE-order replay of ``execs`` implies — the
    weighted-average cost-basis math _buy_shares/_reduce_shares already apply,
    just replayed from scratch in chronological order instead of insertion
    order. ``execs`` must already be filtered to one ticker's buy_shares/
    share-moving executions (_SHARE_ACTIONS); any other action is ignored."""
    count = 0
    cost_basis = None
    records: list[dict] = []
    def when(e):
        if e.get("action") == "put_assigned":
            return str(e.get("assignment_date") or e.get("date") or "")
        return str(e.get("date") or "")

    for e in sorted(execs, key=lambda e: (when(e), str(e.get("id") or ""))):
        action = e.get("action")
        if action not in _SHARE_ACTIONS:
            continue
        if action == "adjustment":
            if (e.get("instrument_type") or "").upper() == "EQUITY":
                count = max(count + int(round(float(e.get("quantity_delta") or 0))), 0)
                if count == 0:
                    cost_basis = None
            continue
        qty = int(e.get("qty") or 0)
        if action in ("buy_shares", "put_assigned"):
            if action == "put_assigned":
                qty = int(e.get("shares_received") or 0)
            price = float((e.get("cost_basis_per_share") or e.get("strike")
                           if action == "put_assigned" else e.get("price_per_share")) or 0)
            new_count = count + qty
            if new_count > 0:
                cost_basis = round(((count * (cost_basis or 0)) + qty * price) / new_count, 4)
            count = new_count
            records.append({
                "date": when(e)[:10], "qty": qty, "price": round(price, 4),
                "source": "put_assignment" if action == "put_assigned" else e.get("source") or "app",
                "execution_id": e.get("id"),
            })
        else:  # sell_shares, close_shares_assigned
            count = max(count - qty, 0)
            if count == 0:
                cost_basis = None
    cap = config.SHARE_CAP
    return {"count": count, "cost_basis_per_share": cost_basis, "cap": cap,
            "pct_to_cap": round(count / cap * 100) if cap else 0,
            "acquisition_records": records}


def replay_shares_from_log(ticker: str, state: dict | None = None) -> dict:
    """Read-only: the shares dict a full replay of ``ticker``'s transaction log
    implies, independent of whatever the position's live shares mirror
    currently holds. Used both to detect a drifted mirror (api_executions_raw)
    and to actually fix one (rebuild_shares_from_log)."""
    state = state or log.load_state()
    ticker = (ticker or "").upper()
    execs = [e for e in log.derived_executions(state)
             if (e.get("ticker") or "").upper() == ticker and e.get("action") in _SHARE_ACTIONS]
    return _replay_shares(execs)


def rebuild_shares_from_log(ticker: str, reason: str | None = None) -> dict:
    """Reconciliation repair for the one thing rebuild_position_from_broker
    deliberately never touches: owned shares (see its docstring / the
    PositionTracker comment on WhichIsCorrect — bundling an EQUITY diff into
    that call used to mark it "resolved" with the share count never actually
    changing).

    The live shares mirror is updated INCREMENTALLY at commit time (see
    _buy_shares/_reduce_shares): each execution applies its effect on top of
    whatever the position currently holds. Correct as long as every execution
    arrives in the order it actually happened — true for a live fill, and
    normally true for an adoption too. CONFIRMED LIVE: it breaks when a
    historical trade is recovered (e.g. via ingestion's deeper lookback,
    logging_handler.order_journal_lookup) after LATER trades for the same
    ticker were already processed — the recovered buy_shares just adds its
    quantity on top of the CURRENT count, which already reflects a sale that,
    chronologically, hadn't happened yet. There is no way for an incremental
    apply() to "insert" the recovered trade back where it belongs; the
    running count silently nets out wrong, with no error.

    This replaces the shares mirror with a full replay of the ticker's
    share-moving executions (_SHARE_ACTIONS) in DATE order —
    the one thing an incremental apply() can't do after the fact. Append-only
    audit marker (mirrors set_position_legs/rebuild_position_from_broker);
    derived ledgers recompute (they were never wrong — they already derive
    fresh from the log on every read; only this live mirror drifts)."""
    ticker = (ticker or "").upper()
    if not ticker:
        raise ValueError("ticker is required")
    state = log.load_state()
    if log.find_position(state, ticker) is None:
        raise ValueError(f"no {ticker} position in state to rebuild")
    new_shares = replay_shares_from_log(ticker, state)

    log.append_execution({
        "ticker": ticker, "action": "position_rebuild", "mode": "live",
        "reason": (reason or f"rebuilt {ticker} shares from the transaction log, date order").strip(),
        "source": "manual_edit", "detail": {"count": new_shares["count"]},
    })

    state = log.load_state()
    position = log.find_position(state, ticker)
    if position is None:
        raise ValueError(f"no {ticker} position in state to rebuild")
    position["shares"] = new_shares
    position["status"] = "closed" if (
        new_shares["count"] == 0 and not log.leap_legs(position)
        and not (position.get("short_calls") or []) and not (position.get("short_puts") or [])
    ) else "active"
    log.recompute_derived(state)
    import reconcile
    reconcile.reevaluate_freezes(state)
    log.save_state(state)
    return {"success": True, "status": "saved", "ticker": ticker, "shares": new_shares}


def replay_short_calls(ticker: str, state: dict | None = None) -> list[dict]:
    """The short_calls that SHOULD currently be open, from a full DATE-order
    FIFO pairing of this ticker's sell_short/close_short executions (keyed by
    strike + expiration, so same-strike weeklies across different expirations
    never cross-pair) — independent of the live short_calls mirror.

    The same drift as replay_shares_from_log, one leg over: a close_short
    booked when its matching open wasn't yet on the position (outside the
    ingestion window, adopted before the open was recovered) has nothing to
    remove — CONFIRMED LIVE, the open recovered afterward just appends a leg
    that real life already closed, with no later event able to take it back
    off. This replay is what a rebuild replaces the live mirror with."""
    state = state or log.load_state()
    ticker = (ticker or "").upper()
    execs = [e for e in log.derived_executions(state)
             if (e.get("ticker") or "").upper() == ticker and e.get("action") in ("sell_short", "close_short")]
    execs.sort(key=log._history_order_key)
    # Per strike, FIFO. A close takes a lot with ITS expiry first; a leg that
    # never recorded an expiry (most app-booked legs) pairs with any — the old
    # strict (strike, expiration) key left such a lot "open" forever whenever
    # only one side knew its expiry. Two KNOWN, different expiries never pair.
    queues: dict[object, list[dict]] = {}
    for e in execs:
        key = log._strike_key(e.get("strike"))
        exp = str(e.get("expiration") or "")[:10] or None
        if e.get("action") == "sell_short":
            queues.setdefault(key, []).append({
                "strike": e.get("strike"), "contracts": int(e.get("contracts") or 0),
                "open_date": str(e.get("date") or "")[:10], "expiration": e.get("expiration"),
                "dte": 5, "entry_extrinsic_per_share": e.get("entry_extrinsic_per_share"),
                "entry_premium_total": e.get("premium_total"),
                "current_bid": e.get("premium_per_share"), "current_cost": e.get("premium_total"),
                "premium_per_share": e.get("premium_per_share"),
            })
        else:  # close_short
            need = int(e.get("contracts") or 0)
            queue = queues.get(key) or []

            def _exp(leg):
                return str(leg.get("expiration") or "")[:10] or None
            order = ([l for l in queue if exp and _exp(l) == exp]
                     + [l for l in queue if not (exp and _exp(l) == exp)
                        and (not exp or not _exp(l))])
            for leg in order:
                if need <= 0:
                    break
                take = min(need, leg["contracts"])
                leg["contracts"] -= take
                need -= take
            queues[key] = [l for l in queue if l["contracts"] > 0]
    return [leg for queue in queues.values() for leg in queue if leg["contracts"] > 0]


def replay_short_puts(ticker: str, state: dict | None = None) -> list[dict]:
    """The short puts that SHOULD be open, from the DERIVED log (voids and
    corrections applied) in date order: put_opened adds a leg; put_closed /
    put_assigned take contracts off the oldest open leg with the same strike +
    expiration. The puts twin of ``replay_short_calls`` — independent of the
    live ``short_puts`` mirror, which nothing else rebuilds (a voided duplicate
    fill used to stay in the mirror forever)."""
    state = state or log.load_state()
    ticker = (ticker or "").upper()
    execs = [e for e in log.derived_executions(state)
             if (e.get("ticker") or "").upper() == ticker
             and e.get("action") in ("put_opened", "put_closed", "put_assigned")]
    execs.sort(key=log._history_order_key)
    legs: list[dict] = []
    for e in execs:
        k, exp = e.get("strike"), str(e.get("expiration") or "")[:10] or None
        n = int(e.get("contracts") or 0)
        if e.get("action") == "put_opened":
            prem = e.get("premium_per_share")
            legs.append({"strike": float(k) if k is not None else None, "expiration": e.get("expiration"),
                         "contracts": n,
                         "premium_per_share": round(float(prem), 4) if prem is not None else None,
                         "collateral": e.get("collateral"), "opened_date": str(e.get("date") or "")[:10],
                         "source": e.get("source") or "replay"})
            continue
        for leg in legs:
            if n <= 0:
                break
            if _strike_eq(leg.get("strike"), k) and _exp_eq(leg.get("expiration"), exp) and leg["contracts"] > 0:
                take = min(n, leg["contracts"])
                leg["contracts"] -= take
                n -= take
        legs = [l for l in legs if l["contracts"] > 0]
    return legs


def rebuild_short_puts_from_log(ticker: str, reason: str | None = None) -> dict:
    """Replace the live short_puts mirror with ``replay_short_puts`` (append-only
    audit marker; freezes re-evaluated) — position_heal calls it only when
    Schwab's last holdings confirm the log's version."""
    ticker = (ticker or "").upper()
    state = log.load_state()
    if log.find_position(state, ticker) is None:
        raise ValueError(f"no {ticker} position in state to rebuild")
    new_puts = replay_short_puts(ticker, state)
    log.append_execution({
        "ticker": ticker, "action": "position_rebuild", "mode": "live",
        "reason": (reason or f"rebuilt {ticker} short puts from the transaction log, date order").strip(),
        "source": "manual_edit", "detail": {"open_puts": len(new_puts)},
    })
    state = log.load_state()
    position = log.find_position(state, ticker)
    position["short_puts"] = new_puts
    position["status"] = "closed" if (
        not new_puts and not log.leap_legs(position)
        and not int((position.get("shares") or {}).get("count") or 0)
        and not (position.get("short_calls") or [])
    ) else "active"
    log.recompute_derived(state)
    import reconcile
    reconcile.reevaluate_freezes(state)
    log.save_state(state)
    return {"success": True, "status": "saved", "ticker": ticker, "short_puts": new_puts}


def rebuild_short_calls_from_log(ticker: str, reason: str | None = None) -> dict:
    """Reconciliation repair, the short-calls twin of rebuild_shares_from_log:
    replaces the live short_calls mirror with a full DATE-order FIFO replay of
    the ticker's sell_short/close_short executions (replay_short_calls) — the
    fix for a leg stuck open because its close was booked before the open
    existed on the position (see replay_short_calls's docstring). Reconcile's
    "Schwab is correct" already fixes this too when a live broker fetch is
    available and the diff surfaces the leg as MISSING_AT_BROKER; this is the
    log-only equivalent, for when reconcile hasn't run yet or the drift needs
    to be caught before it ever reaches the broker's own truth. Append-only
    audit marker; derived ledgers recompute."""
    ticker = (ticker or "").upper()
    if not ticker:
        raise ValueError("ticker is required")
    state = log.load_state()
    if log.find_position(state, ticker) is None:
        raise ValueError(f"no {ticker} position in state to rebuild")
    new_shorts = replay_short_calls(ticker, state)

    log.append_execution({
        "ticker": ticker, "action": "position_rebuild", "mode": "live",
        "reason": (reason or f"rebuilt {ticker} short calls from the transaction log, date order").strip(),
        "source": "manual_edit", "detail": {"open_legs": len(new_shorts)},
    })

    state = log.load_state()
    position = log.find_position(state, ticker)
    if position is None:
        raise ValueError(f"no {ticker} position in state to rebuild")
    position["short_calls"] = new_shorts
    position["status"] = "closed" if (
        not new_shorts and not log.leap_legs(position)
        and not int((position.get("shares") or {}).get("count") or 0)
        and not (position.get("short_puts") or [])
    ) else "active"
    log.recompute_derived(state)
    import reconcile
    reconcile.reevaluate_freezes(state)
    log.save_state(state)
    return {"success": True, "status": "saved", "ticker": ticker, "short_calls": new_shorts}


def _next_retroactive_roll_id(state: dict) -> str:
    """Like _next_roll_id, but scans the CORRECTED view (derived_executions),
    not raw state — a retroactively-linked roll_id lives only in a
    txn_correction overlay, never written onto a raw execution, so counting
    raw close_shorts (what _next_roll_id does for a live roll ticket) would
    hand out the same id twice across two separate link_as_roll calls."""
    used = {e.get("roll_id") for e in log.derived_executions(state) if e.get("roll_id")}
    n = 0
    while True:
        n += 1
        candidate = f"roll_{n:03d}"
        if candidate not in used:
            return candidate


def link_as_roll(close_id: str, open_id: str, reason: str | None = None) -> dict:
    """Retroactively tag an already-booked close_short + sell_short pair as one
    linked roll (shared roll_id/roll_group_id) — for two legs recovered
    SEPARATELY (each its own out-of-band ingestion proposal) that were
    actually one deliberate roll action at the broker. Ingestion has no way to
    know two independently-surfaced transactions were the same roll, so
    nothing links them on its own; this is the operator confirming it after
    the fact.

    Purely a labeling correction, same append-only txn_correction mechanism as
    any other History edit: it only affects roll_ledger's roll_count/roll_net/
    roll_drag and a cycle's roll_pairs bookkeeping. Every dollar figure
    (extrinsic, juice, net_juice per week) is already correct and untouched
    either way — this never changes what a position is worth."""
    state = log.load_state()
    execs_by_id = {str(e.get("id")): e for e in log.derived_executions(state)}
    close = execs_by_id.get(str(close_id))
    open_ = execs_by_id.get(str(open_id))
    if close is None:
        raise ValueError(f"no execution {close_id!r} found")
    if open_ is None:
        raise ValueError(f"no execution {open_id!r} found")
    if close.get("action") != "close_short":
        raise ValueError(f"{close_id} is a {close.get('action')}, not a close_short")
    if open_.get("action") != "sell_short":
        raise ValueError(f"{open_id} is a {open_.get('action')}, not a sell_short")
    if (close.get("ticker") or "").upper() != (open_.get("ticker") or "").upper():
        raise ValueError("both legs must be the same ticker")
    if close.get("roll_id") or open_.get("roll_id"):
        raise ValueError("one or both legs are already linked to a roll")

    roll_id = _next_retroactive_roll_id(state)
    reason = (reason or "linked retroactively — recovered legs from one broker roll").strip()
    for eid, leg in ((str(close_id), "close"), (str(open_id), "open")):
        log.append_execution({
            "action": log.TXN_CORRECTION_ACTION, "ticker": close.get("ticker"),
            "corrects": eid,
            "changes": {"roll_id": roll_id, "roll_group_id": roll_id,
                       "roll_leg": leg, "roll_reason": reason},
            "reason": reason,
        })
    state = log.load_state()
    log.recompute_derived(state)
    log.save_state(state)
    return {"success": True, "status": "linked", "roll_id": roll_id,
            "close_id": str(close_id), "open_id": str(open_id)}


def repair_leap_cost_scale(ticker: str, reason: str | None = None) -> dict:
    """One-click fix for a LEAP whose ``cost_basis`` was stored PER SHARE instead
    of the full per-contract-total dollars (the ~100× understatement that makes
    the intrinsic-vs-cost orange read e.g. 8,584%). Surgically multiplies each
    mis-scaled leg's cost basis by 100 and recomputes its entry extrinsic from the
    corrected cost + entry price (the same ``_leap_extrinsic_pc`` the builders use)
    — shorts are left untouched, so DTE/decay history is preserved. Append-only
    ``position_rebuild`` marker for audit; derived ledgers recompute. No-op (and no
    marker) when nothing looks mis-scaled, so it is safe to call repeatedly."""
    import position_manager as pm

    ticker = (ticker or "").upper()
    if not ticker:
        raise ValueError("ticker is required")
    state = log.load_state()
    position = log.find_position(state, ticker)
    if not position:
        raise ValueError(f"no position for {ticker}")

    try:
        price = pm._stock_price(ticker)
    except Exception:  # noqa: BLE001 — detection has an entry-based path that needs no quote
        price = None

    legs = log.leap_legs(position)
    fixed = []
    for lg in legs:
        if not pm.leap_cost_suspect(lg, price):
            continue
        contracts = int(lg.get("contracts") or 0)
        old_cb = float(lg.get("cost_basis") or 0)
        new_cb = round(units.leap_per_contract(old_cb), 2)
        cost_pc = new_cb / contracts if contracts else 0.0
        epc = _leap_extrinsic_pc(cost_pc, lg.get("entry_stock_price"), lg.get("strike"))
        lg["cost_basis"] = new_cb
        lg["current_bid"] = new_cb  # the builders store the per-contract-total here
        lg["extrinsic"] = round(epc * contracts, 2)
        lg["extrinsic_at_entry"] = round(epc * contracts, 2)
        fixed.append({"strike": lg.get("strike"), "contracts": contracts,
                      "old_cost_basis": old_cb, "new_cost_basis": new_cb})

    if not fixed:
        return {"success": True, "status": "noop", "ticker": ticker, "fixed": []}

    position["leap_legs"] = legs
    position["leap"] = legs[0] if legs else position.get("leap")
    log.save_state(state)

    log.append_execution({
        "ticker": ticker, "action": "position_rebuild", "mode": "live",
        "reason": (reason or f"repair per-share LEAP cost basis ({len(fixed)} leg)").strip(),
        "source": "cost_scale_repair",
        "detail": {"fixed": fixed}})

    state = log.load_state()
    log.recompute_derived(state)
    import reconcile
    reconcile.reevaluate_freezes(state)
    log.save_state(state)
    return {"success": True, "status": "repaired", "ticker": ticker, "fixed": fixed}


def _legs_from_specs(specs: list) -> tuple[list, list]:
    """Build (short_calls, leap_legs) from operator leg specs. Each spec:
    {leg_type: 'short'|'leap', strike, contracts, expiration, entry_price,
     premium_per_share (short) | cost_per_contract (leap)}. Extrinsic is computed
    from premium + entry price; a directly-supplied extrinsic is used only when no
    entry price is given."""
    new_shorts, new_leaps = [], []
    for s in specs:
        try:
            c = int(round(float(s.get("contracts") or 0)))
            strike = float(s.get("strike"))
        except (TypeError, ValueError):
            continue
        if not c:
            continue
        entry_price = s.get("entry_price")
        if (s.get("leg_type") or "").lower() == "short":
            prem = float(s.get("premium_per_share") or 0)
            ext = (_short_extrinsic(prem, entry_price, strike)
                   if entry_price not in (None, "") else float(s.get("entry_extrinsic_per_share") or 0))
            new_shorts.append({
                "strike": strike, "contracts": c, "open_date": log.utcnow()[:10],
                "expiration": s.get("expiration") or None, "entry_stock_price": entry_price,
                "entry_extrinsic_per_share": round(ext, 4),
                "entry_premium_total": round(prem * c * 100, 2),
                "current_bid": prem, "current_cost": round(prem * c * 100, 2), "rebuilt": True})
        else:
            ppc = float(s.get("cost_per_contract") or 0)
            epc = (_leap_extrinsic_pc(ppc, entry_price, strike)
                   if entry_price not in (None, "") else float(s.get("extrinsic_per_contract") or 0))
            new_leaps.append({
                "strike": strike, "contracts": c, "cost_basis": round(ppc * c, 2),
                "current_bid": round(ppc * c, 2), "expiration": s.get("expiration") or None,
                "entry_stock_price": entry_price, "entry_date": log.utcnow()[:10],
                "extrinsic": round(epc * c, 2), "extrinsic_at_entry": round(epc * c, 2),
                "extrinsic_collected_to_date": 0, "rebuilt": True})
    return new_shorts, new_leaps


REVERSAL_ACTION = "adoption_reversal"


def _ff(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def save_transactions(edits: list, ticker: str | None = None) -> dict:
    """Editable-transaction-table save. Each per-transaction economic edit is
    recorded as an APPENDED ``txn_correction`` event (never an in-place rewrite of
    the immutable execution log — Work Item 10c), then the open position for each
    touched ticker is DERIVED from the corrected transactions (opens − closes).

    Entry stock price and extrinsic are LINKED (premium = intrinsic + extrinsic,
    intrinsic = max(stock − strike, 0)): whichever the operator edits, the other is
    computed. The correction carries the derived field set; derived_executions
    overlays it onto the target execution at derive time so every ledger + the
    position fall out of the same corrected view. Recompute + freeze re-eval."""
    by_id = {str(ed.get("id")): ed for ed in (edits or []) if ed.get("id")}
    state = log.load_state()
    # Compute each edit's changes against the CURRENT corrected view (so stacked
    # corrections compose), then append one txn_correction per edit.
    corrected = {str(e.get("id")): e for e in log.derived_executions(state)}
    corrections, tickers, touched = [], set(), 0
    for eid, ed in by_id.items():
        base = corrected.get(eid)
        if base is None:
            continue
        changes = _compute_txn_changes(base, ed)
        if not changes:
            continue
        corrections.append({
            "action": log.TXN_CORRECTION_ACTION, "ticker": base.get("ticker"),
            "corrects": eid, "changes": changes,
            "reason": ed.get("reason") or "history edit",
        })
        touched += 1
        tickers.add((base.get("ticker") or "").upper())
    for corr in corrections:
        log.append_execution(corr)  # append-only; recomputes the derived ledgers
    state = log.load_state()
    if ticker:
        tickers.add(ticker.upper())
    for t in filter(None, tickers):
        _set_derived_open_legs(state, t)
    log.recompute_derived(state)
    import reconcile
    reconcile.reevaluate_freezes(state)
    log.save_state(state)
    _heal_positions(tickers)
    return {"success": True, "status": "saved", "edited": touched,
            "tickers": sorted(filter(None, tickers))}


def _compute_txn_changes(e: dict, ed: dict) -> dict:
    """Compute one History edit's field changes as a plain dict — the append-only
    replacement for the old in-place _apply_txn_edit. Same stock <-> extrinsic
    linking; ``price`` is per-share for shorts, per-contract for LEAPs; ``extrinsic``
    matches (per-share for shorts, total for LEAPs). ``e`` is the current corrected
    view of the target execution. Returns only the fields that change, which land
    on an appended ``txn_correction`` record and overlay the target at derive time."""
    ch: dict = {}
    a = e.get("action")
    if ed.get("date"):
        # Only the date PREFIX is ever read downstream (bucket_datetime /
        # _parse_ymd take the first 10 chars) — no need to fabricate a time
        # component. Fixes an adopted broker-manual execution stamped with
        # the adoption moment instead of the broker's own real fill date
        # (see adopt_broker_trade), which otherwise silently misattributes
        # its juice to the wrong per-week/per-month bucket.
        ch["date"] = str(ed["date"]).strip()

    if a in ("buy_shares", "sell_shares"):
        # Shares have no strike/expiration — just qty + price. The History
        # table reuses its QTY column (normally "contracts") for this.
        if ed.get("contracts") not in (None, ""):
            ch["qty"] = int(round(float(ed["contracts"])))
        price = _ff(ed.get("price"))
        if price is not None:
            qty = ch.get("qty", e.get("qty") or 0)
            ch["price_per_share"] = round(price, 4)
            ch["execution_total"] = round(price * qty, 2)
        if a == "sell_shares":
            # CONFIRMED LIVE: a sell_shares adopted before its own buy_shares
            # was recovered had no real cost basis to compute realized_pnl
            # from (the position's shares mirror was still empty at that
            # moment) — it booked realized_pnl off a $0 cost basis, silently
            # inflating it to ~the full sale proceeds. rebuild_shares_from_log
            # fixes the position's cost basis going forward but can't rewrite
            # this already-booked execution's own frozen realized_pnl — this
            # is the dedicated fix, the sell-side twin of a close_short's
            # entry_extrinsic correction.
            cost_basis = _ff(ed.get("cost_basis"))
            if cost_basis is not None:
                ch["cost_basis_per_share"] = round(cost_basis, 4)
            cps = ch.get("cost_basis_per_share", _ff(e.get("cost_basis_per_share")))
            proceeds = ch.get("execution_total", _ff(e.get("execution_total")))
            qty_final = ch.get("qty", e.get("qty") or 0)
            if cps is not None and proceeds is not None:
                ch["realized_pnl"] = round(proceeds - cps * qty_final, 2)
        return ch

    if a == "close_shares_assigned":
        # A called-away delivery: the shares go at the call's strike, so the
        # price is not editable — only the date, the share count and the cost
        # basis the realized P&L is measured against (same as sell_shares).
        if ed.get("contracts") not in (None, ""):
            ch["qty"] = int(round(float(ed["contracts"])))
        qty_final = ch.get("qty", e.get("qty") or 0)
        strike = _ff(e.get("strike")) or 0.0
        if "qty" in ch:
            ch["proceeds"] = round(strike * qty_final, 2)
        cost_basis = _ff(ed.get("cost_basis"))
        if cost_basis is not None:
            ch["cost_basis_per_share"] = round(cost_basis, 4)
        cps = ch.get("cost_basis_per_share", _ff(e.get("cost_basis_per_share")))
        if cps is not None and ("qty" in ch or "cost_basis_per_share" in ch):
            ch["realized_pnl"] = round((strike - cps) * qty_final, 2)
        return ch

    if ed.get("strike") not in (None, ""):
        ch["strike"] = float(ed["strike"])
    if ed.get("contracts") not in (None, ""):
        ch["contracts"] = int(round(float(ed["contracts"])))
    if "expiration" in ed:
        ch["expiration"] = ed["expiration"] or None
    c = int(ch.get("contracts", e.get("contracts") or 1)) or 1
    strike = float(ch.get("strike", e.get("strike") or 0) or 0)
    is_leap = a in ("buy_leap", "close_leap")
    price = _ff(ed.get("price"))
    stock = _ff(ed.get("stock_price"))
    ext = _ff(ed.get("extrinsic"))
    # Per-share premium for the intrinsic math (LEAP price is per-contract).
    per_share = (price / 100.0 if is_leap else price) if price is not None else _existing_per_share(e)
    ext_ps = (ext / (100 * c) if is_leap else ext) if ext is not None else None

    # Link the two: compute whichever is missing from the other.
    if per_share is not None:
        if stock is not None and ext_ps is None:
            ext_ps = max(per_share - max(stock - strike, 0.0), 0.0)
        elif ext_ps is not None and stock is None:
            stock = strike + max(per_share - ext_ps, 0.0)

    if stock is not None:
        ch["stock_price"] = round(stock, 4)
        # The operator overrode (or supplied) the underlying: the provenance the
        # History badge shows must say so, whatever the original capture was.
        ch["stock_price_source"] = "corrected"
    if a == "buy_leap":
        if price is not None:
            ch["execution_price"] = round(price, 2)
            ch["execution_total"] = round(price * c, 2)
        if ext_ps is not None:
            ch["extrinsic_captured"] = round(units.leap_per_contract(ext_ps) * c, 2)  # per-share -> per-contract -> total
    elif a == "sell_short":
        if price is not None:
            ch["premium_per_share"] = round(price, 4)
            ch["premium_total"] = round(price * c * 100, 2)
        if ext_ps is not None:
            ch["entry_extrinsic_per_share"] = round(ext_ps, 4)
    elif a == "close_short":
        if price is not None:
            ch["close_price_per_share"] = round(price, 4)
        # A close whose original open was never captured (e.g. permanently
        # outside the ingestion lookback window, or the opening trade
        # happened before this app tracked the position at all) books
        # extrinsic_sold=0 at adoption time — CONFIRMED LIVE — with no way to
        # fix it afterward through the generic price/stock/extrinsic linking
        # above, which computes the CLOSE side (extrinsic_paid_back) off the
        # close's OWN stock price, not the missing ENTRY side. A dedicated
        # entry_extrinsic edit (separate field, deliberately NOT the generic
        # "extrinsic" the linking block above already consumed for sell_short/
        # buy_leap) lets the operator supply the real number after the fact —
        # e.g. from the broker record of the original sale.
        entry_ext = _ff(ed.get("entry_extrinsic"))
        if entry_ext is not None:
            ch["extrinsic_sold"] = round(entry_ext, 4)
        # Re-derive the close economics from the (possibly edited) close price,
        # underlying, strike, and entry extrinsic so net juice never goes stale
        # — mirrors _close_short.
        cps = ch.get("close_price_per_share", _ff(e.get("close_price_per_share")))
        stk = ch.get("stock_price", _ff(e.get("stock_price")))
        if cps is not None and stk is not None:
            paid_ps = max(cps - max(stk - strike, 0.0), 0.0)
            sold_ps = ch.get("extrinsic_sold", float(e.get("extrinsic_sold") or 0))
            ch["extrinsic_paid_back"] = round(paid_ps, 4)
            ch["net_juice"] = round(sold_ps - paid_ps, 4)
            ch["net_juice_total"] = round((sold_ps - paid_ps) * c * 100, 2)
    elif a == "close_leap":
        if price is not None:
            ch["close_price"] = round(price, 2)
    return ch


def _existing_per_share(e: dict):
    """The leg's current price expressed PER SHARE (LEAP prices are stored
    per-contract, so ÷100)."""
    a = e.get("action")
    if a == "buy_leap":
        v = _ff(e.get("execution_price"))
        return v / 100.0 if v is not None else None
    if a == "sell_short":
        return _ff(e.get("premium_per_share"))
    if a == "close_short":
        return _ff(e.get("close_price_per_share"))
    if a == "close_leap":
        v = _ff(e.get("close_price"))
        return v / 100.0 if v is not None else None
    return None


def _set_derived_open_legs(state: dict, ticker: str) -> None:
    """Derive a ticker's OPEN legs by replaying its fulfilled transactions (opens
    minus closes, matched by strike + expiry), and set them on the position. LEAP
    cost/extrinsic accumulate across buys; a short leg's entry extrinsic is its
    open transaction's value. Voided/undone executions are ignored."""
    leaps: dict = {}
    shorts: dict = {}
    # Read the CORRECTED derived view: excluded/reversed rows are already dropped
    # and any txn_correction overlay is applied, so an edited transaction derives
    # the position from its corrected economics (append-only, no in-place rewrite).
    for e in log.derived_executions(state):
        if (e.get("ticker") or "").upper() != ticker.upper():
            continue
        a = e.get("action")
        try:
            strike = float(e.get("strike"))
        except (TypeError, ValueError):
            continue
        c = int(e.get("contracts") or 0)
        k = (round(strike, 4), str(e.get("expiration") or "")[:10])
        if a == "buy_leap":
            leg = leaps.setdefault(k, {"strike": strike, "contracts": 0, "cost_basis": 0.0,
                                       "extrinsic_at_entry": 0.0, "expiration": e.get("expiration"),
                                       "entry_stock_price": e.get("stock_price"), "current_bid": 0.0,
                                       "entry_date": str(e.get("date") or "")[:10],
                                       "extrinsic_collected_to_date": 0})
            leg["contracts"] += c
            leg["cost_basis"] += float(e.get("execution_total") or (_ff(e.get("execution_price")) or 0) * c)
            leg["extrinsic_at_entry"] += float(e.get("extrinsic_captured") or 0)
            leg["current_bid"] = round(leg["cost_basis"], 2)
            leg["extrinsic"] = round(leg["extrinsic_at_entry"], 2)
        elif a == "close_leap":
            if k in leaps:
                leaps[k]["contracts"] -= c
        elif a == "sell_short":
            leg = shorts.setdefault(k, {"strike": strike, "contracts": 0, "expiration": e.get("expiration"),
                                        "entry_extrinsic_per_share": float(e.get("entry_extrinsic_per_share") or 0),
                                        "entry_premium_total": 0.0, "current_cost": 0.0,
                                        "open_date": str(e.get("date") or "")[:10],
                                        "entry_stock_price": e.get("stock_price"),
                                        "current_bid": _ff(e.get("premium_per_share")) or 0})
            leg["contracts"] += c
            leg["entry_premium_total"] += float(e.get("premium_total") or (_ff(e.get("premium_per_share")) or 0) * c * 100)
            leg["current_cost"] = round(leg["entry_premium_total"], 2)
            leg["entry_extrinsic_per_share"] = float(e.get("entry_extrinsic_per_share") or 0)
        elif a == "close_short":
            if k in shorts:
                shorts[k]["contracts"] -= c
    pos = _ensure_position(state, ticker)
    pos["short_calls"] = [s for s in shorts.values() if s["contracts"] > 0]
    pos["leap_legs"] = [l for l in leaps.values() if l["contracts"] > 0]
    pos["leap"] = pos["leap_legs"][0] if pos["leap_legs"] else None
    if pos["leap_legs"] or pos["short_calls"]:
        pos["status"] = "open"


def list_broker_manual_adoptions() -> list[dict]:
    """Every broker_manual adoption booked into state, grouped by proposal, from the
    dedupe ledger. Powers the "Undo adoption" UI so an accidental adoption can be
    reversed exactly."""
    state = log.load_state()
    ledger = state.get("ingested_transactions") or {}
    execs_by_id = {e.get("id"): e for e in state.get("executions") or []}
    groups: dict[str, dict] = {}
    for tid, rec in ledger.items():
        if rec.get("source") != "broker_manual":
            continue
        # A reversed adoption drops out of the ledger, so anything here is still live.
        pid = rec.get("proposal_id") or f"txn_{tid}"
        g = groups.setdefault(pid, {"proposal_id": pid, "transaction_ids": [],
                                    "execution_ids": [], "ingested_at": rec.get("ingested_at"),
                                    "order_id": rec.get("order_id"), "legs": []})
        g["transaction_ids"].append(tid)
        for eid in rec.get("execution_ids") or []:
            if eid not in g["execution_ids"]:
                g["execution_ids"].append(eid)
    for g in groups.values():
        for eid in g["execution_ids"]:
            e = execs_by_id.get(eid)
            if e:
                g["legs"].append({"execution_id": eid, "action": e.get("action"),
                                  "strike": e.get("strike"), "contracts": e.get("contracts"),
                                  "reversed": bool(e.get("reversed_by"))})
        g["reversible"] = any(not l["reversed"] for l in g["legs"])
    return list(groups.values())


def reverse_adoption(proposal_id: str, reason: str | None = None) -> dict:
    """Undo one broker_manual adoption exactly (append-only). Inverts the position
    effect of each execution the adoption appended — removing an adopted short leg,
    or RE-ADDING a leap/short leg the adoption's close removed, with the LEAP's true
    extrinsic read back from the original immutable ``buy_leap`` record (never
    hand-entered). Each reversal is booked as an immutable ``adoption_reversal``
    execution linked to the record it reverses; the reversed executions are stamped
    ``reversed_by`` (annotation, not a rewrite of their economics) and their
    transaction ids are removed from the dedupe ledger so a corrected re-ingest is
    possible. Derived ledgers/positions then recompute from the true executions.
    """
    import transaction_ingest as ingest

    state = log.load_state()
    ledger = state.get("ingested_transactions") or {}
    txn_ids = [t for t, r in ledger.items()
               if r.get("source") == "broker_manual" and r.get("proposal_id") == proposal_id]
    if not txn_ids:
        raise ValueError(f"no broker_manual adoption found for proposal {proposal_id!r}")
    exec_ids: list[str] = []
    for t in txn_ids:
        for eid in ledger[t].get("execution_ids") or []:
            if eid not in exec_ids:
                exec_ids.append(eid)

    execs_by_id = {e.get("id"): e for e in state.get("executions") or []}
    targets = [execs_by_id[e] for e in exec_ids if e in execs_by_id]
    live = [e for e in targets if not e.get("reversed_by")]
    if not live:
        raise ValueError(f"adoption {proposal_id} is already reversed")

    reason = (reason or f"reverse accidental broker_manual adoption {proposal_id}").strip()
    reversed_ids: list[str] = []
    # Reverse in the OPPOSITE order they were applied so a roll unwinds cleanly.
    for ex in reversed(live):
        ticker = ex.get("ticker")
        rev = {
            "ticker": ticker, "action": REVERSAL_ACTION,
            "reverses_execution_id": ex.get("id"),
            "reverses_action": ex.get("action"),
            "strike": ex.get("strike"), "contracts": ex.get("contracts"),
            "source": ingest.SOURCE_BROKER_MANUAL, "reason": reason,
            "mode": "live",
        }
        stored = log.append_execution(rev)
        reversed_ids.append(stored["id"])

        state = log.load_state()
        position = _ensure_position(state, ticker)
        _reverse_execution_effect(state, position, ex)
        # Annotate the reversed execution (provenance only — economics untouched).
        for e in state.get("executions") or []:
            if e.get("id") == ex.get("id"):
                e["reversed_by"] = stored["id"]
        log.recompute_derived(state)
        log.save_state(state)

    # Drop the reversed transactions from the dedupe ledger.
    state = log.load_state()
    ledger = state.get("ingested_transactions") or {}
    for t in txn_ids:
        ledger.pop(t, None)
    log.save_state(state)
    _heal_positions([ex.get("ticker") for ex in live])
    return {"success": True, "status": "reversed", "proposal_id": proposal_id,
            "reversed_execution_ids": reversed_ids, "transaction_ids": txn_ids}


def _reverse_execution_effect(state: dict, position: dict, ex: dict) -> None:
    """Invert the position mutation an adopted execution made.

    sell_short / buy_leap ADDED a leg -> remove it. close_short / close_leap
    REMOVED a leg -> re-add it, reconstructing a leap leg's cost basis + entry
    extrinsic from the original immutable buy_leap so the extrinsic accounting is
    exact, never zeroed."""
    action = ex.get("action")
    strike = ex.get("strike")
    contracts = int(ex.get("contracts") or 0)
    expiration = ex.get("expiration") or ex.get("expiry")
    if action == "sell_short":
        _remove_short_leg(position, strike, expiration, contracts)
    elif action == "buy_leap":
        _remove_leap_leg(position, strike, expiration, contracts)
    elif action == "close_short":
        _readd_short_leg(position, ex)
    elif action == "close_leap":
        _readd_leap_leg(state, position, ex)
    if position.get("status") == "closed" and (
            log.leap_legs(position) or position.get("short_calls")
            or int((position.get("shares") or {}).get("count") or 0)):
        position["status"] = "open"


def _remove_short_leg(position, strike, expiration, contracts) -> None:
    """Remove the short leg an adopted sell_short added. Matches on strike (and
    expiration + contracts when known); the sell_short execution doesn't always
    carry an expiration, so expiration is only required when present on both."""
    def _exp_ok(sc):
        return not expiration or _exp_eq(sc.get("expiration"), expiration)
    shorts = position.get("short_calls") or []
    # Tightest match first (strike + expiration + contract count), then loosen.
    for want_exp, want_qty in ((True, True), (True, False), (False, False)):
        for sc in list(shorts):
            if not _strike_eq(sc.get("strike"), strike):
                continue
            if want_exp and not _exp_ok(sc):
                continue
            if want_qty and int(sc.get("contracts") or 0) != contracts:
                continue
            shorts.remove(sc)
            return


def _remove_leap_leg(position, strike, expiration, contracts) -> None:
    legs = log.leap_legs(position)
    for leg in list(legs):
        if _strike_eq(leg.get("strike"), strike) and _exp_eq(leg.get("expiration"), expiration):
            have = int(leg.get("contracts") or 0)
            if have <= contracts:
                legs.remove(leg)
            else:
                leg["contracts"] = have - contracts
            position["leap_legs"] = legs
            position["leap"] = legs[0] if legs else None
            return


def _readd_short_leg(position, ex) -> None:
    position.setdefault("short_calls", []).append({
        "strike": ex.get("strike"), "contracts": int(ex.get("contracts") or 0),
        "open_date": str(ex.get("date") or log.utcnow())[:10],
        "expiration": ex.get("expiration"),
        "entry_extrinsic_per_share": ex.get("extrinsic_sold"),
        "entry_premium_total": ex.get("close_total"),
        "current_cost": ex.get("close_total"),
        "restored": True,
    })


def _readd_leap_leg(state, position, ex) -> None:
    """Re-add a leap leg a close_leap removed, restoring cost basis + entry
    extrinsic from the ORIGINAL buy_leap in the immutable log (so the payback/burn
    accounting is exact)."""
    strike = ex.get("strike")
    expiration = ex.get("expiration")
    contracts = int(ex.get("contracts") or 0)
    orig = _original_buy_leap(state, ex.get("ticker"), strike, expiration)
    cost_basis = float(ex.get("cost_basis") or (orig.get("execution_total") if orig else 0) or 0)
    per_contract_extrinsic = 0.0
    if orig and int(orig.get("contracts") or 0):
        per_contract_extrinsic = float(orig.get("extrinsic_captured") or 0) / int(orig["contracts"])
    extrinsic_at_entry = round(per_contract_extrinsic * contracts, 2)
    legs = log.leap_legs(position)
    legs.append({
        "strike": strike, "contracts": contracts, "cost_basis": round(cost_basis, 2),
        "current_bid": round(cost_basis, 2), "expiration": expiration,
        "entry_date": (str(orig.get("date"))[:10] if orig else log.utcnow()[:10]),
        "extrinsic": extrinsic_at_entry, "extrinsic_at_entry": extrinsic_at_entry,
        "extrinsic_collected_to_date": 0, "restored": True,
    })
    position["leap_legs"] = legs
    position["leap"] = legs[0]


def _original_buy_leap(state, ticker, strike, expiration) -> dict | None:
    """The most recent immutable buy_leap for (ticker, strike, expiration) — the
    authoritative source of a restored leap leg's entry economics."""
    best = None
    for e in state.get("executions") or []:
        if e.get("action") == "buy_leap" and (e.get("ticker") or "").upper() == (ticker or "").upper() \
                and _strike_eq(e.get("strike"), strike) and _exp_eq(e.get("expiration"), expiration):
            best = e
    return best


def _exp_eq(a, b) -> bool:
    return str(a or "")[:10] == str(b or "")[:10]


def _heal_positions(tickers) -> None:
    """After an operation changed the log, rebuild any position that drifted
    from it — only where Schwab's last holdings agree (position_heal)."""
    import position_heal
    position_heal.after_log_change(tickers)


def void_executions(ids, reason: str | None = None, *, heal: bool = True) -> dict:
    """Mark executions EXCLUDED — an append-only 'soft delete'. Voided executions
    drop out of the history views and the derived ledgers (recompute_derived skips
    ``excluded``), while the immutable record is preserved for audit. Use it to
    prune pre-trading test/setup entries so the history starts at the first real
    trade. It does NOT remove a leg from a live position (positions are maintained
    separately); if a voided execution had established a leg, follow with a
    position rebuild. A voided execution can be restored (``restore=True``)."""
    ids = {str(i) for i in (ids or [])}
    if not ids:
        raise ValueError("no execution ids to void")
    reason = (reason or "voided pre-trading/test entry").strip()
    state = log.load_state()
    found, voided, tickers = set(), [], set()
    for e in state.get("executions") or []:
        if e.get("id") in ids:
            found.add(e["id"])
            tickers.add(e.get("ticker"))
            if not e.get("excluded"):
                e["excluded"] = True
                e["void_reason"] = reason
                e["voided_at"] = log.utcnow()
                voided.append(e["id"])
    missing = ids - found
    if missing:
        raise ValueError(f"unknown execution id(s): {', '.join(sorted(missing))}")
    log.recompute_derived(state)
    log.save_state(state)
    if heal:
        _heal_positions(tickers)
    return {"success": True, "status": "voided", "voided": voided, "count": len(voided)}


def restore_executions(ids) -> dict:
    """Un-void previously excluded executions (clears the ``excluded`` flag)."""
    ids = {str(i) for i in (ids or [])}
    if not ids:
        raise ValueError("no execution ids to restore")
    state = log.load_state()
    restored, tickers = [], set()
    for e in state.get("executions") or []:
        if e.get("id") in ids and e.get("excluded"):
            tickers.add(e.get("ticker"))
            e["excluded"] = False
            e.pop("void_reason", None)
            e.pop("voided_at", None)
            restored.append(e["id"])
    log.recompute_derived(state)
    log.save_state(state)
    _heal_positions(tickers)
    return {"success": True, "status": "restored", "restored": restored}


# ---------------------------------------------------------------------------
# A booked roll that never filled at the broker
#
# Every roll that did NOT go through the live two-leg ticket — the paper/logged
# path, or a live-flagged book whose Schwab connection could not transmit — is
# committed the instant it is submitted, at the quoted mids
# (``roll_alloc_method == "mid"``). That is a CLAIM, not a fill: if the order the
# operator placed at Schwab never filled, the book says "rolled" while the old
# call is still out there — and on expiration Friday it gets assigned. A live
# roll that actually filled always carries a broker allocation method instead
# ("broker_per_leg" / "proportional_to_mid" / "staged_estimate"), so it can never
# be mistaken for one of these and undone.
# ---------------------------------------------------------------------------
_UNCONFIRMED_ROLL_ALLOC = "mid"


def _roll_legs(state: dict, roll_id: str) -> list[dict]:
    return [e for e in state.get("executions") or []
            if e.get("roll_id") == roll_id and not e.get("excluded")
            and e.get("action") in ("close_short", "sell_short")]


def _roll_leg_unconfirmed(e: dict) -> bool:
    return (e.get("roll_alloc_method") == _UNCONFIRMED_ROLL_ALLOC
            and not e.get("order_id") and e.get("source") != "broker_manual")


def _roll_receipt(state: dict, exec_ids: list) -> dict | None:
    """The broker fill receipt (order id + account) that booked these legs."""
    want = {i for i in exec_ids if i}
    for r in reversed(state.get("order_receipts") or []):
        if want & set(r.get("execution_ids") or []):
            return r
    return None


def _broker_confirms_unfilled(receipt: dict | None) -> bool | None:
    """Ask Schwab about the order that "filled" these legs. True when the broker
    says it ended CANCELED / REJECTED / EXPIRED with nothing actually filled;
    False when it filled (or is still working); None when it can't be asked.

    This is how a roll booked off a phantom fill (execution legs on a canceled
    order — see _real_execution_legs) is told apart from a real one: the
    broker's own current record, never the booked prices."""
    if not receipt or not receipt.get("order_id") or not schwab_api.configured():
        return None
    try:
        order = data_handler.broker_client().get_order(receipt.get("account_hash"),
                                                        str(receipt["order_id"]))
    except Exception as e:  # noqa: BLE001 — unverifiable, never assumed unfilled
        log.logger.warning("unfilled-roll check: order %s unreadable (%s)", receipt.get("order_id"), e)
        return None
    raw = (order.get("status") or "").upper()
    if raw not in ("CANCELED", "REJECTED", "EXPIRED"):
        return False
    if order.get("filledQuantity") is not None:
        return _num(order.get("filledQuantity")) <= 0
    return not any(True for _ in _real_execution_legs(order))


def _original_open_for(state: dict, close_ex: dict) -> dict | None:
    """The sell_short that opened the leg ``close_ex`` bought back: the latest
    live (un-voided) sell_short on the same ticker + strike booked before it."""
    ticker = (close_ex.get("ticker") or "").upper()
    before = str(close_ex.get("date") or "")
    best = None
    for e in state.get("executions") or []:
        if (e.get("action") == "sell_short" and not e.get("excluded") and not e.get("reversed_by")
                and (e.get("ticker") or "").upper() == ticker
                and _strike_eq(e.get("strike"), close_ex.get("strike"))
                and str(e.get("date") or "") <= before and e.get("id") != close_ex.get("id")):
            best = e
    return best


def find_unfilled_rolls(ticker: str, state: dict | None = None) -> list[dict]:
    """The rolls on ``ticker`` that were booked without a broker fill behind them
    and are still standing (newest first) — the candidates for
    undo_unfilled_roll. Read-only."""
    state = state or log.load_state()
    ticker = (ticker or "").upper()
    by_roll: dict[str, list[dict]] = {}
    for e in state.get("executions") or []:
        if ((e.get("ticker") or "").upper() == ticker and e.get("roll_id")
                and not e.get("excluded") and e.get("action") in ("close_short", "sell_short")):
            by_roll.setdefault(e["roll_id"], []).append(e)
    pos = log.find_position(state, ticker) or {}
    open_strikes = [sc.get("strike") for sc in pos.get("short_calls") or []]
    out = []
    broker_checks = 0
    for roll_id, legs in sorted(by_roll.items(), key=lambda kv: str(kv[1][0].get("date") or ""),
                                reverse=True):
        close = [e for e in legs if e.get("action") == "close_short"]
        opened = [e for e in legs if e.get("action") == "sell_short"]
        if len(close) != 1 or len(opened) != 1:
            continue
        verified, order_id = "no_order", None
        if not all(_roll_leg_unconfirmed(e) for e in legs):
            # Booked off a broker "fill" — offered only when the call it opened is
            # still on the book AND Schwab now says that order never filled.
            # Bounded: only the newest few are worth a broker read.
            if (broker_checks >= 3
                    or not any(_strike_eq(k, opened[0].get("strike")) for k in open_strikes)):
                continue
            receipt = _roll_receipt(state, [close[0].get("id"), opened[0].get("id")])
            if receipt is None:
                continue
            broker_checks += 1
            if _broker_confirms_unfilled(receipt) is not True:
                continue
            verified, order_id = "broker_unfilled", str(receipt.get("order_id"))
        orig = _original_open_for(state, close[0]) or {}
        to_exp = opened[0].get("expiration")
        if not to_exp:
            # Most booking paths keep the expiry on the position leg, not the
            # execution — read it back off the leg the roll opened.
            pos = log.find_position(state, ticker) or {}
            exps = {sc.get("expiration") for sc in pos.get("short_calls") or []
                    if _strike_eq(sc.get("strike"), opened[0].get("strike"))}
            to_exp = exps.pop() if len(exps) == 1 else None
        out.append({
            "roll_id": roll_id, "ticker": ticker, "booked_at": close[0].get("date"),
            "contracts": int(close[0].get("contracts") or 0),
            "from_strike": close[0].get("strike"), "from_expiration": orig.get("expiration"),
            "to_strike": opened[0].get("strike"), "to_expiration": to_exp,
            "close_id": close[0].get("id"), "open_id": opened[0].get("id"),
            "mode": opened[0].get("mode"), "verified": verified, "order_id": order_id,
        })
    out.sort(key=lambda r: str(r.get("booked_at") or ""), reverse=True)
    return out


def undo_unfilled_roll(ticker: str, roll_id: str, reason: str, *, assigned: bool = False,
                       assigned_on: str | None = None, from_expiration: str | None = None,
                       stock_price=None, diff_ids: list | None = None) -> dict:
    """The roll was booked but never filled at Schwab — take it back off the book.

    Voids both legs (append-only: ``excluded`` + the typed reason, so they drop
    out of every derived ledger but stay on the immutable log), removes the new
    short it opened and puts the old short back exactly as its original
    sell_short booked it. With ``assigned`` the old call — which is what was
    really still open — is then booked as assigned: a close_short at intrinsic
    plus the CALLED_AWAY shares delivery at its strike, dated ``assigned_on``
    (default: the old call's expiration, else the day the roll was booked — a
    roll that fails is usually placed on expiration day) so the payout lands in
    the right week. ``from_expiration`` supplies the old call's expiry when the
    log never recorded it.

    A roll booked off a broker "fill" is undone only when Schwab's own current
    record of that order says it ended canceled/rejected/expired with nothing
    filled (the phantom-fill case — see _real_execution_legs). A filled live
    ticket is the account's truth and is never "undone" here."""
    ticker = (ticker or "").upper()
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("undoing a roll requires a typed reason (logged on both legs)")
    state = log.load_state()
    legs = _roll_legs(state, roll_id)
    if not legs or any((e.get("ticker") or "").upper() != ticker for e in legs):
        raise ValueError(f"no standing {ticker} roll {roll_id!r}")
    close = [e for e in legs if e.get("action") == "close_short"]
    opened = [e for e in legs if e.get("action") == "sell_short"]
    if len(close) != 1 or len(opened) != 1:
        raise ValueError(f"roll {roll_id} is not a single close + open pair — resolve it by hand")
    if not all(_roll_leg_unconfirmed(e) for e in legs):
        receipt = _roll_receipt(state, [e.get("id") for e in legs])
        confirmed = _broker_confirms_unfilled(receipt)
        if confirmed is None:
            raise ValueError(
                f"roll {roll_id} was booked off a broker fill and Schwab can't be asked about "
                "its order right now — a real fill is never undone unverified; try again "
                "once the account is connected")
        if not confirmed:
            raise ValueError(
                f"roll {roll_id} was filled by Schwab — a real fill is never undone; "
                "reconcile it against the broker instead")
    close_ex, open_ex = close[0], opened[0]
    contracts = int(close_ex.get("contracts") or 0)
    orig = _original_open_for(state, close_ex)
    from_expiration = str(from_expiration or (orig or {}).get("expiration") or "")[:10] or None

    # heal=False: the mirror is corrected by hand just below; healing mid-way
    # (before the old short is restored) could restore it twice.
    void_executions([close_ex["id"], open_ex["id"]], f"roll never filled at broker: {reason}",
                    heal=False)

    def _restore(s):
        position = _ensure_position(s, ticker)
        _remove_short_leg(position, open_ex.get("strike"), open_ex.get("expiration"),
                          int(open_ex.get("contracts") or 0))
        if orig is not None:
            position.setdefault("short_calls", []).append({
                "strike": close_ex.get("strike"), "contracts": contracts,
                "open_date": str(orig.get("date") or "")[:10], "expiration": from_expiration,
                "dte": orig.get("dte", 5),
                "entry_extrinsic_per_share": orig.get("entry_extrinsic_per_share"),
                "entry_premium_total": orig.get("premium_total"),
                "current_bid": orig.get("premium_per_share"),
                "current_cost": orig.get("premium_total"),
                "restored": True,
            })
        else:
            _readd_short_leg(position, close_ex)
        if position.get("status") == "closed":
            position["status"] = "active"
        log.recompute_derived(s)
    log.mutate_state(_restore)

    result = {"success": True, "status": "undone", "ticker": ticker, "roll_id": roll_id,
              "voided": [close_ex["id"], open_ex["id"]], "restored_strike": close_ex.get("strike"),
              "restored_expiration": from_expiration}

    if assigned:
        day = str(assigned_on or from_expiration or close_ex.get("date") or "")[:10]
        payload = {"reason": reason}
        if day:
            # After the close on the day it was assigned — the payout buckets
            # into that week, not the day the operator noticed.
            payload["date"] = f"{day}T21:00:00Z"
        mode = "live" if live_transmit() else "logged"
        px = float(stock_price) if stock_price not in (None, "") else None
        booked = _commit_assignment(payload, ticker, close_ex.get("strike"), contracts, px,
                                    mode, "assignment" if px is None else "operator")
        result["assignment"] = {k: booked.get(k) for k in ("execution_ids", "realized_pnl")}

    if diff_ids:
        import reconcile

        def _resolve(s):
            for diff_id in diff_ids:
                _r, d = reconcile._find_diff(s, diff_id)
                if d is not None and d.get("instrument_type") == reconcile.EQUITY and not assigned:
                    continue  # the share count is untouched unless it was assigned
                try:
                    reconcile.mark_diff_resolved(s, diff_id, "unfilled_roll_undone",
                                                 {"roll_id": roll_id, "assigned": bool(assigned)})
                except ValueError:
                    pass  # rolled off the latest report — the correction still stands
            reconcile.reevaluate_freezes(s)
        log.mutate_state(_resolve)
    _heal_positions([ticker])
    return result


def acknowledge_diff(diff_id: str, ack_reason: str) -> dict:
    """Acknowledge a reconciliation diff as a non-issue (typed reason required),
    logged onto the reconciliation record. Lifts the freeze once the position's
    diffs are all resolved/acked. No execution is recorded — nothing changed at
    the broker, the operator is asserting the state is already correct."""
    import reconcile

    state = log.load_state()
    d = reconcile.ack_diff(state, diff_id, ack_reason)
    log.save_state(state)
    return {"success": True, "status": "acknowledged", "diff_id": diff_id, "diff": d}


def _enforce_index_coverage(state, action, payload, ticker, contracts):
    """INDEX mode coverage invariant [HARD_CFM_RULE]: every short call is covered by
    100 shares OF THE SAME FUND — counted from the log (index_ledger.owned_shares and
    replay_short_calls), never the mirror, and never across symbols (SPYM shares
    can't cover a SPY call). Refuses a new call beyond the fund's whole blocks, and
    a share sale that would leave an open call uncovered (use the one-ticket
    unwind for that). No override: there is no reason to be naked."""
    import index_ledger
    t = (ticker or "").upper()
    shares = int(index_ledger.owned_shares(state).get(t, 0))
    open_c = sum(int(l.get("contracts") or 0) for l in replay_short_calls(t, state))
    if action == "sell_short":
        new_c = int(contracts or 0)
        if open_c + new_c > shares // config.SHARES_PER_LOT:
            raise ValueError(
                f"Coverage: {t} has {shares} shares ({shares // config.SHARES_PER_LOT} block(s)) "
                f"and {open_c} call(s) open — selling {new_c} more would leave a call "
                f"uncovered. Calls are only written against whole 100-share blocks of the "
                f"same fund.")
    else:
        sell = int(payload.get("qty") or (int(contracts or 0) * config.SHARES_PER_LOT))
        if open_c and (shares - sell) < open_c * config.SHARES_PER_LOT:
            raise ValueError(
                f"Coverage: selling {sell} {t} shares would leave {open_c} open call(s) "
                f"without 100 shares each. Close the calls with the shares on one ticket "
                f"(unwind) instead.")


def _stash_and_enforce_gate(payload, gate):
    """Stash a Level 5 gate result on the payload (so the booking closure can log
    the override + the checks it overrode) and raise on a blocking failure unless
    an explicit override_reason is supplied. The single raise site for every entry
    path — LEAP and SHARES alike — so the two can't drift apart."""
    payload["_account_gate"] = gate
    if gate["pass"]:
        return
    reason = (payload.get("override_reason") or "").strip()
    if not reason:
        failed = ", ".join(gate["blocking_failures"])
        details = "; ".join(
            f"{c['id']}: {c['label']}" for c in gate["checks"]
            if c["blocking"] and not c["pass"])
        raise ValueError(
            f"Level 5 gate blocked entry ({failed}) — {details}. "
            "Pass override_reason to enter anyway (logged).")


def _enforce_account_gate(payload, ticker, contracts):
    """Run the Level 5 gate for a LEGACY LEAP entry. Blocking failures raise
    ValueError (HTTP 400) unless override_reason is supplied; the gate result is
    stashed on the payload so _buy_leap can log the override + failed checks."""
    import account_gate
    leap_cost_ps = None
    if payload.get("execution_price"):  # per-contract dollars -> per-share
        leap_cost_ps = float(payload["execution_price"]) / 100.0
    _stash_and_enforce_gate(payload, account_gate.evaluate(
        ticker, contracts=contracts,
        leap_cost_per_share=leap_cost_ps,
        weekly_extrinsic_per_share=payload.get("weekly_extrinsic_per_share"),
    ))


def shares_entry_lots(payload) -> int:
    """The round-lot count a ``buy_shares`` payload is buying.

    HARD_CFM_RULE — 100-share atomic lots. A share count that is not a positive
    whole multiple of ``config.SHARES_PER_LOT`` is REJECTED at the operator-facing
    boundary: a fragment can never be sold against (see
    position_manager.covered_lots), so buying one deliberately creates permanently
    uncoverable exposure. This is the ENTRY path only — a broker-side odd lot
    (a partial fill, a corporate action) is still bookable through the
    reconciliation ``adjustment`` path, which carries no size rule."""
    qty = int(payload.get("qty") or payload.get("shares") or 0)
    if qty <= 0 or qty % config.SHARES_PER_LOT:
        raise ValueError(
            f"buy_shares qty must be a positive multiple of {config.SHARES_PER_LOT} "
            f"(got {qty}) — HARD_CFM_RULE: 100-share atomic lots, a sub-lot fragment "
            "can never be covered.")
    return qty // config.SHARES_PER_LOT


def _enforce_shares_account_gate(payload, ticker, stock_price):
    """Run the Level 5 gate for a SHARES entry (schema v21).

    Sized in ROUND LOTS, not contracts: in shares mode the gate's ``contracts``
    argument denominates capital as ``spot x contracts x SHARES_PER_LOT``, so the
    lot count is the right unit. The fill price is passed through as the sizing
    spot — a shares entry costs what is actually being paid, not what a trailing-bar
    estimate implies — and ``position_type=SHARES`` arms the round-lot SIZE-BLOCK,
    which no caller previously enabled."""
    import account_gate
    import position_types
    lots = shares_entry_lots(payload)
    price_ps = payload.get("price_per_share")
    price_ps = float(price_ps) if price_ps is not None else stock_price
    _stash_and_enforce_gate(payload, account_gate.evaluate(
        ticker, contracts=lots,
        weekly_extrinsic_per_share=payload.get("weekly_extrinsic_per_share"),
        position_type=position_types.SHARES,
        stock_price=price_ps,
        income_profile_tag=payload.get("income_profile"),
    ))


def _validate_exit_reason(payload):
    """Normalize + validate the coded exit reason for an operator close, mutating
    ``payload['exit_reason']`` (canonical code) and ``payload['exit_note']`` in
    place. Rules (see exit_reasons.py):
      * a recognized coded reason passes through;
      * a blank reason is treated as OPERATOR_DISCRETION (the operator closed
        without categorizing);
      * an unrecognized non-blank reason is REJECTED (catches typos/legacy text);
      * OPERATOR_DISCRETION requires a typed exit_note — a no-note manual close is
        rejected (mirrors the account gate's typed-override pattern).
    """
    import exit_reasons
    raw = payload.get("exit_reason")
    note = (payload.get("exit_note") or "").strip()
    code = exit_reasons.normalize(raw)
    if code is None:
        if raw and str(raw).strip():
            raise ValueError(
                f"unknown exit_reason '{raw}' — expected one of "
                f"{sorted(exit_reasons.OPERATOR_SELECTABLE)}")
        code = exit_reasons.ExitReason.OPERATOR_DISCRETION  # blank -> discretionary
    if exit_reasons.requires_note(code) and not note:
        raise ValueError(
            f"exit_reason {code} requires a typed exit_note explaining the close "
            "(mirrors the Level-5 typed-override rule).")
    payload["exit_reason"] = code
    payload["exit_note"] = note or None


def _build_leg(payload, ticker, action, strike, contracts, stock_price):
    if action == "buy_leap":
        return _buy_leap(payload, ticker, strike, contracts, stock_price)
    if action == "sell_short":
        return _sell_short(payload, ticker, strike, contracts, stock_price)
    if action == "close_leap":
        return _close_leap(payload, ticker, strike, contracts, stock_price)
    if action == "buy_shares":
        return _buy_shares(payload, ticker, stock_price)
    if action == "sell_shares":
        return _sell_shares(payload, ticker, stock_price)
    return _close_short(payload, ticker, strike, contracts, stock_price)


def _commit(payload, ticker, action, contracts, strike, stock_price, price_source, mode):
    """Record one filled leg: append the immutable execution, apply the position
    mutation, and rebuild the derived ledgers. Shared by the paper path and the
    live fill-confirmation path."""
    execution, position_update = _build_leg(payload, ticker, action, strike, contracts, stock_price)
    execution["mode"] = mode
    execution["price_source"] = price_source
    # Fill-quality provenance for the slippage / mid-fill caveat: a paper fill is
    # booked at the quoted MIDPOINT (fill == mid), a live fill at the broker's
    # actual price. Capturing the reference mid (the placement limit for a live
    # fill; the fill itself for paper) lets realized slippage be measured later.
    execution["fill_assumption"] = "mid" if mode == "logged" else "broker"
    qm = payload.get("quoted_mid_per_share")
    if qm is None and mode == "logged":
        try:
            qm = round(_limit_price(action, payload), 4)
        except (TypeError, ValueError):
            qm = None
    execution["quoted_mid_per_share"] = qm
    # Where the booked stock price came from (placement capture / re-quote at the
    # fill / unavailable) and when — the audit trail for the extrinsic split.
    for k in _SPOT_PROVENANCE_KEYS:
        if payload.get(k) is not None:
            execution[k] = payload[k]
    # Legged-roll linkage: when a roll is executed as two independent single-leg
    # orders (the legacy fallback), each leg carries the shared roll linkage in
    # its payload so the roll ledger treats the pair identically to an atomic roll.
    _stamp_roll_linkage(execution, payload)
    _stamp_source_rec(execution, payload)
    _stamp_manual_reason(execution, payload)
    stored = log.append_execution(execution)
    # Reflect the assigned id back onto the builder's execution dict so an apply()
    # closure that references it (e.g. buy_shares' acquisition_record) can stamp it.
    execution["id"] = stored["id"]

    state = log.load_state()
    position = _ensure_position(state, ticker)
    position_update(position)
    # A position holding NOTHING is not an active position. `_ensure_position`
    # creates a shell before the mutation runs, so any path that creates one and
    # then books no leg (a refused order, an adjustment to zero) used to leave an
    # empty shell showing on the Positions tab as if it were real. This was only
    # called on the put-close path; running it after every commit is what stops a
    # shell being created faster than it can be cleaned up.
    _close_if_empty(position)
    log.recompute_derived(state)
    log.save_state(state)

    return {
        "success": True,
        "status": "filled",
        "execution_id": stored["id"],
        "timestamp": stored["date"],
        "mode": mode,
        "captured_price": stock_price,
        "execution": stored,
    }


def _preview_equity_order(payload, ticker, action, contracts, stock_price):
    """Construct the equity order for a shares base action and, when Schwab is
    configured, run a READ-ONLY previewOrder against the live account — NEVER a
    place_order. Returns {order, preview|preview_error} for operator inspection.
    This migration enables no live equity submission; the preview exists so the
    UNKNOWN equity-order fields (schwab_api.build_equity_order) can be verified
    against a real accepted payload before any transmit path is wired."""
    qty = int(payload.get("qty") or payload.get("shares")
              or (int(contracts or 0) * config.SHARES_PER_LOT))
    limit = payload.get("limit_price")
    if limit is None and payload.get("price_per_share") is not None:
        limit = payload.get("price_per_share")
    order = schwab_api.build_equity_order(INSTRUCTION[action], qty, ticker,
                                          float(limit) if limit is not None else None)
    result = {"order": order, "transmitted": False}
    if schwab_api.configured():
        try:
            client = data_handler.broker_client()
            result["preview"] = client.preview_order(_order_account_hash(client), order)
        except Exception as exc:  # noqa: BLE001 — preview is advisory, never blocks
            result["preview_error"] = str(exc)
    return result


def _dividend_income(payload, ticker):
    """Book a cash dividend received on held shares as its OWN income event —
    kept out of the juice/theta ledger so the income taxonomy stays clean (schema
    v20). Derived into state['dividend_ledger'] by recompute_derived. Never mutates
    holdings; the immutable record is the source of truth. amount OR per_share may
    be supplied (the other is derived from the held-share count)."""
    state = log.load_state()
    position = log.find_position(state, ticker)
    held = int((position.get("shares") or {}).get("count") or 0) if position else 0
    shares_ct = int(payload.get("shares") or held or 0)
    per_share = payload.get("per_share")
    amount = payload.get("amount")
    if amount is None and per_share is not None:
        amount = float(per_share) * shares_ct
    amount = round(float(amount or 0), 2)
    if per_share is None and shares_ct:
        per_share = round(amount / shares_ct, 4)
    execution = {
        "ticker": ticker, "action": "dividend_income",
        "amount": amount, "shares": shares_ct,
        "per_share": round(float(per_share), 4) if per_share is not None else None,
        "ex_date": payload.get("ex_date"), "pay_date": payload.get("pay_date"),
        "source": payload.get("source") or "manual",
    }
    _stamp_source_rec(execution, payload)
    stored = log.append_execution(execution)
    return {"success": True, "status": "recorded", "execution_id": stored["id"],
            "amount": amount, "execution": stored}


def _commit_shares(payload, ticker, action, contracts, strike, stock_price, price_source, mode):
    """Commit a shares base action (buy_shares / sell_shares). Live equity
    submission is NOT enabled by this migration: in a live session the equity
    order is CONSTRUCTED and PREVIEWED only (never transmitted) and the fill is
    booked as the honest logged path. Any preview is attached for inspection."""
    preview = None
    if mode == "live":
        try:
            preview = _preview_equity_order(payload, ticker, action, contracts, stock_price)
        except Exception as exc:  # noqa: BLE001 — a preview must never block booking
            preview = {"error": str(exc)}
    # MODE DESCRIBES WHAT HAPPENED, NOT WHAT THE SESSION WAS CONFIGURED FOR.
    # Nothing was transmitted here — a live session previewed the order and booked
    # it. Recording "live" would claim a broker fill that never occurred: the UI
    # keys its "RECORDED, no order sent" message off this field, and
    # `reconcile._ticker_liveness` keys reconciliation off it, so a wrong value
    # both misleads the operator and tells reconciliation to expect shares the
    # broker does not hold.
    result = _commit(payload, ticker, action, contracts, strike, stock_price,
                     price_source, "logged")
    if preview is not None:
        result["equity_order_preview"] = preview
    return result


def _commit_one(execution, apply, ticker, mode, price_source):
    """Append one immutable execution, apply its position mutation, recompute, and
    persist — the append->load->apply->recompute->save contract of _commit, reused
    when a committer stages several legs in sequence (e.g. an assignment)."""
    execution["mode"] = mode
    execution["price_source"] = price_source
    stored = log.append_execution(execution)
    execution["id"] = stored["id"]
    state = log.load_state()
    position = _ensure_position(state, ticker)
    apply(position)
    log.recompute_derived(state)
    log.save_state(state)
    return stored


def _commit_assignment(payload, ticker, strike, contracts, stock_price, mode, price_source):
    """Book a covered-call assignment on a SHARES base: the short call is exercised
    (the full premium is kept) and owned shares are delivered at the strike — a
    clean delivery, not a synthetic short. Two immutable records land so both the
    juice ledger and realized share P&L stay correct:

      1) a close_short at intrinsic (extrinsic_paid_back == 0 -> the full extrinsic
         sold is realized juice), tagged ``assigned``, which drops the covering leg;
      2) the CALLED_AWAY shares delivery at the strike (realized P&L vs lot basis).
    """
    state = log.load_state()
    position = _ensure_position(state, ticker)
    n = int(contracts or 0)
    strike_f = float(strike or 0)
    committed = []

    match = None
    for sc in position.get("short_calls", []):
        if _strike_eq(sc.get("strike"), strike_f):
            match = sc
            break
    if match is not None:
        sc_contracts = n or int(match.get("contracts") or 0)
        intrinsic_ps = max((stock_price or strike_f) - strike_f, 0)
        se, sa = _close_short({"close_price_per_share": round(intrinsic_ps, 4),
                               "expiration": match.get("expiration")},
                              ticker, strike_f, sc_contracts, stock_price)
        se["assigned"] = True
        if payload.get("date"):
            se["date"] = payload["date"]
        # Booked from the assignment itself: the operator's price at the event,
        # else the strike (a call assigned is at/through its strike by definition).
        se["stock_price_source"] = (f"assignment:{price_source}" if stock_price is not None
                                    else "assignment:strike")
        committed.append(_commit_one(se, sa, ticker, mode, price_source)["id"])
        n = n or sc_contracts

    de, da = _shares_assigned_leg(payload, ticker, strike_f, n, stock_price)
    if payload.get("date"):
        de["date"] = payload["date"]
    stored = _commit_one(de, da, ticker, mode, price_source)
    committed.append(stored["id"])

    return {"success": True, "status": "filled", "execution_ids": committed,
            "execution_id": committed[-1], "mode": mode, "captured_price": stock_price,
            "realized_pnl": de["realized_pnl"], "execution": stored}


# ---------------------------------------------------------------------------
# Cash-secured put lifecycle (schema v22, Stage 1 — TRACK)
#
# THREE APPEND-ONLY TYPED EVENTS AND NO ORDER PATH. Stage 1 exists to represent a
# put opened MANUALLY in Schwab, so nothing here constructs, prices, previews or
# submits an order — `put_opened` is a booking of a fill that already happened,
# exactly like the `adjustment` and `dividend_income` paths above. Order placement
# is Stage 3, behind CSP_ORDER_PLACEMENT_ENABLED, and that flag does not exist yet.
#
# The formulas are REUSED, not restated: collateral and the collateral-denominated
# yield live in `scan_verdict.put_collateral` / `put_juice_pct`, which the scan's
# route selector already calls. One definition, two callers — a second copy here
# would be the first place the advisory number and the booked number could drift.
# ---------------------------------------------------------------------------
def _put_extras(payload: dict) -> dict:
    """Optional put fields: the strategy tag and the commission paid."""
    out = {}
    strat = str(payload.get("strategy") or "").strip()
    if strat:
        out["strategy"] = strat[:40]
    fee = payload.get("commission")
    if fee not in (None, ""):
        try:
            fee = float(fee)
        except (TypeError, ValueError):
            raise ValueError("commission must be a number") from None
        if fee < 0 or fee != fee:
            raise ValueError("commission can't be negative")
        out["commission"] = round(fee, 2)
    for k in ("roll_id", "broker_order_id", "booked_by", "entry_id", "roll_kind"):
        v = str(payload.get(k) or "").strip()
        if v:
            out[k] = v[:80]
    return out


def book_flywheel_put_expired(ticker: str, strike: float, expiration: str, contracts: int,
                              booked_by: str = "auto_expiry") -> dict:
    """Record a flywheel put that EXPIRED WORTHLESS (csp_outcomes, on Schwab
    evidence). Booking only — an expired option has nothing to trade, so this
    never goes through the placement path even when put placement is enabled."""
    stock_price, _src = _capture_price(ticker, None, at_order_time=False)
    out = _put_closed({"reason": "expired_worthless", "expiration": expiration,
                       "strategy": "csp_flywheel", "booked_by": booked_by},
                      ticker, strike, contracts, stock_price)
    _heal_positions([ticker])
    return out


def book_flywheel_profit_take(ticker: str, old_strike: float, old_expiration: str, contracts: int,
                           debit_per_share: float, new: dict | None = None,
                           premium_per_share: float | None = None, order_id: str | None = None,
                           roll_id: str | None = None) -> dict:
    """Book a FILLED profit roll (or close-only) that csp_autoroll placed for an
    index-mode flywheel put: put_closed (reason closed_profit_take) and, for a roll,
    put_opened for next week's put — both mode "live" (they WERE placed and filled
    at Schwab, so reconciliation checks them), both tagged with the broker order id
    and one roll id. Never places anything itself; the order already filled."""
    stock_price, _src = _capture_price(ticker, None, at_order_time=False)
    common = {"strategy": "csp_flywheel", "roll_id": roll_id, "broker_order_id": order_id}
    closed = _put_closed({"reason": "closed_profit_take", "expiration": old_expiration,
                          "debit_per_share": debit_per_share, **common},
                         ticker, old_strike, contracts, stock_price, mode="live")
    opened = None
    if new:
        opened = _put_opened({"expiration": new["expiration"], "premium_per_share": premium_per_share,
                              "source": "csp_autoroll", **common},
                             ticker, new["strike"], contracts, stock_price, mode="live")
    _heal_positions([ticker])
    return {"closed": closed, "opened": opened}


def book_flywheel_defensive_roll(ticker: str, old_strike: float, old_expiration: str, contracts: int,
                                 debit_per_share: float, new_strike: float, new_expiration: str,
                                 premium_per_share: float, order_id: str | None = None,
                                 roll_id: str | None = None, lots: list[int] | None = None) -> dict:
    """Book a FILLED operator roll of an under-water flywheel put (csp_roll placed
    it after the operator confirmed, always for a net credit): one put_closed per
    open fill (lot) at the old strike/expiration — newest first, the order
    ``csp_flywheel.campaigns`` matches them in — then ONE put_opened for the new
    put. All mode "live", tagged csp_flywheel with the broker order id, one roll id
    and ``roll_kind: "defensive"`` (the one-roll-per-campaign rule counts those).
    ``lots`` are the open fills' contract counts, newest first (the caller reads
    them from the campaign — the decision path never imports the strategy layer).
    Never places anything itself; the order already filled."""
    stock_price, _src = _capture_price(ticker, None, at_order_time=False)
    t = str(ticker).upper()
    common = {"strategy": "csp_flywheel", "roll_id": roll_id, "broker_order_id": order_id,
              "roll_kind": "defensive"}
    left = int(contracts)
    closed = []
    for lot in lots or []:
        if left <= 0:
            break
        n = min(left, int(lot or 0))
        if n <= 0:
            continue
        closed.append(_put_closed({"reason": "closed_manual", "expiration": old_expiration,
                                   "debit_per_share": debit_per_share, **common},
                                  t, old_strike, n, stock_price, mode="live"))
        left -= n
    if left > 0:   # the log knew fewer lots than were filled — close the rest in one
        closed.append(_put_closed({"reason": "closed_manual", "expiration": old_expiration,
                                   "debit_per_share": debit_per_share, **common},
                                  t, old_strike, left, stock_price, mode="live"))
    opened = _put_opened({"expiration": new_expiration, "premium_per_share": premium_per_share,
                          "source": "csp_roll", **common},
                         t, new_strike, int(contracts), stock_price, mode="live")
    _heal_positions([t])
    return {"closed": closed, "opened": opened}


def book_flywheel_put_opened(ticker: str, strike: float, expiration: str, contracts: int,
                             premium_per_share: float, order_id: str | None = None,
                             entry_id: str | None = None, entry_context: dict | None = None) -> dict:
    """Book a FILLED one-tap flywheel put entry (csp_entry placed it after the
    operator confirmed): put_opened, mode "live" (it WAS placed and filled at
    Schwab, so reconciliation checks it), tagged csp_flywheel with the broker
    order id. Never places anything itself; the order already filled."""
    stock_price, _src = _capture_price(ticker, None, at_order_time=False)
    out = _put_opened({"expiration": expiration, "premium_per_share": premium_per_share,
                       "strategy": "csp_flywheel", "source": "csp_entry",
                       "broker_order_id": order_id, "entry_id": entry_id,
                       "entry_context": entry_context},
                      ticker, strike, contracts, stock_price, mode="live")
    _heal_positions([ticker])
    return out


_PUT_CLOSE_REASONS = ("expired_worthless", "closed_gate_failure",
                      "closed_structural", "closed_manual",
                      # The index-mode put flywheel's 80%-captured profit roll/close
                      # (csp_autoroll) — always for a profit, never a defensive roll.
                      "closed_profit_take")


def _enforce_put_ticket_gates(payload, ticker, strike, expiration, contracts):
    """The ticket-time gates for a PLACED put (Stage 3). No-ops when the flag is
    off, because nothing is being placed.

    SCAN OUTPUT IS ADVISORY; THE EXECUTOR ENFORCES. The scan's route selector may
    have said "sell a put here" hours ago on a memoized sweep. This re-runs the
    FULL veto set against fresh values at the moment of the ticket, exactly as the
    Level-5 account gate is re-run for a shares entry. A put is a synthetic long
    position and earns no exemption for being an option.

    Three gates, in the order a rejection is cheapest:

      1. WEEKLY EXPIRIES ONLY. Longer duration lowers per-week premium and
         lengthens the window in which you are committed to a chart you cannot
         re-check. A monthly put is a different trade wearing this one's clothes.
      2. THE FULL VETO SET, re-evaluated now.
      3. PUT-SIDE SPREAD vs the tradeability floor. Put-side spreads are wider
         than call-side on many names, and a weekly cadence compounds the
         crossing cost hard — the round trip is paid 52 times a year.
    """
    if not config.CSP_ORDER_PLACEMENT_ENABLED:
        return
    import market_calendar
    import scan_verdict

    # 1. Weekly expiries only.
    try:
        exp = datetime.strptime(str(expiration)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"put order needs a parseable expiration, got {expiration!r}")
    dte = (exp - datetime.now(timezone.utc).date()).days
    if dte > config.PUT_MAX_DTE:
        raise ValueError(
            f"Refusing a {dte}-DTE put on {ticker}: weekly expiries only "
            f"(max {config.PUT_MAX_DTE} DTE). A longer-dated put pays less per week "
            f"and commits capital across a window you cannot re-check.")
    if not market_calendar.is_trading_day(exp):
        raise ValueError(f"{expiration} is not a trading day — check the expiry.")

    # 2. The FULL veto set, re-evaluated at the ticket.
    import data_handler
    import indicators
    import kill_switch
    import stock_lights
    df = data_handler.get_daily(ticker)
    price = indicators.last(df)
    ma50 = indicators.sma(df, config.GENIUS_SLOW_MA)
    ma200 = indicators.sma(df, stock_lights.MA200_WINDOW)
    try:
        rs = kill_switch.evaluate(ticker).get("rs3m_vs_spy")
    except Exception:  # noqa: BLE001 — an RS miss reads as unknown (fails open)
        rs = None
    import screening
    reg = screening.regime()
    regime_color = reg.get("published_regime") or reg.get("status")
    blocks = scan_verdict.evaluate(
        regime_color=regime_color, rs3m_vs_spy=rs,
        below_ma50=None if (price is None or ma50 is None) else bool(price < ma50),
        below_ma200=None if (price is None or ma200 is None) else bool(price < ma200),
        price=price, line_in_the_sand=payload.get("line_in_the_sand"),
        has_weeklies=payload.get("has_weeklies"),
        spread_pct=payload.get("spread_pct"),
        stale=payload.get("stale"),
        account_gate=payload.get("_account_gate"))
    composed = scan_verdict.compose(blocks)
    if not scan_verdict.is_eligible(composed):
        raise ValueError(
            f"Refusing to write a put on {ticker}: the entry rules refuse this name "
            f"right now ({', '.join(composed['blocked_by'])}). The scan is advisory; "
            f"the ticket enforces.")

    # 3. Put-side spread vs the tradeability floor.
    spread_pct = payload.get("put_spread_pct")
    if (spread_pct is not None
            and float(spread_pct) > config.TRADEABILITY_MAX_SPREAD_PCT):
        raise ValueError(
            f"Refusing a put on {ticker}: put-side spread {float(spread_pct):.1f}% is "
            f"above the {config.TRADEABILITY_MAX_SPREAD_PCT:.1f}% tradeability floor. "
            f"Put-side spreads run wider than call-side, and a weekly cadence pays "
            f"the round trip 52 times a year.")


def _put_leg(position: dict, strike, expiration=None) -> dict | None:
    """The matching open short-put leg on a position, or None."""
    for leg in position.get("short_puts") or []:
        if _strike_eq(leg.get("strike"), strike) and (
                expiration is None or _exp_eq(leg.get("expiration"), expiration)):
            return leg
    return None


def _put_opened(payload, ticker, strike, contracts, stock_price, mode="logged"):
    """Book a short put opened at the broker. Collateral is committed; no shares.

    PREMIUM IS NOT NETTED INTO ANYTHING [HARD_CFM_RULE]. It is recorded as its own
    field on its own event and stays visible as INCOME. If this put is later
    assigned, the shares' cost basis is the STRIKE — see `_put_assigned` — and the
    premium remains separately booked. Netting would turn an income record into a
    discount and delete the income.

    TAX NOTE: for TAX purposes premium received DOES reduce the basis of shares
    acquired by assignment, and an assignment shortly after exiting the same name
    can additionally trigger a wash-sale adjustment. **This application is not the
    tax record** and models neither. Take the execution log to a tax professional.
    """
    import scan_verdict
    n = int(contracts or 0)
    if n <= 0:
        raise ValueError("contracts must be > 0 for put_opened")
    strike_f = float(strike or 0)
    if strike_f <= 0:
        raise ValueError("strike must be > 0 for put_opened")
    expiration = _norm_exp(payload.get("expiration"))
    if not expiration:
        raise ValueError("expiration is required for put_opened")

    premium_ps = float(payload.get("premium_per_share") or 0)
    collateral = scan_verdict.put_collateral(strike_f, n)

    execution = {
        "ticker": ticker, "action": "put_opened",
        "strike": strike_f, "expiration": expiration, "contracts": n,
        # Per share AND whole-position, both stored, because every other leg in
        # this codebase stores per-share and every capital figure is whole-position
        # (see units.py). Deriving one from the other at read time is where the
        # x100 drifts.
        "premium_per_share": round(premium_ps, 4),
        "premium_total": round(units.total_dollars(premium_ps, n), 2),
        "collateral": collateral,
        # Collateral-denominated yield — a DIFFERENT denominator from the
        # covered-call floor (share cost) and deliberately a different constant.
        "yield_on_collateral_pct": scan_verdict.put_juice_pct(premium_ps, strike_f),
        "stock_price": stock_price,
        "entry_route": "csp",
        # Entry provenance, frozen at open so a later calibration pass can ask what
        # the tape and the chart looked like when this put was written.
        "regime_at_entry": payload.get("regime_at_entry"),
        "extension_from_ma21": payload.get("extension_from_ma21"),
        "benchmark_config_version": payload.get("benchmark_config_version"),
        # Where the collateral actually sits and what it earns. Idle cash at a
        # near-zero sweep rate versus a money-market fund is a real cost that is
        # otherwise invisible; recorded when the operator supplies it, never
        # guessed (the provider does not expose it today).
        "collateral_venue": payload.get("collateral_venue"),
        # The flywheel's entry snapshot (lights, delta, IV, rules version) — what
        # the spec's per-put record and the "light turned red since entry" rule read.
        **({"entry_context": payload["entry_context"]} if payload.get("entry_context") else {}),
        "collateral_yield_pct": payload.get("collateral_yield_pct"),
        # Which put strategy wrote it (e.g. the index-mode put flywheel, buying by
        # puts) and the broker commission, when the operator supplies them.
        # Additive, display-only: nothing here changes how the put is booked.
        **_put_extras(payload),
    }

    def apply(position):
        # The tag is stamped ONLY here. `position_types.of` never infers a put from
        # shape, so a position that never traversed this function stays legacy-
        # shaped and visibly wrong rather than silently becoming a put.
        if not (position.get("shares") or {}).get("count") and not log.leap_legs(position):
            position["position_type"] = position_types.CASH_SECURED_PUT
        position.setdefault("short_puts", []).append({
            "strike": strike_f, "expiration": expiration, "contracts": n,
            "premium_per_share": round(premium_ps, 4),
            "collateral": collateral,
            "opened_date": log.utcnow()[:10],
            "source": payload.get("source") or "manual",
        })

    # MODE IS NOT A CONSTANT. It decides whether reconciliation checks this leg
    # against the broker (`reconcile._ticker_liveness`) and what the UI tells the
    # operator happened. Hard-coding "logged" meant a put that really WAS placed
    # and filled got booked as paper: excluded from reconciliation, and reported
    # as "no order was sent" for an order that was.
    stored = _commit_one(execution, apply, ticker, mode,
                         "schwab" if mode == "live" else "operator")
    return {"success": True, "status": "filled", "execution_id": stored["id"],
            "mode": "logged", "captured_price": stock_price, "execution": stored}


def _put_closed(payload, ticker, strike, contracts, stock_price, mode="logged"):
    """Book a short put closed or expired. Releases the collateral.

    ``reason`` is a closed enum, validated here at the operator-facing boundary so
    an unrecognized reason is rejected BEFORE anything is appended — the same
    discipline `_validate_exit_reason` applies to share exits.

    There is deliberately NO debit roll path. A put rolled for a DEBIT is a
    Martingale structure: it converts a bounded mistake into an unbounded one by
    paying to take on more downside in the same name. The only rolls booked here
    are CREDIT rolls — the auto-roll's profit take (csp_autoroll) and the
    operator's confirmed roll of an under-water put to the same or a LOWER strike
    (csp_roll: never more contracts, never a debit, one per campaign).
    """
    import scan_verdict
    reason = (payload.get("reason") or "").strip()
    if reason not in _PUT_CLOSE_REASONS:
        raise ValueError(f"reason must be one of {list(_PUT_CLOSE_REASONS)}")

    state = log.load_state()
    position = log.find_position(state, ticker)
    leg = _put_leg(position, strike, payload.get("expiration")) if position else None
    if leg is None:
        raise ValueError(f"no open short put on {ticker} at strike {strike}")

    n = int(contracts or 0) or int(leg.get("contracts") or 0)
    strike_f = float(leg.get("strike"))
    debit_ps = float(payload.get("debit_per_share") or 0)
    premium_ps = float(leg.get("premium_per_share") or 0)

    execution = {
        "ticker": ticker, "action": "put_closed",
        "strike": strike_f, "expiration": leg.get("expiration"), "contracts": n,
        "reason": reason,
        "debit_per_share": round(debit_ps, 4),
        "debit_total": round(units.total_dollars(debit_ps, n), 2),
        # Realized premium = what was received minus what it cost to be rid of it.
        # Expiring worthless pays no debit, so the full premium realizes.
        "realized_premium": round(units.total_dollars(premium_ps - debit_ps, n), 2),
        "collateral": scan_verdict.put_collateral(strike_f, n),
        "stock_price": stock_price,
        **_put_extras(payload),
    }

    def apply(pos):
        legs = pos.get("short_puts") or []
        for i, l in enumerate(legs):
            if _strike_eq(l.get("strike"), strike_f) and _exp_eq(
                    l.get("expiration"), leg.get("expiration")):
                remaining = int(l.get("contracts") or 0) - n
                if remaining > 0:
                    l["contracts"] = remaining
                else:
                    legs.pop(i)
                break
        _close_if_empty(pos)

    # MODE IS NOT A CONSTANT. It decides whether reconciliation checks this leg
    # against the broker (`reconcile._ticker_liveness`) and what the UI tells the
    # operator happened. Hard-coding "logged" meant a put that really WAS placed
    # and filled got booked as paper: excluded from reconciliation, and reported
    # as "no order was sent" for an order that was.
    stored = _commit_one(execution, apply, ticker, mode,
                         "schwab" if mode == "live" else "operator")
    return {"success": True, "status": "filled", "execution_id": stored["id"],
            "mode": "logged", "captured_price": stock_price, "execution": stored}


def _put_assigned(payload, ticker, strike, contracts, stock_price, mode="logged"):
    """Book a short put assignment: collateral converts into shares AT THE STRIKE.

    EARLY AND EXPIRY ASSIGNMENT ARE THE SAME EVENT here, deliberately. Early
    assignment on a short put is more likely than intuition suggests when short
    rates are elevated — the holder earns interest on the strike proceeds against
    the put's remaining extrinsic — so a path that only handled expiry-day
    assignment would be wrong on exactly the cases that surprise you.

    Cost basis is the STRIKE, not the strike net of premium. See `_put_opened` for
    why, and for the tax boundary.

    The handoff is to the EXISTING covered-call machinery, UNMODIFIED: this writes
    a shares lot in the same shape `_buy_shares` writes, retags the position
    SHARES, and stops. Nothing downstream needs to know the shares arrived by
    assignment rather than by purchase — which is the point.
    """
    import scan_verdict
    state = log.load_state()
    position = log.find_position(state, ticker)
    leg = _put_leg(position, strike, payload.get("expiration")) if position else None
    if leg is None:
        raise ValueError(f"no open short put on {ticker} at strike {strike}")

    n = int(contracts or 0) or int(leg.get("contracts") or 0)
    strike_f = float(leg.get("strike"))
    shares_received = n * config.SHARES_PER_LOT
    assigned_date = str(payload.get("assignment_date") or log.utcnow()[:10])[:10]

    execution = {
        "ticker": ticker, "action": "put_assigned",
        "strike": strike_f, "expiration": leg.get("expiration"), "contracts": n,
        "shares_received": shares_received,
        # THE STRIKE. Not the strike minus premium.
        "cost_basis_per_share": round(strike_f, 4),
        "execution_total": round(strike_f * shares_received, 2),
        "assignment_date": assigned_date,
        "transition_target": position_types.SHARES,
        "collateral": scan_verdict.put_collateral(strike_f, n),
        # The premium stays its own figure and is realized in full: it was earned
        # whether or not the shares arrived.
        "realized_premium": round(
            units.total_dollars(float(leg.get("premium_per_share") or 0), n), 2),
        "stock_price": stock_price,
        **_put_extras(payload),
    }

    def apply(pos):
        legs = pos.get("short_puts") or []
        for i, l in enumerate(legs):
            if _strike_eq(l.get("strike"), strike_f) and _exp_eq(
                    l.get("expiration"), leg.get("expiration")):
                remaining = int(l.get("contracts") or 0) - n
                if remaining > 0:
                    l["contracts"] = remaining
                else:
                    legs.pop(i)
                break
        shares = pos.setdefault("shares", {
            "count": 0, "cost_basis_per_share": None, "cap": config.SHARE_CAP,
            "pct_to_cap": 0, "acquisition_records": []})
        shares.setdefault("acquisition_records", [])
        old_count = int(shares.get("count") or 0)
        old_cb = float(shares.get("cost_basis_per_share") or 0)
        new_count = old_count + shares_received
        shares["cost_basis_per_share"] = round(
            (old_count * old_cb + shares_received * strike_f) / new_count, 4)
        shares["count"] = new_count
        cap = int(shares.get("cap") or config.SHARE_CAP)
        shares["cap"] = cap
        shares["pct_to_cap"] = round(new_count / cap * 100) if cap else 0
        shares["acquisition_records"].append({
            "date": assigned_date, "qty": shares_received,
            "price": round(strike_f, 4), "source": "put_assignment",
            "execution_id": execution.get("id"),
        })
        # THE HANDOFF. From here the position is an ordinary SHARES position and
        # the covered-call machinery engages with no knowledge that a put was ever
        # involved.
        pos["position_type"] = position_types.SHARES
        pos["status"] = "active"

    # MODE IS NOT A CONSTANT. It decides whether reconciliation checks this leg
    # against the broker (`reconcile._ticker_liveness`) and what the UI tells the
    # operator happened. Hard-coding "logged" meant a put that really WAS placed
    # and filled got booked as paper: excluded from reconciliation, and reported
    # as "no order was sent" for an order that was.
    stored = _commit_one(execution, apply, ticker, mode,
                         "schwab" if mode == "live" else "operator")
    return {"success": True, "status": "filled", "execution_id": stored["id"],
            "mode": "logged", "captured_price": stock_price,
            "shares_received": shares_received, "execution": stored}


def close_empty_positions(reason: str = "") -> dict:
    """Close every ACTIVE position that holds nothing, and say which.

    A shell — no shares, no LEAP legs, no short calls, no short puts — is not a
    position; it is a row left behind by a path that created the position record
    before booking a leg that never arrived. It shows on the Positions tab exactly
    like a real holding, which is the whole problem: an operator reading their book
    cannot tell it apart from something they own.

    SAFE BY CONSTRUCTION: it can only close a position that holds nothing, so it
    can never remove a real holding, however it is invoked. Each close appends an
    immutable ``position_cleared`` marker — the execution log stays append-only,
    and the audit trail records that this row was retired and why.
    """
    state = log.load_state()
    cleared = []
    for position in state.get("positions", []):
        if position.get("status") == "closed":
            continue
        before = position.get("status")
        _close_if_empty(position)
        if position.get("status") == "closed" and before != "closed":
            cleared.append(position.get("ticker"))
    if cleared:
        log.save_state(state)
        for ticker in cleared:
            log.append_execution({
                "ticker": ticker, "action": "position_cleared", "mode": "logged",
                "reason": (reason or "empty position with no legs held").strip(),
                "source": "close_empty_positions"})
        state = log.load_state()
        log.recompute_derived(state)
        log.save_state(state)
    return {"cleared": cleared, "count": len(cleared)}


def _close_if_empty(position: dict) -> None:
    """Mark a position closed once it holds no shares, no LEAP legs, no short calls
    and no short puts. The put is the newest of the four and was the one term the
    pre-v22 emptiness test could not see."""
    if (not int((position.get("shares") or {}).get("count") or 0)
            and not log.leap_legs(position)
            and not (position.get("short_calls") or [])
            and not (position.get("short_puts") or [])):
        position["status"] = "closed"


def _stamp_roll_linkage(execution: dict, source: dict) -> None:
    """Copy a legged roll's shared linkage (roll_group_id / roll_leg / roll_reason)
    from a payload or pending record onto a leg's execution, so a legged roll and
    an atomic roll land identical fields in the roll ledger. roll_id (the ledger
    key) mirrors roll_group_id. No-op when there is no roll linkage present."""
    gid = source.get("roll_group_id")
    if gid is None:
        return
    execution["roll_group_id"] = gid
    execution["roll_id"] = gid
    if source.get("roll_leg") is not None:
        execution["roll_leg"] = source["roll_leg"]
    if source.get("roll_reason") is not None:
        execution["roll_reason"] = source["roll_reason"]


def _stamp_source_rec(execution: dict, source: dict) -> None:
    """Passive trust-layer annotation: when the operator staged this action from
    a recommendation card, the payload carries the rec id — copying it onto the
    immutable execution lets resolution matching prefer the exact record the
    operator acted on (fallback matching by type/position/validity still works
    without it). Never changes order behavior; no-op when absent."""
    rid = source.get("source_rec_id")
    if rid:
        execution["source_rec_id"] = str(rid)


def _stamp_manual_reason(execution: dict, source: dict) -> None:
    """Passive trust-layer annotation, the mirror of _stamp_source_rec: when the
    operator is making this move WITHOUT a recommendation behind it, the payload
    may carry a free-text reason — copying it onto the immutable execution lets
    trust_derive.resolve() log it inline on the coverage miss it becomes,
    instead of the operator having to acknowledge the miss after the fact on the
    scoreboard. Never gates or blocks the order; no-op when absent."""
    reason = source.get("manual_reason")
    if reason and str(reason).strip():
        execution["manual_reason"] = str(reason).strip()


def _limit_price(action, payload):
    """Per-share LIMIT price for the order leg. buy_leap/close_leap carry
    per-contract dollars (÷100); the short legs are already per-share."""
    if action == "buy_leap":
        return float(payload.get("execution_price") or 0) / 100.0
    if action == "close_leap":
        return float(payload.get("close_price") or 0) / 100.0
    if action in ("sell_short", "put_opened"):
        return float(payload.get("premium_per_share") or 0)
    if action == "put_closed":
        return float(payload.get("debit_per_share") or 0)
    return float(payload.get("close_price_per_share") or 0)  # close_short


def _live_limit_price(client, action: str, option_symbol: str) -> float:
    """Re-quote the leg at placement and price the LIMIT off the CURRENT bid/ask —
    never the (possibly minutes-stale) chain snapshot the operator staged from. The
    fresh tick-rounded mid (per-share), so the order fits the live market at the
    instant it is sent. Refuses (StaleQuoteError) on a missing / one-sided / crossed
    / stale quote rather than transmitting a bad limit. Mirrors the roll path's F1
    quote validation (the single-leg path had trusted the payload price — the gap
    that let a stale ticket be sent)."""
    quotes = {}
    try:
        quotes = client.get_quotes([option_symbol]) or {}
    except Exception as e:  # noqa: BLE001 — a fetch failure is treated as "no quote"
        log.logger.warning("live re-quote fetch failed for %s: %s", option_symbol, e)
    quote = quotes.get(option_symbol)
    problem = order_pricing.validate_leg_quote(
        quote, symbol=option_symbol, label=action,
        now_ms=_now_ms(), max_age_s=config.QUOTE_MAX_AGE_FOR_ORDER_SECONDS)
    if problem:
        raise StaleQuoteError(action, option_symbol, problem)
    return float(order_pricing.quote_mid(quote))


def _place_live(payload, ticker, action, contracts, strike, stock_price, price_source):
    """Transmit a real single-leg LIMIT order and park it as pending. The fill is
    confirmed (and committed) later via order_status; cancel_order drops it.

    The limit is re-priced off a FRESH quote at send time (``_live_limit_price``),
    not the operator's chain snapshot — so a ticket left open while the market moved
    still transmits at the current bid/ask (or is refused if no fresh quote)."""
    _assert_transmit_allowed(action)
    _guard_resubmit(ticker, action)
    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)

    option_symbol = payload.get("option_symbol")
    if not option_symbol:
        expiration = payload.get("expiration")
        if not expiration:
            raise ValueError(f"{action} live order needs option_symbol or expiration to build the contract")
        # THE SIDE IS DERIVED, NEVER DEFAULTED. See PUT_ACTIONS for why a missed
        # `call=False` here is a silent wrong-contract order rather than an error.
        option_symbol = schwab_api.occ_option_symbol(
            ticker, expiration, strike, call=action not in PUT_ACTIONS)

    staged = _limit_price(action, payload)                       # operator's snapshot price
    limit = _live_limit_price(client, action, option_symbol)     # fresh mid at send time
    order = schwab_api.build_single_leg_order(INSTRUCTION[action], contracts, option_symbol, limit)
    placed = client.place_order(account_hash, order)
    order_id = placed.get("orderId")
    if not order_id:
        raise schwab_api.SchwabError("Schwab accepted the order but returned no order id")

    pending = {
        "payload": payload, "ticker": ticker, "action": action, "contracts": contracts,
        "strike": strike, "stock_price": stock_price, "price_source": price_source,
        "account_hash": account_hash, "option_symbol": option_symbol,
        "limit_price": limit, "staged_limit_price": staged, "placed_at": log.utcnow(),
    }
    # Preserve a legged roll's shared linkage so each leg commits into the roll ledger.
    for k in ("roll_group_id", "roll_leg", "roll_reason"):
        if payload.get(k) is not None:
            pending[k] = payload[k]
    log.save_pending_order(order_id, pending)
    _record_placement(ticker, action, order_id, limit_price=limit,
                      stock_price=stock_price, price_source=price_source,
                      contracts=contracts, strike=strike,
                      expiration=payload.get("expiration"), option_symbol=option_symbol)
    return {
        "success": True,
        "status": "working",
        "order_id": str(order_id),
        "mode": "live",
        "option_symbol": option_symbol,
        "limit_price": limit,
        "staged_limit_price": staged,
        "repriced": bool(staged is not None and abs(limit - staged) > 1e-9),
        # The fill window this order was placed under, so the client polls to the
        # SAME deadline the operator configured rather than its own constant.
        "fill_wait_ms": int(config.ORDER_FILL_WAIT_SECONDS * 1000),
    }


def _equity_limit_price(client, ticker: str) -> float:
    """Price the equity LIMIT off a FRESH quote at send time, never the operator's
    snapshot — the same discipline `_live_limit_price` applies to an option leg,
    for the same reason: a ticket left open while the market moved must transmit
    at the current market or not at all.

    Refuses on a missing, one-sided or crossed quote rather than sending a bad
    limit. A MARKET order is deliberately not the fallback: an unpriced market
    order on a wide or fast tape is exactly the fill an operator cannot review.
    """
    quote = data_handler.fresh_quote(ticker)
    price = (quote or {}).get("price")
    bid, ask = (quote or {}).get("bid"), (quote or {}).get("ask")
    if bid is not None and ask is not None:
        if bid <= 0 or ask <= 0 or ask < bid:
            raise schwab_api.SchwabError(
                f"Refusing to place {ticker}: quote is missing/crossed "
                f"(bid {bid}, ask {ask}). Re-open the ticket for a fresh quote.")
        return round((float(bid) + float(ask)) / 2, 2)
    if price is None or float(price) <= 0:
        raise schwab_api.SchwabError(
            f"Refusing to place {ticker}: no fresh quote to price the limit "
            "against. Re-open the ticket for a fresh quote.")
    return round(float(price), 2)


def _place_equity_live(payload, ticker, action, contracts, stock_price, price_source):
    """Transmit a real EQUITY order, but only after Schwab accepts a preview of it.

    THE PREVIEW IS THE VERIFICATION, AND IT IS MANDATORY. `build_equity_order` is
    marked LIVE_VERIFY: the instruction verbs, `assetType: "EQUITY"` as an order
    field, and the share-count quantity semantics were believed but never
    confirmed against a live account, and the Phase-0 audit (§7) required an
    accepted previewOrder before any place path was enabled.

    Rather than satisfy that with a one-time manual capture, every order previews
    first and PLACEMENT IS SKIPPED IF THE PREVIEW FAILS. Schwab's own validator
    confirms the payload on each order, so a wrong field is a refusal with the
    broker's reason attached instead of a malformed live order — and the
    verification cannot go stale the way a captured JSON would.

    Everything after that is the machinery the option path already uses: the same
    demo backstop, resubmission lock, pending record, and place -> poll -> fill
    -> commit lifecycle.
    """
    _assert_transmit_allowed(action)
    _guard_resubmit(ticker, action)
    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)

    # Quantity is a SHARE COUNT for an equity order, not option contracts. The
    # 100-share lot rule is enforced upstream (`_shares_lots`); this converts once,
    # here, so the x100 cannot drift into the order payload.
    qty = int(payload.get("qty") or payload.get("shares")
              or (int(contracts or 0) * config.SHARES_PER_LOT))
    if qty <= 0:
        raise ValueError(f"{action} live order needs a positive share quantity")

    staged = payload.get("limit_price") or payload.get("price_per_share")
    limit = _equity_limit_price(client, ticker)
    order = schwab_api.build_equity_order(INSTRUCTION[action], qty, ticker, limit)

    # MANDATORY pre-flight. A preview failure is a hard stop, never a warning:
    # the whole reason this path was gated is that the payload shape was unproven.
    try:
        preview = client.preview_order(account_hash, order)
    except Exception as exc:  # noqa: BLE001 — surface Schwab's own words
        raise schwab_api.SchwabError(
            f"Schwab rejected the {action} preview for {ticker} — NOT placing. "
            f"{exc}") from exc

    placed = client.place_order(account_hash, order)
    order_id = placed.get("orderId")
    if not order_id:
        raise schwab_api.SchwabError("Schwab accepted the order but returned no order id")

    pending = {
        "payload": payload, "ticker": ticker, "action": action,
        "contracts": contracts, "strike": None, "qty": qty,
        "stock_price": stock_price, "price_source": price_source,
        "account_hash": account_hash, "limit_price": limit,
        "staged_limit_price": staged, "placed_at": log.utcnow(),
        "equity_order_preview": {"order": order, "preview": preview,
                                 "transmitted": True},
    }
    log.save_pending_order(order_id, pending)
    _record_placement(ticker, action, order_id, limit_price=limit,
                      stock_price=stock_price, price_source=price_source, qty=qty)
    return {
        "success": True,
        "status": "working",
        "order_id": str(order_id),
        "mode": "live",
        "shares": qty,
        "limit_price": limit,
        "staged_limit_price": staged,
        "repriced": bool(staged is not None
                         and abs(limit - float(staged)) > 1e-9),
        "fill_wait_ms": int(config.ORDER_FILL_WAIT_SECONDS * 1000),
    }


# ---------------------------------------------------------------------------
# Covered one-ticket orders — the shares are never uncovered between fills.
#
# A roll already goes as ONE two-leg ticket (_place_live_roll). The two edges of
# a position did not: an entry bought the shares, THEN sold the first call; an
# exit bought the last call back, THEN sold the shares. Every second between
# those fills is raw, unhedged stock exposure (coverage_gaps measures it).
#
#   buy_write       BUY shares + SELL_TO_OPEN the call    one NET_DEBIT ticket
#   unwind_covered  BUY_TO_CLOSE every call + SELL shares one NET_CREDIT ticket
#
# Live, both legs fill together or not at all. On the logged path both legs are
# booked with ONE timestamp and ONE stock price, linked by covered_group_id.
# ---------------------------------------------------------------------------
def _next_covered_id(state) -> str:
    n = len({e.get("covered_group_id") for e in state.get("executions", [])
             if e.get("covered_group_id")})
    return f"covered_{n + 1:03d}"


def _covered_plan(payload, ticker, action, stock_price) -> dict:
    """What the ticket is: its legs (in booking order), their per-share prices,
    and the per-share net. Pure over the payload + current position; the live
    path re-prices every leg off fresh quotes before it transmits."""
    spt = config.SHARES_PER_LOT
    if action == "buy_write":
        qty = shares_entry_lots(payload) * spt
        contracts = qty // spt
        strike = payload.get("strike")
        if strike is None:
            raise ValueError("buy_write needs the call's strike")
        expiration = _norm_exp(payload.get("expiration"))
        symbol = payload.get("option_symbol") or (
            schwab_api.occ_option_symbol(ticker, expiration, strike, call=True)
            if expiration else None)
        share_px = float(payload.get("price_per_share")
                         if payload.get("price_per_share") is not None else (stock_price or 0))
        premium = float(payload.get("premium_per_share") or 0)
        return {
            "action": action, "ticker": ticker, "qty": qty, "contracts": contracts,
            "legs": [
                {"action": "buy_shares", "instruction": "BUY", "asset": "EQUITY",
                 "symbol": ticker, "qty": qty, "price": share_px},
                {"action": "sell_short", "instruction": "SELL_TO_OPEN", "asset": "OPTION",
                 "symbol": symbol, "qty": contracts, "strike": strike,
                 "expiration": expiration, "dte": payload.get("dte", 5), "price": premium},
            ],
        }

    # unwind_covered — every open call and every owned share, all on one ticket.
    state = log.load_state()
    position = log.find_position(state, ticker)
    if not position or position.get("status") == "closed":
        raise ValueError(f"{ticker} has no open position to unwind")
    if log.leap_legs(position):
        raise ValueError(f"{ticker} carries a legacy LEAP leg — unwind it by hand")
    shares = int((position.get("shares") or {}).get("count") or 0)
    shorts = [sc for sc in position.get("short_calls") or [] if int(sc.get("contracts") or 0)]
    contracts = sum(int(sc["contracts"]) for sc in shorts)
    if not shorts:
        raise ValueError(f"{ticker} has no open call — sell the shares with sell_shares")
    if shares != contracts * spt:
        raise ValueError(
            f"unwind_covered needs exactly {spt} shares per open call ({ticker} holds "
            f"{shares} shares against {contracts} call(s)) — sell the extra lot(s) first, "
            "they carry no call and leave no gap")
    overrides = {str(k): v for k, v in (payload.get("close_prices") or {}).items()}
    legs = []
    for sc in shorts:
        exp = _norm_exp(sc.get("expiration"))
        px = overrides.get(str(sc.get("strike")))
        if px is None:
            px = sc.get("current_bid")
        if px is None:
            raise ValueError(f"no price for the {ticker} {sc.get('strike')}C buy-back")
        legs.append({"action": "close_short", "instruction": "BUY_TO_CLOSE", "asset": "OPTION",
                     "symbol": sc.get("option_symbol") or (
                         schwab_api.occ_option_symbol(ticker, exp, sc.get("strike"), call=True)
                         if exp else None),
                     "qty": int(sc["contracts"]), "strike": sc.get("strike"), "expiration": exp,
                     "extrinsic_sold": sc.get("entry_extrinsic_per_share"), "price": float(px)})
    share_px = float(payload.get("price_per_share")
                     if payload.get("price_per_share") is not None else (stock_price or 0))
    legs.append({"action": "sell_shares", "instruction": "SELL", "asset": "EQUITY",
                 "symbol": ticker, "qty": shares, "price": share_px})
    return {"action": action, "ticker": ticker, "qty": shares, "contracts": contracts,
            "legs": legs}


def _covered_net_per_share(plan) -> float:
    """Signed per-share net across the ticket: + credit received, - debit paid.
    Quoted per SHARE of stock, the way a buy-write/unwind is priced (stock
    minus premium), so each option leg weighs its contracts x 100 / shares."""
    total = 0.0
    for leg in plan["legs"]:
        n = leg["qty"] if leg["asset"] == "EQUITY" else leg["qty"] * config.SHARES_PER_LOT
        sign = 1 if leg["instruction"] in ("SELL", "SELL_TO_OPEN") else -1
        total += sign * float(leg["price"]) * n
    return round(total / plan["qty"], 2) if plan["qty"] else 0.0


def _covered_order(plan) -> dict:
    option_legs = [l for l in plan["legs"] if l["asset"] == "OPTION"]
    for l in option_legs:
        if not l.get("symbol"):
            raise ValueError(
                f"{plan['ticker']} {l.get('strike')}C needs an option symbol or expiration "
                "to build the ticket")
    strategy = config.COVERED_COMPLEX_STRATEGY_TYPE if len(option_legs) == 1 else "CUSTOM"
    return schwab_api.build_covered_order(
        [(l["instruction"], l["symbol"], l["qty"], l["asset"]) for l in plan["legs"]],
        _covered_net_per_share(plan), complex_strategy_type=strategy)


def _leg_payload(leg, plan, payload, stock_price) -> dict:
    """The single-leg builder payload for one leg of a covered ticket."""
    base = {"ticker": plan["ticker"], "stock_price": stock_price}
    for k in ("source_rec_id", "manual_reason"):
        if payload.get(k):
            base[k] = payload[k]
    a = leg["action"]
    if a == "buy_shares":
        keep = ("circuit_breaker_price", "override_reason", "_account_gate",
                "income_profile", "source", "entry_context", "_funding_source")
        return {**base, **{k: payload[k] for k in keep if k in payload},
                "qty": leg["qty"], "price_per_share": leg["price"]}
    if a == "sell_shares":
        return {**base, "qty": leg["qty"], "price_per_share": leg["price"],
                "exit_reason": payload.get("exit_reason"), "exit_note": payload.get("exit_note")}
    if a == "sell_short":
        return {**base, "strike": leg["strike"], "contracts": leg["qty"],
                "premium_per_share": leg["price"], "expiration": leg.get("expiration"),
                "dte": leg.get("dte", 5), "option_symbol": leg.get("symbol")}
    return {**base, "strike": leg["strike"], "contracts": leg["qty"],
            "close_price_per_share": leg["price"], "expiration": leg.get("expiration"),
            "extrinsic_sold": leg.get("extrinsic_sold")}


def _commit_covered(plan, payload, ticker, stock_price, price_source, mode, provenance=None):
    """Book every leg of a covered ticket as its own immutable execution, all
    stamped with ONE timestamp, ONE stock price and a shared covered_group_id —
    so the derived views (and coverage_gaps) see the legs as simultaneous."""
    state = log.load_state()
    group = _next_covered_id(state)
    stamp = log.utcnow()
    stored = []
    for i, leg in enumerate(plan["legs"]):
        lp = _leg_payload(leg, plan, payload, stock_price)
        execution, apply = _build_leg(lp, ticker, leg["action"], lp.get("strike"),
                                      lp.get("contracts") or 0, stock_price)
        execution["date"] = stamp
        execution["covered_group_id"] = group
        execution["covered_leg"] = leg["action"]
        execution["covered_action"] = plan["action"]
        execution["fill_assumption"] = "mid" if mode == "logged" else "broker"
        for k, v in (provenance or {}).items():
            if v is not None:
                execution[k] = v
        _stamp_source_rec(execution, lp)
        _stamp_manual_reason(execution, lp)
        s = _commit_one(execution, apply, ticker, mode, price_source)
        stored.append(s)
    state = log.load_state()
    position = log.find_position(state, ticker)
    if position:
        _close_if_empty(position)
        log.recompute_derived(state)
        log.save_state(state)
    return {
        "success": True, "status": "filled", "mode": mode,
        "covered_group_id": group, "execution_id": stored[-1]["id"],
        "execution_ids": [e["id"] for e in stored], "timestamp": stamp,
        "captured_price": stock_price, "net_per_share": _covered_net_per_share(plan),
        "executions": stored,
    }


def _covered(payload, ticker, action, stock_price, mode, price_source):
    """Dispatch a buy_write / unwind_covered. Live + equity placement enabled ->
    ONE previewed net order (_place_covered_live). Otherwise nothing is sent: a
    live session previews the ticket for inspection and both legs book as the
    logged path together (mirrors _commit_shares — mode says what happened)."""
    plan = _covered_plan(payload, ticker, action, stock_price)
    if (config.EQUITY_ORDER_PLACEMENT_ENABLED and mode == "live"
            and schwab_api.configured()):
        return _place_covered_live(plan, payload, ticker, action, stock_price, price_source)
    preview = None
    if mode == "live" and schwab_api.configured():
        try:
            order = _covered_order(plan)
            client = data_handler.broker_client()
            preview = {"order": order, "transmitted": False,
                       "preview": client.preview_order(_order_account_hash(client), order)}
        except Exception as exc:  # noqa: BLE001 — a preview must never block booking
            preview = {"error": str(exc), "transmitted": False}
    result = _commit_covered(plan, payload, ticker, stock_price, price_source, "logged")
    if preview is not None:
        result["covered_order_preview"] = preview
    return result


def _place_covered_live(plan, payload, ticker, action, stock_price, price_source):
    """Transmit the covered ticket as ONE net order after re-pricing every leg
    off fresh quotes and a MANDATORY previewOrder (the equity leg's fields are
    LIVE_VERIFY — see _place_equity_live). Parked pending; committed on FILLED
    with the broker's per-leg fills (order_status -> _commit_covered_from_pending)."""
    _assert_transmit_allowed(action)
    _guard_resubmit(ticker, action)
    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)

    # Fresh prices: the stock off _equity_limit_price, every option leg off a
    # validated two-sided quote. A bad quote refuses the ticket, never guesses.
    option_syms = [l["symbol"] for l in plan["legs"] if l["asset"] == "OPTION"]
    if any(not s for s in option_syms):
        _covered_order(plan)   # raises the leg-named reason
    quotes = {}
    try:
        quotes = client.get_quotes(option_syms) or {}
    except Exception as e:  # noqa: BLE001 — a quote-fetch failure is "no quote"
        log.logger.warning("covered quote fetch failed for %s: %s", option_syms, e)
    reasons = []
    for leg in plan["legs"]:
        if leg["asset"] == "EQUITY":
            leg["staged_price"] = leg["price"]
            leg["price"] = _equity_limit_price(client, ticker)
            continue
        q = quotes.get(leg["symbol"])
        problem = order_pricing.validate_leg_quote(
            q, symbol=leg["symbol"], label=leg["instruction"].lower().replace("_", "-"),
            now_ms=_now_ms())
        if problem:
            reasons.append(problem)
            continue
        leg["staged_price"] = leg["price"]
        leg["price"] = float(order_pricing.quote_mid(q))
    if reasons:
        raise ValueError("Refusing to construct the covered ticket — " + "; ".join(reasons))

    order = _covered_order(plan)
    try:
        preview = client.preview_order(account_hash, order)
    except Exception as exc:  # noqa: BLE001 — surface Schwab's own words
        raise schwab_api.SchwabError(
            f"Schwab rejected the {action} preview for {ticker} — NOT placing. {exc}") from exc

    placed = client.place_order(account_hash, order)
    order_id = placed.get("orderId")
    if not order_id:
        raise schwab_api.SchwabError(f"Schwab accepted the {action} but returned no order id")
    net = _covered_net_per_share(plan)
    log.save_pending_order(order_id, {
        "kind": "covered", "action": action, "payload": payload, "plan": plan,
        "ticker": ticker, "contracts": plan["contracts"], "qty": plan["qty"],
        "stock_price": stock_price, "price_source": price_source,
        "account_hash": account_hash, "net_limit": net, "placed_at": log.utcnow(),
        "covered_order_preview": {"order": order, "preview": preview, "transmitted": True},
    })
    _record_placement(ticker, action, order_id, net_limit=net,
                      stock_price=stock_price, price_source=price_source, qty=plan["qty"])
    return {"success": True, "status": "working", "order_id": str(order_id), "mode": "live",
            "net_limit": net, "shares": plan["qty"], "contracts": plan["contracts"],
            "symbols": [l["symbol"] for l in plan["legs"]],
            "fill_wait_ms": int(config.ORDER_FILL_WAIT_SECONDS * 1000)}


def _commit_covered_from_pending(rec: dict, order: dict) -> dict:
    """Commit a FILLED covered ticket: overlay the broker's per-leg fills onto
    the plan, then book every leg at the fill's one moment and one spot."""
    plan = dict(rec.get("plan") or {})
    plan["legs"] = [dict(l) for l in plan.get("legs") or []]
    fills = _leg_fills(order, [l.get("symbol") or "" for l in plan["legs"]])
    for leg in plan["legs"]:
        f = fills.get((leg.get("symbol") or "").strip())
        if f is not None:
            leg["price"] = f
    provenance = {k: rec.get(k) for k in _SPOT_PROVENANCE_KEYS}
    return _commit_covered(plan, dict(rec.get("payload") or {}), rec["ticker"],
                           rec.get("stock_price"), rec.get("price_source", "schwab"),
                           "live", provenance=provenance)


def _fill_price(order: dict):
    """Best-effort average fill price from a Schwab order's activity legs."""
    try:
        for act in order.get("orderActivityCollection", []) or []:
            for leg in act.get("executionLegs", []) or []:
                if leg.get("price") is not None:
                    return float(leg["price"])
    except (TypeError, ValueError):
        pass
    return None


def _commit_from_pending(rec: dict, fill_price):
    """Commit a pending order once filled, overlaying the actual fill price onto
    the right payload field so the logged execution reflects the real fill."""
    payload = dict(rec.get("payload") or {})
    action = rec["action"]
    # Carry a legged roll's shared linkage from the pending record onto the payload
    # so _commit stamps it onto the leg's execution (roll-ledger equivalence).
    for k in ("roll_group_id", "roll_leg", "roll_reason"):
        if rec.get(k) is not None:
            payload[k] = rec[k]
    # Reference mid at order time (the placement limit was set at the quoted mid),
    # carried onto the execution so realized slippage = broker fill vs this mid.
    if rec.get("limit_price") is not None:
        payload["quoted_mid_per_share"] = round(float(rec["limit_price"]), 4)
    # THE SPOT AT THE FILL, not at placement. The order was working for seconds to
    # minutes; the extrinsic split belongs to the instant the contract actually
    # traded. _stamp_fill_spot decided it (re-quoted at the fill, or the
    # placement capture when the fill is older than a fresh quote can stand for)
    # and recorded its provenance; that provenance rides onto the execution.
    if "stock_price_source" not in rec:
        _stamp_fill_spot(rec, {})
    fill_spot = rec.get("stock_price")
    fill_spot_source = rec.get("stock_price_source") or rec.get("price_source") or "unknown"
    payload["stock_price"] = fill_spot
    for k in _SPOT_PROVENANCE_KEYS:
        if rec.get(k) is not None:
            payload[k] = rec[k]
    if fill_price is not None:
        if action == "buy_leap":
            payload["execution_price"] = fill_price * 100
        elif action == "close_leap":
            payload["close_price"] = fill_price * 100
        elif action in ("sell_short", "put_opened"):
            payload["premium_per_share"] = fill_price
        elif action == "put_closed":
            payload["debit_per_share"] = fill_price
        else:  # close_short
            payload["close_price_per_share"] = fill_price
    # The put committers are not reachable through `_commit` (they build their own
    # execution shape and apply their own position mutation), so a filled put order
    # is routed to the SAME function the manual booking uses. One committer, two
    # ways in — a second one would be the first place a placed put and a booked put
    # could diverge.
    if action in PUT_ACTIONS:
        stock_price = fill_spot
        fn = _put_opened if action == "put_opened" else _put_closed
        return fn(payload, rec["ticker"], rec["strike"], int(rec["contracts"]),
                  stock_price, mode="live")
    # A FILLED equity order really did reach the broker, so it commits as "live" —
    # unlike the flag-off path, which previews and books as "logged". Mode has to
    # describe what happened: the UI's "no order was sent" message and
    # `reconcile._ticker_liveness` both key off it, and these shares DO exist at
    # the broker and must be reconciled against it.
    if action in EQUITY_ACTIONS:
        if fill_price is not None:
            payload["price_per_share"] = fill_price
        return _commit(payload, rec["ticker"], action, int(rec["contracts"] or 0),
                       None, fill_spot, fill_spot_source, "live")
    return _commit(payload, rec["ticker"], action, int(rec["contracts"]),
                   rec["strike"], fill_spot, fill_spot_source, "live")


def _with_contract_terms(payload: dict, rec: dict) -> dict:
    """Fill a roll's missing strikes / expirations from the two option symbols on
    its pending record. An order whose id was recovered from Schwab's recent
    orders carried no app payload, and booked with no strike at all."""
    import reconcile
    for prefix, symbol_key in (("from", "close_option_symbol"), ("to", "open_option_symbol")):
        if payload.get(f"{prefix}_strike") is not None and payload.get(f"{prefix}_expiration"):
            continue
        try:
            leg = reconcile.parse_option_symbol(rec.get(symbol_key))
        except reconcile.OptionSymbolParseError:
            continue
        if payload.get(f"{prefix}_strike") is None:
            payload[f"{prefix}_strike"] = float(leg["strike"])
        if not payload.get(f"{prefix}_expiration"):
            payload[f"{prefix}_expiration"] = str(leg["expiry"])[:10]
    return payload


def _commit_roll_from_pending(rec: dict, order: dict, units: int | None = None):
    """Commit a filled roll (or one whole-spread partial unit-batch): resolve the
    per-leg fill prices and how they were allocated (R2), then record both legs.
    ``units`` books only the newly-filled quantity (partial fills, R3)."""
    payload = _with_contract_terms(dict(rec.get("payload") or {}), rec)
    # Reference net mid captured at ticket time (the placement limit) for R5.
    if rec.get("net_limit") is not None:
        payload["reference_net_mid"] = round(float(rec["net_limit"]), 4)
    close_px, open_px, method = _allocate_roll_fills(order, rec)
    if close_px is not None:
        payload["close_price_per_share"] = close_px
    if open_px is not None:
        payload["premium_per_share"] = open_px
    units = int(units if units is not None else rec["contracts"])
    if "stock_price_source" not in rec:
        _stamp_fill_spot(rec, order)
    for k in _SPOT_PROVENANCE_KEYS:
        if rec.get(k) is not None:
            payload[k] = rec[k]
    return _commit_roll(payload, rec["ticker"], units, rec.get("stock_price"),
                        "live", rec.get("stock_price_source") or rec.get("price_source", "schwab"),
                        roll_group_id=rec.get("roll_group_id"), alloc_method=method)


def _roll_rejection_fallback(rec: dict, order: dict, order_id: str) -> dict:
    """Schwab rejected the complex roll. Surface the reason and OFFER the legacy
    legged path — but ONLY behind an explicit operator confirmation (R6). Never
    auto-fall-back: this just describes the option, it executes nothing."""
    payload = rec.get("payload") or {}
    reason = (order.get("statusDescription") or order.get("cancelReason")
              or "Schwab rejected the complex (multi-leg) roll order")
    keep = ("from_strike", "to_strike", "contracts", "close_price_per_share",
            "premium_per_share", "from_expiration", "to_expiration", "from_option_symbol",
            "to_option_symbol", "to_dte", "roll_reason", "extrinsic_sold")
    return {
        "order_id": str(order_id), "status": "rejected", "raw_status": "REJECTED",
        "reason": reason,
        "fallback": {
            "available": True,
            "action": "roll_short",
            "confirm_field": "confirm_leg_manually",
            "prompt": ("Leg this roll manually? This carries legging risk — the two legs "
                       "can fill apart, briefly leaving the position uncovered or "
                       "double-covered."),
            "ticker": rec.get("ticker"),
            "roll": {k: payload.get(k) for k in keep if payload.get(k) is not None},
        },
    }


def _roll_order_status(rec: dict, order: dict, order_id: str, raw: str) -> dict:
    """Lifecycle for an atomic spread roll: whole-unit partial fills, leg-imbalance
    freeze, full fill, and explicit rejection fallback (R3/R6)."""
    close_sym = rec.get("close_option_symbol", "") or ""
    open_sym = rec.get("open_option_symbol", "") or ""
    total = int(rec.get("contracts") or 0)
    close_qty, open_qty = _roll_leg_filled_qty(order, close_sym, open_sym)

    # Leg imbalance is only actionable once no further fills can rebalance it (a
    # terminal state). While WORKING, an unequal snapshot is just a fill in
    # progress — we book only the whole units filled on BOTH legs.
    terminal = raw in ("FILLED", "CANCELED", "REJECTED", "EXPIRED")
    if close_qty != open_qty and terminal:
        log.pop_pending_order(order_id)
        return _freeze_for_leg_imbalance(rec["ticker"], order_id, close_qty, open_qty)

    filled_units = min(close_qty, open_qty)
    if raw == "FILLED" and filled_units == 0:
        # FILLED but Schwab reported no per-leg quantities — the whole order filled.
        filled_units = total
    already = int(rec.get("filled") or 0)
    new_units = filled_units - already

    if new_units > 0:
        _stamp_fill_spot(rec, order)
        result = _commit_roll_from_pending(rec, order, units=new_units)
        rec["filled"] = already + new_units
        rec["roll_group_id"] = result.get("roll_group_id")
        _capture_order_receipt(order_id, raw, rec, order, result)
        if rec["filled"] >= total or raw == "FILLED":
            log.pop_pending_order(order_id)
            return {**result, "order_id": order_id, "status": "filled", "raw_status": raw}
        # Whole units booked; the remainder stays pending until it fills or cancels.
        log.save_pending_order(order_id, rec)
        return {**result, "order_id": order_id, "status": "partially_filled", "raw_status": raw,
                "filled": rec["filled"], "remaining": total - rec["filled"]}

    if raw == "REJECTED":
        log.pop_pending_order(order_id)
        return _roll_rejection_fallback(rec, order, order_id)
    if raw in ("CANCELED", "EXPIRED"):
        log.pop_pending_order(order_id)
        return {"order_id": order_id, "status": "canceled", "raw_status": raw}
    return {"order_id": order_id, "status": "working", "raw_status": raw,
            "filled": already, "remaining": total - already}


def _sync_roll_submission(rec: dict, res: dict) -> None:
    """Keep the client_order_ref-keyed submission record in step with a roll's
    settled outcome, so a status read by ref reflects the broker truth even when the
    fill was resolved through the ordinary poll path. Best-effort — never unwinds a
    committed fill."""
    ref = rec.get("client_order_ref")
    if not ref:
        return
    coded = {"filled": SUB_FILLED, "canceled": SUB_CANCELED, "rejected": SUB_REJECTED,
             "leg_imbalance": SUB_LEG_IMBALANCE, "partially_filled": SUB_WORKING,
             "working": SUB_WORKING}.get(res.get("status"))
    if not coded:
        return
    try:
        fields = {"status": coded}
        if res.get("order_id"):
            fields["order_id"] = str(res.get("order_id"))
        if res.get("status") == "rejected":
            fields["broker_reason"] = res.get("reason") or res.get("raw_status")
        log.update_order_submission(ref, **fields)
    except Exception as e:  # noqa: BLE001 — bookkeeping must never unwind a fill
        log.logger.error("submission sync failed for %s: %s", ref, e)


def order_status(order_id: str) -> dict:
    """Poll a live order. On FILLED, commit it as an execution and clear the
    pending entry; on CANCELED/REJECTED/EXPIRED, clear it; otherwise it's still
    working."""
    rec = log.get_pending_order(order_id)
    if not rec:
        # Already resolved (committed or cleared) — nothing left to confirm.
        return {"order_id": order_id, "status": "unknown"}
    order = data_handler.broker_client().get_order(rec["account_hash"], order_id)
    raw = (order.get("status") or "").upper()
    # The atomic roll has its own lifecycle (partial whole-unit fills, leg-imbalance
    # freeze, rejection fallback) — see _roll_order_status.
    if rec.get("kind") == "roll_short":
        res = _roll_order_status(rec, order, order_id, raw)
        _sync_roll_submission(rec, res)
        return res
    if raw == "FILLED":
        _stamp_fill_spot(rec, order)
        kind = rec.get("kind")
        if kind == "open":
            result = _commit_open_from_pending(rec, order)
        elif kind == "exit":
            result = _commit_exit_from_pending(rec, order)
        elif kind == "roll_leap":
            result = _commit_leap_roll_from_pending(rec, order)
        elif kind == "covered":
            result = _commit_covered_from_pending(rec, order)
        else:
            result = _commit_from_pending(rec, _fill_price(order))
        log.pop_pending_order(order_id)
        _capture_order_receipt(order_id, raw, rec, order, result)
        _settle_order(order_id, rec, olc.FILLED, raw)
        return {"order_id": order_id, "status": "filled", "raw_status": raw, **result}
    if raw in ("CANCELED", "REJECTED", "EXPIRED"):
        log.pop_pending_order(order_id)
        coded = {"REJECTED": olc.REJECTED, "EXPIRED": olc.EXPIRED}.get(raw, olc.CANCELED)
        _settle_order(order_id, rec, coded, raw)
        return {"order_id": order_id, "status": "rejected" if raw == "REJECTED" else "canceled",
                "raw_status": raw}
    return {"order_id": order_id, "status": "working", "raw_status": raw}


# ---------------------------------------------------------------------------
# Full position exit — closes every open short, then sells the shares, IN
# THAT ORDER, waiting for each leg to actually fill before the next one is
# even attempted. See exit_position() docstring for why this exists: today
# every close_short / sell_shares execution is well-tested individually, but
# nothing in this app has ever sequenced them into one "get me out" action —
# not the UI (there is no exit button that calls both), and not a rule (every
# EXIT recommendation stops at "emitted" and waits for a human). This is the
# first thing that can, so it is the one place that must never guess forward
# past a leg that did not confirm.
# ---------------------------------------------------------------------------
_EXIT_LEG_POLL_INTERVAL_S = 1.0


def _cancel_unfilled_leg(order_id) -> str:
    """A leg outran its fill window: cancel it rather than leave a limit resting at
    the broker (the stale sweep is only a backstop, minutes later). Returns the
    error text for the caller; a fill that raced the cancel is reported as such."""
    try:
        res = cancel_order(order_id)
    except Exception as e:  # noqa: BLE001 — surface it; the order may still be live
        return f"order did not fill within the wait window and could not be cancelled ({e})"
    if res.get("status") == "filled":
        return "order did not fill within the wait window and then filled during cancel"
    if res.get("status") == "pending_cancel":
        return "order did not fill within the wait window (cancel pending at the broker)"
    return "order did not fill within the wait window (cancelled)"


def _run_leg_to_fill(payload: dict, now: datetime | None = None) -> tuple[dict | None, str | None]:
    """Execute one leg and, for a live order, block until it is confirmed
    filled (or definitively not going to be). Returns (result, None) on a
    confirmed fill, or (None, error) the instant anything is less than a
    clean fill — never a guess. Paper/logged legs commit synchronously inside
    execute() itself, so there is nothing to poll for them."""
    try:
        result = execute(payload, now=now)
    except Exception as e:  # noqa: BLE001 — the caller decides what a failed leg means
        return None, str(e)
    status = result.get("status")
    if status in ("filled", "recorded"):
        return result, None
    if status != "working":
        return None, f"unexpected order status '{status}'"
    order_id = result.get("order_id")
    deadline = time.monotonic() + config.ORDER_FILL_WAIT_SECONDS + _EXIT_LEG_POLL_INTERVAL_S
    while True:
        time.sleep(_EXIT_LEG_POLL_INTERVAL_S)
        poll = order_status(order_id)
        poll_status = poll.get("status")
        if poll_status == "filled":
            return poll, None
        if poll_status in ("rejected", "canceled"):
            return None, f"order {poll_status}"
        if time.monotonic() >= deadline:
            return None, _cancel_unfilled_leg(order_id)


def exit_position(ticker: str, exit_reason: str, exit_note: str | None = None,
                  source_rec_id: str | None = None, now: datetime | None = None) -> dict:
    """Fully exit a shares-primary position: BUY_TO_CLOSE every open short
    call, then SELL every owned share. Never the other order — selling the
    shares while a short is still open leaves a naked short, the one shape
    this must never pass through (see recommendation_engine._shares_exit_ticket).

    Each leg is priced from a FRESH quote taken right now (never a stale rec
    snapshot — a circuit breaker firing usually means the stock just moved).
    A live leg is polled to a confirmed fill (see _run_leg_to_fill) before the
    next leg is even attempted; anything short of a clean fill — an
    exception, a rejection, a timeout — stops the sequence immediately and
    the shares are NOT sold, no matter what caused the stop.

    Refuses outright on a position still carrying a legacy LEAP leg (the
    read-only migration seam, config.LEGACY_LEAP_READONLY) — that shape needs
    a human, not a first attempt at unattended sequencing.

    Returns {"ok", "ticker", "steps": [...], "position_closed", "error"}.
    Every attempted leg lands in ``steps`` (filled or not) so a caller or
    alert can say exactly how far the exit got — not just that it "failed"."""
    import exit_reasons
    import position_manager
    ticker = (ticker or "").strip().upper()
    if not ticker:
        raise ValueError("ticker is required")
    exit_reason = exit_reasons.normalize(exit_reason)
    if exit_reason is None:
        raise ValueError("exit_reason must be a recognized coded reason (exit_reasons.ExitReason)")
    if exit_reasons.requires_note(exit_reason) and not (exit_note or "").strip():
        raise ValueError(f"exit_reason {exit_reason} requires a typed exit_note")
    steps: list[dict] = []

    state = log.load_state()
    position = log.find_position(state, ticker)
    if not position or position.get("status") == "closed":
        return {"ok": False, "ticker": ticker, "steps": steps,
                "position_closed": True, "error": "no open position"}
    if log.leap_legs(position):
        return {"ok": False, "ticker": ticker, "steps": steps, "position_closed": False,
                "error": ("refusing to auto-sequence a position carrying a legacy LEAP "
                          "leg — close it by hand (close_leap / close_position_atomic)")}

    # 0) ONE ticket when it can be: buy back every call AND sell the shares on a
    #    single net order (unwind_covered), so the shares are never held without
    #    their call between two fills. Used whenever the ticket would actually
    #    carry both legs to the broker together (paper, or live with equity
    #    placement on) and the shape is a clean 100-shares-per-call match. If the
    #    ticket is refused before anything is placed (a preview rejection, a bad
    #    quote), getting OUT still wins: fall through to the sequenced legs below.
    shares_now = int((position.get("shares") or {}).get("count") or 0)
    calls_now = sum(int(sc.get("contracts") or 0) for sc in position.get("short_calls") or [])
    one_ticket = (config.EQUITY_ORDER_PLACEMENT_ENABLED
                  or not (live_transmit() and schwab_api.configured()))
    if one_ticket and calls_now and shares_now == calls_now * config.SHARES_PER_LOT:
        close_prices = {}
        marks = position_manager._live_short_marks(ticker, position.get("short_calls") or [])
        for sc in position.get("short_calls") or []:
            px = marks.get((sc.get("strike"), sc.get("expiration")))
            if px is None:
                px = sc.get("current_bid")
            if px is not None:
                close_prices[str(sc.get("strike"))] = round(float(px), 4)
        spot = position_manager._stock_price(ticker)
        if spot is not None and len(close_prices) == len(position.get("short_calls") or []):
            payload = {"action": "unwind_covered", "ticker": ticker,
                       "close_prices": close_prices, "price_per_share": round(float(spot), 4),
                       "stock_price": spot, "source_rec_id": source_rec_id,
                       "exit_reason": exit_reason, "exit_note": exit_note}
            result, err = _run_leg_to_fill(payload, now)
            steps.append({"leg": "unwind_covered", "ok": err is None,
                          **({"error": err} if err else {}),
                          **({"result": result} if result else {})})
            if err is None:
                state = log.load_state()
                position = log.find_position(state, ticker)
                closed = position is None or position.get("status") == "closed"
                return {"ok": True, "ticker": ticker, "steps": steps, "position_closed": closed,
                        "error": None, "exit_reason": exit_reason, "exit_note": exit_note}
            # A ticket that reached the broker and did not fill may still be WORKING —
            # never leg out on top of it. A refusal before placement, or a broker
            # rejection/cancel (definitively not live), falls through to the legs.
            if "did not fill" in err or err.startswith("unexpected order status"):
                return {"ok": False, "ticker": ticker, "steps": steps, "position_closed": False,
                        "error": (f"stopped — the {ticker} unwind ticket did not fill ({err}); "
                                  "shares NOT sold separately, position still covered")}
            state = log.load_state()
            position = log.find_position(state, ticker)

    # 1) Every open short call, one at a time — a position normally holds one,
    #    but this never assumes it.
    for sc in list(position.get("short_calls") or []):
        contracts = int(sc.get("contracts") or 0)
        if contracts <= 0:
            continue
        strike, expiration = sc.get("strike"), sc.get("expiration")
        marks = position_manager._live_short_marks(ticker, [sc])
        price = marks.get((strike, expiration))
        if price is None:
            price = sc.get("current_bid")
        if price is None:
            steps.append({"leg": "close_short", "strike": strike, "ok": False,
                         "error": "no price available to close this short safely"})
            return {"ok": False, "ticker": ticker, "steps": steps, "position_closed": False,
                    "error": (f"stopped before selling shares — {ticker} {strike}C could not "
                              "be priced")}
        payload = {"action": "close_short", "ticker": ticker, "strike": strike,
                  "contracts": contracts, "expiration": expiration,
                  "close_price_per_share": round(float(price), 4),
                  "source_rec_id": source_rec_id}
        result, err = _run_leg_to_fill(payload, now)
        steps.append({"leg": "close_short", "strike": strike, "ok": err is None,
                     **({"error": err} if err else {}), **({"result": result} if result else {})})
        if err:
            return {"ok": False, "ticker": ticker, "steps": steps, "position_closed": False,
                    "error": (f"stopped — {ticker} {strike}C did not close ({err}); "
                              "shares NOT sold, position still covered")}

    # 2) Every owned share — only ever reached once every short above is
    #    confirmed closed.
    state = log.load_state()
    position = log.find_position(state, ticker)
    share_count = int((position.get("shares") or {}).get("count") or 0) if position else 0
    if share_count > 0:
        price = position_manager._stock_price(ticker)
        if price is None:
            steps.append({"leg": "sell_shares", "ok": False, "error": "no live quote available"})
            return {"ok": False, "ticker": ticker, "steps": steps, "position_closed": False,
                    "error": (f"every short closed but {ticker} shares could not be priced — "
                              "sell them manually")}
        payload = {"action": "sell_shares", "ticker": ticker, "qty": share_count,
                  "price_per_share": round(float(price), 4),
                  "source_rec_id": source_rec_id,
                  "exit_reason": exit_reason, "exit_note": exit_note}
        result, err = _run_leg_to_fill(payload, now)
        steps.append({"leg": "sell_shares", "ok": err is None,
                     **({"error": err} if err else {}), **({"result": result} if result else {})})
        if err:
            return {"ok": False, "ticker": ticker, "steps": steps, "position_closed": False,
                    "error": (f"every short closed but the share sale failed ({err}) — "
                              f"{ticker} now sits uncovered, resolve immediately")}

    state = log.load_state()
    position = log.find_position(state, ticker)
    closed = position is None or position.get("status") == "closed"
    return {"ok": True, "ticker": ticker, "steps": steps, "position_closed": closed,
            "error": None, "exit_reason": exit_reason, "exit_note": exit_note}


def _capture_order_receipt(order_id, raw_status, rec, order, result) -> None:
    """Record a broker fill receipt: the Schwab order id + the committed
    execution ids, so the live-order path can later be diffed against Schwab's
    own record (fill_verify.py). Belt-and-braces: a receipt failure must NEVER
    unwind a fill that has already been committed and cleared."""
    try:
        execs = result.get("executions") or (
            [result["execution"]] if result.get("execution") else [])
        log.save_order_receipt({
            "order_id": str(order_id),
            "kind": rec.get("kind") or rec.get("action"),
            "ticker": rec.get("ticker"),
            "account_hash": rec.get("account_hash"),
            "broker_status": raw_status,
            "execution_ids": [e.get("id") for e in execs if e.get("id")],
            "captured_at": log.utcnow(),
        })
    except Exception as e:  # noqa: BLE001 — never let bookkeeping unwind a fill
        log.logger.error("order receipt capture failed for %s: %s", order_id, e)
    # The durable record of the fill and the stock price it was booked against
    # (append-only, outside state.json) — what adoption/rebuild recover from if
    # the store ever loses the execution. Separate try: the receipt above must
    # not be skipped because the journal failed, nor vice versa.
    try:
        execs = result.get("executions") or (
            [result["execution"]] if result.get("execution") else [])
        log.append_order_journal({
            "event": "filled", "order_id": str(order_id),
            "kind": rec.get("kind") or rec.get("action"), "ticker": rec.get("ticker"),
            "action": rec.get("action") or rec.get("kind"), "broker_status": raw_status,
            "execution_ids": [e.get("id") for e in execs if e.get("id")],
            "stock_price": rec.get("stock_price"),
            "stock_price_at_placement": rec.get("stock_price_at_placement"),
            "stock_price_at_fill": rec.get("stock_price_at_fill"),
            "stock_price_source": rec.get("stock_price_source"),
            "stock_price_captured_at": rec.get("stock_price_captured_at"),
            "fill_time": rec.get("fill_time"),
            "fill_prices": [{"action": e.get("action"), "strike": e.get("strike"),
                             "premium_per_share": e.get("premium_per_share"),
                             "close_price_per_share": e.get("close_price_per_share"),
                             "price_per_share": e.get("price_per_share")} for e in execs],
        })
    except Exception as e:  # noqa: BLE001
        log.logger.error("order journal fill entry failed for %s: %s", order_id, e)


# Terminal broker states that confirm an order is truly gone (no longer working).
_TERMINAL_STATUSES = ("CANCELED", "REJECTED", "EXPIRED")
# Schwab's cancel is asynchronous — after the DELETE we re-poll the order to
# confirm it actually reached a terminal state. Bounded retries + interval come
# from provenance-tagged config (CANCEL_POLL_*); the module names are kept so the
# window stays monkeypatchable (tests set interval ~0 for an effectively mocked
# clock). TIMEOUT = interval x max attempts.
CANCEL_CONFIRM_POLL_S = config.CANCEL_POLL_INTERVAL_SEC
CANCEL_CONFIRM_TIMEOUT_S = config.CANCEL_CONFIRM_TIMEOUT_SEC


def _safe_status(client, rec: dict, order_id: str) -> str:
    """Best-effort current broker status (uppercased), "" if the read fails."""
    try:
        return (client.get_order(rec["account_hash"], order_id).get("status") or "").upper()
    except Exception:  # noqa: BLE001 — status is best-effort at call sites
        return ""


def cancel_order(order_id: str) -> dict:
    """Cancel a working order at the broker and drop the pending entry — BROKER
    FIRST (rule 1). The local pending record is cleared ONLY once the order is
    confirmed gone at the broker (a terminal state). A cancel that fails leaves the
    pending record in place and surfaces the error: dropping it would make us
    forget an order still working at Schwab, and the next order would collide.

    Lifecycle races handled up front: the order may have already FILLED (settle it
    as a fill, never lose it) or already be terminal (clear the stale record, which
    for a partial fill trips the defensive-review path). Otherwise we transition to
    CANCEL_REQUESTED, DELETE with bounded retries, and CONFIRM a terminal state
    before claiming the cancel — the 2xx ack alone is not trusted (rule 2).

    If every DELETE fails while the order is still WORKING, the broker state is
    effectively UNKNOWN: hard-lock the position (no resubmit while unknown, rule 5)
    and raise, keeping the pending record for the startup reconciler."""
    rec = log.get_pending_order(order_id)
    if not rec:
        # Already resolved (committed or cleared) — nothing left to cancel.
        return {"order_id": order_id, "status": "canceled"}

    client = data_handler.broker_client()
    # Reconcile against the broker's current view before attempting the cancel.
    raw = _safe_status(client, rec, order_id)
    if raw == "FILLED":
        # It filled before we asked to cancel — a clean fill, commit it (no alert).
        return order_status(order_id)
    if raw in _TERMINAL_STATUSES:
        return _finalize_cancel_terminal(client, rec, order_id, cancel_requested=False)

    # Still working — record the cancel request, then DELETE with bounded retries.
    _settle_order(order_id, rec, olc.CANCEL_REQUESTED, raw or "WORKING")
    if raw == "PENDING_CANCEL":
        # A cancel is already in flight at Schwab (ours from an earlier pass, or the
        # operator's). A second DELETE is refused by the broker and, retried to
        # exhaustion, used to hard-lock an order that was in fact being cancelled —
        # so just wait for it to land.
        return _confirm_cancel(client, rec, order_id)
    last_err: Exception | None = None
    attempts = max(1, int(config.CANCEL_POLL_MAX_ATTEMPTS))
    for i in range(attempts):
        try:
            client.cancel_order(rec["account_hash"], order_id)
        except Exception as e:  # noqa: BLE001 — broker refused the DELETE
            last_err = e
            # Rule 4: the order may have raced to a FILL (a filled order can't be
            # cancelled — that's why the DELETE failed). Settle the fill instead.
            chk = _safe_status(client, rec, order_id)
            if chk == "FILLED":
                return order_status(order_id)
            if chk in _TERMINAL_STATUSES:
                return _finalize_cancel_terminal(client, rec, order_id, cancel_requested=True)
            if chk == "PENDING_CANCEL":
                return _confirm_cancel(client, rec, order_id)
            if i < attempts - 1 and config.CANCEL_POLL_INTERVAL_SEC:
                # Back off (0.4s, 0.8s, 1.6s, ...) — a 429 / brief 5xx needs more
                # than a tight retry loop to clear.
                time.sleep(config.CANCEL_POLL_INTERVAL_SEC * min(2 ** i, 8))
            continue
        # The DELETE was accepted. Confirming is a separate step: an error there (a
        # status read, a fill commit) must NOT be mistaken for a refused DELETE — that
        # re-sent the DELETE at an already-cancelled order and hard-locked it.
        return _confirm_cancel(client, rec, order_id)
    # Rule 5: every cancel failed and the order is still working — broker state is
    # unknown. Hard-lock (no resubmit ever while unknown) and surface the error. The
    # stale-order sweep re-attempts the cancel every tick, which releases the lock
    # as soon as the broker cooperates.
    _hard_lock_unknown(order_id, rec, str(last_err))
    raise schwab_api.SchwabError(
        f"cancel of order {order_id} failed and it is still WORKING at the broker — "
        f"position hard-locked pending manual reconciliation: {last_err}")


def _order_row(o: dict, *, tracked: set, sub_by_id: dict) -> dict:
    """One broker order flattened for the Orders tracker."""
    status = str(o.get("status") or "").upper()
    legs = []
    for leg in o.get("orderLegCollection") or []:
        inst = leg.get("instrument") or {}
        legs.append({"instruction": leg.get("instruction"),
                     "quantity": leg.get("quantity"),
                     "symbol": (inst.get("symbol") or "").strip()})
    oid = str(o.get("orderId") or o.get("order_id") or "")
    sub = sub_by_id.get(oid) or {}
    return {
        "order_id": oid,
        "status": status,
        "live": status in _LIVE_ORDER_STATUSES,
        "entered_time": o.get("enteredTime"),
        "order_type": o.get("orderType"),
        "price": o.get("price"),
        "quantity": o.get("quantity"),
        "filled_quantity": o.get("filledQuantity"),
        "legs": legs,
        "tracked": oid in tracked,
        "ticker": sub.get("ticker"),
        "action": sub.get("action"),
    }


def list_broker_orders(limit: int = 25) -> dict:
    """Orders as SCHWAB sees them (last 24h) for this book's account, plus any app
    submissions still awaiting a broker id. The source of truth for "what is
    actually working", independent of whether the app kept a pending record — an
    order whose ack was lost has none, yet is live at the broker and cancellable."""
    if not schwab_api.configured():
        return {"orders": [], "unconfirmed": [], "skipped": "broker-not-configured"}
    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)
    orders = client.list_orders(account_hash)
    tracked = {str(k) for k in log.list_pending_orders()}
    subs = log.list_order_submissions()
    sub_by_id = {str(v.get("order_id")): v for v in subs.values() if v.get("order_id")}
    rows = [_order_row(o, tracked=tracked, sub_by_id=sub_by_id) for o in orders or []]
    rows.sort(key=lambda r: str(r.get("entered_time") or ""), reverse=True)
    rows.sort(key=lambda r: not r["live"])   # live orders first (stable)
    unconfirmed = [
        {"client_order_ref": ref, "ticker": v.get("ticker"), "action": v.get("action"),
         "placed_at": v.get("placed_at"), "detail": v.get("detail"),
         "close_option_symbol": v.get("close_option_symbol"),
         "open_option_symbol": v.get("open_option_symbol")}
        for ref, v in subs.items()
        if v.get("status") in (SUB_UNKNOWN, SUB_SUBMITTING) and not v.get("order_id")]
    live_ids = {r["order_id"] for r in rows if r["live"]}
    status_by_id = {r["order_id"]: r["status"] for r in rows}
    # App-side pending records that are NOT working at the broker — the leftovers the
    # operator may want to clear (the broker shows them terminal, or not at all).
    stale = [
        {"order_id": str(oid), "ticker": rec.get("ticker"),
         "action": rec.get("action") or rec.get("kind"),
         "placed_at": rec.get("placed_at"),
         "broker_status": status_by_id.get(str(oid))}
        for oid, rec in log.list_pending_orders().items() if str(oid) not in live_ids]
    return {"orders": rows[:max(1, int(limit))], "unconfirmed": unconfirmed,
            "stale_pending": stale, "as_of": log.utcnow()}


def cancel_broker_order(order_id: str) -> dict:
    """Cancel an order at Schwab by its BROKER id — including one the app never
    recorded (a lost / id-less ack). An order the app tracks goes through the
    normal ``cancel_order`` lifecycle. Otherwise: read it from THIS book's account
    (so another account's order can't be touched), refuse if it already filled, DELETE
    it, and CONFIRM a terminal state before saying canceled. Never books anything —
    a fill that raced the cancel is left to ingestion/reconciliation."""
    order_id = str(order_id)
    if log.get_pending_order(order_id):
        return cancel_order(order_id)
    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)
    order = client.get_order(account_hash, order_id)
    if not order:
        raise ValueError(f"order {order_id} was not found on this book's Schwab account")
    raw = str(order.get("status") or "").upper()
    if raw == "FILLED":
        return {"order_id": order_id, "status": "filled", "raw_status": raw,
                "message": "It already filled at Schwab — nothing to cancel. "
                           "Run reconciliation to bring the app in line."}
    rec = {"account_hash": account_hash}
    if raw not in _TERMINAL_STATUSES:
        last_err = None
        for _ in range(max(1, int(config.CANCEL_POLL_MAX_ATTEMPTS))):
            try:
                client.cancel_order(account_hash, order_id)
                last_err = None
                break
            except Exception as e:  # noqa: BLE001 — refused DELETE; re-check the order
                last_err = e
                chk = _safe_status(client, rec, order_id)
                if chk == "FILLED":
                    return {"order_id": order_id, "status": "filled", "raw_status": chk,
                            "message": "It filled before the cancel reached Schwab. "
                                       "Run reconciliation to bring the app in line."}
                if chk in _TERMINAL_STATUSES:
                    last_err = None
                    break
                if config.CANCEL_POLL_INTERVAL_SEC:
                    time.sleep(config.CANCEL_POLL_INTERVAL_SEC)
        if last_err is not None:
            raise schwab_api.SchwabError(
                f"cancel of order {order_id} failed and it may still be working at "
                f"Schwab — cancel it in your broker: {last_err}")
        deadline = time.monotonic() + CANCEL_CONFIRM_TIMEOUT_S
        while time.monotonic() < deadline:
            time.sleep(CANCEL_CONFIRM_POLL_S)
            raw = _safe_status(client, rec, order_id) or raw
            if raw == "FILLED" or raw in _TERMINAL_STATUSES:
                break
        if raw == "FILLED":
            return {"order_id": order_id, "status": "filled", "raw_status": raw,
                    "message": "It filled before the cancel took. "
                               "Run reconciliation to bring the app in line."}
        if raw not in _TERMINAL_STATUSES:
            return {"order_id": order_id, "status": "pending_cancel", "raw_status": raw}
    # Terminal — close out any app submission this order was (or matches, if it never
    # got an id), so the "unconfirmed" row clears instead of lingering.
    syms = {(((leg.get("instrument") or {}).get("symbol")) or "").strip()
            for leg in order.get("orderLegCollection") or []}
    for ref, sub in log.list_order_submissions().items():
        same = str(sub.get("order_id") or "") == order_id
        orphan = (sub.get("status") == SUB_UNKNOWN and not sub.get("order_id") and
                  {(sub.get("close_option_symbol") or "").strip(),
                   (sub.get("open_option_symbol") or "").strip()} <= syms)
        if same or orphan:
            log.update_order_submission(ref, status=SUB_CANCELED, order_id=order_id,
                                        detail="canceled at the broker by the operator")
    log.append_order_journal({"event": "canceled_by_operator", "order_id": order_id,
                              "raw_status": raw})
    return {"order_id": order_id, "status": "canceled", "raw_status": raw}


def clear_unfilled_order(order_id: str | None = None, client_order_ref: str | None = None,
                         force: bool = False) -> dict:
    """Operator "clear it out": drop an order the app sent that never filled at the
    broker, so it stops showing and stops blocking a fresh send. Nothing is sent to
    Schwab — this only tidies the app's own records after checking the broker:

      * FILLED / partly filled -> refused (a fill must be booked, not cleared — re-poll).
      * still WORKING          -> refused (cancel it; clearing would forget a live order).
      * terminal (canceled / rejected / expired, nothing filled) -> cleared.
      * an id-less send that a clean recent-orders lookup can't find -> cleared (Schwab
        has no such order).
      * an order id Schwab can't return / an unreachable lookup -> needs ``force`` (the
        operator confirming Schwab has nothing, e.g. by checking TOS) — an unverifiable
        clear is never silent.

    An order with an id clears its pending record and releases its resubmission
    lock; an id-less send (UNKNOWN) is closed out as NOT_PLACED."""
    if not order_id and not client_order_ref:
        raise ValueError("order_id or client_order_ref is required")
    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)
    order_id = str(order_id) if order_id else None
    sub = log.get_order_submission(client_order_ref) if client_order_ref else None
    if sub is None and order_id:
        sub = next((v for v in log.list_order_submissions().values()
                    if str(v.get("order_id") or "") == order_id), None)
    if sub is not None and not order_id and sub.get("order_id"):
        order_id = str(sub["order_id"])
    if order_id and not log.get_pending_order(order_id) and sub is None:
        return {"cleared": False, "status": "not_found",
                "message": f"The app has no record of order {order_id}."}

    def refuse(status, message, **extra):
        return {"cleared": False, "status": status, "message": message, **extra}

    # --- what does the broker say? -------------------------------------------------
    order, verified = None, False
    if order_id:
        try:
            order = client.get_order(account_hash, order_id) or None
            verified = order is not None
        except Exception as e:  # noqa: BLE001 — unreadable is "unverified", not "gone"
            log.logger.warning("clear: could not read order %s (%s)", order_id, e)
    else:
        try:
            recent = client.list_orders(account_hash)
            verified = True
            sid = _match_recent_order(recent, sub.get("close_option_symbol"),
                                      sub.get("open_option_symbol"), since=sub.get("placed_at"))
            if sid:
                order_id = sid
                order = next((o for o in recent if str(o.get("orderId")) == sid), None)
        except Exception as e:  # noqa: BLE001
            log.logger.warning("clear: recent-orders lookup failed (%s)", e)
    raw = str((order or {}).get("status") or "").upper()
    if order is not None:
        if raw == "FILLED" or _num(order.get("filledQuantity")) > 0:
            return refuse("filled", "It filled (or partly filled) at Schwab — it can't be cleared. "
                                    "Re-poll / reconcile so the fill is booked.", order_id=order_id)
        if raw not in _TERMINAL_STATUSES:
            return refuse("working", "It is still working at Schwab — cancel it first; "
                                     "clearing would make the app forget a live order.",
                          order_id=order_id, raw_status=raw)
    elif not force and not (verified and not order_id):
        why = ("Schwab has no record of it" if verified
               else "Schwab couldn't be reached to check it")
        return refuse("unverified", f"{why}. If you've confirmed in TOS that it never went out, "
                                    "clear it anyway.", needs_force=True)

    # --- clear ---------------------------------------------------------------------
    note = "cleared by the operator" + (" (forced, not verified at the broker)" if order is None else "")
    rec = log.get_pending_order(order_id) if order_id else None
    if rec:
        _settle_order(order_id, rec, olc.CANCELED, raw or "CLEARED_BY_OPERATOR", note=note)
        log.pop_pending_order(order_id)
    if sub is not None:
        log.update_order_submission(
            sub.get("client_order_ref"), status=SUB_NOT_PLACED,
            **({"order_id": order_id} if order_id else {}),
            detail=f"{note}: it never filled at Schwab. Safe to send again.")
    log.append_order_journal({"event": "cleared_by_operator", "order_id": order_id,
                              "client_order_ref": (sub or {}).get("client_order_ref"),
                              "raw_status": raw or None, "forced": order is None})
    return {"cleared": True, "status": "cleared", "order_id": order_id, "message": note}


def _confirm_cancel(client, rec: dict, order_id: str) -> dict:
    """Confirm a just-issued cancel actually took before dropping the pending
    record. Schwab cancels asynchronously, so poll (bounded) until the order is
    terminal, fills (settle it), or the window closes.

    If it hasn't gone terminal within the window it may be PENDING_CANCEL or still
    WORKING (and could yet fill) — keep the pending record and report
    ``pending_cancel`` so the operator is told the order may still be live."""
    deadline = time.monotonic() + CANCEL_CONFIRM_TIMEOUT_S
    raw = ""
    while time.monotonic() < deadline:
        time.sleep(CANCEL_CONFIRM_POLL_S)
        raw = _safe_status(client, rec, order_id)
        if not raw:
            continue
        if raw == "FILLED" or raw in _TERMINAL_STATUSES:
            # Terminal after we requested the cancel — resolve it with fill/partial
            # awareness (a FILLED here is a fill-DURING-cancel; a partial is a
            # defensive-review state). cancel_requested=True drives that mapping.
            try:
                return _finalize_cancel_terminal(client, rec, order_id, cancel_requested=True)
            except Exception as e:  # noqa: BLE001 — a read blip must not lose the cancel
                # Terminal at the broker but resolving it failed (e.g. a get_order
                # error). The pending record is kept, so the next sweep settles it.
                log.logger.warning("cancel of %s confirmed terminal but settling failed (%s)",
                                   order_id, e)
                return {"order_id": order_id, "status": "pending_cancel", "raw_status": raw}

    # Accepted but not yet terminal — the order may still be working at Schwab.
    # Keep the pending record (never popped above) and say so plainly.
    return {"order_id": order_id, "status": "pending_cancel", "raw_status": raw or "PENDING_CANCEL"}


def _finalize_cancel_terminal(client, rec: dict, order_id: str, *, cancel_requested: bool) -> dict:
    """Resolve an order that is terminal at the broker during/after a cancel, with
    fill-quantity awareness (rules 3-4). Maps the raw status + filled quantity to a
    coded state and acts:

    - FILLED / fully filled -> reconcile the fill (never lose it). If it filled
      AFTER we requested the cancel, it's a fill-DURING-cancel: the position is
      unexpectedly LIVE -> high-priority alert, and NO resubmit (lock left blocking).
    - partial fill + canceled/expired -> PARTIAL_FILL_CANCELED: freeze the position
      for defensive review (trips the delta-coverage check) + alert. Flag only; the
      app never auto-fixes an unbalanced position. Resubmit blocked.
    - clean canceled/rejected/expired, zero filled -> clear the record; resubmit
      allowed once the terminal event is logged."""
    order = client.get_order(rec["account_hash"], order_id)
    raw = (order.get("status") or "").upper()
    filled, ordered = _order_filled_qty(order)

    if raw == "FILLED":
        # A genuine broker fill: order_status re-reads FILLED and books it through
        # the same commit/receipt path (no second, divergent commit here). If it
        # filled AFTER we asked to cancel it's a fill-DURING-cancel — the position
        # is unexpectedly LIVE: alert and leave the lock blocking (no resubmit).
        result = order_status(order_id)
        if cancel_requested:
            _settle_order(order_id, rec, olc.FILLED_DURING_CANCEL, raw, filled=filled)
            _alert_order(
                "ORDER_FILLED_DURING_CANCEL", rec.get("ticker"),
                f"{rec.get('ticker')} order {order_id} FILLED during cancel — the position "
                "is LIVE. Reconciled the fill; do NOT resubmit. Confirm delta coverage.",
                data={"order_id": str(order_id), "filled": filled})
        return result

    if filled > 0:
        # Terminal-but-not-FILLED yet some quantity filled: an unbalanced position
        # (or, in the contradictory "canceled-yet-filled" case, an ambiguous one).
        # Never silently commit OR drop it — freeze for defensive review and trip
        # the delta-coverage guardrail. The app flags; it never auto-fixes (rule 4).
        log.pop_pending_order(order_id)
        _settle_order(order_id, rec, olc.PARTIAL_FILL_CANCELED, raw, filled=filled, ordered=ordered)
        return _freeze_for_partial_fill_cancel(rec.get("ticker"), order_id, filled, ordered)

    # Clean terminal, zero filled.
    coded = olc.map_broker_status(raw, cancel_requested=cancel_requested)
    if not olc.is_terminal(coded):
        coded = olc.CANCELED  # defensive: an unexpected non-terminal here is treated as gone
    log.pop_pending_order(order_id)
    _settle_order(order_id, rec, coded, raw)
    return {"order_id": order_id,
            "status": "rejected" if coded == olc.REJECTED else "canceled",
            "raw_status": raw}


def _freeze_for_partial_fill_cancel(ticker: str, order_id: str, filled: float, ordered: float) -> dict:
    """A partial fill remained after the cancel: some quantity is LIVE, the rest was
    canceled — a two-leg entry can now be unbalanced (delta coverage unverified).
    Record it as a distinct coded review state, trip the delta-coverage guardrail
    review, and alert. The app FLAGS; it never auto-fixes (rule 4)."""
    summary = (f"order {order_id}: PARTIAL fill on cancel — {int(filled)} of {int(ordered)} "
               "filled, remainder canceled. Position may be unbalanced and its delta "
               "coverage is unverified. Frozen for review; the app will not auto-fix.")
    state = log.load_state()
    position = log.find_position(state, ticker) if ticker else None
    if position is not None:
        position["needs_review"] = True
        review = dict(position.get("review") or {})
        review["since"] = log.utcnow()
        review["summary"] = summary
        classes = set(review.get("classifications") or [])
        classes.add("PARTIAL_FILL_CANCELED")
        classes.add("DELTA_COVERAGE_CHECK")  # trips the delta-coverage guardrail review
        review["classifications"] = sorted(classes)
        review["partial_fill_cancel"] = {
            "order_id": str(order_id), "filled": int(filled), "ordered": int(ordered),
            "at": log.utcnow()}
        position["review"] = review
        log.save_state(state)
    _alert_order("ORDER_PARTIAL_FILL_CANCELED", ticker, summary,
                 data={"order_id": str(order_id), "filled": int(filled), "ordered": int(ordered)})
    log.logger.error("PARTIAL FILL ON CANCEL %s (%s): %s/%s — froze position, no auto-fix",
                     order_id, ticker, int(filled), int(ordered))
    return {"order_id": order_id, "status": "partial_fill_canceled", "frozen": True,
            "ticker": ticker, "filled": int(filled), "ordered": int(ordered), "summary": summary}


def _hard_lock_unknown(order_id: str, rec: dict, err: str) -> None:
    """The broker state of an order is UNKNOWN (cancel failed, still working). Lock
    the position intent so no new order can be sent while a working order might be
    live (rule 5), log a LOCKED_UNKNOWN transition, and alert. The pending record
    is kept — the startup reconciler (or a later poll) resolves it."""
    _settle_order(order_id, rec, olc.LOCKED_UNKNOWN, "UNKNOWN", error=err)
    _alert_order(
        "ORDER_STATE_UNKNOWN", rec.get("ticker"),
        f"{rec.get('ticker')} order {order_id}: cancel failed and the order may still be "
        "WORKING at the broker. Position hard-locked — resolve manually before trading it.",
        data={"order_id": str(order_id), "error": err})


def reconcile_pending_orders_on_startup() -> dict:
    """On app start, re-poll every locally non-terminal pending order against the
    broker BEFORE any new order activity is allowed for those positions (rule 6).

    A crash can leave a WORKING order in state.json that the app has otherwise
    forgotten. Re-polling settles it (fill / cancel / reject / partial), which
    releases or review-locks its intent. If the broker can't be reached for an
    order, its position is HARD-LOCKED (LOCKED_UNKNOWN) so no new order can be sent
    while a working order might still be live — a crash mid-cancel must never
    orphan a broker order invisibly. Best-effort per order; one failure never
    blocks reconciling the rest. Safe no-op when no live broker is configured."""
    if not schwab_api.configured():
        return {"reconciled": 0, "pending": 0, "skipped": "broker-not-configured"}
    pending = list(log.list_pending_orders().items())
    resolved = 0
    for order_id, rec in pending:
        try:
            res = order_status(order_id)
            if res.get("status") not in ("working", "pending_cancel", "unknown"):
                resolved += 1
        except Exception as e:  # noqa: BLE001 — unreachable broker: hard-lock, don't skip
            log.logger.error("startup reconcile: order %s unresolved (%s) — hard-locking", order_id, e)
            try:
                _hard_lock_unknown(order_id, rec, str(e))
            except Exception:  # noqa: BLE001 — never let one bad order abort startup
                pass
    if pending:
        log.logger.info("startup reconcile: %s/%s pending orders resolved", resolved, len(pending))
    return {"reconciled": resolved, "pending": len(pending)}


def list_pending_orders() -> list[dict]:
    """Operator-facing view of the active book's pending orders — placed at the
    broker but not yet settled (filled / canceled / rejected) in state.

    A record left here after a fill has already happened is exactly the trace a
    lost fill leaves behind (the poll that would have booked it never ran, or
    its commit was overwritten): the captured at-order stock price and the
    placement limit still live on it, so a re-poll can book the fill with the
    same economics the original poll would have used."""
    lock_by_order = {}
    state = log.load_state()
    for lock in (state.get("order_locks") or {}).values():
        if lock.get("order_id") is not None:
            lock_by_order[str(lock["order_id"])] = lock.get("state")
    out = []
    for oid, rec in (state.get("pending_orders") or {}).items():
        payload = rec.get("payload") or {}
        out.append({
            "order_id": str(oid),
            "ticker": rec.get("ticker"),
            "action": rec.get("action") or rec.get("kind"),
            "kind": rec.get("kind"),
            "contracts": rec.get("contracts"),
            "strike": rec.get("strike"),
            "expiration": payload.get("expiration") or payload.get("to_expiration"),
            "option_symbol": rec.get("option_symbol"),
            "limit_price": rec.get("limit_price"),
            "stock_price": rec.get("stock_price"),
            "price_source": rec.get("price_source"),
            "placed_at": rec.get("placed_at"),
            "filled": rec.get("filled"),
            "lock_state": lock_by_order.get(str(oid)),
        })
    out.sort(key=lambda r: r.get("placed_at") or "")
    return out


def repoll_pending_orders() -> dict:
    """Operator-triggered re-poll of every pending order against the broker —
    the startup reconciler's sweep, on demand, without waiting for a restart.

    Each order goes through the ordinary ``order_status`` path, so a FILLED
    order is booked with the pending record's captured stock price and cleared;
    a terminal cancel/reject clears it; a working order stays. Unlike the
    startup sweep this never hard-locks on a broker read failure: the operator is
    looking at the result, and a transient 429 on a click must not lock a
    position — the error is reported per order and the record is kept."""
    if not schwab_api.configured():
        return {"skipped": "broker-not-configured", "polled": 0, "settled": 0, "results": []}
    results = []
    settled = 0
    for order_id, rec in log.list_pending_orders().items():
        row = {"order_id": str(order_id), "ticker": rec.get("ticker"),
               "action": rec.get("action") or rec.get("kind")}
        try:
            res = order_status(order_id)
            row["status"] = res.get("status")
            row["raw_status"] = res.get("raw_status")
            if res.get("execution_id"):
                row["execution_id"] = res["execution_id"]
            if row["status"] not in ("working", "pending_cancel", "unknown", "partially_filled"):
                settled += 1
        except Exception as e:  # noqa: BLE001 — report per order, keep the record
            log.logger.warning("re-poll: order %s unresolved (%s)", order_id, e)
            row["status"] = "error"
            row["error"] = str(e)
        results.append(row)
    return {"polled": len(results), "settled": settled, "results": results,
            "remaining": len(log.list_pending_orders())}


def resolve_unconfirmed_submissions(now: datetime | None = None) -> dict:
    """Autonomously resolve sends whose broker outcome the app never learned. An
    order whose ack was lost / carried no id has NO pending record, so nothing else
    sees it. Recover its id by recent-orders match (a live one is then registered as
    pending and cancelled by the normal sweep) or, once a successful lookup still
    finds nothing, resolve it NOT_PLACED (see ``submission_status``). Bounded, never
    re-submits. Records < 30s old are still the placing client's to confirm."""
    now = now or datetime.now(timezone.utc)
    out = {"checked": 0, "errors": []}
    for ref, sub in log.list_order_submissions().items():
        if sub.get("status") != SUB_UNKNOWN or sub.get("order_id"):
            continue
        age = _age_seconds(sub.get("placed_at"), now)
        if age is None or age < 30 or age > config.UNKNOWN_RESOLVE_MAX_AGE_SECONDS:
            continue
        out["checked"] += 1
        try:
            submission_status(ref)
        except Exception as e:  # noqa: BLE001 — one bad ref never blocks the sweep
            log.logger.warning("unconfirmed-order resolve of %s failed (%s)", ref, e)
            out["errors"].append({"client_order_ref": str(ref), "error": str(e)})
    return out


def settle_pending_orders(now: datetime | None = None) -> dict:
    """Autonomously settle pending orders nobody is watching any more: poll each
    against the broker so a fill is booked (and a cancel/reject cleared) without the
    operator clicking re-poll. Only orders older than the client's own fill-wait
    window — a live browser owns a young order, and two pollers must not both commit
    the same fill. A still-working order is left for the stale-order cancel."""
    now = now or datetime.now(timezone.utc)
    out = {"polled": 0, "settled": 0, "errors": []}
    min_age = config.ORDER_FILL_WAIT_SECONDS + 15
    for order_id, rec in log.list_pending_orders().items():
        age = _age_seconds(rec.get("placed_at"), now)
        if age is None or age < min_age:
            continue
        out["polled"] += 1
        try:
            res = order_status(order_id)
            if res.get("status") not in ("working", "pending_cancel", "unknown",
                                         "partially_filled"):
                out["settled"] += 1
        except Exception as e:  # noqa: BLE001 — one bad order never blocks the sweep
            log.logger.warning("auto-settle of order %s failed (%s)", order_id, e)
            out["errors"].append({"order_id": str(order_id), "error": str(e)})
    return out


def cancel_stale_pending_orders(now: datetime | None = None) -> dict:
    """Server-side backstop for the fill-wait-then-cancel policy: an order that
    hasn't filled quickly is meant to be cancelled and repriced, never left
    resting indefinitely (frontend/src/orderFlow.js). But that logic only runs
    while the browser tab that placed the order stays open and its poll loop
    keeps ticking — a locked phone, a closed tab, or a dropped connection during
    that window leaves nothing to cancel a WORKING order, and it just sits there
    until someone notices and cancels it by hand at the broker.

    Cancels every pending order older than config.PENDING_ORDER_STALE_SECONDS —
    deliberately well past ORDER_FILL_WAIT_SECONDS so this never races a live
    client's own cancel; it only catches the case where that one never ran.
    Called from the scheduler tick (alert_scheduler), independent of any
    browser tab. Best-effort per order: cancel_order already handles a fill
    that slipped in and an already-terminal order; one failure (broker
    unreachable, a stubborn WORKING) never blocks the rest. Safe no-op when no
    live broker is configured."""
    if not schwab_api.configured():
        return {"checked": 0, "canceled": 0, "errors": []}
    if now is None:
        now = datetime.now(timezone.utc)
    threshold = config.PENDING_ORDER_STALE_SECONDS
    checked = 0
    canceled = 0
    errors = []
    resolve_unconfirmed_submissions(now)
    settle_pending_orders(now)
    for order_id, rec in log.list_pending_orders().items():
        placed_at = rec.get("placed_at")
        if not placed_at:
            continue
        try:
            placed = datetime.strptime(str(placed_at), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
        if (now - placed).total_seconds() < threshold:
            continue
        checked += 1
        try:
            res = cancel_order(order_id)
            if res.get("status") in ("canceled", "rejected", "filled"):
                canceled += 1
        except Exception as e:  # noqa: BLE001 — one bad order never blocks the sweep
            log.logger.warning("stale-order sweep: cancel of %s failed (%s)", order_id, e)
            errors.append({"order_id": str(order_id), "error": str(e)})
    return {"checked": checked, "canceled": canceled, "errors": errors}


def _capture_entry_context(ticker: str, payload: dict) -> dict | None:
    """Freeze the immutable entry_context snapshot at entry time, and fire the
    low-severity data-quality alert if too many tracked fields came back null.

    entry_context.capture is already fully guarded (never raises, never fetches),
    but this wrapper is belt-and-suspenders: snapshot capture must NEVER block or
    delay an execution (config.SNAPSHOT_NEVER_BLOCKS_EXECUTION), so any failure
    here degrades to a null snapshot and the trade still logs."""
    try:
        import entry_context
        snap = entry_context.capture(ticker, payload)
    except Exception:  # noqa: BLE001 — a snapshot must never block an entry
        return None
    try:
        dq = (snap or {}).get("data_quality") or {}
        if dq.get("over_null_threshold"):
            import alerts
            alerts.record_event(
                "SNAPSHOT_DATA_QUALITY", ticker,
                f"{ticker} entry snapshot: {dq['null_fields']}/{dq['tracked_fields']} "
                f"tracked fields null ({dq['null_field_fraction']:.0%}) — "
                "calibration telemetry for this entry is thin.",
                data={"null_field_fraction": dq["null_field_fraction"],
                      "missing": dq.get("missing", [])},
                # LOW-severity telemetry — logged for visibility, not pushed to
                # the operator's phone (a data-quality note, not a trade signal).
                notify=False)
    except Exception:  # noqa: BLE001 — alerting is best-effort too
        pass
    return snap


def _norm_exp(value) -> str | None:
    return str(value)[:10] if value else None


def _match_leg(legs: list[dict], strike, expiration=None) -> dict | None:
    """Find the LEAP leg a strike (+ optional expiration) identifies. Strike
    alone matches when it's unambiguous; expiration disambiguates same-strike
    ladders. Used identically at build time (to stamp the execution) and at
    apply time (to mutate the position), so the two can never disagree."""
    exp = _norm_exp(expiration)
    matches = [l for l in legs if _strike_eq(l.get("strike"), strike)]
    if exp is not None:
        matches = [l for l in matches if _norm_exp(l.get("expiration")) == exp]
    return matches[0] if matches else None


def _buy_leap(payload, ticker, strike, contracts, stock_price):
    # execution_price is per-contract total dollars; execution_total is the trade.
    price_per_contract = float(payload.get("execution_price") or 0)
    total = float(payload.get("execution_total") or price_per_contract * contracts)
    intrinsic_per_contract = max((stock_price or 0) - (strike or 0), 0) * 100
    extrinsic_at_entry = float(payload.get("extrinsic_captured")
                               or max(price_per_contract - intrinsic_per_contract, 0) * contracts)
    execution = {
        "ticker": ticker, "action": "buy_leap", "strike": strike, "contracts": contracts,
        "execution_price": price_per_contract, "execution_total": total,
        "extrinsic_captured": round(extrinsic_at_entry, 2), "stock_price": stock_price,
        "expiration": _norm_exp(payload.get("expiration")),
    }

    # Multi-tranche classification, stamped on the immutable record so the
    # derived-ledger replay never needs position state: "merge" = more of the
    # identical contract (scale-in), "add" = a new leg beside existing ones.
    # Absent = fresh entry (or a roll — the roll id decides that at replay).
    existing = log.find_position(log.load_state(), ticker)
    legs_now = log.leap_legs(existing) if existing else []
    if _match_leg(legs_now, strike, payload.get("expiration")) is not None:
        execution["leap_add"] = "merge"
    elif legs_now:
        execution["leap_add"] = "add"

    # Level-5 gate context: log any override (with what it overrode) on the
    # immutable record, and resolve the circuit breaker + dividend to store.
    gate = payload.get("_account_gate") or {}
    if payload.get("override_reason"):
        execution["override"] = {
            "reason": str(payload["override_reason"]).strip(),
            "failed_checks": gate.get("blocking_failures", []),
        }

    # Entry REQUIRES a line-in-the-sand: operator's price, else the suggested
    # default max(MA50, entry - 2xATR) — the entry always stores one.
    cb_price = payload.get("circuit_breaker_price")
    cb_source = "operator"
    if cb_price is None:
        cb_price = (gate.get("suggested_circuit_breaker") or {}).get("price")
        cb_source = "default"
        if cb_price is None:
            import account_gate
            cb_price = account_gate.suggested_circuit_breaker(ticker).get("price")
    # entry_price is the underlying's price at entry — the reference the
    # circuit-breaker drawdown leg (>= 15% drop) measures against.
    circuit_breaker = ({"price": round(float(cb_price), 2), "source": cb_source,
                        "set_at": log.utcnow()[:10],
                        "entry_price": round(float(stock_price), 2) if stock_price else None}
                       if cb_price is not None else None)
    execution["circuit_breaker_price"] = circuit_breaker["price"] if circuit_breaker else None

    dividend = gate.get("dividend")
    if dividend is None:
        import dividends
        try:
            dividend = dividends.next_dividend(ticker)
        except Exception:  # noqa: BLE001 — dividend data must never block an entry
            dividend = {"ex_date": None, "amount": None, "source": "error"}

    # Entry-context snapshot AT ENTRY, frozen onto the immutable execution — the
    # closed-cycle record later shows every feature value that produced the GO
    # verdict (this cannot be re-derived after the fact). It's also mirrored onto
    # the position (apply below) for the live UI. Captured once; never modified.
    entry_context = _capture_entry_context(ticker, payload)
    execution["entry_context"] = entry_context

    def apply(position):
        legs = log.leap_legs(position)
        position["leap_legs"] = legs
        match = _match_leg(legs, strike, payload.get("expiration"))
        if match is not None:
            # Scale-in: more of the identical contract — counts, cost and the
            # extrinsic payback target all add; the cycle just grows.
            match["contracts"] = int(match.get("contracts") or 0) + contracts
            match["cost_basis"] = round(float(match.get("cost_basis") or 0) + total, 2)
            match["current_bid"] = round(float(match.get("current_bid") or 0) + total, 2)
            match["intrinsic"] = round(intrinsic_per_contract * match["contracts"], 2)
            match["extrinsic"] = round(float(match.get("extrinsic") or 0) + extrinsic_at_entry, 2)
            match["extrinsic_at_entry"] = round(
                float(match.get("extrinsic_at_entry") or 0) + extrinsic_at_entry, 2)
        else:
            legs.append({
                "strike": strike, "contracts": contracts, "cost_basis": total,
                "current_bid": total, "intrinsic": round(intrinsic_per_contract * contracts, 2),
                "extrinsic": round(extrinsic_at_entry, 2),
                "entry_date": log.utcnow()[:10], "dte": payload.get("dte", config.LEAP_TARGET_DTE),
                "expiration": payload.get("expiration"),
                "extrinsic_at_entry": round(extrinsic_at_entry, 2), "extrinsic_collected_to_date": 0,
            })
        if len(legs) == 1 and match is None:
            # Fresh entry (or a roll's buy side): a new engine starts a new
            # cycle. Adds to a running engine keep the original entry date and
            # line-in-the-sand — scaling in must not move the sand line.
            position["entry_date"] = log.utcnow()[:10]
            position["circuit_breaker"] = circuit_breaker
            position["dividend"] = dividend
            # Freeze the entry-context onto the position (written once, never
            # regenerated — recompute_derived treats it as opaque raw record).
            position["entry_context"] = entry_context
        else:
            if position.get("circuit_breaker") is None:
                position["circuit_breaker"] = circuit_breaker
            if position.get("dividend") is None:
                position["dividend"] = dividend
        position["leap"] = legs[0]
        position["status"] = "active"
    return execution, apply


def _close_leap(payload, ticker, strike, contracts, stock_price):
    """Sell the deep-ITM LEAP to close (exit or roll the long).

    close_price is per-contract total dollars (mirrors buy_leap's execution_price).
    Realized P&L is the sale proceeds minus the stored cost basis; the position's
    leap is cleared and the position is marked closed if no shares/shorts remain.
    """
    close_per_contract = float(payload.get("close_price") or 0)
    close_total = float(payload.get("close_total") or close_per_contract * contracts)
    intrinsic_per_contract = max((stock_price or 0) - (strike or 0), 0) * 100
    extrinsic_remaining = max(close_per_contract - intrinsic_per_contract, 0) * contracts

    # Cost basis from the stored LEAP leg the strike/expiration identifies
    # (caller may override). With one leg this is exactly the old behavior.
    state = log.load_state()
    position = log.find_position(state, ticker)
    legs_now = log.leap_legs(position) if position else []
    leg = _match_leg(legs_now, strike, payload.get("expiration")) or (legs_now[0] if legs_now else {})
    cost_basis = payload.get("cost_basis")
    cost_basis = float(cost_basis if cost_basis is not None else leg.get("cost_basis") or 0)
    realized_pnl = round(close_total - cost_basis, 2)

    # Coded exit reason + optional typed note, frozen on the immutable close so
    # the derived cycle can be bucketed by why it ended (and never re-inferred).
    # For operator closes these were validated/normalized at the execute()
    # boundary; the internal LEAP-roll close supplies its own coded reason.
    import entry_context
    import exit_reasons
    exit_reason = exit_reasons.normalize(payload.get("exit_reason"))
    execution = {
        "ticker": ticker, "action": "close_leap", "strike": strike, "contracts": contracts,
        "close_price": close_per_contract, "close_total": close_total, "stock_price": stock_price,
        "cost_basis": round(cost_basis, 2), "realized_pnl": realized_pnl,
        "extrinsic_remaining": round(extrinsic_remaining, 2),
        "exit_reason": exit_reason,
        "exit_note": (payload.get("exit_note") or None),
        # Exit-time counterpart metrics (same stock-level set as the entry
        # snapshot) so calibration can compute entry->exit deltas.
        "exit_metrics": entry_context.exit_metrics(ticker),
        "expiration": _norm_exp(leg.get("expiration") or payload.get("expiration")),
        # Stamped so the payback replay knows whether this close ended the
        # cycle (last leg out) or the engine kept running on remaining legs.
        "legs_remaining": max(len(legs_now) - 1, 0),
    }

    def apply(position):
        legs = log.leap_legs(position)
        position["leap_legs"] = legs
        target = _match_leg(legs, strike, payload.get("expiration")) or (legs[0] if legs else None)
        if target is not None:
            legs.remove(target)
        position["leap"] = legs[0] if legs else None
        shares = position.get("shares") or {}
        if not legs and not position.get("short_calls") and int(shares.get("count") or 0) == 0:
            position["status"] = "closed"
    return execution, apply


def _sell_short(payload, ticker, strike, contracts, stock_price):
    premium_per_share = float(payload.get("premium_per_share") or 0)
    premium_total = float(payload.get("premium_total") or premium_per_share * contracts * 100)
    intrinsic_per_share = max((stock_price or 0) - (strike or 0), 0)
    entry_extrinsic_per_share = round(max(premium_per_share - intrinsic_per_share, 0), 4)
    execution = {
        "ticker": ticker, "action": "sell_short", "strike": strike, "contracts": contracts,
        "premium_per_share": premium_per_share, "premium_total": premium_total,
        "stock_price": stock_price, "entry_extrinsic_per_share": entry_extrinsic_per_share,
    }
    # The leg's expiry belongs on the immutable execution too, not only on the
    # position mirror: CONFIRMED LIVE a buy-write's call booked with none, so
    # the log could never say which week it was and the drift check could not
    # match it to the mirror's leg.
    if _norm_exp(payload.get("expiration")):
        execution["expiration"] = _norm_exp(payload.get("expiration"))
    # ROLL_STRIKE_CHOICE (TRAVIS_EXTENSION, shadow/telemetry-only) — present only
    # when this open leg came from the Roll dialog's regime-target advisory
    # (roll_advisor / strike_policy.regime_target_strike). A nested, ADDITIVE
    # field: recompute_derived's theta ledger reads only named scalar
    # fields (net_juice/net_juice_total etc, see logging_handler.py) and never
    # this key, so it carries no accounting weight — it exists purely so a later
    # analysis can see what was recommended vs. what was actually chosen.
    choice = payload.get("roll_strike_choice")
    if choice:
        execution["roll_strike_choice"] = dict(choice)

    def apply(position):
        position.setdefault("short_calls", []).append({
            "strike": strike, "contracts": contracts, "open_date": log.utcnow()[:10],
            "expiration": payload.get("expiration"),
            "dte": payload.get("dte", 5), "entry_extrinsic_per_share": entry_extrinsic_per_share,
            "entry_premium_total": premium_total, "current_bid": premium_per_share,
            "current_cost": premium_total,
        })
        # Mirrors _buy_shares: a position marked "closed" that gains a leg is no
        # longer closed. Without this, adopting a historical short (its real date
        # predates a close already booked on the SAME position object — find_
        # position keys only on ticker) leaves a leg stuck on a "closed" position,
        # invisible to both the Positions tab and reconcile's expected view
        # (both skip status=="closed" outright).
        position["status"] = "active"
    return execution, apply


def _close_short(payload, ticker, strike, contracts, stock_price):
    close_per_share = float(payload.get("close_price_per_share") or 0)
    close_total = float(payload.get("close_total") or close_per_share * contracts * 100)
    intrinsic_per_share = max((stock_price or 0) - (strike or 0), 0)
    extrinsic_paid_back = round(max(close_per_share - intrinsic_per_share, 0), 4)

    # Pull the matching open short to recover what extrinsic we originally sold.
    state = log.load_state()
    position = log.find_position(state, ticker)
    extrinsic_sold = payload.get("extrinsic_sold")
    expiration = _norm_exp(payload.get("expiration"))
    if position:
        for sc in position.get("short_calls", []):
            if sc.get("strike") == strike:
                if extrinsic_sold is None:
                    extrinsic_sold = sc.get("entry_extrinsic_per_share")
                expiration = expiration or _norm_exp(sc.get("expiration"))
                break
    extrinsic_sold = round(float(extrinsic_sold or 0), 4)
    net_juice = round(extrinsic_sold - extrinsic_paid_back, 4)
    net_juice_total = round(net_juice * contracts * 100, 2)
    execution = {
        "ticker": ticker, "action": "close_short", "strike": strike, "contracts": contracts,
        "close_price_per_share": close_per_share, "close_total": close_total,
        "stock_price": stock_price, "extrinsic_sold": extrinsic_sold,
        "extrinsic_paid_back": extrinsic_paid_back, "net_juice": net_juice,
        "net_juice_total": net_juice_total,
    }
    if expiration:
        execution["expiration"] = expiration

    def apply(position):
        # Contract-aware close: reduce the matching short leg(s) by the closed
        # quantity, dropping a leg only when it is fully closed. A full close
        # (contracts == the leg's contracts) reduces to zero and drops it — the
        # original behavior — while a partial close (a partially-filled roll)
        # leaves the remainder open with proportionally-scaled cost fields.
        remaining = int(contracts or 0)
        kept = []
        for sc in position.get("short_calls", []):
            if remaining <= 0 or sc.get("strike") != strike:
                kept.append(sc)
                continue
            have = int(sc.get("contracts") or 0)
            if have > remaining:
                frac = (have - remaining) / have
                sc["contracts"] = have - remaining
                for k in ("entry_premium_total", "current_cost"):
                    if sc.get(k) is not None:
                        sc[k] = round(float(sc[k]) * frac, 2)
                remaining = 0
                kept.append(sc)
            else:
                remaining -= have  # leg fully closed -> dropped
        position["short_calls"] = kept
    return execution, apply


# ---- Shares base leg (schema v20) ------------------------------------------

def _reduce_shares(position: dict, qty: int) -> None:
    """Reduce a position's owned-share count by ``qty`` (a sale or a called-away
    delivery). Cost basis per share is unchanged by a reduction; pct_to_cap and
    status follow. The immutable execution is the source of truth — this just
    keeps the position mirror in sync (positions are not replayed)."""
    shares = position.setdefault("shares", {"count": 0, "cost_basis_per_share": None,
                                            "cap": config.SHARE_CAP, "pct_to_cap": 0,
                                            "acquisition_records": []})
    new_count = max(int(shares.get("count") or 0) - int(qty or 0), 0)
    shares["count"] = new_count
    cap = int(shares.get("cap") or config.SHARE_CAP)
    shares["pct_to_cap"] = round(new_count / cap * 100) if cap else 0
    if new_count == 0:
        shares["cost_basis_per_share"] = None
    if (new_count == 0 and not log.leap_legs(position)
            and not (position.get("short_calls") or [])):
        position["status"] = "closed"


def _buy_shares(payload, ticker, stock_price):
    """Buy the real-share base leg (schema v20): delta == 1.0, zero extrinsic, no
    DTE — the SHARES parallel to _buy_leap. Never reshapes a buy_leap record;
    ``buy_shares`` is its own append-only action. Weighted-average cost basis, an
    append-only acquisition_record, and the structure-agnostic line-in-the-sand /
    dividend / entry-context scaffolding an entry needs."""
    qty = int(payload.get("qty") or payload.get("shares") or 0)
    price_per_share = float(payload.get("price_per_share")
                            if payload.get("price_per_share") is not None else (stock_price or 0))
    total = float(payload.get("execution_total") or price_per_share * qty)
    acquired_date = log.utcnow()[:10]
    execution = {
        "ticker": ticker, "action": "buy_shares", "qty": qty,
        "price_per_share": round(price_per_share, 4), "execution_total": round(total, 2),
        "stock_price": stock_price,
    }

    gate = payload.get("_account_gate") or {}
    if payload.get("override_reason"):
        execution["override"] = {"reason": str(payload["override_reason"]).strip(),
                                 "failed_checks": gate.get("blocking_failures", [])}
    # Index mode only (strategy_mode): where the cash came from, already checked by
    # the Martingale guard (index_ledger.validate_funding_source). Legacy buys
    # never carry it, so their records are unchanged.
    if payload.get("_funding_source"):
        execution["funding_source"] = payload["_funding_source"]

    # Line-in-the-sand: the circuit breaker (drawdown / MA legs) is structure-
    # agnostic and still applies to a shares base; resolve it exactly like an entry.
    cb_price = payload.get("circuit_breaker_price")
    cb_source = "operator"
    if cb_price is None:
        cb_price = (gate.get("suggested_circuit_breaker") or {}).get("price")
        cb_source = "default"
        if cb_price is None:
            import account_gate
            cb_price = account_gate.suggested_circuit_breaker(ticker).get("price")
    circuit_breaker = ({"price": round(float(cb_price), 2), "source": cb_source,
                        "set_at": acquired_date,
                        "entry_price": round(float(stock_price), 2) if stock_price else None}
                       if cb_price is not None else None)
    execution["circuit_breaker_price"] = circuit_breaker["price"] if circuit_breaker else None

    dividend = gate.get("dividend")
    if dividend is None:
        import dividends
        try:
            dividend = dividends.next_dividend(ticker)
        except Exception:  # noqa: BLE001 — dividend data must never block an entry
            dividend = {"ex_date": None, "amount": None, "source": "error"}

    entry_context = _capture_entry_context(ticker, payload)
    execution["entry_context"] = entry_context

    # Income profile (schema v21) — stamped from the entry payload, never re-derived
    # afterwards: once a position is open, a yield print must not be able to silently
    # re-profile it. Anything that is not an explicit DIVIDEND_COMPOUNDER normalizes
    # to JUICE_ENGINE (the CFM default), so omission can never enrol a position into
    # the extension. Also recorded on the immutable execution so the sleeve a lot was
    # bought under is a matter of record, not of current state.
    profile = income_profile.normalize(payload.get("income_profile"))
    execution["income_profile"] = profile

    def apply(position):
        shares = position.setdefault("shares", {"count": 0, "cost_basis_per_share": None,
                                                "cap": config.SHARE_CAP, "pct_to_cap": 0,
                                                "acquisition_records": []})
        shares.setdefault("acquisition_records", [])
        old_count = int(shares.get("count") or 0)
        old_cb = float(shares.get("cost_basis_per_share") or 0)
        new_count = old_count + qty
        if new_count > 0:
            shares["cost_basis_per_share"] = round(
                (old_count * old_cb + qty * price_per_share) / new_count, 4)
        shares["count"] = new_count
        cap = int(shares.get("cap") or config.SHARE_CAP)
        shares["cap"] = cap
        shares["pct_to_cap"] = round(new_count / cap * 100) if cap else 0
        shares["acquisition_records"].append({
            "date": acquired_date, "qty": qty, "price": round(price_per_share, 4),
            "source": payload.get("source") or "app", "execution_id": execution.get("id"),
        })
        fresh = old_count == 0 and not log.leap_legs(position)
        if fresh:
            position["position_type"] = position_types.SHARES
            position["entry_date"] = acquired_date
            position["circuit_breaker"] = circuit_breaker
            position["dividend"] = dividend
            position["entry_context"] = entry_context
            # Only a FRESH entry sets the sleeve. A scale-in (or a builder lot add)
            # into an open position inherits whatever the position was opened as —
            # re-profiling a live position mid-flight would move its benchmark leg
            # and its shadow floor underneath it.
            position["income_profile"] = profile
        else:
            position.setdefault("position_type", position_types.SHARES)
            position.setdefault("income_profile", profile)
            if position.get("circuit_breaker") is None:
                position["circuit_breaker"] = circuit_breaker
            if position.get("dividend") is None:
                position["dividend"] = dividend
        position["status"] = "active"
    return execution, apply


def _sell_shares(payload, ticker, stock_price):
    """Sell shares from the base leg (operator rotation / trim, OR the final leg
    of exit_position()'s full exit). Realized P&L vs the lot cost basis. NOT a
    called-away assignment — that is close_shares_assigned, booked at the short
    strike with a CALLED_AWAY exit reason.

    exit_reason/exit_note are OPTIONAL and unvalidated here (a plain trim never
    sets them) — normalized to a recognized code when present so a full exit
    routed through this action carries the same coded provenance close_leap
    does, without gating an ordinary share sale on the exit-reason menu."""
    import exit_reasons
    qty = int(payload.get("qty") or payload.get("shares") or 0)
    price_per_share = float(payload.get("price_per_share")
                            if payload.get("price_per_share") is not None else (stock_price or 0))
    proceeds = float(payload.get("execution_total") or price_per_share * qty)
    state = log.load_state()
    position = log.find_position(state, ticker)
    shares = (position.get("shares") if position else {}) or {}
    cost_ps = float(payload.get("cost_basis_per_share")
                    if payload.get("cost_basis_per_share") is not None
                    else shares.get("cost_basis_per_share") or 0)
    realized_pnl = round(proceeds - cost_ps * qty, 2)
    execution = {
        "ticker": ticker, "action": "sell_shares", "qty": qty,
        "price_per_share": round(price_per_share, 4), "execution_total": round(proceeds, 2),
        "stock_price": stock_price, "cost_basis_per_share": round(cost_ps, 4),
        "realized_pnl": realized_pnl,
        "exit_reason": exit_reasons.normalize(payload.get("exit_reason")),
        "exit_note": (payload.get("exit_note") or None),
    }

    def apply(position):
        _reduce_shares(position, qty)
    return execution, apply


def _shares_assigned_leg(payload, ticker, strike, contracts, stock_price):
    """The SHARES called-away exit-with-P&L (analog of _close_leap): owned shares
    are delivered at the short strike — a clean covered-call assignment, not a
    synthetic short. proceeds = strike x 100 x contracts; realized P&L vs the lot
    cost basis; exit_reason = CALLED_AWAY (structure-agnostic, note-free)."""
    import entry_context as _entry_context
    import exit_reasons
    qty = int(payload.get("qty") or (int(contracts or 0) * config.SHARES_PER_LOT))
    strike = float(strike or 0)
    proceeds = round(strike * qty, 2)
    state = log.load_state()
    position = log.find_position(state, ticker)
    shares = (position.get("shares") if position else {}) or {}
    cost_ps = float(payload.get("cost_basis_per_share")
                    if payload.get("cost_basis_per_share") is not None
                    else shares.get("cost_basis_per_share") or 0)
    realized_pnl = round(proceeds - cost_ps * qty, 2)
    execution = {
        "ticker": ticker, "action": "close_shares_assigned", "strike": strike,
        "contracts": int(contracts or 0), "qty": qty, "proceeds": proceeds,
        "cost_basis_per_share": round(cost_ps, 4), "realized_pnl": realized_pnl,
        "stock_price": stock_price,
        "exit_reason": exit_reasons.ExitReason.CALLED_AWAY, "exit_note": None,
        "exit_metrics": _entry_context.exit_metrics(ticker),
    }

    def apply(position):
        _reduce_shares(position, qty)
    return execution, apply


def _roll_reason(payload) -> str:
    reason = (payload.get("roll_reason") or "").strip()
    return reason if reason in ROLL_REASONS else "scheduled"


def _next_roll_id(state) -> str:
    n = sum(1 for e in state.get("executions", [])
            if e.get("roll_id") and e.get("action") == "close_short")
    return f"roll_{n + 1:03d}"


def _roll_short(payload, ticker, contracts, stock_price, mode, price_source):
    """Roll an open short in one operation: buy to close the existing leg, then
    sell a new one. The caller chooses the new week (``to_expiration``/``to_dte``)
    and strike (``to_strike``) independently — same week / different week and same
    strike / different strike are all just different values here.

    Paper (logged) mode records both legs immediately at the supplied/midpoint
    prices. LIVE mode transmits ONE two-leg net-credit/debit ticket (no legging
    risk) and commits both legs only when the ticket fills, via the same
    pending -> poll -> commit/auto-cancel lifecycle as single-leg orders."""
    from_strike = payload.get("from_strike", payload.get("strike"))
    to_strike = payload.get("to_strike")
    if from_strike is None or to_strike is None:
        raise ValueError("roll_short requires from_strike and to_strike")
    contracts = int(contracts or 0)
    if mode == "live" and schwab_api.configured():
        # Atomic by default (ATOMIC_ROLLS_ENABLED); the legacy legged path is used
        # only when the flag is off OR the operator explicitly confirmed manual
        # legging after a rejection (R6/R7). Never a silent fallback.
        atomic = config.ATOMIC_ROLLS_ENABLED and not payload.get("confirm_leg_manually")
        if atomic:
            return _place_live_roll(payload, ticker, contracts, stock_price, price_source)
        return _place_legged_roll(payload, ticker, contracts, stock_price, price_source)
    return _commit_roll(payload, ticker, contracts, stock_price, mode, price_source)


def _place_legged_roll(payload, ticker, contracts, stock_price, price_source):
    """Legacy legged roll: TWO independent single-leg live orders (buy-to-close the
    old short, then sell-to-open the new one). This carries legging risk — the legs
    can fill apart — and is reached only when ATOMIC_ROLLS_ENABLED is off or the
    operator explicitly confirmed manual legging. Both legs share a roll_group_id so
    the roll ledger treats the pair identically to an atomic roll."""
    _assert_transmit_allowed("roll_short")
    from_strike = payload.get("from_strike", payload.get("strike"))
    to_strike = payload.get("to_strike")
    roll_group_id = _next_roll_id(log.load_state())
    reason = _roll_reason(payload)
    close_payload = {
        "action": "close_short", "ticker": ticker, "strike": from_strike, "contracts": contracts,
        "close_price_per_share": payload.get("close_price_per_share"),
        "option_symbol": payload.get("from_option_symbol"),
        "expiration": payload.get("from_expiration"),
        "extrinsic_sold": payload.get("extrinsic_sold"), "stock_price": stock_price,
        "roll_group_id": roll_group_id, "roll_leg": "close", "roll_reason": reason,
    }
    open_payload = {
        "action": "sell_short", "ticker": ticker, "strike": to_strike, "contracts": contracts,
        "premium_per_share": payload.get("premium_per_share"),
        "option_symbol": payload.get("to_option_symbol"),
        "expiration": payload.get("to_expiration"),
        "dte": payload.get("to_dte", payload.get("dte", 5)), "stock_price": stock_price,
        "roll_group_id": roll_group_id, "roll_leg": "open", "roll_reason": reason,
        "roll_strike_choice": payload.get("roll_strike_choice"),
    }
    # Buy-to-close first, then sell-to-open — the historical legged order.
    close_res = _place_live(close_payload, ticker, "close_short", contracts,
                            from_strike, stock_price, price_source)
    open_res = _place_live(open_payload, ticker, "sell_short", contracts,
                           to_strike, stock_price, price_source)
    return {
        "success": True, "status": "working", "mode": "live", "legged": True,
        "roll_group_id": roll_group_id,
        "orders": [close_res, open_res],
        "warning": ("Legged roll: two independent orders — the legs can fill apart "
                    "(legging risk). Monitor both fills."),
    }


# Coded statuses on the durable order-submission record (client_order_ref-keyed).
SUB_SUBMITTING = "SUBMITTING"   # record written, broker call not yet returned
SUB_WORKING = "WORKING"         # accepted, orderId captured, live at the broker
SUB_UNKNOWN = "UNKNOWN"         # no response / timeout / accepted-but-no-id
SUB_REJECTED = "REJECTED"       # Schwab explicitly rejected (reason verbatim)
SUB_FILLED = "FILLED"
SUB_CANCELED = "CANCELED"
SUB_NOT_PLACED = "NOT_PLACED"   # broker lists no matching order — it never went out
SUB_LEG_IMBALANCE = "LEG_IMBALANCE"


def _now_ms() -> float:
    return time.time() * 1000.0


def _roll_symbol(payload, ticker, prefix):
    sym = payload.get(f"{prefix}_option_symbol")
    if sym:
        return sym
    expiration = payload.get(f"{prefix}_expiration")
    strike = payload.get(f"{prefix}_strike")
    if not expiration:
        raise ValueError(
            f"live roll needs {prefix}_option_symbol or {prefix}_expiration to build the contract")
    return schwab_api.occ_option_symbol(ticker, expiration, strike, call=True)


def _submission_response(rec: dict, *, idempotent: bool = False) -> dict:
    """Map a durable submission record to the /api/execute response the frontend
    reads (status/order_id/mode). NEVER emits 'failed' — only working / unknown /
    rejected / filled / canceled, all truthful to the persisted broker outcome."""
    status = rec.get("status")
    ref = rec.get("client_order_ref")
    base = {"client_order_ref": ref, "mode": "live", "idempotent": idempotent,
            "option_symbols": [rec.get("close_option_symbol"), rec.get("open_option_symbol")]}
    if status in (SUB_WORKING, SUB_FILLED):
        return {**base, "success": True,
                "status": "filled" if status == SUB_FILLED else "working",
                "order_id": rec.get("order_id"), "net_limit": rec.get("net_limit")}
    if status == SUB_CANCELED:
        return {**base, "success": True, "status": "canceled", "order_id": rec.get("order_id")}
    if status == SUB_REJECTED:
        return {**base, "success": False, "status": "rejected",
                "reason": rec.get("broker_reason")}
    if status == SUB_NOT_PLACED:
        return {**base, "success": True, "status": "not_placed",
                "message": rec.get("detail") or "Schwab lists no matching order — "
                           "it was not placed. Safe to send again."}
    if status == SUB_LEG_IMBALANCE:
        return {**base, "success": False, "status": "leg_imbalance",
                "order_id": rec.get("order_id"), "frozen": True}
    # SUBMITTING or UNKNOWN — the broker outcome is not yet confirmed.
    return {**base, "success": True, "status": "unknown", "order_id": rec.get("order_id"),
            "message": "confirming with broker…", "detail": rec.get("detail"),
            "net_limit": rec.get("net_limit")}


def _place_live_roll(payload, ticker, contracts, stock_price, price_source):
    """Transmit the roll as a single two-leg NET order — idempotent, truthful, and
    orderId-first (fixes D1/D2/D3/D4 on the roll path).

    F3: keyed by an app-generated ``client_order_ref``. A repeat call with the same
    ref returns the existing record WITHOUT re-submitting — a refresh/retry storm
    places exactly one order.

    F1: both legs' quotes are re-read and validated (two-sided, nonzero, fresh)
    before any price math; the net limit is a tick-rounded Decimal whose direction
    (NET_CREDIT/NET_DEBIT) is computed in one place; a bad quote refuses construction
    with a leg-named reason rather than submitting a malformed price.

    F2/F4: a durable record is written BEFORE the broker call; on any response the
    orderId is persisted FIRST; no-response/timeout/accepted-but-no-id becomes
    UNKNOWN ("confirming with broker…"), never 'failed'; only an explicit Schwab
    rejection is shown as rejected (reason verbatim)."""
    _assert_transmit_allowed("roll_short")

    ref = payload.get("client_order_ref")
    if not ref:
        raise ValueError(
            "live roll requires a client_order_ref (idempotency key) — the frontend "
            "generates one when the order is staged; a submission without it could be "
            "silently duplicated by a retry")

    # F3 idempotency: any existing record for this ref means we already acted on it —
    # return its truthful state, never re-submit (this is the refresh-storm guard).
    existing = log.get_order_submission(ref)
    if existing is not None and existing.get("status") != SUB_NOT_PLACED:
        return _submission_response(existing, idempotent=True)

    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)
    close_symbol = _roll_symbol(payload, ticker, "from")
    open_symbol = _roll_symbol(payload, ticker, "to")

    # F1 — validate BOTH legs' live quotes before any price math. A missing / one-
    # sided / zero / stale quote refuses construction with a specific, leg-named
    # reason. Never submit a price derived from a bad quote.
    quotes = {}
    try:
        quotes = client.get_quotes([close_symbol, open_symbol]) or {}
    except Exception as e:  # noqa: BLE001 — treat a quote-fetch failure as "no quote"
        log.logger.warning("roll quote fetch failed for %s/%s: %s", close_symbol, open_symbol, e)
    close_quote = quotes.get(close_symbol)
    open_quote = quotes.get(open_symbol)
    reasons = order_pricing.validate_roll_quotes(
        close_quote, open_quote, close_symbol=close_symbol, new_symbol=open_symbol,
        now_ms=_now_ms(), max_age_s=config.QUOTE_MAX_AGE_FOR_ORDER_SECONDS)
    if reasons:
        raise ValueError("Refusing to construct the roll order — " + "; ".join(reasons))

    # F1 — tick-rounded Decimal net + direction, computed in one place from the
    # re-read mids. If the operator-staged mids imply a direction, assert it agrees
    # (a flip means the quotes moved under the ticket — refuse, don't submit).
    close_mid = order_pricing.quote_mid(close_quote)
    open_mid = order_pricing.quote_mid(open_quote)
    abs_net, order_type = order_pricing.net_credit_debit(close_mid, open_mid)
    staged_close = payload.get("close_price_per_share")
    staged_open = payload.get("premium_per_share")
    if staged_close is not None and staged_open is not None:
        _, staged_dir = order_pricing.net_credit_debit(staged_close, staged_open)
        order_pricing.assert_direction(order_type, staged_dir)
    signed_net = float(abs_net) if order_type == order_pricing.NET_CREDIT else -float(abs_net)
    # An unattended roll (call_autoroll) carries a credit floor: the live mids
    # must still pay at least that, else nothing is sent.
    if payload.get("min_net_credit") is not None and signed_net < float(payload["min_net_credit"]):
        raise ValueError(f"Refusing the roll — live net {signed_net:+.2f}/share is under the "
                         f"${float(payload['min_net_credit']):.2f} credit floor")
    order = schwab_api.build_roll_order(
        contracts, close_symbol, open_symbol, signed_net, order_type=order_type)

    # F2/F4 — durable pre-submission record BEFORE the broker call. If the call
    # faults after Schwab accepted the order, this record (and the orderId written
    # onto it first, below) survives on disk.
    log.save_order_submission(ref, {
        "client_order_ref": ref, "ticker": ticker, "action": "roll_short",
        "status": SUB_SUBMITTING, "order_id": None, "broker_reason": None,
        "account_hash": account_hash, "close_option_symbol": close_symbol,
        "open_option_symbol": open_symbol, "contracts": contracts,
        "net_limit": signed_net, "order_type": order_type,
        "request": order, "payload": payload, "placed_at": log.utcnow(), "unknown_attempts": 0,
        "stock_price": stock_price, "price_source": price_source,
    })

    result = client.submit_order(account_hash, order)
    outcome = result.get("outcome")

    if outcome == "accepted":
        order_id = result.get("order_id")
        if order_id:
            # ORDERID_PERSIST_FIRST — write the orderId onto the durable record
            # BEFORE building the pending record or any further parsing.
            log.update_order_submission(ref, status=SUB_WORKING, order_id=str(order_id))
            log.save_pending_order(order_id, {
                "kind": "roll_short", "payload": payload, "ticker": ticker,
                "action": "roll_short", "contracts": contracts, "stock_price": stock_price,
                "price_source": price_source, "account_hash": account_hash,
                "close_option_symbol": close_symbol, "open_option_symbol": open_symbol,
                "net_limit": signed_net, "client_order_ref": ref, "placed_at": log.utcnow(),
            })
            log.append_order_journal({
                "event": "placed", "order_id": str(order_id), "ticker": ticker,
                "action": "roll_short", "contracts": contracts, "net_limit": signed_net,
                "stock_price": stock_price, "price_source": price_source,
                "client_order_ref": ref,
                "close_option_symbol": close_symbol, "open_option_symbol": open_symbol,
            })
            return {"success": True, "status": "working", "order_id": str(order_id),
                    "mode": "live", "client_order_ref": ref,
                    "option_symbols": [close_symbol, open_symbol], "net_limit": signed_net}
        # 2xx but NO orderId — the order is accepted and LIVE, we just don't have its
        # id yet. UNKNOWN, never failed; the manual status check recovers the id by
        # recent-orders match (D4).
        rec = log.update_order_submission(
            ref, status=SUB_UNKNOWN,
            detail="broker accepted the order (2xx) but returned no order id; "
                   "confirming and recovering the id")
        _alert_order("ORDER_ACK_NO_ID", ticker,
                     f"{ticker} roll accepted by Schwab with no order id in the ack — "
                     "recovering by recent-orders match; do NOT resubmit.",
                     data={"client_order_ref": ref})
        return _submission_response(rec)

    if outcome == "rejected":
        rec = log.update_order_submission(
            ref, status=SUB_REJECTED, broker_reason=result.get("reason"))
        return _submission_response(rec)

    # UNKNOWN — no response / timeout / auth / 5xx. The order MAY be live. Never
    # "failed": UNKNOWN, and the operator confirms with the broker.
    rec = log.update_order_submission(ref, status=SUB_UNKNOWN, detail=result.get("detail"),
                                      submit_detail=result.get("detail"))
    _alert_order("ORDER_STATUS_UNKNOWN", ticker,
                 f"{ticker} roll submission got no confirmed response — status UNKNOWN. "
                 "The order may be working at Schwab; confirm before resubmitting.",
                 data={"client_order_ref": ref, "detail": result.get("detail")})
    return _submission_response(rec)


def _age_seconds(stamp, now: datetime | None = None):
    """Seconds since a ``%Y-%m-%dT%H:%M:%SZ`` stamp, or None if unparseable."""
    try:
        t = datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
    return ((now or datetime.now(timezone.utc)) - t).total_seconds()


_LIVE_ORDER_STATUSES = frozenset({
    "WORKING", "QUEUED", "ACCEPTED", "PENDING_ACTIVATION", "AWAITING_PARENT_ORDER",
    "AWAITING_CONDITION", "AWAITING_MANUAL_REVIEW", "AWAITING_STOP_CONDITION",
    "AWAITING_UR_OUT", "NEW", "PENDING_ACKNOWLEDGEMENT",
})


def _match_recent_order(orders: list, close_symbol: str, open_symbol: str,
                        since: str | None = None):
    """Find the orderId of a recently-entered order whose two legs match this roll's
    close/open symbols (D4 recovery when a 2xx ack carried no Location header). Pure:
    given the broker's recent-orders list, return the matching orderId or None. A
    miss is safe — the caller keeps the record UNKNOWN rather than guessing.

    ``since`` (the submission's ``placed_at``) drops orders entered before this
    attempt, so an earlier cancelled ticket for the same legs is never adopted as
    this one. Among the matches a still-live order wins, then the newest."""
    want = {(close_symbol or "").strip(), (open_symbol or "").strip()}
    floor = None
    if since:
        try:
            floor = datetime.strptime(str(since), "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc) - timedelta(seconds=60)
        except (ValueError, TypeError):
            floor = None
    found = []
    for o in orders or []:
        syms = set()
        for leg in o.get("orderLegCollection") or []:
            s = ((leg.get("instrument") or {}).get("symbol") or "").strip()
            if s:
                syms.add(s)
        if not (want and want.issubset(syms)):
            continue
        oid = o.get("orderId") or o.get("order_id")
        if oid is None:
            continue
        entered = None
        raw = o.get("enteredTime")
        if raw:
            try:
                entered = datetime.strptime(str(raw)[:19], "%Y-%m-%dT%H:%M:%S").replace(
                    tzinfo=timezone.utc)
            except ValueError:
                entered = None
        if floor is not None and entered is not None and entered < floor:
            continue
        live = str(o.get("status") or "").upper() in _LIVE_ORDER_STATUSES
        found.append((live, entered or datetime.min.replace(tzinfo=timezone.utc), str(oid)))
    if not found:
        return None
    found.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return found[0][2]


def submission_status(client_order_ref: str) -> dict:
    """MANUAL, bounded status check for a client_order_ref (F2). Resolves an order
    whose outcome isn't yet confirmed — NEVER auto-retries the submission itself.

      * Known orderId (WORKING/UNKNOWN) → re-poll it via order_status and sync the
        record to the broker truth (filled/canceled/rejected/working).
      * UNKNOWN with no orderId → recover the id by recent-orders match on the legs;
        found → adopt it and re-poll; not found → stay UNKNOWN, count the attempt
        (bounded by UNKNOWN_STATUS_MAX_ATTEMPTS), and say so plainly.
    """
    rec = log.get_order_submission(client_order_ref)
    if rec is None:
        return {"client_order_ref": client_order_ref, "status": "unknown",
                "detail": "no submission record for this ref"}
    status = rec.get("status")
    if status in (SUB_FILLED, SUB_CANCELED, SUB_REJECTED, SUB_LEG_IMBALANCE, SUB_NOT_PLACED):
        return _submission_response(rec)

    client = data_handler.broker_client()
    account_hash = rec.get("account_hash")
    order_id = rec.get("order_id")

    # Recover a missing orderId by recent-orders match on the legs.
    if not order_id and status == SUB_UNKNOWN:
        attempts = int(rec.get("unknown_attempts") or 0) + 1
        recovered = None
        lookup_error = None
        try:
            orders = client.list_orders(account_hash)
            recovered = _match_recent_order(
                orders, rec.get("close_option_symbol"), rec.get("open_option_symbol"),
                since=rec.get("placed_at"))
        except Exception as e:  # noqa: BLE001 — a failed lookup just leaves it UNKNOWN
            log.logger.warning("recent-orders recovery failed for %s: %s", client_order_ref, e)
            lookup_error = str(e)[:300]
        if recovered:
            order_id = recovered
            rec = log.update_order_submission(
                client_order_ref, order_id=order_id, status=SUB_WORKING,
                detail="orderId recovered by recent-orders match")
            # Register a pending record so the normal poll/settle lifecycle owns it.
            if not log.get_pending_order(order_id):
                log.save_pending_order(order_id, {
                    "kind": "roll_short", "payload": rec.get("payload") or {},
                    "ticker": rec.get("ticker"), "action": "roll_short",
                    "contracts": rec.get("contracts"), "account_hash": account_hash,
                    "close_option_symbol": rec.get("close_option_symbol"),
                    "open_option_symbol": rec.get("open_option_symbol"),
                    "net_limit": rec.get("net_limit"), "client_order_ref": client_order_ref,
                    "stock_price": rec.get("stock_price"),
                    "price_source": rec.get("price_source"),
                    "placed_at": rec.get("placed_at"), "recovered": True})
            log.append_order_journal({
                "event": "placed", "order_id": str(order_id), "ticker": rec.get("ticker"),
                "action": "roll_short", "contracts": rec.get("contracts"),
                "stock_price": rec.get("stock_price"), "price_source": rec.get("price_source"),
                "client_order_ref": client_order_ref, "recovered": True})
        else:
            capped = attempts >= int(config.UNKNOWN_STATUS_MAX_ATTEMPTS)
            sent = rec.get("submit_detail")
            age = _age_seconds(rec.get("placed_at"))
            if (lookup_error is None and age is not None
                    and age >= config.NOT_PLACED_AFTER_SECONDS):
                # A successful lookup, well after the send, lists no such order: it
                # never reached Schwab. Resolve it so the operator isn't left
                # chasing an order that doesn't exist, and a re-send starts clean.
                rec = log.update_order_submission(
                    client_order_ref, status=SUB_NOT_PLACED, unknown_attempts=attempts,
                    detail="Schwab lists no matching order "
                           f"{int(age)}s after it was sent — it was NOT placed"
                           + (f" (the send itself returned: {sent})" if sent else "")
                           + ". Safe to send again.")
                log.logger.info("submission %s resolved NOT_PLACED after %ds", client_order_ref, age)
                return _submission_response(rec)
            rec = log.update_order_submission(
                client_order_ref, unknown_attempts=attempts, lookup_ok=lookup_error is None,
                detail=("still UNKNOWN — "
                        + (f"the recent-orders lookup failed: {lookup_error}"
                           if lookup_error else
                           "Schwab lists no matching order in the last 24h, so it most "
                           "likely was NOT placed")
                        + (f"; the send itself returned: {sent}" if sent else "")
                        + (f"; reached max {config.UNKNOWN_STATUS_MAX_ATTEMPTS} check "
                           "attempts, resolve manually at the broker" if capped else "")))
            return {**_submission_response(rec), "attempts": attempts,
                    "max_attempts": int(config.UNKNOWN_STATUS_MAX_ATTEMPTS),
                    "retry_after_seconds": int(config.UNKNOWN_STATUS_RETRY_SECONDS)}

    if not order_id:
        return _submission_response(rec)

    # Known orderId — poll the broker and sync the durable record to the truth.
    poll = order_status(order_id)
    st = poll.get("status")
    coded = {"filled": SUB_FILLED, "canceled": SUB_CANCELED, "rejected": SUB_REJECTED,
             "leg_imbalance": SUB_LEG_IMBALANCE, "working": SUB_WORKING,
             "partially_filled": SUB_WORKING}.get(st, SUB_UNKNOWN)
    fields = {"status": coded}
    if st == "rejected":
        fields["broker_reason"] = poll.get("reason") or poll.get("raw_status")
    rec = log.update_order_submission(client_order_ref, **fields) or rec
    return {**_submission_response(rec), "poll": poll}


def _real_execution_legs(order: dict, *, need_qty: bool = True):
    """The execution legs in a Schwab order's activity that are actual FILLS.

    CONFIRMED LIVE (SPCX order 1008063520870): Schwab CANCELED a two-leg roll yet
    its activity still listed execution legs with a quantity and a $0.00 price.
    Counting those as fills booked a roll that never happened — the old call was
    then assigned. So a leg counts only when:

      * its activity is an execution (``activityType`` EXECUTION / ``executionType``
        FILL whenever Schwab says which — a cancel/replace ORDER_ACTION is not);
      * it has a positive quantity (``need_qty`` — a price read tolerates a leg
        that reports only its price); and
      * its price, when reported, is positive — no option trades at $0.00.

    Yields (activity, leg) pairs."""
    for act in (order or {}).get("orderActivityCollection") or []:
        a_type = str(act.get("activityType") or "EXECUTION").upper()
        e_type = str(act.get("executionType") or "FILL").upper()
        if a_type != "EXECUTION" or e_type != "FILL":
            continue
        for leg in act.get("executionLegs") or []:
            try:
                if need_qty and float(leg.get("quantity") or 0) <= 0:
                    continue
                if leg.get("price") is not None and float(leg["price"]) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            yield act, leg


def _roll_leg_fills(order: dict, close_symbol: str, open_symbol: str):
    """(close_fill, open_fill) per-share prices from a filled two-leg order's
    activity, matched by legId -> orderLegCollection symbol. None when absent."""
    leg_symbol = {}
    for i, leg in enumerate(order.get("orderLegCollection") or [], start=1):
        sym = ((leg.get("instrument") or {}).get("symbol") or "").strip()
        leg_symbol[leg.get("legId") or i] = sym
    close_px = open_px = None
    try:
        for _act, leg in _real_execution_legs(order, need_qty=False):
            price = leg.get("price")
            if price is None:
                continue
            sym = leg_symbol.get(leg.get("legId"))
            if sym == close_symbol.strip():
                close_px = float(price)
            elif sym == open_symbol.strip():
                open_px = float(price)
    except (TypeError, ValueError):
        pass
    return close_px, open_px


def _roll_leg_filled_qty(order: dict, close_symbol: str, open_symbol: str):
    """(close_filled, open_filled) cumulative filled CONTRACT counts per leg from
    a Schwab order's activity, matched by legId -> orderLegCollection symbol.

    A spread fills as whole units, so a healthy fill has equal counts on both
    legs; unequal counts are a leg imbalance (R3) that must freeze the position,
    never book a one-legged fill. Returns (0, 0) when no fills are reported yet.
    NOTE: Schwab's exact partial-fill quantity fields are a LIVE-VERIFY item."""
    leg_symbol = {}
    for i, leg in enumerate(order.get("orderLegCollection") or [], start=1):
        sym = ((leg.get("instrument") or {}).get("symbol") or "").strip()
        leg_symbol[leg.get("legId") or i] = sym
    close_qty = open_qty = 0.0
    try:
        for _act, leg in _real_execution_legs(order):
            sym = leg_symbol.get(leg.get("legId"))
            if sym == close_symbol.strip():
                close_qty += float(leg["quantity"])
            elif sym == open_symbol.strip():
                open_qty += float(leg["quantity"])
    except (TypeError, ValueError):
        pass
    # The order-level filled count, when Schwab reports it, is the ceiling: a
    # spread that says 0 filled has no filled legs, whatever the activity lists.
    if order.get("filledQuantity") is not None:
        cap = _num(order.get("filledQuantity"))
        close_qty, open_qty = min(close_qty, cap), min(open_qty, cap)
    return int(round(close_qty)), int(round(open_qty))


def _allocate_roll_fills(order: dict, rec: dict):
    """Resolve the per-leg fill prices for a filled roll and how they were
    derived (R2). Priority:

      1. Schwab reports both per-leg fill prices  -> use them ("broker_per_leg").
      2. Per-leg prices absent but a net is known -> split the net across the two
         legs proportional to the reference mids captured at ticket time
         ("proportional_to_mid").
      3. Neither available -> keep the staged mid estimates ("staged_estimate").

    Returns (close_price_per_share, open_price_per_share, method)."""
    close_sym = rec.get("close_option_symbol", "") or ""
    open_sym = rec.get("open_option_symbol", "") or ""
    close_px, open_px = _roll_leg_fills(order, close_sym, open_sym)
    if close_px is not None and open_px is not None:
        return close_px, open_px, "broker_per_leg"

    payload = rec.get("payload") or {}
    ref_close = float(payload.get("close_price_per_share") or 0)
    ref_open = float(payload.get("premium_per_share") or 0)
    ref_net = round(ref_open - ref_close, 4)
    # Best available realized net: the placement limit (a filled DAY limit order
    # trades at or better than its limit; without per-leg data the limit is the
    # honest anchor). LIVE-VERIFY: confirm Schwab exposes no net-fill field.
    net_fill = rec.get("net_limit")
    net_fill = float(net_fill) if net_fill is not None else ref_net
    if abs(ref_net) > 1e-9:
        # Scale both legs by the same factor so open-close == net_fill while
        # preserving each leg's share of the spread (proportional to its mid).
        k = net_fill / ref_net
        return round(ref_close * k, 4), round(ref_open * k, 4), "proportional_to_mid"
    return (close_px if close_px is not None else ref_close,
            open_px if open_px is not None else ref_open, "staged_estimate")


def _leg_imbalance_exposure(close_qty: int, open_qty: int) -> tuple[str, str]:
    """Name the leg-imbalance exposure DIRECTION (spec §6): which leg is unpaired
    and whether the result is covered (safe) or potentially uncovered (urgent).

    Roll legs: close = buy-to-close the OLD short, open = sell-to-open the NEW
    short. Returns (direction, exposure_sentence).
      * open > close  -> an EXTRA short call is live without its buyback: the
        dangerous direction — potentially NAKED/uncovered if it exceeds LEAP
        coverage. This is the one genuinely urgent case.
      * close > open  -> the old short was bought back but the replacement wasn't
        (fully) sold: FEWER short calls than intended — under-written, no naked
        exposure, but the intended premium wasn't captured.
    """
    if open_qty > close_qty:
        n = open_qty - close_qty
        return ("orphaned_new_short",
                f"UNCOVERED-RISK: {n} new short call(s) sold without the matching "
                "buy-to-close — an EXTRA short leg is live. Verify it is covered by the "
                "LEAP; if not, the position is NAKED short. Act at the broker now.")
    if close_qty > open_qty:
        n = close_qty - open_qty
        return ("orphaned_buyback",
                f"UNDER-WRITTEN (safe direction): {n} short call(s) bought back without "
                "the replacement sold — fewer short calls than intended, no naked "
                "exposure; the intended roll premium was not captured.")
    return ("balanced", "legs balanced — no directional exposure detected.")


def _freeze_for_leg_imbalance(ticker: str, order_id: str, close_qty: int, open_qty: int) -> dict:
    """A spread reported a leg-imbalanced fill (one leg filled, the other did not).
    Per ROLL_LEG_IMBALANCE_ACTION this NEVER auto-corrects: freeze the position
    for review and surface it as an alert. NO execution is written — the operator
    reconciles the true broker state and resolves the freeze. (R3.)"""
    direction, exposure = _leg_imbalance_exposure(close_qty, open_qty)
    summary = (f"roll order {order_id}: leg-imbalanced fill — buy-to-close filled "
               f"{close_qty}, sell-to-open filled {open_qty}. {exposure} "
               f"Position frozen; reconcile against the broker before trading it.")
    state = log.load_state()
    position = log.find_position(state, ticker)
    if position is not None:
        position["needs_review"] = True
        review = dict(position.get("review") or {})
        review["since"] = log.utcnow()
        review["summary"] = summary
        classes = set(review.get("classifications") or [])
        classes.add("ROLL_LEG_IMBALANCE")
        review["classifications"] = sorted(classes)
        review["leg_imbalance"] = {
            "order_id": str(order_id), "close_filled": close_qty,
            "open_filled": open_qty, "direction": direction, "exposure": exposure,
            "at": log.utcnow(),
        }
        position["review"] = review
        log.save_state(state)
    log.logger.error("LEG IMBALANCE on roll %s (%s): close=%s open=%s [%s] — froze position, "
                     "no execution written", order_id, ticker, close_qty, open_qty, direction)
    return {"order_id": str(order_id), "status": "leg_imbalance", "frozen": True,
            "ticker": ticker, "close_filled": close_qty, "open_filled": open_qty,
            "direction": direction, "exposure": exposure, "summary": summary}


def _roll_reference_net_mid(payload, close_ps, open_ps) -> float | None:
    """The reference NET mid for the roll = mid(new short) − mid(old short),
    captured at ticket time (R1/R5). Prefer an explicitly-carried value (the
    live placement limit); else derive from the per-leg mids."""
    ref = payload.get("reference_net_mid")
    if ref is not None:
        try:
            return round(float(ref), 4)
        except (TypeError, ValueError):
            pass
    if open_ps is None and close_ps is None:
        return None
    return round(float(open_ps or 0) - float(close_ps or 0), 4)


def _commit_roll(payload, ticker, contracts, stock_price, mode, price_source,
                 *, roll_group_id=None, alloc_method="mid"):
    from_strike = payload.get("from_strike", payload.get("strike"))
    to_strike = payload.get("to_strike")
    contracts = int(contracts or 0)

    close_payload = {
        "ticker": ticker, "strike": from_strike, "contracts": contracts,
        "close_price_per_share": payload.get("close_price_per_share"),
        "close_total": payload.get("close_total"),
        "stock_price": stock_price,
        "extrinsic_sold": payload.get("extrinsic_sold"),
    }
    close_exec, close_apply = _close_short(close_payload, ticker, from_strike, contracts, stock_price)

    sell_payload = {
        "ticker": ticker, "strike": to_strike, "contracts": contracts,
        "premium_per_share": payload.get("premium_per_share"),
        "premium_total": payload.get("premium_total"),
        "stock_price": stock_price,
        "expiration": payload.get("to_expiration"),
        "dte": payload.get("to_dte", payload.get("dte", 5)),
        "roll_strike_choice": payload.get("roll_strike_choice"),
    }
    sell_exec, sell_apply = _sell_short(sell_payload, ticker, to_strike, contracts, stock_price)

    # Link the pair for the roll ledger (derived in recompute_derived). The
    # spec's roll_group_id and the ledger's roll_id are the SAME value — one
    # logical roll — so partial fills of one order all share it. A live/legged
    # commit passes it in; a fresh paper roll mints the next one.
    roll_id = roll_group_id or _next_roll_id(log.load_state())
    reason = _roll_reason(payload)
    # Net reference mid + realized net for the slippage feedback (R5). The realized
    # net is computed from the prices actually booked onto each leg.
    ref_net_mid = _roll_reference_net_mid(
        payload, payload.get("close_price_per_share"), payload.get("premium_per_share"))
    net_fill = round(float(close_exec["close_price_per_share"]) * -1
                     + float(sell_exec["premium_per_share"]), 4)
    for leg_exec, leg in ((close_exec, "close"), (sell_exec, "open")):
        leg_exec["mode"] = mode
        leg_exec["price_source"] = price_source
        leg_exec["roll_leg"] = leg
        leg_exec["roll_id"] = roll_id
        # roll_group_id is the spec's name for the roll linkage; stamped equal to
        # roll_id so the API/UI and the ledger agree and never drift.
        leg_exec["roll_group_id"] = roll_id
        leg_exec["roll_reason"] = reason
        # How the net fill was split across the legs (R2): "mid" (paper, booked at
        # the quoted mids), "broker_per_leg" (Schwab's reported per-leg fills), or
        # "proportional_to_mid" (net split by reference mids when per-leg absent).
        leg_exec["roll_alloc_method"] = alloc_method
        leg_exec["roll_reference_net_mid"] = ref_net_mid
        leg_exec["roll_net_fill"] = net_fill
        for k in _SPOT_PROVENANCE_KEYS:
            if payload.get(k) is not None:
                leg_exec[k] = payload[k]

    _stamp_source_rec(close_exec, payload)
    _stamp_source_rec(sell_exec, payload)
    _stamp_manual_reason(close_exec, payload)
    _stamp_manual_reason(sell_exec, payload)
    stored_close = log.append_execution(close_exec)
    stored_sell = log.append_execution(sell_exec)

    # Apply both position mutations onto the freshly written state, once.
    state = log.load_state()
    position = _ensure_position(state, ticker)
    close_apply(position)
    sell_apply(position)
    log.recompute_derived(state)
    log.save_state(state)

    close_total = float(stored_close.get("close_total") or 0)
    new_total = float(stored_sell.get("premium_total") or 0)
    return {
        "success": True,
        "status": "filled",
        "execution_id": stored_sell["id"],
        "close_execution_id": stored_close["id"],
        "timestamp": stored_sell["date"],
        "mode": mode,
        "captured_price": stock_price,
        "net_credit": round(new_total - close_total, 2),
        "roll_group_id": roll_id,
        "alloc_method": alloc_method,
        "executions": [stored_close, stored_sell],
    }


# ---------------------------------------------------------------------------
# Atomic open (buy LEAP + sell weekly short on one ticket — a diagonal entry)
# ---------------------------------------------------------------------------
def _next_open_id(state) -> str:
    n = len({e.get("open_id") for e in state.get("executions", []) if e.get("open_id")})
    return f"open_{n + 1:03d}"


def _open_position_atomic(payload, ticker, contracts, stock_price, mode, price_source):
    """Open a position on ONE ticket: buy-to-open the deep-ITM LEAP +
    sell-to-open this week's short (a diagonal), a single net debit, pending ->
    poll -> commit/auto-cancel. The long and its cover go on together — no
    legging risk, and the juice starts the day the position is opened. Paper mode
    books both legs immediately.

    Works for a fresh entry AND as a one-ticket add-on to a ticker that already
    holds a LEAP: the buy leg reuses _buy_leap's apply, which scales in when the
    strike/expiration matches an existing leg ("merge") or stacks a new tranche
    beside it ("add"). The short is sold against the enlarged long the same way."""
    leap_strike = payload.get("strike")
    short_strike = payload.get("short_strike")
    if leap_strike is None or short_strike is None:
        raise ValueError("open_position_atomic requires the LEAP strike and short_strike")
    if mode == "live" and schwab_api.configured():
        return _place_live_open(payload, ticker, contracts, stock_price, price_source)
    return _commit_open(payload, ticker, contracts, stock_price, mode, price_source)


def _commit_open(payload, ticker, contracts, stock_price, mode, price_source):
    """Book both entry legs: buy_leap (buy-to-open) + sell_short (sell-to-open),
    linked by a shared open_id. Shared by the paper path and the live fill-
    confirmation path."""
    leap_strike = payload.get("strike")
    short_strike = payload.get("short_strike")
    leap_exec, leap_apply = _buy_leap(payload, ticker, leap_strike, contracts, stock_price)

    short_payload = {
        "ticker": ticker, "strike": short_strike, "contracts": contracts,
        "premium_per_share": payload.get("short_premium_per_share"),
        "premium_total": payload.get("short_premium_total"),
        "stock_price": stock_price,
        "expiration": payload.get("short_expiration"),
        "dte": payload.get("short_dte", 5),
    }
    short_exec, short_apply = _sell_short(short_payload, ticker, short_strike, contracts, stock_price)

    open_id = _next_open_id(log.load_state())
    for e, leg in ((leap_exec, "leap"), (short_exec, "short")):
        e["mode"] = mode
        e["price_source"] = price_source
        e["open_id"] = open_id
        e["open_leg"] = leg

    # Establish the long, then sell the cover. Apply both mutations once on fresh
    # state (leap sets up the position; short appends its call).
    _stamp_source_rec(leap_exec, payload)
    _stamp_source_rec(short_exec, payload)
    _stamp_manual_reason(leap_exec, payload)
    _stamp_manual_reason(short_exec, payload)
    stored_leap = log.append_execution(leap_exec)
    stored_short = log.append_execution(short_exec)

    state = log.load_state()
    position = _ensure_position(state, ticker)
    leap_apply(position)
    short_apply(position)
    log.recompute_derived(state)
    log.save_state(state)

    debit = float(stored_leap.get("execution_total") or 0)
    credit = float(stored_short.get("premium_total") or 0)
    return {
        "success": True,
        "status": "filled",
        "open_id": open_id,
        "execution_id": stored_leap["id"],
        "short_execution_id": stored_short["id"],
        "timestamp": stored_leap["date"],
        "mode": mode,
        "captured_price": stock_price,
        "net_debit": round(debit - credit, 2),
        "executions": [stored_leap, stored_short],
    }


def _place_live_open(payload, ticker, contracts, stock_price, price_source):
    """Transmit the entry as ONE two-leg NET_DEBIT diagonal: buy-to-open the LEAP
    + sell-to-open the weekly short on one ticket, so it can't leg out. Committed
    on fill via the same pending -> poll lifecycle as the atomic exit."""
    _assert_transmit_allowed("open_position_atomic")
    _guard_resubmit(ticker, "open_position_atomic")
    leap_strike = payload.get("strike")
    short_strike = payload.get("short_strike")
    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)

    leap_symbol = payload.get("option_symbol") or (
        schwab_api.occ_option_symbol(ticker, payload.get("expiration"), leap_strike, call=True)
        if payload.get("expiration") else None)
    short_symbol = payload.get("short_option_symbol") or (
        schwab_api.occ_option_symbol(ticker, payload.get("short_expiration"), short_strike, call=True)
        if payload.get("short_expiration") else None)
    if not leap_symbol or not short_symbol:
        raise ValueError("live open needs option_symbol/expiration for both the LEAP and the short")

    leap_ps = float(payload.get("execution_price") or 0) / 100.0  # per-contract -> per-share
    short_ps = float(payload.get("short_premium_per_share") or 0)
    # Entry is a net DEBIT (the LEAP costs more than the short credit): the short
    # credit minus the LEAP debit is negative, which build_net_order reads as a
    # NET_DEBIT at that magnitude.
    net_ps = round(short_ps - leap_ps, 2)
    legs = [("BUY_TO_OPEN", leap_symbol, contracts), ("SELL_TO_OPEN", short_symbol, contracts)]
    # Entry routes strategy type / duration through its provenance-tagged config
    # (LIVE_VERIFY: DIAGONAL vs CUSTOM), so entry and roll can't silently disagree.
    order = schwab_api.build_net_order(
        legs, net_ps,
        complex_strategy_type=config.ENTRY_COMPLEX_STRATEGY_TYPE,
        duration=config.ENTRY_ORDER_DURATION)
    placed = client.place_order(account_hash, order)
    order_id = placed.get("orderId")
    if not order_id:
        raise schwab_api.SchwabError("Schwab accepted the open but returned no order id")
    log.save_pending_order(order_id, {
        "kind": "open", "payload": payload, "ticker": ticker, "action": "open_position_atomic",
        "contracts": contracts, "stock_price": stock_price, "price_source": price_source,
        "account_hash": account_hash, "leap_symbol": leap_symbol, "short_symbol": short_symbol,
        "net_limit": net_ps, "placed_at": log.utcnow(),
    })
    _record_placement(ticker, "open_position_atomic", order_id, net_limit=net_ps,
                      stock_price=stock_price, price_source=price_source)
    return {"success": True, "status": "working", "order_id": str(order_id), "mode": "live",
            "option_symbols": [leap_symbol, short_symbol], "net_limit": net_ps}


def _commit_open_from_pending(rec: dict, order: dict) -> dict:
    """Commit a filled atomic open, overlaying the real per-leg fills onto the
    LEAP's execution_price and the short's premium before booking both legs."""
    payload = dict(rec.get("payload") or {})
    fills = _leg_fills(order, [rec.get("leap_symbol", ""), rec.get("short_symbol", "")])
    leap_fill = fills.get((rec.get("leap_symbol") or "").strip())
    short_fill = fills.get((rec.get("short_symbol") or "").strip())
    if leap_fill is not None:
        payload["execution_price"] = leap_fill * 100  # per-contract dollars
    if short_fill is not None:
        payload["short_premium_per_share"] = short_fill
    return _commit_open(payload, rec["ticker"], int(rec["contracts"]),
                        rec.get("stock_price"), "live", rec.get("price_source", "schwab"))


# ---------------------------------------------------------------------------
# Atomic exit (close LEAP + short on one ticket) and atomic LEAP roll
# ---------------------------------------------------------------------------
def _next_exit_id(state) -> str:
    n = len({e.get("exit_id") for e in state.get("executions", []) if e.get("exit_id")})
    return f"exit_{n + 1:03d}"


def _next_leap_roll_id(state) -> str:
    n = len({e.get("leap_roll_id") for e in state.get("executions", []) if e.get("leap_roll_id")})
    return f"leaproll_{n + 1:03d}"


def _leg_fills(order: dict, symbols: list[str]) -> dict:
    """symbol -> average per-share fill price from a filled multi-leg order,
    matched by legId -> orderLegCollection symbol. Missing legs are absent."""
    leg_symbol = {}
    for i, leg in enumerate(order.get("orderLegCollection") or [], start=1):
        sym = ((leg.get("instrument") or {}).get("symbol") or "").strip()
        leg_symbol[leg.get("legId") or i] = sym
    wanted = {s.strip() for s in symbols if s}
    fills: dict[str, float] = {}
    try:
        for act in order.get("orderActivityCollection", []) or []:
            for leg in act.get("executionLegs", []) or []:
                price = leg.get("price")
                if price is None:
                    continue
                sym = leg_symbol.get(leg.get("legId"))
                if sym in wanted:
                    fills[sym] = float(price)
    except (TypeError, ValueError):
        pass
    return fills


def _leap_close_per_contract(leap: dict, payload: dict) -> float:
    """Per-contract sell-to-close price for the LEAP: supplied leap_close_price,
    else the stored per-position mark (current_bid) split back per contract."""
    supplied = payload.get("leap_close_price")
    if supplied is not None:
        return float(supplied)
    contracts = int(leap.get("contracts") or 0)
    cur = leap.get("current_bid")
    return float(cur) / contracts if (cur is not None and contracts) else 0.0


def _build_exit_legs(position, payload, stock_price):
    """(leap_close_exec, leap_apply, [(short_exec, short_apply)...], net_per_share,
    symbols) for an atomic exit. Prices come from supplied values / stored marks;
    the live path overlays real per-leg fills before committing."""
    leap = position.get("leap") or {}
    n_leap = int(leap.get("contracts") or 0)
    leap_strike = leap.get("strike")
    leap_pc = _leap_close_per_contract(leap, payload)
    leap_payload = {
        "ticker": position["ticker"], "strike": leap_strike, "contracts": n_leap,
        "close_price": leap_pc, "stock_price": stock_price,
        "cost_basis": payload.get("cost_basis", leap.get("cost_basis")),
        "exit_reason": payload.get("exit_reason"),
        "exit_note": payload.get("exit_note"),
    }
    leap_exec, leap_apply = _close_leap(leap_payload, position["ticker"], leap_strike, n_leap, stock_price)

    shorts = []
    short_buyback_total = 0.0
    for sc in position.get("short_calls") or []:
        n_sc = int(sc.get("contracts") or 0)
        buyback_ps = sc.get("current_bid")
        sp = {
            "ticker": position["ticker"], "strike": sc.get("strike"), "contracts": n_sc,
            "close_price_per_share": buyback_ps, "stock_price": stock_price,
            "extrinsic_sold": sc.get("entry_extrinsic_per_share"),
        }
        e, ap = _close_short(sp, position["ticker"], sc.get("strike"), n_sc, stock_price)
        shorts.append((e, ap))
        short_buyback_total += float(e.get("close_total") or 0)

    leap_close_total = float(leap_exec.get("close_total") or 0)
    # Net = LEAP sale proceeds (credit) minus short buyback (debit), per LEAP share.
    net_total = leap_close_total - short_buyback_total
    net_ps = round(net_total / (n_leap * 100), 2) if n_leap else 0.0
    return leap_exec, leap_apply, shorts, net_ps


def _commit_exit(payload, ticker, stock_price, mode, price_source):
    state = log.load_state()
    position = log.find_position(state, ticker)
    if not position or not (position.get("leap") or {}):
        raise ValueError(f"{ticker} has no open LEAP to close")
    leap_exec, leap_apply, shorts, _net = _build_exit_legs(position, payload, stock_price)

    exit_id = _next_exit_id(state)
    for e in [leap_exec] + [se for se, _ in shorts]:
        e["mode"] = mode
        e["price_source"] = price_source
        e["exit_id"] = exit_id
    leap_exec["exit_leg"] = "leap"
    for se, _ in shorts:
        se["exit_leg"] = "short"

    # Append shorts (buy-to-close) then the LEAP (sell-to-close); on the immutable
    # log order is cosmetic, but this mirrors "cover the short, then release the
    # long". Apply all mutations on the freshly written state, once.
    for se, _ in shorts:
        _stamp_source_rec(se, payload)
        _stamp_manual_reason(se, payload)
    _stamp_source_rec(leap_exec, payload)
    _stamp_manual_reason(leap_exec, payload)
    stored = [log.append_execution(se) for se, _ in shorts]
    stored_leap = log.append_execution(leap_exec)

    state = log.load_state()
    position = _ensure_position(state, ticker)
    for _, ap in shorts:
        ap(position)
    leap_apply(position)
    log.recompute_derived(state)
    log.save_state(state)

    return {
        "success": True,
        "status": "filled",
        "exit_id": exit_id,
        "execution_id": stored_leap["id"],
        "short_execution_ids": [s["id"] for s in stored],
        "timestamp": stored_leap["date"],
        "mode": mode,
        "captured_price": stock_price,
        "realized_pnl": stored_leap.get("realized_pnl"),
        "executions": stored + [stored_leap],
    }


def _place_live_exit(payload, ticker, stock_price, price_source):
    """Transmit the exit as ONE multi-leg NET order (sell-to-close the LEAP +
    buy-to-close every open short) and park it pending; commit on fill."""
    _assert_transmit_allowed("close_position_atomic")
    state = log.load_state()
    position = log.find_position(state, ticker)
    if not position or not (position.get("leap") or {}):
        raise ValueError(f"{ticker} has no open LEAP to close")
    leap = position["leap"]
    _le, _la, _shorts, net_ps = _build_exit_legs(position, payload, stock_price)

    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)

    def _sym(prefix, strike, default_exp_key):
        sym = payload.get(f"{prefix}_option_symbol")
        if sym:
            return sym
        expiration = payload.get(default_exp_key)
        if not expiration:
            raise ValueError(f"live exit needs {prefix}_option_symbol or {default_exp_key}")
        return schwab_api.occ_option_symbol(ticker, expiration, strike, call=True)

    leap_symbol = _sym("leap", leap.get("strike"), "leap_expiration")
    legs = [("SELL_TO_CLOSE", leap_symbol, int(leap.get("contracts") or 0))]
    short_symbols = []
    overrides = payload.get("short_option_symbols") or {}
    for sc in position.get("short_calls") or []:
        s = overrides.get(str(sc.get("strike")))
        if not s and sc.get("expiration"):
            s = schwab_api.occ_option_symbol(ticker, sc.get("expiration"), sc.get("strike"), call=True)
        if not s:
            raise ValueError(f"live exit needs an option symbol/expiration for short {sc.get('strike')}")
        legs.append(("BUY_TO_CLOSE", s, int(sc.get("contracts") or 0)))
        short_symbols.append(s)

    order = schwab_api.build_net_order(legs, net_ps)
    placed = client.place_order(account_hash, order)
    order_id = placed.get("orderId")
    if not order_id:
        raise schwab_api.SchwabError("Schwab accepted the exit but returned no order id")
    log.save_pending_order(order_id, {
        "kind": "exit", "payload": payload, "ticker": ticker, "action": "close_position_atomic",
        "stock_price": stock_price, "price_source": price_source, "account_hash": account_hash,
        "leap_symbol": leap_symbol, "short_symbols": short_symbols,
        "net_limit": net_ps, "placed_at": log.utcnow(),
    })
    return {"success": True, "status": "working", "order_id": str(order_id), "mode": "live",
            "option_symbols": [leap_symbol] + short_symbols, "net_limit": net_ps}


def _commit_exit_from_pending(rec: dict, order: dict) -> dict:
    """Commit a filled atomic exit, overlaying real per-leg fills onto the
    payload marks (leap_close_price + per-short buyback)."""
    payload = dict(rec.get("payload") or {})
    fills = _leg_fills(order, [rec.get("leap_symbol", "")] + list(rec.get("short_symbols") or []))
    leap_fill = fills.get((rec.get("leap_symbol") or "").strip())
    if leap_fill is not None:
        payload["leap_close_price"] = leap_fill * 100  # per-contract dollars
    # Overlay each short's real buyback fill onto its stored mark so _commit_exit
    # books the short at the actual fill. short_symbols align with short_calls.
    state = log.load_state()
    position = log.find_position(state, rec["ticker"])
    if position:
        for sc, sym in zip(position.get("short_calls") or [], rec.get("short_symbols") or []):
            f = fills.get(sym.strip())
            if f is not None:
                sc["current_bid"] = f
        log.save_state(state)
    return _close_position_atomic(payload, rec["ticker"], rec.get("stock_price"),
                                  "live", rec.get("price_source", "schwab"), _committed=True)


def _close_position_atomic(payload, ticker, stock_price, mode, price_source, _committed=False):
    """Exit a full position on ONE ticket: sell-to-close the LEAP + buy-to-close
    the open short(s), single net price, pending -> poll -> commit/auto-cancel —
    reusing the same two-leg machinery as an atomic short roll. This is the
    default action for a kill-switch / circuit-breaker exit: legging out is most
    expensive exactly when those fire. Paper mode books both legs immediately."""
    state = log.load_state()
    position = log.find_position(state, ticker)
    if not position or not (position.get("leap") or {}):
        raise ValueError(f"{ticker} has no open LEAP to close")
    if mode == "live" and schwab_api.configured() and not _committed:
        return _place_live_exit(payload, ticker, stock_price, price_source)
    return _commit_exit(payload, ticker, stock_price, mode, price_source)


def _roll_leap(payload, ticker, stock_price, mode, price_source):
    """Roll the LONG leg: sell-to-close the old LEAP + buy-to-open a fresh one,
    recorded as close_leap + buy_leap executions linked by a shared leap_roll_id
    so the derived layer carries the position's payback continuity across the
    roll (juice carries, the new extrinsic is ADDED to the target) rather than
    treating it as an exit + re-entry. Reserve is checked like an entry: a roll
    debit that breaches the 2xATR reserve needs an override_reason.

    Paper mode books both legs immediately at supplied/estimated prices. Live
    mode transmits ONE two-leg NET order (no legging risk)."""
    import leap_policy

    state = log.load_state()
    position = log.find_position(state, ticker)
    if not position or not (position.get("leap") or {}):
        raise ValueError(f"{ticker} has no open LEAP to roll")

    # Reserve check (blocking unless overridden), mirroring the entry gate.
    est = leap_policy.roll_cost_estimate(ticker, position=position, state=state)
    if est.get("reserve_ok") is False and not (payload.get("override_reason") or "").strip():
        raise ValueError(
            f"LEAP roll would breach the 2xATR cash reserve "
            f"(debit ${est.get('net_debit')}, free after ${est.get('free_cash_after')} "
            f"< reserve ${est.get('reserve_required')}). Pass override_reason to roll anyway.")

    if mode == "live" and schwab_api.configured():
        return _place_live_leap_roll(payload, ticker, position, stock_price, price_source, est)
    return _commit_leap_roll(payload, ticker, position, stock_price, mode, price_source, est)


def _commit_leap_roll(payload, ticker, position, stock_price, mode, price_source, est):
    state = log.load_state()
    position = log.find_position(state, ticker)
    old_leap = position["leap"]
    n = int(old_leap.get("contracts") or 0)
    leap_roll_id = _next_leap_roll_id(state)

    # Close the old LEAP.
    close_pc = _leap_close_per_contract(old_leap, payload)
    import exit_reasons
    close_payload = {"ticker": ticker, "strike": old_leap.get("strike"), "contracts": n,
                     "close_price": close_pc, "stock_price": stock_price,
                     "cost_basis": old_leap.get("cost_basis"),
                     # A LEAP roll is a mechanical continuation, not a graded exit;
                     # the derivation still treats it as a cycle boundary, so it
                     # gets its own coded reason (no operator note needed).
                     "exit_reason": exit_reasons.ExitReason.LEAP_ROLL}
    close_exec, close_apply = _close_leap(close_payload, ticker, old_leap.get("strike"), n, stock_price)

    # Open the replacement LEAP.
    new_strike = payload.get("to_strike", (est.get("new_leap") or {}).get("strike"))
    new_pc = payload.get("execution_price")
    if new_pc is None:
        new_pc = ((est.get("new_leap") or {}).get("est_cost") or 0) / n * 100 if n else 0
    buy_payload = {"ticker": ticker, "strike": new_strike, "contracts": n,
                   "execution_price": new_pc, "stock_price": stock_price,
                   "dte": payload.get("to_dte", config.LEAP_TARGET_DTE),
                   "expiration": payload.get("to_expiration"),
                   "circuit_breaker_price": (position.get("circuit_breaker") or {}).get("price")}
    buy_exec, buy_apply = _buy_leap(buy_payload, ticker, new_strike, n, stock_price)

    for e, leg in ((close_exec, "close"), (buy_exec, "open")):
        e["mode"] = mode
        e["price_source"] = price_source
        e["leap_roll_id"] = leap_roll_id
        e["leap_roll_leg"] = leg
    if payload.get("override_reason"):
        buy_exec["override"] = {"reason": str(payload["override_reason"]).strip(),
                                "failed_checks": ["cash_reserve"] if est.get("reserve_ok") is False else []}

    stored_close = log.append_execution(close_exec)
    stored_buy = log.append_execution(buy_exec)

    state = log.load_state()
    position = _ensure_position(state, ticker)
    close_apply(position)
    buy_apply(position)
    log.recompute_derived(state)
    log.save_state(state)

    return {
        "success": True,
        "status": "filled",
        "leap_roll_id": leap_roll_id,
        "close_execution_id": stored_close["id"],
        "execution_id": stored_buy["id"],
        "timestamp": stored_buy["date"],
        "mode": mode,
        "net_debit": round(float(stored_buy.get("execution_total") or 0)
                           - float(stored_close.get("close_total") or 0), 2),
        "executions": [stored_close, stored_buy],
    }


def _place_live_leap_roll(payload, ticker, position, stock_price, price_source, est):
    """Transmit a LEAP roll as ONE two-leg NET order: sell-to-close the old LEAP
    + buy-to-open the new one. Committed on fill via the same lifecycle."""
    _assert_transmit_allowed("roll_leap")
    leap = position["leap"]
    n = int(leap.get("contracts") or 0)
    new_strike = payload.get("to_strike", (est.get("new_leap") or {}).get("strike"))
    client = data_handler.broker_client()
    account_hash = _order_account_hash(client)

    close_symbol = payload.get("from_option_symbol") or (
        schwab_api.occ_option_symbol(ticker, payload.get("from_expiration"), leap.get("strike"), call=True)
        if payload.get("from_expiration") else None)
    open_symbol = payload.get("to_option_symbol") or (
        schwab_api.occ_option_symbol(ticker, payload.get("to_expiration"), new_strike, call=True)
        if payload.get("to_expiration") else None)
    if not close_symbol or not open_symbol:
        raise ValueError("live LEAP roll needs from/to option_symbol or expiration to build the contracts")

    net_ps = round(-float(est.get("net_debit") or 0) / (n * 100), 2) if n else 0.0
    legs = [("SELL_TO_CLOSE", close_symbol, n), ("BUY_TO_OPEN", open_symbol, n)]
    order = schwab_api.build_net_order(legs, net_ps)
    placed = client.place_order(account_hash, order)
    order_id = placed.get("orderId")
    if not order_id:
        raise schwab_api.SchwabError("Schwab accepted the LEAP roll but returned no order id")
    log.save_pending_order(order_id, {
        "kind": "roll_leap", "payload": payload, "ticker": ticker, "action": "roll_leap",
        "stock_price": stock_price, "price_source": price_source, "account_hash": account_hash,
        "close_option_symbol": close_symbol, "open_option_symbol": open_symbol,
        "net_limit": net_ps, "placed_at": log.utcnow(),
    })
    return {"success": True, "status": "working", "order_id": str(order_id), "mode": "live",
            "option_symbols": [close_symbol, open_symbol], "net_limit": net_ps}


def _commit_leap_roll_from_pending(rec: dict, order: dict) -> dict:
    payload = dict(rec.get("payload") or {})
    fills = _leg_fills(order, [rec.get("close_option_symbol", ""), rec.get("open_option_symbol", "")])
    close_fill = fills.get((rec.get("close_option_symbol") or "").strip())
    open_fill = fills.get((rec.get("open_option_symbol") or "").strip())
    if close_fill is not None:
        payload["leap_close_price"] = close_fill * 100
    if open_fill is not None:
        payload["execution_price"] = open_fill * 100
    return _roll_leap(payload, rec["ticker"], rec.get("stock_price"), "logged",
                      rec.get("price_source", "schwab"))


def defend_recommendation(ticker: str) -> dict:
    """Defensive roll-down for a breached short (underlying < short strike):
    new strike from the regime x posture table (strike_policy — the deeper of
    an ATR-distance strike and an ITM% floor), same or next weekly expiry, with
    the estimated net credit/debit, the new short's extrinsic, and the effect
    on effective cost basis. Prices come from the stored short mark + a
    Black-Scholes estimate at trailing realized vol, so this works in demo /
    off-hours; the staged roll itself re-prices from the live chain."""
    import screening
    import strike_policy

    ticker = ticker.upper()
    state = log.load_state()
    pos = log.find_position(state, ticker)
    if not pos:
        return {"ticker": ticker, "error": "no position"}
    df = data_handler.get_daily(ticker)
    close = indicators.last(df)
    atr_val = indicators.atr(df) if df is not None else None
    hv = indicators.hist_vol(df) if df is not None else None
    if close is None or atr_val is None:
        return {"ticker": ticker, "error": "insufficient data"}

    # A short is breached only when BOTH the last daily close and the live price
    # sit below the strike: close-confirmed (no intraday whipsaw), but cleared
    # once the stock recovers above the strike intraday. The current price drives
    # the roll-down suggestion, so use the live quote when we have one.
    live = data_handler.live_price(ticker)
    price = live if live is not None else close

    breached = [sc for sc in pos.get("short_calls", [])
                if sc.get("strike") is not None
                and close < float(sc["strike"]) and price < float(sc["strike"])]
    if not breached:
        return {"ticker": ticker, "breached": False,
                "stock_price": round(price, 2), "last_close": round(close, 2)}
    sc = min(breached, key=lambda s: s.get("dte") if s.get("dte") is not None else 1e9)

    regime = screening.regime().get("status", "yellow")
    sp = strike_policy.suggest_strike(price, atr_val, regime)
    atr_mult, itm_pct, posture = sp["atr_mult"], sp["itm_pct"], sp["posture"]
    new_strike = sp["strike"]

    contracts = int(sc.get("contracts") or 0)
    dte = sc.get("dte")
    roll_dte = int(dte) if dte else 5  # same week when it has time, else next weekly
    buyback = sc.get("current_bid")
    new_premium = new_extrinsic = None
    if hv:
        bs = indicators._bs_call_price(price, new_strike, max(roll_dte, 1) / 365.0,
                                       config.RISK_FREE_RATE, hv / 100.0)
        new_premium = round(bs, 2)
        new_extrinsic = round(max(bs - max(price - new_strike, 0.0), 0.0), 2)
    net = (round((new_premium - float(buyback)) * contracts * 100, 2)
           if (new_premium is not None and buyback is not None) else None)
    # Whipsaw circuit breaker: if this position has already rolled down too many
    # times / bled too much drag, the correct move is to EXIT, not defend again —
    # surface that on the very recommendation the operator opens to roll.
    import position_manager
    whipsaw = position_manager.whipsaw_status(
        pos, (state.get("roll_ledger") or {}).get("rolls", []))
    return {
        "ticker": ticker,
        "breached": True,
        "stock_price": round(price, 2),
        "last_close": round(close, 2),
        "atr": round(atr_val, 2),
        "regime": regime,
        "atr_mult": atr_mult,
        "itm_pct": itm_pct,
        "posture": posture,
        "whipsaw": whipsaw,
        "current_short": {"strike": sc.get("strike"), "contracts": contracts,
                          "dte": dte, "expiration": sc.get("expiration"),
                          "buyback_per_share": buyback},
        "recommended_strike": new_strike,
        "recommended_dte": roll_dte,
        "new_premium_per_share": new_premium,
        "new_extrinsic_per_share": new_extrinsic,
        "net_total": net,
        # A net credit lowers the effective LEAP cost basis; a debit raises it.
        "cost_basis_effect": -net if net is not None else None,
        "source": "estimate",
    }


def roll_suggestion(ticker: str) -> dict:
    """Next weekly short strike from the regime x posture table (strike_policy)."""
    import screening
    import strike_policy

    df = data_handler.get_daily(ticker)
    price = indicators.last(df)
    atr_val = indicators.atr(df)
    if price is None or atr_val is None:
        return {"ticker": ticker, "error": "insufficient data"}
    regime = screening.regime().get("status", "yellow")
    sp = strike_policy.suggest_strike(price, atr_val, regime)
    return {
        "ticker": ticker,
        "stock_price": round(price, 2),
        "atr": round(atr_val, 2),
        "regime": regime,
        "atr_mult": sp["atr_mult"],
        "itm_pct": sp["itm_pct"],
        "posture": sp["posture"],
        "suggested_strike": sp["strike"],
    }
