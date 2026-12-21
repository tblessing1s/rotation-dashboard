"""No new entries on red: the money feeds the next non-red fund (Travis, 2026-12-21)."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

import config  # noqa: E402
import csp_flywheel as cf  # noqa: E402
from test_csp_flywheel import CHAIN, SPOT, TODAY  # noqa: E402

METRICS = {"next_block": {"target": "IWM", "stage": "chosen"},
           "allocation": {"ranking": [{"ticker": "IWM"}, {"ticker": "XLF"}]},
           "funds": {"IWM": {"price": 220.5, "cadence": "weekly"}, "XLF": {"price": 50.0, "cadence": "weekly"}}}
DECK = {"IWM", "XLF"}


@pytest.fixture
def red_on(tmp_path, monkeypatch):
    import account_gate
    import fund_deck
    import index_metrics
    import strategy_mode
    monkeypatch.setattr(config, "INDEX_SKIP_RED_ENTRIES", True)
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(config, "_demo_mode", False)
    monkeypatch.setattr(index_metrics, "live", lambda st, deck=None: METRICS)
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st: [{"funds": [{"ticker": "IWM"}, {"ticker": "XLF"}]}])
    monkeypatch.setattr(account_gate, "resolve_operating_cash", lambda st: {"amount": 30000.0, "source": "schwab"})
    monkeypatch.setattr(strategy_mode, "position_management_reserve", lambda st: 1000.0)
    monkeypatch.setattr(cf, "ex_dividend", lambda t, today=None: None)
    return monkeypatch


def _lights(monkeypatch, **colors):
    monkeypatch.setattr(cf, "fund_light_for", lambda t, df=None: (
        {"color": colors[t], "greens": {"green": 4, "yellow": 3, "red": 0}[colors[t]]} if t in colors else None))


def test_entry_fund_skips_red_in_allocation_order(red_on):
    pick = cf.entry_fund(METRICS, DECK, "green", lights={"IWM": "red", "XLF": "yellow"})
    assert pick["fund"] == "XLF" and pick["skipped"] == [{"ticker": "IWM", "light": "red"}]
    assert cf.entry_fund(METRICS, DECK, "green", lights={"IWM": "green", "XLF": "red"})["fund"] == "IWM"
    none = cf.entry_fund(METRICS, DECK, "red", lights={"IWM": "red", "XLF": "red"})
    assert none["fund"] is None and none["all_red"] is True
    red_on.setattr(config, "INDEX_SKIP_RED_ENTRIES", False)
    assert cf.entry_fund(METRICS, DECK, "red", lights={"IWM": "red", "XLF": "red"})["fund"] == "IWM"


def test_a_red_next_block_sends_the_money_to_the_next_non_red_fund(red_on):
    import fund_deck
    red_on.setattr(fund_deck, "current_regime", lambda: "green")
    _lights(red_on, IWM="red", XLF="green")
    out = cf.suggest({"metadata": {}, "executions": []}, today=TODAY,
                     fetch_chain=lambda t: (SPOT, CHAIN) if t == "IWM" else (50.0, []))
    assert out["fund"] == "XLF" and out["next_block_fund"] == "IWM"
    assert out["red_skipped"] == [{"ticker": "IWM", "light": "red"}]
    assert "IWM is red" in out["why"] and "feeds XLF" in out["why"]


def test_every_fund_red_waits_with_the_cash(red_on):
    import fund_deck
    red_on.setattr(fund_deck, "current_regime", lambda: "red")          # a red market reds every fund
    _lights(red_on, IWM="green", XLF="green")
    out = cf.suggest({"metadata": {}, "executions": []}, today=TODAY, fetch_chain=lambda t: (SPOT, CHAIN))
    assert out["action"] == "red_wait" and "Every fund is red" in out["why"] and not out.get("put")


def test_more_puts_never_offers_a_red_fund(red_on):
    _lights(red_on, IWM="green", XLF="red")
    read = []
    more = cf.more_puts({}, METRICS, [], [], "green", TODAY, 30000.0, skip={"IWM"},
                        fetch_chain=lambda t: (read.append(t), (50.0, []))[1])
    assert more == [] and read == []      # XLF is red: skipped before any chain is read
    _lights(red_on, IWM="green", XLF="yellow")
    cf.more_puts({}, METRICS, [], [], "green", TODAY, 30000.0, skip={"IWM"},
                 fetch_chain=lambda t: (read.append(t), (50.0, []))[1])
    assert read == ["XLF"]                # yellow: considered


def test_called_away_card_from_the_last_reconciliation(monkeypatch):
    import fund_deck
    import game
    monkeypatch.setattr(fund_deck, "fund_sets", lambda st: [{"funds": [{"ticker": "EEM"}]}])
    state = {"reconciliation": {"last": {
        "diffs": [{"id": "d1", "classification": "QUANTITY_MISMATCH"},
                  {"id": "d2", "classification": "QUANTITY_MISMATCH", "resolution": {"status": "resolved"}}],
        "suggested_resolutions": [
            {"diff_id": "d1", "kind": "record_called_away", "ticker": "EEM"},
            {"diff_id": "d2", "kind": "record_called_away", "ticker": "EEM"},      # already booked
            {"diff_id": "d1", "kind": "resolve_with_adjustment", "ticker": "EEM"},
            {"diff_id": "d1", "kind": "record_called_away", "ticker": "TSLA"}]}}}   # not a deck fund
    (card,) = game._called_away_cards(state)
    assert card["cta"] == {"type": "called_away", "diff_id": "d1", "ticker": "EEM", "label": "Confirm called away"}
    assert game._called_away_cards({}) == []
