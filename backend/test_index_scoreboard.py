"""index_scoreboard — premium per block, weeks per block, free shares."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))

import index_scoreboard as sb  # noqa: E402

TODAY = date(2026, 12, 2)


def _st(execs):
    for i, e in enumerate(execs):
        e.setdefault("id", f"e{i:03d}")
        e.setdefault("mode", "logged")
    return {"executions": execs}


def _buy(t, q, d, px):
    return {"action": "buy_shares", "ticker": t, "qty": q, "price_per_share": px,
            "execution_total": q * px, "date": f"{d}T15:00:00Z", "stock_price": px}


def _put(action, d, strike=200.0, exp="2026-10-09", **kw):
    e = {"action": action, "ticker": "IWM", "strike": strike, "expiration": exp, "contracts": 1,
         "strategy": "csp_flywheel", "date": f"{d}T15:00:00Z"}
    e.update(kw)
    return e


def _call(d, amt):
    return {"action": "close_short", "ticker": "IWM", "contracts": 1, "net_juice_total": amt,
            "date": f"{d}T15:00:00Z"}


def _case():
    return _st([
        _buy("IWM", 100, "2026-06-01", 210),                          # block 1, bought
        _put("put_opened", "2026-09-28", exp="2026-10-02", premium_total=300.0, commission=1.0),
        _put("put_closed", "2026-10-02", exp="2026-10-02", reason="expired_worthless", debit_total=0),
        _put("put_opened", "2026-10-05", exp="2026-10-09", premium_total=250.0, commission=1.0),
        _put("put_assigned", "2026-10-10", exp="2026-10-09", shares_received=100,
             assignment_date="2026-10-10", cost_basis_per_share=200.0),   # block 2, assigned
        _call("2026-08-14", 120.0),                                   # only block 1 held
        _call("2026-11-13", 200.0),                                   # split across 2 blocks
        _put("put_opened", "2026-11-23", exp="2026-11-27", strike=205.0, premium_total=280.0),
        _put("put_closed", "2026-11-27", exp="2026-11-27", strike=205.0, reason="expired_worthless"),
        _buy("IWM", 30, "2026-11-30", 220),                           # next block, in progress
        {"action": "dividend_income", "ticker": "IWM", "amount": 55.0, "pay_date": "2026-09-30",
         "date": "2026-09-30T12:00:00Z"},
    ])


def test_blocks_premium_and_paid_pct():
    s = sb.scoreboard(_case(), ["IWM"], {"IWM": 220.0}, TODAY)
    b1, b2 = s["blocks"]
    assert (b1["n"], b1["how"], b1["cost"]) == (1, "bought", 21000.0)
    assert b1["put_premium"] == 0 and b1["call_premium"] == 220.0      # 120 + 200/2
    assert b1["paid_pct"] == round(220 / 21000 * 100, 1)
    assert (b2["n"], b2["how"], b2["cost"], b2["complete"]) == (2, "assigned", 20000.0, "2026-10-10")
    assert b2["put_premium"] == 548.0 and b2["call_premium"] == 100.0  # 300+250-2 fees
    assert b2["premium"] == 648.0 and b2["paid_pct"] == round(648 / 20000 * 100, 1)
    assert b2["puts_sold"] == 2 and b2["weeks_to_build"] == round(12 / 7, 1)   # first put 9-28
    assert b2["weeks_since_last"] == round((date(2026, 10, 10) - date(2026, 6, 1)).days / 7, 1)


def test_totals_free_shares_and_head_start():
    s = sb.scoreboard(_case(), ["IWM"], {"IWM": 220.0}, TODAY)
    t = s["totals"]
    assert t["put_premium"] == 828.0 and t["call_premium"] == 320.0 and t["premium"] == 1148.0
    assert t["dividends"] == 55.0 and t["blocks_done"] == 2 and t["assigned_blocks"] == 1
    assert t["free_shares"] == round(1148 / 220, 2)
    f = s["funds"][0]
    assert f["blocks"] == 2 and f["next_block"] == {"shares": 30, "head_start": 280.0, "puts_so_far": 1}
    assert t["weeks_per_block"] == round((date(2026, 10, 10) - date(2026, 6, 1)).days / 7, 1)


def test_sold_block_stops_earning_calls():
    st = _st([_buy("IWM", 100, "2026-06-01", 210), _buy("IWM", 100, "2026-07-01", 212),
              {"action": "sell_shares", "ticker": "IWM", "qty": 100, "date": "2026-08-01T15:00:00Z"},
              _call("2026-09-04", 100.0)])
    b1, b2 = sb.scoreboard(st, ["IWM"], {"IWM": 220.0}, TODAY)["blocks"]
    assert b1["held"] is False and b1["call_premium"] == 0
    assert b2["held"] is True and b2["call_premium"] == 100.0


def test_other_tickers_and_nothing_yet():
    st = _st([_buy("AAPL", 100, "2026-06-01", 190)])
    s = sb.scoreboard(st, ["IWM"], {}, TODAY)
    assert s["blocks"] == [] and s["funds"] == [] and s["totals"]["weeks_per_block"] is None


def test_weekly_premium_series():
    from datetime import date as d
    import index_scoreboard as sb2
    camps = [{"ticker": "IWM", "puts": [
        {"opened": "2026-11-17", "premium": 250.0, "commission": 1.0, "debit": 50.0, "closed": "2026-11-25"},
        {"opened": "2026-11-25", "premium": 200.0, "commission": 1.0, "debit": 0.0, "closed": None}]}]
    calls = [(d(2026, 12, 1), 60.0), (d(2026, 11, 3), 99.0)]
    w = sb2.weekly(camps, calls, [d(2026, 12, 2)], d(2026, 12, 3), n=3)
    assert [x["week"] for x in w] == ["2026-11-16", "2026-11-23", "2026-11-30"]
    assert [x["puts"] for x in w] == [249.0, 149.0, 0.0]          # debit lands on its close day
    assert [x["calls"] for x in w] == [0.0, 0.0, 60.0]            # week of 11-03 is outside the window
    assert w[-1]["blocks"] == 1 and w[-1]["current"] and w[-1]["avg4"] == round((249 + 149 + 60) / 3, 2)
