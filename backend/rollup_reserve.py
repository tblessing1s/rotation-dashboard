"""Roll-up reserve (index-accumulation Phase 1, Step 4) — DERIVED, never entered.

The position-management reserve is the cash set aside to raise call strikes back
up after a drawdown. It is replayed from the execution log in date order, so it
is never hand-entered or persisted:

* ROLL CREDIT SPLIT [HARD_CFM_RULE: intrinsic is not income]. Each roll (a
  close_short + sell_short sharing a ``roll_id``) is split by the change in
  intrinsic between the two legs, at each leg's own stock price:

      intrinsic_delta = (stock - new_strike)+ x new contracts x 100
                      - (stock - old_strike)+ x old contracts x 100

  A roll-DOWN's intrinsic_delta is positive: it goes INTO the reserve and is never
  income or block funding (the Martingale guard). A roll-UP's is negative: it is
  the intrinsic being bought back, paid OUT of the reserve. The rest of the roll's
  net is extrinsic — the deployable part.
* RESERVE-FIRST CONTRIBUTIONS (Travis, 2026-11-30). Each contribution first tops
  the reserve up to its target — ``RESERVE_TARGET_PCT`` of the value of the blocks
  that have calls on them, at the last stock price on the log — and only the rest
  is deployable.
* Shares bought with ``funding_source = reserve_excess`` draw it down.

ROLL-UP EXPOSURE: for every open call, the debit to roll it back up to the
highest strike in its own roll chain (its pre-drawdown strike) if the price
recovered there — (anchor - strike) x contracts x 100, extrinsic ignored (the
conservative side). The spec's example: 95 -> 75 with the price at 80 puts $500 of
intrinsic into the reserve per block, and a recovery to 100 means about $2,000 per
block to climb back to 95.

RESERVE EXCESS = max(0, reserve - max(exposure, target)), released only when it
held at the last ``RELEASE_WEEKS`` weekly closes as well as now (the smallest of
those readings is what can be spent).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import config
import logging_handler as log

LOT = config.SHARES_PER_LOT
RESERVE_TARGET_PCT = 2.0     # PROPOSED_DEFAULT (accepted 2026-11-30): % of covered block value
RELEASE_WEEKS = 2            # PROPOSED_DEFAULT (spec): consecutive weekly closes before release


def _day(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _f(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _intrinsic(stock, strike, contracts) -> float:
    s, k = _f(stock), _f(strike)
    if s is None or k is None:
        return 0.0
    return max(s - k, 0.0) * int(contracts or 0) * LOT


def replay(state: dict, as_of: date | None = None) -> dict:
    """Walk the log up to ``as_of`` (inclusive). Returns the reserve balance, its
    movements, the open call legs with their roll-chain anchors, and the inputs to
    the target. PURE over the state."""
    execs = sorted(log.derived_executions(state), key=log._history_order_key)
    gone = {e.get("reverses_id") for e in state.get("executions", [])
            if e.get("action") == "index_entry_reversal"}
    contribs = [e for e in state.get("executions", [])
                if e.get("action") == "contribution" and e.get("id") not in gone
                and not e.get("excluded")]
    events = [(e, "x") for e in execs] + [(e, "c") for e in contribs]
    events.sort(key=lambda p: log._history_order_key(p[0]))

    balance = 0.0
    moves: list[dict] = []
    shares: dict[str, int] = {}
    last_px: dict[str, float] = {}
    legs: dict[str, list[dict]] = {}             # open calls per ticker
    closed_anchor: dict[str, float] = {}         # roll_id -> anchor of the leg it closed
    pending: dict[str, list[dict]] = {}          # roll_id -> new legs awaiting their close
    roll_parts: dict[str, dict] = {}

    def covered_value() -> float:
        total = 0.0
        for t, n in shares.items():
            contracts = sum(int(l["contracts"]) for l in legs.get(t, []))
            blocks = min(n // LOT, contracts)
            if blocks and last_px.get(t):
                total += blocks * LOT * last_px[t]
        return total

    for e, kind in events:
        d = _day(e.get("date"))
        if as_of and d and d > as_of:
            break
        t = str(e.get("ticker") or "").upper()
        a = e.get("action")
        if kind == "c":
            amount = float(e.get("amount") or 0)
            target = covered_value() * RESERVE_TARGET_PCT / 100.0
            topup = min(amount, max(0.0, target - balance))
            if topup > 0:
                balance += topup
                moves.append({"date": str(d), "kind": "contribution_topup", "amount": round(topup, 2),
                              "id": e.get("id")})
            continue
        px = _f(e.get("stock_price"))
        if px:
            last_px[t] = px
        elif a == "buy_shares" and _f(e.get("price_per_share")):
            last_px[t] = float(e["price_per_share"])
        if a == "buy_shares":
            shares[t] = shares.get(t, 0) + int(e.get("qty") or 0)
            if e.get("funding_source") == "reserve_excess":
                cost = float(e.get("execution_total") or 0)
                balance -= cost
                moves.append({"date": str(d), "kind": "spent_on_shares", "amount": round(-cost, 2),
                              "ticker": t, "id": e.get("id")})
        elif a == "put_assigned":
            shares[t] = shares.get(t, 0) + int(e.get("shares_received") or 0)
        elif a in ("sell_shares", "close_shares_assigned"):
            shares[t] = max(0, shares.get(t, 0) - int(e.get("qty") or 0))
        elif a == "sell_short":
            k = _f(e.get("strike"))
            leg = {"strike": k, "contracts": int(e.get("contracts") or 0),
                   "expiration": str(e.get("expiration") or "")[:10] or None,
                   "anchor": k, "open_date": str(d)}
            rid = e.get("roll_id")
            if rid:
                if rid in closed_anchor and k is not None:
                    leg["anchor"] = max(k, closed_anchor[rid])
                else:
                    pending.setdefault(rid, []).append(leg)
                roll_parts.setdefault(rid, {})["new"] = (e, d)
            legs.setdefault(t, []).append(leg)
        elif a == "close_short":
            k = _f(e.get("strike"))
            exp = str(e.get("expiration") or "")[:10] or None
            queue = legs.get(t, [])
            match = next((l for l in queue if l["strike"] == k and exp and l["expiration"] == exp), None) \
                or next((l for l in queue if l["strike"] == k), None)
            anchor = k
            if match:
                anchor = match["anchor"]
                c = int(e.get("contracts") or 0)
                if c >= match["contracts"]:
                    queue.remove(match)
                else:
                    match["contracts"] -= c
            rid = e.get("roll_id")
            if rid:
                closed_anchor[rid] = anchor if anchor is not None else k
                for leg in pending.pop(rid, []):
                    if leg["strike"] is not None and closed_anchor[rid] is not None:
                        leg["anchor"] = max(leg["strike"], closed_anchor[rid])
                roll_parts.setdefault(rid, {})["old"] = (e, d)
        # Book a roll's intrinsic split once both legs are seen.
        rid = e.get("roll_id")
        if rid and rid in roll_parts and "old" in roll_parts[rid] and "new" in roll_parts[rid] \
                and not roll_parts[rid].get("booked"):
            (old, _od), (new, nd) = roll_parts[rid]["old"], roll_parts[rid]["new"]
            delta = (_intrinsic(new.get("stock_price"), new.get("strike"), new.get("contracts"))
                     - _intrinsic(old.get("stock_price"), old.get("strike"), old.get("contracts")))
            net = (float(new.get("premium_total") or 0) - float(old.get("close_total") or 0))
            roll_parts[rid]["booked"] = True
            if abs(delta) > 1e-9:
                balance += delta
                moves.append({"date": str(nd), "kind": "roll_down_intrinsic" if delta > 0
                              else "roll_up_paid", "amount": round(delta, 2), "ticker": t,
                              "roll_id": rid, "from_strike": _f(old.get("strike")),
                              "to_strike": _f(new.get("strike")),
                              "net": round(net, 2), "extrinsic_part": round(net - delta, 2)})

    open_legs = [{"ticker": t, **l} for t, q in legs.items() for l in q if l["contracts"] > 0]
    exposure = sum(max(0.0, (l["anchor"] or 0) - (l["strike"] or 0)) * l["contracts"] * LOT
                   for l in open_legs if l["anchor"] is not None and l["strike"] is not None)
    target = covered_value() * RESERVE_TARGET_PCT / 100.0
    return {"balance": round(balance, 2), "moves": moves, "open_legs": open_legs,
            "exposure": round(exposure, 2), "target": round(target, 2)}


def _excess(r: dict) -> float:
    return max(0.0, r["balance"] - max(r["exposure"], r["target"]))


def summary(state: dict, today: date | None = None) -> dict:
    """The reserve as the page and the gate read it."""
    today = today or datetime.now(timezone.utc).date()
    now = replay(state)
    # Weekly closes: the last RELEASE_WEEKS Fridays strictly before today.
    fri = today - timedelta(days=(today.weekday() - 4) % 7 or 7)
    closes = [fri - timedelta(weeks=i) for i in range(RELEASE_WEEKS)]
    readings = [_excess(replay(state, as_of=c)) for c in closes] + [_excess(now)]
    released = min(readings) if all(x > 0 for x in readings) else 0.0
    per_ticker: dict[str, float] = {}
    for l in now["open_legs"]:
        if l["anchor"] is not None and l["strike"] is not None:
            per_ticker[l["ticker"]] = per_ticker.get(l["ticker"], 0.0) + \
                max(0.0, l["anchor"] - l["strike"]) * l["contracts"] * LOT
    roll_downs = sum(m["amount"] for m in now["moves"] if m["kind"] == "roll_down_intrinsic")
    return {
        "authority": "none",
        "balance": now["balance"],
        "spendable_floor": max(0.0, now["balance"]),
        "target": now["target"], "target_pct": RESERVE_TARGET_PCT,
        "shortfall": round(max(0.0, now["target"] - now["balance"]), 2),
        "exposure": now["exposure"],
        "exposure_by_ticker": {t: round(v, 2) for t, v in per_ticker.items()},
        "coverage_pct": (round(now["balance"] / now["exposure"] * 100, 1)
                         if now["exposure"] else None),
        "excess_now": round(_excess(now), 2),
        "excess_released": round(released, 2),
        "release_rule": f"reserve above max(exposure, target) at the last {RELEASE_WEEKS} weekly closes and now",
        "weekly_close_dates": [c.isoformat() for c in closes],
        "roll_down_intrinsic_total": round(roll_downs, 2),
        "moves": now["moves"][-25:],
        "open_legs": now["open_legs"],
    }
