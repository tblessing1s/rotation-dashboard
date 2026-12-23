"""The Freedom game screen must not wait on a provider: cached reads, one batched
quote request, a shared per-account cache that recomputes when the book changes."""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))

import pandas as pd  # noqa: E402
import pytest  # noqa: E402

import config  # noqa: E402
import data_handler  # noqa: E402


def _frame(close=50.0):
    idx = pd.bdate_range(end="2026-12-22", periods=5)
    return pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close, "Volume": 1}, index=idx)


@pytest.fixture
def providers(monkeypatch):
    """Providers that fail the test if touched; caches empty."""
    hits = {"fetch": 0, "quote": 0, "quotes": 0}
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(data_handler, "_fetch", lambda s: (hits.__setitem__("fetch", hits["fetch"] + 1), _frame())[1])
    monkeypatch.setattr(data_handler.schwab_api, "market_configured", lambda: True)

    class _Client:
        def get_quote(self, s):
            hits["quote"] += 1
            return {"last": 51.0}

        def get_quotes(self, syms):
            hits["quotes"] += 1
            return {s: {"last": 51.0} for s in syms}
    monkeypatch.setattr(data_handler, "client", lambda: _Client())
    data_handler.clear_quote_cache()
    data_handler._mem_cache.clear()
    return hits


def test_cached_reads_serve_a_stale_frame_and_never_fetch(providers, monkeypatch):
    monkeypatch.setattr(data_handler, "_read_cache", lambda s: _frame(42.0))
    monkeypatch.setattr(data_handler, "_is_fresh", lambda p, max_age_hours=12: False)    # a day old
    with data_handler.cached_reads():
        df = data_handler.get_daily("EEM")
    assert float(df["Close"].iloc[-1]) == 42.0 and providers["fetch"] == 0
    # Outside the mode a stale frame is re-fetched, as before.
    data_handler._mem_cache.clear()
    data_handler.get_daily("EEM")
    assert providers["fetch"] == 1


def test_cached_reads_use_a_recent_quote_else_the_last_close_and_never_call_schwab(providers, monkeypatch):
    monkeypatch.setattr(data_handler, "_read_cache", lambda s: _frame(42.0))
    data_handler._remember_quote("EEM", {"symbol": "EEM", "price": 57.5, "source": "schwab"})
    clock = [1000.0]
    monkeypatch.setattr(data_handler, "_quote_clock", lambda: clock[0])
    data_handler._quote_cache["EEM"] = (1000.0, {"symbol": "EEM", "price": 57.5, "source": "schwab"})
    clock[0] += 120                                    # 2 minutes old: past the 5 s TTL, inside the view's 5 min
    with data_handler.cached_reads():
        assert data_handler.latest_quote("EEM")["price"] == 57.5
        assert data_handler.latest_quote("SCHD")["source"] == "cache"      # never quoted: the last close
        out = data_handler.latest_quotes(["EEM", "SCHD", "XLF"])
    assert out["EEM"]["price"] == 57.5 and out["XLF"]["source"] == "cache"
    assert providers["quote"] == 0 and providers["quotes"] == 0
    clock[0] += 400                                    # past the view's limit too: falls back to the close
    with data_handler.cached_reads():
        assert data_handler.latest_quote("EEM")["source"] == "cache"


def test_prime_quotes_is_one_batched_request_for_only_the_stale_ones(providers, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(data_handler, "_quote_clock", lambda: clock[0])
    data_handler._quote_cache["EEM"] = (1000.0, {"symbol": "EEM", "price": 57.5, "source": "schwab"})
    clock[0] += 10                                     # EEM is 10 s old: fresh enough
    assert data_handler.prime_quotes(["EEM", "SCHD", "XLF", "SPY"]) == 3
    assert providers["quotes"] == 1 and providers["quote"] == 0
    assert data_handler.prime_quotes(["EEM", "SCHD", "XLF", "SPY"]) == 0       # all fresh now
    assert providers["quotes"] == 1
    monkeypatch.setattr(data_handler.schwab_api, "market_configured", lambda: False)
    assert data_handler.prime_quotes(["NEW"]) == 0


def test_a_failed_priming_read_never_raises(providers, monkeypatch):
    class _Boom:
        def get_quotes(self, syms):
            raise RuntimeError("429")
    monkeypatch.setattr(data_handler, "client", lambda: _Boom())
    assert data_handler.prime_quotes(["EEM", "SCHD"]) == 2


def test_regime_in_a_view_serves_the_last_value_and_refreshes_behind(monkeypatch):
    import screening
    computed = []
    monkeypatch.setattr(screening, "_compute_regime", lambda: (computed.append(1), {"status": "yellow", "vix": 18})[1])
    screening._results.pop("regime", None)
    started = []
    monkeypatch.setattr(screening, "_refresh_regime_in_background", lambda: started.append(1))
    with data_handler.cached_reads():
        assert screening.regime() == {"status": None, "warming": True}      # cold: nothing to show yet
    assert started == [1] and computed == []                                  # ...and nothing computed inline
    screening._results["regime"] = (time.time() - 10_000, {"status": "red", "vix": 30})
    with data_handler.cached_reads():
        assert screening.regime()["status"] == "red"                          # stale: shown
    assert len(started) == 2 and computed == []
    screening._results["regime"] = (time.time(), {"status": "green", "vix": 14})
    with data_handler.cached_reads():
        assert screening.regime()["status"] == "green"
    assert len(started) == 2                                                  # fresh: no refresh


def test_the_game_screen_is_shared_between_tabs_and_recomputed_when_the_book_changes(tmp_path, monkeypatch):
    from blueprints import index_bp
    state = tmp_path / "state.json"
    state.write_text("{}")
    monkeypatch.setattr(config, "active_state_path", lambda: str(state))
    monkeypatch.setattr(config, "GAME_VIEW_CACHE_SECONDS", 20.0)
    index_bp._game_cache.clear()
    n = {"c": 0}

    def compute():
        n["c"] += 1
        time.sleep(0.05)
        return {"n": n["c"]}
    assert index_bp.cached_game_view(compute) == {"n": 1}
    assert index_bp.cached_game_view(compute) == {"n": 1}                     # a second tab: shared
    state.write_text('{"a": 1}')                                              # the book changed
    os.utime(state, (time.time() + 5, time.time() + 5))
    assert index_bp.cached_game_view(compute) == {"n": 2}
    monkeypatch.setattr(config, "GAME_VIEW_CACHE_SECONDS", 0.0)               # switched off: always fresh
    assert index_bp.cached_game_view(compute) == {"n": 3}


def test_tabs_that_arrive_together_share_one_computation(tmp_path, monkeypatch):
    from blueprints import index_bp
    state = tmp_path / "state.json"
    state.write_text("{}")
    monkeypatch.setattr(config, "active_state_path", lambda: str(state))
    monkeypatch.setattr(config, "GAME_VIEW_CACHE_SECONDS", 20.0)
    index_bp._game_cache.clear()
    n = {"c": 0}

    def compute():
        n["c"] += 1
        time.sleep(0.2)
        return {"n": n["c"]}
    out = []
    threads = [threading.Thread(target=lambda: out.append(index_bp.cached_game_view(compute))) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert n["c"] == 1 and out == [{"n": 1}] * 6


def test_the_endpoint_uses_the_fast_view(monkeypatch):
    import app as app_module
    import game
    called = []
    monkeypatch.setattr(game, "view_fast", lambda *a, **k: (called.append(1), {"ok": True})[1])
    r = app_module.app.test_client().get("/api/index/game")
    assert r.status_code == 200 and r.get_json() == {"ok": True} and called == [1]


def test_resolve_operating_cash_writes_only_its_own_field(tmp_path, monkeypatch):
    """The state it was handed was loaded before the Schwab read; saving it whole could
    undo a fill booked in between."""
    import account_gate
    import logging_handler as log
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    log.save_state({"metadata": {"operating_cash": 100.0}, "executions": []})
    stale = log.load_state()
    log.mutate_state(lambda st: st["executions"].append({"id": "booked-meanwhile", "action": "buy_shares"}))

    class _C:
        def cash_balance(self):
            return 250.0
    monkeypatch.setattr(account_gate.schwab_api, "configured", lambda: True)
    monkeypatch.setattr(account_gate.data_handler, "broker_client", lambda: _C())
    out = account_gate.resolve_operating_cash(stale)
    assert out == {"amount": 250.0, "source": "schwab", "error": None}
    after = log.load_state()
    assert after["metadata"]["operating_cash"] == 250.0
    assert [e["id"] for e in after["executions"]] == ["booked-meanwhile"]      # not overwritten by the stale copy
    assert stale["metadata"]["operating_cash"] == 250.0                        # the caller's copy is in step
