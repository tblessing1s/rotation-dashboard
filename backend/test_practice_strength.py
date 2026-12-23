"""How strong a Day Trader level is: its record, its company, its period."""
from __future__ import annotations

from datetime import timezone

import pytest

import practice_strength as ps


def bar(i, c, h=None, l=None):  # noqa: E741
    return {"t": i, "o": c, "c": c, "h": c + .2 if h is None else h, "l": c - .2 if l is None else l}


def rec(*closes, price=100, since=-1, **kw):
    rows = [c if isinstance(c, dict) else bar(i, c) for i, c in enumerate(closes)]
    return ps.record(rows, [1.0] * len(rows), kw.get("done", len(rows)), price, since)


def test_held_from_both_sides_and_broke():
    assert rec(102, 101, 100, 101.5) == (1, 0)
    assert rec(98, 99, 100, 98.5) == (1, 0)
    assert rec(102, 101, 100, 98.5) == (0, 1)


def test_chop_at_the_level_is_one_test_and_an_unclear_one_counts_for_nothing():
    assert rec(102, 100, 100.1, 99.9, 100.1, 101.5) == (1, 0)
    assert rec(102, *[100] * 20) == (0, 0)


def test_a_second_test_needs_price_to_leave_first():
    assert rec(102, 100, 101.5, 100, 101.5) == (2, 0)


def test_both_ways_in_one_candle_counts_as_broken():
    assert rec(102, bar(1, 100, h=103, l=97)) == (0, 1)


def test_only_finished_candles_since_it_formed():
    assert rec(102, 100, 101.5, 101.5, since=1) == (0, 0)
    assert rec(102, 101, 100, 101.5, done=3) == (0, 0)


def grade(label, closes=(50, 50), others=(), since=-1, extra=()):
    rows = [bar(i, c) for i, c in enumerate(closes)]
    levels = [{"label": label, "price": 100, "since": since}, *extra]
    return ps.rate(rows, levels, atr=[1.0] * len(rows), done=len(rows), others=list(others))[0]


@pytest.mark.parametrize("label,expected", [("Last week high", "strong"), ("Prev high", "medium"), ("Prev close", "weak"),
                                            ("Night low", "weak"), ("Fib 50%", "weak")])
def test_the_period_sets_the_start(label, expected):
    assert grade(label)["grade"] == expected


def test_company_and_record_move_it():
    vwap = {"label": "VWAP", "price": 100.3}
    g = grade("Prev high", others=[vwap, {"label": "Fib 50%", "price": 99.8}, {"label": "Fib 38.2%", "price": 100.1}])
    assert (g["grade"], g["company"]) == ("strong", ["VWAP", "Fib"])
    assert grade("Prev high", others=[{"label": "VWAP", "price": 101}])["company"] == []
    assert grade("Night low", closes=(102, 100, 101.5))["grade"] == "medium"
    assert grade("Prev high", closes=(102, 100, 98.5))["grade"] == "weak"


def test_the_same_high_seen_twice_is_not_company():
    assert grade("Prev high", extra=[{"label": "Last week high", "price": 100, "since": -1}])["company"] == []


def test_a_level_still_forming_is_not_graded():
    assert grade("Night high", since=None)["grade"] is None
    assert ps.rate([], [], atr=[], done=0, others=[]) == []


T0 = 1_790_000_000_000


def vbar(i, c, v, step=60_000, **kw):
    return {**bar(i, c, **kw), "t": T0 + i * step, "v": v}


def test_usual_volume_is_for_the_same_time_of_day():
    day = 86_400_000
    # Busy at one hour, quiet six hours later, on twelve days.
    rows = [{**vbar(0, 50, v), "t": T0 + d * day + h * 3_600_000} for d in range(12) for h, v in ((0, 1000), (6, 100))]
    rows[-1]["v"] = 200
    ratio = ps.volume_ratio(rows, len(rows), daily=False, tz=timezone.utc)
    assert (ratio(len(rows) - 2), ratio(len(rows) - 1)) == (1, 2)


def test_too_little_or_no_volume_is_unknown():
    rows = [vbar(i, 50, 100) for i in range(10)]
    assert ps.volume_ratio(rows, 10, daily=False, tz=timezone.utc)(0) is None      # nine others
    rows = [{**r, "v": None} for r in rows] * 3
    assert ps.volume_ratio(rows, 30, daily=False, tz=timezone.utc)(0) is None


def test_the_day_chart_compares_with_the_days_before_only():
    rows = [vbar(i, 50, 100, 86_400_000) for i in range(20)] + [vbar(20 + i, 50, 900, 86_400_000) for i in range(5)]
    assert ps.volume_ratio(rows, 25, daily=True, tz=timezone.utc)(20) == 9


def vgrade(label, closes, volumes, since=-1):
    rows = [vbar(i, 60, 100) for i in range(12)] + [vbar(12 + i, c, v) for i, (c, v) in enumerate(zip(closes, volumes))]
    level = {"label": label, "price": 50, "since": since if since < 0 else rows[since]["t"]}
    return ps.rate(rows, [level], atr=[1.0] * len(rows), done=len(rows), others=[],
                   ratio=ps.volume_ratio(rows, len(rows), daily=False, tz=timezone.utc))[0]


@pytest.mark.parametrize("v,word,expected", [(300, "heavy", "strong"), (150, "normal", "medium"), (50, "light", "weak")])
def test_volume_when_it_held_moves_the_grade(v, word, expected):
    g = vgrade("Night low", (52, 50, 51.5), (100, v, 100))
    assert (g["held"], g["broke"], g["grade"]) == (1, 0, expected)
    assert g["volume"] == {"times": v / 100, "word": word}


def test_volume_on_a_break_is_not_strength():
    g = vgrade("Prev close", (52, 50, 48.5), (100, 900, 900))
    assert (g["broke"], g["volume"]) == (1, None)


def test_the_candle_that_made_the_level_counts():
    g = vgrade("Prev low", (50.2, 60), (300, 100), since=12)       # its low is 50.0
    assert (g["held"], g["volume"], g["grade"]) == (0, {"times": 3, "word": "heavy"}, "strong")
