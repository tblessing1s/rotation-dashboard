"""
CFM dashboard configuration & calibration.

Data sources are Schwab (primary) and Alpha Vantage (fallback) only — no FRED,
no Yahoo. Daily bars are cached to parquet under DATA_DIR/cache; persistent
state lives in DATA_DIR/state.json (mirrors the Fly volume mount at /data).
"""
from __future__ import annotations

import os

# ---- Paths -----------------------------------------------------------------
# On Fly a persistent volume is mounted at /data (DATA_DIR=/data in fly.toml).
# Locally it falls back to the backend directory so nothing needs configuring.
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(BACKEND_DIR)
DATA_DIR = os.environ.get("DATA_DIR") or BACKEND_DIR
STATE_PATH = os.path.join(DATA_DIR, "state.json")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
# The ticker universe lives here as an editable JSON store on the volume, seeded
# once from the read-only repo file (TICKERS_BY_SECTOR_PATH) so it can be managed
# at runtime (add/remove/fix tickers) and survives deploys.
UNIVERSE_PATH = os.path.join(DATA_DIR, "universe.json")
# The day-trade sleeve's OWN ticker roster — a separate editable JSON store,
# NOT a view onto UNIVERSE_PATH above: CFM's dividend/options universe and the
# day-trade sleeve's intraday-liquidity universe are different lists that
# happen to start from the same names (see daytrade/tickers.py). Seeded once
# (a one-time copy of sector_data.all_tickers(), not a live merge) so it can
# grow or shrink independently of CFM's universe from then on.
DAYTRADE_TICKERS_PATH = os.path.join(DATA_DIR, "daytrade_universe.json")

# ---- Demo mode -------------------------------------------------------------
# A self-contained "fake data" view, kept entirely separate from the live store
# so toggling it on/off never touches real positions or the live cache. When
# demo mode is on the app reads the demo state + a synthetic price cache (seeded
# by seed_demo_data.py); when off it uses the live store + real providers. The
# flag is persisted to mode.json so it survives a restart within a DATA_DIR.
DEMO_STATE_PATH = os.path.join(DATA_DIR, "state.demo.json")
DEMO_CACHE_DIR = os.path.join(DATA_DIR, "cache_demo")
MODE_PATH = os.path.join(DATA_DIR, "mode.json")

_demo_mode: bool | None = None


def demo_enabled() -> bool:
    global _demo_mode
    if _demo_mode is None:
        try:
            import json
            with open(MODE_PATH, encoding="utf-8") as fh:
                _demo_mode = bool(json.load(fh).get("demo", False))
        except (OSError, ValueError):
            _demo_mode = False
    return _demo_mode


def set_demo_enabled(on: bool) -> None:
    global _demo_mode
    import json
    _demo_mode = bool(on)
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = MODE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"demo": _demo_mode}, fh)
    os.replace(tmp, MODE_PATH)


# ---- Live trading toggle ---------------------------------------------------
# Whether executed orders may be transmitted to the broker. Controlled either by
# the CFM_LIVE_TRADING env var (an ops override that force-enables it and locks
# the UI) or a persisted UI toggle stored on the volume so it survives restarts.
# Off by default — the honest paper path. Live transmission ALSO requires not
# being in demo mode; that combined gate lives in executor.live_transmit().
LIVE_TRADING_PATH = os.path.join(DATA_DIR, "live_trading.json")

_live_trading: bool | None = None


def live_trading_env() -> bool:
    """The CFM_LIVE_TRADING env override. When truthy it force-enables live
    trading and the UI toggle can't turn it off — a deliberate ops lock."""
    return os.environ.get("CFM_LIVE_TRADING", "").strip().lower() in ("1", "true", "yes")


def live_trading_enabled() -> bool:
    """Live trading is on when the env override is set OR the persisted UI toggle
    is on. Single source of truth for executor.live_enabled()."""
    if live_trading_env():
        return True
    global _live_trading
    if _live_trading is None:
        try:
            import json
            with open(LIVE_TRADING_PATH, encoding="utf-8") as fh:
                _live_trading = bool(json.load(fh).get("live", False))
        except (OSError, ValueError):
            _live_trading = False
    return _live_trading


def set_live_trading_enabled(on: bool) -> None:
    """Persist the UI toggle to the volume. Raises if the env override is forcing
    it on — that lock is deliberate and must be cleared at the deploy level."""
    if live_trading_env():
        raise RuntimeError(
            "CFM_LIVE_TRADING is set in the environment — live trading is locked on "
            "at the deploy level and can't be changed from the UI.")
    global _live_trading
    import json
    _live_trading = bool(on)
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = LIVE_TRADING_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"live": _live_trading}, fh)
    os.replace(tmp, LIVE_TRADING_PATH)


def market_settle_gate_enabled() -> bool:
    """Whether the market-settle execution gate ENFORCES (blocks / defers orders
    inside the settle window, close blackout, and off-hours). Off by default so the
    gate rolls out deliberately — it changes *live execution timing*, exactly the
    kind of behaviour change that wants an explicit ops opt-in (mirrors
    CFM_LIVE_TRADING). ``CFM_MARKET_SETTLE_GATE=1`` turns enforcement on.

    The gate's *verdict* is always computed and surfaced (so the PENDING_SETTLE
    staging / countdown UI works regardless); this flag governs only whether a
    blocked verdict actually refuses the order."""
    return os.environ.get("CFM_MARKET_SETTLE_GATE", "").strip().lower() in ("1", "true", "yes")


def active_state_path() -> str:
    """state.json path for the ACTIVE ACCOUNT in the current mode.

    Two orthogonal switches select the store: the demo/live mode above, and the
    active account (accounts.py). The primary account keeps the un-suffixed
    paths, so a single-account deployment resolves exactly as it always did;
    every other account gets a sibling file. Imported lazily — accounts.py reads
    this module, and this is the one call that has to see it.
    """
    import accounts
    return accounts.active_state_path()


def active_cache_dir() -> str:
    """Parquet cache dir for the current mode."""
    return DEMO_CACHE_DIR if demo_enabled() else CACHE_DIR
# The sector universe ships with the repo (root-level), read-only reference data.
# A data/ fallback is kept for older checkouts.
TICKERS_BY_SECTOR_CANDIDATES = [
    os.path.join(REPO_DIR, "tickers_by_sector.txt"),
    os.path.join(REPO_DIR, "data", "tickers_by_sector.txt"),
]
TICKERS_BY_SECTOR_PATH = next(
    (p for p in TICKERS_BY_SECTOR_CANDIDATES if os.path.exists(p)),
    TICKERS_BY_SECTOR_CANDIDATES[0],
)

# Sector group classification (the file itself carries only ETF + name).
SECTOR_GROUPS = {
    "XLK": "growth", "XLY": "growth", "XLC": "growth",
    "XLI": "cyclical", "XLF": "cyclical",
    "XLE": "inflation", "XLB": "inflation",
    "XLV": "defensive", "XLP": "defensive", "XLU": "defensive",
    "XLRE": "rates",
}

# ---- Benchmark / regime ----------------------------------------------------
BENCHMARK = "SPY"
VIX_SYMBOL = (os.environ.get("VIX_SYMBOL") or "^VIX").strip().upper() or "^VIX"

# Breadth = percent of this broad universe trading above its 50-day MA.
BREADTH_SYMBOLS = [
    "SPY", "QQQ", "IWM",
    "XLK", "XLY", "XLC", "XLI", "XLF", "XLE", "XLB", "XLV", "XLP", "XLU", "XLRE",
]
BREADTH_MA_WINDOW = 50

# Regime gate thresholds (Level 1). VIX is the index level, not an ETF proxy.
# NOTE: these feed the legacy breadth/VIX regime AND the SECONDARY breadth/VIX
# confirmation indicators of the Genius four-light regime below. Breadth and VIX
# do NOT determine the regime traffic light (only the four lights + the yellow
# dwell do) — they are shown alongside it for the operator's own read. See
# regime_genius.py + screening.regime().
REGIME_BREADTH_GREEN = 60      # % of universe above 50-DMA for a green tape
REGIME_BREADTH_RED = 40
VIX_CALM = 18                  # below = calm
VIX_ELEVATED = 24             # above = risk-off

# ---- Genius four-light market regime (CFM course canon) ---------------------
# The Cash Flow Machine "Genius System" votes four binary indicator "lights"
# computed on the market index (SPY daily bars) to a green/yellow/red condition,
# then holds a YELLOW condition for a minimum dwell to stop it flapping. The
# course specifies the indicator TYPES and the voting/dwell logic (HARD_CFM_RULE);
# it does NOT specify parameters (MA lengths, SAR settings, which oscillator), so
# those are PROPOSED_DEFAULT and calibration-tunable (see calibration.regime_series).
# Provenance tags are load-bearing (as elsewhere in this file):
#   HARD_CFM_RULE    — course canon; changing it changes the strategy.
#   PROPOSED_DEFAULT — a placeholder pending calibration; tune later.
#
# The four lights (each GREEN when bullish, RED when bearish):
#   1. close vs slow MA        — close above slow MA = GREEN
#   2. fast MA vs slow MA      — fast above slow = GREEN
#   3. Parabolic SAR vs close  — SAR dots under price = GREEN
#   4. momentum vs zero        — oscillator above zero = GREEN
GENIUS_VOTE_GREEN_MIN = 3      # HARD_CFM_RULE — >=3 of 4 GREEN lights -> GREEN; 2/2 -> YELLOW; >=3 RED -> RED
GENIUS_YELLOW_DWELL_DAYS = 3   # HARD_CFM_RULE — a YELLOW condition cannot change for at least this many TRADING days
GENIUS_INDEX_SYMBOL = "SPY"    # PROPOSED_DEFAULT — course says "the market"; SPY is the app benchmark
GENIUS_SLOW_MA = 50            # PROPOSED_DEFAULT — slow MA length (SMA), lights 1 & 2
GENIUS_FAST_MA = 21            # PROPOSED_DEFAULT — fast MA length (EMA), light 2
GENIUS_SAR_AF_STEP = 0.02      # PROPOSED_DEFAULT — Parabolic SAR acceleration step (standard Wilder)
GENIUS_SAR_AF_MAX = 0.20       # PROPOSED_DEFAULT — Parabolic SAR acceleration cap (standard Wilder)
GENIUS_MOMENTUM_ROC = 10       # PROPOSED_DEFAULT — ROC(n) sign is the zero-line oscillator (light 4).
                              # Simplest zero-line momentum; MACD-histogram-sign is the documented alternative.

# ---- Secondary regime indicators (breadth + VIX) ---------------------------
# Breadth and VIX are SECONDARY, informational confirmation indicators only —
# they are shown ALONGSIDE the regime for the operator's own read but do NOT
# determine the traffic light. The light is set purely by the four Genius lights
# and the yellow dwell (regime_genius.compute_trace). These reference levels only
# flag whether breadth/VIX are confirming or diverging from a green tape.
# PROPOSED_DEFAULT — breadth below this % of the universe above its 50-DMA is
# "diverging" (a non-confirming tape). Anchored to the green breadth floor.
BREADTH_CONFIRM_MIN_PCT = REGIME_BREADTH_GREEN
VIX_ELEVATED_THRESHOLD = 25    # PROPOSED_DEFAULT — VIX above this is flagged "elevated" (informational)
# Days of daily regime history retained in DATA_DIR/regime_history.json (derived
# telemetry, recomputable from cached bars — backfilled, never an execution).
REGIME_HISTORY_DAYS = 400      # PROPOSED_DEFAULT — ~1.5 trading years of daily regime records

# ---- Sector gate (Level 2) -------------------------------------------------
SECTOR_RS3M_MIN = 10.0         # sector RS3M vs SPY must clear +10% (legacy; kept for display)
SECTOR_BREADTH_MIN = 60.0     # % of sector constituents above 50-DMA
# The sector gate now bars on RS1M vs SPY (a fresher 1-month read) plus breadth,
# replacing the RS3M vs SPY bar — RS3M is a laggy 3-month figure that keeps a
# rolled-over sector "strong" for weeks. RS1M > 0 means the sector is leading SPY
# right now; SECTOR_BREADTH_MIN (above) still gates participation.
SECTOR_RS1M_MIN = 0.0          # PROPOSED_DEFAULT — sector "strong" bar: RS1M vs SPY > this (display/sizing)
# Level-2 reframe (sector as VETO, not selector): the gate blocks only when the
# sector is DETERIORATING — RS1M vs SPY negative, breadth below this collapse floor
# (well under the SECTOR_BREADTH_MIN participation bar), or the sector ETF under
# distribution — otherwise it passes and lets SYM + BASE + INST carry selection.
SECTOR_BREADTH_COLLAPSE = 40.0  # PROPOSED_DEFAULT — sector breadth below this % = collapsing (a veto)
# Sector-strength SIZING modifier (advisory — a suggested contract count, never
# enforced): a STRONG sector (the SECTOR_RS1M_MIN / SECTOR_BREADTH_MIN bar) sizes
# full; a merely-neutral sector that clears the Level-2 veto sizes down by this
# factor. Keeps sector strength as a size lever now that it is no longer a gate.
SECTOR_NEUTRAL_SIZE_FACTOR = 0.5  # PROPOSED_DEFAULT — neutral-sector size = round(full x this)

# ---- Stock gate (Levels 3 & 4) ---------------------------------------------
STOCK_RS_VS_SPY_MIN = 5.0      # stock RS3M vs SPY > +5% (growth-leader bar)
# ETFs run as an income sleeve, not growth leaders, so the "beat SPY" leg uses a
# lower bar: merely leading SPY (> 0%) is enough. This mirrors the lower ETF
# juice bar (weekly_yield_target_pct) — an income ETF shouldn't have to outrun
# SPY by 5% to be entry-ready. (Sector ETFs already waive the beats-sector leg;
# non-sector ETFs still beat their assigned sector.)
STOCK_RS_VS_SPY_MIN_ETF = 0.0
# STOCK_RS_VS_SECTOR_MIN was here — removed 2026-08-21 with the RS3M-vs-Sector
# veto and kill-switch trigger it floored
# (docs/decision-2026-08-21-remove-sector-rs.md).


def rs_vs_spy_min(is_etf: bool = False) -> float:
    """The RS3M-vs-SPY floor for the Level 3 'beats SPY' leg: the lower ETF bar
    for an ETF, the growth-leader bar for a stock."""
    return STOCK_RS_VS_SPY_MIN_ETF if is_etf else STOCK_RS_VS_SPY_MIN
CONSOLIDATION_ATR_PCT_MAX = 5.0   # daily ATR% of price below this = consolidating
CONSOLIDATION_MA21_DIST_MAX = 4.0  # within this % of MA21 = near the mean

# ---- Per-name Genius lights (stock_lights.py) ------------------------------
# The SAME four Genius lights as the market regime (GENIUS_* above), applied per
# name — one indicator system, fractal across market and stock. There are NO new
# per-stock indicator constants: lights reuse SMA50 / EMA21 / SAR / ROC10. Only
# the VERDICT mapping differs from the market (stock: 4/4 green = GREEN, exactly
# 3 = YELLOW watchlist, <=2 or any veto = RED) and the market's yellow dwell is
# NOT applied at stock level in v1. SAR is seeded from each name's earliest bar
# (canonical-start), so a name needs at least this many bars before its lights
# are trusted (SMA50 is the binding warm-up); inside the warm-up they read
# insufficient and never GREEN, which keeps fixtures/backfill reproducible.
STOCK_LIGHTS_WARMUP_BARS = GENIUS_SLOW_MA   # HARD — canonical-start SAR warm-up window

# ---- Right-spot gate (separate, AFTER the lights; blocking) ----------------
# Consolidation / "right spot" checks are NOT lights — they gate entry after a
# GREEN light verdict. atr_pct reuses CONSOLIDATION_ATR_PCT_MAX above.
SPOT_ATR_EXTENSION_MAX = 1.5   # PROPOSED_DEFAULT — extension above MA21 must be <= this many ATRs
SPOT_ATR_MOMENTUM_MAX = 1.0    # PROPOSED_DEFAULT — ATR/ATR_5EMA <= this = contracting or flat

# ---- Stock-lights vetoes (any one -> RED, evaluated before the vote) -------
# close < ma200 reuses the MA200 trend line; the volatility veto pairs an
# expanding ATR with a rich IV. (The rs3m_vs_sector veto that led this list was
# removed 2026-08-21 — docs/decision-2026-08-21-remove-sector-rs.md. There is no
# relative-strength veto at entry any more; that is deliberate and recorded.)
VETO_IVR_PERCENTILE_MIN = 90.0  # PROPOSED_DEFAULT — ATR expanding AND IVR percentile >= this vetoes

# ---- Symbol Genius (symbol_genius.py) --------------------------------------
# A per-name four-light instance of the Genius engine that DELIBERATELY diverges
# from the market regime on its fourth light: the regime votes EMA21 > SMA50 (a
# short-clock trend read, GENIUS_FAST_MA above), while Symbol Genius votes
# SMA50 > SMA200 — structural health on a longer clock. The two engines must NOT
# silently share the fourth-light constant, so Symbol Genius carries its OWN
# param (SMA200 window) and reads NO fast_ma at all. The other three lights
# (close>SMA50, SAR, ROC10) reuse the shared GENIUS_* params above.
SYMBOL_GENIUS_SLOWER_MA = 200  # PROPOSED_DEFAULT — the "slower" SMA in the SMA50>SMA200 fourth light
# The SMA200 light needs >=200 bars, so a name needs at least this many bars
# before its Symbol Genius verdict is trusted (inside the warm-up it reads
# insufficient -> RED, never GREEN). Binding warm-up is the SMA200 window, well
# above the stock-lights SAR warm-up (STOCK_LIGHTS_WARMUP_BARS = 50).
SYMBOL_LIGHTS_WARMUP_BARS = SYMBOL_GENIUS_SLOWER_MA  # PROPOSED_DEFAULT
# Days of daily Symbol Genius color retained in the shadow-log (DATA_DIR/
# symbol_genius_history.json) — the churn measurement that must precede any
# per-symbol yellow dwell. Derived telemetry, recomputable from cached bars.
SYMBOL_GENIUS_HISTORY_DAYS = 90  # PROPOSED_DEFAULT — ~1 quarter of trading days
# Days of per-symbol scan rejection-reason records retained (DATA_DIR/
# scan_rejection_log.json) — the empirical "is the gate too strict" + RS/SCORE
# calibration dataset. Derived telemetry, append-only, never in state.json.
SCAN_REJECTION_LOG_DAYS = 180    # PROPOSED_DEFAULT — ~2 quarters of trading days

# ---- Gate rejection telemetry (read-only observability) --------------------
# TRAVIS_EXTENSION. The per-candidate, per-gate evaluation record that makes the
# SOLE-BLOCKER RATE computable: for each gate, the fraction of evaluated
# candidates where that gate was the ONLY veto-authority failure. A gate with a
# high block rate but a low sole-blocker rate is co-firing with genuinely bad
# setups; a gate with a high sole-blocker rate is the binding constraint on the
# whole system.
#
# Everything below is a DIAGNOSTIC INSTRUMENT. Nothing here blocks, ranks, sizes
# or reorders anything, and no constant here is a HARD_CFM_RULE — none of it
# derives from the Yegge source material. Loosening decisions, if any, are a
# separate reviewed change made after this data accumulates.
#
# Days of per-day gate-evaluation files retained (DATA_DIR/gate_telemetry/).
# Larger than the default lookback so a 90-day view always has a full window and
# the weekly time series has history behind it.
GATE_TELEMETRY_RETENTION_DAYS = 120      # PROPOSED_DEFAULT
# Default lookback for the calibration view when the caller names no range.
GATE_TELEMETRY_LOOKBACK_DAYS = 90        # PROPOSED_DEFAULT
# Near-miss buckets: how far PAST its threshold a failing gate's value sat, as a
# fraction of the threshold (0.05 = failed by 5% of the threshold). Ascending,
# open-ended above the last edge. Only meaningful for numeric gates, over
# FAILURES only.
GATE_TELEMETRY_NEAR_MISS_BUCKETS = (0.01, 0.05, 0.10, 0.25, 0.50, 1.00)  # PROPOSED_DEFAULT
# Below this many evaluated candidates in range, the view shows a low-confidence
# warning: a rate over three scans is not a rate. ~1 full universe sweep.
GATE_TELEMETRY_MIN_EVALUATED_N = 500     # PROPOSED_DEFAULT

# The entry-gate RULESET switch (legacy vs proposed, CFM_GATE_RULESET) lived here.
# Deleted with the serial filter it existed to recalibrate: both rulesets differed
# only on the L3 light vote and the L4 right spot, and both of those are now
# RANKING inputs that cannot block. SYM_MIN_GREEN_LIGHTS and L4_ATR_EXPANSION_MAX
# went with it — a threshold for a veto that no longer exists is not a tunable.

# Scan transition-events log (DATA_DIR/scan_diff_log.json) — the append-only
# audit trail of daily BENCH→READY / degrade / entrant / slot-open transitions,
# also the retrospective-capture store (Phase-0 Q9). Derived, single nightly
# writer, never in state.json.
SCAN_DIFF_LOG_MAX = 5000         # PROPOSED_DEFAULT — retained transition events

# Juice viability floor — the SAFETY block the canonical scan verdict enforces
# (low IV does not fix itself on a date, so a sub-floor name is BLOCKED, never
# benchable). Two tiers:
#   * hard floor  — NET juice/wk (post LEAP-burn + slippage) <= 0: burn exceeds
#     income, not a trade at any conviction. Always applies; no constant.
#   * adequacy floor — GROSS juice/wk (weekly short extrinsic / LEAP cost, BEFORE
#     burn) below JUICE_FLOOR_WK: the premium itself is too thin. Keyed off GROSS
#     because that is the strategy's stated income bar (~1.9%/wk, the HARD_CFM_RULE
#     CYCLE_RETURN_MIN/CYCLE_WEEKS_MAX); the net column still shows the take-home.
# Env-tunable (CFM_JUICE_FLOOR_WK) so the bar can be calibrated live.
JUICE_FLOOR_WK = float(os.environ.get("CFM_JUICE_FLOOR_WK", "1.5"))   # PROPOSED_DEFAULT — GROSS juice/wk adequacy floor (%)

# Weekly universe-intake screen (DATA_DIR/candidate_universe.json) — the internal
# approximation of the operator's Finviz momentum screen over cached bars. The
# candidate list + append-only change log + sector-diversity report are produced
# weekly; the current sector universe stays operative UNLESS the screen is enabled.
UNIVERSE_SCREEN_ENABLED = os.environ.get("CFM_UNIVERSE_SCREEN", "").strip().lower() in ("1", "true", "yes")   # default OFF — shadow artifact
CANDIDATE_UNIVERSE_CHANGELOG_MAX = 2000    # PROPOSED_DEFAULT — retained add/drop entries

# ---- Indicator calibration (matches thinkorswim daily studies) -------------
RS3M_LOOKBACK = 63            # ~3 months of trading days
RS1M_LOOKBACK = 21           # ~1 month of trading days (ranking within GREENs + sector gate)
# Two-speed RS shadow (rs_state.py) — the RS line is stock_close/bench_close; its
# EMA is the ToS-style momentum smoothing, and the slope of that EMA over
# RS_SLOPE_LOOKBACK bars is the fast "is it turning" read. SHADOW ONLY (never gates).
RS_EMA_SPAN = 21             # PROPOSED_DEFAULT — EMA span of the RS line (ToS RS momentum smoothing)
RS_SLOPE_LOOKBACK = 21       # PROPOSED_DEFAULT — the "21-day EMA slope" window
ATR_WINDOW = 9               # CFM uses a 9-day ATR for strike spacing
RSI_WINDOW = 14
MA_WINDOW = 21
VOL_AVG_WINDOW = 20
# Calendar-day lookback for the daily-bar fetch/cache. ~400 calendar days ≈ ~275
# trading bars, comfortably clearing the classifier's MIN_BARS_BASE floor (210,
# just above the SMA200/roc200 hard requirement) with room for richer base
# counting. Schwab bounds the fetch by this window's startDate; Alpha Vantage is
# filtered to the SAME start (data_handler._fetch), so both key off one window and
# return a consistent earliest bar — which the classifier's prefix-causal replay
# relies on. NOTE: a cache filled under a shorter old window keeps serving those
# shorter frames until it refetches; force a refresh to deepen existing symbols.
HISTORY_DAYS = 400           # daily bars pulled / cached per symbol (calendar days)

# ---- Smart intraday refresh (hot tiering) ----------------------------------
# The whole universe is fetched once pre-open (the warm-up) and then frozen in
# the parquet cache for the day. That's right for the long tail, but the handful
# of names carrying live risk — open positions, entry candidates, earnings-
# imminent — should stay current intraday. refresh_policy picks that small "hot"
# set and the scheduler force-refreshes it on this cadence during market hours.
HOT_REFRESH_MINUTES = 15     # market-hours cadence for refreshing the hot set
# Market-hours cadence for re-warming the full-universe scan cache. Kept BELOW the
# scorecard cache TTL (SCAN_CACHE_TTL, default 300s = 5 min) so the cache never
# expires during the session — the operator's Scan/Ready-to-Enter always reads a
# warm cache instead of paying the ~10s full recompute. Env: SCAN_WARM_INTERVAL_MINUTES.
SCAN_WARM_INTERVAL_MINUTES = float(os.environ.get("SCAN_WARM_INTERVAL_MINUTES") or 4)
HOT_TICKERS_MAX = 40         # cap on the hot set (open positions are never dropped)
# Ignore a scorecard memo older than this (seconds) when reading the GO/earnings
# candidate pool — so an overnight-stale sweep never drives the intraday picks.
HOT_CANDIDATE_MAX_AGE = 2 * 3600

# ---- Tiered market-data scheduler ------------------------------------------
# Replaces the flat HOT_REFRESH_MINUTES cadence above (which re-fetched daily
# BARS for every hot name every 15 min) with a tier-aware polling budget that
# concentrates provider calls where data freshness changes a decision. Names are
# assigned a tier from position state + entry-queue rank (market_scheduler.
# assign_tiers), and each (tier, data_kind) has its own due-cadence (fetch_due).
# Intraday freshness now comes from ONE batched Schwab quote per interval overlaid
# on the frozen daily bars — not from re-fetching bars. See market_scheduler.py.
#
# Provenance tags (as elsewhere in this file):
#   HARD_CFM_RULE    — a stated strategy rule; changing it changes the strategy.
#   PROPOSED_DEFAULT — a placeholder pending calibration; tune later.
#
# NOTE ON PROVIDERS: this codebase has no yfinance (Schwab primary + Alpha
# Vantage fallback only). The prompt's "yfinance/cache" Tier 2/3 source maps to
# the existing parquet daily-bar cache, refreshed by the EOD batch via Schwab
# (AV fallback). Provider routing is per-tier and swappable (data_transport).

POLL_T0_SECONDS = 120            # PROPOSED_DEFAULT — Tier 0 (open positions) quote cadence
POLL_T1_SECONDS = 900            # PROPOSED_DEFAULT — Tier 1 (on-deck) quote cadence
POLL_ESCALATED_SECONDS = 30      # PROPOSED_DEFAULT — max freshness under escalation
QUEUE_ONDECK_COUNT = 5           # PROPOSED_DEFAULT — top-N queue candidates promoted to Tier 1
SLOT_HORIZON_DAYS = 14           # PROPOSED_DEFAULT — a slot opening within this window makes a name on-deck
REFRESH_KILLSWITCH_PER_DAY = 3   # PROPOSED_DEFAULT — intraday RS3M (vs SPY / vs Sector) recomputes/day
ESCALATION_INDEX_MOVE_PCT = 1.0  # PROPOSED_DEFAULT — SPY / held-sector intraday move that triggers a market escalation (%)
ESCALATION_DECAY_MINUTES = 60    # PROPOSED_DEFAULT — an escalation decays after this long without re-trigger
# Event-driven recommendation passes (event_runner): the engine runs when a
# roll-family signal flips true on a fresh quote or the poller escalates, on
# top of the scheduled slots. Bounded per name and globally.
EVENT_RUN_COOLDOWN_SECONDS = 900   # PROPOSED_DEFAULT — one event run per name per 15 min
EVENT_RUN_MIN_GAP_SECONDS = 120    # PROPOSED_DEFAULT — never two event runs inside 2 min
# Live short-call marks (option_marks): each open short rides its underlying's
# batched quote; a mark older than this is treated as absent (stored mark used).
OPTION_MARK_MAX_AGE_SECONDS = 600  # PROPOSED_DEFAULT — 5 Tier-0 cycles
EOD_BATCH_TIME_ET = "16:30"      # PROPOSED_DEFAULT — the once-daily EOD bar batch fires after this ET time
BUDGET_SOFT_LIMIT_PCT = 80       # PROPOSED_DEFAULT — shed when a provider crosses this % of its configured daily limit
TIER0_NEVER_SHED = True          # HARD_CFM_RULE — open-position monitoring is never sacrificed
STALE_BLOCKS_GO = True           # HARD_CFM_RULE — no GO verdict on stale inputs

# Max-age per (tier, data_kind) is DERIVED from the poll cadence, not hardcoded
# independently: a datum is "stale" once it is older than this multiple of the
# interval that was supposed to refresh it. (PROPOSED_DEFAULT multiplier.)
MAX_AGE_POLL_MULT = 2.0          # PROPOSED_DEFAULT — stale = older than 2x its poll interval
# EOD data kinds (bars, and the once-daily chain snapshot) aren't intraday-polled,
# so their staleness ceiling reuses the existing daily-bar tolerance rather than a
# poll multiple: cached OHLCV older than this on a market day is a silent failure.
# Mirrors DATA_STALE_HOURS (defined below in the alerting section); kept as a
# literal here because that constant hasn't been assigned yet at this point in the
# module. A guard at the bottom of the file asserts the two stay in sync.
EOD_MAX_AGE_HOURS = 30.0  # == DATA_STALE_HOURS

# Known/configured provider daily call limits, for budget accounting + the soft-
# limit shed trigger. Schwab publishes ~120 req/min; there is no hard published
# daily cap, so the daily figure is a PROPOSED_DEFAULT ceiling for budgeting only.
# Alpha Vantage free tier is the real constraint (25/day historically; 500 on some
# keys) — set via env to match the operator's key. Override either via env.
SCHWAB_DAILY_CALL_LIMIT = int(os.environ.get("SCHWAB_DAILY_CALL_LIMIT") or 40000)      # PROPOSED_DEFAULT

# Floor between FORCED live option-chain pulls for one ticker. The chain is the
# heaviest call in the API, and the ticket's bid/ask poll asks for a forced pull
# (`refresh=1`) that skips the 5-minute cache — so an open ticket spends a steady
# share of the paced request budget (SCHWAB_REQUESTS_PER_MINUTE) on re-fetching a
# chain whose strikes have not changed, queuing everything else behind it. The
# floor caps that per ticker however many tickets, tabs or accounts are asking; a
# request inside the window is served the cached chain rather than refused, so the
# UI never breaks — it just doesn't re-pull.
CHAIN_LIVE_REFRESH_MIN_SECONDS = int(
    os.environ.get("CFM_CHAIN_LIVE_REFRESH_SECONDS") or 20)   # PROPOSED_DEFAULT
ALPHA_VANTAGE_DAILY_CALL_LIMIT = int(os.environ.get("ALPHA_VANTAGE_DAILY_CALL_LIMIT") or 500)  # PROPOSED_DEFAULT

# Schwab HTTP 429 / Retry-After exponential backoff (the Schwab path has none
# today). Base delay doubles per attempt, capped, for at most N attempts before
# falling through to the per-tier fallback provider. PROPOSED_DEFAULT throughout.
SCHWAB_BACKOFF_BASE_SECONDS = 1.0
SCHWAB_BACKOFF_MAX_SECONDS = 16.0
SCHWAB_MAX_RETRIES = 4

# ---- Schwab request rate limit (the whole process) ------------------------
# Schwab allows ~120 requests a minute per app, across every endpoint. Backoff
# alone only REACTS to a 429; nothing stopped the app from asking for more than
# that in the first place — the 400 ms fill poll alone ran at a 150/min pace, on
# top of the per-account scheduler and the price strip. A process-wide token
# bucket (schwab_api._limiter) now paces every read BEFORE it is sent, leaving
# headroom under the cap for the order path, which never waits on the bucket.
# 0 disables the pacing (the suite runs that way).
SCHWAB_REQUESTS_PER_MINUTE = int(os.environ.get("SCHWAB_REQUESTS_PER_MINUTE") or 100)
# When Schwab does answer 429 with no Retry-After, every thread pauses this long
# (a shared circuit — one 429 must not be answered by seven threads retrying).
SCHWAB_429_PAUSE_SECONDS = float(os.environ.get("SCHWAB_429_PAUSE_SECONDS") or 2.0)
# A live quote is reused for this long by DISPLAY readers (the price strip, the
# position card, the alert sweep), so they share one request instead of each
# asking. Order placement and fill capture always bypass it (data_handler.fresh_quote).
QUOTE_CACHE_SECONDS = float(os.environ.get("QUOTE_CACHE_SECONDS") or 5.0)
# A DISPLAY read (the Freedom game screen) may show a quote this old rather than call
# Schwab per fund while a human waits; one batched call refreshes the stale ones first.
VIEW_QUOTE_MAX_AGE_SECONDS = float(os.environ.get("VIEW_QUOTE_MAX_AGE_SECONDS") or 300.0)
VIEW_QUOTE_PRIME_AGE_SECONDS = float(os.environ.get("VIEW_QUOTE_PRIME_AGE_SECONDS") or 30.0)
# /api/index/game is shared by every open tab for this long (and recomputed at once
# when the book's state file changes), so polling tabs don't each pay for it.
GAME_VIEW_CACHE_SECONDS = float(os.environ.get("GAME_VIEW_CACHE_SECONDS") or 20.0)

# ---- INTERACTIVE fetch budget (a human is waiting) -------------------------
# The knobs above are the BACKGROUND budget: 4 attempts x a 20s call timeout plus
# 1+2+4s of backoff is ~87 SECONDS for a single symbol. That is correct for the
# warm sweep and the alert scheduler, which nobody is waiting on.
#
# It is wrong for an HTTP request. The frontend aborts at 60s
# (frontend/src/api.js TIMEOUT_MS), so the background budget for ONE symbol does
# not fit inside the window it is spent in — and a route like /api/entry-gate
# fans out to ~13 symbols. See fetch_budget.py. PROPOSED_DEFAULT throughout;
# each is env-overridable so a slow provider can be accommodated without a deploy.
#
# Worst case per symbol: 10 + 0.5 + 10 = ~21s (was ~87s). Two attempts rather
# than one deliberately: a single dropped connection should not cost the operator
# a stale read, and the deadline below is what bounds the fan-out anyway.
INTERACTIVE_MAX_RETRIES = int(os.environ.get("INTERACTIVE_MAX_RETRIES") or 2)
INTERACTIVE_TIMEOUT_SECONDS = float(os.environ.get("INTERACTIVE_TIMEOUT_SECONDS") or 10.0)
INTERACTIVE_BACKOFF_BASE_SECONDS = float(
    os.environ.get("INTERACTIVE_BACKOFF_BASE_SECONDS") or 0.5)
INTERACTIVE_BACKOFF_MAX_SECONDS = float(
    os.environ.get("INTERACTIVE_BACKOFF_MAX_SECONDS") or 2.0)

# The whole-request deadline. Past this instant a request stops calling providers
# and serves cached frames instead. 45s sits under the frontend's 60s abort with
# room for the response itself, so the SERVER decides the outcome rather than the
# browser: a degraded-but-labelled answer beats a spinner that never resolves.
INTERACTIVE_DEADLINE_SECONDS = float(
    os.environ.get("INTERACTIVE_DEADLINE_SECONDS") or 45.0)

# ---- CFM mechanics ---------------------------------------------------------
# Default LEAP position size (deep-ITM calls per stock). Pre-fills the entry
# ticket's quantity and sizes the capital/reserve gate when no quantity is
# passed; it's editable per trade. Override the default via the LEAP_CONTRACTS
# env var (e.g. on Fly) without touching code.
LEAP_CONTRACTS = int(os.environ.get("LEAP_CONTRACTS") or 1)
LEAP_TARGET_DELTA = 0.90
LEAP_DELTA_MIN = 0.88        # preferred LEAP delta band (offer strikes to choose)
LEAP_DELTA_MAX = 0.91
LEAP_TARGET_DTE = 180
RISK_FREE_RATE = 0.04        # for Black–Scholes greeks (delta recomputed to match TOS)
SHORT_ATR_MULT = 1.5         # short strike = stock - 1.5 * ATR (legacy flat default;
                              # superseded by STRIKE_TABLE below for regime/posture-aware picks)
SHARE_CAP = 500              # accumulate to 500 shares per stock, then rotate

# ---- Shares-primary base leg (v3.0 / schema v20) ---------------------------
# With real shares as the active base leg, a "contract" of coverage is a literal
# 100-share round lot. Fragments below one round lot can never be sold against
# (HARD_CFM_RULE) — see position_manager.covered_lots.
SHARES_PER_LOT = 100
# PROPOSED_DEFAULT — per-position lot-cost ceiling (SIZE-BLOCKED). No coded
# per-position dollar cap existed before the migration (only the book-wide
# MAX_DEPLOYED_CAPITAL); this blocks a high-priced name whose single 100-share
# lot would blow the position envelope. Override via the PER_POSITION_CAP_USD env.
PER_POSITION_CAP_USD = float(os.environ.get("PER_POSITION_CAP_USD") or 15000)
# PROPOSED_DEFAULT — weekly juice adequacy floor for a SHARES base, denominated
# against DEPLOYED SHARE CAPITAL (spot x shares) rather than LEAP cost.
#
# Recalibrated in v21 from the inherited LEAP number (1.5) down to 0.75. The LEAP
# figure was a yield on a ~50%-of-spot premium; the same dollars of weekly
# extrinsic measured against the FULL share cost land several-fold lower, so
# carrying 1.5 across denominators would have rejected essentially the whole
# universe. 0.75 is the midpoint of the 0.7-0.8%/wk band.
#
# TWO CONSUMERS, WITH DIFFERENT AUTHORITY — read this before changing the number:
#
#   1. ENTRY (scan): the JUICE_ENGINE arm of scan_triggers.shadow_floor. STILL
#      SHADOW ONLY — see that function; it has zero blocking authority over a
#      scan verdict and no switch exists to give it any. Unchanged.
#   2. POSITION (held): the weekly income target in leap_policy.leap_health for a
#      SHARES base, which DOES carry authority — it drives the JUICE_INADEQUATE
#      alert and the recommendation engine's JUICE_HURDLE_FAIL trigger, and that
#      trigger emits an EXIT. Graduated deliberately (operator decision, 2026-09);
#      before it, the whole income hurdle was dark on a shares position because
#      leap_health had only a LEAP-cost denominator.
#
# So raising this number now proposes exiting live positions, where before it only
# moved a shadow ranking. It is the SHARE-denominated bar; the LEAP arm keeps
# account_gate.weekly_yield_target_pct (a yield on ~50%-of-spot premium, several
# times higher), and the two must never be swapped.
SHARES_JUICE_FLOOR_PCT = 0.75

# ---- Inflation-beating income floor (shares positions only) ---------------
# TRAVIS_EXTENSION, operator decision 2026-09. SHARES_JUICE_FLOOR_PCT above is
# the STRATEGY's own income ambition — 0.75%/wk simple-annualizes to ~39%/yr,
# a bar for the entry-time ranking and for "is this the best use of the
# capital" roll/redeploy guidance. It is NOT a statement about what the
# operator actually needs, and conflating the two turned a healthy position
# into a page: a shares position running below 0.75%/wk but still comfortably
# above a real-inflation estimate is not "losing value," it is merely
# underperforming the strategy's own ambition.
#
# This is that second, lower bar — the weekly yield that keeps pace with a
# conservative (worse-than-official-CPI) inflation estimate, simple-divided
# across 52 weeks so it is directly comparable to SHARES_JUICE_FLOOR_PCT (same
# denominator: spot x shares, never LEAP capital, a smaller and different
# basis — see leap_policy.leap_health).
#
# leap_policy.leap_health() treats a SHARES position as `juice_adequate` when
# it clears EITHER bar, not just the strategy's own ambition — that single
# flag is what both the JUICE_INADEQUATE alert and the recommendation
# engine's JUICE_HURDLE_FAIL EXIT trigger read (see SHARES_JUICE_FLOOR_PCT's
# note above on that shared authority), so this floor changes both: a
# position that still beats inflation no longer pages the operator, and no
# longer proposes exiting/redeploying capital that is doing its job fine.
INFLATION_TARGET_ANNUAL_PCT = 11.0   # PROPOSED_DEFAULT — conservative real-inflation estimate,
                                     # deliberately above the official ~4% CPI figure
INFLATION_JUICE_FLOOR_PCT = round(INFLATION_TARGET_ANNUAL_PCT / 52, 4)   # ~0.2115%/week

# ---- Tradeability floor (scan veto) ---------------------------------------
# PROPOSED_DEFAULT. A hard ACCOUNT constraint, not an opinion about the chart, so
# it is one of the few things that still vetoes an entry outright: a name whose
# round-trip crossing costs more than the premium the trade exists to collect is
# not enterable at any rank. Denominated as the bid-ask spread as a PERCENT of the
# contract mid, which is the shape `spread_monitor` already samples — so the veto
# and the execution-time spread gate speak the same units.
TRADEABILITY_MAX_SPREAD_PCT = 15.0

# Cash-secured-put weekly yield floor, denominated on COLLATERAL (premium /
# (strike x 100)) — deliberately NOT SHARES_JUICE_FLOOR_PCT above, which is
# denominated on share cost. The two measure a yield on different capital and
# sharing one constant would make the same number mean two things. Lower than the
# share floor because collateral is the full strike rather than the discounted
# entry the put is trying to win. RANKING input only: like the share-side floor it
# carries NO veto authority, and no switch exists to give it any.
PUT_JUICE_FLOOR_PCT = 0.50

# ---- CSP route threshold (scan_verdict.route) ------------------------------
# DELIBERATELY its own constant, lower than SPOT_ATR_EXTENSION_MAX above.
#
# route() used to reuse SPOT_ATR_EXTENSION_MAX outright — the same bar the old
# Level-4 right-spot veto used to BLOCK an entry now SELECTED its route, on the
# reasoning that "no constant of its own" was needed. That coupling meant the
# route could only be loosened by also loosening the (shadow, no-authority)
# chart-structure extension display, which nobody asked for. Splitting them
# lets the put route trigger earlier — more ELIGIBLE names get "sell a weekly
# put instead of buying shares" as their route — without touching
# chart_structure.py's unrelated metric. PROPOSED_DEFAULT — operator preference,
# not a veto: routing is advisory-only (see scan_verdict.route docstring).
CSP_ROUTE_ATR_EXTENSION_MAX = 1.0

# ---- Cash-secured put ORDER PLACEMENT (CSP Stage 3) ------------------------
# DEFAULT FALSE, and the default is the point.
#
# Stages 1 and 2 make the application able to TRACK and MONITOR a put opened by
# hand at the broker. This flag is the only thing that lets it PLACE one, and it
# is not to be turned on until Stage 2 has run against a real position for at
# least 14 days and a human has reviewed what it did. That review is not a
# formality: Stage 2's re-gate and mandatory expiry-day check are the safety
# machinery the placement path relies on, and machinery that has never been
# watched working is not machinery you should let open positions.
#
# When FALSE (the default) the put actions behave EXACTLY as they did in Stage 1:
# a `put_opened` books a fill that already happened at the broker, and nothing is
# ever constructed or transmitted. Flipping it changes one branch and nothing
# else — there is no parallel path.
CSP_ORDER_PLACEMENT_ENABLED = (
    os.environ.get("CSP_ORDER_PLACEMENT_ENABLED", "0").strip().lower()
    in ("1", "true", "yes"))

# ---- EQUITY (shares) ORDER PLACEMENT --------------------------------------
# DEFAULT FALSE, same as the put flag and for a sharper reason.
#
# The app had NEVER transmitted an equity order. `schwab_api.build_equity_order`
# is marked LIVE_VERIFY throughout: the equity instruction verbs ("BUY"/"SELL"
# rather than the option BUY_TO_OPEN family), `assetType: "EQUITY"` as an ORDER
# field (it appears only in READ parsing elsewhere), and the share-count quantity
# semantics were all BELIEVED but unconfirmed. The Phase-0 audit's requirement
# (§7) was to capture an accepted previewOrder and reconcile before enabling a
# place path.
#
# That requirement is met in the strongest available form rather than by a
# one-time manual capture: `_place_equity_live` runs a live previewOrder and
# REFUSES TO PLACE unless Schwab accepts it. Schwab's own validator confirms the
# payload on every single order, so the fields cannot be wrong-but-unnoticed and
# the verification cannot go stale. See executor._place_equity_live.
EQUITY_ORDER_PLACEMENT_ENABLED = (
    os.environ.get("EQUITY_ORDER_PLACEMENT_ENABLED", "0").strip().lower()
    in ("1", "true", "yes"))

# PROPOSED_DEFAULT — the maximum DTE a placed put may carry. WEEKLY EXPIRIES
# ONLY: 10 days admits the standard weekly (and a Monday ticket on a Friday two
# weeks out) while refusing a monthly, which is a different trade wearing this
# one's clothes — lower premium per week, across a window you cannot re-check.
PUT_MAX_DTE = 10

# ---- Dry-powder cash-secured-put sleeve (TRAVIS_EXTENSION) -----------------
# A SECOND, DISTINCT use of the put instrument from the CSP ENTRY mechanism
# above (scan_verdict.route / CSP_ROUTE_ATR_EXTENSION_MAX). That one is a
# TIMING delay on an entry the strategy already wants to make — assignment is
# the accepted, even hoped-for, outcome. This one is short-duration premium
# collection on capital that cannot support a new full position — assignment
# is an ACCIDENT to be flagged for review, never the goal. Same instrument,
# opposite risk posture: kept in its own module (csp_dry_powder.py) with its
# own config block so neither can drift into sharing a constant that would
# silently mean two different things.
#
# SHADOW-ONLY. Nothing here touches state.json or migrations.py — see
# csp_dry_powder.py's storage docstring for why its log is a side channel
# (gate_telemetry.py's pattern) rather than a schema-versioned store. There is
# no live order path for this sleeve in this change, and none is scoped.

# "Extended" for THIS sleeve: price above both EMAs, and the fast/slow EMA gap
# (as % of price) at or above this bar. Deliberately a DIFFERENT "extended"
# than the CSP-entry route's ATR-normalized MA21 distance — different EMAs,
# different intuition (a momentum-spread screen, not an entry-timing signal).
# PROPOSED_DEFAULT — needs calibration once shadow data exists.
DRY_POWDER_EMA_FAST = 8
DRY_POWDER_EMA_SLOW = 21
DRY_POWDER_EMA_GAP_MIN_PCT = 2.0

# OTM put delta band scanned for a qualifying strike. The FURTHEST-OTM (lowest
# delta) strike inside this band that still clears the yield floor is chosen —
# safety-first, not premium-first. PROPOSED_DEFAULT.
DRY_POWDER_PUT_DELTA_MIN = 0.10
DRY_POWDER_PUT_DELTA_MAX = 0.25

# Annualized weekly-equivalent yield floor on COLLATERAL (strike x 100) — the
# bar a candidate strike must clear before it is ever selected. Its OWN
# constant: not PUT_JUICE_FLOOR_PCT (unannualized, and belongs to the CSP
# ENTRY mechanism's ranking, not this sleeve's selection) and not
# SHARES_JUICE_FLOOR_PCT. PROPOSED_DEFAULT — needs calibration once shadow
# data exists.
DRY_POWDER_YIELD_FLOOR_ANNUALIZED_PCT = 15.0

# When the 1-week and the 2-week-normalized-to-weekly yield are within this
# many percentage points of each other, prefer the SHORTER duration — it
# preserves the weekly reassessment option. PROPOSED_DEFAULT.
DRY_POWDER_DURATION_TIE_TOLERANCE_PCT = 0.5

# Retention for the dry-powder shadow log, same rationale as
# GATE_TELEMETRY_RETENTION_DAYS above (one file per scan day; retention is a
# file unlink, never a rewrite).
DRY_POWDER_LOG_RETENTION_DAYS = 180

# ---- Day-trade sleeve (TRAVIS_EXTENSION) -----------------------------------
# A SEPARATE rules-based intraday strategy (see backend/daytrade/) for capital
# too small to fit a CFM position — NOT the CFM strategy, and the rotation
# regime gate does not feed into it. Shares Schwab auth, quotes, and the
# account layer with CFM; nothing else. Phase 2 added the signal engine
# (rules 3-8). Phase 3 adds the execution adapter interface (PaperAdapter for
# now; SchwabAdapter is Phase 6, live money, not built here) and the trade
# log — still no state.json involvement, and paper mode places no real order
# (see daytrade/store.py for the side-channel storage this writes to — the
# same zero-authority pattern csp_dry_powder.py uses above). Every constant
# below is a PROPOSED_DEFAULT taken directly from the strategy brief; none
# has been calibrated against real fills.

# Rule 1 — nightly universe screen bounds.
DAYTRADE_MIN_PRICE = 20.0
DAYTRADE_MAX_PRICE = 150.0
DAYTRADE_MIN_AVG_VOLUME = 1_000_000
DAYTRADE_AVG_VOLUME_LOOKBACK_DAYS = 20
DAYTRADE_ATR_PCT_MIN = 2.0
DAYTRADE_ATR_PCT_MAX = 5.0
DAYTRADE_UNIVERSE_MIN = 3
DAYTRADE_UNIVERSE_MAX = 15
# Its OWN ATR window — NOT ATR_WINDOW above (CFM's 9-day ATR): rule 5's stop
# is daily ATR(14), a different tunable that must not silently share CFM's.
DAYTRADE_ATR_WINDOW = 14

# Rule 2 — signal window, 8:30-10:00 AM CT. Expressed in ET rather than adding
# a second timezone to the process: 8:30-10:00 CT == 9:30-11:00 ET year-round
# (both zones observe the same US DST transitions on the same date), and
# alert_scheduler's clock is already ET.
DAYTRADE_WINDOW_START_ET = "09:30"
DAYTRADE_WINDOW_END_ET = "11:00"
# 5-min bar ingestion cadence during the window.
DAYTRADE_BAR_INTERVAL_MINUTES = 5

# Nightly screener run time (ET, pre-market — before DAYTRADE_WINDOW_START_ET)
# — mirrors the once-per-day-after-threshold shape of alert_scheduler.
# maintenance_due. Runs the MORNING of the trading day it's for (files under
# now.date() itself, see daytrade/scheduler.py's _run_screen), not the
# evening before: by 4 AM ET the prior session's daily bar is fully settled
# (no late corrections a right-after-close run could still catch), and any
# provider data lag from the prior evening has had hours to clear.
DAYTRADE_SCREEN_ET = "04:00"

# Rule 3 — setup: a 5-min candle closing beyond the prior-day level on volume
# at/above this multiple of the symbol's average 5-min volume. "Average 5-min
# volume" is a PHASE-2 INTERPRETATION CALL: there is no historical intraday
# bar archive yet (Phase 1 only ingests the current day), so the baseline is
# the RUNNING average of that symbol's own bars ingested so far that day
# (daytrade/signals.py's _avg_prior_volume), not a multi-day same-time-of-day
# average. Revisit once historical intraday bars exist to compare against.
DAYTRADE_SETUP_VOLUME_MULT = 1.5

# Rule 4 — entry: cancel the setup if the break doesn't trigger within this
# many candles after the setup candle.
DAYTRADE_ENTRY_EXPIRY_CANDLES = 2

# Rule 5 — stop: daily ATR(14) / this divisor, from entry.
DAYTRADE_STOP_ATR_DIVISOR = 4.0

# Rule 6 — target: take half size at this many R, move stop to breakeven for
# the remainder, which then runs to the full-target R or the window cutoff
# (DAYTRADE_WINDOW_END_ET above — rule 6's "10:00 cutoff" IS rule 2's window
# end, not a separate constant).
DAYTRADE_HALF_TARGET_R = 1.0
DAYTRADE_FULL_TARGET_R = 2.0
# The remainder after the half target no longer exits at a fixed +2R: it rides
# a TRAILING stop (signals._advance_trail). Loose while below DAYTRADE_FULL_
# TARGET_R — the stop starts at breakeven and trails the best price by
# DAYTRADE_TRAIL_LOOSE_R of initial risk, so the trade can't lose money — then,
# once price reaches DAYTRADE_FULL_TARGET_R, it tightens to DAYTRADE_TRAIL_
# TIGHT_R so the winner keeps running but banks most of the gain. The stop
# never loosens; the 10:00-window-end time cutoff still closes whatever's open.
DAYTRADE_TRAIL_LOOSE_R = 1.0
DAYTRADE_TRAIL_TIGHT_R = 0.5

# Rule 7 — risk: % of account risked per trade (sized off the stop distance),
# max trades/day, and the day-stop trigger (two losing trades OR cumulative
# R at/above DAYTRADE_DAILY_STOP_R halts new entries for the rest of the day
# — existing signals already in flight still play out). The trades/day cap
# is a THROUGHPUT limit, not a risk limit — DAYTRADE_MAX_LOSSES_PER_DAY and
# DAYTRADE_DAILY_STOP_R are the independent guardrails that actually bound a
# bad day's loss (still just 2 losing trades = ~2% of equity, regardless of
# this cap), so raising it only lets a genuinely good day capture more of
# the valid setups instead of stopping early — it doesn't raise worst-case
# downside. DAYTRADE_MAX_POSITION_PCT below is the independent guardrail
# for a DIFFERENT failure mode — a single trade's dollar notional dwarfing
# the others' — that raising this throughput cap doesn't touch either.
DAYTRADE_RISK_PCT = 1.0
DAYTRADE_MAX_TRADES_PER_DAY = 10
DAYTRADE_MAX_LOSSES_PER_DAY = 2
DAYTRADE_DAILY_STOP_R = 2.0
# Capital per trade and per day — the operator's budgeting plan: each trade
# commits at most DAYTRADE_MAX_POSITION_PCT of the budget (dry powder) in
# shares (1-1.5%), and the day's cumulative entries commit at most
# DAYTRADE_MAX_DAILY_DEPLOY_PCT (10-15%; 10 trades x 1.5% = 15%). Both bind
# on capital, not risk: the ATR-based stop is tight (~0.7% of price), so the
# 1% DAYTRADE_RISK_PCT sizing above never binds at these sizes and stays
# only as an upper bound. signals._enter_trade sizes to the tightest of
# risk, per-trade capital, and what's left of the day's deploy cap.
DAYTRADE_MAX_POSITION_PCT = 1.5
DAYTRADE_MAX_DAILY_DEPLOY_PCT = 15.0
# FALLBACK ONLY as of daytrade/budget.py: the scheduler sizes off the primary
# book's real dry-powder deploy capacity (position_manager.capital_summary()
# ["deployable"]) on every run, and only falls back to this static figure
# when that read fails (no primary book yet, Schwab not connected, a state
# error) — never for a successfully-read $0, which is the sleeve's honest
# budget when CFM has no dry powder right now. Override with the
# DAYTRADE_ACCOUNT_EQUITY env var; still paper-only (config.daytrade_mode()),
# so a stale fallback figure is a sizing inaccuracy, never a financial risk.
DAYTRADE_ACCOUNT_EQUITY = float(os.environ.get("DAYTRADE_ACCOUNT_EQUITY", "5000"))

# ---- Round 2 rule updates (doc: "Day Trading Module — Round 2 Rule Updates")
# Round 1 (paper, 2026-09-24..10-20, 51 closed) found: entries at/after 10:30
# ET lost more than the whole run (-3.2R), three trades entered ON the 10:55
# cutoff bar were never closed, and 1R in dollars drifted ~300x ($0.14-$52)
# because the 1.5%-of-budget notional cap — not the stop distance — set size.
#
# The rule round every NEW trade-log row is stamped with ("round"). The paper
# trial (daytrade/trial.py) counts only trades from this round, so a new round
# starts a fresh 50-trade run instead of inheriting the last round's
# "complete". Rows written before rounds existed read as round 1.
DAYTRADE_RULES_ROUND = 2

# Change 1 — entry window. A setup that would arm, or a break that would
# trigger an entry, at or after DAYTRADE_LAST_ENTRY_ET is rejected
# (entry_window_closed), as is any entry with fewer than
# DAYTRADE_MIN_MINUTES_TO_CUTOFF minutes left before the time cutoff
# (DAYTRADE_WINDOW_END_ET, when open positions are flattened) —
# insufficient_time.
DAYTRADE_LAST_ENTRY_ET = "10:30"
DAYTRADE_MIN_MINUTES_TO_CUTOFF = 25

# Change 3 — size every trade by FIXED DOLLAR RISK:
#   shares = floor(DAYTRADE_RISK_PER_TRADE_USD / |entry - stop|)
# "fixed_usd" (Round 2 default) uses that dollar figure and ignores the
# budget-percentage caps above (DAYTRADE_RISK_PCT / MAX_POSITION_PCT /
# MAX_DAILY_DEPLOY_PCT), which are what shrank Round 1 to 1-share trades.
# "pct_equity" is the pre-Round-2 behaviour (risk = DAYTRADE_RISK_PCT of the
# live budget, capped by those percentages) and stays available.
# DAYTRADE_MAX_NOTIONAL_PER_TRADE_USD is the safety cap in fixed_usd mode: if
# it binds, the entry still goes but a size_capped event records the dollar
# risk actually taken (never a silent shrink). Below DAYTRADE_MIN_SHARES (any
# mode) the trade is skipped as size_too_small — one-share trades round off
# the risk and don't represent live fills.
DAYTRADE_SIZING_MODE = os.environ.get("DAYTRADE_SIZING_MODE", "fixed_usd").strip().lower()
DAYTRADE_RISK_PER_TRADE_USD = float(os.environ.get("DAYTRADE_RISK_PER_TRADE_USD", "50"))
DAYTRADE_MAX_NOTIONAL_PER_TRADE_USD = float(
    os.environ.get("DAYTRADE_MAX_NOTIONAL_PER_TRADE_USD", "10000"))
DAYTRADE_MIN_SHARES = 10

# ---- Paper-trading trial (operator decision, not in the original brief) ---
# The brief's own success gate: a tracked run in paper mode before ever
# flipping config.daytrade_mode() to live. Sized at the brief's own backtest
# precedent ("two rounds of 50 trades"). See daytrade/trial.py:
# trial_status() aggregates every CLOSED trade across every day's trade log
# and, once completed_trades reaches this target, daytrade/scheduler.py
# stops taking new entries (any trade already open that day still plays out
# normally) — going live from there is an explicit operator call, never
# automatic.
DAYTRADE_TRIAL_TRADES = 50

# Daily performance digest send time (ET) — see daytrade/digest.py /
# scheduler.py's _maybe_daily_digest. Same once-per-day-after-threshold
# shape as DAYTRADE_SCREEN_ET, but anchored to the trading session instead
# of the screener: comfortably after DAYTRADE_WINDOW_END_ET (~11:00 ET) so
# the day's results have fully wrapped before summarizing them.
DAYTRADE_DIGEST_ET = "17:00"


def daytrade_mode() -> str:
    """'paper' (default) or 'live' — selects which daytrade.adapters
    ExecutionAdapter daytrade.adapters.get_adapter() returns. Env-only for
    now (DAYTRADE_MODE), no persisted UI toggle yet: the brief's own Phase 6
    (live Schwab adapter) doesn't exist in this change, so 'live' has
    nothing to select — get_adapter() raises rather than silently running
    paper under a live-sounding flag."""
    return os.environ.get("DAYTRADE_MODE", "paper").strip().lower()


# ---- Dividend income profile (schema v21) ---------------------------------
# TRAVIS_EXTENSION — NOT a CFM rule. The CFM source prefers volatile names for
# their juice and warns against "safe" low-vol stocks; the dividend sleeve is an
# extension made viable by the shares-primary model (dividends are actually
# collected now, which was never true under a LEAP). Every constant below is a
# PROPOSED_DEFAULT. See income_profile.py for the boundary this must not cross.

# The dividend-peer RS3M benchmark that replaces the growth-tilted sector ETF for
# a DIVIDEND_COMPOUNDER's SECTOR leg only. The RS3M-vs-SPY leg is never affected.
DIVIDEND_PEER_BENCHMARK = (os.environ.get("CFM_DIVIDEND_BENCHMARK") or "SCHD").strip().upper()
# The configured alternatives; anything else falls back to SCHD rather than
# silently comparing against a symbol with no bars.
DIVIDEND_PEER_BENCHMARKS = ("SCHD", "VYM", "NOBL")
if DIVIDEND_PEER_BENCHMARK not in DIVIDEND_PEER_BENCHMARKS:
    DIVIDEND_PEER_BENCHMARK = "SCHD"

# Every non-sector comparison frame a scan sweep must warm before it runs — SPY
# plus whichever dividend peer is configured. One tuple so adding a third
# benchmark later does not mean finding four hand-maintained prefetch lists.
def scan_base_frames() -> list:
    return [BENCHMARK, DIVIDEND_PEER_BENCHMARK]


# Trailing annual dividend yield (PERCENT) at or above which an untagged candidate
# is classified DIVIDEND_COMPOUNDER. An explicit operator assignment in
# state.metadata.income_profile_overrides always wins; an UNKNOWN yield never
# auto-enrolls (it falls back to JUICE_ENGINE).
DIVIDEND_PROFILE_MIN_YIELD_PCT = 2.5

# Weeks per year for the dividend leg of the combined weekly-equivalent yield.
# [COMBINED_YIELD_DAY_COUNT] The dividend input is a QUOTED ANNUAL RATE, and /52
# is the conventional weekly-equivalent reading of one. The juice leg rides the
# 7-calendar-day base already pinned by burn.net_juice_per_week
# ([NET_JUICE_TIME_BASE]); the two differ by ~1.8% OF THE DIVIDEND LEG (52 vs
# 365/7 = 51.07 weeks), which is immaterial against the floors but is pinned by
# test_dividend_profile so it cannot drift.
DIVIDEND_WEEKS_PER_YEAR = 52

# SHADOW combined weekly-equivalent yield floor for a DIVIDEND_COMPOUNDER (%/wk).
COMBINED_YIELD_FLOOR_WK = 0.5
# Sub-floor: the JUICE component alone must still clear the estimated round-trip
# spread cost. A name whose weekly extrinsic can't pay for its own crossing is a
# buy-and-hold, not a CFM position — logged as JUICE_BELOW_SLIPPAGE. Expressed as
# an absolute per-share floor on the post-haircut weekly extrinsic, because a
# PROPORTIONAL haircut can never flip the sign of a positive yield and so could
# never trigger.
MIN_WEEKLY_EXTRINSIC_AFTER_SLIPPAGE_PS = 0.05

# ---- Trailing juice CAPACITY (shadow) -------------------------------------
# TRAVIS_EXTENSION. Every constant here is a PROPOSED_DEFAULT.
#
# The scan's weekly juice is a SPOT reading, so it cannot tell a normally-juicy
# name sitting in IV compression (transient, recoverable) from an instrument that
# is BUILT low-vol (structural, never recoverable — midstream MLPs, diversified
# sector ETFs). The discriminator is historical CAPACITY: the trailing median of
# the achievable combined weekly yield, which a compression leaves near its
# long-run level and a structurally-thin name never lifts.
#
# SHADOW ONLY — see juice_capacity.py. The metric is computed, persisted and
# displayed with ZERO authority: it gates nothing, hides nothing, ranks nothing.
# There is deliberately no switch that grants it any; graduating it is a reviewed
# code change (the same contract scan_triggers.shadow_floor and chart_structure
# carry).
CAPACITY_WINDOW_DAYS = 252   # PROPOSED_DEFAULT — trailing observations in the median (~1 trading year)
# Below this many observations capacity is INSUFFICIENT_HISTORY — never a number.
# Deliberately the same floor iv_history._MIN_POINTS uses for IV rank: the same
# "a rank/median over a handful of points is noise" judgement, so the two stores
# can't disagree about when a trailing statistic becomes meaningful.
CAPACITY_MIN_OBS = 20        # PROPOSED_DEFAULT — minimum observations before a number
# Retained distinct observation DATES per symbol. Above the window so the median
# never sits flush against the trim boundary (a trim at exactly the window would
# drop the oldest in-window point the moment a new one lands).
CAPACITY_RETENTION_DAYS = 280   # PROPOSED_DEFAULT
# The ATR multiplier capacity is denominated against. Bound to SHORT_ATR_MULT so
# capacity measures EXACTLY what the scan's displayed GROSS/WK measures — an
# apples-to-apples comparison the operator can verify against the scan table by
# eye. It is deliberately NOT the regime x posture STRIKE_TABLE nor the
# documented STRIKE_ATR_MULT_GREEN/YELLOW pair: those drive the option-chain
# drawer's live suggestion, they disagree with each other (see the strike-policy
# follow-up above), and denominating capacity differently from the juice shown
# beside it would make "capacity 0.85 vs current 0.42" partly an artifact of two
# different strikes. Every observation records the atr_mult and the regime it was
# taken under, so moving to a regime-aware basis later is a re-derivation over
# retained inputs rather than a lost history.
CAPACITY_STRIKE_ATR_MULT = SHORT_ATR_MULT

# Shares-only enforcement (schema v20). Shares are the active base leg and the
# LEAP diagonal is read-only LEGACY: existing history stays queryable and priced,
# but no NEW LEAP may be opened, added to, or rolled — executor.execute rejects
# the LEAP-opening actions (buy_leap / roll_leap / open_position_atomic) with
# LegacyLeapBlocked. This is PERMANENT and deliberately not env-overridable: there
# is no production path back to LEAP entry. The constant survives only as a
# test/replay seam — the suite and seed_demo_data set the ATTRIBUTE directly
# (config.LEGACY_LEAP_READONLY = False) to replay historical LEAP fills and build
# legacy fixtures against the immutable log. See position_types.py.
LEGACY_LEAP_READONLY = True

# One-time book reset via the API (POST /api/admin/reset-book). OFF by default —
# a destructive "start over" (clears positions + the execution log + derived
# ledgers) must never be reachable by accident. Turn it on only for the reset,
# then turn it back off:  fly secrets set RESET_BOOK_ENABLED=1  (and later unset).
# The endpoint still requires login + a typed "RESET" confirmation on top of this.
RESET_BOOK_ENABLED = (os.environ.get("RESET_BOOK_ENABLED", "0") == "1")

# ---- Weekly short strike selection: regime x posture table -----------------
# HARD_CFM_RULE ("Genius System" market-timing table). The weekly short strike
# distance below spot is set by BOTH an ATR multiplier and a minimum ITM% floor,
# keyed by market regime (green/yellow/red) and the operator's risk posture
# (aggressive/conservative, an editable persisted setting — see strike_policy.py).
# The strike used is whichever candidate sits FURTHER below price (max
# protection wins):
#   atr_strike = price - atr_mult * ATR
#   itm_strike = price * (1 - itm_pct)
#   strike     = min(atr_strike, itm_strike), rounded to $0.50
# Values are (atr_mult, itm_pct as a decimal). RED entries are still blocked
# (Level 1 regime gate, unchanged); the RED row here only feeds the defend /
# roll-down strike selector for an already-open position during a red tape.
STRIKE_TABLE = {
    "green":  {"aggressive": (0.0, 0.00), "conservative": (0.5, 0.01)},
    "yellow": {"aggressive": (0.5, 0.02), "conservative": (1.0, 0.03)},
    "red":    {"aggressive": (1.0, 0.04), "conservative": (1.5, 0.05)},
}
STRIKE_POSTURES = ("aggressive", "conservative")
DEFAULT_STRIKE_POSTURE = "conservative"  # PROPOSED_DEFAULT until the operator picks

# HARD_CFM_RULE — Travis's documented short-strike depth policy keyed to the
# published market regime: 1.5x ATR distance in a GREEN tape, 2.0x ATR in YELLOW,
# and RED blocks new entries (the Level 1 regime gate, unchanged). These are the
# canonical multiples the strategy is documented against.
#
# SCOPED FOLLOW-UP (partially applied — see below): the live STRIKE_TABLE above
# encodes a DIFFERENT, internally-consistent scheme (shallower-when-safe ->
# deeper-when-dangerous: conservative green 0.5x, yellow 1.0x, red 1.5x) that
# predates this policy and STILL drives entry, defend, and the roll-down
# selector — unified reconciliation of the table to these multiples changes
# calibrated strategy numbers for aggressive + RED defend rows too, so THAT
# remains deliberately deferred (see CHANGELOG "strike-policy follow-up").
# What IS now wired up (2026-09, roll-dialog audit): the roll dialog's OWN
# target-strike label/default (option_chain.roll_options, via
# strike_policy.regime_target_strike) reads these two constants directly,
# scoped to that one dialog only — not STRIKE_TABLE, not entry, not the
# defend/roll-down selector, which are untouched by this change.
# The regime plumbing is already correct: strike_policy.suggest_strike() consumes
# screening.regime()["status"], which is now the dwell-adjusted PUBLISHED regime.
STRIKE_ATR_MULT_GREEN = 1.5    # HARD_CFM_RULE — documented GREEN short-strike ATR distance
STRIKE_ATR_MULT_YELLOW = 2.0   # HARD_CFM_RULE — documented YELLOW short-strike ATR distance

# TRAVIS_EXTENSION — the ITM% floor under the roll dialog's regime_target_strike
# (STRIKE_ATR_MULT_GREEN/YELLOW above), applied uniformly across green/yellow/red
# as a hard floor beneath whichever ATR-multiple target results. Deliberately a
# separate constant from STRIKE_TABLE's per-cell itm_pct values (0.00-0.05) —
# conflating the two would silently retune STRIKE_TABLE's own calibration.
ROLL_REGIME_TARGET_ITM_FLOOR_PCT = 0.03

# PROPOSED_DEFAULT — the roll week-ranking's parity band (juice/wk, roll_advisor
# §1.1): two candidate weeks within this many percentage-points/wk of each other
# are treated as a tie, broken toward the SHORTER DTE (fewer days of gap risk,
# more roll opportunities) rather than literal-max juice/wk.
ROLL_JUICE_PARITY_BAND_PCT = 0.05

# PROPOSED_DEFAULT — once a target strike is displayed in an open Roll dialog, it
# is held (not flipped) until the continuous (pre-rounding) target drifts more
# than this many ATRs past the rounding boundary that produced it. Prevents a
# few-cent spot wobble from flipping the displayed default strike mid-decision.
ROLL_TARGET_DEADBAND_ATR_MULT = 0.25

# PROPOSED_DEFAULT — the Roll dialog's CURRENT SHORT block flags its quote
# snapshot STALE (advisory badge only) when the underlying chain fetch is older
# than this many seconds. Matches option_chain._CHAIN_TTL's 5-minute cache: this
# is deliberately far tighter than the cache TTL so the badge fires well before
# the snapshot is at its oldest possible.
ROLL_QUOTE_STALE_SECONDS = 60

LEAP_ROLL_DTE = 30           # (legacy, unused) superseded by LEAP_ROLL_DTE_FLOOR
                              # in the LEAP capital-preservation section below
ROLL_MAX_DTE = 45            # short-roll picker offers expirations out to this DTE

# Minimum DTE a weekly short must carry for its extrinsic to be a fair juice
# comparison. A coming-Friday with only a day or two left is a stub whose thin
# time value understates the weekly yield and falsely trips the Level-5 juice
# gate. When the current weekly is below this, the option chain compares against
# (and suggests) the next week's weekly — which has a full week of premium.
WEEKLY_MIN_COMPARISON_DTE = 5

# CFM sells a weekly short, so a monthly-only chain can't run the strategy. The
# scorecard flags names without weeklies; the status is near-static so it's cached
# for a week (override the TTL via WEEKLIES_TTL; disable via SCORECARD_CHECK_WEEKLIES=0).
WEEKLIES_CACHE_TTL = 7 * 24 * 3600
# An UNDETERMINABLE probe (None — Schwab error, empty chain, no expirations in
# the window) is pinned too, but only briefly: long enough that one full-universe
# sweep doesn't re-probe the same dead names name-by-name, short enough that a
# transient outage or a newly-listed chain resolves within the hour. Before this
# a None was not cached at all, so every unresolvable name cost a live option-
# chain call — with retry/backoff — on EVERY sweep, forever.
WEEKLIES_UNKNOWN_TTL = int(os.environ.get("WEEKLIES_UNKNOWN_TTL", "3600"))

# ---- Earnings --------------------------------------------------------------
# Around earnings we either roll the short deep-ITM for protection or exit the
# position entirely, so the next report date is surfaced on every open position.
EARNINGS_WARN_DAYS = 7       # flag a position when earnings is within this many days

# The earnings guardrail is only as good as the calendar behind it. Free-tier
# Alpha Vantage dates are frequently wrong or late-updated, and a wrong date fails
# SILENTLY — the earnings alert simply doesn't fire and you roll into a report
# unprotected. Two mitigations (PROPOSED_DEFAULT thresholds):
#  * cross-check Schwab fundamentals when the endpoint exposes a next-earnings
#    field: fill when Alpha Vantage is blank, and flag a conflict when the two
#    disagree by more than EARNINGS_CONFLICT_DAYS;
#  * flag a held name whose earnings date hasn't been refreshed within
#    EARNINGS_STALE_DAYS. Nightly maintenance refreshes held names every day, so a
#    stale date means the refresh path itself is broken — exactly the state in
#    which you'd roll in blind.
EARNINGS_STALE_DAYS = 4
EARNINGS_CONFLICT_DAYS = 3
# PROPOSED_DEFAULT — deep-ITM protective roll THROUGH an earnings report: when a
# candidate roll week spans the next report, the picker suggests a strike this
# deep (the further-below-spot of the ATR-distance and ITM%-floor), beyond any
# regime/posture cell, so the short keeps intrinsic cover across the gap.
EARNINGS_ROLL_ATR_MULT = 2.5
EARNINGS_ROLL_ITM_PCT = 0.08

# ---- Alerting --------------------------------------------------------------
# The operator works a day job — "exit immediately" rules are only followable
# if the app notifies. Threshold provenance is labelled per constant:
#   HARD_CFM_RULE     — a stated CFM rule; changing it changes the strategy.
#   PROPOSED_DEFAULT  — a sensible default pending calibration / preference.

# HARD_CFM_RULE — 75% buyback: CFM roll guideline. When the short has lost >=75%
# of its sale premium with meaningful time left, roll early to capture juice.
BUYBACK_DECAY_PCT = 0.75
BUYBACK_MIN_DTE = 2            # HARD_CFM_RULE — ">2 days to expiration" leg of the rule

# PROPOSED_DEFAULT — roll_advisor.roll_readiness's "clear to roll early" thresholds
# for the Roll modal. Deliberately separate from BUYBACK_DECAY_PCT above (a
# different rule, on a different scale — this one reads extrinsic_captured_pct,
# 0-100, not total premium decay) and from ASSIGNMENT_EXTRINSIC_FLOOR below (a
# hard cents floor, not a percent buffer). Advisory only — see roll_advisor.py.
ROLL_READY_DECAY_PCT = 80.0     # % of sold extrinsic already captured
ROLL_READY_ITM_FLOOR_PCT = 3.0  # % ITM cushion below which the strike itself is thin

# TRAVIS_EXTENSION / PROPOSED_DEFAULT — the recommendation engine's early-roll
# trigger (ROLL_EXTRINSIC_CAPTURED): once this much of the extrinsic sold at
# entry has been captured, the juice is banked and the engine recommends rolling
# OUT to the next weekly to sell fresh extrinsic, whatever the DTE (a contract
# expiring today is the scheduled weekly roll, not an early one). Same 0-100
# extrinsic_captured_pct scale as the Roll modal's advisory badge, and anchored to
# its threshold so the badge and the recommendation can't disagree about "done".
# Distinct from the 75% rule (BUYBACK_DECAY_PCT reads TOTAL premium decay, which
# an ITM short's intrinsic drags down; this reads the extrinsic alone).
ROLL_EXTRINSIC_CAPTURED_PCT = ROLL_READY_DECAY_PCT

# TRAVIS_EXTENSION / PROPOSED_DEFAULT — once ROLL_EXTRINSIC_CAPTURED fires, this
# is the dividing line between the two flavors of roll the recommendation
# offers, both to a fresh higher strike: >= this many DTE left in the CURRENT
# contract -> roll UP in place (same expiration — there's still real time to
# sell against the new strike this week); below it -> roll UP AND OUT to the
# next weekly instead, for a full fresh week of extrinsic rather than a few
# days' worth. See roll_advisor.roll_direction.
ROLL_UP_SAME_WEEK_MIN_DTE = 3

# TRAVIS_EXTENSION / PROPOSED_DEFAULT — the weekly-extrinsic target autopilot rolls toward:
# the NEW short's extrinsic as a % of the stock price, normalised to a 7-day week (the
# same number roll_advisor.juice_per_week shows in the Roll dialog). A live auto-roll
# picks, among strikes at or BELOW the regime/posture strike (never shallower than the
# policy would sell), the one whose weekly extrinsic is closest to this band — inside
# it if any strike is; otherwise the nearest one. CFM_AUTOPILOT_JUICE_LOW/HIGH tune it;
# CFM_AUTOPILOT_JUICE_BAND=0 disables the selection (the regime strike is used as-is).
AUTOPILOT_JUICE_BAND_ENABLED = (os.environ.get("CFM_AUTOPILOT_JUICE_BAND", "1")
                                .strip().lower() not in ("0", "false", "no"))
AUTOPILOT_JUICE_LOW_PCT = float(os.environ.get("CFM_AUTOPILOT_JUICE_LOW") or 0.8)
AUTOPILOT_JUICE_HIGH_PCT = float(os.environ.get("CFM_AUTOPILOT_JUICE_HIGH") or 1.0)
# TRAVIS_EXTENSION / PROPOSED_DEFAULT — a brief intraday spike through
# ROLL_EXTRINSIC_CAPTURED_PCT can revert before the next scheduled quote poll
# ever samples it (POLL_T0_SECONDS), so nothing is ever observed to be >= the
# threshold and no recommendation fires. Once a short's extrinsic capture is
# within this many points of the threshold, market_scheduler.EscalationTracker.
# observe_juice promotes that symbol's quote cadence to POLL_ESCALATED_SECONDS
# (see tier_poll._run_juice_escalations) — same mechanism as a defense-level
# approach — so a genuine crossing is far more likely to land on a poll before
# it snaps back. Decays after ESCALATION_DECAY_MINUTES without a re-trigger.
JUICE_ESCALATION_BAND_PCT = 8.0
# TRAVIS_EXTENSION / PROPOSED_DEFAULT — a second, tighter band nested inside
# JUICE_ESCALATION_BAND_PCT: once capture is THIS close to the threshold, 30s
# (POLL_ESCALATED_SECONDS) still isn't tight enough — bump to
# POLL_CRITICAL_SECONDS instead. Must stay < JUICE_ESCALATION_BAND_PCT (the
# critical zone is nested inside the escalated one, never wider than it).
JUICE_CRITICAL_BAND_PCT = 2.0
POLL_CRITICAL_SECONDS = 10      # PROPOSED_DEFAULT — max freshness in the critical juice zone
# The weekly-juice BASIS (account_gate.juice_estimate): the model weekly call is
# priced on one FULL Friday-to-Friday week — 7 calendar days — so every name is
# compared on the same week whatever weekday the scan runs. (The old 5/365 was a
# 5-calendar-day option: ~15% under a real weekly.) A first call is PROPOSED at
# the earliest expiration with at least FULL_WEEK_MIN_SESSIONS trading sessions
# left (market_calendar.earliest_full_week_expiration): a partial week is never
# the first call.
JUICE_WEEK_CALENDAR_DAYS = 7    # PROPOSED_DEFAULT — full-week basis for the juice %
FULL_WEEK_MIN_SESSIONS = 5      # PROPOSED_DEFAULT — sessions that make a week "full"

# HARD_CFM_RULE — coverage floor: a LEAP below 0.50 delta no longer behaves like
# stock, so the short call is effectively uncovered risk.
LEAP_DELTA_FLOOR = 0.50

# PROPOSED_DEFAULT — a short's remaining extrinsic rising this many percent ABOVE
# its entry extrinsic is the "underwater on the leg because vol spiked" event. The
# payout-side capture meter clamps/floors that case to 0% (correct for income
# accounting — an IV spike must never book as negative income), which hides it
# from the defend view; this LOW-severity alert surfaces it. Risk-path only — it
# changes no threshold, trigger, or strike rule. [CAPTURE_CLAMP_SCOPE]
EXTRINSIC_ABOVE_ENTRY_ALERT_PCT = 25.0

# Assignment risk is fundamentally an EXTRINSIC problem, not a dividend problem: a
# deep-ITM short is assignable whenever its extrinsic collapses to ~0 (the
# counterparty forfeits no time value by exercising), no ex-date required — a
# dividend just makes early exercise rational on a specific date. So the trigger
# is "an ITM short's extrinsic below this floor", with the coming dividend as an
# ESCALATION of it (extrinsic below the dividend before ex-div; see the ASSIGNMENT
# section of the assignment/dividend rule). PROPOSED_DEFAULT floor — a few cents
# of remaining time value per share.
ASSIGNMENT_EXTRINSIC_FLOOR = 0.10

# TRAVIS_EXTENSION / PROPOSED_DEFAULT — this structure sells the short BELOW
# spot (deep ITM by design), so the risk direction is the stock falling DOWN
# toward the strike. Still at/above the strike but within this % of spot
# (position_manager.strike_gap's distance_pct) -> the ITM cushion is thinning
# before the strike is actually breached. A strictly-earlier warning than
# DEFEND_POSITION (which needs the close to be below the strike): the two never
# double-fire on the same short (see position_manager.enrich_short's
# approaching_atm, which hands off at the strike).
SHORT_ATM_APPROACH_PCT = 3.0

# PROPOSED_DEFAULT — Schwab refresh tokens die at 7 days (no programmatic
# renewal); alert at day 5 so re-auth happens before data goes dark.
TOKEN_WARN_AGE_DAYS = 5

# PROPOSED_DEFAULT — cached daily OHLCV older than this on a market day means a
# silent fetch failure (the cache normally refreshes every ~12h trading day).
DATA_STALE_HOURS = 30.0

# PROPOSED_DEFAULT — shorts expiring within this many days and not yet rolled.
EXPIRY_WARN_DTE = 1

# PROPOSED_DEFAULT — evaluator schedule, ET, market days only. Fixed anchor
# slots: pre-market, ~30 min after open, mid-day, ~30 min before close, and a
# post-close sweep. The full ALERT_SCHEDULE_ET below merges these with the
# post-open gap-cadence slots.
ALERT_SCHEDULE_ANCHORS_ET = ["08:30", "10:00", "12:30", "15:30", "16:15"]

# PROPOSED_DEFAULT — post-close sweep (the 16:15 anchor above). The kill switch's
# "confirmed close" condition and an end-of-day circuit-breaker breach can only
# be evaluated AFTER the 16:00 close, so the 15:30 slot is too early to see them;
# without a post-close slot their earliest fire is the next morning's 08:30 —
# i.e. "exit immediately" degrades to "exit at tomorrow's open". A ~16:15 slot
# pages the same evening instead. The scheduler force-refreshes the hot set at
# this slot first so the official close is in the cache before evaluation.
POST_CLOSE_SLOT_ET = "16:15"

# PROPOSED_DEFAULT — gap-risk cadence. The open (09:30) to the first fixed slot
# (10:00) is a 30-min blind window: a gap straight through a position's circuit
# breaker at 09:31 isn't seen until 10:00, and the post-open window is
# statistically high-volatility. CFM deliberately uses alerts, not resting stop
# orders, so the evaluation cadence IS the only tripwire — tighten it over the
# first OPEN_GAP_WINDOW_MIN minutes after the open, every OPEN_GAP_CADENCE_MIN.
MARKET_OPEN_ET = "09:30"
OPEN_GAP_WINDOW_MIN = 30
OPEN_GAP_CADENCE_MIN = 10


def _open_gap_slots() -> list[str]:
    """Extra ET evaluation slots across the post-open gap window — open+cadence,
    open+2·cadence, … up to and including open+window. With the defaults
    (cadence 10, window 30) that's 09:40, 09:50, 10:00 (10:00 is already an
    anchor, so the merge dedups it). Empty when the cadence/window are disabled."""
    from datetime import datetime as _dt, timedelta as _td
    if OPEN_GAP_CADENCE_MIN <= 0 or OPEN_GAP_WINDOW_MIN <= 0:
        return []
    open_t = _dt.strptime(MARKET_OPEN_ET, "%H:%M")
    out, step = [], OPEN_GAP_CADENCE_MIN
    while step <= OPEN_GAP_WINDOW_MIN:
        out.append((open_t + _td(minutes=step)).strftime("%H:%M"))
        step += OPEN_GAP_CADENCE_MIN
    return out


# The evaluator slots the scheduler actually runs: the fixed anchors plus the
# post-open gap-cadence slots, sorted and deduped. The first slot (08:30) stays
# the pre-market anchor everything else keys off (e.g. morning reconciliation).
ALERT_SCHEDULE_ET = sorted(set(ALERT_SCHEDULE_ANCHORS_ET) | set(_open_gap_slots()))
ALERT_LOG_MAX = 500            # PROPOSED_DEFAULT — alert history cap in state.json

# PROPOSED_DEFAULT — nightly maintenance slot (ET, every calendar day): refresh
# the earnings/dividend caches for held names and sync position snapshots.
MAINTENANCE_ET = "17:30"

# PROPOSED_DEFAULT — operator progress digests. Both fall on days ALERT_SCHEDULE_ET
# never runs on its own (Saturday; the 1st can land on a weekend too), so each gets
# its own gate in alert_scheduler.py rather than riding the Mon-Fri slot schedule.
WEEKLY_SUMMARY_ET = "08:30"    # Saturday morning: the trading week just finished
MONTHLY_SUMMARY_ET = "08:30"   # the 1st: the calendar month that just closed

# ---- Market-settle execution gate (time-of-day order discipline) -----------
# The first ~30 min after the open and the last ~15 before the close are
# structurally hostile to this strategy's order types (widest spreads, unreliable
# IV marks, gap-distorted daily-bar signals, closing-auction imbalances). ALERTS
# still fire immediately; only ORDER EXECUTION is gated/deferred by action type,
# with one narrow gap-emergency exception for DEFENSE/EXIT_KILL. The gate is a pure
# function (backend/execution_gate.py) wired into the shared executor.execute path.
# Provenance tags below are load-bearing (see the atomic-roll section for the key).
MARKET_SETTLE_MINUTES = 30          # PROPOSED_DEFAULT — post-open blackout for entries/rolls; DEFENSE/EXIT only via gap-emergency
ENTRY_EARLIEST_MINUTES = 60         # PROPOSED_DEFAULT — entries additionally blocked until open+this (entries are never urgent)
CLOSE_BLACKOUT_MINUTES = 15         # PROPOSED_DEFAULT — pre-close blackout (keys off the ACTUAL close, early-close included)
GAP_EMERGENCY_ATR_MULT = 2.0        # PROPOSED_DEFAULT — overnight gap vs position >= this * ATR unlocks the pre-settle emergency path
OPENING_RANGE_MINUTES = 15          # PROPOSED_DEFAULT — opening-range window for the gap-continuation (break-of-range-low) confirmation
EMERGENCY_MIN_PRINT_MINUTES = 5     # PROPOSED_DEFAULT — underlying must print two-sided quotes >= this before an emergency execution
SPREAD_QUALITY_MULT = 2.0           # PROPOSED_DEFAULT — current spread > this * trailing average -> WIDE_SPREAD acknowledge (post-settle)
SPREAD_BASELINE_MIN_SAMPLES = 5     # PROPOSED_DEFAULT — trailing spread samples required before a baseline exists ("no baseline" until then)
NO_MARKET_ORDERS_AT_OPEN = True     # HARD_CFM_RULE — inside the settle window market orders are refused for EVERY action, emergency included
EMERGENCY_NEVER_FOR_ENTRY = True    # HARD_CFM_RULE — the gap-emergency path never applies to ENTRY or routine rolls
CANCEL_NEVER_GATED = True           # HARD_CFM_RULE — canceling a resting order is allowed any time the broker accepts cancels
# PROPOSED_DEFAULT — the operator's local timezone, shown alongside ET in window-aware
# push copy ("executable 10:00 ET (9:00 CT)"). Override with CFM_OPERATOR_TZ.
OPERATOR_TZ = (os.environ.get("CFM_OPERATOR_TZ") or "America/Chicago").strip() or "America/Chicago"

# ---- Paper-fill slippage (mid-fill assumption) -----------------------------
# Paper fills are booked at the quoted MIDPOINT, but deep-ITM options rarely fill
# at mid — so every paper cycle's juice is optimistic by ~half the spread, twice a
# week, compounding through the payback meter and the calibration harness's
# threshold tuning. Until enough live fills exist to measure it, paper results
# carry a mid-fill caveat and a default per-leg haircut; once realized slippage is
# measured (broker fill vs the reference mid captured at order time), that
# supersedes the assumption. See backend/slippage.py.
# PROPOSED_DEFAULT — assumed adverse slippage per leg as a fraction of the option
# mid, applied until live data replaces it (~half a 10%-of-mid deep-ITM spread).
ASSUMED_SLIPPAGE_PCT = 0.05
# PROPOSED_DEFAULT — live fills needed before measured slippage supersedes the
# assumed haircut (a handful, so one bad fill doesn't set the calibration).
SLIPPAGE_MIN_FILLS = 5

# ---- Atomic spread roll (short-call roll as ONE Schwab NET order) -----------
# The weekly short-call roll goes to Schwab as a single two-leg complex order
# (buy-to-close old short + sell-to-open new short) at one NET_CREDIT/NET_DEBIT
# limit, so the pair fills as a unit or not at all — no legging risk, one net
# crossing instead of two. See backend/executor.py (_roll_short) and
# backend/schwab_api.py (build_roll_order). Provenance tags are load-bearing:
# HARD_CFM_RULE constants encode strategy invariants; PROPOSED_DEFAULT ones are
# tunable; LIVE_VERIFY ones must be confirmed against a real Schwab account
# before production reliance.

# PROPOSED_DEFAULT — feature flag. When True the live roll transmits ONE atomic
# NET order; when False it falls back to the legacy legged path (two independent
# single-leg orders, which carry legging risk). Kept selectable during live
# verification of the complex-order path.
ATOMIC_ROLLS_ENABLED = True

# HARD_CFM_RULE — matches the single-leg invariant: an unfilled order is canceled
# and leaves no execution trace. The roll order is always a DAY order.
ROLL_ORDER_DURATION = "DAY"

# HARD_CFM_RULE — the net limit defaults to the reference net mid captured at
# ticket time (mid(new short) − mid(old short)); consistent with fill_verify's
# reference-mid design. The operator may adjust before submit.
ROLL_NET_PRICE_SOURCE = "reference_net_mid"

# PROPOSED_DEFAULT / LIVE_VERIFY — complexOrderStrategyType for a same-underlying,
# different-strike/expiry call pair. CUSTOM is the safe superset Schwab accepts
# for any strike/expiry combination and is what the atomic open/exit already use;
# Schwab also documents DIAGONAL (different expiry) / VERTICAL (same expiry).
# MUST be confirmed against a live Schwab account (spread-approval logic may
# prefer a specific enum) before production reliance — do NOT assume CUSTOM is
# universally accepted for approval purposes.
ROLL_COMPLEX_STRATEGY_TYPE = "CUSTOM"

# HARD_CFM_RULE — if Schwab ever reports a leg-imbalanced fill (one leg filled,
# the other not), freeze the position and alert; reconciliation NEVER
# auto-corrects. "freeze" is the only supported value.
ROLL_LEG_IMBALANCE_ACTION = "freeze"

# PROPOSED_DEFAULT — a paper roll simulates ONE net crossing (net mid ± a single
# haircut), not two per-leg crossings. Reported by slippage.py; the immutable
# ledger books at the net mid (paper fills are never haircut on the ledger).
PAPER_ROLL_HAIRCUT_CROSSINGS = 1

# ---- Entry (atomic open) order type ----------------------------------------
# The live entry is ONE two-leg NET_DEBIT diagonal (buy-to-open the deep-ITM LEAP
# + sell-to-open the weekly short) so it fills as a unit or not at all — the same
# atomic pattern as the roll. These mirror the roll's provenance-tagged knobs so
# the entry and roll can't silently disagree on strategy type / duration.

# HARD_CFM_RULE — an unfilled entry is canceled and leaves no execution trace,
# exactly like every other CFM order. The entry ticket is always a DAY order.
ENTRY_ORDER_DURATION = "DAY"

# PROPOSED_DEFAULT / LIVE_VERIFY — complexOrderStrategyType for the entry diagonal
# (deep-ITM LEAP long + near-dated short: different strike AND different expiry).
# CUSTOM is the safe superset Schwab accepts for any strike/expiry combination and
# is what the atomic open/exit have used to date; DIAGONAL is the documented enum
# for a different-expiry pair. MUST be confirmed against a live Schwab account
# (spread-approval logic may prefer a specific enum) before production reliance.
ENTRY_COMPLEX_STRATEGY_TYPE = "CUSTOM"

# ---- Covered (stock + call) one-ticket orders ------------------------------
# HARD_CFM_RULE — the shares are never uncovered between two fills. A buy-write
# (BUY shares + SELL_TO_OPEN the call) and an unwind (BUY_TO_CLOSE the call +
# SELL the shares) each go to the broker as ONE net order, so both legs fill
# together or neither does — the entry/exit sibling of the atomic roll.
#
# PROPOSED_DEFAULT / LIVE_VERIFY — complexOrderStrategyType for a stock + one
# call leg at 100 shares per contract. COVERED is Schwab's documented enum for a
# buy-write/unwind; anything else (several call legs) goes as CUSTOM. The equity
# fields are LIVE_VERIFY exactly like build_equity_order, so these tickets ride
# the same mandatory per-order previewOrder and EQUITY_ORDER_PLACEMENT_ENABLED
# flag: a payload Schwab will not accept is refused, never placed.
COVERED_COMPLEX_STRATEGY_TYPE = "COVERED"
COVERED_ORDER_DURATION = "DAY"

# ---- Order lifecycle: cancel-and-retry state machine -----------------------
# Provenance tags are load-bearing (see the roll block above): HARD_CFM_RULE
# encodes an invariant, PROPOSED_DEFAULT is tunable, LIVE_VERIFY must be confirmed
# against a real Schwab account. The lifecycle itself is order_lifecycle.py (pure
# state machine) + executor.py (broker I/O). None of these auto-submit an order.

# PROPOSED_DEFAULT — how long an unfilled live order may sit WORKING before the
# operator/monitor initiates a broker cancel. A DAY limit that hasn't filled this
# long has almost certainly missed the mid; chasing is a deliberate, gated choice
# (see REPRICE_ON_RETRY), never automatic.
ORDER_FILL_TIMEOUT_SEC = 45

# PROPOSED_DEFAULT — Schwab's DELETE only ACKNOWLEDGES a cancel; the order cancels
# asynchronously (WORKING -> PENDING_CANCEL -> CANCELED) and can still fill. After
# the DELETE we re-poll the order this many times, waiting this long between polls,
# to CONFIRM it reached a terminal state before claiming it canceled. Bounded so a
# stuck PENDING_CANCEL surfaces as such rather than hanging. Set the interval to 0
# in tests for an effectively mocked clock.
CANCEL_POLL_INTERVAL_SEC = 0.4
CANCEL_POLL_MAX_ATTEMPTS = 6
# How long, after the DELETE is accepted, to wait for Schwab (asynchronous) to move
# the order to a terminal state before reporting pending_cancel. Was interval x
# attempts = 2.4s, which routinely expired before Schwab finished. A pending_cancel
# is safe (record kept, lock blocks resubmit, sweep settles it) — just slow.
CANCEL_CONFIRM_TIMEOUT_SEC = 10.0

# PROPOSED_DEFAULT — how many times a NEW order may be submitted for the SAME
# position intent within one app session (a place, cancel, and re-place counts as
# two attempts). After this many, the app alerts and STOPS auto-offering a retry —
# repeated no-fills mean the price or the thesis is wrong, not that we should keep
# crossing the spread. Enforced in order_lifecycle.check_resubmit.
MAX_RESUBMIT_ATTEMPTS = 3

# How long a WORKING order is given to fill before the app cancels it, so the
# operator can reprice and try again rather than leaving a stale limit resting at
# the broker. PROPOSED_DEFAULT, env-overridable.
#
# This was hard-coded at 3 SECONDS in the frontend. A limit priced at the mid
# frequently does not fill that fast — on anything but a tight, liquid book it
# essentially never does — so nearly every order would be cancelled before it had
# a chance, and the operator would conclude live trading does not work.
#
# 15s is a compromise, not a fact: long enough for a mid-priced limit on a normal
# book, short enough that the operator is not staring at a spinner. Raise it for
# illiquid names, lower it to get back to the old behaviour.
ORDER_FILL_WAIT_SECONDS = float(os.environ.get("ORDER_FILL_WAIT_SECONDS") or 15.0)

# Server-side backstop for the fill-wait-then-cancel behaviour above. The
# frontend's own cancel-if-unfilled logic (orderFlow.js) only runs while the
# browser tab that placed the order is open and its poll loop keeps ticking —
# a locked phone, a closed tab, or a dropped connection during that window
# leaves a WORKING order at the broker with nothing left to cancel it, and the
# operator only discovers it later at the broker itself. The scheduler sweep
# (alert_scheduler._maybe_cancel_stale_orders) cancels any pending order still
# WORKING past this age, independent of any browser tab. Deliberately well
# above ORDER_FILL_WAIT_SECONDS so it never races the client's own cancel —
# it exists purely to catch the case where that never ran. All orders are DAY
# orders (schwab_api ROLL_ORDER_DURATION / build_*_order), so this is strictly
# earlier than the exchange's own end-of-day expiration, never a substitute
# for a duration policy.
PENDING_ORDER_STALE_SECONDS = float(os.environ.get("PENDING_ORDER_STALE_SECONDS") or 120.0)

# How close to the broker's fill timestamp a fresh underlying quote must be taken
# to count as "the spot at the fill". The extrinsic split of a filled short is
# premium − max(spot − strike, 0), so the spot has to belong to the instant the
# contract traded. A fill the poll observes within this window is re-quoted NOW;
# an older fill (a re-poll of an order left behind, a startup sweep) keeps the
# placement-time capture instead of a quote from a different moment entirely.
FILL_SPOT_MAX_AGE_SECONDS = float(os.environ.get("FILL_SPOT_MAX_AGE_SECONDS") or 120.0)

# PROPOSED_DEFAULT — how a resubmitted order adjusts its limit toward the ask.
# "none" (the default) re-sends at the SAME mid-seeded limit: honest, never chases
# price, but may miss again if the market moved. Any price-chasing variant must be
# an explicit, logged, config-gated behavior — silently walking the limit toward
# the ask is how a "just get it filled" retry loop quietly pays up. "none" is the
# only value wired today; a future "one_tick"/"toward_ask_frac" stays opt-in.
REPRICE_ON_RETRY = "none"

# HARD_CFM_RULE — the named invariant behind the resubmission gate: a new order for
# a position intent may ONLY be sent once the prior order is confirmed TERMINAL at
# the broker AND its fill is reconciled. This flag exists so the rule is a checked,
# greppable constant, not a convention. Turning it off is a strategy change and is
# not a supported configuration; it is asserted, not consulted-and-skipped.
NO_RESUBMIT_BEFORE_TERMINAL = True

# ---- Incident hotfix: roll-order path (D1-D4) ------------------------------
# Shared constants for the roll-order incident hotfix. Named exactly as the
# forthcoming order-lifecycle-reconciliation system expects, so it adopts them
# unchanged. Provenance tags carry the same weight as the rest of this file.

# PROPOSED_DEFAULT — a leg quote older than this at submit time is refused: an
# order price derived from a stale quote is never transmitted. Both legs of a
# roll must carry a two-sided, nonzero quote no older than this.
QUOTE_MAX_AGE_FOR_ORDER_SECONDS = 60

# PROPOSED_DEFAULT — an order whose broker outcome is UNKNOWN (no response /
# timeout / accepted-but-no-id) is re-queried on this backoff, this many times,
# by a MANUAL "check status" action. This hotfix never auto-retries a SUBMISSION;
# these bound only the read-back that resolves an UNKNOWN into the truth.
UNKNOWN_STATUS_RETRY_SECONDS = 10
# An UNKNOWN order (send got no confirmed response) whose id can't be found is
# resolved as NOT_PLACED once a SUCCESSFUL recent-orders lookup, this long after it
# was sent, still lists no matching order — Schwab lists an accepted order almost
# immediately, so a quiet list is a real answer. A late-appearing order is still
# visible (and cancellable) in the broker-sourced Orders tracker.
NOT_PLACED_AFTER_SECONDS = float(os.environ.get("NOT_PLACED_AFTER_SECONDS") or 90.0)
# A still-unresolved UNKNOWN submission older than this is beyond the 24h lookup window.
UNKNOWN_RESOLVE_MAX_AGE_SECONDS = 24 * 3600
UNKNOWN_STATUS_MAX_ATTEMPTS = 6

# HARD_CFM_RULE — on ANY submission response the Schwab orderId is extracted and
# persisted to the durable order-submission record FIRST, before any further
# parsing, so a fault after acknowledgment can never lose an order that is live
# at the broker. Asserted in the ack handler, not merely consulted.
ORDERID_PERSIST_FIRST = True

# HARD_CFM_RULE — a failure/rejection is displayed ONLY when Schwab explicitly
# returned one (its reason string is persisted verbatim). No response, a timeout,
# or an unparseable response is UNKNOWN ("confirming with broker…"), NEVER failed.
NO_FAILURE_WITHOUT_VERIFICATION = True

# PROPOSED_DEFAULT / LIVE_VERIFY — U.S. listed option price increments. Schwab
# accepts $0.01 increments for series trading below $3.00 and $0.05 at/above it
# (the standard non-penny minimum). Penny-pilot names quote in $0.01 throughout;
# this table intentionally uses the CONSERVATIVE $0.05-above-$3 rule so a limit is
# never finer than the venue accepts. Confirm the exact per-symbol increment and
# the NET (complex-order) increment against a live account before widening.
OPTION_TICK_BREAKPOINT = 3.00   # PROPOSED_DEFAULT — price level where the tick changes
OPTION_TICK_BELOW = 0.01        # PROPOSED_DEFAULT — increment for prices < breakpoint
OPTION_TICK_ABOVE = 0.05        # PROPOSED_DEFAULT / LIVE_VERIFY — increment at/above breakpoint

# ---- Durability / backups --------------------------------------------------
# state.json is the single source of truth on a single Fly volume, so the
# nightly job keeps rotating local copies AND ships one copy off the machine.

# PROPOSED_DEFAULT — how many rotating nightly backups to retain under
# DATA_DIR/backups; older ones are pruned. Pre-migration snapshots are exempt
# from this rotation (kept forever — rare and small).
BACKUP_RETENTION = 30

# PROPOSED_DEFAULT — max state-file size (bytes) to attach to the nightly backup
# email. Above this the job emails a warning instead of the attachment and
# relies on the S3 off-machine path. ~5 MB.
BACKUP_EMAIL_MAX_BYTES = 5 * 1024 * 1024

# PROPOSED_DEFAULT — optional S3-compatible off-machine upload (Tigris/S3/B2),
# OFF by default. When on, boto3 is imported lazily and the target comes from
# env: BACKUP_S3_BUCKET (falls back to BUCKET_NAME, which `fly storage create`
# sets), BACKUP_S3_ENDPOINT (falls back to boto3's AWS_ENDPOINT_URL_S3, also
# set by Tigris), BACKUP_S3_KEY_PREFIX, plus AWS_* credentials. On Fly the
# whole setup is: `fly storage create` + `fly secrets set CFM_BACKUP_S3=1`.
BACKUP_S3_ENABLED = os.environ.get("CFM_BACKUP_S3", "").strip() in ("1", "true", "yes")


# ---- LEAP capital preservation (long-leg lifecycle) ------------------------
# In a PMCC the LEAP *is* the deployed capital. The short side has a full
# management engine; these thresholds give the long leg the same discipline —
# when to roll it, whether juice is still covering its decay, and an early
# warning that its delta is bleeding before the 0.50 floor fires.

# PROPOSED_DEFAULT — roll the LEAP when it drops below this DTE. Theta on the
# long leg steepens meaningfully under ~90 DTE (a LEAP stops behaving like a
# calm stock proxy and starts decaying like a shorter-dated option), so roll
# before that. Supersedes the older, unused LEAP_ROLL_DTE constant above.
LEAP_ROLL_DTE_FLOOR = 90

# PROPOSED_DEFAULT — roll the LEAP when its remaining extrinsic is worth less
# than this many weeks of the position's own trailing juice: at that point the
# leg's decay is about to outrun what the shorts collect against it.
LEAP_MIN_EXTRINSIC_WEEKS = 4

# PROPOSED_DEFAULT — trailing window (completed weeks) for a position's average
# weekly juice, the denominator of leap_extrinsic_weeks_remaining and the
# juice-vs-burn maintenance number.
JUICE_TRAILING_WEEKS = 4

# PROPOSED_DEFAULT — consecutive completed weeks of net-negative maintenance
# (juice < LEAP decay) before the capital_burn alert fires. One bad week is
# noise; a sustained run means the flywheel is running backwards.
MAINTENANCE_NEGATIVE_WEEKS = 2

# PROPOSED_DEFAULT — days of per-position daily LEAP delta retained (the nightly
# maintenance job appends one point/day) to power the delta-velocity warning.
DELTA_HISTORY_DAYS = 30

# PROPOSED_DEFAULT — days of daily account-value points retained per account (the
# nightly maintenance job appends one point/day) for the History tab's value-over-
# time chart. Long horizon on purpose — unlike DELTA_HISTORY_DAYS this feeds a
# progress chart, not a short-window early-warning signal.
ACCOUNT_VALUE_HISTORY_DAYS = 1095

# PROPOSED_DEFAULT — delta-velocity early warning: fire when the LEAP delta has
# fallen by more than this much over DELTA_VELOCITY_WINDOW sessions, while still
# ABOVE the 0.50 floor (below the floor, DELTA_UNCOVERED owns it). The existing
# floor alert fires late — most convexity damage is done by 0.50; this is the
# rate-based earlier tier.
DELTA_VELOCITY_DROP = 0.08
DELTA_VELOCITY_WINDOW = 5


# ---- Weekly theta burn & net juice -----------------------------------------
# The LEAP is held ~8 weeks and exited/rolled around 130-140 DTE — the FLATTEST
# part of the theta curve. Only the extrinsic consumed during that hold window is
# a true cost (the rest is recovered when the LEAP is sold, minus slippage). So
# the burn a position must clear is the extrinsic DIFFERENCE between two model
# prices — at the current DTE and at the planned exit DTE — NOT the whole entry
# extrinsic and NOT a straight-line proration of it. Provenance per constant:
#   HARD_CFM_RULE    — a stated strategy rule; changing it changes the strategy.
#   PROPOSED_DEFAULT — a placeholder pending calibration once realized-burn data
#                      accumulates; tune later.

# HARD_CFM_RULE — burn is the difference of two Black-Scholes model prices
# (extrinsic at current DTE minus extrinsic at planned-exit DTE, same spot & IV),
# never total_extrinsic x (held_days / total_days). Straight-line proration
# averages in the steep never-held tail and overstates front-end burn ~3x.
BURN_IS_MODEL_DIFF = True

# HARD_CFM_RULE — gross juice is never the ranking or portfolio-rollup metric.
# The headline per-position figure and the entry-queue ranking key are
# net juice/week = juice collected/week - burn/week (with slippage).
NET_JUICE_IS_HEADLINE = True

# PROPOSED_DEFAULT — mid of the observed 130-140 DTE exit band. The default
# per-position planned_exit_dte; all burn math keys off this, not off LEAP
# expiration. Seeded onto existing positions by the v14 migration.
PLANNED_EXIT_DTE = 135

# PROPOSED_DEFAULT — mid of the 185-195 DTE entry band. The hypothetical LEAP
# entry DTE used when ranking entry candidates on net juice (no live position yet).
LEAP_ENTRY_DTE_DEFAULT = 190

# PROPOSED_DEFAULT — LEAP round-trip exit slippage as a % of the LEAP price, used
# when no fresh option chain is cached to read a live bid-ask spread from. Half
# the spread x 2 (round trip) is preferred when a chain is available.
LEAP_SLIPPAGE_PCT_FALLBACK = 0.5

# PROPOSED_DEFAULT — coverage ratio = juice/week / burn/week (with slippage).
# healthy >= COVERAGE_HEALTHY; marginal in [COVERAGE_MARGINAL, COVERAGE_HEALTHY);
# flagged below COVERAGE_MARGINAL.
COVERAGE_HEALTHY = 3.0
COVERAGE_MARGINAL = 2.0

# PROPOSED_DEFAULT — when burn is floored near zero (deep-ITM drift after a
# run-up), a near-zero denominator would make coverage explode; cap the DISPLAYED
# ratio here and surface the low_extrinsic_flag instead of an absurd number.
COVERAGE_DISPLAY_CAP = 10.0

# PROPOSED_DEFAULT — model extrinsic per share below which burn is floored at
# zero and low_extrinsic_flag is set (a deep-ITM LEAP with ~no time value left).
# Mirrors ASSIGNMENT_EXTRINSIC_FLOOR — a few cents of time value per share.
BURN_LOW_EXTRINSIC_FLOOR = 0.10

# PROPOSED_DEFAULT — trailing realized-vs-projected burn divergence (%) beyond
# which a warning badge surfaces. This doubles as a live verification harness for
# the BS engine + put-IV substitution; persistent divergence is a soft warning,
# never a hard failure.
BURN_DIVERGENCE_WARN_PCT = 25

# PROPOSED_DEFAULT — when a position is held past its planned exit without a LEAP
# roll, extend the projection window in increments of this many weeks and
# recompute (burn/week rises as the window slides down the curve — the point).
EXTENSION_STEP_WEEKS = 1

# PROPOSED_DEFAULT — when a short call that was sold ITM later closes OTM, the
# intrinsic premium it was sold for has melted away and the covering LEAP has
# given back the matching intrinsic (a real capital drawdown). With this on, that
# melted intrinsic becomes a debt the monthly net juice pays back BEFORE any
# leftover is takeable — the leftover only resumes once the intrinsic is repaid.
# The debt carries forward across months until fully repaid. Off => the payout is
# the plain juice − LEAP extrinsic burn leftover, as before.
PAYOUT_INTRINSIC_REPAYMENT = True


# ---- Whipsaw circuit breaker (cumulative defend guard) ---------------------
# The defend engine's individual roll-downs are each correct, but the WHIPSAW —
# roll-down after roll-down in a slow grind, each locking a lower strike — is the
# strategy's real killer, and no single check owns it: the RS kill switch and the
# price circuit breaker can both stay untripped while defend bleeds the position
# weekly. This is the cumulative guard, computed from the roll ledger the app
# already derives: too many defensive rolls in a short window, OR cumulative roll
# drag past a fraction of the position's capital -> recommend EXIT, not another
# defend. HARD_CFM_RULE concept (whipsaw is the killer); the specific counts /
# percent are PROPOSED_DEFAULT pending the roll-ledger data that validates them.
WHIPSAW_DEFEND_ROLLS = 3       # defensive (reason="defend") rolls...
WHIPSAW_WINDOW_WEEKS = 4       # ...within this trailing window, OR
WHIPSAW_DRAG_PCT = 0.05        # cumulative roll drag > this fraction of position capital


def alerts_dry_run_default() -> bool:
    """Dry-run (log instead of send) via env; per-store override lives in the
    alert settings persisted to state."""
    return os.environ.get("CFM_ALERTS_DRY_RUN", "").strip() in ("1", "true", "yes")


# ---- Level 5 entry gate: Account & Juice ------------------------------------
# The 4-level gate checks the market/sector/stock/chart; Level 5 checks the
# ACCOUNT (cash, concentration) and the TRADE's income math before entry.

# HARD_CFM_RULE — CFM runs at most 2 concurrent positions at this capital tier;
# a third position leaves no reserve to defend either of the first two.
MAX_CFM_POSITIONS = 2

# PROPOSED_DEFAULT — max capital deployed into LEAPs (CFM sizing: $35-40K band).
MAX_DEPLOYED_CAPITAL = 38000

# PROPOSED_DEFAULT — the entry filters funnel into the hottest sector, so cap
# same-sector positions to keep one correlated tail from hitting the whole book.
MAX_POSITIONS_PER_SECTOR = 1

# PROPOSED_DEFAULT — post-trade free cash must cover a defensive reserve of
# 2xATR (in dollars) per share-equivalent for every open position:
#   reserve = sum over positions of RESERVE_ATR_MULT * ATR * contracts * 100
# (equivalently stock_price x contracts x 100 x 2 x ATR%, ATR as a fraction of
# price) — enough to buy back / roll every short through a 2-ATR adverse move.
RESERVE_ATR_MULT = 2.0

# HARD_CFM_RULE — the CFM cycle targets a 15-25% return on deployed capital
# over a 4-8 week cycle; the implied weekly juice floor is
# CYCLE_RETURN_MIN / CYCLE_WEEKS_MAX (~1.9%/week of LEAP cost basis).
CYCLE_RETURN_MIN = 0.15
CYCLE_RETURN_MAX = 0.25
CYCLE_WEEKS_MIN = 4
CYCLE_WEEKS_MAX = 8

# PROPOSED_DEFAULT — implied weekly yield more than this multiple of the
# ticker's own history-implied extrinsic = the market is pricing risk, not
# income ("juice too rich"). Warn, don't block.
JUICE_RICH_FACTOR = 1.75

# ---- Entry-context snapshots + coded exit reasons --------------------------
# Every closed cycle needs (a) the entry-time feature values that produced the
# GO verdict and (b) a machine-readable exit reason, or the calibration harness
# can never validate a threshold against it. Both are frozen onto the immutable
# executions at trade time (entry_context on the buy_leap, exit_reason on the
# close_leap) — they cannot be reconstructed after the fact. See
# backend/entry_context.py and backend/exit_reasons.py.

# HARD_CFM_RULE — the snapshot schema is versioned from day one, INDEPENDENT of
# the state.json schema_version, so the snapshot shape can evolve on its own
# cadence and old snapshots stay readable by their own version tag.
# v2: the regime section carries the full Genius four-light decision trace
# (lights, raw vote, dwell state, secondary breadth/VIX indicators, published
# regime) in ADDITION to the legacy status/breadth/vix fields. Older v1 snapshots
# stay valid — the new fields are purely additive.
# v3: the stock section records rs3m_vs_sector_method ("direct" — the RS3M-vs-
# sector figure that gated the entry is now the true rs3m(stock, sector_etf)
# ratio, not the vs-SPY difference approximation). Additive; v1/v2 stay valid.
# v4: the stock section DROPS rs3m_vs_sector, rs1m_vs_sector,
# rs3m_vs_sector_method and rs3m_vs_sector_benchmark — RS3M-vs-Sector was
# removed system-wide (docs/decision-2026-08-21-remove-sector-rs.md). This is
# the first SUBTRACTIVE bump: v1/v2/v3 snapshots still carry those fields and
# stay readable by their own version tag, and entry_context.summary is a pure
# .get() read, so nothing needs migrating and nothing is rewritten.
SNAPSHOT_SCHEMA_VERSION = 4

# HARD_CFM_RULE — a trade must NEVER be blocked or delayed because telemetry
# capture failed. Snapshot capture is best-effort and wrapped so any failure
# degrades to null-with-reason; it never raises into the execution path.
SNAPSHOT_NEVER_BLOCKS_EXECUTION = True

# PROPOSED_DEFAULT — if more than this fraction of the snapshot's tracked
# scalar fields come back null (stale/unavailable/provider_error), fire a
# LOW-severity data-quality alert. This is worth-knowing-about, not a trade
# blocker (see SNAPSHOT_NEVER_BLOCKS_EXECUTION).
SNAPSHOT_NULL_FIELD_ALERT_FRACTION = 0.25

# ---- ETF income sleeve ------------------------------------------------------
# ETFs carry lower IV than single growth stocks, so their weekly juice is
# thinner — but steadier, with no earnings-gap risk. They run as a lower-income,
# grow-the-position sleeve: same one book, but a LOWER juice-adequacy bar at
# entry than the growth-stock bar (which is the CFM 15-25%/4-8wk rule, ~1.9%/wk).
# PROPOSED_DEFAULT — a deliberate variant of the stated rule for the lower-vol
# ETF sleeve, not a change to the rule itself.
ETF_WEEKLY_JUICE_TARGET_PCT = 1.0

# Tickers treated as ETFs for the income profile above, in addition to the 11
# sector-ETF headers + SPY (which are always ETFs). Extend this as you add ETFs
# to the universe so they get the ETF juice bar.
#
# The three dividend-peer benchmarks (DIVIDEND_PEER_BENCHMARKS, schema v21) are
# included so a compounder's comparison leg resolves as an ETF rather than as an
# unknown single name — and so one of them HELD as a position gets the ETF income
# sleeve. They are benchmarks, not scan candidates: they are not in
# tickers_by_sector.txt and are not swept, only fetched as comparison frames.
KNOWN_ETFS = {"QQQ", "IWM", "DIA", "SMH", "ARKK", "XBI", "GDX", "XOP", "KRE",
              "XHB"} | set(DIVIDEND_PEER_BENCHMARKS)

# PROPOSED_DEFAULT — circuit-breaker (line-in-the-sand) default suggestion:
# max(MA50, entry - CIRCUIT_BREAKER_ATR_MULT * ATR). Operator-editable at entry;
# storing SOME line is required (HARD_CFM_RULE), only the formula is tunable.
CIRCUIT_BREAKER_ATR_MULT = 2.0

# ---- Position circuit breaker (the exit rule) ------------------------------
# HARD_CFM_RULE — a position is a hard EXIT on WHICHEVER of these trips first.
# backend/circuit_breaker.py is the single source of truth that evaluates them;
# the thresholds here are tunable, that the rule exists is not.
#   1. Drawdown  — the underlying has fallen CIRCUIT_BREAKER_DROP_PCT from the
#      price it was entered at.
#   2. Fast-MA break — CIRCUIT_BREAKER_MA_FAST_CLOSES consecutive daily closes
#      below the CIRCUIT_BREAKER_MA_FAST-day moving average.
#   3. Slow-MA break — a single close below the CIRCUIT_BREAKER_MA_SLOW-day MA.
CIRCUIT_BREAKER_DROP_PCT = 0.15        # 15% drop from the entry price
CIRCUIT_BREAKER_MA_FAST = 50           # fast MA window (days)
CIRCUIT_BREAKER_MA_FAST_CLOSES = 3     # consecutive closes below the fast MA (the "2-3" rule)
# TRAVIS_EXTENSION / PROPOSED_DEFAULT — the first live-price breaker: the highest of the
# drawdown line / 200-day MA / manual line (circuit_breaker.evaluate) trips on the LIVE
# price the moment it is at/through that level, gap included, without waiting for the
# close. The 50-day MA is NOT included — it only trips on CIRCUIT_BREAKER_MA_FAST_CLOSES
# consecutive closes below it. Applies wherever the engine supplies a live quote
# (recommendation passes, so the unattended circuit-breaker auto-exit sees a gap
# immediately). Set CIRCUIT_BREAKER_FIRST_LEVEL_LIVE=0 for close-confirmed verdicts only.
CIRCUIT_BREAKER_FIRST_LEVEL_LIVE = (os.environ.get("CIRCUIT_BREAKER_FIRST_LEVEL_LIVE", "1")
                                    .strip().lower() not in ("0", "false", "no"))
CIRCUIT_BREAKER_MA_SLOW = 200          # slow MA window; a single close below is a breach

# HARD_CFM_RULE (candidate — OFF by default, pending confirmation): block
# pullback share-accumulation on any ticker whose kill switch reads non-green
# (red = exit in progress, yellow = RS3M thinning toward the kill line). The
# accumulation play buys weakness, the kill switch sells it — without this
# guard the two rules can add to a name the strategy is 1-2 days from exiting.
# Flip to True to enforce; the Positions tab surfaces the block either way.
BLOCK_ACCUMULATION_ON_RS_DETERIORATION = False

# ---- Book concentration / correlation --------------------------------------
# MAX_POSITIONS_PER_SECTOR stops two names in the SAME sector, but two mega-caps
# in DIFFERENT sectors (e.g. a name in XLK and one in XLC) can still be ~0.9
# correlated — the 1/sector rule is satisfied while the book is really one bet.
# The portfolio-risk card already computes per-name beta and beta-adjusted delta;
# these bars turn that into a warning (portfolio_risk.concentration).
# PROPOSED_DEFAULT — trailing daily-return correlation above which two open
# underlyings are "too correlated to count as diversified".
CORRELATION_WARN_THRESHOLD = 0.80
CORRELATION_LOOKBACK = 60         # trailing sessions for the correlation estimate
# PROPOSED_DEFAULT — net SPY-beta-adjusted book delta as a multiple of deployed
# capital, above which the book is effectively one directional (index-beta) bet
# even if it's spread across sectors.
BETA_ADJ_LEVERAGE_WARN = 1.5

# ---- Capital ---------------------------------------------------------------
CAPITAL = 35000
RESERVE_REQUIRED = 13000

# Income milestones (monthly net juice) used by the position tracker.
MILESTONE_HALF_NUT = 2150
MILESTONE_QUIT_SAFE = 7500

# HARD_CFM_RULE — the weekly net-juice target band: 1-2% of deployed capital
# per week (the History tab draws this band on the weekly juice chart).
WEEKLY_JUICE_TARGET_PCT_MIN = 1.0
WEEKLY_JUICE_TARGET_PCT_MAX = 2.0

# PROPOSED_DEFAULT — wash-sale window (IRS: 30 days either side of a loss
# sale). Not tax software: the app only FLAGS re-entries inside the window so
# year-end isn't a surprise.
WASH_SALE_WINDOW_DAYS = 30

# ---- Position reconciliation (state.json vs Schwab) ------------------------
# Nothing else verifies that state.json matches what the brokerage account
# actually holds. The reconciler detects divergence (assignment, expiry,
# partial fill, corporate action, or a bug), freezes the affected position, and
# alerts — the operator resolves. It never auto-corrects state.

# PROPOSED_DEFAULT — how many past reconciliation reports to retain in
# state.reconciliation.history (the last full report is kept separately).
RECONCILE_HISTORY_MAX = 30

# PROPOSED_DEFAULT — reconciliation is expected to run at least nightly + each
# pre-market slot; if the last SUCCESSFUL run is older than this while Schwab is
# connected and positions are open, reconcile_stale fires. Silence is itself a
# failure signal (the positions call failing, the scheduler wedged, etc.).
RECONCILE_STALE_HOURS = 36

# ---- Order lifecycle + broker reconciliation (transactions ingestion) ------
# Constants for the order-lifecycle-reconciliation system. Named exactly as its
# spec expects. These extend the incident-hotfix block above (QUOTE_MAX_AGE_*,
# UNKNOWN_STATUS_*, ORDERID_PERSIST_FIRST, NO_FAILURE_WITHOUT_VERIFICATION),
# which this system adopts unchanged.

# PROPOSED_DEFAULT — during market hours the reconciliation job runs on this
# cadence (in addition to the existing pre-market + nightly runs), plus one run
# shortly after the close. This is the *intended* cadence the minutes-based
# stale clock below is measured against; it supersedes the hours-based
# RECONCILE_STALE_HOURS as the market-hours freshness signal (the hours clock is
# retained for the connected-but-quiet overnight case).
RECONCILE_INTERVAL_MINUTES = 15

# PROPOSED_DEFAULT — during market hours, a last-successful reconciliation older
# than this degrades all action-capable panels to a warning state (it does NOT
# freeze — a stale clock means "we haven't looked recently", not "we found a
# divergence"). Only meaningful together with the interval scheduler above; a
# minutes threshold under the old once-daily cadence would read stale always.
RECONCILE_STALE_MINUTES = 45

# HARD_CFM_RULE — the app NEVER generates orders to "fix" a divergence or an
# unbalanced position. Reconciliation surfaces and freezes; a human acts at the
# broker. Adopting an out-of-band broker execution into state is an explicit,
# operator-confirmed action (economics taken verbatim from the broker record),
# never an auto-generated remediation order. Asserted, not consulted-and-skipped.
NO_AUTO_REMEDIATION = True

# HARD_CFM_RULE — broker transaction records are the ONLY source for ingested
# execution economics (fills, prices, fees, timestamps). Nothing is hand-entered
# or synthesized: a matched fill confirms an app order from the broker record;
# an out-of-band trade is adopted with every economic field copied from the
# broker transaction. Ingestion appends executions; ledgers/positions/metrics
# then recompute from state as usual — no derived value is patched directly.
INGESTION_IS_GROUND_TRUTH = True

# PROPOSED_DEFAULT — how many days back the transactions-ingestion job pulls from
# the Schwab transactions endpoint on each run. Wide enough to catch a trade that
# settled/reported late, narrow enough to keep the dedupe set small; dedupe by
# transaction id makes re-pulling an overlapping window always idempotent.
INGESTION_LOOKBACK_DAYS = 7

# PROPOSED_DEFAULT — how many days of the book's fills the daily trade-history
# audit (history_audit.py) checks against Schwab's own transactions. Wider than
# ingestion's window on purpose: the audit exists to catch a fill that went
# wrong days ago and was never noticed (a phantom booking, a missing fill, a
# wrong price), and it only reads.
HISTORY_AUDIT_LOOKBACK_DAYS = 30

# ---- Recommendation trust layer (v2.6, state schema v17) -------------------
# The engine (recommendation_engine.py) commits to specific recommendations
# BEFORE the operator acts; recompute_derived() then measures agreement
# (coverage/precision/timeliness) and order-lifecycle fidelity. Automation
# eligibility ("graduation") is a derived, display-only readout — NO automated
# order submission exists anywhere in this version.

# PROPOSED_DEFAULT — how long an emitted recommendation stays matchable, by
# action type (hours from emission). A stale recommendation must never match a
# later action, so these are deliberately short: EXIT mirrors the kill switch's
# "within 1-2 days" (72h covers a weekend gap); rolls are same/next-day acts.
REC_VALID_HOURS = {
    "ENTER": 24,
    "ROLL_OUT": 72,
    "ROLL_DOWN": 48,
    "DEFEND": 48,
    "EXIT": 72,
    "NO_ACTION": 26,   # an all-clear covers roughly one trading day
}

# PROPOSED_DEFAULT — max adverse slippage vs the reference mid a proposed
# ticket tolerates, stamped on every proposed_ticket and graded by the
# SLIPPAGE_IN_BOUND fidelity check. Anchored to ASSUMED_SLIPPAGE_PCT so the
# fidelity bound and the net-juice haircut assumption can't silently diverge.
REC_MAX_SLIPPAGE_PCT_OF_MID = ASSUMED_SLIPPAGE_PCT

# PROPOSED_DEFAULT — a cancel that has not been confirmed terminal at the
# broker within this many minutes fails CANCEL_CONFIRMED_DEAD (the
# pending_cancel escape path relies on later polls; this is the deadline that
# turns "still waiting" into a graded defect).
FIDELITY_CANCEL_CONFIRM_STALE_MIN = 30

# PROPOSED_DEFAULT — coverage misses / fidelity failures older than this many
# days stop re-paging through the alert engine (they remain on the scoreboard
# forever; only the alert noise is windowed).
TRUST_ALERT_WINDOW_DAYS = 14

# ---- Graduation criteria (ALL PROPOSED_DEFAULT unless marked HARD) ---------
# Per action type, automation-eligible only when EVERY criterion holds over the
# trailing window. Display-only in this iteration: nothing is automated.
GRAD_MIN_LIVE_CYCLES = 10          # PROPOSED_DEFAULT — consecutive live instances
GRAD_MIN_WEEKS = {                 # PROPOSED_DEFAULT — trailing window length
    "ROLL_OUT": 8,
    "ROLL_DOWN": 16,
    "DEFEND": 16,
    "EXIT": 26,
    "ENTER": None,                 # ENTER is never auto-eligible in this iteration
    "NO_ACTION": None,             # not a gradable action
}
GRAD_MAX_OVERRIDE_RATE = 0.10      # PROPOSED_DEFAULT — plus zero unresolved DISAGREE_ACTION
# HARD requirements (not tunable, enforced in trust_derive.graduation):
#   - coverage misses in window == 0
#   - fidelity pass rate == 100% for the ticket type in window
#   - reconciliation green throughout the window; while post-fill
#     reconciliation is NOT_YET_IMPLEMENTED, no action type may graduate.

# ---- Strategy mode (index-accumulation Phase 1, Step 1) ---------------------
# Which rulebook a book runs — strategy_mode.py. SINGLE_STOCK_LEGACY keeps every
# existing code path byte-identical; INDEX_ACCUMULATION never evaluates the
# single-stock exit machinery or the Level 5 limits. Per book (state.metadata);
# this is only the default for a book that has never chosen. The app is centered
# on index accumulation (Travis, 2026-12-01), so a book that never chose runs
# INDEX_ACCUMULATION; Settings → Strategy switches a book back to single-stock
# (stored explicitly, so it sticks).
DEFAULT_STRATEGY_MODE = "INDEX_ACCUMULATION"


# ---- Fund deck (index-accumulation Step 0.5, READ-ONLY) --------------------
# A comparison page only: "title deed" cards for the index funds Travis is choosing
# between. It places nothing, gates nothing and feeds no decision (fund_deck.py).
#
# TRAVIS_EXTENSION — the funds on the deck, grouped into "color sets" of funds that
# track the same index (a core fund and its cheaper clone). Each symbol is its OWN
# symbol for covered-call purposes: SPYM shares never cover a SPY call.
# Default shortlist (2026-11-30); each book can edit its own copy on the deck page.
FUND_DECK_SETS = (
    {"key": "sp500", "name": "S&P 500", "color": "blue",
     "funds": (("SPY", "core"), ("SPYM", "clone"), ("SCHX", "partner"))},
    {"key": "ndx", "name": "Nasdaq-100", "color": "purple",
     "funds": (("QQQ", "core"), ("QQQM", "clone"), ("SCHG", "partner"))},
    {"key": "r2k", "name": "Russell 2000", "color": "green",
     "funds": (("IWM", "core"), ("VTWO", "clone"), ("SCHA", "partner"))},
    {"key": "dividend", "name": "Dividend", "color": "amber",
     "funds": (("SCHD", "dividend"),)},
    {"key": "intl", "name": "International", "color": "cyan",
     "funds": (("EFA", "international"), ("IEMG", "international"))},
)
# Roles a deck fund can carry (a label only — no role changes any number):
# core = the index's liquid-options fund, clone = cheaper fund on the SAME index,
# partner = similar holdings on a DIFFERENT index (a wash-sale-safe loss-swap
# destination), dividend / international / other = diversifiers.
FUND_DECK_ROLES = ("core", "clone", "partner", "dividend", "international", "other")
FUND_DECK_COLORS = ("blue", "purple", "green", "amber", "cyan", "rose", "slate")
FUND_DECK_MAX_FUNDS = 30        # PROPOSED_DEFAULT — keeps the page (and its fetches) bounded

# TRAVIS_EXTENSION (decided 2026-11-29: the RED/YELLOW/GREEN light sets ITM vs OTM)
# with PROPOSED_DEFAULT values — the short-call strike as spot + mult x ATR:
# GREEN writes OTM (above spot), YELLOW slightly ITM, RED deeper ITM. Deliberately a
# separate table from STRIKE_TABLE / STRIKE_ATR_MULT_*, which stay untouched.
INDEX_STRIKE_DEPTH_ATR = {"green": 0.5, "yellow": -0.5, "red": -1.0}
# RED goes in the money for protection even BELOW the (adjusted) cost basis
# (Travis, 2026-12-21: "the likelihood for it to go down is higher"): on a red
# light the strike floor is waived for first calls and rolls alike. The full
# premium (intrinsic + time) is the downside cushion; being called away then
# sells for strike + premium, which can be under cost — the ticket says so.
INDEX_RED_ITM_BELOW_COST = True
# NO NEW ENTRIES ON RED (Travis, 2026-12-21): a fund whose put light (the worse
# of the market's and its own) is red gets no new put; the money feeds the next
# non-red fund in allocation order, and if every fund is red the cash waits.
# Existing puts, assignments and calls on red funds are managed as before.
INDEX_SKIP_RED_ENTRIES = True
# RED TRANCHE (Travis, 2026-12-21; per-book switch, default OFF — Settings → Automation):
# on a RED fund you ALREADY HOLD, still step in — one contract per step, at most one a week,
# at most this many puts opened on the fund in the window (so a falling market can't pile
# in), and only when the put's effective entry (strike − premium) is BELOW the fund's
# adjusted cost, so every step pulls the average down. Suggestion only: it rides the
# ordinary one-tap entry. A fund you don't hold stays blocked by INDEX_SKIP_RED_ENTRIES.
INDEX_RED_TRANCHE_MAX_STEPS = 3
INDEX_RED_TRANCHE_WINDOW_DAYS = 28
INDEX_RED_TRANCHE_SPACING_DAYS = 7
# LET A RED CALL GO (Travis, 2026-12-21): an in-the-money call on a RED fund
# that comes due is NOT rolled when being called away would land within this
# many $/share of the cost basis (strike + every call premium the block earned −
# the adjusted cost): the shares go, and the cash feeds the next non-red fund.
# Below that, red rolls out for a credit until exiting is about break-even.
INDEX_RED_LET_GO_TOLERANCE = 0.10
# YELLOW BREAK-EVEN FLOOR (Travis, 2026-12-21): a yellow call may sit below the
# cost basis when strike + its premium still covers the cost — being called away
# then is break-even or better. Green keeps the plain cost floor; red waives it.
INDEX_YELLOW_BREAKEVEN_FLOOR = True

# PROPOSED_DEFAULT — call cadences compared on the deck, as calendar days to expiry.
FUND_DECK_CADENCE_DAYS = {"weekly": 7, "biweekly": 14, "monthly": 28}

# PROPOSED_DEFAULT (audit §10) — weeks per month on the SAME 7-calendar-day week the
# juice math uses (365/7/12 = 4.345), not 52/12. One place, so a projected monthly
# figure can never be built on a different week than the weekly one it scales.
WEEKS_PER_MONTH = 365.0 / 7.0 / 12.0

# PROPOSED_DEFAULT — the trailing windows the deck's "typical" (median) figures are
# taken over, in daily observations (~4 / 13 / 52 weeks of trading days).
FUND_DECK_WINDOWS = {"4wk": 20, "13wk": 65, "52wk": 252}

# Defaults for the deck's editable settings (fund_deck.SETTINGS). Travis's freedom
# target is $67,000/yr AFTER tax (2026-11-29); the tax rate is a labelled ESTIMATE
# until he sets his own. Contribution per paycheck is unset until he enters it.
FUND_DECK_DEFAULT_FREEDOM_AFTER_TAX = 67000.0   # TRAVIS_EXTENSION
FUND_DECK_DEFAULT_TAX_RATE_PCT = 25.0           # PROPOSED_DEFAULT — an estimate
FUND_DECK_DEFAULT_PAYCHECKS_PER_MONTH = 2       # TRAVIS_EXTENSION — paid the 15th + 30th


# ---- Swap opportunities (Fund Deck, READ-ONLY; Travis 2026-11-30) ----------
# A swap = Travis MANUALLY selling shares of one deck fund to buy a full lot of
# another. The deck only ever SHOWS one; nothing sells without his tap. Shown only
# when every rule in swap_opportunities.py holds (long-term or loss shares, a full
# target lot, better cash flow inside the breakeven, no wash-sale conflict).
SWAP_LONG_TERM_DAYS = 366            # HARD (tax law: held MORE than one year)
SWAP_WASH_SALE_DAYS = 30             # HARD (tax law: 30 days before/after a loss sale)
SWAP_TRADING_COST_PCT = 0.05         # PROPOSED_DEFAULT — est. spread/fees per side, % of value
FUND_DECK_DEFAULT_SWAP_BREAKEVEN_MONTHS = 12   # TRAVIS_EXTENSION (editable on the deck)
FUND_DECK_DEFAULT_LT_TAX_RATE_PCT = 15.0       # PROPOSED_DEFAULT — an estimate


# ---- Consistency guards ----------------------------------------------------
# EOD_MAX_AGE_HOURS is written as a literal up in the tiered-scheduler section
# (DATA_STALE_HOURS isn't assigned yet at that point); assert they stay in sync so
# a future edit to one can't silently diverge from the other.
assert EOD_MAX_AGE_HOURS == DATA_STALE_HOURS, (
    "EOD_MAX_AGE_HOURS must mirror DATA_STALE_HOURS")


# ---- Index put entry v2 (Rules Spec, 2026-12-04) ----------------------------
# A per-book switch picks the put-entry rules: "v1" = the rules before the spec
# (entry week, ITM green ladder, all free cash), "v2" = the spec's put entry. Code
# constants, not UI settings: changing one is a reviewed change (CLAUDE.md).
INDEX_RULES_VERSIONS = ("v1", "v2")
INDEX_RULES_DEFAULT = "v1"
PUT_V2_ENTRY_WEEKDAYS = (3, 4)          # routine entries Thursday, Friday (Mon=0)
PUT_V2_DTE = (5, 9)                     # the following week's expiration
PUT_V2_REENTRY_MIN_DTE = 5              # re-entry (any day): nearest expiration ≥ 5 days
PUT_V2_REENTRY_WINDOW_DAYS = 7          # a put on the fund ended this recently -> re-entry
# Target |delta| bands, shown as a check — the buy price picks yellow/red strikes.
PUT_V2_DELTA = {"green": (0.45, 0.55), "yellow": (0.35, 0.40), "red": (0.20, 0.30)}
PUT_V2_CASH_CAP = {"green": 0.80, "yellow": 0.80, "red": 0.50}   # of free cash, all funds together
PUT_V2_MIN_TIME_VALUE_PCT_WEEK = 0.25   # % of strike per week, time value only
PUT_V2_MIN_PREMIUM_ENFORCED = False     # shown, not blocking, until the chain log is read
PUT_V2_IV_RANK_THRESHOLD = 50.0         # IV rank above this -> one row down (red stays red)
PUT_V2_IV_STEPDOWN_ENABLED = False      # off until each fund has a year of IV history
PUT_V2_IV_MIN_OBS = 200                 # daily IV readings needed before the rank is used

# ---- Operator put roll ("Roll at Schwab", csp_roll.py) ------------------------
# An under-water put's roll, placed only on the operator's confirmed tap: credit
# only (≥ csp_flywheel.MIN_ROLL_CREDIT), same or lower strike, the whole position.
# The Rules Spec's playbook allows ONE roll per put campaign before assignment.
PUT_DEFENSIVE_ROLLS_MAX = 1


# ---- Wheel-ready badge (wheel_ready.py, Fund Deck, display only) ------------
WHEEL_SPREAD_MAX_PCT = 10.0       # bid–ask within 10% of the mid ...
WHEEL_SPREAD_MAX_ABS = 0.10       # ... or a dime or less (cheap options)
WHEEL_SPREAD_HOPELESS_X = 3.0     # wider than 3× that limit = "not for puts"
WHEEL_MIN_OPEN_INTEREST = 500     # summed over the expiration's strikes within ±5% of the price
WHEEL_OI_BAND_PCT = 5.0
WHEEL_BLOCK_MAX_PCT = 30.0        # one contract ≤ 30% of investable cash
WHEEL_IV_RANK_BAND = (30.0, 70.0) # elevated, not panicked
WHEEL_CACHE_SECONDS = 1800        # chains are re-read at most every 30 min for the badge
