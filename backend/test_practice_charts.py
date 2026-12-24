"""Day Trader charts: history, the futures recording and the lines on them."""
from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest

import accounts
import config
import data_handler
import practice_charts as pc
import practice_futures as pf
import practice_signals
import practice_trading as pt
import schwab_api

T0 = datetime(2026, 12, 22, 9, 30, tzinfo=pt.ET).timestamp()


def frame(closes, start="2026-12-22 09:30", freq="5min", volume=100):
    idx = pd.date_range(start, periods=len(closes), freq=freq, tz="America/New_York")
    return pd.DataFrame({"Open": closes, "High": [c + 1 for c in closes], "Low": [c - 1 for c in closes],
                         "Close": closes, "Volume": volume}, index=idx)


@pytest.fixture
def feed(tmp_path, monkeypatch):
    class Client:
        bars, calls = {}, []

        def get_intraday_bars(self, symbol, minutes, days_back, extended):
            self.calls.append((symbol, minutes, days_back, extended))
            if symbol not in self.bars:
                raise schwab_api.SchwabError("empty response")
            return self.bars[symbol]
    client = Client()
    client.bars, client.calls = {}, []
    monkeypatch.setattr(pt, "STORE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "demo_enabled", lambda: False)
    monkeypatch.setattr(accounts, "active_id", lambda: "primary")
    monkeypatch.setattr(data_handler, "client", lambda: client)
    monkeypatch.setattr(pt, "_now", lambda: datetime(2026, 12, 22, 11, 0, tzinfo=pt.ET))
    pc._cache.clear(), pc._recorded.clear(), pc._bigger.clear()
    yield client
    pc._cache.clear(), pc._recorded.clear(), pc._bigger.clear()


def test_share_candles_with_lines_and_cache(feed):
    feed.bars["SPY"] = frame([100.0] * 25)
    r = pc.candles("spy", "5")
    assert (r["source"], len(r["candles"])) == ("schwab", 25)
    c = r["candles"]
    assert c[0]["t"] == int(T0 * 1000)
    assert c[7]["ema9"] is None and c[8]["ema9"] == 100.0
    assert c[18]["ema20"] is None and c[19]["ema20"] == 100.0
    pc.candles("SPY", "5")
    assert feed.calls == [("SPY", 5, 4, False)]


def test_vwap_restarts_each_session():
    rows = pc._rows(pd.concat([frame([100.0, 200.0], "2026-12-21 15:50"), frame([300.0])]))
    rows[1]["v"] = 300
    assert [r["vwap"] for r in pc.add_lines(rows, "5", False)] == [100.0, 175.0, 300.0]


def test_futures_session_starts_at_six_pm():
    rows = pc._rows(frame([100.0, 200.0, 300.0], "2026-12-21 16:55", "65min"))   # 16:55, 18:00, 19:05
    assert [r["vwap"] for r in pc.add_lines(rows, "5", True)] == [100.0, 200.0, 250.0]


def test_futures_use_schwab_history_when_there_is_any(feed):
    feed.bars["/MESH27"] = frame([7000.0] * 3)
    r = pc.candles("MES", "1")
    assert (r["source"], len(r["candles"])) == ("schwab", 3)
    assert feed.calls[0][3] is True


def test_futures_fall_back_to_recorded_prices(feed):
    for seconds, price in ((0, 7000), (20, 7004), (40, 6998), (60, 7001), (300, 7010)):
        pc.record("/MESH27", float(price), T0 + seconds)
    one = pc.candles("MES", "1")
    assert one["source"] == "recorded"
    assert [(c["o"], c["h"], c["l"], c["c"]) for c in one["candles"]] == [
        (7000, 7004, 6998, 6998), (7001, 7001, 7001, 7001), (7010, 7010, 7010, 7010)]
    assert one["candles"][0]["vwap"] is None
    five = pc.candles("MES", "5")["candles"]
    assert [(c["o"], c["h"], c["l"], c["c"]) for c in five] == [(7000, 7004, 6998, 7001), (7010, 7010, 7010, 7010)]
    pc.candles("MES", "1")
    assert len(feed.calls) == 2          # the miss is remembered


def test_recording_is_bounded(feed, monkeypatch):
    monkeypatch.setattr(pc, "RECORDED_MINUTES", 3)
    for m in range(10):
        pc.record("/MESH27", 1.0 + m, T0 + 60 * m)
    assert [c["c"] for c in pc.candles("MES", "1")["candles"]] == [8.0, 9.0, 10.0]


def test_live_futures_quotes_feed_the_recording(feed, monkeypatch):
    import time
    feed.get_quotes = lambda s: {c: {"last": 7000.0, "quoteTimeMs": time.time() * 1000} for c in s}
    pf._cache.clear()
    pf.quotes(["/MESH27"])
    assert len(pc._recorded["/MESH27"]) == 1
    feed.get_quotes = lambda s: {c: {"last": 7000.0, "quoteTimeMs": 0} for c in s}
    pf._cache.clear(), pc._recorded.clear()
    pf.quotes(["/MESH27"])
    assert not pc._recorded              # a stale price is not a candle
    pf._cache.clear()


def test_day_view_and_no_history(feed, monkeypatch):
    daily = frame([10.0, 11.0], "2026-12-21", "D").tz_localize(None)
    monkeypatch.setattr(data_handler, "get_daily", lambda s: daily)
    r = pc.candles("SPY", "day")
    assert r["source"] == "daily" and r["candles"][1]["vwap"] is None
    assert datetime.fromtimestamp(r["candles"][1]["t"] / 1000, pt.ET).day == 22
    assert pc.candles("SPY", "1") == {"symbol": "SPY", "frame": "1", "source": "none", "read": None,
                                        "extras": None, "levels": [], "outlook": None, "candles": []}


def test_bad_requests(feed):
    for args in (("SPY", "2"), ("MES", "day"), ("$$", "5")):
        with pytest.raises(ValueError):
            pc.candles(*args)


def test_client_can_reach_back_and_include_extended_hours(monkeypatch):
    seen = {}

    class Resp:
        status_code, text = 200, ""

        def json(self):
            return {"candles": [{"datetime": 1, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}]}
    monkeypatch.setattr(schwab_api, "_request", lambda *a, **k: seen.update(k["params"]) or Resp())
    c = schwab_api.SchwabClient()
    monkeypatch.setattr(c, "_token", lambda: "tok")
    c.get_intraday_bars("SPY")
    today, regular = seen["startDate"], seen["needExtendedHoursData"]
    c.get_intraday_bars("SPY", days_back=4, extended=True)
    assert 3.9 <= (today - seen["startDate"]) / 86_400_000 <= 4.1
    assert (regular, seen["needExtendedHoursData"]) == ("false", "true")


def test_a_blank_candle_is_dropped_without_shifting_the_rest():
    df = frame([100.0, 101.0, 102.0])
    df.iloc[1, 0] = float("nan")
    df.iloc[2, 4] = float("nan")
    rows = pc._rows(df)
    assert [r["t"] for r in rows] == [int(T0 * 1000), int((T0 + 600) * 1000)]
    assert (rows[1]["c"], rows[1]["v"]) == (102.0, 0.0)


def test_the_next_chart_size_up(feed, monkeypatch):
    feed.bars["SPY"] = frame([100.0 + i for i in range(30)], freq="15min", start="2026-12-21 09:30")
    assert pc.bigger("spy", "5") == {"frame": "15", "direction": "up"}
    pc._cache.clear()
    pc.bigger("SPY", "5")
    assert feed.calls == [("SPY", 15, 14, False)]                    # kept for a minute
    assert pc.bigger("SPY", "1")["frame"] == "5"
    assert pc.bigger("SPY", "15") is None and pc.bigger("SPY", "day") is None
    assert pc.bigger("MES", "5") is None                             # no history: no opinion


def test_the_chart_route_survives_without_a_bigger_chart(feed, monkeypatch):
    from flask import Flask
    from blueprints.practice_bp import practice_bp
    app = Flask(__name__)
    app.register_blueprint(practice_bp)
    feed.bars["SPY"] = frame([100.0] * 30)
    monkeypatch.setattr(practice_signals, "read", lambda rows, **k: 1 / 0 if k["minutes"] == 15 else None)
    r = app.test_client().get("/api/practice/chart?symbol=SPY&frame=5")
    assert (r.status_code, r.get_json()["bigger"]) == (200, None)
