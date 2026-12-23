"""Day Trader journal: capture at the entry, pairing fills into trades, grouping."""
from __future__ import annotations

import pytest
from flask import Flask

import practice_charts
import practice_futures as pf
import practice_journal as pj
import practice_trading as pt
from test_practice_futures import MES, market  # noqa: F401 — the fixture

NOW = 1_800_000_000_000
M5 = 300_000


def chart(direction="up", **kw):
    c = {"frame": "5", "levels": [{"label": "Prev low", "price": 6999.0, "grade": "strong"}], "candles": [{"vwap": 6980.0}],
         "read": {"direction": direction, "stop": 6.0, "signals": [{"side": "long", "t": NOW - 2 * M5}]},
         "extras": {"patterns": [], "fib": None},
         "outlook": {"up": 5, "down": 1, "ceiling": {"price": 7020.0}, "floor": {"price": 6999.0}}}
    c.update(kw)
    return c


def test_describe_reads_the_chart_for_the_side_taken():
    long = pj.describe(chart(), "buy", 7000.0, NOW)
    assert long == {"frame": "5", "trend": "with", "agree": 5, "of": 6, "setup": "Pullback entry",
                    "near": "Prev low", "strength": "strong", "room": "ok"}
    assert pj.checklist(long)
    short = pj.describe(chart(), "sell", 7000.0, NOW)
    assert (short["trend"], short["agree"], short["setup"], short["room"]) == ("against", 1, "No setup", "tight")


def test_describe_old_signal_pattern_and_missing_read():
    old = chart(read={"direction": "mixed", "stop": 6.0, "signals": [{"side": "long", "t": NOW - 9 * M5}]},
                extras={"patterns": [{"way": "up", "t": NOW - 2 * M5, "name": "Hammer"}], "fib": None}, levels=[])
    s = pj.describe(old, "buy", 7000.0, NOW)
    assert (s["setup"], s["trend"], s["near"]) == ("Hammer", "mixed", None)
    assert pj.describe({"read": None, "outlook": None}, "buy", 1, NOW) is None


def test_capture_tags_once_and_never_breaks_a_trade(market, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pj.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(practice_charts, "candles", lambda *a: chart())
    market.set(7000.0)
    pt._save({**pt._load(), "futures": [{"contract": MES, "side": "buy", "qty": 1, "price": 7000.0, "fee": 2.25,
                                         "at": pt._now().isoformat(), "reason": "order", "client_id": "a"}]})
    pj.capture("futures", "a", "MES", "5")
    assert pt._load()["futures"][0]["seen"]["setup"] == "Pullback entry"
    monkeypatch.setattr(practice_charts, "candles", lambda *a: 1 / 0)
    pj.capture("futures", "a", "MES", "5")          # already tagged: not read again
    pj.capture("futures", None, "MES", "5")
    pt._save({**pt._load(), "futures": [{**pt._load()["futures"][0], "client_id": "b"}]})
    before = pt._load()
    del before["futures"][0]["seen"]
    pt._save(before)
    pj.capture("futures", "b", "MES", "5")          # the chart fails: the trade stands, untagged
    assert "seen" not in pt._load()["futures"][0]


def test_pairs_adds_partials_flips_and_exits(market):  # noqa: F811
    pf.order("buy", "MES", 1)
    pf.order("buy", "MES", 1)
    market.set(7010.0)
    pf.order("sell", "MES", 1)
    pf.order("sell", "MES", 3)                       # closes one, opens two short
    assert [t["side"] for t in pj.trades(pt._load())] == ["long"]
    market.set(7000.0)
    pf.order("buy", "MES", 2)
    a, b = pj.trades(pt._load())
    assert (a["side"], a["size"], b["side"], b["size"]) == ("long", 2, "short", 2)
    assert a["id"] == "f0" and b["id"] == "f3" and b["ended"] == "Closed by hand"
    assert round(a["pnl"] + b["pnl"], 2) == round(pf.view()["cash"] - 10_000, 2)


def test_stop_is_named_and_open_trades_are_left_out(market):  # noqa: F811
    pf.order("buy", "MES", 1, stop_points=5)
    assert pj.view()["count"] == 0 and pj.view()["summary"] is None
    market.set(6990.0)
    v = pj.view()
    assert v["trades"][0]["ended"] == "Stop hit" and v["summary"]["wins"] == 0


def row(pnl, seen=None, opened="2026-12-22T10:00:00-05:00", side="long"):
    return {"pnl": pnl, "side": side, "seen": seen, "opened": opened, "ended": "Stop hit", "symbol": "MES"}


def test_summary_groups_and_breakeven():
    good = pj.describe(chart(), "buy", 7000.0, NOW)
    s = pj.summary([row(30, good), row(-10, good), row(-10, side="short"), row(0, opened="2026-12-22T19:00:00-05:00")])
    assert (s["trades"], s["wins"], s["total"], s["average"]) == (4, 1, 10, 2.5)
    assert s["needed"] == 25.0
    g = {x["title"]: x["rows"] for x in s["groups"]}
    assert g["Checklist"][0] == {"name": "All four met", "trades": 2, "wins": 1, "total": 20, "average": 10.0}
    assert g["Checklist"][-1]["name"] == pj.UNKNOWN
    assert [(r["name"], r["trades"], r["total"]) for r in g["Long vs short"]] == [("Long", 3, 20), ("Short", 1, -10)]
    assert {r["name"] for r in g["Time of day"]} == {"Morning (9:30–11:30 AM)", "Night (6 PM–3 AM)"}
    assert all(sum(r["trades"] for r in rows) == 4 for rows in g.values())
    assert pj.summary([row(5)])["needed"] is None
    assert g["Level strength"][0]["name"] == "Strong level"
    before = {k: v for k, v in good.items() if k != "strength"}      # tagged before strength existed
    assert pj._strength(row(1, before)) == pj.UNKNOWN


@pytest.mark.parametrize("hour,minute,name", [(2, 59, "Night"), (3, 0, "London"), (9, 29, "Pre"), (9, 30, "Morning"),
                                              (15, 59, "Afternoon"), (17, 0, "After"), (18, 0, "Night")])
def test_time_of_day(hour, minute, name):
    assert pj._time({"opened": f"2026-12-22T{hour:02}:{minute:02}:00-05:00"}).startswith(name)


def test_notes_and_past_games(market):  # noqa: F811
    pf.order("buy", "MES", 1)
    pf.order("sell", "MES", 1)
    pj.note("f0", "  chased it ")
    assert pj.view()["trades"][0]["note"] == "chased it"
    for bad in ("f1", "s0", None, "zz"):
        with pytest.raises(ValueError):
            pj.note(bad, "x")
    with pytest.raises(ValueError):
        pj.note("f0", "x" * 501)
    pt.reset(5000)
    v = pj.view("futures")
    assert (v["count"], v["trades"][0]["id"], v["trades"][0]["note"]) == (1, None, "chased it")
    assert pj.view("shares")["count"] == 0


def test_routes(market, monkeypatch):  # noqa: F811
    from blueprints.practice_bp import practice_bp
    app = Flask(__name__)
    app.register_blueprint(practice_bp)
    c = app.test_client()
    monkeypatch.setattr(practice_charts, "candles", lambda s, f: chart(frame=f))
    r = c.post("/api/practice/futures/order", json={"side": "buy", "root": "MES", "qty": 1, "client_id": "x", "frame": "1"})
    assert r.status_code == 200 and pt._load()["futures"][0]["seen"]["frame"] == "1"
    monkeypatch.setattr(practice_charts, "candles", lambda *a: 1 / 0)
    c.post("/api/practice/futures/order", json={"side": "sell", "root": "MES", "qty": 1, "close_only": True, "client_id": "y"})
    assert c.get("/api/practice/journal?market=futures").get_json()["count"] == 1
    assert c.post("/api/practice/journal/note", json={"id": "f0", "note": "ok"}).status_code == 200
    assert c.post("/api/practice/journal/note", json={"id": "f9", "note": "ok"}).status_code == 400
    assert c.get("/api/practice/journal?market=zzz").status_code == 400
