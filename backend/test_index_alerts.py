"""Index-accumulation Step 8: alerts. Every one is a notification only — no alert
ever triggers an execution."""
import os
import tempfile
from datetime import date

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import alerts  # noqa: E402
import config  # noqa: E402
import index_alerts as ia  # noqa: E402
import logging_handler as log  # noqa: E402
import strategy_mode  # noqa: E402

TODAY = date(2026, 11, 30)


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


def _leg(**kw):
    base = {"ticker": "QQQ", "strike": 600.0, "expiration": "2026-12-04", "due": True,
            "action": "roll", "due_reasons": ["1 day(s) to expiry"], "light_target": 630.0,
            "floor": 400.0, "ex_dividend": None, "binds": [], "fallback": None,
            "budget": {"amount": 250.0}, "choice": {"strike": 605.0, "dte": 7, "net": -234.0}}
    base.update(kw)
    return base


# --- each alert type ------------------------------------------------------------------
def test_roll_due_alert_links_to_the_roll_and_says_nothing_traded():
    [a] = ia.leg_alerts({"legs": [_leg()]}, alerts._alert)
    assert a["type"] == "INDEX_ROLL_DUE" and a["ticker"] == "QQQ"
    assert "605.0 strike" in a["action"] and "$234 debit from the reserve" in a["action"]
    assert a["action"].endswith("Nothing was traded.")
    assert a["action_url"].startswith("/?action=roll&ticker=QQQ")


def test_pause_is_a_roll_due_with_let_it_go():
    [a] = ia.leg_alerts({"legs": [_leg(action="pause")]}, alerts._alert)
    assert a["type"] == "INDEX_ROLL_DUE" and "Let it go" in a["action"]


def test_ex_dividend_escalation_and_floor_alerts():
    leg = _leg(action="escalate", choice=None,
               ex_dividend={"ex_date": "2026-12-02", "eve": "2026-12-01", "dividend": 0.8,
                            "extrinsic_left": 0.09, "extrinsic_at_eve": 0.05},
               fallback={"strike": 600.0, "dte": 7, "net": 12.0},
               binds=[{"kind": "strike_floor", "floor": 610.0}])
    types = [a["type"] for a in ia.leg_alerts({"legs": [leg]}, alerts._alert)]
    assert types == ["INDEX_STRIKE_FLOOR", "INDEX_EXDIV_RISK", "INDEX_ROLL_ESCALATION"]
    esc = ia.leg_alerts({"legs": [leg]}, alerts._alert)[-1]
    assert "your call" in esc["message"] and "cheapest roll" in esc["action"]
    ex = ia.leg_alerts({"legs": [leg]}, alerts._alert)[1]
    assert "$0.05 of time value left on the eve" in ex["message"] and "2026-12-01" in ex["action"]


def test_ex_dividend_watch_alerts_a_week_out_even_when_not_due():
    w = {"level": "watch", "ex_date": "2026-12-11", "eve": "2026-12-10", "trading_days": 6,
         "dividend": 0.8, "extrinsic_at_eve": 0.3, "intrinsic": 4.0}
    out = ia.leg_alerts({"legs": [_leg(due=False, ex_dividend_watch=w)]}, alerts._alert)
    assert [a["type"] for a in out] == ["INDEX_EXDIV_WATCH"]
    assert "Plan to roll it before 2026-12-10" in out[0]["action"]


def test_not_due_legs_only_report_floor_binds():
    leg = _leg(due=False, binds=[{"kind": "strike_floor", "floor": 610.0}])
    assert [a["type"] for a in ia.leg_alerts({"legs": [leg]}, alerts._alert)] == ["INDEX_STRIKE_FLOOR"]
    assert ia.leg_alerts({"legs": [_leg(due=False)]}, alerts._alert) == []


def test_block_and_achievement_alerts_are_recent_only_and_open_freedom():
    ach = {"achievements": [
        {"id": "first_block", "title": "First block!", "date": "2026-11-28", "detail": "x"},
        {"id": "block_2", "title": "Block #2", "date": "2026-11-29", "detail": "y"},
        {"id": "half_nut", "title": "Half-nut reached", "date": "2026-11", "detail": "z"},
        {"id": "first_SPY", "title": "First SPY block", "date": "2026-11-27", "detail": "w"},
        {"id": "block_3", "title": "Block #3", "date": "2026-10-01", "detail": "old"}]}
    out = ia.achievement_alerts(ach, alerts._alert, alerts._tab_action_url, TODAY)
    assert [(a["type"], a["fingerprint"].split("|")[-1]) for a in out] == [
        ("INDEX_BLOCK_COMPLETE", "first_block"), ("INDEX_BLOCK_COMPLETE", "block_2"),
        ("INDEX_ACHIEVEMENT", "first_SPY")]
    assert all(a["action_url"].startswith("/?tab=Freedom") for a in out)


def test_swap_alert_opens_the_fund_deck():
    swaps = {"opportunities": [{"source": "SPY", "target": "IWM", "sell_qty": 344, "buy_qty": 100,
                                "income_change_month": 145.0, "one_time_cost": 54.0,
                                "breakeven_months": 0.4}]}
    [a] = ia.swap_alerts(swaps, alerts._alert, alerts._tab_action_url)
    assert a["type"] == "INDEX_SWAP_OPPORTUNITY" and a["action_url"].startswith("/?tab=Fund%20Deck")
    assert "manual call" in a["action"]


# --- wiring: index mode only, deduped, never executes ------------------------------------
def test_legacy_books_get_no_index_alerts(isolated_state, monkeypatch):
    monkeypatch.setattr(ia, "candidates", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
    assert alerts.check_index_game(log.load_state()) == []


def test_index_alerts_fire_once_through_the_existing_pipeline(isolated_state, monkeypatch):
    import executor
    strategy_mode.set_mode(strategy_mode.INDEX)
    monkeypatch.setattr(ia, "candidates", lambda state, make, tab_url, today=None:
                        ia.leg_alerts({"legs": [_leg()]}, make))
    monkeypatch.setattr(alerts, "EVALUATORS", [alerts.check_index_game])
    for name in ("execute", "exit_position"):
        monkeypatch.setattr(executor, name, lambda *a, **k: (_ for _ in ()).throw(AssertionError("traded")))
    sent = []
    monkeypatch.setattr(alerts.notifier, "dispatch",
                        lambda batch, settings, dry_run=False: (sent.append(list(batch)) or []))
    r1 = alerts.run()
    r2 = alerts.run()
    assert [a["type"] for a in r1["fired"]] == ["INDEX_ROLL_DUE"] and r2["fired"] == []
    assert len(sent[0]) == 1 and len(sent[1]) == 0


def test_alert_types_are_registered_and_can_be_switched_off(isolated_state, monkeypatch):
    for t in ("INDEX_ROLL_DUE", "INDEX_EXDIV_RISK", "INDEX_STRIKE_FLOOR", "INDEX_ROLL_ESCALATION",
              "INDEX_BLOCK_COMPLETE", "INDEX_ACHIEVEMENT", "INDEX_SWAP_OPPORTUNITY"):
        assert t in alerts.ALERT_TYPES
    strategy_mode.set_mode(strategy_mode.INDEX)
    monkeypatch.setattr(ia, "candidates", lambda state, make, tab_url, today=None:
                        ia.leg_alerts({"legs": [_leg()]}, make))
    monkeypatch.setattr(alerts, "EVALUATORS", [alerts.check_index_game])
    st = log.load_state()
    assert [a["type"] for a in alerts.evaluate(st)] == ["INDEX_ROLL_DUE"]
    monkeypatch.setattr(alerts, "get_settings",
                        lambda state: {"enabled": {"INDEX_ROLL_DUE": False}})
    assert alerts.evaluate(st) == []


def test_alert_code_never_reaches_execution():
    here = os.path.dirname(__file__)
    with open(os.path.join(here, "index_alerts.py")) as f:
        src = f.read()
    for bad in ("import executor", "recommendation_engine", "recommendation_runner",
                "recommendation_auto_execute", "import autopilot", ".execute("):
        assert bad not in src, bad


def test_candidates_smoke(isolated_state, monkeypatch):
    """The real wiring over a tiny book: runs end to end without a provider."""
    import data_handler
    import fund_deck
    deed = {"ticker": "IWM", "price": 220.0, "weeklies": True, "dividend_per_block_month": 22.0,
            "deal_pct": 0.0, "rent": {"yellow": {"weekly": {"calls_per_block_week": 100.0}}}}
    monkeypatch.setattr(fund_deck, "deck", lambda state=None, warm=True: {
        "sets": [{"deeds": [deed]}], "default_depth": "yellow", "regime": "yellow", "swaps": {}})
    monkeypatch.setattr(data_handler, "latest_quote", lambda t: {"price": 220.0})
    monkeypatch.setattr(data_handler, "get_daily", lambda t, force=False: None)
    st = log.load_state()
    st["executions"] = [{"action": "buy_shares", "ticker": "IWM", "qty": 100, "price_per_share": 210.0,
                         "execution_total": 21000.0, "stock_price": 210.0,
                         "date": "2026-11-27T15:00:00Z"}]
    log.recompute_derived(st)
    out = ia.candidates(st, make=alerts._alert, tab_url=alerts._tab_action_url, today=TODAY)
    assert [a["type"] for a in out] == ["INDEX_BLOCK_COMPLETE", "INDEX_ACHIEVEMENT"]
