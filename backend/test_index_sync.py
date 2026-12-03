"""index_sync — the book vs Schwab side by side (read-only, zero authority)."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))

import config  # noqa: E402
import index_ledger  # noqa: E402
import index_sync  # noqa: E402
import strategy_mode  # noqa: E402

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


def _state(broker_view=None, as_of="2026-12-01T12:00:00", ok=True, proposals=()):
    st = {"metadata": {}, "executions": [], "positions": [],
          "ingestion": {"proposals": list(proposals)}}
    if broker_view is not None:
        st["reconciliation"] = {"last": {"broker_ok": ok, "as_of": as_of, "broker_view": broker_view}}
    return st


def _eq(t, q):
    return {"underlying": t, "instrument_type": "EQUITY", "quantity": q}


def _patch(monkeypatch, book, reserve=500.0, demo=False, configured=True):
    import schwab_api
    monkeypatch.setattr(index_ledger, "owned_shares", lambda state: dict(book))
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda state: reserve)
    monkeypatch.setattr(config, "demo_enabled", lambda: demo)
    monkeypatch.setattr(schwab_api, "configured", lambda: configured)


def test_in_sync_book_and_schwab(monkeypatch):
    _patch(monkeypatch, {"SPY": 200, "NVDA": 500})
    st = _state([_eq("SPY", 200), _eq("NVDA", 500)])
    out = index_sync.status(st, cash={"amount": 12500.0, "source": "schwab"}, now=NOW)
    assert out["connected"] and out["in_sync"] and out["holdings_fresh"]
    assert out["holdings"] == [{"ticker": "SPY", "book_shares": 200, "schwab_shares": 200,
                                "difference": 0, "pending_trades": 0}]     # NVDA is not a deck fund
    c = out["cash"]
    assert {k: c[k] for k in ("amount", "source", "error", "reserve", "spendable", "put_set_aside")} == \
        {"amount": 12500.0, "source": "schwab", "error": None, "reserve": 500.0, "spendable": 12000.0,
         "put_set_aside": 0.0}


def test_shares_at_schwab_the_book_has_not_booked(monkeypatch):
    _patch(monkeypatch, {"SPY": 100})
    st = _state([_eq("SPY", 300), _eq("QQQM", 40)],
                proposals=[{"ticker": "SPY", "proposal_id": "p1"}, {"ticker": "NVDA", "proposal_id": "p2"}])
    out = index_sync.status(st, cash={"amount": 0, "source": "schwab"}, now=NOW)
    by = {r["ticker"]: r for r in out["holdings"]}
    assert by["SPY"]["difference"] == 200 and by["SPY"]["pending_trades"] == 1
    assert by["QQQM"] == {"ticker": "QQQM", "book_shares": 0, "schwab_shares": 40,
                          "difference": 40, "pending_trades": 0}
    assert out["pending_trades"] == 1 and out["mismatches"] == 2 and not out["in_sync"]


def test_unknown_or_stale_holdings_and_demo(monkeypatch):
    _patch(monkeypatch, {"IWM": 100}, demo=True)
    out = index_sync.status(_state(), cash={"amount": 3000.0, "source": "manual"}, now=NOW)
    assert out["demo"] and not out["connected"] and not out["holdings_known"]
    assert out["holdings"][0]["schwab_shares"] is None and out["holdings"][0]["difference"] is None
    assert not out["in_sync"]
    stale = index_sync.status(_state([_eq("IWM", 100)], as_of="2026-11-25T12:00:00"),
                              cash={"amount": 1.0, "source": "manual"}, now=NOW)
    assert stale["holdings_known"] and not stale["holdings_fresh"]


def test_sync_api(tmp_path, monkeypatch):
    import app as app_module
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    r = app_module.app.test_client().get("/api/index/sync")
    body = r.get_json()
    assert r.status_code == 200 and body["authority"] == "none" and "cash" in body



def test_free_cash_sets_aside_the_puts_like_the_farm(monkeypatch):
    """The Bank's "Free to build" used to subtract only the call reserve, showing
    the cash securing open puts as free."""
    import fund_deck
    _patch(monkeypatch, {}, reserve=0.0)
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st=None: [{"funds": [{"ticker": "EEM"}]}])
    st = _state([])
    st["executions"] = [{"id": f"p{i}", "action": "put_opened", "ticker": "EEM", "strike": 59.5,
                         "expiration": "2026-12-11", "contracts": 1, "premium_total": 60.0,
                         "strategy": "csp_flywheel", "date": f"2026-12-0{i}T15:00:00Z"} for i in (1, 2, 3)]
    out = index_sync.status(st, cash={"amount": 23640.0, "source": "manual"}, now=NOW)
    assert out["cash"]["put_set_aside"] == 17850.0 and out["cash"]["spendable"] == 5790.0
