"""index_recap — the flywheel's Saturday recap."""
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))

import index_recap as rc  # noqa: E402
import index_scoreboard as sb  # noqa: E402

SAT = date(2026, 12, 5)


def _st(execs):
    for i, e in enumerate(execs):
        e.setdefault("id", f"e{i:03d}")
        e.setdefault("mode", "logged")
    return {"executions": execs}


def _buy(q, d, px):
    return {"action": "buy_shares", "ticker": "IWM", "qty": q, "price_per_share": px,
            "execution_total": q * px, "date": f"{d}T15:00:00Z", "stock_price": px}


def _put(action, d, **kw):
    e = {"action": action, "ticker": "IWM", "strike": 200.0, "expiration": "2026-12-04", "contracts": 1,
         "strategy": "csp_flywheel", "date": f"{d}T15:00:00Z"}
    e.update(kw)
    return e


STATE = _st([
    _buy(100, "2026-06-01", 210),                                                  # block 1
    {"action": "close_short", "ticker": "IWM", "contracts": 1, "net_juice_total": 90.0,
     "date": "2026-11-20T15:00:00Z"},                                               # last week
    _put("put_opened", "2026-11-30", premium_total=250.0, commission=1.0),         # this week
    _put("put_assigned", "2026-12-04", shares_received=100, assignment_date="2026-12-04",
         cost_basis_per_share=200.0),                                              # block 2, this week
    {"action": "close_short", "ticker": "IWM", "contracts": 1, "net_juice_total": 60.0,
     "date": "2026-12-03T15:00:00Z"},                                               # this week
])


def test_week_of():
    assert rc.week_of(SAT) == (date(2026, 11, 30), date(2026, 12, 4))
    assert rc.week_of(date(2026, 12, 7)) == (date(2026, 11, 30), date(2026, 12, 4))   # Monday
    assert rc.week_of(date(2026, 12, 4)) == (date(2026, 11, 30), date(2026, 12, 4))   # Friday


def test_recap_is_the_difference_of_two_scoreboards():
    week = rc.week_of(SAT)
    now = sb.scoreboard(STATE, ["IWM"], {"IWM": 220.0}, SAT)
    prior = sb.scoreboard(rc._cut(STATE, date(2026, 11, 29)), ["IWM"], {"IWM": 220.0}, week[0])
    cash = {"action": {"label": "Sell 1 IWM put", "target": "seedbed"}, "fund": "IWM", "contracts": 1}
    r = rc.recap(now, prior, cash, week)
    assert r["premium"] == {"puts": 249.0, "calls": 60.0, "total": 309.0}
    assert r["blocks_gained"] == [{"ticker": "IWM", "n": 2, "how": "assigned", "complete": "2026-12-04"}]
    (f,) = r["funds"]
    assert f["blocks"] == 2 and f["change_pts"] is not None and f["change_pts"] > 0
    assert r["monday"]["label"] == "Sell 1 IWM put"
    text = "\n".join(r["lines"])
    assert "$309 premium this week (puts $249 · calls $60)" in text
    assert "+1 block — IWM #2 (from a put)" in text and "Monday: Sell 1 IWM put" in text


def test_quiet_week_and_short_cash():
    week = rc.week_of(SAT)
    s = sb.scoreboard(rc._cut(STATE, date(2026, 11, 29)), ["IWM"], {"IWM": 220.0}, SAT)
    r = rc.recap(s, s, {"action": None, "note": "$9,000 more frees up one IWM contract.", "fund": "IWM"}, week)
    assert r["premium"]["total"] == 0 and r["blocks_gained"] == []
    assert "No new block this week (1 total)" in "\n".join(r["lines"])
    assert r["monday"]["label"].startswith("$9,000 more")


def test_card_shows_saturday_through_monday():
    r = {"week": {"from": "2026-11-30", "to": "2026-12-04"}, "premium": {"total": 309.0},
         "blocks_gained": [{}], "lines": ["a", "b", "c"]}
    st = {"metadata": {rc.KEY: r}}
    c = rc.card(st, SAT)
    assert c["id"] == "recap-2026-12-04" and "$309 premium, +1 block" in c["title"] and c["body"] == "b · c"
    assert rc.card(st, date(2026, 12, 7)) is not None
    assert rc.card(st, date(2026, 12, 8)) is None
    assert rc.card({}, SAT) is None


def test_send_once_per_week(monkeypatch):
    import logging_handler as log
    import notifier
    store = {"metadata": {}}
    monkeypatch.setattr(log, "load_state", lambda: store)
    monkeypatch.setattr(log, "mutate_state", lambda fn: fn(store))
    sent = []
    monkeypatch.setattr(notifier, "dispatch", lambda alerts, settings=None: sent.append(alerts))
    fake = {"week": {"from": "2026-11-30", "to": "2026-12-04"}, "premium": {"total": 10.0},
            "blocks_gained": [], "lines": ["x", "y"]}
    monkeypatch.setattr(rc, "build", lambda state, today: dict(fake))
    et = ZoneInfo("America/New_York")
    assert rc.send_if_due(datetime(2026, 12, 4, 12, tzinfo=et)) is None          # Friday
    assert rc.send_if_due(datetime(2026, 12, 5, 8, tzinfo=et)) is None           # too early
    assert rc.send_if_due(datetime(2026, 12, 5, 9, 5, tzinfo=et)) is not None
    assert rc.send_if_due(datetime(2026, 12, 5, 10, tzinfo=et)) is None          # already sent
    assert len(sent) == 1 and sent[0][0]["type"] == "INDEX_WEEKLY_RECAP"
    assert store["metadata"][rc.KEY]["week"]["to"] == "2026-12-04"


def test_build_counts_only_monday_to_friday(monkeypatch):
    import game
    late = _st([*STATE["executions"],
                {"action": "close_short", "ticker": "IWM", "contracts": 1, "net_juice_total": 500.0,
                 "date": "2026-12-05T15:00:00Z", "id": "late"}])            # Saturday: next week's
    monkeypatch.setattr(game, "view", lambda state, today: {
        "scoreboard": sb.scoreboard(late, ["IWM"], {"IWM": 220.0}, SAT),
        "flywheel": {"stages": {"cash": {"action": None, "note": "n", "fund": "IWM"}}}})
    import fund_deck
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st: [{"funds": [{"ticker": "IWM"}]}])
    r = rc.build(late, SAT)
    assert r["premium"]["calls"] == 60.0 and r["week"] == {"from": "2026-11-30", "to": "2026-12-04"}
