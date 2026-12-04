"""Put entry v2 (Index Accumulation Rules Spec, 2026-12-04)."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import config  # noqa: E402
import csp_flywheel as cf  # noqa: E402
from test_csp_flywheel import _c, _df  # noqa: E402

WED = date(2026, 12, 2)
THU = date(2026, 12, 3)
FRI_THIS = "2026-12-04"
FRI_NEXT = "2026-12-11"          # 8 days from Thursday, 9 from Wednesday
FRI_AFTER = "2026-12-18"
SPOT = 220.5


@pytest.fixture(autouse=True)
def _reported_delta(monkeypatch):
    import indicators
    monkeypatch.setattr(indicators, "put_greeks", lambda *a, **k: (None, None))


CHAIN = [
    _c(224, FRI_NEXT, 5.30, 5.40, 0.62, dte=8),
    _c(221, FRI_NEXT, 3.20, 3.30, 0.52, dte=8),
    _c(220, FRI_NEXT, 2.70, 2.80, 0.48, dte=8),
    _c(217, FRI_NEXT, 1.60, 1.70, 0.38, dte=8),    # 217 − 1.65 = 215.35
    _c(215, FRI_NEXT, 1.10, 1.20, 0.30, dte=8),    # 215 − 1.15 = 213.85
    _c(212, FRI_NEXT, 0.60, 0.66, 0.22, dte=8),    # 212 − 0.63 = 211.37
    _c(220, FRI_THIS, 1.20, 1.26, 0.47, dte=1),
    _c(220, FRI_AFTER, 3.60, 3.70, 0.48, dte=15),
]


# --- Entry days and expirations -------------------------------------------------------
def test_routine_entries_are_thursday_and_friday():
    assert cf.entry_window_v2(THU)["open"] and cf.entry_window_v2(date(2026, 12, 4))["open"]
    wed = cf.entry_window_v2(WED)
    assert not wed["open"] and wed["next_day"] == "2026-12-03" and "Thursday" in wed["why"]
    assert cf.entry_window_v2(WED, reentry=True) == {"open": True, "kind": "reentry", "why": None}


def test_reentry_when_a_put_on_the_fund_just_ended():
    camps = [{"ticker": "IWM", "puts": [{"outcome": "expired", "closed": "2026-11-27"}]},
             {"ticker": "SPY", "puts": [{"outcome": "expired", "closed": "2026-11-13"}]}]
    assert cf.is_reentry(camps, "IWM", WED) and not cf.is_reentry(camps, "SPY", WED)
    assert not cf.is_reentry([{"ticker": "IWM", "puts": [{"outcome": "assigned", "closed": "2026-11-27"}]}],
                             "IWM", WED)


def test_expiration_five_to_nine_days_or_nearest_five_plus_on_reentry():
    assert cf.choose_expiration_v2(CHAIN, THU) == FRI_NEXT                  # 8 days
    mon = date(2026, 12, 7)                                                  # next Fri 4d, after 11d
    chain = [_c(220, FRI_NEXT, 1, 1.1, 0.5), _c(220, FRI_AFTER, 2, 2.1, 0.5)]
    assert cf.choose_expiration_v2(chain, mon, reentry=True) == FRI_AFTER
    assert cf.choose_expiration_v2(chain, mon) == FRI_AFTER                  # nothing in 5–9: nearest ≥5


# --- Strike by light ------------------------------------------------------------------
def test_green_is_the_strike_nearest_the_price():
    p, why = cf.pick_strike_v2(CHAIN, SPOT, FRI_NEXT, "green")
    assert why is None and p["strike"] == 220 and p["rung"] == "green"      # 0.5 away; 221 is 0.5 too -> lower


def test_yellow_and_red_take_the_highest_strike_under_the_buy_price():
    y, _ = cf.pick_strike_v2(CHAIN, SPOT, FRI_NEXT, "yellow", target=215.50)
    assert y["strike"] == 217 and y["under_target"] and y["in_delta_band"]
    r, _ = cf.pick_strike_v2(CHAIN, SPOT, FRI_NEXT, "red", target=212.0)
    assert r["strike"] == 212 and r["in_delta_band"]                         # delta 0.22 in 0.20–0.30
    r2, _ = cf.pick_strike_v2(CHAIN, SPOT, FRI_NEXT, "red", target=214.0)
    assert r2["strike"] == 215 and r2["in_delta_band"]                       # 0.30: the band's edge


def test_no_strike_under_the_buy_price_proposes_nothing_with_a_reason():
    p, why = cf.pick_strike_v2(CHAIN, SPOT, FRI_NEXT, "red", target=205.0)
    assert p is None and "205.00" in why and "212" in why


def test_no_buy_price_falls_back_to_the_middle_of_the_delta_band():
    p, _ = cf.pick_strike_v2(CHAIN, SPOT, FRI_NEXT, "red")
    assert p["strike"] == 212                                                # |0.22 − 0.25| beats |0.30 − 0.25|
    assert cf.pick_strike_v2([], SPOT, FRI_NEXT, "yellow")[0] is None


def test_high_iv_steps_one_row_down_only_when_enabled(monkeypatch):
    assert cf.step_down("green", 80.0)["light"] == "green"                   # off by default
    monkeypatch.setattr(config, "PUT_V2_IV_STEPDOWN_ENABLED", True)
    assert cf.step_down("green", 80.0)["light"] == "yellow"
    assert cf.step_down("yellow", 80.0)["light"] == "red"
    assert cf.step_down("red", 80.0)["light"] == "red"
    assert cf.step_down("green", 30.0)["light"] == "green"
    assert cf.step_down("green", None)["light"] == "green"


def test_minimum_premium_is_time_value_per_week():
    ok = cf.min_premium(0.60, 220.0, 7)
    assert ok["pct_per_week"] == pytest.approx(0.273, abs=0.001) and ok["passes"]
    low = cf.min_premium(0.40, 220.0, 7)
    assert not low["passes"] and low["enforced"] is False


# --- Sizing caps (all free cash together) ---------------------------------------------
def test_caps_by_light_across_all_free_cash():
    # $100k free, nothing open: green/yellow up to 80% -> 3 contracts of a $220 strike ($22k each).
    assert cf.size_v2(100000, 0, 220, "green")["contracts"] == 3
    red = cf.size_v2(100000, 0, 220, "red")
    assert red["contracts"] == 2 and red["limited_by"] == "cap" and red["cap_pct"] == 50.0
    # $40k already securing open puts counts toward the cap.
    assert cf.size_v2(60000, 40000, 220, "red")["contracts"] == 0          # 50% of 100k − 40k = 10k
    assert cf.size_v2(60000, 40000, 220, "green")["contracts"] == 1        # 80k − 40k = 40k
    # Earlier puts in the same suggestion count too.
    assert cf.size_v2(100000, 0, 220, "green", committed=44000)["contracts"] == 1


def test_one_contract_is_never_blocked_by_the_cap():
    one = cf.size_v2(25000, 0, 220, "red")                                   # 50% = 12.5k < 22k
    assert one["contracts"] == 1 and one["single_contract_exception"]
    assert cf.size_v2(25000, 0, 220, "red", first=False)["contracts"] == 0   # leftover puts: strict
    assert cf.size_v2(20000, 0, 220, "green")["contracts"] == 0              # can't cover one at all


# --- End to end -----------------------------------------------------------------------
def _suggest_env(tmp_path, monkeypatch, light="yellow", cash=100000.0, version="v2"):
    import account_gate
    import data_handler
    import fund_deck
    import index_metrics
    import strategy_mode
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(index_metrics, "live", lambda st, deck=None: {
        "next_block": {"target": "IWM", "stage": "chosen"},
        "funds": {"IWM": {"price": SPOT, "cadence": "weekly"}}})
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": cash, "source": "manual"})
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda st: 0.0)
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: None)
    monkeypatch.setattr(fund_deck, "current_regime", lambda: light)
    monkeypatch.setattr(data_handler, "get_daily", lambda t: None)          # no history: market light, delta fallback
    return {"metadata": {cf.RULES_KEY: version}, "executions": []}


def test_v2_waits_for_thursday_and_shows_the_put(tmp_path, monkeypatch):
    st = _suggest_env(tmp_path, monkeypatch)
    out = cf.suggest(st, today=WED, fetch_chain=lambda t: (SPOT, CHAIN))
    assert out["rules"] == "v2" and out["action"] == "wait_day" and out["put"] is None
    assert out["preview"]["ticker"] == "IWM" and "Thursday" in out["why"]


def test_v2_sells_on_thursday_capped(tmp_path, monkeypatch):
    st = _suggest_env(tmp_path, monkeypatch, light="red")
    out = cf.suggest(st, today=THU, fetch_chain=lambda t: (SPOT, CHAIN))
    put = out["put"]
    assert out["action"] == "sell_put" and put["rules"] == "v2" and put["expiration"] == FRI_NEXT
    assert put["strike"] == 212 and put["contracts"] == 2                   # 50% of $100k / $21.2k
    assert put["sizing"]["cap_pct"] == 50.0 and put["min_premium"]["min_pct"] == 0.25
    assert put["entry_light"] == "red"


def test_v1_is_unchanged_by_default(tmp_path, monkeypatch):
    st = _suggest_env(tmp_path, monkeypatch, version=None)
    st["metadata"] = {}
    out = cf.suggest(st, today=WED, fetch_chain=lambda t: (SPOT, CHAIN))
    assert out["rules"] == "v1" and out["action"] == "sell_put" and out["put"]["rules"] == "v1"


def test_entry_refuses_a_wait_day_suggestion():
    import csp_entry
    with pytest.raises(csp_entry.EntryRefused, match="Thursday"):
        csp_entry.validate({"action": "wait_day", "put": None, "more": [],
                            "why": "Routine put entries are Thursday or Friday"}, "IWM", 212, FRI_NEXT, 1)


def test_rules_version_api(tmp_path, monkeypatch):
    import app as app_module
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    c = app_module.create_app().test_client()
    assert c.get("/api/index/csp/rules").get_json()["version"] == "v1"
    assert c.post("/api/index/csp/rules", json={"version": "v2"}).get_json()["version"] == "v2"
    assert c.get("/api/index/csp/rules").get_json()["version"] == "v2"
    assert c.post("/api/index/csp/rules", json={"version": "v9"}).status_code == 400
