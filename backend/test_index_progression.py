"""Game progression: XP, levels, weekly quests, badges — replayed from the log,
and never rewarding selling or churn."""
import os
import tempfile
from datetime import date, timedelta

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import index_achievements as ach  # noqa: E402
import index_progression as ip  # noqa: E402
import logging_handler as log  # noqa: E402

TODAY = date(2026, 11, 30)          # Monday; the 30th is month-end -> a payday week


def _st(execs):
    st = log.load_state()
    st["executions"] = execs
    log.recompute_derived(st)
    return st


def _buy(t, qty, d, px=100.0):
    return {"action": "buy_shares", "ticker": t, "qty": qty, "price_per_share": px,
            "execution_total": px * qty, "stock_price": px, "date": f"{d.isoformat()}T15:00:00Z"}


def _prog(st, tickers=("IWM", "SPYM"), groups=None):
    a = ach.achievements(st, tickers=list(tickers), per_block_monthly={t: 400.0 for t in tickers},
                         gross_target=7444.44, today=TODAY)
    return ip.progression(st, achievements=a, tickers=list(tickers), groups=groups, today=TODAY)


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


def test_level_curve():
    assert ip.level_for(0)["level"] == 1 and ip.level_for(0)["title"] == "Paycheck Player"
    assert ip.level_for(499)["level"] == 1 and ip.level_for(500)["level"] == 2
    l5 = ip.level_for(250 * 4 * 5)
    assert l5["level"] == 5 and l5["title"] == "Block Builder" and l5["progress_pct"] == 0.0


def test_xp_comes_from_saving_building_and_income():
    d = TODAY - timedelta(days=40)
    st = _st([_buy("IWM", 100, d, 220),
              {"action": "contribution", "ticker": "", "amount": 1000.0, "id": "c1",
               "date": f"{d.isoformat()}T12:00:00Z"},
              {"action": "dividend_income", "ticker": "IWM", "amount": 60.0, "per_share": 0.6, "shares": 100,
               "pay_date": d.isoformat(), "date": f"{d.isoformat()}T15:00:00Z"}])
    p = _prog(st)
    src = {l["source"]: l["xp"] for l in p["xp_lines"]}
    assert src["block"] == 500 and src["first_fund_block"] == 250
    assert src["contributions"] == 100 and src["dividends"] == 120


def test_selling_never_earns_xp():
    d = TODAY - timedelta(days=40)
    base = [_buy("IWM", 100, d, 220)]
    a = _prog(_st(base))["xp"]
    sold = base + [{"action": "sell_shares", "ticker": "IWM", "qty": 100, "price_per_share": 260.0,
                    "execution_total": 26000.0, "date": f"{(d + timedelta(days=5)).isoformat()}T15:00:00Z"}]
    assert _prog(_st(sold))["xp"] <= a                       # a big gain still earns nothing
    assert "selling" in ip.progression(_st(base), achievements={"achievements": []},
                                       tickers=["IWM"])["rules"]["never_rewarded"]


def test_replay_is_identical():
    st = _st([_buy("IWM", 100, TODAY - timedelta(days=40), 220)])
    assert _prog(st) == _prog(st)


def test_weekly_quests_track_this_week():
    wk = TODAY - timedelta(days=TODAY.weekday())
    st = _st([_buy("SPYM", 20, wk, 75),
              {"action": "contribution", "ticker": "", "amount": 500.0, "id": "c1",
               "date": f"{wk.isoformat()}T12:00:00Z"}])
    q = {x["id"]: x["done"] for x in _prog(st)["quests"]}
    assert q == {"payday": True, "builder": True, "collector": False}   # no calls yet -> no 'steady'


def test_payday_quest_only_in_payday_weeks():
    assert ip._has_payday(date(2026, 12, 14))              # holds the 15th
    assert ip._has_payday(date(2026, 11, 30))              # month-end
    assert not ip._has_payday(date(2026, 12, 7))


def test_past_quests_become_bonus_xp():
    wk_pay = date(2026, 11, 9)                       # the week of the 15th (a payday week)
    st = _st([_buy("SPYM", 10, wk_pay + timedelta(days=1), 75)])
    src = {l["source"]: l["xp"] for l in _prog(st)["xp_lines"]}
    assert src["quests"] == 75                       # Builder that week; quiet weeks add nothing


def test_badges_show_progress_and_the_trifecta():
    groups = [{"key": "sp500", "funds": [{"ticker": "SPYM"}]}, {"key": "ndx", "funds": [{"ticker": "QQQM"}]},
              {"key": "r2k", "funds": [{"ticker": "IWM"}]}]
    st = _st([_buy("SPYM", 100, TODAY - timedelta(days=60), 75),
              _buy("IWM", 100, TODAY - timedelta(days=30), 220)])
    b = {x["id"]: x for x in _prog(st, tickers=("SPYM", "IWM", "QQQM"), groups=groups)["badges"]}
    assert b["blocks_1"]["unlocked"] and not b["blocks_5"]["unlocked"]
    assert (b["blocks_5"]["progress"], b["blocks_5"]["target"]) == (2, 5)
    assert b["trifecta"]["progress"] == 2 and not b["trifecta"]["unlocked"]


def test_game_view_carries_progression(isolated_state, monkeypatch):
    import app as app_module
    import data_handler
    import fund_deck
    deed = {"ticker": "IWM", "price": 220.0, "weeklies": True, "dividend_per_block_month": 22.0,
            "deal_pct": 0.0, "rent": {"yellow": {"weekly": {"calls_per_block_week": 100.0}}}}
    monkeypatch.setattr(fund_deck, "deck", lambda state=None, warm=True: {
        "sets": [{"deeds": [deed]}], "default_depth": "yellow", "regime": "yellow", "swaps": {}})
    monkeypatch.setattr(data_handler, "latest_quote", lambda t: {"price": 220.0})
    monkeypatch.setattr(data_handler, "get_daily", lambda t, force=False: None)
    st = log.load_state()
    st["executions"] = [_buy("IWM", 100, TODAY - timedelta(days=10), 210)]
    log.recompute_derived(st)
    log.save_state(st)
    g = app_module.app.test_client().get("/api/index/game").get_json()
    assert g["progression"]["level"] >= 2 and g["progression"]["badges"]


def test_only_index_fund_income_earns_xp():
    d = TODAY - timedelta(days=40)
    base = [_buy("IWM", 100, d, 220)]
    a = _prog(_st(base))["xp"]
    other = base + [{"action": "close_short", "ticker": "AVGO", "contracts": 1, "net_juice_total": 900.0,
                     "date": f"{d.isoformat()}T16:00:00Z"}]
    assert _prog(_st(other))["xp"] == a                     # a single stock's calls don't count
    mine = base + [{"action": "close_short", "ticker": "IWM", "contracts": 1, "net_juice_total": 90.0,
                    "date": f"{d.isoformat()}T16:00:00Z"}]
    assert _prog(_st(mine))["xp"] >= a + 90


# --- paydays (15th + 30th) and work bonuses ----------------------------------------------
def test_payday_dates_15th_and_30th_shifted_off_weekends():
    assert ip.payday_dates(2026, 12) == [date(2026, 12, 15), date(2026, 12, 30)]
    assert ip.payday_dates(2027, 2) == [date(2027, 2, 15), date(2027, 2, 26)]      # Feb 28 is a Sunday
    assert ip.payday_dates(2026, 8) == [date(2026, 8, 14), date(2026, 8, 28)]      # 15th Sat, 30th Sun
    assert ip.payday_dates(2026, 3)[1] == date(2026, 3, 30)                        # the 30th, not the 31st


def test_bonus_put_to_work_earns_xp_and_a_badge():
    d = TODAY - timedelta(days=60)
    bonus = {"action": "contribution", "ticker": "", "amount": 5000.0, "id": "b1", "kind": "bonus",
             "date": f"{d.isoformat()}T12:00:00Z"}
    idle = _prog(_st([bonus]))
    worked = _prog(_st([bonus, _buy("IWM", 20, d + timedelta(days=5), 220)]))
    late = _prog(_st([bonus, _buy("IWM", 20, d + timedelta(days=30), 220)]))
    assert worked["bonuses_put_to_work"] == 1 and idle["bonuses_put_to_work"] == 0
    assert late["bonuses_put_to_work"] == 0                                         # outside 2 weeks
    assert {l["source"] for l in worked["xp_lines"]} >= {"bonus_to_work"}
    assert next(b for b in worked["badges"] if b["id"] == "bonus_1")["unlocked"]


def test_recent_bonus_is_reported():
    d = TODAY - timedelta(days=3)
    p = _prog(_st([{"action": "contribution", "ticker": "", "amount": 4000.0, "id": "b1", "kind": "bonus",
                    "date": f"{d.isoformat()}T12:00:00Z"}]))
    assert p["recent_bonus"] == d.isoformat()


# --- The CSP flywheel is part of the game ---------------------------------------------
def _put(t, d, strike, prem, contracts=1, exp=None, pid=None, **kw):
    exp = exp or (d + timedelta(days=4))
    return {"action": "put_opened", "ticker": t, "id": pid or f"p-{t}-{d}", "strike": strike,
            "expiration": exp.isoformat(), "contracts": contracts, "premium_total": prem,
            "commission": 0.65 * contracts, "strategy": "csp_flywheel",
            "date": f"{d.isoformat()}T15:00:00Z", **kw}


def _assigned(t, d, strike, exp, shares=100):
    return {"action": "put_assigned", "ticker": t, "id": f"a-{t}-{d}", "strike": strike,
            "expiration": exp.isoformat(), "shares_received": shares, "assignment_date": d.isoformat(),
            "strategy": "csp_flywheel", "date": f"{d.isoformat()}T15:00:00Z"}


def test_put_premium_and_assignment_earn_xp_and_put_badges():
    d = date(2026, 11, 2)
    exp = date(2026, 11, 6)
    st = _st([_put("IWM", d, 210.0, 300.65, exp=exp), _assigned("IWM", exp, 210.0, exp)])
    p = _prog(st)
    src = {l["source"]: l["xp"] for l in p["xp_lines"]}
    assert src["put_income"] == 300                  # $300.65 − $0.65 fees
    assert src["put_assigned"] == 100
    assert src["block"] == 500                       # the 100 shares it delivered are a block
    b = {x["id"]: x for x in p["badges"]}
    assert b["assigned_1"]["unlocked"] and not b["assigned_5"]["unlocked"]
    assert b["puts_500"]["progress"] == 300 and not b["puts_500"]["unlocked"]
    assert p["puts"] == {"income": 300.0, "assigned": 1, "working_streak": 0}


def test_seed_quest_appears_once_you_sell_puts_and_tracks_a_working_put():
    wk = TODAY - timedelta(days=TODAY.weekday())
    q = {x["id"] for x in _prog(_st([_buy("SPYM", 20, wk, 75)]))["quests"]}
    assert "seed" not in q                           # never sold a put -> no Seed bed quest
    # A put sold three weeks ago and still open keeps this week's quest done.
    st = _st([_put("IWM", wk - timedelta(weeks=3), 210.0, 150.0, exp=wk + timedelta(days=4))])
    p = _prog(st)
    q = {x["id"]: x["done"] for x in p["quests"]}
    assert q["seed"] is True
    assert p["puts"]["working_streak"] == 4
    src = {l["source"]: l["xp"] for l in p["xp_lines"]}
    # Three past weeks of Seed bed (+50 each) plus Collector the week it was sold (+50).
    assert src["quests"] == 3 * 50 + 50


def test_collector_counts_put_income():
    wk = TODAY - timedelta(days=TODAY.weekday())
    q = {x["id"]: x["done"] for x in _prog(_st([_put("IWM", wk, 210.0, 150.0)]))["quests"]}
    assert q["collector"] is True and q["seed"] is True


def test_put_achievements_and_board_marks_blocks_a_put_delivered():
    import game
    d = date(2026, 11, 2)
    exp = date(2026, 11, 6)
    st = _st([_put("IWM", d, 210.0, 300.0, exp=exp), _assigned("IWM", exp, 210.0, exp),
              _put("IWM", date(2026, 11, 23), 205.0, 120.0, contracts=2)])
    a = ach.achievements(st, tickers=["IWM"], per_block_monthly={"IWM": 400.0},
                         gross_target=7444.44, today=TODAY)
    ids = [x["id"] for x in a["achievements"]]
    assert "first_put" in ids and any(i.startswith("assigned_IWM_2026-11-06") for i in ids)
    funds = {"IWM": {"blocks_owned": 1, "monthly_per_block": 400.0}}
    b = game.board(st, funds=funds, next_block={"target": "IWM", "shares_to_go": 100},
                   blocks_needed=5, gross_target=7444.44, colors={})
    assert b["spaces"][0]["via_put"] is True and b["via_put"] == 1
    assert b["spaces"][1]["kind"] == "current" and b["spaces"][1]["put_contracts"] == 2
