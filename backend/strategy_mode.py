"""Strategy mode — which rulebook a book runs (index-accumulation plan, Step 1).

* ``SINGLE_STOCK_LEGACY`` (the default) — every existing code path, unchanged.
* ``INDEX_ACCUMULATION`` — index ETFs, never sell automatically, accumulate
  100-share blocks and write calls on them. In this mode the single-stock EXIT
  machinery is never EVALUATED (not evaluated-then-ignored):

    - the kill switch, the circuit breakers and their unattended auto-exit,
      the whipsaw guard, the planned-exit DTE, the juice-hurdle exit and the
      delta-coverage EXIT (recommendation_engine, recommendation_runner, alerts);
    - the Level 5 position limit, one-per-sector, capital caps and round-lot
      size-block (executor's entry gate is replaced by ``index_entry_gate``);
    - single-stock ENTER recommendations (accumulation has its own cards);
    - the RED tape's "management only" lock on the option chain — regime never
      blocks a share purchase in this mode.

Selling stays possible ONLY as a manual act by Travis (the Positions exit /
unwind tickets); nothing in this mode sells on its own. The mode is per book,
stored in ``state.metadata`` like the autopilot switch. Switching it changes no
history: the execution log is untouched and every derived figure recomputes.
"""
from __future__ import annotations

import config
import logging_handler as log

LEGACY = "SINGLE_STOCK_LEGACY"
INDEX = "INDEX_ACCUMULATION"
MODES = (LEGACY, INDEX)
_KEY = "strategy_mode"


def get(state: dict | None = None) -> str:
    state = state if state is not None else log.load_state()
    mode = (state.get("metadata") or {}).get(_KEY)
    return mode if mode in MODES else config.DEFAULT_STRATEGY_MODE


def is_index(state: dict | None = None) -> bool:
    return get(state) == INDEX


def set_mode(mode: str) -> str:
    mode = str(mode or "").strip().upper()
    if mode not in MODES:
        raise ValueError(f"strategy mode must be one of {', '.join(MODES)}")
    log.mutate_state(lambda st: st.setdefault("metadata", {}).__setitem__(_KEY, mode))
    return mode


def describe(state: dict | None = None) -> dict:
    state = state if state is not None else log.load_state()
    return {"mode": get(state), "modes": list(MODES), "default": config.DEFAULT_STRATEGY_MODE}


def position_management_reserve(state: dict) -> float:
    """Cash set aside for managing calls, which share buys may never spend: the
    derived roll-up reserve (rollup_reserve.py — roll-down intrinsic + reserve-
    first contribution top-ups, less roll-up debits and released excess spent)."""
    import rollup_reserve
    return float(rollup_reserve.summary(state)["spendable_floor"])


def reserve_excess(state: dict) -> float:
    """Reserve released for share buys: above max(roll-up exposure, target) at the
    last 2 weekly closes and now (rollup_reserve.summary)."""
    import rollup_reserve
    return float(rollup_reserve.summary(state)["excess_released"])


def index_entry_gate(state: dict, action: str, payload: dict, stock_price) -> dict:
    """The INDEX-mode entry check that replaces Level 5 for buy_shares/buy_write.

    No position limit, sector limit, capital cap, share cap or size-block. Two
    rules only: whole shares (a buy-write still needs whole 100-share blocks, since
    its call must be covered), and no margin — the cost must fit in operating
    cash above the position-management reserve. Unknown cash (never configured,
    never read) is reported, not blocked: the brokerage itself refuses a cash
    purchase it can't fund.

    Returns the same shape as ``account_gate.evaluate`` so the executor's single
    raise site (and its override logging) is shared."""
    import account_gate

    qty = payload.get("qty") if payload.get("qty") is not None else payload.get("shares")
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        qty = 0
    lot = config.SHARES_PER_LOT
    checks = []

    if action == "buy_write":
        ok_qty = qty > 0 and qty % lot == 0
        label = f"Buy-write in whole {lot}-share blocks (its call must be covered)"
    else:
        ok_qty = qty > 0
        label = "Whole shares (partial blocks allowed in index mode)"
    checks.append({"id": "whole_shares", "label": label, "pass": ok_qty,
                   "blocking": True, "detail": {"qty": qty}})

    price = payload.get("price_per_share")
    price = float(price) if price is not None else (float(stock_price) if stock_price else None)
    cost = round(price * qty, 2) if (price and qty > 0) else None
    cash_info = account_gate.resolve_operating_cash(state)
    cash = cash_info.get("amount")
    reserve = position_management_reserve(state)
    # A live Schwab read is always known; a manual 0 is ambiguous between "no
    # money" and "never told the app" (position_manager reads it the same way).
    known = cash_info.get("source") == "schwab" or bool(cash)
    spendable = (float(cash or 0) - reserve) if known else None
    checks.append({
        "id": "no_margin",
        "label": "Paid from cash above the position-management reserve (no margin)",
        "pass": (not known) or (cost is not None and cost <= spendable),
        "blocking": True,
        "detail": {"cost": cost, "operating_cash": cash, "reserve": reserve,
                   "spendable": spendable, "cash_known": known,
                   "operating_cash_source": cash_info.get("source")},
    })
    failures = [c["id"] for c in checks if c["blocking"] and not c["pass"]]
    return {"pass": not failures, "blocking_failures": failures, "checks": checks,
            "mode": INDEX}


def index_gate_preview(state: dict, ticker: str) -> dict:
    """What the order ticket shows BEFORE a quantity is chosen, in index mode:
    the index entry checks for one 100-share block at the latest price. The cash
    check is informational here (a smaller, partial-block buy may fit); the real,
    blocking check runs at execution with the actual share count."""
    import data_handler
    q = data_handler.latest_quote(ticker) or {}
    price = q.get("price")
    g = index_entry_gate(state, "buy_shares",
                         {"qty": config.SHARES_PER_LOT, "price_per_share": price}, price)
    checks = []
    for c in g["checks"]:
        c = dict(c)
        if c["id"] == "no_margin":
            c["blocking"] = False
            c["label"] += " — checked again at execution with your share count"
        checks.append(c)
    failures = [c["id"] for c in checks if c["blocking"] and not c["pass"]]
    return {"pass": not failures, "blocking_failures": failures, "checks": checks,
            "mode": INDEX, "preview": True, "ticker": ticker.upper()}
