"""Average dividend per fund from its real payout history (Travis, 2026-12-01).

A quoted dividend yield is one snapshot; an index fund's payouts move around
(special distributions, a fat December). This pulls each fund's actual dividend
history (Alpha Vantage DIVIDENDS — covers ETFs) and summarizes it:

* ``avg_annual_per_share`` — the mean of the last ``AVG_YEARS`` FULL calendar
  years' per-share totals (a year still in progress never counts, so a fund is
  never penalized for the dividends it hasn't paid yet this year);
* ``ttm_per_share`` — the last 12 months, for comparison;
* ``by_year`` and ``payments_per_year``.

Cached per fund for ``TTL_DAYS`` in DATA_DIR (funds pay monthly or quarterly).
Reads on the request path are CACHE-ONLY (``cached_summary``); ``refresh`` does
the provider call and is used by the Fund Deck's background warm-up. Never
raises; unknown stays None (never shown as a confident $0).

Display/forecast input only — zero authority over any order.
"""
from __future__ import annotations

import json
import os
import statistics
import threading
import time
from datetime import date, timedelta

import config

AVG_YEARS = 3
TTL_DAYS = 7
_lock = threading.Lock()


def _cache_path() -> str:
    return os.path.join(config.DATA_DIR, "dividend_history_cache.json")


def _read() -> dict:
    try:
        with open(_cache_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    path = _cache_path()
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def summarize(events: list[dict], today: date | None = None, years: int = AVG_YEARS) -> dict | None:
    """PURE. Per-share history -> the average. None when there is no history."""
    today = today or date.today()
    by_year: dict[int, float] = {}
    ttm = 0.0
    ttm_n = 0
    for e in events or []:
        try:
            d = date.fromisoformat(str(e.get("ex_date"))[:10])
            amt = float(e.get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if amt <= 0 or d > today:
            continue
        by_year[d.year] = by_year.get(d.year, 0.0) + amt
        if d > today - timedelta(days=365):
            ttm += amt
            ttm_n += 1
    if not by_year:
        return None
    full = [y for y in sorted(by_year) if y < today.year][-years:]
    avg = statistics.mean(by_year[y] for y in full) if full else None
    return {
        "avg_annual_per_share": round(avg, 4) if avg is not None else None,
        "years_used": full,
        "ttm_per_share": round(ttm, 4) if ttm_n else None,
        "payments_per_year": ttm_n or None,
        "by_year": {str(y): round(v, 4) for y, v in sorted(by_year.items())[-(years + 1):]},
    }


def cached_summary(ticker: str, today: date | None = None) -> dict | None:
    """Cache-only read (never a provider call)."""
    with _lock:
        rec = _read().get((ticker or "").upper())
    if not rec or not rec.get("events"):
        return None
    out = summarize(rec["events"], today)
    if out:
        out["fetched_at"] = rec.get("fetched_at")
        out["source"] = rec.get("source")
    return out


def is_fresh(ticker: str) -> bool:
    with _lock:
        rec = _read().get((ticker or "").upper())
    return bool(rec) and time.time() - float(rec.get("fetched_at") or 0) < TTL_DAYS * 86400


def refresh(ticker: str, force: bool = False) -> dict | None:
    """Fetch (if stale) and cache a fund's dividend history. Never raises."""
    t = (ticker or "").upper()
    if not t or (not force and is_fresh(t)):
        return cached_summary(t)
    import alpha_vantage
    if not alpha_vantage.configured():
        return cached_summary(t)
    try:
        events = alpha_vantage.dividends(t)
    except Exception:  # noqa: BLE001 — keep the last good history on a provider hiccup
        return cached_summary(t)
    with _lock:
        data = _read()
        data[t] = {"events": events, "fetched_at": time.time(), "source": "alpha_vantage"}
        _write(data)
    return cached_summary(t)
