"""Strategy mode (index-accumulation Phase 1, Step 1).

SINGLE_STOCK_LEGACY keeps every path unchanged (the rest of the suite, including
the XLK Jul 6 / GDDY-stand-in / SPCX regressions, is the proof). INDEX_ACCUMULATION
never EVALUATES the single-stock exit machinery or the Level 5 limits.
"""
import os
import tempfile
from datetime import datetime, timezone

import pandas as pd
import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import logging_handler as log  # noqa: E402
import recommendation_engine as engine  # noqa: E402
import strategy_mode  # noqa: E402
from rec_types import ActionType  # noqa: E402

NOW = datetime(2026, 7, 10, 14, 0, tzinfo=timezone.utc)


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


@pytest.fixture(autouse=True)
def _no_near_strike_band(monkeypatch):
    monkeypatch.setattr(config, "SHORT_ATM_APPROACH_PCT", 0.0)


def _frame(values, start="2025-09-01"):
    idx = pd.bdate_range(start, periods=len(values))
    c = pd.Series(values, index=idx, dtype=float)
    return pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c,
                         "Volume": 1e6}, index=idx)


def _drawdown_case():
    """SPY-like fund: 220 bars rising to 600, then a 20% slide to 480 — every close
    of the slide below the 200-day MA, relative strength negative. In legacy mode
    this is a textbook EXIT."""
    up = [400 + i * (200 / 199) for i in range(200)]
    down = [600 - i * 6 for i in range(1, 21)]
    bars = _frame(up + down)
    price = down[-1]
    tk = {"price": price, "last_close": price, "atr": 6.0, "hist_vol": 18.0,
          "rs3m_vs_spy": -6.0, "rs3m_vs_sector": -3.0, "q": 0.012,
          "bars": bars, "spy_bars": _frame([100.0] * 220),
          "earnings": {"date": None, "warning": False}, "juice": {"inadequate": True}}
    pos = {"ticker": "SPY", "status": "active", "entry_date": "2025-10-01",
           "position_type": "SHARES", "leap_dte": 10, "planned_exit_dte": 135,
           "shares": {"count": 300, "cost_basis_per_share": 590.0},
           "short_calls": [{"strike": 470.0, "contracts": 3, "dte": 4,
                            "expiration": "2026-07-17", "current_bid": 11.0,
                            "entry_premium_total": 1500.0, "open_date": "2026-07-06"}],
           "circuit_breaker": {"price": 560.0, "source": "manual", "entry_price": 600.0},
           "dividend": None}
    market = {"as_of": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "regime": {"status": "red"},
              "posture": "conservative", "tickers": {"SPY": tk},
              "entry_candidates": [{"ticker": "MSFT", "verdict": "GO",
                                    "level5": {"pass": True, "blocking_failures": []},
                                    "juice_weekly_pct": 2.1, "blockers": []}],
              "roll_ledger": []}
    return pos, market


def _state(positions, mode=None):
    st = {"positions": positions, "roll_ledger": {"rolls": []}, "metadata": {}}
    if mode:
        st["metadata"]["strategy_mode"] = mode
    return st


# --- the flag -----------------------------------------------------------------
def test_default_is_legacy_and_mode_is_per_book(isolated_state):
    assert strategy_mode.get() == strategy_mode.LEGACY
    assert strategy_mode.set_mode("index_accumulation") == strategy_mode.INDEX
    assert strategy_mode.is_index()
    assert log.load_state()["metadata"]["strategy_mode"] == strategy_mode.INDEX
    with pytest.raises(ValueError):
        strategy_mode.set_mode("YOLO")
    # A corrupt stored value reads as the default, never as index mode.
    assert strategy_mode.get({"metadata": {"strategy_mode": "nope"}}) == strategy_mode.LEGACY


# --- mode bypass: zero exits -------------------------------------------------------
def test_legacy_drawdown_fixture_really_is_an_exit():
    """Guard the fixture: in legacy mode the same inputs produce an EXIT, so the
    index-mode assertion below is meaningful."""
    pos, market = _drawdown_case()
    recs = engine.evaluate(market, _state([pos]), NOW, [])
    assert any(r["action_type"] == ActionType.EXIT for r in recs)


def test_index_mode_drawdown_below_200dma_produces_zero_exits(monkeypatch):
    """-20% drawdown, every close below the 200-day MA, RS negative, whipsaw-able,
    planned-exit DTE passed, juice inadequate: ZERO exit recommendations — and the
    exit rules are never even called."""
    import circuit_breaker
    import kill_switch
    import position_manager

    def boom(*a, **k):
        raise AssertionError("an exit rule was evaluated in index mode")

    monkeypatch.setattr(kill_switch, "classify", boom)
    monkeypatch.setattr(circuit_breaker, "evaluate", boom)
    monkeypatch.setattr(position_manager, "whipsaw_status", boom)
    monkeypatch.setattr(position_manager, "delta_coverage", boom)
    pos, market = _drawdown_case()
    recs = engine.evaluate(market, _state([pos], strategy_mode.INDEX), NOW, [])
    assert not any(r["action_type"] == ActionType.EXIT for r in recs)
    assert not any(r["action_type"] == ActionType.ENTER for r in recs)   # no single-stock entries
    for r in recs:
        t = r.get("proposed_ticket") or {}
        assert t.get("action") not in ("sell_shares", "close_position", "unwind_covered")


def test_index_mode_still_manages_the_calls():
    """Roll/defend triggers keep running: the short is below the price at expiry
    week, so a call-management recommendation (never an exit) is produced."""
    pos, market = _drawdown_case()
    pos["short_calls"][0].update({"strike": 485.0, "dte": 1})     # price 480 < strike, expiring
    recs = engine.evaluate(market, _state([pos], strategy_mode.INDEX), NOW, [])
    kinds = {r["action_type"] for r in recs}
    assert ActionType.EXIT not in kinds
    assert kinds & {ActionType.ROLL_OUT, ActionType.ROLL_DOWN, ActionType.DEFEND,
                    ActionType.NO_ACTION}


def test_index_mode_skips_breaker_auto_exit(isolated_state, monkeypatch):
    import circuit_breaker
    import executor
    import recommendation_runner as runner

    monkeypatch.setattr(executor, "exit_position",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("sold")))
    monkeypatch.setattr(circuit_breaker, "get_auto_exit_permissions",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("evaluated")))
    strategy_mode.set_mode(strategy_mode.INDEX)
    assert runner._check_circuit_breaker_auto_exit(NOW, dry_run=False) == []


def test_index_mode_skips_exit_alerts(monkeypatch):
    import alerts

    assert {f.__name__ for f in alerts.INDEX_MODE_BYPASSED} == {
        "check_kill_switch", "check_whipsaw_exit", "check_circuit_breaker",
        "check_juice_inadequate"}
    assert all(f in alerts.EVALUATORS for f in alerts.INDEX_MODE_BYPASSED)
    calls = []

    def exit_rule(st):
        calls.append("exit")
        return []

    def other_rule(st):
        calls.append("other")
        return []

    monkeypatch.setattr(alerts, "EVALUATORS", [exit_rule, other_rule])
    monkeypatch.setattr(alerts, "INDEX_MODE_BYPASSED", (exit_rule,))
    alerts.evaluate(_state([], strategy_mode.INDEX))
    assert calls == ["other"]
    calls.clear()
    alerts.evaluate(_state([]))                       # legacy runs everything
    assert calls == ["exit", "other"]


# --- Level 5 replaced by the index entry gate -------------------------------------
def test_index_gate_allows_partial_buys_and_ignores_caps(isolated_state, monkeypatch):
    import account_gate
    monkeypatch.setattr(account_gate, "resolve_operating_cash",
                        lambda st: {"amount": 100_000.0, "source": "schwab", "error": None})
    st = log.load_state()
    # Already holding 3 broad-market funds: legacy's 2-position and 1-per-sector
    # limits would both block; a $62k block is far above PER_POSITION_CAP_USD.
    st["positions"] = [{"ticker": t, "status": "active", "sector": "Broad Market"}
                       for t in ("SPY", "QQQ", "IWM")]
    g = strategy_mode.index_entry_gate(st, "buy_shares", {"qty": 100, "price_per_share": 620.0}, 620.0)
    assert g["pass"] is True
    assert {c["id"] for c in g["checks"]} == {"whole_shares", "no_margin"}
    assert strategy_mode.index_entry_gate(st, "buy_shares", {"qty": 37, "price_per_share": 75.0}, 75.0)["pass"]
    # A buy-write still needs whole blocks (its call must be covered).
    bw = strategy_mode.index_entry_gate(st, "buy_write", {"qty": 150, "price_per_share": 75.0}, 75.0)
    assert bw["blocking_failures"] == ["whole_shares"]


def test_index_gate_no_margin(isolated_state, monkeypatch):
    import account_gate
    monkeypatch.setattr(account_gate, "resolve_operating_cash",
                        lambda st: {"amount": 5_000.0, "source": "schwab", "error": None})
    st = log.load_state()
    g = strategy_mode.index_entry_gate(st, "buy_shares", {"qty": 100, "price_per_share": 75.0}, 75.0)
    assert g["blocking_failures"] == ["no_margin"]
    # Unknown cash (manual 0) is reported, not blocked — the broker refuses an
    # unfunded cash purchase itself.
    monkeypatch.setattr(account_gate, "resolve_operating_cash",
                        lambda st: {"amount": 0.0, "source": "manual", "error": None})
    g = strategy_mode.index_entry_gate(st, "buy_shares", {"qty": 100, "price_per_share": 75.0}, 75.0)
    assert g["pass"] is True and g["checks"][1]["detail"]["cash_known"] is False


def test_executor_uses_the_index_gate_only_in_index_mode(isolated_state, monkeypatch):
    import executor
    seen = []
    monkeypatch.setattr(executor, "_enforce_shares_account_gate",
                        lambda *a, **k: seen.append("legacy") or (_ for _ in ()).throw(ValueError("legacy gate")))
    monkeypatch.setattr(strategy_mode, "index_entry_gate",
                        lambda *a, **k: seen.append("index") or {"pass": False, "blocking_failures": ["x"],
                                                                 "checks": []})
    payload = {"action": "buy_shares", "ticker": "SPYM", "qty": 37, "price_per_share": 75.0,
               "stock_price": 75.0}
    with pytest.raises(ValueError, match="legacy gate"):
        executor.execute(dict(payload))
    strategy_mode.set_mode(strategy_mode.INDEX)
    with pytest.raises(ValueError, match="Level 5 gate blocked"):
        executor.execute(dict(payload))
    assert seen == ["legacy", "index"]


def test_regime_never_locks_the_chain_in_index_mode(monkeypatch):
    """Legacy: RED + nothing held raises RegimeBlocked (test_cfm pins that). Index
    mode: the same RED tape opens the chain normally — no management-only lock."""
    import data_handler
    import option_chain as oc
    import screening

    monkeypatch.setattr(screening, "regime", lambda: {"status": "red"})
    monkeypatch.setattr(log, "load_state", lambda: {
        "extrinsic_payback": {}, "metadata": {"strategy_mode": strategy_mode.INDEX}})
    monkeypatch.setattr(log, "find_position", lambda s, t: None)
    df = _frame([100.0] * 60)
    monkeypatch.setattr(data_handler, "get_daily", lambda s, force=False: df)
    monkeypatch.setattr(data_handler, "latest_quote", lambda s: {"price": 100.0, "source": "test"})
    monkeypatch.setattr(oc, "_fetch_chain", lambda t, refresh=False, **kwargs: {
        "status": "SUCCESS", "underlyingPrice": 100.0,
        "callExpDateMap": {"2026-07-02:5": {"100.0": [
            {"symbol": "X", "strikePrice": 100.0, "daysToExpiration": 5,
             "bid": 1.4, "ask": 1.8, "mark": 1.6, "delta": 0.5, "volatility": 40.0,
             "openInterest": 5}]}}})
    out = oc.option_chain("SPY")
    assert out.get("management_only") is False
    assert out.get("strategy_mode") == strategy_mode.INDEX


def test_strategy_mode_api(isolated_state):
    import app as app_module
    c = app_module.app.test_client()
    assert c.get("/api/strategy-mode").get_json()["mode"] == strategy_mode.LEGACY
    r = c.post("/api/strategy-mode", json={"mode": "INDEX_ACCUMULATION"})
    assert r.status_code == 200 and r.get_json()["mode"] == strategy_mode.INDEX
    assert c.post("/api/strategy-mode", json={"mode": "bad"}).status_code == 400


def test_index_gate_preview_never_blocks_on_cash(isolated_state, monkeypatch):
    """The ticket's pre-quantity preview: index checks sized at one block, the cash
    check informational (a partial-block buy may fit); execution re-checks it."""
    import account_gate
    import app as app_module
    import data_handler
    monkeypatch.setattr(account_gate, "resolve_operating_cash",
                        lambda st: {"amount": 1_000.0, "source": "schwab", "error": None})
    monkeypatch.setattr(data_handler, "latest_quote", lambda t: {"price": 220.0})
    strategy_mode.set_mode(strategy_mode.INDEX)
    g = app_module.app.test_client().get("/api/account-gate?ticker=IWM").get_json()
    assert g["pass"] is True and g["preview"] is True and g["mode"] == strategy_mode.INDEX
    cash = next(c for c in g["checks"] if c["id"] == "no_margin")
    assert cash["pass"] is False and cash["blocking"] is False


def test_app_ships_defaulting_to_index_accumulation(monkeypatch):
    """The app is centered on index accumulation: a book that never chose runs
    INDEX_ACCUMULATION. (conftest pins the suite's fresh books to single-stock,
    so read the shipped value from the source.)"""
    import ast
    import pathlib
    import config
    import strategy_mode
    src = pathlib.Path(config.__file__).read_text(encoding="utf-8")
    shipped = next(n.value.value for n in ast.parse(src).body
                   if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == "DEFAULT_STRATEGY_MODE")
    assert shipped == "INDEX_ACCUMULATION"
    monkeypatch.setattr(config, "DEFAULT_STRATEGY_MODE", shipped)
    assert strategy_mode.get({}) == "INDEX_ACCUMULATION" and strategy_mode.is_index({"metadata": {}})
    # A book that chose single-stock in Settings keeps it.
    assert strategy_mode.get({"metadata": {"strategy_mode": "SINGLE_STOCK_LEGACY"}}) == "SINGLE_STOCK_LEGACY"
    assert strategy_mode.describe({})["default"] == "INDEX_ACCUMULATION"
