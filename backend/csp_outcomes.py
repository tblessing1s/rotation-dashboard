"""CSP flywheel outcomes with fewer taps (Travis, 2026-12-02, flywheel #2).

Two outcomes end a flywheel put; this records them with as little typing as is
safe:

* EXPIRED WORTHLESS — recorded AUTOMATICALLY, but only on strong evidence, every
  piece required (``expiry_evidence``):
    1. the expiration date has passed;
    2. a fresh Schwab holdings snapshot (reconciliation, broker_ok) taken AFTER
       that day's close no longer shows the put;
    3. Schwab's share count for the fund still matches the log — no surprise
       assignment;
    4. nothing assignment-like for the fund on the transaction feed (no open
       assignment proposal, no unrecognized put activity);
    5. the fund closed at or above the strike on expiration day (out of the money).
  Any missing piece leaves it to the operator (the "how did it end?" card). Each
  automatic record is pushed ("…expired worthless — recorded. Sell next week's
  put.") — the notification promised for a worthless expiry (decision 2).

* ASSIGNED — ONE TAP. Transaction ingestion recognizes the assignment on Schwab's
  feed and keeps it as a proposal; ``adopt_assignment`` books it (put_assigned,
  shares at the strike) and marks the Schwab transaction ingested. An assignment
  converts collateral into shares, so it stays a human tap (NO_AUTO_REMEDIATION);
  the evidence just makes it one tap instead of a form.

Writes go through the executor's existing put bookings — nothing here places an
order.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import config
import csp_flywheel as cf
import logging_handler as log

logger = logging.getLogger("cfm.alerts")
ET = ZoneInfo("America/New_York")
CLOSE_ET = time(16, 0)
AUTO_SOURCE = "auto_expiry"


# ---------------------------------------------------------------------------
# Expired worthless: the evidence (pure)
# ---------------------------------------------------------------------------
def _parse_utc(v) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00")[:32])
    except (TypeError, ValueError):
        try:
            d = datetime.strptime(str(v)[:19], "%Y-%m-%dT%H:%M:%S")
        except (TypeError, ValueError):
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def expiry_evidence(put: dict, ticker: str, *, today: date, recon: dict, log_shares: int,
                    ingestion: dict, close_on_expiry: float | None) -> dict:
    """Is this put provably expired worthless? Returns {ok, checks: [...], missing}."""
    t = ticker.upper()
    exp = date.fromisoformat(str(put["expiration"])[:10])
    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    check("expired", exp < today, f"expiration {exp.isoformat()}")
    as_of = _parse_utc(recon.get("as_of")) if recon else None
    after_close = datetime.combine(exp, CLOSE_ET, ET)
    fresh = bool(recon and recon.get("broker_ok") and as_of and as_of >= after_close)
    check("schwab_checked_after_expiry", fresh,
          f"holdings as of {recon.get('as_of') if recon else 'never'}")
    view = (recon or {}).get("broker_view") or []
    still = [i for i in view if (i.get("underlying") or "").upper() == t
             and i.get("instrument_type") == "OPTION" and i.get("put_call") in ("PUT", "P")
             and abs(float(i.get("strike") or 0) - float(put["strike"])) < 1e-6
             and str(i.get("expiry") or "")[:10] == exp.isoformat()]
    check("put_gone_at_schwab", fresh and not still, "the put is no longer held" if not still else "still held")
    schwab_shares = sum(int(round(float(i.get("quantity") or 0))) for i in view
                        if (i.get("underlying") or "").upper() == t and i.get("instrument_type") == "EQUITY")
    check("shares_match", fresh and schwab_shares == int(log_shares),
          f"Schwab {schwab_shares} vs log {int(log_shares)} shares")
    ing = ingestion or {}
    assigned = [a for a in (ing.get("assignment_proposals") or []) if (a.get("ticker") or "").upper() == t]
    odd = [r for r in ((ing.get("last") or {}).get("unrecognized_put_activity") or [])
           if (r.get("ticker") or "").upper() == t]
    check("no_assignment_on_feed", not assigned and not odd,
          "nothing assignment-like" if not (assigned or odd) else "the feed shows activity — check it")
    check("closed_above_strike", close_on_expiry is not None and close_on_expiry >= float(put["strike"]),
          f"close {close_on_expiry} vs strike {put['strike']}")
    missing = [c["check"] for c in checks if not c["ok"]]
    return {"ok": not missing, "checks": checks, "missing": missing}


def _close_on(ticker: str, d: date) -> float | None:
    try:
        import data_handler
        df = data_handler.get_daily(ticker)
        if df is None or df.empty:
            return None
        import pandas as pd
        idx = pd.to_datetime(df.index)
        hit = df[idx.date == d]
        return float(hit["Close"].iloc[-1]) if len(hit) else None
    except Exception:  # noqa: BLE001
        return None


def _notify(state: dict, title: str, body: str, ticker: str) -> None:
    try:
        import alerts
        import notifier
        notifier.dispatch([{"type": "INDEX_CSP_OUTCOME", "severity": "MEDIUM", "ticker": ticker,
                            "message": title, "action": body, "action_url": "/?tab=Freedom"}],
                          alerts.get_settings(state))
    except Exception as e:  # noqa: BLE001
        logger.warning("csp outcome notification failed: %s", e)


def auto_expire(today: date | None = None) -> list[dict]:
    """Record every flywheel put that is provably expired worthless (active
    account). Index mode only; never in demo (no Schwab evidence there)."""
    import executor
    import fund_deck
    import index_ledger
    import strategy_mode
    state = log.load_state()
    if config.demo_enabled() or not strategy_mode.is_index(state):
        return []
    today = today or datetime.now(ET).date()
    tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    recon = (state.get("reconciliation") or {}).get("last") or {}
    held = index_ledger.owned_shares(state)
    done = []
    for c in cf.campaigns(log.derived_executions(state), tickers):
        put = c.get("open_put")
        if c["status"] != "open" or not put:
            continue
        t = c["ticker"]
        exp = date.fromisoformat(str(put["expiration"])[:10])
        if exp >= today:
            continue
        ev = expiry_evidence(put, t, today=today, recon=recon, log_shares=held.get(t, 0),
                             ingestion=state.get("ingestion") or {}, close_on_expiry=_close_on(t, exp))
        if not ev["ok"]:
            done.append({"ticker": t, "strike": put["strike"], "result": "needs_you", "missing": ev["missing"]})
            continue
        executor.book_flywheel_put_expired(t, put["strike"], put["expiration"],
                                           put.get("contracts") or 1, booked_by=AUTO_SOURCE)
        _notify(state, f"{t} {put['strike']:g} put expired worthless ✅",
                f"Recorded automatically — you keep the ${put['premium']:,.0f} premium. "
                "Sell next week's put on the Farm when you're ready.", t)
        done.append({"ticker": t, "strike": put["strike"], "result": "recorded"})
    return done


# ---------------------------------------------------------------------------
# Early-assignment watch (#6): warn, never trade
# ---------------------------------------------------------------------------
WATCH_KEY = "csp_early_watch"


def early_watch(today: date | None = None, fetch_chain=None) -> list[dict]:
    """Check every open flywheel put (active account) for early-assignment risk;
    keep the latest read in metadata for the inbox and push ONCE per put when it
    turns high. Index mode only. Places nothing."""
    import strategy_mode
    import fund_deck
    state = log.load_state()
    if not strategy_mode.is_index(state):
        return []
    today = today or datetime.now(ET).date()
    tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    prev = dict((state.get("metadata") or {}).get(WATCH_KEY) or {})
    seen: dict[str, dict] = {}
    out = []
    for c in cf.campaigns(log.derived_executions(state), tickers):
        put = c.get("open_put")
        if c["status"] != "open" or not put or str(put["expiration"])[:10] < today.isoformat():
            continue
        t = c["ticker"]
        key = f"{t}|{put['strike']:g}|{str(put['expiration'])[:10]}"
        try:
            spot, chain = (fetch_chain or cf._fetch_chain)(t)
            mid = cf.quote_for(chain, put["strike"], put["expiration"])
        except Exception as e:  # noqa: BLE001
            logger.warning("early watch: %s chain unavailable: %s", t, e)
            if key in prev:
                seen[key] = prev[key]
            continue
        r = cf.early_assignment(strike=put["strike"], expiration=put["expiration"], spot=spot, mid=mid,
                                today=today, ex_date=cf.ex_dividend(t, today).get("ex_date"),
                                dividend=cf.dividend_amount(t))
        notified = bool((prev.get(key) or {}).get("notified"))
        if r["level"] == "high" and not notified:
            n = int(put.get("contracts") or 1)
            _notify(state, f"{t} {put['strike']:g} put may be assigned early",
                    f"{r['why']} {r['what_to_do']}"
                    + (f" ({n} contracts = {n * config.SHARES_PER_LOT} shares.)" if n > 1 else ""), t)
            notified = True
        seen[key] = {**r, "ticker": t, "contracts": put.get("contracts") or 1,
                     "checked": today.isoformat(), "notified": notified}
        out.append({"key": key, "level": r["level"]})
    log.mutate_state(lambda st: st.setdefault("metadata", {}).__setitem__(WATCH_KEY, seen))
    return out


def watch_cards(state: dict) -> list[dict]:
    """Inbox cards for puts the watch rates high / watch (read from metadata)."""
    cards = []
    for key, r in sorted(((state.get("metadata") or {}).get(WATCH_KEY) or {}).items()):
        if r.get("level") not in ("high", "watch"):
            continue
        t = r.get("ticker") or key.split("|")[0]
        high = r["level"] == "high"
        cards.append({"id": f"csp-early-{key}", "kind": "csp", "urgent": high,
                      "title": (f"{t} {float(r['strike']):g} put may be assigned early" if high else
                                f"Watch: {t} {float(r['strike']):g} put is near early assignment"),
                      "body": f"{r.get('why', '')} {r.get('what_to_do') or ''}".strip(),
                      "cta": {"type": "scene", "scene": "farm", "label": "See the put", "ticker": t}})
    return cards


# ---------------------------------------------------------------------------
# Assigned: one tap
# ---------------------------------------------------------------------------
def pending_assignments(state: dict | None = None) -> list[dict]:
    """Schwab-reported assignments waiting for the operator's tap (flywheel funds)."""
    import fund_deck
    state = state if state is not None else log.load_state()
    tickers = {f["ticker"] for g in fund_deck.fund_sets(state) for f in g["funds"]}
    return [a for a in ((state.get("ingestion") or {}).get("assignment_proposals") or [])
            if (a.get("ticker") or "").upper() in tickers]


def adopt_assignment(transaction_id: str) -> dict:
    """Book a Schwab-reported assignment with one tap: put_assigned at the
    strike (the 100 shares join the blocks), then mark the transaction ingested."""
    import executor
    import transaction_ingest
    state = log.load_state()
    prop = next((a for a in pending_assignments(state) if str(a.get("transaction_id")) == str(transaction_id)), None)
    if prop is None:
        raise ValueError("that assignment isn't waiting (already confirmed?)")
    when = str(prop.get("time") or "")[:10] or None
    r = executor.execute({"action": "put_assigned", "ticker": prop["ticker"], "strike": prop.get("strike"),
                          "expiration": prop.get("expiration"), "contracts": prop.get("contracts") or 1,
                          "assignment_date": when, "strategy": cf.STRATEGY})

    def mark(st):
        transaction_ingest.record_ingested(st, str(transaction_id), source="assignment_adopted",
                                           execution_ids=[r.get("execution_id")])
        ing = st.setdefault("ingestion", {})
        ing["assignment_proposals"] = [a for a in ing.get("assignment_proposals") or []
                                       if str(a.get("transaction_id")) != str(transaction_id)]
        if isinstance(ing.get("last"), dict):
            ing["last"]["assignment_proposals"] = ing["assignment_proposals"]
    log.mutate_state(mark)
    return r
