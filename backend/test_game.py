"""Index-accumulation Step 7: the game screen — achievements (replayed, never
stored), the Rat Race rule, the income statement and the decision cards."""
import os
import tempfile
from datetime import date, timedelta

import pytest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="cfm-test-"))
os.environ.setdefault("CFM_ALERTS_SCHEDULER", "0")
os.environ.setdefault("CFM_SKIP_STARTUP_CHECK", "1")

import config  # noqa: E402
import game  # noqa: E402
import index_achievements as ach  # noqa: E402
import index_income  # noqa: E402
import logging_handler as log  # noqa: E402

TODAY = date(2026, 11, 30)


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    return tmp_path


def _buy(t, qty, d, px=100.0, eid=None):
    e = {"action": "buy_shares", "ticker": t, "qty": qty, "price_per_share": px,
         "execution_total": px * qty, "stock_price": px, "date": f"{d.isoformat()}T15:00:00Z"}
    if eid:
        e["id"] = eid
    return e


def _st(execs):
    st = log.load_state()
    st["executions"] = execs
    log.recompute_derived(st)
    return st


# --- achievements: replayed, deterministic, revocable --------------------------------
def test_block_achievements_and_replay_is_identical():
    st = _st([_buy("SPYM", 100, date(2026, 3, 2), 70), _buy("SPYM", 100, date(2026, 6, 1), 72),
              _buy("IWM", 100, date(2026, 9, 1), 215)])
    kw = dict(tickers=["SPYM", "IWM"], per_block_monthly={"SPYM": 130.0, "IWM": 470.0},
              gross_target=7444.44, today=TODAY)
    a = ach.achievements(st, **kw)
    ids = [x["id"] for x in a["achievements"]]
    assert ids[:2] == ["first_block", "first_SPYM"]
    assert "block_2" in ids and "block_3" in ids and "first_IWM" in ids
    assert a["blocks_total"] == 3
    assert ach.achievements(st, **kw) == a                       # replay twice -> identical
    assert "achievements" not in st.get("metadata", {})           # never stored


def test_compensating_correction_revokes_an_achievement():
    execs = [_buy("SPYM", 100, date(2026, 3, 2), 70), _buy("SPYM", 100, date(2026, 6, 1), 72, eid="b2")]
    kw = dict(tickers=["SPYM"], per_block_monthly={"SPYM": 130.0}, gross_target=7444.44, today=TODAY)
    assert "block_2" in [x["id"] for x in ach.achievements(_st(execs), **kw)["achievements"]]
    # The second fill was really 10 shares: an appended correction, nothing deleted.
    corrected = execs + [{"action": "txn_correction", "corrects": "b2", "changes": {"qty": 10},
                          "date": "2026-11-29T12:00:00Z"}]
    ids = [x["id"] for x in ach.achievements(_st(corrected), **kw)["achievements"]]
    assert "block_2" not in ids and "first_block" in ids


def test_milestones_use_conservative_month_end_passive():
    st = _st([_buy("IWM", 500, date(2026, 6, 1), 220)])                 # 5 blocks
    a = ach.achievements(st, tickers=["IWM"], per_block_monthly={"IWM": 470.0},
                         gross_target=7444.44, today=TODAY)
    ids = [x["id"] for x in a["achievements"]]
    assert "half_nut" in ids                                             # 5 x 470 = 2,350 >= 2,150
    assert "quit_safe" not in ids


# --- Out of the Rat Race --------------------------------------------------------------
def _months(vals, current=None):
    rows = [{"month": f"2026-{i + 1:02d}", "passive": v, "complete": True} for i, v in enumerate(vals)]
    if current is not None:
        rows.append({"month": "2026-12", "passive": current, "complete": False})
    return rows


def test_rat_race_needs_three_consecutive_completed_months():
    t = 7444.44
    assert ach.rat_race(_months([8000, 8000]), t)["unlocked"] is False           # 2 -> not yet
    assert ach.rat_race(_months([8000, 8000, 8000]), t)["unlocked"] is True       # 3 -> unlocked
    r = ach.rat_race(_months([8000, 8000, 7000, 8000, 8000]), t)                  # a dip resets
    assert r["unlocked"] is False and r["run"] == 2
    # The month in progress never counts.
    assert ach.rat_race(_months([8000, 8000], current=9000), t)["unlocked"] is False


def test_rat_race_unlock_appears_in_achievements():
    st = _st([_buy("IWM", 1600, date(2026, 6, 1), 220)])                # 16 blocks x 470 = 7,520
    a = ach.achievements(st, tickers=["IWM"], per_block_monthly={"IWM": 470.0},
                         gross_target=7444.44, today=TODAY)
    assert a["rat_race"]["unlocked"] is True
    assert "rat_race" in [x["id"] for x in a["achievements"]]


# --- streaks --------------------------------------------------------------------------
def test_credit_roll_streak():
    st = {"roll_ledger": {"rolls": [
        {"date": "2026-11-27", "net": 40.0}, {"date": "2026-11-20", "net": 15.0},
        {"date": "2026-11-13", "net": -10.0}]}, "executions": []}
    assert ach.streaks(st, TODAY)["credit_roll_weeks"] == 2


# --- income statement -----------------------------------------------------------------
def test_income_statement_weekly_monthly_and_yields():
    d = date(2026, 11, 24)
    st = _st([_buy("IWM", 100, date(2026, 10, 1), 200),
              {"action": "close_short", "ticker": "IWM", "contracts": 1, "net_juice_total": 150.0,
               "stock_price": 220, "date": f"{d.isoformat()}T15:00:00Z"},
              {"action": "dividend_income", "ticker": "IWM", "amount": 60.0, "shares": 100, "per_share": 0.6,
               "pay_date": "2026-11-25", "ex_date": "2026-11-20", "date": "2026-11-25T15:00:00Z"},
              {"action": "close_short", "ticker": "AAPL", "contracts": 1, "net_juice_total": 999.0,
               "date": f"{d.isoformat()}T15:00:00Z"},
              {"action": "contribution", "ticker": "", "amount": 1000.0, "id": "c1",
               "date": "2026-11-26T12:00:00Z"}])
    s = index_income.statement(st, ["IWM"], TODAY)
    wk = next(r for r in s["weeks"] if r["period"] == "2026-W48")
    assert (wk["calls"], wk["dividends"], wk["income"], wk["contributions"]) == (150.0, 60.0, 210.0, 1000.0)
    assert wk["cost_basis"] == 20000.0 and wk["market_value"] == 22000.0
    assert wk["yield_on_cost_pct"] == round(210 * 365 / 7 / 20000 * 100, 2)
    mo = next(r for r in s["months"] if r["period"] == "2026-11")
    assert mo["income"] == 210.0 and mo["yield_on_value_pct"] == round(210 * 12 / 22000 * 100, 2)


# --- decision cards -------------------------------------------------------------------
def _metrics(price=75.0, shares_to_go=60):
    return {"next_block": {"target": "SPYM", "reason": "Finishing the SPYM block.", "stage": "rotation",
                           "shares_to_go": shares_to_go},
            "funds": {"SPYM": {"price": price}},
            "allocation": {"deals": [{"ticker": "IWM", "pct_off": 12.0, "text": "IWM deal: block is 12% off"}]}}


def test_exdiv_watch_card_a_week_out():
    w = {"level": "watch", "ex_date": "2026-12-11", "eve": "2026-12-10", "trading_days": 6,
         "dividend": 0.8, "extrinsic_at_eve": 0.3, "intrinsic": 4.0, "source": "estimated"}
    leg = {"ticker": "IWM", "strike": 210.0, "expiration": "2026-12-18", "due": False, "action": "hold",
           "due_reasons": [], "flags": [], "ex_dividend": None, "ex_dividend_watch": w}
    cards = game.decision_cards(metrics=_metrics(), advice={"legs": [leg]}, swaps={"opportunities": []},
                                achievements={"achievements": []}, spendable=0.0, light_change=None,
                                today=TODAY)
    c = next(c for c in cards if c["id"].startswith("exdiv-watch-"))
    assert c["title"] == "IWM 210.0 call: ex-dividend 2026-12-11 ahead" and not c["urgent"]
    assert "before 2026-12-10" in c["body"] and "estimated from its history" in c["body"]
    assert c["cta"]["type"] == "roll"


def test_cards_never_act_and_size_the_buy_to_cash_and_the_block():
    leg = {"ticker": "QQQ", "strike": 600.0, "expiration": "2026-12-01", "due": True, "action": "roll",
           "due_reasons": ["1 day(s) to expiry"], "flags": [], "ex_dividend": None,
           "choice": {"strike": 605.0, "dte": 7, "net": -120.0}}
    cards = game.decision_cards(metrics=_metrics(), advice={"legs": [leg]},
                                swaps={"opportunities": []},
                                achievements={"achievements": [{"id": "first_block", "title": "First block!",
                                                                "date": "2026-11-28", "detail": "x"}]},
                                spendable=3000.0, light_change=None, today=TODAY)
    kinds = [c["kind"] for c in cards]
    assert kinds == ["roll", "accumulate", "deal", "celebrate"]
    buy = cards[1]
    assert buy["title"] == "Buy 40 SPYM shares"                      # $3,000 / $75, under 60 to go
    assert all(c["cta"] is None or c["cta"]["type"] in ("ticket", "roll", "tab") for c in cards)


def test_no_accumulate_card_without_spendable_cash():
    cards = game.decision_cards(metrics=_metrics(), advice={"legs": []}, swaps={},
                                achievements={"achievements": []}, spendable=50.0,
                                light_change=None, today=TODAY)
    assert "accumulate" not in [c["kind"] for c in cards]


def test_game_view_smoke(isolated_state, monkeypatch):
    import app as app_module
    import data_handler
    import fund_deck
    deed = {"ticker": "IWM", "price": 220.0, "weeklies": True, "dividend_per_block_month": 22.0,
            "deal_pct": 3.0, "rent": {"yellow": {"weekly": {"calls_per_block_week": 100.0}}}}
    monkeypatch.setattr(fund_deck, "deck", lambda state=None, warm=True: {
        "sets": [{"deeds": [deed]}], "default_depth": "yellow", "regime": "yellow", "swaps": {}})
    monkeypatch.setattr(data_handler, "latest_quote", lambda t: {"price": 220.0})
    monkeypatch.setattr(data_handler, "get_daily", lambda t, force=False: None)
    st = log.load_state()
    st["executions"] = [_buy("IWM", 250, TODAY - timedelta(days=40), 210)]
    log.recompute_derived(st)
    log.save_state(st)
    r = app_module.app.test_client().get("/api/index/game")
    assert r.status_code == 200, r.get_json()
    g = r.get_json()
    assert g["freedom"]["blocks_owned"] == 2
    assert len(g["block_cards"]) == 2 and g["block_cards"][0]["call"] is None
    assert g["income"]["weeks"] and g["achievements"]["achievements"][0]["id"] == "first_block"
    fp = g["feeding"]
    assert fp and fp["funds"][0]["ticker"] == "IWM" and fp["checklist"] and fp["rules"]


def test_game_modules_are_never_imported_by_the_decision_path():
    here = os.path.dirname(__file__)
    for mod in ("recommendation_engine.py", "recommendation_runner.py", "executor.py",
                "recommendation_auto_execute.py", "autopilot.py", "alerts.py"):
        with open(os.path.join(here, mod)) as f:
            src = f.read()
        # An IMPORT is what would give a display module a say in a decision — match
        # import statements (a strategy tag string like "csp_flywheel" is fine).
        import re
        for name in ("game", "index_achievements", "index_income", "index_sync", "index_forecast",
                     "csp_flywheel", "csp_autoroll", "csp_outcomes", "index_scoreboard", "csp_shadow",
                     "index_recap", "call_ticket", "flywheel_nudges"):
            assert not re.search(rf"^\s*(import|from)\s+{name}\b", src, re.M), (mod, name)
            assert not re.search(rf"^\s*import\s+[\w ,]*\b{name}\b", src, re.M), (mod, name)


# --- the board path ---------------------------------------------------------------------
def _board_case():
    st = _st([_buy("SPYM", 100, date(2026, 3, 2), 70), _buy("IWM", 100, date(2026, 6, 1), 215),
              _buy("SPYM", 100, date(2026, 9, 1), 74), _buy("IWM", 40, date(2026, 11, 2), 220)])
    funds = {"SPYM": {"blocks_owned": 2, "monthly_per_block": 130.0},
             "IWM": {"blocks_owned": 1, "monthly_per_block": 470.0}}
    nb = {"target": "IWM", "shares_to_go": 60}
    return st, funds, nb


def test_board_owned_spaces_in_completion_order_then_token_then_future():
    st, funds, nb = _board_case()
    b = game.board(st, funds=funds, next_block=nb, blocks_needed=20, gross_target=7444.44,
                   colors={"SPYM": "blue", "IWM": "green"})
    sp = b["spaces"]
    assert b["total"] == 20 and b["owned"] == 3 and len(sp) == 20
    assert [(s["kind"], s["ticker"]) for s in sp[:4]] == [
        ("owned", "SPYM"), ("owned", "IWM"), ("owned", "SPYM"), ("current", "IWM")]
    assert sp[3]["progress"] == 40 and sp[0]["color"] == "blue" and sp[1]["color"] == "green"
    assert all(s["kind"] == "future" for s in sp[4:])


def test_board_milestones_land_where_passive_crosses_each_line():
    st, funds, nb = _board_case()
    b = game.board(st, funds=funds, next_block=nb, blocks_needed=20, gross_target=7444.44, colors={})
    where = {m["name"]: s["index"] for s in b["spaces"] for m in s["milestones"]}
    # 130 + 470 + 130 = 730 after 3 owned; each future IWM block adds 470.
    assert where["Half-nut"] == 3 + 4          # 730 + 4*470 = 2,610 >= 2,150 (3 blocks: 2,140)
    assert where["Freedom"] == 3 + 15          # 730 + 15*470 = 7,780 >= 7,444
    assert where["Quit-safe"] == 3 + 15        # same space clears 7,500 too
    assert sum(len(s["milestones"]) for s in b["spaces"]) == 3


def test_board_without_income_data_still_shows_owned_and_the_token():
    st, funds, nb = _board_case()
    b = game.board(st, funds=funds, next_block=nb, blocks_needed=None, gross_target=None, colors={})
    assert b["total"] == 4 and b["spaces"][-1]["kind"] == "current"


def test_board_is_capped():
    st, funds, nb = _board_case()
    b = game.board(st, funds=funds, next_block=nb, blocks_needed=500, gross_target=7444.44, colors={})
    assert b["total"] == game.MAX_BOARD_SPACES and b["truncated"] is True


# --- board special spaces ---------------------------------------------------------------
def test_special_space_pattern():
    import index_progression as ip
    assert [n for n in range(1, 16) if ip.special_kinds(n)] == [3, 5, 6, 9, 10, 12, 15]
    assert ip.special_kinds(15) == ["payday", "dividend"] and ip.special_kinds(0) == []


def test_special_spaces_collect_only_when_real_money_built_the_block():
    import index_progression as ip
    d = date(2026, 6, 1)
    dates = {"payday": [d - timedelta(days=10)], "dividend": [d - timedelta(days=120)]}
    assert ip.special_status("payday", d, dates) == "collected"            # paycheck 10 days before
    assert ip.special_status("payday", d + timedelta(days=10), dates) == "missed"   # 20 days -> missed
    assert ip.special_status("dividend", d, dates) == "missed"             # 120 days > one quarter
    assert ip.special_status("dividend", d - timedelta(days=40), dates) == "collected"


def test_board_marks_specials_collected_missed_and_ahead():
    st = _st([_buy("SPYM", 100, date(2026, 3, 2), 70), _buy("SPYM", 100, date(2026, 4, 1), 71),
              {"action": "contribution", "ticker": "", "amount": 7200.0, "id": "c1",
               "date": "2026-04-25T12:00:00Z"},
              _buy("SPYM", 100, date(2026, 5, 1), 72),                    # block 3: payday collected
              _buy("SPYM", 200, date(2026, 8, 3), 73)])                   # blocks 4-5: block 5 dividend missed
    funds = {"SPYM": {"blocks_owned": 5, "monthly_per_block": 130.0}}
    b = game.board(st, funds=funds, next_block={"target": "SPYM", "shares_to_go": 100},
                   blocks_needed=12, gross_target=7444.44, colors={})
    sp = {s["index"]: s["specials"] for s in b["spaces"] if s["specials"]}
    assert sp[3] == [{"kind": "payday", "status": "collected", "xp": 150}]
    assert sp[5] == [{"kind": "dividend", "status": "missed", "xp": 250}]
    assert sp[6] == [{"kind": "payday", "status": "in_play", "xp": 150}]   # the token's space
    assert sp[9][0]["status"] == "ahead" and sp[10][0]["kind"] == "dividend"
    assert b["special_rules"]["payday_every"] == 3


def test_collected_specials_add_xp_and_missed_ones_dont():
    import index_achievements as ach_mod
    import index_progression as ip
    base = [_buy("SPYM", 100, date(2026, 3, 2), 70), _buy("SPYM", 100, date(2026, 4, 1), 71)]
    with_pay = base + [{"action": "contribution", "ticker": "", "amount": 7200.0, "id": "c1",
                        "date": "2026-04-25T12:00:00Z"}, _buy("SPYM", 100, date(2026, 5, 1), 72)]
    no_pay = base + [_buy("SPYM", 100, date(2026, 5, 1), 72)]

    def xp_lines(execs):
        st = _st(execs)
        a = ach_mod.achievements(st, tickers=["SPYM"], per_block_monthly={"SPYM": 130.0},
                                 gross_target=7444.44, today=TODAY)
        return {l["source"]: l["xp"] for l in ip.progression(st, achievements=a, tickers=["SPYM"],
                                                              today=TODAY)["xp_lines"]}
    assert xp_lines(with_pay).get("payday_space") == 150
    assert "payday_space" not in xp_lines(no_pay)


def test_bonus_round_card():
    m = _metrics(price=75.0, shares_to_go=60)
    cards = game.decision_cards(metrics=m, advice={"legs": []}, swaps={}, achievements={"achievements": []},
                                spendable=None, light_change=None, today=TODAY,
                                bonus={"date": "2026-11-28", "amount": 6000.0})
    b = next(c for c in cards if c["kind"] == "bonus")
    assert "80 SPYM shares" in b["body"] and "finish the block (60 to go) with 20 toward the next" in b["body"]
    assert b["cta"]["type"] == "ticket"


def test_bonus_round_card_counts_only_what_is_left_after_the_reserve():
    m = _metrics(price=75.0, shares_to_go=60)
    cards = game.decision_cards(metrics=m, advice={"legs": []}, swaps={}, achievements={"achievements": []},
                                spendable=None, light_change=None, today=TODAY,
                                bonus={"date": "2026-11-28", "amount": 6000.0, "reserve_topup": 3750.0})
    b = next(c for c in cards if c["kind"] == "bonus")
    assert "$3,750 of it topped up the call reserve first, leaving $2,250" in b["body"]
    assert "about 30 SPYM shares" in b["body"] and "30 short of finishing" in b["body"]


# --- the Option Field ---------------------------------------------------------------------
def _field(advice_legs, coverage=None, blocks=4, legs=None):
    funds = {"IWM": {"blocks_owned": blocks}}
    legs = legs if legs is not None else [
        {"strike": 222.0, "contracts": 1, "expiration": "2026-12-04", "entry_extrinsic_per_share": 1.5},
        {"strike": 218.0, "contracts": 1, "expiration": "2026-12-04", "entry_extrinsic_per_share": 2.0},
        {"strike": 216.0, "contracts": 1, "expiration": "2026-12-04", "entry_extrinsic_per_share": 1.0}]
    return game.option_field(funds=funds, legs_by_ticker={"IWM": legs},
                             advice={"legs": advice_legs, "coverage": coverage or []},
                             harvest_this_week=120.0, harvest_streak=3)


def _adv(strike, **kw):
    return {"ticker": "IWM", "strike": strike, "expiration": "2026-12-04", "due": False,
            "action": "hold", "captured_pct": 10.0, "ex_dividend": None, **kw}


def test_field_crop_stages_and_statuses():
    f = _field([_adv(222.0, captured_pct=60.0),
                _adv(218.0, due=True, action="roll", captured_pct=85.0, due_reasons=["85% captured"]),
                _adv(216.0, due=True, action="escalate", captured_pct=100.0)])
    st = [p["status"] for p in f["plots"]]
    assert st == ["grain", "ready", "storm", "empty"]                 # 4th block has no call
    grain = f["plots"][0]
    assert grain["crop_value"] == 150.0 and grain["grown"] == 90.0    # 60% of $150
    assert f["harvest_this_week"] == 120.0 and f["harvest_streak_weeks"] == 3
    assert f["counts"] == {"grain": 1, "ready": 1, "storm": 1, "empty": 1}


def test_field_sprout_leafy_and_frost():
    legs = [{"strike": 222.0, "contracts": 1, "expiration": "2026-12-04", "entry_extrinsic_per_share": 1.0},
            {"strike": 218.0, "contracts": 1, "expiration": "2026-12-04", "entry_extrinsic_per_share": 1.0},
            {"strike": 216.0, "contracts": 1, "expiration": "2026-12-04", "entry_extrinsic_per_share": 1.0}]
    f = _field([_adv(222.0, captured_pct=5.0), _adv(218.0, captured_pct=30.0),
                _adv(216.0, due=True, action="roll", ex_dividend={"ex_date": "2026-12-03"})],
               blocks=3, legs=legs)
    assert [p["status"] for p in f["plots"]] == ["sprout", "leafy", "frost"]


def test_field_resting_blocks_follow_the_coverage_rule():
    f = _field([_adv(222.0)], coverage=[{"ticker": "IWM", "suggested_calls": 2}], blocks=4,
               legs=[{"strike": 222.0, "contracts": 1, "expiration": "2026-12-04",
                      "entry_extrinsic_per_share": 1.0}])
    assert [p["status"] for p in f["plots"]] == ["sprout", "empty", "resting", "resting"]


def test_harvest_streak():
    weeks = {"2026-W48": 50.0, "2026-W47": 80.0, "2026-W45": 10.0}
    assert game.harvest_streak(weeks, TODAY) == 2                     # Nov 30 week has none yet
    assert game.harvest_streak({**weeks, "2026-W49": 5.0}, TODAY) == 3


def _stages(**kw):
    base = dict(cash=60000.0, reserve=1000.0, spendable=59000.0, fund="IWM", fund_price=220.0,
                camps=[], pending_assignments=[], early_watch={}, working_entries=[],
                funds={"IWM": {"blocks_owned": 3}}, light="yellow",
                field={"harvest_this_week": 42.0, "plots": [
                    {"ticker": "IWM", "block": 1, "status": "ready", "strike": 230, "captured_pct": 85},
                    {"ticker": "IWM", "block": 2, "status": "leafy", "strike": 232, "captured_pct": 45},
                    {"ticker": "IWM", "block": 3, "status": "empty"}]})
    base.update(kw)
    return game.flywheel_stages(**base)


def test_flywheel_stages_show_each_stage_and_where_to_act():
    f = _stages()
    c, p, b, k = (f["stages"][x] for x in ("cash", "puts", "blocks", "calls"))
    assert c["contracts"] == 2 and c["cash_per_contract"] == 22000.0       # what $59,000 secures
    assert c["action"] == {"label": "Sell 2 IWM puts", "target": "seedbed"}
    big = _stages(spendable=500000.0)["stages"]["cash"]
    assert big["contracts"] == 22 and big["action"]["label"] == "Sell 22 IWM puts"   # no cap
    assert p["contracts"] == 0 and p["action"] is None
    assert (b["owned"], b["uncovered"]) == (3, 1) and b["action"]["label"] == "Sell 1 first call"
    assert (k["working"], k["ready"], k["avg_captured_pct"]) == (2, 1, 65.0)
    assert k["action"]["label"] == "Roll 1 call" and k["harvest_this_week"] == 42.0
    assert f["actions"] == 3


def test_flywheel_stages_open_put_short_cash_and_assignment():
    camp = {"ticker": "IWM", "status": "open",
            "open_put": {"strike": 220.0, "expiration": "2026-12-11", "contracts": 1, "premium": 210.0}}
    f = _stages(camps=[camp], pending_assignments=[{"ticker": "IWM"}])
    c, p = f["stages"]["cash"], f["stages"]["puts"]
    # 1 open, no cap: the cash card offers more IWM puts with what's free.
    assert c["action"] == {"label": "Add 2 IWM puts", "target": "seedbed"}
    assert (c["held"], c["contracts"]) == (1, 2) and "1 IWM contract working" in c["note"]
    assert (p["contracts"], p["collateral"], p["premium"]) == (1, 22000.0, 210.0)
    assert p["action"]["label"] == "Confirm IWM assignment"
    short = _stages(spendable=5000.0)["stages"]["cash"]
    assert short["contracts"] == 0 and short["short_by"] == 17000.0 and short["action"] is None


def test_flywheel_cash_stage_spreads_leftover_cash_across_funds():
    funds = {"IWM": {"blocks_owned": 3, "price": 220.0}, "SPY": {"price": 600.0},
             "XLF": {"price": 50.0}, "DIA": {"price": 100.0}}
    f = _stages(spendable=30000.0, funds=funds, order=["IWM", "SPY", "DIA", "XLF"])
    c = f["stages"]["cash"]
    # IWM takes $22,000 (all it can); SPY needs $60,000; DIA $8,000 short; XLF takes 1.
    assert [(s["fund"], s["contracts"]) for s in c["spread"]] == [("XLF", 1)]
    assert c["action"]["label"] == "Sell 1 IWM + 1 XLF puts"
    camp = {"ticker": "IWM", "status": "open",
            "open_put": {"strike": 220.0, "expiration": "2026-12-11", "contracts": 1, "premium": 210.0}}
    w = _stages(spendable=12000.0, camps=[camp], funds=funds, order=["IWM", "DIA", "XLF"])["stages"]["cash"]
    assert "more adds another contract" in w["note"] and w["action"]["label"] == "Sell 1 DIA put"
    # Room on IWM and the cash for it: IWM's second contract comes before the spread.
    a = _stages(spendable=40000.0, camps=[camp], funds=funds, order=["IWM", "DIA", "XLF"])["stages"]["cash"]
    assert a["action"]["label"] == "Add 1 IWM + 1 DIA + 1 XLF puts"
    assert [(s["fund"], s["contracts"]) for s in a["spread"]] == [("DIA", 1), ("XLF", 1)]
    assert _stages(spendable=5000.0, funds=funds, order=["XLF"])["stages"]["cash"]["spread"] == []
    # No limit on how many funds: $7,500 left after IWM reaches four more funds.
    many = {"IWM": {"price": 220.0}, "A": {"price": 40.0}, "B": {"price": 20.0},
            "C": {"price": 10.0}, "D": {"price": 5.0}}
    m = _stages(spendable=22000.0 + 7500.0, funds=many, order=["IWM", "A", "B", "C", "D"])["stages"]["cash"]
    assert [(x["fund"], x["contracts"]) for x in m["spread"]] == [("A", 1), ("B", 1), ("C", 1), ("D", 1)]
    assert m["action"]["label"] == "Sell 1 IWM + 1 A + 1 B + 1 C + 1 D puts"


def test_flywheel_stages_count_every_open_put_on_a_fund():
    camp = {"ticker": "IWM", "status": "open",
            "open_put": {"strike": 220.0, "expiration": "2026-12-11", "contracts": 1, "premium": 210.0},
            "open_puts": [{"strike": 220.0, "expiration": "2026-12-11", "contracts": 1, "premium": 210.0},
                          {"strike": 218.0, "expiration": "2026-12-18", "contracts": 1, "premium": 190.0}]}
    f = _stages(camps=[camp])
    c, p = f["stages"]["cash"], f["stages"]["puts"]
    assert (c["held"], c["contracts"]) == (2, 2) and c["action"]["label"] == "Add 2 IWM puts"
    assert (p["contracts"], p["collateral"], p["premium"]) == (2, 43800.0, 400.0)


def test_idle_cash_nudge_projects_the_next_put():
    from datetime import date as d
    camps = [{"ticker": "SPY", "status": "assigned", "puts": [{"closed": "2026-11-13"}]}]
    pays = ["2026-11-06", "2026-11-20"]                       # every 14 days → next 12-04, 12-18
    n = game.idle_cash_nudge(short_by=9000.0, fund="IWM", camps=camps, today=d(2026, 12, 3),
                             inflow={"weekly": 3500.0, "paydays": pays})
    assert (n["weeks"], n["eta"], n["paychecks"], n["idle_days"]) == (3, "2026-12-18", 2, 20)
    assert n["first"] and n["label"] == "Cash idle 20 days. 2 more paychecks → first IWM put ~Dec 18."
    # An open put anywhere means the cash isn't idle; no paydays → weeks of inflow.
    busy = [{"ticker": "IWM", "status": "open", "open_put": {"strike": 1}, "puts": []}]
    m = game.idle_cash_nudge(short_by=1000.0, fund="IWM", camps=busy, today=d(2026, 12, 3),
                             inflow={"weekly": 600.0})
    assert m["idle_days"] is None and m["label"] == "~2 weeks of inflow → next IWM put ~Dec 11."
    none = game.idle_cash_nudge(short_by=1000.0, fund="IWM", camps=[], today=d(2026, 12, 3), inflow={})
    assert none["eta"] is None and "No regular inflow" in none["label"]
    assert game.idle_cash_nudge(short_by=0, fund="IWM", camps=[], today=d(2026, 12, 3), inflow={}) is None


def test_short_cash_stage_carries_the_nudge():
    from datetime import date as d
    c = _stages(spendable=5000.0, inflow={"weekly": 4250.0}, today=d(2026, 12, 3))["stages"]["cash"]
    assert c["nudge"]["weeks"] == 4 and c["note"].endswith("→ first IWM put ~Dec 25.")
