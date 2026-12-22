"""Live prices for the Day Trader game: one WebSocket to Schwab's streamer.

Read-only market data (LEVELONE_EQUITIES / LEVELONE_FUTURES); it cannot trade. The
socket exists only while something ``want``s a symbol — an open Day Trader screen, or
the watcher guarding an open futures position — and closes about a minute after.

Nothing depends on it: ``quote`` answers None whenever the feed isn't healthy, and
callers go back to asking for quotes over HTTP. One connection serves every screen,
because Schwab limits how many streams a login may hold.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from urllib.parse import urlparse

import config
import data_handler
import practice_charts

logger = logging.getLogger(__name__)

WANT_SECONDS = 60          # a symbol is dropped this long after it was last wanted
MAX_AGE_SECONDS = {"LEVELONE_EQUITIES": 300, "LEVELONE_FUTURES": 60}   # to trade on
SILENCE_SECONDS = 30       # Schwab sends heartbeats; silence means the line is dead
BACKOFF_SECONDS = (2, 5, 15, 60)
REFUSED_SECONDS = 300      # Schwab refused the login: don't hammer it

# The streamer names fields by number, and the two services differ on the quote time.
FIELDS = {
    "LEVELONE_EQUITIES": {"1": "bid", "2": "ask", "3": "last", "34": "quoteTimeMs"},
    "LEVELONE_FUTURES": {"1": "bid", "2": "ask", "3": "last", "10": "quoteTimeMs"},
}

_cond = threading.Condition()      # guards everything below; notified on each change
_wants: dict[str, float] = {}
_quotes: dict[str, dict] = {}
_seq = 0                           # bumped on every price or book change
_book_rev = 0                      # bumped when the server itself closes a position
_last_message = 0.0
_connected = False
_client = None
_thread: threading.Thread | None = None


class Refused(RuntimeError):
    """Schwab answered the login with an error."""


def _service(symbol: str) -> str:
    return "LEVELONE_FUTURES" if symbol.startswith("/") else "LEVELONE_EQUITIES"


# --- for callers -----------------------------------------------------------
def want(symbols) -> None:
    """Keep these symbols streaming for the next minute, connecting if needed."""
    global _thread, _client
    if config.demo_enabled() or os.environ.get("CFM_PRACTICE_STREAM", "").strip() == "0":
        return
    client = data_handler.client()       # resolved here: the thread has no account bound
    with _cond:
        until = time.monotonic() + WANT_SECONDS
        for s in symbols:
            _wants[s] = until
        if _wants and (_thread is None or not _thread.is_alive()):
            _client = client
            _thread = threading.Thread(target=_run, name="practice-stream", daemon=True)
            _thread.start()


def healthy() -> bool:
    return _connected and time.monotonic() - _last_message < SILENCE_SECONDS


def quote(symbol: str) -> dict | None:
    """The streamed {last, bid, ask, quoteTimeMs}, or None to ask over HTTP."""
    with _cond:
        q = _quotes.get(symbol)
        return dict(q) if q and q.get("last") and not q.get("delayed") and healthy() else None


def tradable(symbol: str, q: dict) -> bool:
    """Is this quote recent enough to act on? (On connecting, Schwab sends the last
    quote it has, which during a halt can be hours old.)"""
    stamp = q.get("quoteTimeMs")
    return bool(stamp) and time.time() - stamp / 1000 <= MAX_AGE_SECONDS[_service(symbol)]


def wait(seq: int, timeout: float) -> int:
    """Block until something changed since ``seq`` (or the timeout); returns the new one."""
    with _cond:
        _cond.wait_for(lambda: _seq != seq, timeout)
        return _seq


def book_changed() -> None:
    """Tell open screens the server closed a position (a stop, a target, …)."""
    global _seq, _book_rev
    with _cond:
        _book_rev += 1
        _seq += 1
        _cond.notify_all()


def book_rev() -> int:
    return _book_rev


# --- the connection --------------------------------------------------------
def _connect(url: str):
    import websocket                     # lazy: without it the game just polls
    host = urlparse(url)
    # The access token is about to be sent here, so only ever to Schwab, encrypted.
    if host.scheme != "wss" or not (host.hostname or "").endswith(".schwabapi.com"):
        raise ValueError("unexpected streamer address")
    return websocket.create_connection(url, timeout=1)


def _is_timeout(e: Exception) -> bool:
    return isinstance(e, TimeoutError) or type(e).__name__ == "WebSocketTimeoutException"


def _handle(message: dict) -> None:
    """Fold one streamer message into the quotes. Updates carry only what changed."""
    global _seq
    for r in message.get("response", []):
        content = r.get("content") or {}
        if content.get("code") not in (0, None) and r.get("command") != "LOGIN":
            logger.warning("streamer %s %s: %s", r.get("service"), r.get("command"), content.get("msg"))
    changed = False
    with _cond:
        for block in message.get("data", []):
            names = FIELDS.get(block.get("service"))
            if not names:
                continue
            for item in block.get("content", []):
                q = _quotes.setdefault(item.get("key"), {})
                if "delayed" in item:
                    q["delayed"] = bool(item["delayed"])
                for number, name in names.items():
                    if item.get(number) is not None:
                        q[name] = item[number]
                        changed = True
                if block["service"] == "LEVELONE_FUTURES" and item.get("3") and not q.get("delayed") \
                        and tradable(item["key"], q):
                    practice_charts.record(item["key"], float(item["3"]))
        if changed:
            _seq += 1
            _cond.notify_all()


def _session() -> None:
    """One connection, from login until nothing is wanted or the line fails."""
    global _connected, _last_message
    info = _client.streamer_info()
    ws = _connect(info["streamerSocketUrl"])
    count = 0

    def send(service: str, command: str, parameters: dict) -> None:
        nonlocal count
        count += 1
        ws.send(json.dumps({"requests": [{
            "requestid": str(count), "service": service, "command": command,
            "SchwabClientCustomerId": info["schwabClientCustomerId"],
            "SchwabClientCorrelId": info["schwabClientCorrelId"], "parameters": parameters}]}))

    try:
        send("ADMIN", "LOGIN", {"Authorization": _client._token(),
                                "SchwabClientChannel": info["schwabClientChannel"],
                                "SchwabClientFunctionId": info["schwabClientFunctionId"]})
        subscribed: dict[str, set] = {s: set() for s in FIELDS}
        logged_in, _last_message = False, time.monotonic()
        while True:
            try:
                raw = ws.recv()
                if not raw:
                    raise ConnectionError("the streamer closed the connection")
                message = json.loads(raw)
                _last_message = time.monotonic()
                for r in message.get("response", []):
                    if r.get("command") == "LOGIN":
                        content = r.get("content") or {}
                        if content.get("code") != 0:
                            raise Refused(str(content.get("msg"))[:200])
                        logged_in = _connected = True
                _handle(message)
            except Exception as e:  # noqa: BLE001 — a quiet second is normal
                if not _is_timeout(e):
                    raise
            if time.monotonic() - _last_message > SILENCE_SECONDS:
                raise ConnectionError("the streamer went quiet")
            if not logged_in:
                continue
            with _cond:
                now = time.monotonic()
                for s in [s for s, until in _wants.items() if until < now]:
                    del _wants[s]
                    _quotes.pop(s, None)
                if not _wants:
                    return
                desired = {service: {s for s in _wants if _service(s) == service} for service in FIELDS}
            for service, symbols in desired.items():
                if symbols == subscribed[service]:
                    continue
                if symbols:                    # SUBS replaces the service's whole list
                    send(service, "SUBS", {"keys": ",".join(sorted(symbols)),
                                           "fields": ",".join(["0", *FIELDS[service]])})
                else:
                    send(service, "UNSUBS", {"keys": ",".join(sorted(subscribed[service]))})
                subscribed[service] = symbols
    finally:
        with _cond:
            _connected = False
            _quotes.clear()
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass


def _run() -> None:
    global _thread
    failures = 0
    while True:
        started, pause = time.monotonic(), 0
        try:
            _session()
        except Refused as e:
            logger.warning("Schwab refused the price stream: %s", e)
            pause = REFUSED_SECONDS
        except Exception as e:  # noqa: BLE001 — the game keeps going over HTTP
            failures = 0 if time.monotonic() - started > 120 else failures
            pause = BACKOFF_SECONDS[min(failures, len(BACKOFF_SECONDS) - 1)]
            failures += 1
            logger.info("price stream dropped (retry in %ss): %s: %s", pause, type(e).__name__, e)
        time.sleep(pause)
        with _cond:
            now = time.monotonic()
            for s in [s for s, until in _wants.items() if until < now]:
                del _wants[s]
            if not _wants:
                _thread = None
                return
