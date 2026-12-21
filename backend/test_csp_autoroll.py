"""csp_autoroll — roll the flywheel put at 80% captured (real orders, gated)."""
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import config  # noqa: E402
import csp_autoroll as ar  # noqa: E402
import csp_flywheel as cf  # noqa: E402

ET = ZoneInfo("America/New_York")
TODAY = date(2026, 12, 2)                       # Wednesday
OLD_EXP, NEW_EXP = "2026-12-04", "2026-12-11"
NOW = datetime(2026, 12, 2, 11, 0, tzinfo=ET)


def _c(strike, exp, bid, ask, delta, iv=None):
    return {"strike": strike, "expiration": exp, "bid": bid, "ask": ask, "delta": -delta,
            "dte": (date.fromisoformat(exp) - TODAY).days, "open_interest": 500, "volatility": iv,
            "symbol": f"IWM_{exp}_{strike}P"}


@pytest.fixture(autouse=True)
def _reported_delta(monkeypatch):
    import indicators
    monkeypatch.setattr(indicators, "put_greeks", lambda *a, **k: (None, None))


PUT = {"strike": 220.0, "expiration": OLD_EXP, "contracts": 1, "premium": 150.0}   # $1.50/share
CHAIN = [
    _c(220, OLD_EXP, 0.20, 0.25, 0.10),          # ask 0.25 -> 83% captured
    _c(224, NEW_EXP, 4.60, 4.70, 0.61),
    _c(223, NEW_EXP, 3.90, 4.00, 0.55),
    _c(222, NEW_EXP, 3.20, 3.30, 0.52),
    _c(220, NEW_EXP, 1.90, 1.98, 0.46),
    _c(215, NEW_EXP, 0.80, 0.86, 0.35),
]
SPOT = 220.5


def test_capture_and_hold():
    assert ar.captured_pct(1.50, 0.25) == pytest.approx(83.3)
    half = [_c(220, OLD_EXP, 0.70, 0.75, 0.3)] + CHAIN[1:]
    p = ar.plan(PUT, half, SPOT, "yellow", 50000, "IWM", TODAY)
    assert p["action"] == "hold" and p["captured_pct"] == 50.0


def test_roll_at_80_on_todays_ladder_for_a_credit():
    p = ar.plan(PUT, CHAIN, SPOT, "yellow", 50000, "IWM", TODAY)
    assert p["action"] == "roll" and p["new"]["strike"] == 220 and p["new"]["expiration"] == NEW_EXP
    assert p["price"]["target"] == pytest.approx(1.94 - 0.225 - 0.005, abs=0.011)   # tick-rounded mid
    assert p["price"]["floor"] >= cf.MIN_ROLL_CREDIT and p["price"]["floor"] <= p["price"]["target"]
    # Green rolls anyway — to the slightly in-the-money rung.
    g = ar.plan(PUT, CHAIN, SPOT, "green", 50000, "IWM", TODAY)
    assert g["action"] == "roll" and g["new"]["strike"] == 224


def test_strike_moved_fits_free_cash_else_close_only():
    # $250 free -> the new strike may be at most 220 + 2.50 = 222.50: green drops to 222.
    p = ar.plan(PUT, CHAIN, SPOT, "green", 250, "IWM", TODAY)
    assert p["action"] == "roll" and p["new"]["strike"] == 222
    # Nothing fits inside the green window (≥ the price) with $0 free... except 220 (at the
    # money, allowed as green's fallback); remove it and it's close-only.
    no220 = [c for c in CHAIN if not (c["strike"] == 220 and c["expiration"] == NEW_EXP)]
    c = ar.plan(PUT, no220, SPOT, "green", 0, "IWM", TODAY)
    assert c["action"] == "close" and "Re-entry is manual" in c["why"]
    assert c["price"]["target"] <= 0.25                             # never above the ask


def test_never_a_debit_roll_and_stale_quotes_wait():
    cheap_new = [CHAIN[0], _c(220, NEW_EXP, 0.20, 0.24, 0.45)]
    assert ar.plan(PUT, cheap_new, SPOT, "yellow", 50000, "IWM", TODAY)["action"] == "wait"
    stale = [_c(220, OLD_EXP, 0.20, 0.25, 0.10, iv=18.0), _c(220, NEW_EXP, 6.00, 6.10, 0.46, iv=18.0)]
    w = ar.plan(PUT, stale, SPOT, "yellow", 50000, "IWM", TODAY)
    assert w["action"] == "wait" and "fair value" in w["why"]


def test_window_and_step_price():
    assert ar.in_window(NOW)
    assert not ar.in_window(datetime(2026, 12, 2, 9, 35, tzinfo=ET))
    assert not ar.in_window(datetime(2026, 12, 2, 15, 50, tzinfo=ET))
    assert not ar.in_window(datetime(2026, 12, 5, 11, 0, tzinfo=ET))     # Saturday
    rec = {"kind": "roll", "limit": 1.70, "price": {"floor": 1.66, "tick": 0.01}}
    assert ar.step_price(rec) == 1.69
    assert ar.step_price({**rec, "limit": 1.66}) == 1.66
    close = {"kind": "close", "limit": 0.22, "price": {"floor": 0.25, "tick": 0.01}}
    assert ar.step_price(close) == 0.23


# --- the runner, end to end against a fake broker ------------------------------------
class FakeBroker:
    def __init__(self):
        self.placed, self.cancelled, self.status = [], [], {}

    def place_order(self, account_hash, order):
        oid = f"OID{len(self.placed) + 1}"
        self.placed.append((oid, order))
        self.status[oid] = {"status": "WORKING", "price": order.get("price"),
                            "orderLegCollection": order["orderLegCollection"]}
        return {"orderId": oid}

    def get_order(self, account_hash, oid):
        return self.status[oid]

    def cancel_order(self, account_hash, oid):
        self.cancelled.append(oid)
        self.status[oid]["status"] = "CANCELED"
        return {}


@pytest.fixture
def live_book(tmp_path, monkeypatch):
    import account_gate
    import accounts
    import autopilot
    import executor
    import fund_deck
    import strategy_mode
    import weeklies
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(config, "DEFAULT_STRATEGY_MODE", "INDEX_ACCUMULATION")
    monkeypatch.setattr(executor, "_capture_price", lambda t, s, at_order_time=False: (SPOT, "test"))
    monkeypatch.setattr(executor, "_heal_positions", lambda tickers: None)
    # Open the flywheel put the operator entered by hand (logged).
    r = executor.execute({"action": "put_opened", "ticker": "IWM", "strike": 220, "expiration": OLD_EXP,
                          "contracts": 1, "premium_per_share": 1.50, "strategy": "csp_flywheel",
                          "stock_price": SPOT})
    assert r["success"]
    monkeypatch.setattr(executor, "live_transmit", lambda: True)
    monkeypatch.setattr(accounts, "broker_hash", lambda client: "HASH")
    monkeypatch.setattr(cf, "_fetch_chain", lambda t: (SPOT, CHAIN))
    monkeypatch.setattr(fund_deck, "current_regime", lambda: "yellow")
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 60000.0, "source": "schwab"})
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda st: 1000.0)
    monkeypatch.setattr(weeklies, "cached", lambda t: (True, True))
    monkeypatch.setattr(autopilot, "enabled", lambda st=None: True)
    return tmp_path


def test_nothing_happens_until_granted(live_book):
    broker = FakeBroker()
    assert ar.run(NOW, client=broker) == [] and broker.placed == []
    ar.set_granted(True)
    assert ar.status()["active"] is True


def test_place_walk_fill_and_book_the_roll(live_book):
    import logging_handler as log
    ar.set_granted(True)
    broker = FakeBroker()
    out = ar.run(NOW, client=broker)
    assert out[0]["result"] == "placed" and out[0]["kind"] == "roll"
    oid, order = broker.placed[0]
    assert order["orderType"] == "NET_CREDIT"
    assert [l["instruction"] for l in order["orderLegCollection"]] == ["BUY_TO_CLOSE", "SELL_TO_OPEN"]
    first_limit = float(order["price"])
    # Same minute: nothing new. Two minutes on, unfilled: cancel and step one tick down.
    assert ar.run(NOW.replace(minute=1), client=broker) == []
    out = ar.run(NOW.replace(minute=3), client=broker)
    assert out[0]["result"] == "stepped" and broker.cancelled == [oid]
    oid2, order2 = broker.placed[1]
    assert float(order2["price"]) == pytest.approx(first_limit - 0.01)
    # It fills: both legs booked live, tagged with the order and one roll id.
    broker.status[oid2]["status"] = "FILLED"
    broker.status[oid2]["price"] = order2["price"]
    out = ar.run(NOW.replace(minute=4), client=broker)
    assert out[0]["result"] == "filled"
    execs = log.load_state()["executions"]
    closed = next(e for e in execs if e["action"] == "put_closed")
    opened = [e for e in execs if e["action"] == "put_opened"][-1]
    assert closed["reason"] == "closed_profit_take" and closed["mode"] == "live"
    assert opened["strike"] == 220 and opened["expiration"] == NEW_EXP and opened["mode"] == "live"
    assert closed["roll_id"] == opened["roll_id"] and opened["broker_order_id"] == oid2
    assert opened["strategy"] == "csp_flywheel"
    camp = cf.campaigns(log.derived_executions(log.load_state()), {"IWM"})[0]
    assert [p["outcome"] for p in camp["puts"]] == ["closed", "open"]
    assert camp["open_put"]["expiration"] == NEW_EXP
    assert ar.status()["orders"] == []


def test_gives_up_after_three_steps(live_book):
    ar.set_granted(True)
    broker = FakeBroker()
    ar.run(NOW, client=broker)
    for m in (3, 6, 9):
        ar.run(NOW.replace(minute=m), client=broker)
    out = ar.run(NOW.replace(minute=12), client=broker)
    assert out[0]["result"] == "gave_up" and ar.status()["orders"] == []
    assert len(broker.placed) == 4                  # the first + three steps
    # Cools down 15 minutes, then tries again.
    assert ar.run(NOW.replace(minute=20), client=broker) == []
    again = ar.run(NOW.replace(minute=28), client=broker)
    assert again[0]["result"] == "placed" and len(broker.placed) == 5


def test_demo_or_autopilot_off_never_places(live_book, monkeypatch):
    import autopilot
    import executor
    ar.set_granted(True)
    broker = FakeBroker()
    monkeypatch.setattr(autopilot, "enabled", lambda st=None: False)
    assert ar.run(NOW, client=broker) == [] and broker.placed == []
    monkeypatch.setattr(autopilot, "enabled", lambda st=None: True)
    monkeypatch.setattr(executor, "live_transmit", lambda: False)
    assert ar.run(NOW, client=broker) == [] and broker.placed == []
    assert "Live trading is off" in " ".join(ar.status()["blockers"])


def test_autoroll_api(live_book):
    import app as app_module
    c = app_module.app.test_client()
    assert c.get("/api/index/csp/autoroll").get_json()["granted"] is False
    assert c.post("/api/index/csp/autoroll", json={"enabled": True}).get_json()["granted"] is True
    assert c.post("/api/index/csp/autoroll", json={}).status_code == 400


def test_roll_strike_follows_todays_buy_price():
    # Target 218.20: next week's 220 pays 1.94 -> buys at 218.06, under the target.
    p = ar.plan(PUT, CHAIN, SPOT, "yellow", 50000, "IWM", TODAY, target=218.20)
    assert p["action"] == "roll" and p["new"]["strike"] == 220
    assert p["new"]["effective_cost"] == pytest.approx(218.06) and p["new"]["buy_price"] == 218.20
    # A lower target (red-ish dip) walks the new strike down to 215 (0.83 -> 214.17).
    low = ar.plan(PUT, CHAIN, SPOT, "yellow", 50000, "IWM", TODAY, target=215.0)
    assert low["action"] == "roll" and low["new"]["strike"] == 215


# --- #4: every contract of the put rolls together ---------------------------------------
def test_multi_contract_roll_must_secure_each_contract():
    two = {**PUT, "contracts": 2, "premium": 300.0}
    # $500 free covers +$2.50 per contract for ONE contract, but only +$2.50 total for two.
    g = ar.plan(two, CHAIN, SPOT, "green", 500, "IWM", TODAY)
    assert g["action"] == "roll" and g["new"]["strike"] == 222       # 220 + 500/(100*2)
    assert ar.plan(PUT, CHAIN, SPOT, "green", 500, "IWM", TODAY)["new"]["strike"] == 224


def test_multi_contract_order_quantity_and_booking(live_book, monkeypatch):
    import executor
    import logging_handler as log
    r = executor.execute({"action": "put_opened", "ticker": "QQQ", "strike": 220, "expiration": OLD_EXP,
                          "contracts": 3, "premium_per_share": 1.50, "strategy": "csp_flywheel",
                          "stock_price": SPOT})
    assert r["success"]
    import fund_deck
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st=None: [{"funds": [{"ticker": "QQQ"}]}])
    ar.set_granted(True)
    broker = FakeBroker()
    ar.run(NOW, client=broker)
    qty = {o: {l["quantity"] for l in order["orderLegCollection"]} for o, order in broker.placed}
    assert sorted(map(tuple, qty.values())) == [(1,), (3,)]        # IWM's 1-lot and QQQ's 3-lot
    oid = next(o for o, q in qty.items() if q == {3})
    broker.status[oid]["status"] = "FILLED"
    ar.run(NOW.replace(minute=1), client=broker)
    execs = log.load_state()["executions"]
    opened = [e for e in execs if e["action"] == "put_opened" and e["ticker"] == "QQQ"][-1]
    closed = next(e for e in execs if e["action"] == "put_closed" and e["ticker"] == "QQQ")
    assert opened["contracts"] == 3 and closed["contracts"] == 3 and opened["expiration"] == NEW_EXP


def test_every_open_put_on_a_fund_is_watched(live_book, monkeypatch):
    """Two IWM puts open (the operator added one under the max): each is its own leg."""
    import executor
    r = executor.execute({"action": "put_opened", "ticker": "IWM", "strike": 215, "expiration": OLD_EXP,
                          "contracts": 1, "premium_per_share": 1.00, "strategy": "csp_flywheel",
                          "stock_price": SPOT})
    assert r["success"]
    chain = CHAIN + [_c(215, OLD_EXP, 0.10, 0.15, 0.05)]      # ask 0.15 vs 1.00 -> 85% captured
    monkeypatch.setattr(cf, "_fetch_chain", lambda t: (SPOT, chain))
    ar.set_granted(True)
    broker = FakeBroker()
    out = ar.run(NOW, client=broker)
    keys = {o["key"] for o in out}
    assert keys == {f"IWM|220|{OLD_EXP}", f"IWM|215|{OLD_EXP}"}
    assert len(broker.placed) == sum(o["result"] == "placed" for o in out) >= 1


# --- Progress toward the roll point (Seed bed "Your puts") --------------------------
def test_leg_progress_measures_against_the_ask_like_the_auto_roll():
    half = [_c(220, OLD_EXP, 0.70, 0.75, 0.3)]
    p = ar.leg_progress(PUT, half, SPOT, TODAY, "IWM")
    assert p["captured_pct"] == 50.0 and p["status"] == "growing"
    assert p["captured_dollars"] == 75.0 and p["target_dollars"] == 120.0 and p["to_go_dollars"] == 45.0
    assert p["roll_at_ask"] == pytest.approx(0.30) and p["dte"] == 2 and p["itm"] is False
    assert p["captured_mid_pct"] == pytest.approx((1.5 - 0.725) / 1.5 * 100, abs=0.1)
    ready = ar.leg_progress(PUT, CHAIN, SPOT, TODAY, "IWM")
    assert ready["status"] == "ready" and ready["captured_pct"] == pytest.approx(83.3)
    behind = ar.leg_progress(PUT, [_c(220, OLD_EXP, 1.9, 2.0, 0.5)], 218.0, TODAY, "IWM")
    assert behind["status"] == "behind" and behind["itm"] is True
    assert ar.leg_progress(PUT, [], SPOT, TODAY, "IWM")["status"] == "no_quote"


def test_progress_lists_every_open_put(live_book, monkeypatch):
    import executor
    executor.execute({"action": "put_opened", "ticker": "IWM", "strike": 215, "expiration": OLD_EXP,
                      "contracts": 2, "premium_per_share": 1.00, "strategy": "csp_flywheel",
                      "stock_price": SPOT})
    chain = CHAIN + [_c(215, OLD_EXP, 0.50, 0.60, 0.2)]          # 40% captured
    out = ar.progress(now=NOW, fetch=lambda t: (SPOT, chain))
    rows = {r["strike"]: r for r in out["puts"]}
    assert set(rows) == {220.0, 215.0}
    assert rows[215.0]["contracts"] == 2 and rows[215.0]["captured_pct"] == 40.0
    assert rows[215.0]["captured_dollars"] == 80.0               # (1.00 − 0.60) × 100 × 2
    assert rows[220.0]["status"] == "ready"
    assert out["capture_pct"] == 80.0 and out["auto_roll"]["granted"] is False


def test_progress_api(live_book):
    import app as app_module
    out = app_module.app.test_client().get("/api/index/csp/progress").get_json()
    assert out["puts"][0]["ticker"] == "IWM" and out["puts"][0]["status"] in ("ready", "growing", "no_quote", "expired")


# --- Under water: roll or let it be assigned? ----------------------------------------
UW = {"strike": 220.0, "expiration": OLD_EXP, "contracts": 1, "premium": 150.0}    # sold at $1.50


def test_roll_or_assign_none_above_the_strike():
    assert ar.roll_or_assign(UW, CHAIN, 221.0, TODAY, "IWM") is None


def test_roll_down_wins_when_it_lowers_the_cost_enough():
    # Fund at 216: the 220 put is $4 in the money, ask 4.10.
    chain = [_c(220, OLD_EXP, 4.00, 4.10, 0.9),
             _c(220, NEW_EXP, 4.60, 4.70, 0.75),      # same strike: credit ~0.60
             _c(218, NEW_EXP, 3.40, 3.50, 0.65),      # down 2: net ~ −0.60 -> no credit
             _c(219, NEW_EXP, 4.15, 4.25, 0.7)]       # down 1: credit ~0.15
    d = ar.roll_or_assign(UW, chain, 216.0, TODAY, "IWM")
    kinds = {c["kind"]: c for c in d["choices"]}
    assert kinds["assign"]["cost_per_share"] == pytest.approx(218.5)          # 220 − 1.50
    assert kinds["roll_same"]["credit"] == pytest.approx(0.60, abs=0.011)
    assert kinds["roll_same"]["cost_per_share"] == pytest.approx(217.9, abs=0.011)
    assert kinds["roll_down"]["strike"] == 219 and kinds["roll_down"]["frees_cash"] == 100.0
    assert kinds["roll_down"]["cost_per_share"] == pytest.approx(219 - 1.5 - 0.15, abs=0.011)
    # edge = max(0.10, 0.3% × 220 = 0.66); roll-down 217.35 saves 1.15 vs assigning at 218.50
    assert d["edge_per_share"] == 0.66
    assert d["recommend"] == "roll_down"
    assert [c["kind"] for c in d["choices"] if c["best"]] == ["roll_down"]


def test_assignment_when_no_roll_saves_the_edge():
    chain = [_c(220, OLD_EXP, 4.00, 4.10, 0.9), _c(220, NEW_EXP, 4.20, 4.30, 0.75)]   # credit ~0.20
    d = ar.roll_or_assign(UW, chain, 216.0, TODAY, "IWM", buy_price=219.0)
    assert d["recommend"] == "assign" and "not worth the extra wait" in d["why"]
    assert "within it" in d["why"]                        # 218.50 ≤ buy price 219
    none = ar.roll_or_assign(UW, [_c(220, OLD_EXP, 4.0, 4.1, 0.9)], 216.0, TODAY, "IWM")
    assert none["recommend"] == "assign" and "No roll" in none["why"]


def test_a_dividend_before_next_expiry_favours_assignment():
    chain = [_c(220, OLD_EXP, 4.00, 4.10, 0.9), _c(220, NEW_EXP, 4.90, 5.00, 0.75)]   # credit ~0.90
    no_div = ar.roll_or_assign(UW, chain, 216.0, TODAY, "IWM")
    assert no_div["recommend"] == "roll_same"
    d = ar.roll_or_assign(UW, chain, 216.0, TODAY, "IWM", dividend={"ex_date": "2026-12-08", "amount": 0.90})
    assert d["recommend"] == "assign" and d["dividend_note"]
    assert d["choices"][0]["cost_per_share"] == pytest.approx(220 - 1.5 - 0.9)


def test_leg_progress_carries_the_decision_only_in_the_money():
    chain = [_c(220, OLD_EXP, 4.00, 4.10, 0.9), _c(220, NEW_EXP, 4.90, 5.00, 0.75)]
    assert ar.leg_progress(UW, chain, 216.0, TODAY, "IWM")["decision"]["recommend"] == "roll_same"
    assert "decision" not in ar.leg_progress(UW, CHAIN, SPOT, TODAY, "IWM")


def test_deep_drop_rolls_down_and_out_and_says_the_loss_plainly():
    # Sold the 100 put for $1.50 with the fund at 110; the fund falls to 80.
    far = "2026-12-18"                                        # the week after next
    put = {"strike": 100.0, "expiration": OLD_EXP, "contracts": 1, "premium": 150.0}
    chain = [_c(100, OLD_EXP, 19.90, 20.10, 1.0),
             _c(100, NEW_EXP, 20.20, 20.40, 0.98),            # same strike next week: credit ~0.20
             _c(99, NEW_EXP, 19.10, 19.30, 0.98),             # down 1 next week: no credit
             _c(95, far, 16.40, 16.60, 0.9),                  # down and out to 95: credit ~ −3.7 no
             _c(98, far, 20.60, 20.80, 0.9),                  # down and out to 98: credit ~0.70 (mid to mid)
             _c(97, "2027-01-08", 21.60, 21.80, 0.9)]         # a month out: never offered
    d = ar.roll_or_assign(put, chain, 80.0, TODAY, "IWM")
    kinds = {c["kind"]: c for c in d["choices"]}
    assert kinds["assign"]["cost_per_share"] == pytest.approx(98.5)
    assert kinds["roll_out"]["strike"] == 98 and kinds["roll_out"]["weeks"] == 2
    assert all(c["expiration"] != "2027-01-08" for c in d["choices"])
    assert kinds["roll_out"]["cost_per_share"] == pytest.approx(98 - 1.5 - 0.70, abs=0.011)
    # Saves 2.70 over two weeks ≥ 2 × 0.30 -> roll down and out, but the loss stays on the card.
    assert d["recommend"] == "roll_out"
    # Only the same strike rolls for a credit (~0.20 < the 0.30 edge) -> assignment.
    weak = ar.roll_or_assign(put, chain[:2], 80.0, TODAY, "IWM")
    assert weak["recommend"] == "assign" and weak["loss"]["deep"]
    assert d["loss"]["per_share"] == 18.5 and d["loss"]["total"] == 1850.0 and d["loss"]["deep"]
    assert "doesn't erase" in d["loss"]["note"]


def test_down_and_out_wins_when_it_saves_enough_each_week():
    far = "2026-12-18"                                        # two weeks out
    chain = [_c(220, OLD_EXP, 4.00, 4.10, 0.9),
             _c(220, NEW_EXP, 4.20, 4.30, 0.75),              # credit ~0.20, not enough
             _c(217, far, 4.80, 4.90, 0.6)]                   # down 3 for ~0.80 credit
    d = ar.roll_or_assign(UW, chain, 216.0, TODAY, "IWM")
    assert d["recommend"] == "roll_out"                       # 218.50 -> ~214.70: 3.80 ≥ 2 × 0.66
    assert "2 more weeks" in d["why"]
    assert d["loss"] and not d["loss"]["deep"]


def test_same_strike_and_expiry_puts_show_as_one_averaged_position():
    pairs = [("EEM", {"strike": 59.5, "expiration": "2026-12-11", "contracts": 1, "premium": 64.0, "opened": "2026-12-03"}),
             ("EEM", {"strike": 59.5, "expiration": "2026-12-11", "contracts": 1, "premium": 63.0, "opened": "2026-12-02"}),
             ("EEM", {"strike": 59.5, "expiration": "2026-12-11", "contracts": 2, "premium": 118.0, "opened": "2026-12-04"}),
             ("EEM", {"strike": 58.0, "expiration": "2026-12-11", "contracts": 1, "premium": 40.0, "opened": "2026-12-04"})]
    out = ar.group_legs(pairs)
    assert len(out) == 2
    t, g = out[0]
    assert t == "EEM" and g["contracts"] == 4 and g["premium"] == 245.0 and g["opened"] == "2026-12-02"
    assert len(g["lots"]) == 3 and g["lots"][2]["premium_per_share"] == 0.59
    row = ar.leg_progress(g, [], 58.9, TODAY, "EEM")
    assert row["premium_per_share"] == pytest.approx(0.6125)          # 245 / 400 shares
    assert out[1][1]["contracts"] == 1 and "lots" in out[1][1]


def test_roll_or_assign_counts_the_earlier_puts_and_respects_a_used_roll():
    chain = [_c(220, OLD_EXP, 4.00, 4.10, 0.9), _c(220, NEW_EXP, 4.60, 4.70, 0.75)]
    d = ar.roll_or_assign(UW, chain, 216.0, TODAY, "IWM", earlier=-1.02)
    kinds = {c["kind"]: c for c in d["choices"]}
    assert kinds["assign"]["cost_per_share"] == pytest.approx(220 - 1.50 + 1.02)
    assert kinds["roll_same"]["cost_per_share"] == pytest.approx(220 - 1.50 + 1.02 - 0.60, abs=0.011)
    assert "−$1.02/share" in d["earlier_note"] and d["roll_used"] is False
    used = ar.roll_or_assign(UW, chain, 216.0, TODAY, "IWM", earlier=-1.02, rolls_left=0)
    assert [c["kind"] for c in used["choices"]] == ["assign"] and used["recommend"] == "assign"
    assert used["roll_used"] is True and "already used its roll" in used["why"]
    assert ar.roll_or_assign(UW, chain, 216.0, TODAY, "IWM")["earlier_note"] is None


def test_campaign_earlier():
    camp = {"puts": [{"outcome": "closed", "contracts": 3, "premium": 186.0, "commission": 2.0, "debit": 492.0},
                     {"outcome": "open", "contracts": 3, "premium": 549.0, "commission": 1.0}]}
    assert ar.campaign_earlier(camp) == pytest.approx((186 - 2 - 492 - 1) / 300, abs=1e-4)
    assert ar.campaign_earlier(None) == 0.0


def test_cushion_zones_and_dividend():
    put = {"strike": 58.5, "expiration": "2026-12-18", "contracts": 3, "premium": 549.0}
    today = date(2026, 12, 8)
    c = ar.cushion(put, 58.32, today, earlier=-1.02)
    assert c["zone"] == "between" and c["cost"] == pytest.approx(57.69)
    assert c["per_share"] == pytest.approx(0.63) and c["total"] == pytest.approx(189.0) and c["thin"] is False
    div = {"ex_date": "2026-12-14", "amount": 0.35, "source": "provider"}
    d = ar.cushion(put, 58.32, today, earlier=-1.02, dividend=div)
    assert d["after_dividend"] == pytest.approx(0.28) and d["thin"] and d["dividend"]["amount"] == 0.35
    assert d["total"] == pytest.approx(84.0)
    # an ex-date after expiry doesn't drop the price before it
    assert ar.cushion(put, 58.32, today, -1.02, {"ex_date": "2026-12-21", "amount": 0.35})["dividend"] is None
    assert ar.cushion(put, 59.0, today)["zone"] == "above"
    u = ar.cushion(put, 57.0, today, earlier=-1.02)
    assert u["zone"] == "under" and u["per_share"] == pytest.approx(-0.69) and not u["thin"]
    assert ar.cushion(put, None, today) is None


def test_tap_window_runs_to_the_close_and_auto_rolls_keep_15_minutes():
    fri = datetime(2026, 12, 18, 15, 50, tzinfo=ET)                   # 2:50 PM Central
    assert ar.in_tap_window(fri) and not ar.in_window(fri)
    assert ar.in_tap_window(fri.replace(minute=59))
    assert not ar.in_tap_window(fri.replace(hour=16, minute=0))       # the close
    assert not ar.in_tap_window(fri.replace(hour=9, minute=40))
    assert ar.tap_window_text(fri) == "Orders go 9:45–4:00 ET on trading days"
    # Christmas Eve closes at 1:00 PM ET: taps until then, auto-rolls until 12:45.
    eve = datetime(2026, 12, 24, 12, 50, tzinfo=ET)
    assert ar.in_tap_window(eve) and not ar.in_window(eve)
    assert ar.in_window(eve.replace(minute=45))
    assert not ar.in_tap_window(eve.replace(hour=13, minute=5))
    assert ar.tap_window_text(eve) == "Orders go 9:45–1:00 ET on trading days (early close today)"
    assert not ar.in_tap_window(datetime(2026, 12, 25, 11, 0, tzinfo=ET))   # Christmas


def test_early_close_days():
    import market_calendar as mc
    assert mc.early_close_days(2026) == {date(2026, 11, 27), date(2026, 12, 24)}   # Jul 3 2026 is the holiday
    assert date(2025, 7, 3) in mc.early_close_days(2025)
    assert mc.close_time(date(2026, 12, 18)) == (16, 0) and mc.close_time(date(2026, 12, 24)) == (13, 0)
    assert mc.close_time(date(2026, 12, 25)) is None


def test_red_put_at_80_closes_to_keep_the_profit(monkeypatch):
    import config
    monkeypatch.setattr(config, "INDEX_SKIP_RED_ENTRIES", True)
    p = ar.plan(PUT, CHAIN, SPOT, "red", 50000, "IWM", TODAY)
    assert p["action"] == "close" and p["red"] is True and "RED fund" in p["why"]
    assert p["price"]["target"] > 0
    # Yellow still rolls; with the rule off red rolls as before.
    assert ar.plan(PUT, CHAIN, SPOT, "yellow", 50000, "IWM", TODAY)["action"] == "roll"
    monkeypatch.setattr(config, "INDEX_SKIP_RED_ENTRIES", False)
    assert ar.plan(PUT, CHAIN, SPOT, "red", 50000, "IWM", TODAY)["action"] in ("roll", "wait", "close")
    assert ar.plan(PUT, CHAIN, SPOT, "red", 50000, "IWM", TODAY).get("red") in (None, False)
