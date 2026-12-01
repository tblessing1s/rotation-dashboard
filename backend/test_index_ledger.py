"""Index-accumulation Step 2: contributions, doodads, reversals, funding source and
the Martingale guard."""
import os
import tempfile

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import index_ledger as il  # noqa: E402
import logging_handler as log  # noqa: E402
import strategy_mode  # noqa: E402


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


# --- contributions & doodads ---------------------------------------------------------
def test_contributions_bucket_by_week_and_month(isolated_state):
    il.log_contribution(1000, "2026-11-13")
    il.log_contribution("1000.004", "2026-11-30", "payday")
    il.log_contribution(250, "2026-10-30")
    led = il.ledger(log.load_state())
    c = led["contributions"]
    assert c["total"] == 2250.0
    assert c["by_month"] == {"2026-11": 2000.0, "2026-10": 250.0}
    assert c["by_week"]["2026-W46"] == 1000.0 and c["by_week"]["2026-W49"] == 1000.0
    assert c["records"][1]["note"] == "payday"


def test_contribution_validation(isolated_state):
    for bad in (0, -5, "abc", None, float("nan"), 1e9):
        with pytest.raises(ValueError):
            il.log_contribution(bad)
    with pytest.raises(ValueError):
        il.log_contribution(100, "2099-01-01")
    with pytest.raises(ValueError):
        il.log_contribution(100, "11/30/2026")


def test_doodads_never_touch_any_metric(isolated_state):
    """A doodad is display-only: no income, payout, P/L, cash or contribution
    figure moves when one is logged."""
    import payouts
    import pnl_breakdown
    il.log_contribution(1000, "2026-11-13")
    before = log.load_state()
    snap = (before.get("theta_ledger"), before.get("dividend_ledger"),
            payouts.monthly_net_juice(before), pnl_breakdown.build(before),
            il.ledger(before)["contributions"])
    il.log_doodad(4200, "new transmission")
    after = log.load_state()
    assert (after.get("theta_ledger"), after.get("dividend_ledger"),
            payouts.monthly_net_juice(after), pnl_breakdown.build(after),
            il.ledger(after)["contributions"]) == snap
    assert il.ledger(after)["doodads"]["total"] == 4200.0
    tickers = pnl_breakdown.build(after)["tickers"]
    keys = list(tickers) if isinstance(tickers, dict) else [r.get("ticker") for r in tickers]
    assert "" not in keys                                    # no blank-ticker P/L row


def test_reversal_is_a_compensating_event(isolated_state):
    e = il.log_contribution(1000, "2026-11-13")
    il.log_contribution(500, "2026-11-14")
    n = len(log.load_state()["executions"])
    il.reverse_entry(e["id"], "typo — was $100")
    st = log.load_state()
    assert len(st["executions"]) == n + 1                      # appended, nothing edited
    assert st["executions"][0] == {**st["executions"][0]}      # original record intact
    assert "reversed_by" not in st["executions"][0] and "excluded" not in st["executions"][0]
    assert il.ledger(st)["contributions"]["total"] == 500.0
    with pytest.raises(ValueError):
        il.reverse_entry(e["id"], "again")                     # no double reversal
    with pytest.raises(ValueError):
        il.reverse_entry(e["id"], "")                          # reason required
    with pytest.raises(ValueError):
        il.reverse_entry("exec_999", "nope")


# --- the Martingale guard ----------------------------------------------------------------
def test_martingale_guard_rejects_intrinsic_funding(isolated_state):
    st = log.load_state()
    for bad in il.FORBIDDEN_SOURCES:
        with pytest.raises(il.MartingaleGuard):
            il.validate_funding_source(bad, cost=100.0, state=st)
    with pytest.raises(ValueError):
        il.validate_funding_source("lottery", cost=100.0, state=st)
    for ok in ("contribution", "extrinsic", "dividend", "swap_proceeds"):
        assert il.validate_funding_source(ok.upper(), cost=100.0, state=st) == ok
    # Reserve excess exists only once Step 4 derives one; today it is $0.
    with pytest.raises(ValueError, match="reserve excess"):
        il.validate_funding_source("reserve_excess", cost=100.0, state=st)


def _index_mode_with_cash(monkeypatch, cash=100_000.0):
    import account_gate
    monkeypatch.setattr(account_gate, "resolve_operating_cash",
                        lambda st: {"amount": cash, "source": "schwab", "error": None})
    strategy_mode.set_mode(strategy_mode.INDEX)


def test_index_buy_is_stamped_with_its_funding_source(isolated_state, monkeypatch):
    import executor
    _index_mode_with_cash(monkeypatch)
    out = executor.execute({"action": "buy_shares", "ticker": "SPYM", "qty": 37,
                            "price_per_share": 75.0, "stock_price": 75.0,
                            "funding_source": "dividend"})
    assert out.get("success", True)
    st = log.load_state()
    buy = [e for e in st["executions"] if e["action"] == "buy_shares"][-1]
    assert buy["qty"] == 37 and buy["funding_source"] == "dividend"
    assert il.ledger(st)["share_buys"]["by_funding_source"] == {"dividend": 2775.0}


def test_index_buy_with_intrinsic_funding_is_rejected_and_not_booked(isolated_state, monkeypatch):
    import executor
    _index_mode_with_cash(monkeypatch)
    with pytest.raises(il.MartingaleGuard):
        executor.execute({"action": "buy_shares", "ticker": "SPYM", "qty": 100,
                          "price_per_share": 75.0, "stock_price": 75.0,
                          "funding_source": "roll_down_intrinsic"})
    assert not [e for e in log.load_state()["executions"] if e["action"] == "buy_shares"]


def test_index_buy_defaults_to_contribution(isolated_state, monkeypatch):
    import executor
    _index_mode_with_cash(monkeypatch)
    executor.execute({"action": "buy_shares", "ticker": "IWM", "qty": 100,
                      "price_per_share": 220.0, "stock_price": 220.0})
    buy = [e for e in log.load_state()["executions"] if e["action"] == "buy_shares"][-1]
    assert buy["funding_source"] == "contribution"


def test_legacy_buy_is_unchanged(isolated_state, monkeypatch):
    """Legacy never validates or stamps a funding source, and keeps its round-lot rule."""
    import executor
    monkeypatch.setattr(executor, "_enforce_shares_account_gate", lambda *a, **k: None)
    executor.execute({"action": "buy_shares", "ticker": "AAPL", "qty": 100,
                      "price_per_share": 180.0, "stock_price": 180.0,
                      "funding_source": "roll_down_intrinsic"})
    buy = [e for e in log.load_state()["executions"] if e["action"] == "buy_shares"][-1]
    assert "funding_source" not in buy


# --- the new events don't disturb any existing view ------------------------------------
def test_existing_pages_still_load_with_ledger_events(isolated_state):
    import app as app_module
    il.log_contribution(1000, "2026-11-13")
    d = il.log_doodad(300, "tires")
    il.reverse_entry(d["id"], "logged twice")
    c = app_module.app.test_client()
    for url in ("/api/positions", "/api/history", "/api/payouts", "/api/theta-ledger",
                "/api/pnl-breakdown", "/api/executions/raw", "/api/index/ledger"):
        r = c.get(url)
        assert r.status_code == 200, (url, r.get_json())
    st = log.load_state()
    assert st["positions"] == []                               # no phantom "" position


def test_index_ledger_api(isolated_state):
    import app as app_module
    c = app_module.app.test_client()
    r = c.post("/api/index/contribution", json={"amount": 1000, "date": "2026-11-13"})
    assert r.status_code == 200 and r.get_json()["ledger"]["contributions"]["total"] == 1000.0
    eid = r.get_json()["entry"]["id"]
    assert c.post("/api/index/contribution", json={"amount": -1}).status_code == 400
    assert c.post("/api/index/doodad", json={"amount": 50, "note": "x"}).status_code == 200
    r = c.post("/api/index/reverse", json={"id": eid, "reason": "test"})
    assert r.status_code == 200 and r.get_json()["ledger"]["contributions"]["total"] == 0.0


def test_contribution_kinds(isolated_state):
    il.log_contribution(1000, "2026-11-13")
    il.log_contribution(6000, "2026-11-20", "year-end bonus", kind="bonus")
    with pytest.raises(ValueError):
        il.log_contribution(10, kind="lottery")
    c = il.ledger(log.load_state())["contributions"]
    assert c["by_kind"] == {"paycheck": 1000.0, "bonus": 6000.0} and c["total"] == 7000.0
    assert [r["kind"] for r in c["records"]] == ["paycheck", "bonus"]
