"""The Day Trader price stream: protocol, fallback, lifetime and the browser feed."""
from __future__ import annotations

import json
import queue
import time

import pytest
from flask import Flask

import config
import data_handler
import practice_charts as pc
import practice_futures as pf
import practice_stream as ps
import practice_trading as pt
import schwab_api
from blueprints import practice_bp as bp

MES = "/MESH27"
INFO = {"streamerSocketUrl": "wss://streamer-api.schwabapi.com/ws", "schwabClientCustomerId": "cust",
        "schwabClientCorrelId": "corr", "schwabClientChannel": "N9", "schwabClientFunctionId": "APIAPP"}


class Socket:
    """Answers the login; the test pushes everything else."""

    def __init__(self, code=0):
        self.sent, self.inbox, self.code, self.closed = [], queue.Queue(), code, False

    def send(self, raw):
        r = json.loads(raw)["requests"][0]
        self.sent.append(r)
        if r["command"] == "LOGIN":
            self.push({"response": [{"service": "ADMIN", "command": "LOGIN",
                                     "content": {"code": self.code, "msg": "x"}}]})

    def push(self, message):
        self.inbox.put(json.dumps(message))

    def recv(self):
        try:
            item = self.inbox.get(timeout=0.02)
        except queue.Empty:
            raise TimeoutError from None
        if item is None:
            raise ConnectionError("dropped")
        return item

    def close(self):
        self.closed = True

    def subs(self):
        return [r for r in self.sent if r["command"] == "SUBS"]


def data(service, key, **fields):
    return {"data": [{"service": service, "content": [
        {"key": key, "delayed": False, **{k.strip("_"): v for k, v in fields.items()}}]}]}


def until(check, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def line(monkeypatch):
    class Client:
        def streamer_info(self):
            return INFO

        def _token(self):
            return "tok"

        def get_quotes(self, symbols):
            return {s: {"last": 1.0, "quoteTimeMs": time.time() * 1000} for s in symbols}

    sockets = []

    def connect(url):
        sockets.append(Socket(line_code[0]))
        return sockets[-1]
    line_code = [0]
    sockets_api = type("Line", (), {"sockets": sockets, "code": line_code})
    monkeypatch.setenv("CFM_PRACTICE_STREAM", "1")
    monkeypatch.setattr(config, "demo_enabled", lambda: False)
    monkeypatch.setattr(data_handler, "client", lambda: Client())
    monkeypatch.setattr(ps, "_connect", connect)
    monkeypatch.setattr(ps, "BACKOFF_SECONDS", (0.01,))
    monkeypatch.setattr(ps, "WANT_SECONDS", 5)
    pc._recorded.clear()
    yield sockets_api
    with ps._cond:
        ps._wants.clear()
    assert until(lambda: ps._thread is None)       # nothing wanted: the thread ends
    assert all(s.closed for s in sockets)
    pc._recorded.clear()


def now_ms():
    return int(time.time() * 1000)


def test_login_subscribe_and_partial_updates(line):
    ps.want(["SPY", MES])
    assert until(lambda: line.sockets and len(line.sockets[0].subs()) == 2)
    s = line.sockets[0]
    login = s.sent[0]
    assert login["parameters"] == {"Authorization": "tok", "SchwabClientChannel": "N9", "SchwabClientFunctionId": "APIAPP"}
    assert login["SchwabClientCustomerId"] == "cust"
    assert {r["service"]: r["parameters"]["keys"] for r in s.subs()} == {"LEVELONE_EQUITIES": "SPY", "LEVELONE_FUTURES": MES}
    stamp = now_ms()
    s.push(data("LEVELONE_EQUITIES", "SPY", _1=99.9, _2=100.1, _3=100.0, _34=stamp))
    s.push(data("LEVELONE_EQUITIES", "SPY", _2=100.2))
    assert until(lambda: (ps.quote("SPY") or {}).get("ask") == 100.2)
    assert ps.quote("SPY") == {"delayed": False, "bid": 99.9, "ask": 100.2, "last": 100.0, "quoteTimeMs": stamp}
    # both games price from it, and only what isn't streamed is asked for over HTTP
    assert pt.quotes(["SPY", "QQQ"])["SPY"]["ask"] == 100.2
    assert pt.quotes(["SPY", "QQQ"])["QQQ"]["price"] == 1.0


def test_futures_ticks_fill_the_chart_but_an_old_snapshot_does_not(line):
    ps.want([MES])
    assert until(lambda: line.sockets and line.sockets[0].subs())
    s = line.sockets[0]
    s.push(data("LEVELONE_FUTURES", MES, _3=6900.0, _10=now_ms() - 3_600_000))
    assert until(lambda: ps.quote(MES))
    assert not pc._recorded and pf.quotes([MES])[MES]["live"] is False
    s.push(data("LEVELONE_FUTURES", MES, _3=7000.0, _10=now_ms()))
    assert until(lambda: pf.quotes([MES])[MES]["live"])
    assert list(pc._recorded[MES].values())[0]["o"] == 7000.0


def test_changing_symbols_resubscribes_the_whole_list(line):
    ps.want(["SPY"])
    assert until(lambda: line.sockets and line.sockets[0].subs())
    ps.want(["QQQ"])
    assert until(lambda: len(line.sockets[0].subs()) == 2)
    assert line.sockets[0].subs()[1]["parameters"]["keys"] == "QQQ,SPY"


def test_a_dropped_line_falls_back_then_reconnects(line):
    ps.want(["SPY"])
    assert until(lambda: line.sockets and line.sockets[0].subs())
    line.sockets[0].push(data("LEVELONE_EQUITIES", "SPY", _3=100.0, _34=now_ms()))
    assert until(lambda: ps.quote("SPY"))
    line.sockets[0].inbox.put(None)
    assert until(lambda: len(line.sockets) == 2 and line.sockets[1].subs())
    assert ps.quote("SPY") is None
    assert pt.quotes(["SPY"])["SPY"]["price"] == 1.0


def test_delayed_or_silent_data_is_not_used(line, monkeypatch):
    ps.want(["SPY"])
    assert until(lambda: line.sockets and line.sockets[0].subs())
    m = data("LEVELONE_EQUITIES", "SPY", _3=100.0, _34=now_ms())
    m["data"][0]["content"][0]["delayed"] = True
    line.sockets[0].push(m)
    assert until(lambda: ps._quotes.get("SPY"))
    assert ps.quote("SPY") is None
    line.sockets[0].push(data("LEVELONE_EQUITIES", "SPY", _3=100.0))
    assert until(lambda: ps.quote("SPY"))
    monkeypatch.setattr(ps, "SILENCE_SECONDS", -1)
    assert ps.quote("SPY") is None


def test_a_refused_login_is_not_hammered(line, monkeypatch):
    monkeypatch.setattr(ps, "REFUSED_SECONDS", 0.3)
    line.code[0] = 3
    ps.want(["SPY"])
    assert until(lambda: line.sockets and line.sockets[0].closed)
    time.sleep(0.1)
    assert len(line.sockets) == 1 and not ps.healthy()


def test_the_token_only_goes_to_schwab():
    for url in ("ws://streamer-api.schwabapi.com/ws", "wss://evil.example/ws", "wss://xschwabapi.com/ws"):
        with pytest.raises(ValueError):
            ps._connect(url)


def test_off_in_demo_and_by_switch(line, monkeypatch):
    monkeypatch.setenv("CFM_PRACTICE_STREAM", "0")
    ps.want(["SPY"])
    monkeypatch.setenv("CFM_PRACTICE_STREAM", "1")
    monkeypatch.setattr(config, "demo_enabled", lambda: True)
    ps.want(["SPY"])
    assert ps._thread is None and not ps._wants


@pytest.mark.parametrize("wrap", [lambda i: {"streamerInfo": [i]}, lambda i: [{"streamerInfo": [i]}]])
def test_streamer_info_shapes(monkeypatch, wrap):
    class Resp:
        status_code, text = 200, ""

        def json(self):
            return wrap(INFO)
    monkeypatch.setattr(schwab_api, "_request", lambda *a, **k: Resp())
    c = schwab_api.SchwabClient()
    monkeypatch.setattr(c, "_token", lambda: "tok")
    assert c.streamer_info() == INFO


def test_browser_feed_sends_changes_only(line, monkeypatch):
    monkeypatch.setattr(bp, "PUSH_SECONDS", 0)
    ps.want(["SPY"])
    assert until(lambda: line.sockets and line.sockets[0].subs())
    line.sockets[0].push(data("LEVELONE_EQUITIES", "SPY", _3=100.0, _34=now_ms()))
    assert until(lambda: ps.quote("SPY"))
    feed = bp._events({"SPY": "SPY"}, 5)
    assert next(feed).startswith("retry:")
    first = json.loads(next(feed)[6:])
    assert first["live"] and first["quotes"]["SPY"]["last"] == 100.0 and first["quotes"]["SPY"]["live"]
    ps.book_changed()
    second = json.loads(next(feed)[6:])
    assert second["rev"] == first["rev"] + 1 and second["quotes"] == {}


def test_browser_feed_is_limited_and_releases_its_place(line, monkeypatch):
    monkeypatch.setattr(bp, "STREAM_SECONDS", 0)
    app = Flask(__name__)
    app.register_blueprint(bp.practice_bp)
    c = app.test_client()
    for _ in range(5):                       # each one gives its place back
        r = c.get("/api/practice/stream?symbols=SPY")
        assert r.status_code == 200 and r.mimetype == "text/event-stream"
        r.close()
    held = [bp._viewers.acquire(blocking=False) for _ in range(3)]
    try:
        assert held == [True] * 3
        assert c.get("/api/practice/stream?symbols=SPY").status_code == 503
    finally:
        for _ in held:
            bp._viewers.release()
    assert c.get("/api/practice/stream?symbols=$$").status_code == 400
