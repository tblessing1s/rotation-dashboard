# AUDIT — Index Accumulation + Cashflow Game (Phase 0)

**Scope.** This is the written audit the index-accumulation prompt asks for before
any implementation. **No implementation code was written.** Each claim carries a
`file:line` citation. Paths are relative to `backend/` unless they start with
`frontend/` or sit at the repo root. Where the repo does not answer a question, the
answer says so rather than guessing.

**Baseline.** `python -m pytest backend -q` → **2363 passed, 1 skipped** on
`claude/funny-cori-cw4qvf` (HEAD `bf7dfaa`). Getting there needed `flask` and the
other deps installed with `--ignore-installed blinker` and without `pywebpush`, whose
`http-ece` sub-dependency does not build here. That failure is expected per
CLAUDE.md. Nothing in the tree was modified.

---

## Headline findings (read these first)

These change the shape of Phase 1 relative to the prompt's assumptions.

1. **The GDDY Aug 21 fixture does not exist.** The tests use
   `fixtures/structure/early_advance_low_juice.parquet` as "the repo's canonical
   stand-in for the 'GDDY Aug 21' artifact, which does not exist in this tree"
   (`test_scan_verdict.py:397-398`; the same note is at
   `test_gate_telemetry.py:116-117` and `test_juice_capacity.py:710-711`). The
   "byte-identical" regression for GDDY can only mean that stand-in. → §9.

2. **"Levels 1–5" now exist only as names.** Levels 1–4 were collapsed into one
   flat veto list in `scan_verdict.evaluate` (`scan_verdict.py:75-89`). Only Level 5
   (`account_gate.evaluate`, `account_gate.py:339`) is still a distinct gate.
   Sector strength (L2) is no longer a gate at all:
   `screening.py:624` `sector_strong=True,   # no longer a gate leg`. So "bypass
   Levels 2–4" really means bypassing specific vetoes: `rs3m_vs_spy`,
   `close_below_ma50`, `close_below_ma200` and `line_in_the_sand`. → §1.

3. **Unattended execution already exists, which conflicts with the `[EXISTING]` "no
   auto-execution" premise.**
   - The circuit-breaker **auto-exit** calls `executor.exit_position` with nobody
     watching (`recommendation_runner.py:649`, `:701`).
   - **Roll/defend auto-execute** also exists (`recommendation_runner.py:757`,
     `:823-839`).
   - Both sit behind the autopilot master switch, which **defaults ON when never
     set** (`autopilot.py:24-27`).

   INDEX mode must make the auto-exit structurally unreachable, and Travis must decide
   what happens to roll auto-execute. → Risks R1, R2.

4. **Several limits would stop index accumulation outright, and some are not in the
   prompt's bypass list.**

   | Constant | Value | Defined | Enforced | Tag |
   |---|---|---|---|---|
   | `MAX_CFM_POSITIONS` | 2 | `config.py:1733-1735` | `account_gate.py:429-432` | **HARD_CFM_RULE** |
   | `MAX_POSITIONS_PER_SECTOR` | 1 | `config.py:1742` | `account_gate.py:461-468` | PROPOSED_DEFAULT |
   | `PER_POSITION_CAP_USD` | $15,000 | `config.py:560` | `account_gate.py:449-457` (round-lot size-block) | PROPOSED_DEFAULT |
   | `MAX_DEPLOYED_CAPITAL` | $38,000 | `config.py:1738` | `account_gate.py:437-441` | PROPOSED_DEFAULT |
   | `SHARE_CAP` | 500 ("accumulate to 500 shares per stock, then rotate") | `config.py:549` | `position_manager.can_add_shares` (`position_manager.py:1118`, test-only caller) | — |

   - A single SPY block (~$60k) or QQQ block (~$50k) is **size-blocked** by the
     $15k per-position cap and is over the $38k book-wide cap. IWM sits just under
     $15k. SPYM fits.
   - `MAX_CFM_POSITIONS` is tagged HARD_CFM_RULE, and the prompt's DO-NOT list
     forbids retuning HARD_CFM_RULE constants. The resolution is to bypass it by mode
     and leave the constant unchanged. → Q5.

5. **There is no contribution event, no TTM dividend series, no rollup reserve, and
   no Martingale guard on call rolls.**
   - Transfers are dropped at ingest: `transaction_ingest.py:156-157` `# Non-trade
     activity (dividends, transfers, fees) — not an execution.`
   - The only dividend figures are the provider's quoted yield and the next event
     (`juice_capacity.py:101-103`).
   - An earlier accrual/lot-builder ledger, which excluded roll-down credits "by
     construction", was **deleted** (commit `691842b`; `logging_handler.py:1284-1286`
     `state.pop("accrual_ledger", None)`; CHANGELOG.md:540-542).

   This matters for Phase 1: Step 2/4 will reintroduce a concept that was removed
   once. → Q9.

6. **Positions are a mirror, not a replay.** `recompute_derived()` rebuilds the
   ledgers but not `positions`. Those are updated per trade and healed from the log
   only when the broker confirms (`position_heal.py:4`; `executor.py:5697-5698`).
   Step 3's "replayable" block metrics must therefore be computed from
   `derived_executions`, not read off `position["shares"]["count"]`. → §2, §3.

---

## 1. Gate stack wiring

### 1.1 Where each "Level" lives today

| Level | Where | What it checks | Authority |
|---|---|---|---|
| L1 market regime | `screening.py:264-266` `regime()` → `_compute_regime` → `regime_genius.compute_trace` (`screening.py:303`) | A vote of four SPY lights (`regime_genius.py:56`) plus a YELLOW hold of `GENIUS_YELLOW_DWELL_DAYS = 3` (`config.py:206`, `regime_genius.py:98`). Breadth and VIX are informational only (`regime_genius.py:166`). | Veto only via `scan_verdict.py:139` (RED) |
| L2 sector | `screening.py:317-373` | 1-month RS < 0 (`:358`), breadth below `SECTOR_BREADTH_COLLAPSE` (`:360`, `config.py:241`), ETF in distribution (`:362`) | **None**: `screening.py:624`; sizing advisory only (`account_gate.py:197`) |
| L3/L4 stock + right spot | `screening.py:382`, `stock_lights.compute` (`:429`); `chart_structure.py` | Lights, ATR/IVR veto, extension | Display only (`stock_lights.py:210`; `chart_structure.py:14` "ZERO AUTHORITY") |
| **Composed entry verdict** | `scan_verdict.evaluate` / `compose` (`scan_verdict.py:75-89`, `:187-200`), called from `screening.entry_gate` (`screening.py:589`, `:648`, `:661`) | See the veto list below | **The real entry gate** |
| L5 account + juice | `account_gate.evaluate` (`account_gate.py:339`) | See the L5 checks below | Blocking at the executor |

**Vetoes in `scan_verdict.evaluate`:**
- `regime_red` (`:139`)
- `rs3m_vs_spy < 0` (`:143`), the entry mirror of the kill switch
- `close_below_ma50` (`:145`)
- `close_below_ma200` (`:147`)
- `line_in_the_sand` (`:153-156`)
- `no_weeklies` (`:161`)
- `untradeable_spread` (`:163`)
- `stale_inputs` (`:170`)
- account and earnings vetoes (`:177-182`)

**Level 5 checks in `account_gate.evaluate`:**
- `cash_reserve` (`:416-425`)
- `position_limit` (`:429-432`)
- `capital_limit` (`:437-441`)
- `round_lot_size` (`:449-457`)
- `sector_concentration` (`:461-468`)
- `juice_adequacy`: shadow in shares mode (`:512`)
- `juice_rich`: warning only (`:533-539`)
- `earnings_in_cycle`: blocking (`:552-554`)
- `ex_div_in_cycle`: warning only (`:580-583`)
- overall pass = `not blocking_failures` (`:591`)

**Where Level 5 is enforced:**
- `executor.py:891-894`:
  - `buy_leap` / `open_position_atomic` → `_enforce_account_gate`
  - `buy_shares` / `buy_write` → `_enforce_shares_account_gate` (`:3057`)
- It raises at `executor.py:3018`, and a typed `override_reason` bypasses it
  (`:3012-3013`).
- It is also layered onto the scan rows (`blueprints/scan_bp.py:181`, `:212`) and onto
  recommendation candidates (`recommendation_runner.py:168`).
- `sell_short` is never account-gated.

**Note:** `compose_row_verdict`, named in CLAUDE.md as "the `blocks` list that
carries verdict authority", no longer exists as a function. It survives only in
comments (`chart_structure.py:17`, `juice_capacity.py:23`, `gate_telemetry.py:24`,
`scan_triggers.py:8`, `:183`). The authoritative list is now `blocks` inside
`scan_verdict.evaluate`. CLAUDE.md is stale on this point.

### 1.2 Kill switch

- **Rule:** `kill_switch.py:60` `if rs_vs_spy is not None and rs_vs_spy < 0:` →
  red, "Exit {ticker} within 1-2 days" (`:63`). It turns yellow below
  `STOCK_RS_VS_SPY_MIN = 5.0` (`config.py:249`).
- It never acts on its own (`kill_switch.py:110`). Its exit code is
  `KILL_SWITCH_SPY` (`:120`).
- **Where it is evaluated:**
  - `recommendation_engine.py:475-480` → `KILL_RS_SPY_CONFIRMED`, an EXIT trigger
  - `alerts.py:206`, `:213` → the KILL_SWITCH_SPY alert
  - `scan_verdict.py:143`, as an entry veto
  - `position_manager.py:807` (put re-gate)
  - `executor.py:3392` (put ticket)
  - `position_manager.py:1109`, an add-shares guard behind
    `BLOCK_ACCUMULATION_ON_RS_DETERIORATION = False` (`config.py:1856`)

### 1.3 Circuit breakers

- **Config defines three:**
  - drawdown `CIRCUIT_BREAKER_DROP_PCT = 0.15` (`config.py:1831-1836`)
  - fast MA `CIRCUIT_BREAKER_MA_FAST = 50` with `_CLOSES = 3` (`:1837-1838`)
  - slow MA `CIRCUIT_BREAKER_MA_SLOW = 200` (`:1848`)
  - live-price first level `CIRCUIT_BREAKER_FIRST_LEVEL_LIVE`, default on (`:1846`)
- **`circuit_breaker.evaluate` actually checks four conditions:** drawdown
  (`circuit_breaker.py:120-126`), fast (`:131-139`), slow (`:143-148`) and a **manual
  line** (`:152-157`), collected at `:159`.
- It emits `"EXIT {ticker} — ..."` (`:216`) and exit codes at `:271-276`.
- **Inconsistency:** the drawdown is measured from the *highest close since entry*
  (`circuit_breaker.py:116` `indicators.high_close_since`). The config comment says
  "from the price it was entered at" (`config.py:1831-1832`), and so does
  `exit_reasons.py:36`.
- **Auto-exit:**
  - Allowed conditions: `AUTO_EXIT_CONDITIONS = ("drawdown", "ma_fast", "ma_slow")`
    (`circuit_breaker.py:314`). Grants are stored in metadata (`:318`, `:326`).
  - Caller: `recommendation_runner.py:649` `_check_circuit_breaker_auto_exit`,
    behind `autopilot.enabled` (`:676`). It acts on the level nearest to price only
    (`:688-694`), then calls `executor.exit_position` (`:701`).

### 1.4 Every call site that can produce an EXIT

1. `recommendation_engine.py:50-61`, the EXIT priority list. `_dominant`
   (`:644-646`) returns EXIT for:
   - `CIRCUIT_BREAKER` (`:491-497`)
   - `WHIPSAW_GUARD` (`:500-502`)
   - `KILL_RS_SPY_CONFIRMED` (`:476-480`)
   - `DELTA_COVERAGE_FLOOR` (`:505-507`)
   - `DTE_PLANNED_EXIT` (`:512-513`)
   - `JUICE_HURDLE_FAIL` (`:519-520`)

   The ticket comes from `_exit_ticket` (`:286`): `sell_shares` (`:266`) or
   `close_position` (`:322`). Enums are at `rec_types.py:22`, `:51-61`.
2. **Unattended auto-exit:** `recommendation_runner.py:701`.
3. **Manual exit:** `blueprints/positions_bp.py:94` → `:109`
   `executor.exit_position` (`executor.py:4534`, unwind at `:4599`).
4. **Alerts:**
   - `KILL_SWITCH_SPY` (`alerts.py:213`)
   - `WHIPSAW_EXIT` (`:430`)
   - `CIRCUIT_BREAKER` (`:454`)
   - `PUT_GATE_FAILURE` (`:1266`)
5. **Put close advice:** `scan_verdict.py:455` via `position_manager.put_regate`
   (`:767`, `:815`).
6. **Option-chain modal on RED:** `option_chain.py:263-268` suggests
   `close_short` / `close_leap`.

### 1.5 Every call site that can produce a BLOCK

- **Scan verdict:**
  - `scan_verdict.evaluate` `blocks.append` at `:140, 144, 146, 148, 155, 162, 165,
    171, 182`; put blocks at `:378-384`
  - consumed by `screening.py:648`
  - `metrics/scorecard.py:583`, `:711-712` (BLOCKED → `suitability = "AVOID"`)
  - `blueprints/scan_bp.py:212`
- **Recommendation engine:** `_entry_blocked` (`recommendation_engine.py:802-829`,
  used at `:925`).
- **Executor:**
  - legacy LEAP block (`:797-798`)
  - reconciliation freeze (`:803-804`)
  - Level 5 (`:891-894`, `:3018`)
  - naked-short guard on `close_leap` (`:904-908`)
  - round-lot rule (`:3049`)
  - put veto (`:3408-3412`)
  - time-of-day settle gate (`:370-371`, only when `CFM_MARKET_SETTLE_GATE` is set,
    `config.py:128`)
- **Option chain:** `option_chain.py:696` `RegimeBlocked` → HTTP 403
  (`blueprints/gate_bp.py:79-80`, `:175-176`).
- **Recommendation pass freeze:** `recommendation_runner.py:595-609`.

---

## 2. Position model

- **Shape.** `executor._ensure_position` (`executor.py:739-766`) creates:
  - `ticker` (`:744`)
  - `sector` (`:745`), which is what the sector gate reads
  - `position_type` (`:751`)
  - legacy `leap` / `leap_legs` (`:757-758`)
  - `shares = {count, cost_basis_per_share, cap: SHARE_CAP, pct_to_cap,
    acquisition_records}` (`:759-760`)
  - `short_calls: []` (`:761`)
  - plus `kill_switch`, `thesis`, `income_profile` and others (`:746-765`)

  **Short-call legs** (`executor.py:5617-5623`) carry `strike`, `contracts`,
  `open_date`, `expiration`, `dte`, `entry_extrinsic_per_share`,
  `entry_premium_total`, `current_bid` and `current_cost`.

  **Position types:** `LEAP_PMCC_LEGACY | SHARES | CASH_SECURED_PUT`
  (`position_types.py:41-43`). Untagged positions count as legacy (`:61`).
- **One position per ticker.** `find_position` returns the first ticker match
  (`logging_handler.py:400-404`). `_ensure_position` reuses it (`executor.py:740-742`),
  and the comment at `executor.py:5624-5629` confirms it.
- **Multiple lots of one symbol: supported, but aggregated.**
  - Shares are one count with a **weighted-average** basis (`executor.py:5778-5782`).
  - `acquisition_records` (`:5786`) is informational, not per-lot basis.
  - Buys must be whole lots: `executor.py:3049` `qty % config.SHARES_PER_LOT`.
  - `short_calls` is a list. Each leg has `contracts`, so 300 shares + 3 calls works
    (`executor.py:5617` `.append`).
  - `covered_lots` = `n // SHARES_PER_LOT` (`position_manager.py:894`).
  - Cap: `SHARE_CAP = 500` (`config.py:549`).
- **Per-block cost basis does not exist.** Step 7's block cards ("cost basis
  (small text)") and Step 5's strike floor ("the block's cost basis") need either
  per-lot basis derived FIFO from `buy_shares` events, or a decision to use the
  position average. → Q7.
- **Max 2 concurrent.** Defined at `config.py:1735` (HARD_CFM_RULE comment at
  `:1733`) and enforced at `account_gate.py:429-432`.
  - Same-ticker adds are excluded from the count (`account_gate.py:375`), so adding to
    a held name never hits the limit.
  - Only open positions count (`:290`).
  - Display uses: `position_manager.py:956`, `queue_state.py:37`.
- **One per sector.** Defined at `config.py:1742` and enforced at
  `account_gate.py:461-468`. Unknown sectors (`""`) all share one bucket.
  - SPY, QQQ, IWM and DIA all sit under "Broad Market" (`tickers_by_sector.txt:34-35`),
    so this rule would block a second index fund, though not a second SPY block.
- `portfolio_risk.py` only warns (`:137-138`, `:204`, `:239-265`). It enforces
  nothing.
- **Same-symbol coverage today.** Shares and calls live on the same per-ticker dict,
  so coverage is same-symbol **by construction**. There is no cross-symbol path
  because no structure can express one. However:
  - **No pre-trade guard stops a naked `sell_short`.** `_sell_short`
    (`executor.py:5589-5631`) appends the leg unchecked.
  - Naked-ness is only *detected*: `position_manager.delta_coverage`
    (`position_manager.py:396-415`, `naked_short` at `:414`), surfaced by
    `alerts.check_delta_uncovered` (`alerts.py:219`, `:248-249`) and the
    `DELTA_COVERAGE_FLOOR` trigger (`recommendation_engine.py:505-507`).
  - `sell_shares` has no guard against leaving calls naked (`executor.py:5813-5846`).
  - Correct structural sizing exists for `buy_write` (`executor.py:3983-3984`) and
    `unwind_covered` (`:4018`).

  The new invariant ("impossible to recommend") needs a recommendation-side guard,
  and ideally an executor-side guard too. → Phase 1 list.

---

## 3. Event types and cost basis

**`VALID_ACTIONS`** (`executor.py:31-49`), dispatched at `:808-964`. Actions that land
on the log:

| action | written at | notes |
|---|---|---|
| `buy_shares` | `executor.py:5725` | **share buys already exist** |
| `sell_shares` | `executor.py:5836` | |
| `close_shares_assigned` | `executor.py:5867` | called away; paired `close_short` reason `assigned` (`:3304`) |
| `sell_short` / `close_short` | `executor.py:5595` / `:5656` | expiry = $0 close, `reason="expired_worthless"` (`:1136`) |
| `roll_short` (ticket) | `executor.py:6528-6545` | books a `close_short` + `sell_short` pair sharing `roll_id`; **no `roll` event type** |
| `buy_write` / `unwind_covered` (ticket) | `executor.py:4108` | legs linked by `covered_group_id` |
| `buy_leap` / `close_leap` | legacy | opening blocked (`executor.py:67`) |
| `put_opened` / `put_closed` / `put_assigned` | `executor.py:3434`, `:3515`, `:3580` | |
| `dividend_income` | `executor.py:3206-3228` | **dividends already exist**: amount, shares, per_share, ex_date, pay_date, source |
| `adjustment` | `executor.py:1046-1050`, `:1088` | **compensating event** (append-only) |
| `txn_correction` | `logging_handler.py:889`; appended `executor.py:2091`, `:2242` | field-edit overlay |
| `adoption_reversal` | `executor.py:2205`, `:2545` | undo of an adoption |
| `position_rebuild`, `position_cleared` | `executor.py:1691…2153`, `:3700` | audit markers |

- **External deposits / contributions: not an event.**
  - Ingest drops transfers (`transaction_ingest.py:156-157`).
  - Cash is a scalar, `metadata.operating_cash` (`logging_handler.py:46`), or the live
    Schwab balance (`account_gate.resolve_operating_cash`).
  - `state["payouts"]["records"]` (`logging_handler.py:61`) records withdrawals and
    is not an execution.
- **Dividend ingest** proposes and never auto-books:
  - `DIVIDEND_TYPES` (`transaction_ingest.py:204-205`, LIVE_VERIFY at `:200`)
  - → `dividend_proposals` (`:398`, `:406`)
  - → derived `dividend_ledger` (`logging_handler.py:1268-1282`, bucketed by
    `pay_date[:7]`)
- **Void flag.** `e["excluded"] = True` (`executor.py:2713`) **mutates a record in
  place**. It is the one non-append-only undo path. `derived_executions` filters
  it out (`logging_handler.py:925-927`).
- **Cost basis: weighted average everywhere.**
  - Live mirror: `executor.py:5780-5781`.
  - Sale leaves the per-share basis unchanged (`:5696`); it resets at 0 shares
    (`:5706-5707`).
  - History re-derivation in `logging_handler._derive_from_history` (`:956`):
    accumulate on `buy_shares` (`:1024-1027`), reprice sales at the average
    (`:1033-1038`); a `txn_correction` wins (`:1034`).
  - **Premium never reduces basis:** "PREMIUM IS NOT NETTED INTO COST BASIS ANYWHERE
    [HARD_CFM_RULE]" (`logging_handler.py:1294-1295`). A put-assigned basis is the
    strike (`executor.py:3614`).
- **Latent replay gap** (from reading the code, not tested): `put_assigned` adds
  shares to the mirror (`executor.py:3643-3647`), but both `_SHARE_ACTIONS`
  (`executor.py:1841`) and `_derive_from_history` (`logging_handler.py:1024`,
  `buy_shares` only) ignore it. A replay of a put-assigned book under-counts shares.
  Step 3's replayed `blocks_owned` would inherit this bug. → R6.

---

## 4. Juice capacity metric

- **Location.**
  - The metric is `juice_capacity.juice_capacity_wk_pct` (`juice_capacity.py:304`):
    the median of `combined_wk_pct` (`:326`) over the newest `window` observations
    (`:332`). It returns INSUFFICIENT below `floor_n` (`:333-335`).
  - Display shape: `capacity()` (`:338`), with keys `capacity_wk_pct`, `obs`,
    `"shadow": True, "blocking": False` (`:369-384`).
- **Constants.**
  - `CAPACITY_WINDOW_DAYS = 252` (`config.py:984`). This counts *observations*, not
    calendar days.
  - `CAPACITY_MIN_OBS = 20` (`:989`)
  - `CAPACITY_RETENTION_DAYS = 280` (`:993`)
  - `CAPACITY_STRIKE_ATR_MULT = SHORT_ATR_MULT` = 1.5 (`:1005`, `:547`)
- **Inputs: daily bars only.** There is no option chain and no IV. Each observation
  is a scan row's `juice_weekly_pct` from `account_gate.juice_estimate`
  (`account_gate.py:53`):
  - BSM at 20-day realized vol (`:78`)
  - a flat spot − 1.5×ATR strike (`:91`)
  - T = 7/365 (`:93`)
  - yield = extrinsic / spot (`:136`)

  The dividend leg is `annual_div_pct / 52` (`scan_triggers.py:96`, `:117`).
- **Storage.** Standalone `DATA_DIR/juice_capacity.json` (`juice_capacity.py:72`).
  - Writers: `metrics/scorecard.py:953-954` (every sweep) and `maintenance.py:294-295`
    (nightly).
  - Backfill replays bars (`juice_capacity.py:461-479`), exposed at
    `blueprints/scan_bp.py:427`, `:456`.
- **Surfaced at:**
  - `metrics/scorecard.py:518`
  - `/api/scan/ready` (`blueprints/scan_bp.py:226`)
  - `frontend/src/components/ReadyToEnter.jsx:49`, `:189`
  - `frontend/src/components/ShadowCalibration.jsx:160`
- **Per symbol for SPY/IWM/QQQ/SPYM.**
  - **SPY, QQQ, IWM: yes.** They are already in the universe (`tickers_by_sector.txt:34-35`,
    via `sector_data.all_tickers`, `sector_data.py:305`) and accrue observations
    today.
  - **SPYM: not yet.** "SPYM" and "SPLG" appear nowhere in the repo. Add it with
    `sector_data.add_ticker` (`sector_data.py:192`, `blueprints/universe_bp.py:42`).
  - **Monthly-only chain:** capacity still computes, because it prices a theoretical
    7-day option from bars and never reads `has_weeklies` (`weeklies.py:115-119`).
    But SPYM would be **BLOCKED** by `no_weeklies` (`scan_verdict.py:161-162`) and
    dropped from recommendations (`recommendation_runner.py:165`). For SPYM the
    metric therefore *overstates* achievable juice: weekly juice can't be harvested
    on a monthly chain. → R7.
- **Latent bug.** `metrics/scorecard.py:696` reads
  `(row.get("juice_capacity") or {}).get("capacity_pct")`, but `capacity()` returns
  `capacity_wk_pct` (`juice_capacity.py:369`). The score input is therefore always
  None (`scan_score.py:216`). It has no authority, but Step 3 must read the right key.
- **It is not the "conservative" figure the prompt assumes.** It is a model value
  (realized-vol BSM at a 1.5×ATR strike), **not achieved fills**, and it already
  *includes* dividends (`combined_wk_pct`). Using it in
  `conservative_monthly_passive` and then adding `monthly_dividend_per_block` would
  **double-count dividends**. → R4, Q8.

---

## 5. Dividend data

- **Annual yield (`q`).**
  - Schwab first: `dividends.py:107-108` `get_instrument_fundamental(...).get("divYield")`
    (`schwab_api.py:722`, `:727`).
  - Then Alpha Vantage OVERVIEW (`dividends.py:115`).
  - The AV **DIVIDENDS endpoint is not used**. `alpha_vantage.py` wraps only daily
    bars, EARNINGS_CALENDAR, OVERVIEW and GLOBAL_QUOTE (`:166-169`).
- **Next event (ex-date, amount).** `dividends._fetch_event` (`dividends.py:232`):
  - Tries Schwab keys flagged **LIVE_VERIFY / unconfirmed** (`:240`, `:246`, `:248`).
  - Then falls back to `dividend_calendar.next_dividend` (`:267`), which uses AV
    OVERVIEW `ExDividendDate` and `DividendPerShare / 4` (`dividend_calendar.py:197-198`).
  - That ÷4 is **wrong for monthly payers**. SPY, QQQ, IWM and SPYM are quarterly,
    so it is fine for this universe.
  - `dividend_calendar.schwab_adapter` is unimplemented (`:204-211`).
- **Cache.**
  - `DATA_DIR/dividends_cache.json` (`dividends.py:28`), TTL 24h (`:29`).
  - Yields are stored under `cache[TICKER]` (`:143`), events under `cache["events"]`
    (`:298`).
  - Read-only accessors: `cached_annual_yield_pct` (`:179`), `cached_dividend` (`:304`).
  - The nightly refresh covers **open tickers only** (`maintenance.py:170`).
- **TTM dividends/share: does not exist** (`juice_capacity.py:101-103`). Options:
  - (a) derive from booked `dividend_income` events, but only once a fund has a full
    year of history;
  - (b) add an AV `DIVIDENDS` fetch (new endpoint, cached alongside); or
  - (c) yield × spot as a proxy.

  Recommendation: (b) for the per-block rate, cross-checked against (a) once it
  exists. → Q10.
- **Received dividends.** `dividend_income` events → `dividend_ledger`
  (`logging_handler.py:1279`). They also show in `pnl_breakdown.py:112-113`. Ingest
  only *proposes* them (`transaction_ingest.py:754-756`).

---

## 6. Roll engine

- **Producers.**
  - Triggers: `recommendation_engine._evaluate_position` (`recommendation_engine.py:457`),
    with roll priority at `:62-72`:
    - DEFEND_BELOW_STRIKE (`:532`)
    - DEFEND_APPROACHING_STRIKE (`:552-558`)
    - EARNINGS_WINDOW
    - DIVIDEND_ASSIGNMENT_RISK
    - ROLL_75PCT (`:570`)
    - ROLL_SCHEDULED_WEEKLY (`:574`)
    - ROLL_EXTRINSIC_CAPTURED (`:586-590`)
  - Ticket: `_build_action_rec` (`:675`) → `strike_policy.suggest_strike` (`:700`) →
    `_roll_ticket` (`:177`, net at `:186`, BSM new-leg via `_bs_premium` `:116`).
  - Direction comes from `roll_advisor.roll_direction` (`roll_advisor.py:129`, `:145`).
    Roll-down uses `"ROLL_DOWN_AND_OUT" if out_ else "ROLL_DOWN"`
    (`recommendation_engine.py:725`).
  - **The direction label can mislead.** The strike always comes from `suggest_strike`,
    so a "ROLL_UP" can land lower.
- **Other roll paths.**
  - Dialog: `option_chain.roll_options` (`option_chain.py:282`, `:354`).
  - Executor: `defend_recommendation` (`executor.py:7118`; `"cost_basis_effect"` at
    `:7199` is a label only).
  - Autopilot strike pick: `recommendation_auto_execute.pick_strike_in_juice_band`
    (`recommendation_auto_execute.py:141`, filters at `:160-162`) via
    `recommendation_runner.py:823-839`.
- **Thresholds.**
  - `BUYBACK_DECAY_PCT = 0.75` (`config.py:1150`)
  - `ROLL_READY_DECAY_PCT = 80.0` (`:1158`)
  - `ROLL_EXTRINSIC_CAPTURED_PCT` (`:1170`), tunable per book
    (`autopilot_params.py:32-34`)
  - `ROLL_TARGET_DEADBAND_ATR_MULT = 0.25` (`config.py:1085`) → `strike_policy.apply_deadband`
    (`strike_policy.py:110`, `:126`), used for the dialog default only
    (`option_chain.py:364`)
- **Juice/week ranking.** `roll_advisor.juice_per_week` (`roll_advisor.py:73`, `:91`:
  `(extrinsic/spot)*(7/dte)*100`) and `rank_weeks_by_juice` (`:101`).
  - **No production backend caller.** Only tests call it. The dialog re-implements
    the ranking (`frontend/src/components/RollModal.jsx:199-221`).
  - The engine uses a fixed same-week or +7 (`recommendation_engine.py:716-729`).
- **Strike-floor hook points** (no cost-basis floor exists today), best first:
  1. **`recommendation_engine._build_action_rec`, right after `suggest_strike`**
     (`:697-702`). It is the single choke point for advisory roll tickets, the
     position (with `shares.cost_basis_per_share`) is in scope, and
     DEFEND_APPROACHING (`:555-557`) reuses this value.
  2. `recommendation_auto_execute.pick_strike_in_juice_band` (`:141`): add a lower
     bound beside `:160-162`. Its caller `select_band_strike` (`:181`) has to pass the
     basis in.
  3. `option_chain.roll_options` candidate list (`:450-466`; position at `:301`).
  4. `executor.defend_recommendation` (`:7157-7159`).

  `strike_policy.*` (`:47`, `:55`, `:68`) is pure and shared with entry. **Do not**
  put the floor there.
- **Intrinsic vs extrinsic split today.**
  - **Per leg:**
    - At sale, `_sell_short` (`executor.py:5592-5593`) computes
      `intrinsic = max(stock − strike, 0)` and `entry_extrinsic = premium − intrinsic`.
    - At close, `_close_short` (`:5637-5638`, `:5653`) computes `extrinsic_paid_back`
      and `net_juice`.
    - The theta ledger re-derives this via `close_economics` (`logging_handler.py:729-749`)
      and carries `intrinsic_covered` (`:752`, `:1094-1105`,
      `net_juice_after_intrinsic` at `:1125`).
  - **Per roll:** one cash `net_credit` (`executor.py:6597`) and roll-ledger `net`
    (`logging_handler.py:1359`, drag at `:1365`). **No intrinsic/extrinsic split of
    the roll credit.**
  - Roll cash never reaches the theta ledger; this is pinned by
    `test_roll_dialog_spcx_fixture.py:221`.
- **The Step 4 split is mostly derivable today.**
  - The new ITM call's `sell_short` already stores its intrinsic at sale (stock −
    new strike).
  - The old leg's buyback intrinsic is computable the same way at its close.
  - The roll's "intrinsic portion" is the change in intrinsic between the two legs.
  - What is missing is the *ledger* (`rollup_reserve`) and the *exposure* model.

  **Note:** in the prompt's own fixture (95→75 strike, price 80), the new leg's
  intrinsic is $5/sh and the old leg's is $0, so the credit's intrinsic is $5/sh. The
  "exposure ≈ $2,000/block" on recovery to 100 is (100−75)−(100−95) = $20/sh × 100,
  which is a different number from the reserve. That is intended (reserve vs exposure),
  but the test should assert both. → Q11.
- **Martingale guard.** It does not exist for calls. "Martingale" appears only as the
  reason put rolls are refused (`executor.py:3522`, `scan_verdict.py:444`,
  `alerts.py:54`). The nearest analog is the whipsaw guard
  (`recommendation_engine.py:500`), which is an EXIT trigger.

---

## 7. Regime

| # | Site | Blocks share buy? | Blocks short call / roll? | Notes |
|---|---|---|---|---|
| 1 | `scan_verdict.py:139` | **RED yes**; YELLOW no (`:136`) | — | scan/scorecard BLOCKED |
| 2 | `scan_verdict.py:272`, `:279` | RED: no route | YELLOW stops put route | entry routing |
| 3 | `recommendation_engine.py:813-814` | **RED and YELLOW** | — | contradicts #1 |
| 4 | `metrics/scorecard.py:711-713` → `recommendation_runner.py:165` | RED (AVOID) | — | |
| 5 | `executor.py:3396-3412` | CSP only | — | off by default (`config.py:662`) |
| 6 | `option_chain.py:693-696`, `:263-268` | **RED yes** (403 with no position) | **RED: management-only**, close/roll only | |
| 7 | `strike_policy.py:94` via `option_chain.py:354-359` | — | **RED caps roll-up** at current strike | |
| 8 | `strike_policy.py:42`, `config.py:1038-1042`, `:1065-1066` | strike depth only | strike depth (1.5×/2.0× ATR) | never blocks |
| 9 | `frontend/src/components/OptionChainModal.jsx:141-146` | **RED hides `buy_write`/`buy_shares`** | **RED hides `sell_short` on held shares** | UI |
| 10 | `frontend/src/components/ExecuteTab.jsx:233`, `frontend/src/components/RollModal.jsx:399` | label | roll-up note | display only |
| 11 | `alerts.py:1107` | message | — | text only |

- The **executor** does not read regime for `buy_shares`, `buy_write`, `sell_short`
  or `roll_short`. It reads regime only for puts (`executor.py:3396-3397`).
- Regime has no effect on exits, breakers, the kill switch or `execution_gate.py`.

**For INDEX mode:**
- Sites 1, 3, 4, 6 and 9 block share buying and must be bypassed.
- Sites 6, 7 and 9 also restrict call writing in RED. Under "regime is information
  only on call-writing", they must stop restricting too. → Q12.

---

## 8. Milestone UI

- **Defined:** `config.py:1877-1879`, `MILESTONE_HALF_NUT = 2150`,
  `MILESTONE_QUIT_SAFE = 7500` (no env override).
- **Computed:** `position_manager.capital_summary` (`position_manager.py:933`).
  - `monthly = theta_ledger.totals.this_month` (`:944`)
  - milestones dict at `:999-1010`
  - served by `blueprints/positions_bp.py:60`
- **Source:** realized `close_short` net juice in the **current UTC calendar month
  to date** (`logging_handler.py:1112-1113`). It excludes dividends (those live in
  `dividend_ledger.by_month`), does not net out `intrinsic_covered`, and includes
  nothing projected.
- **Displayed:** `frontend/src/components/Overview.jsx:469-494` (`IncomeDetail`,
  mounted at `:825`).
  - `frontend/src/components/ProcessRibbon.jsx:470` reads milestones but never uses
    them.
- **Semantic change.** The game's freedom gauge measures *conservative projected*
  passive income. The existing milestones measure *realized month-to-date* income.
  Both are legitimate, but they are different numbers. Showing both under the same
  "half-nut" label would confuse. → Q13.

---

## 9. Fixtures

| Fixture | Path exercised | Byte-identical? | Single-stock only? |
|---|---|---|---|
| `fixtures/regime/xlk_july6_rollover.parquet` (built `fixtures/regime/build_fixtures.py:90`) | `test_stock_lights.py:84` (lights + veto); `test_gate_telemetry.py:89` (**`json.dumps(..., sort_keys=True)` byte-identical**, `:108`); `test_chart_structure.py:437/451/461`; `test_scan_verdict.py:364` (`blocked_by == ["close_below_ma50","close_below_ma200"]`, `:389`); `test_juice_capacity.py:688`; `test_dividend_profile.py:103` | `test_gate_telemetry.py:108` and `test_chart_structure.py:437` only | yes: one symbol through the ETF path |
| "GDDY Aug 21" → stand-in `fixtures/structure/early_advance_low_juice.parquet` | `test_scan_verdict.py:396` (ELIGIBLE → CSP route); `test_gate_telemetry.py:115` (byte-identical lights JSON); `test_juice_capacity.py:708` | `test_gate_telemetry.py:115` | yes |
| SPCX roll dialog (`test_roll_dialog_spcx_fixture.py`, in-file mocked chain `:72-87`) | `option_chain.roll_options`, `roll_advisor`, `executor._commit_roll` (`:106`, `:122`, `:149`, `:171`, `:224`) | numeric asserts, not bytes | yes: one SHARES position |
| `test_recommendation_engine.py:341` (in-code XLK-like frame) | `metrics.scorecard.score_ticker` + `engine.evaluate`, ENTER path | no | yes |

- **Confirmed:** every fixture covers the single-symbol entry/scan path or the
  single-position roll dialog. None covers the recommendation-engine ROLL/DEFEND
  path, multi-position behaviour or autopilot.
- **Note:** `xlk_july6` is not in `test_regime_regression.py`, which parametrizes
  only three fixtures (`:84`).

**To keep these green behind a mode flag,** INDEX-mode branches must sit *outside*
these modules, or be guarded so the legacy branch runs the unchanged code:
- `stock_lights`, `genius_lights`, `regime_genius`, `indicators`
- `structure_classifier`, `scan_verdict.evaluate`/`compose`, `scan_score`
- `chart_structure`, `gate_telemetry`, `juice_capacity`
- `metrics/scorecard`, `metrics/thresholds`, `scan_triggers`
- `option_chain.roll_options`, `roll_advisor`, `strike_policy`
- `executor._commit_roll` / `_close_short` / `_sell_short`
- `logging_handler.recompute_derived` / `close_economics`

The safest design is a mode **dispatch** at the callers (`screening.entry_gate`,
`recommendation_engine._evaluate_position`, `recommendation_runner`, `executor`'s
account-gate wiring). The legacy functions stay byte-for-byte unchanged, and INDEX
mode calls new functions in a new module. With the flag defaulting to
`SINGLE_STOCK_LEGACY`, every existing test runs the legacy path untouched.

---

## 10. Day-count convention

- **BSM engine** (single, in `indicators.py`):
  - `_bs_call_price` (`:512`)
  - T = DTE/365 calendar (`:602`, `:627`, `:657`)
  - theta per calendar day = `theta_year / 365` (`:592`)
  - vol annualized √252 (`:210`)
  - `recommendation_engine._bs_premium` wraps it (`:116`, `:141`)
- **Weekly juice.**
  - The scan prices a **7-calendar-day** option: `JUICE_WEEK_CALENDAR_DAYS = 7`
    (`config.py:1216`; `account_gate.py:93`).
  - Roll ranking uses `(extrinsic/spot)*(7/dte)` (`roll_advisor.py:91`).
  - burn uses DTE/7 (`burn.py:166`, `burn_marks.py:117`).
  - The pinned rule: "**DAY-COUNT CONVENTION [NET_JUICE_TIME_BASE / HARD_CFM_RULE]: …
    a 7-CALENDAR-day week**" (`burn.py:222-223`).
- **Annual → weekly** uses 52: `DIVIDEND_WEEKS_PER_YEAR = 52` (`config.py:957`, with
  the 52 vs 365/7 rationale at `:951-956`, applied at `scan_triggers.py:117`).
- **Weekly → monthly: no conversion factor exists anywhere.** No `52/12`, `4.33` or
  `365/7` appears in backend or frontend. Monthly figures today are actual
  calendar-month sums of realized fills via `logging_handler.bucket_datetime`
  (`logging_handler.py:704-710`; `payouts.py:88-107`; theta ledger `:1067`, `:1112`).

**Convention the new monthly math must use.** The weekly basis is a 7-calendar-day
week. The consistent projection is therefore

```
weekly → monthly = × (365 / 7) / 12 = × 4.345…  (= 52.143 / 12)
```

**not** 52/12 = 4.333. The 0.3% difference is small but systematic. Using 365/7 keeps
the projected figure on the same calendar-day base as BSM's T and the juice/week
definition.

The one existing 52 (dividend annual → weekly, `config.py:957`) is the reverse
direction and is documented as a deliberate simplification. Dividends need no
weekly step at all: `monthly_dividend_per_block = TTM_div_per_share × 100 / 12`
directly, as the prompt states.

Recommendation: a single named constant (e.g. `WEEKS_PER_MONTH = 365 / 7 / 12`) in
`config.py` and `units.py`, plus a test pinning it. Realized monthly numbers keep using
`bucket_datetime` (actual calendar months). The two must never be mixed in one figure.
→ Q14 (Travis may prefer the familiar 52/12).

---

### Game loop design (Travis asked for the "game" shape, 2026-11-29)

The principle: **the dashboard watches, computes and pre-builds every order; Travis
makes every decision with one tap.** It reuses the existing recommendation engine,
order path and trust tracking, and adds a card layer on top. No new execution path.

- **Turn = one week.** Monthly-cadence funds act on their own expiries. Quiet weeks
  produce no cards. The Saturday digest (`alerts.check_weekly_summary`,
  `alerts.py:1443`) becomes the end-of-turn report, and the monthly digest
  (`alerts.py:1477`) becomes the month report. Both show income (juice + dividends),
  blocks progress and the change in ETA.
- **Decision cards.** Each card is an existing recommendation (`recommendation_engine`)
  or a new INDEX advisory, rendered with 2–3 choices and a consequence preview
  (Δ blocks, Δ passive $/mo, Δ ETA):

  | Card | When | Choices |
  |---|---|---|
  | Accumulate | deployable cash (extrinsic, dividends, contributions, reserve excess) | buy target fund / runner-up / hold |
  | Deal | fund ≥ 10% below 30-day avg | buy now / skip |
  | Roll | capture trigger or expiry | recommended roll / alternative / skip |
  | Light change | regime flips | informational: next rolls go OTM/ITM |
  | Rally | no credit roll (case c) | reserve-funded debit / hold / pause calls |
  | Ex-div | guard flagged | roll / hold |
  | Block complete | 100th share | celebrate; confirm next target fund |

- **One tap = the existing order path.** The executor ticket, mandatory
  previewOrder, two-leg roll / covered tickets and the order journal. Nothing places
  without the tap. In INDEX mode the autopilot grants stay off unless Travis opts in
  (Q23).
- **Scorekeeping reuses `trust_derive`.** It already derives
  `recommendation_resolutions` (`trust_derive.py:380`, `:1053`) and a trust
  scoreboard from recommendations + overrides + executions. That yields a
  "followed vs overrode" record and a later "what if" review, all derived and never
  hand-entered.
- **Board:** freedom gauge (after-tax target, grossed up), blocks owned, blocks to
  freedom, next-block progress, weekly/monthly income statement (Step 3b), streaks,
  achievements.
- **Stages,** as game levels: Starter (first block) → Core (2 SPY blocks) → Rotation
  → Out of the Rat Race (conservative passive ≥ grossed-up target for 3 months).

### Fund deck: "title deed" cards (Travis, 2026-11-29)

> "I would like to have all choices for a card available similar to a monopoly card,
> then I can get average stats to figure out which fund I want."

**Every fund gets a deed card.** **Every decision card lists all eligible funds** (not
just target + runner-up), with the recommendation highlighted. Travis may pick any.

**Color sets** (same index): S&P 500 {SPY, SPYM} · Nasdaq-100 {QQQ, QQQM} ·
Russell 2000 {IWM, VTWO}.

**Deed fields.** All are derived, read-only, and labelled "estimated" below 20
observations.

| Field | Contents | Source |
|---|---|---|
| Price | block cost now; 30-day average; deal % | daily bars |
| Rent (income per block) | call premium per week and per month at each cadence (weekly / bi-weekly / monthly); dividend per month (TTM); total per month; yield on block cost | `juice_capacity` per symbol (bar-replay backfill gives ~252 obs at once, `juice_capacity.py:434-479`); `dividends.py` + the new TTM fetch |
| Averages | 4 / 13 / 52-week | same series |
| Liquidity grade | weeklies y/n; typical spread; open interest | `weeklies.py`, `spread_monitor.py`, chain fetch |
| Risk | 1-year max drawdown; volatility | `indicators.py` |
| Your holdings | blocks owned; shares to next | ledger |
| Time to buy one block | at the trailing payday contribution rate | ledger |
| Blocks to freedom | if all-in on this fund (grossed-up target) | §Step 3 math |

**Sequencing proposal: Step 0.5, the fund deck.** It is a pure read-only analysis page
(no mode flag, no execution, no strategy change), so it can ship first and inform the
starter-fund choice (Q2). Prerequisites:
- add SPYM / QQQM / VTWO to the universe (`sector_data.add_ticker`) and run the
  capacity backfill;
- fix the `capacity_pct` key bug (`metrics/scorecard.py:696`) or read
  `capacity_wk_pct` directly.

## Proposed Phase 1 file-level change list

New modules keep the legacy code byte-identical. Every INDEX branch is a dispatch at a
caller.

**Step 1 — mode flag (no behavior change)**
- `config.py`: `STRATEGY_MODES`, `DEFAULT_STRATEGY_MODE = "SINGLE_STOCK_LEGACY"`.
- New `strategy_mode.py`: `get(state)` / `set(state, mode)`, persisted per book in
  `state.metadata.strategy_mode`, following the `autopilot.py` / `autopilot_params.py`
  pattern.
- New `blueprints/strategy_bp.py` (GET/POST), registered in `app.py` `BLUEPRINTS`.
- INDEX bypass, done by *not calling* the legacy evaluators rather than calling them
  and ignoring the result:
  - `recommendation_engine._evaluate_position` (`:457`): in INDEX mode, skip
    kill-switch (`:475`), circuit-breaker (`:491`), whipsaw (`:500`), DTE-planned-exit
    and juice-hurdle EXIT triggers; never build `_exit_ticket`.
  - `recommendation_runner.py:649`: `_check_circuit_breaker_auto_exit` returns
    immediately in INDEX mode.
  - `alerts.py:206`, `:430`, `:454`: skip the kill-switch, whipsaw and breaker checks.
  - `screening.entry_gate` (`:589`) / `scan_bp.py:212`: in INDEX mode, use a new
    `index_verdict` that evaluates only `no_weeklies` (as info for SPYM),
    `untradeable_spread` and `stale_inputs`. It skips `regime_red`, rs3m, MA50,
    MA200 and line-in-the-sand.
  - `account_gate.evaluate` callers (`executor.py:891-894`, `:3057`): in INDEX mode,
    use a new `index_account_gate` that keeps `cash_reserve` (cash-bounded) and drops
    `position_limit`, `sector_concentration`, `capital_limit` and `round_lot_size`.
    The constants are untouched (Q5).
  - `positions_bp.py:94` manual exit: refuse in INDEX mode, or require an explicit
    typed override (Q3).
  - `option_chain.py:693-696` and `frontend/src/components/OptionChainModal.jsx:141`:
    no RED management-only in INDEX mode.
- Tests: new `test_strategy_mode.py`, including the −20% drawdown / below-200DMA
  "zero exits" fixture. The existing XLK, GDDY-stand-in and SPCX tests must stay
  green unchanged.

**Step 2 — ledger events**
- `executor.py`:
  - Add `contribution` and `doodad_logged` to `VALID_ACTIONS` (`:31-49`) with
    builders next to `_dividend_income` (`:3206`).
  - Extend `buy_shares` with a required `funding_source` in INDEX mode. Validate
    against the allowed set plus derived availability (`reserve_excess` ≤ the derived
    reserve excess).
  - Reject any intrinsic-sourced funding.
- Naming: use the existing `buy_shares` / `dividend_income` actions rather than adding
  `SHARES_BOUGHT` / `DIVIDEND_RECEIVED` duplicates. The prompt says "if they don't
  already exist", and they do (Q6).
- `transaction_ingest.py`: optionally *propose* `contribution` from transfer rows,
  which are currently dropped at `:156-157`. Never auto-book them.
- `logging_handler.py`:
  - Derive a `contribution_ledger`.
  - Ensure `doodad_logged` is excluded from every ledger.
  - Fix the `put_assigned` replay gap (`:1024`, `executor.py:1841`) first, behind its
    own test.

**Step 3 — derived block metrics (shadow)**
- New `index_blocks.py`, pure and computed from `derived_executions`:
  - `blocks_owned`, `shares_to_next_block`, `dollars_to_next_block`
  - `weekly_extrinsic_realized`
  - `conservative_weekly_juice_per_block`, which reads `capacity_wk_pct`
    (`juice_capacity.py:369`) and resolves the dividend double-count (Q8)
  - `monthly_dividend_per_block`, `conservative_monthly_passive`, `weekly_inflow`,
    `eta_next_block_weeks`
- `config.py` / `units.py`: `WEEKS_PER_MONTH` (§10). `dividends.py`: a TTM series
  (Q10).
- A debug route in a new `blueprints/index_bp.py`. Shadow display uses the existing
  "NO AUTHORITY" pattern (`frontend/src/components/ShadowCalibration.jsx`).

**Step 4 — reserve and credit split**
- New `rollup_reserve.py`, derived from `roll_id` pairs in `derived_executions`
  (`logging_handler.py:1338-1370`) and the per-leg intrinsic already stored at
  `executor.py:5592`:
  - `rollup_reserve`, `rollup_exposure`, `reserve_excess`
  - a 2-consecutive-close release, from daily bars

**Step 5 — index roll rules (advisory, shadow)**
- New `index_roll_rules.py`: strike floor, rally ladder (a→b→c) and ex-div guard.
- Strike-floor hook at `recommendation_engine._build_action_rec` (`:697-702`), INDEX
  mode only, plus `recommendation_auto_execute.pick_strike_in_juice_band` (`:141`).
- Every bind is logged through `scan_rejection_log`-style append-only logging.
- Ex-div uses `dividends.cached_dividend` (`dividends.py:304`). Extend the nightly
  refresh beyond open tickers (`maintenance.py:170`) to the index universe.
- **Coverage invariant:** a guard in the INDEX recommendation builder, plus an
  executor-side refusal of `sell_short` when `(Σ contracts + new) × 100 > same-ticker
  shares`. This closes the gap at `executor.py:5589-5631`.

**Step 6 — allocation (advisory)**
- New `index_allocation.py`: starter → core → rotation, with `JUICE_PER_DOLLAR` and
  `DISCOUNT` scoring. Config lives in `state.metadata.index_params`, following the
  `autopilot_params.py` pattern.

**Step 7 — game UI**
- New `frontend/src/components/FreedomGame.jsx` (gauge, blocks-to-freedom, statement,
  block cards, next block, deals, doodads) and an achievements view.
- `frontend/src/components/Overview.jsx`: mode switch. The legacy panels and
  milestones go into a collapsed secondary view in INDEX mode.
- New `achievements.py`: a pure ledger replay, never persisted.

**Step 8 — alerts**
- `alerts.py`: new INDEX alert kinds through the existing delivery path
  (`notifier.py` / `webpush.py`).

---

## Risks and conflicts

- **R1 — Unattended exits exist and default ON.**
  - The circuit-breaker auto-exit (`recommendation_runner.py:649-701`) runs while
    `autopilot.enabled` is true, and an unset switch reads as ON (`autopilot.py:27`).
  - Under INDEX mode this is the single most dangerous path. It must be structurally
    skipped, not merely ungranted.
  - The prompt's `[EXISTING]` "no auto-execution of consequential actions" is
    **not** true of this codebase today.
- **R2 — Roll/defend auto-execute.** `recommendation_runner.py:757-839` can place
  rolls unattended. The prompt says Phase 1 must not auto-execute any roll, so this
  needs a decision (Q4).
- **R3 — Limits beyond the prompt's bypass list.** These would all block index
  blocks: `PER_POSITION_CAP_USD` $15k (`config.py:560`), `MAX_DEPLOYED_CAPITAL` $38k
  (`:1738`), `SHARE_CAP` 500 (`:549`), and `cash_reserve`'s 2×ATR-per-position rule
  (`account_gate.py:405-425`). `MAX_CFM_POSITIONS` is HARD_CFM_RULE (Q5).
- **R4 — "Conservative" is not conservative by construction.**
  - Juice capacity is a realized-vol model at a 1.5×ATR strike. It is neither achieved
    fills nor ITM-strike juice.
  - It already includes dividends (`juice_capacity.py:326`), so adding dividends again
    double-counts.
  - The prompt's DO-NOT forbids optimistic inputs. Whether a model median counts as
    "conservative" is Travis's call (Q8). An alternative is the trailing median of
    *realized* per-block extrinsic from the theta ledger, once 20 weeks exist.
- **R5 — The GDDY fixture is missing.** "Byte-identical" for GDDY can only be
  asserted against the stand-in.
- **R6 — Replay gaps.**
  - The `put_assigned` share replay is a latent bug (§3).
  - `excluded` mutates records in place (`executor.py:2713`).
  - `position["shares"]` is a mirror, not a replay.

  Step 3 must derive from the log, and the `put_assigned` gap must be fixed first.
- **R7 — SPYM.**
  - It is not in the universe.
  - It has a monthly-only chain, so it is BLOCKED by `no_weeklies`
    (`scan_verdict.py:161`).
  - Its capacity is modeled as weekly, which overstates it.
  - Weekly ITM calls on SPYM are impossible, so if SPYM is the starter fund its
    juice/block is near zero until a different cadence is modeled.
- **R8 — Regime inconsistency.** YELLOW blocks ENTER recommendations
  (`recommendation_engine.py:814`) but not the scan (`scan_verdict.py:136`). This is
  pre-existing and should stay untouched in legacy mode.
- **R9 — Same-sector bucket.** SPY, QQQ, IWM and DIA share "Broad Market", so the
  sector limit would block a second fund. It is bypassed in INDEX mode anyway.
- **R10 — Roll-ranking duplication.** `rank_weeks_by_juice` exists in Python
  (`roll_advisor.py:101`) and again in the frontend (`RollModal.jsx:199-221`). INDEX
  roll rules should call the Python one so ranking happens in one place.
- **R11 — Ex-div data is LIVE_VERIFY.** The Schwab ex-div key names are unconfirmed
  (`dividends.py:240`). The guard could fire late if AV OVERVIEW lags.
- **R12 — Stale docs.** CLAUDE.md names `scan_triggers.compose_row_verdict` as the
  authority list, but that function no longer exists. Some config comments contradict
  the code (drawdown "from entry"). Fix only if asked.

---

## Questions for Travis

1. ~~Freedom target~~ — **answered:** $67,000/yr → `freedom_target_monthly` =
   67000 / 12 = **$5,583.33/mo**. Store the annual figure as entered and derive the
   monthly one (avoids rounding drift). Gauge order: half-nut $2,150 → **freedom
   $5,583** → quit-safe $7,500 (quit-safe sits above freedom as a safety margin).
   **After tax** (Travis, 2026-11-29). The gauge therefore needs a gross-up:
   `gross_target = 67000 / (1 − effective_tax_rate)`, with the rate a
   TRAVIS_EXTENSION setting (e.g. 25% → $89,333/yr = $7,444/mo). Call extrinsic is
   mostly short-term (ordinary) and qualified dividends are taxed lower, so a split
   rate (`juice_tax_rate`, `dividend_tax_rate`) is more accurate. Q22.
2. *(2026-11-30: Travis doesn't know yet; he'll decide from the Fund Deck. Phase 1
   must keep `starter_fund` an unset, editable setting rather than a hard-coded
   default.)*
   **Starter fund:** IWM or SPYM? Given R7, SPYM has no weeklies, so its starter
   block earns almost no juice. How many `starter_blocks` (default 1)?
3. *(Partly answered: paydays on the **15th and the 30th**, so model the 15th and the
   last day of the month (Feb has no 30th), shifted to the prior business day.
   Amount per paycheck still needed. Scheduled contributions feed a separately
   labelled "planned" ETA line; the conservative ETA uses booked `contribution`
   events only.)*
   **Contributions:** are they scheduled (amount and cadence)? Should the ETA assume
   them, or only the trailing 8-week average? Should Schwab transfer rows be proposed
   as `contribution` events for one-click booking?
4. **Autopilot under INDEX mode:** force the circuit-breaker auto-exit off
   structurally (recommended), and should roll/defend auto-execute be disabled too?
   The prompt says "Do NOT auto-execute any … roll".
5. **HARD_CFM_RULE `MAX_CFM_POSITIONS = 2`:** confirm that INDEX mode bypassing it,
   with the constant unchanged, does not count as "retuning". Likewise
   `PER_POSITION_CAP_USD`, `MAX_DEPLOYED_CAPITAL`, `SHARE_CAP` and the 2×ATR cash
   reserve: bypass all of them in INDEX mode? If any cash floor stays, what is it?
6. **Event names:** reuse the existing `buy_shares` (+ `funding_source`) and
   `dividend_income` rather than adding `SHARES_BOUGHT` / `DIVIDEND_RECEIVED`
   duplicates? Recommended.
7. **Cost basis per block:** the strike floor and block cards need a per-block basis.
   Use FIFO 100-share lots derived from `buy_shares`, or the position's weighted
   average (what exists today)?
8. **Conservative juice:** juice capacity is a model (realized-vol BSM at a 1.5×ATR
   OTM-ish strike) and includes dividends. Accept it, minus the dividend component,
   as "conservative", or require the trailing median of *realized* per-block extrinsic
   once 20 weeks exist?
9. **Reserve concept:** an accrual / lot-builder ledger was deliberately removed
   (commit `691842b`). Is the Step 4 rollup reserve meant to replace it, and was there
   a reason it was removed that still applies?
10. **TTM dividends:** add the Alpha Vantage DIVIDENDS endpoint (a new fetch, cached)
    or use yield × spot as the proxy until booked history covers 12 months?
11. **Credit split fixture:** confirm the reading of the 95→75 @ 80 example: reserve
    = $5/sh intrinsic on the new leg, exposure on recovery to 100 = $20/sh = $2,000 per
    block.
12. **Regime in INDEX mode:** RED currently hides *writing calls* on held shares
    (`frontend/src/components/OptionChainModal.jsx:141-146`, `option_chain.py:693`)
    and caps roll-ups (`strike_policy.py:94`). Should both become information-only in
    INDEX mode?
13. **Milestones:** keep half-nut and quit-safe on *realized month-to-date* juice (as
    today), switch them to conservative projected passive income, or show both with
    distinct labels?
14. **Week → month factor:** 365/7/12 = 4.345 (consistent with the 7-calendar-day
    juice week, recommended) or 52/12 = 4.333?
15. **Legacy books:** is `strategy_mode` per account (per book, recommended) or
    global? Should existing open single-stock positions keep legacy rules even if the
    book flips to INDEX?
16. **Manual exit button:** in INDEX mode, hide it, or keep it behind a typed
    override? "Never sell" vs an operator's own emergency choice.

---

---

## Travis input received (2026-11-29)

> "I assume the weeklies for these indexes aren't going to have as much juice, but
> the main thing is the accumulation of the shares of indexes."

Effect on this audit:

- **North star confirmed.** Share and block accumulation is primary. Call income is
  secondary and expected to be low on index ETFs.
- **R7 / Q2 (SPYM).** Low juice no longer disqualifies SPYM as the starter fund. Its
  ~$7.5k block is the cheapest way to a first block. Phase 1 must still handle its
  monthly-only chain:
  - the INDEX verdict must not block on `no_weeklies` (`scan_verdict.py:161`);
  - the roll and juice math must allow a monthly cadence for SPYM rather than
    modelling a weekly it can't trade.
- **Q8 (conservative juice).** Since juice is not the goal, the conservative choice
  costs little. Proposed default: discount the model figure, strip out its dividend
  component, and switch to realized per-block extrinsic once 20 weeks exist. The
  freedom gauge will show more blocks to go, which is the honest picture.
- **Step 6 (allocation).** With juice per dollar roughly uniform across the index
  ETFs, proposed default rotation scoring is `DISCOUNT`. `JUICE_PER_DOLLAR` stays
  available as an option.
- **Freedom gauge framing.** Blocks owned and blocks-to-freedom lead the main view;
  the passive-income figure supports them.

Still open: Q1, Q3–Q7 and Q9–Q16, plus the starter-fund pick in Q2.

### Follow-up input: two goals, accumulation and income

> "I want the approach to focus on accumulation and income, this should include
> income from dividends as well, and this can be broken up on a monthly/weekly basis
> to determine my returns."

**Two co-equal goals.**
1. **Accumulation:** blocks owned.
2. **Income:** realized call extrinsic plus dividends.

#### What exists today

Each existing view covers only part of this.

| View | Call juice | Dividends | Weekly | Monthly |
|---|---|---|---|---|
| Theta ledger (`logging_handler.py:1079-1129`) | yes | **no** | yes (ISO week, `:1087`) | this month only (`:1112`) |
| Payouts `monthly_net_juice` (`payouts.py:88-107`) | yes | **no** | — | yes |
| `dividend_ledger` (`logging_handler.py:1266-1282`) | — | yes | **no** | yes, but via its own `pay_date[:7]` slice (`:1273`), **not** `bucket_datetime` |
| `pnl_breakdown` (`pnl_breakdown.py:59-61`, `:112-113`) | yes | yes | — | — (per ticker, all-time) |
| Milestones (`position_manager.py:944`) | yes | **no** | — | month-to-date |

**Gaps:**
- No view combines juice and dividends by week and by month.
- The dividend month key bypasses the shared bucketer, which CLAUDE.md says must not
  happen.
- The milestones ignore dividends.

#### Proposed addition: Step 3b, the income statement (derived, shadow first)

New `index_income.py`, a pure function of `derived_executions`:

- **Weekly and monthly rows**, all bucketed by `logging_handler.bucket_datetime` so no
  view can disagree. Dividends are keyed by `pay_date` through the same bucketer.
- **Columns:**
  - realized call extrinsic (net juice, after `intrinsic_covered`)
  - dividends
  - total income
  - contributions (shown, but **not** counted as income)
  - shares and blocks bought
  - blocks owned at period end
- **Returns per period:**
  - income ÷ cost basis (yield on cost)
  - income ÷ start-of-period market value
  - annualized: weekly × 365/7, monthly × 12
  - per ticker and in total
- **Two kinds of figure, kept apart:**
  - *Realized* rows are actual cash in each period. Dividends are lumpy, because they
    pay quarterly.
  - The *projected* run rate smooths them: TTM dividends ÷ 12 per month, or
    × 7/365 per week.

  The freedom gauge uses the projected conservative figure. The statement shows both,
  labelled.
- **Milestones** (half-nut and quit-safe) will count dividends in INDEX mode. Q13
  still decides realized vs projected.

#### Universe input

> "I want to focus on SPY, QQQ, IWM, but I also want cheaper ETFs that represent the
> same thing but also have liquid options."

**Proposed universe:** the three core funds, plus a cheaper clone of each.

| Core | Cheaper clone | Same index? | Approx. price vs core | Option liquidity |
|---|---|---|---|---|
| SPY | SPYM | S&P 500 | ~1/8 | thin, mostly monthly |
| QQQ | QQQM | Nasdaq-100 | ~2/5 | thin |
| IWM | VTWO | Russell 2000 | ~2/5 | very thin |

- **Liquidity must be confirmed live.** It is unverified from this container. The
  live app's `weeklies.has_weeklies` and the chain fetch settle it.
- **Adding a clone** goes through `sector_data.add_ticker` (`sector_data.py:192`,
  `blueprints/universe_bp.py:42`). It needs no code change.
- **Each clone is its own symbol under the coverage invariant.** QQQM shares never
  cover QQQ calls, and likewise VTWO vs IWM and SPYM vs SPY.
- **Shares can't be converted between symbols without selling.** A clone block
  stays a clone block forever.

#### Cadence input

> "I may be able to do monthlies or bi-weeklies if I can get a little better premium."

**Proposal:** call cadence per symbol: `WEEKLY | BIWEEKLY | MONTHLY`, advisory, and
chosen by **net juice per week after estimated spread cost**:

```
net_juice_wk = (extrinsic − est_round_trip_spread_cost) × 7 / DTE
```

- **This reuses existing normalization.** `roll_advisor.juice_per_week`
  (`roll_advisor.py:91`) is already `(extrinsic/spot) × (7/dte)`, so cadences compare
  on the same 7-calendar-day base as §10.
- **It adds a spread-cost term.** Thin clone chains are where longer cadences can win.

**Code that assumes weekly today,** to be parameterized in INDEX mode only:
- the `no_weeklies` veto (`scan_verdict.py:161`)
- `ROLL_SCHEDULED_WEEKLY` / `+7` roll DTE (`recommendation_engine.py:574`, `:716-729`)
- the juice-capacity 7-day model option (`account_gate.py:93`, `config.py:1216`)
- `WEEKLY_MIN_COMPARISON_DTE` (`config.py:1103`)

The legacy weekly path stays byte-identical.

**Freedom math.** `conservative_monthly_passive` uses per-week juice at the symbol's
chosen cadence × 365/7/12.

#### Rally plan input

Travis asked what the plan should be when shares jump. The answer refines Step 5's
rally rule:

1. **Prevention.**
   - Optional partial coverage: leave some blocks without calls, or write them further
     OTM. This is the existing TRAVIS_EXTENSION regime → coverage % mapping.
   - Avoid strikes so deep ITM that extrinsic is near zero.
2. **Default response:** roll out in time (same or slightly higher strike) for a net
   credit.
3. **Ladder up:** raise the strike a step at a time, only as credits allow. Don't chase
   the full move in one roll.
4. **Debits:** pay them only from `rollup_reserve`. Proposed: **never from
   contributions**, which stay dedicated to new blocks.
5. **Escalate** to Travis when no credit or in-reserve roll exists. The
   ex-dividend-eve assignment risk is covered by the ex-div guard.

#### Strike-depth input: OTM in strength, ITM in weakness

> "When things start to get strength then we can go OTM, but when conditions worsen
> we can go ITM."

**What exists.** `config.STRIKE_TABLE` (`config.py:1038-1042`) is **ITM-only**. Its
shallowest cell is ATM (green/aggressive `(0.0, 0.00)`). It also conflicts with the
documented HARD_CFM_RULE 1.5×/2.0× ATR multiples (`config.py:1046-1066`), which drive
the roll dialog only (`strike_policy.py:68`). **Nothing can produce an OTM strike
today.**

**Proposal** (TRAVIS_EXTENSION, advisory, shadow first): a separate `INDEX_STRIKE_TABLE`
used only in INDEX mode. `STRIKE_TABLE` and the HARD_CFM_RULE multiples stay
untouched for legacy.

| Strength | Proposed strike (PROPOSED_DEFAULT) |
|---|---|
| Strong | OTM: spot + 0.5×ATR |
| Neutral | ATM to slightly ITM: spot − 0.5×ATR |
| Weak | ITM: spot − 1.0×ATR, never below cost basis (strike floor) |

- **Strength signal — DECIDED by Travis:** the existing RED / YELLOW / GREEN market
  regime (`screening.regime`, dwell-adjusted published light, `screening.py:264-303`).
  This turns on Step 5's regime → strike-depth mapping (TRAVIS_EXTENSION, advisory)
  for INDEX mode: GREEN → OTM, YELLOW → ATM/slightly ITM, RED → ITM (cost-basis
  floor). Regime still **never blocks** share buys or call writing in INDEX mode; it
  only sets depth. Per-fund lights (`stock_lights`) remain a possible later
  refinement (e.g. IWM weak while SPY is GREEN), shown as information only.
- **Hysteresis:** depth changes only at a scheduled roll, after a dwell
  (e.g. 3 closes, like `GENIUS_YELLOW_DWELL_DAYS`, `config.py:206`), and outside the
  0.25×ATR deadband (`config.py:1085`).
- **Transitions:**
  - Weak → strong (ITM → OTM) is a roll-up, i.e. a debit. It follows the rally plan:
    ladder up, debits from `rollup_reserve` only.
  - Strong → weak (OTM → ITM) is a roll-down. The intrinsic in that credit goes to
    `rollup_reserve`, never to income or block funding (Martingale guard).

#### Caps and auto-roll formula input (2026-11-30)

- **Caps — decided:** "There is no cap for the indexes, but have a reserve for
  managing positions." In INDEX mode, `MAX_CFM_POSITIONS`,
  `MAX_POSITIONS_PER_SECTOR`, `PER_POSITION_CAP_USD`, `MAX_DEPLOYED_CAPITAL` and
  `SHARE_CAP` are **bypassed** (constants untouched; legacy keeps them). They are
  replaced by:
  1. Share buys may never spend the position-management reserve.
  2. No margin.
- **Auto-debit — Travis wants a formula, not a decision at the time.** Proposed
  (PROPOSED_DEFAULT values):

  ```
  allowed_debit(block) = min( reserve_share(block),
                              PAYBACK_WEEKS × typical_weekly_premium(block),
                              weekly_cap_remaining )
      reserve_share(block)  = reserve × block_value / Σ covered block_value
      PAYBACK_WEEKS         = 4      (≈ a month of that block's own premium)
      weekly_cap            = 25% of the reserve per week

  roll choice = the HIGHEST strike (up to the light's target strike) and an
                expiration ≤ MAX_ROLL_OUT_WEEKS (6) whose net cost ≤ allowed_debit
                (a credit always qualifies); ties → best premium/week after spread.
  if none qualifies → cheapest roll that avoids assignment within the reserve;
                      else hold + notify (ex-div guard still applies).
  ```

  - **One rule replaces the card:** it climbs as high as the budget allows and
    ladders up again next roll.
  - **The reserve:** a target of `RESERVE_TARGET_PCT` (2%) of each covered block's
    value. It is filled first by roll-down intrinsic (derived). Topping up from
    contributions is pending Travis (Q24).

#### Accumulation path input (2026-11-30)

> "Start low to acquire to get some cashflow, but then build to different ETF
> indexes as I get enough for a lot to do calls."

**Conflict found.** The executor refuses any `buy_shares` that isn't a whole
multiple of 100 (`executor.py:3048-3052`, HARD_CFM_RULE "100-share atomic lots …
sub-lot fragment … permanently uncoverable"). Partial-block buying (e.g. 12 SPYM
shares per paycheck) is impossible today.

- The rule's premise was a single-stock trade that might never reach 100 shares.
- In INDEX mode a fragment is an *in-progress block* that contributions complete.
- Proposal: in INDEX mode, accept any whole-share `buy_shares`.
- The 100-share rule moves to where it belongs: calls are only ever written
  against complete blocks (the coverage invariant), and sub-100 shares earn
  dividends only.
- This needs Travis's sign-off because it relaxes a HARD_CFM_RULE in INDEX mode (Q25).

**Allocation, reshaped.** "Cheapest block first, then broaden," one block at a
time:
1. **Starter:** the cheapest fund's first block (likely SPYM).
2. **Each next block** goes to the fund most **underweight vs Travis's target mix**
   (e.g. S&P 40 / Nasdaq 30 / Russell 30, TRAVIS_EXTENSION). Among that index's
   funds, use the core fund once its block is affordable within N paychecks,
   else the clone.
3. **Never split a paycheck across funds.** Splitting delays every block.

This replaces Step 6's fixed starter → 2×SPY → rotation sequence (Q26).

#### Coverage in rallies (Travis asked, 2026-11-30)

**Key point.** With "never sell", the call's downside cushion has no value to
Travis. The only trade is **premium collected vs roll-up debits paid** (reserve,
then contributions) when price runs through the strike. So leaving some blocks
uncovered in a strong uptrend is a cash-flow question, not a risk question.

**Proposed coverage rule** (PROPOSED_DEFAULT, **shadow first**):
1. **Premium floor:** skip writing a call when the light-depth premium is below
   `COVERAGE_MIN_PREMIUM_WK_PCT` (0.10% of block value per week). It isn't worth
   the cap.
2. **Strong-uptrend partial coverage:** for a fund with ≥ 2 blocks, cover
   `COVERAGE_STRONG_TREND_PCT` (50%) of its blocks (rounded down) while the light is
   GREEN and the trend is strong: close > rising 20-DMA and 4-week gain ≥ 2 × ATR%.
   One-block funds stay covered at GREEN (OTM) depth.
3. **Back to full coverage** when the light turns YELLOW/RED or the trend test fails.
   Changes apply only at scheduled rolls; open calls are never bought back just to
   uncover.

**Shadow metric before it gains authority:** a weekly **"cap cost"** per block:

```
cap_cost = roll-up cost incurred (or upside given away) − premium collected
```

It is tracked for covered blocks and for the counterfactual "uncovered". After
~3 months, compare cumulative cap cost by light / trend state. Doing nothing never
sells, so the rule only ever decides whether to *write* a call.

#### Questions added

17. **Returns denominator:** cost basis (yield on cost: rises as you hold) or market
    value (current yield), or both?
18. **TQQQ:** exclude it from the index strategy (recommended: 3× daily leverage can
    lose ~80%+ and decays in choppy markets, which breaks "never sell / no breakers"),
    or run it as a capped side sleeve under legacy rules with its income
    haircut/excluded from the freedom number?
19. **Roll-up debits:** paid only from `rollup_reserve` (recommended), or may
    contributions or realized juice also fund them?
20. ~~Strength signal~~ — **answered:** RED/YELLOW/GREEN regime sets ITM vs OTM.
22. *(Account type answered 2026-11-30: **taxable brokerage, for now**, so the
    gross-up applies. The rate stays an editable estimate on the Fund Deck settings
    (default 25%).)*
    *(Travis unsure. Proposal: a labelled placeholder blended rate (25%), editable;
    calibrate from last year's return (total tax ÷ total income) or a tax pro.
    Key unknown: **account type**. In a Roth/traditional IRA the gross-up differs or
    vanishes. Tax nuance for the pro: deep-ITM covered calls can be "unqualified
    covered calls" that suspend the shares' holding period, which can turn qualified
    dividends non-qualified. RED → ITM depth makes this relevant.)*
    **Tax rate(s):** effective rate for call income and for qualified dividends
    (or one blended rate) used to gross up the $67k after-tax target.
23. ~~Routine rolls~~ — **answered:** "I want this to manage the calls for me."
    This **amends the prompt's DO-NOT "Do NOT auto-execute any trade, roll, or
    purchase"** for **short calls only**. Proposed boundary, pending Travis's
    confirmation:

    - **Automatic (via the existing autopilot path):**
      - Credit rolls inside the rules: regime depth table, strike floor, cadence
        pick, ex-div guard.
      - Writing the first call on a newly completed block.
      - Path: `recommendation_runner.py:757-839`, autopilot switch, per-trigger grants.
    - **Card to Travis (never automatic):**
      - any debit roll;
      - a strike floor bind;
      - rally case (c);
      - a spread too wide on a thin chain (`spread_monitor.py`);
      - anything the reconciliation freeze halts (`recommendation_runner.py:595-609`).
    - **Never automatic:** share buys (accumulation stays Travis's call) and any
      exit or share sale. The breaker auto-exit is structurally off in INDEX mode.
    - **Refinement (Travis):** "when I am at work … manage the calls where it can
      roll to collect premium or if the premium gets too expensive." So rally /
      expensive-call rolls are also automatic, within caps:
      1. Roll out in time (same or higher strike) for a credit.
      2. Roll up-and-out for a **debit funded only from `rollup_reserve`**, capped
         by `AUTO_ROLL_MAX_DEBIT_PER_BLOCK` and `AUTO_ROLL_MAX_DEBIT_PER_WEEK`
         (TRAVIS_EXTENSION, values TBD). The reserve can never go negative.
      3. Beyond the caps → push + card. If there is no reply by an assignment
         deadline (expiry day, or the ex-div eve), apply Travis's chosen fallback.
         Proposed: the cheapest roll that avoids assignment, since "never sell" wins.
         The fallback is a setting, and it can be "do nothing".
      - **Execution hygiene:**
        - turn on the time-of-day settle gate for automatic orders
          (`execution_gate.py`, `CFM_MARKET_SETTLE_GATE`, currently off);
        - use limit orders with a bounded price walk (`order_pricing.py`);
        - an unfilled order goes to a card.
    - **Rollout:**
      - dry-run first (log the would-be order, place nothing) for a calibration
        window;
      - then live behind `CFM_LIVE_TRADING` and the autopilot master switch, which
        remains as the off switch;
      - a push notification after every automatic action.
24. *(Answered 2026-11-30: **reserve first.** Each contribution tops the
    position-management reserve up to its target before any of it buys shares.
    Roll-down intrinsic still flows in automatically. Ledger: a
    `contribution` split into a reserve top-up + deployable remainder, derived,
    never hand-entered.)*
    **Reserve top-up:** when roll-downs haven't built the reserve to its 2%-per-block
    target, should contributions top it up before buying shares, or should it fill
    only from roll-down intrinsic?
25. ~~Partial-block buys~~ — **answered (2026-11-30): yes in INDEX mode**, with the
    buy ticket's **default quantity = 1 lot (100 shares)**. Any whole-share quantity is
    accepted. Calls are only ever written on complete blocks. Legacy keeps the
    round-lot rule (`executor.py:3048-3052`) byte-identical.
26. *(Answered 2026-11-30: **cashflow-only for now.** Each new block goes to the
    deck fund with the best conservative income per dollar (Step 6
    `JUICE_PER_DOLLAR`, dividends included). A target mix stays an optional later
    setting.)*
    **Target mix:** Travis is unsure, and asked whether it matters given overlap.
    - S&P 500 vs Nasdaq-100 overlap heavily: the Nasdaq-100 names are mostly S&P 500
      members and a large share of its weight. So that split is mostly a **tech
      tilt**, not diversification.
    - The Russell 2000 (small caps) has essentially **no** overlap with either. It is
      the only real diversifier.
    - Proposed default: S&P 50 / Nasdaq 25 / Russell 25, editable. Alternative: a
      "cashflow-only" mode, where the next block goes to the best income per dollar.
27. **Swap (consolidation) what-if.** Travis asked for a way to tell whether moving,
    e.g., SPYM → SPY, or one index → another, is better or worse for cash flow. This
    **conflicts with "never sell"** (DO-NOT: "Do NOT recommend selling shares in
    INDEX mode under any condition"). Proposal:
    - a Travis-initiated, read-only **calculator**, never a recommendation or card;
    - it always shows the **no-sale alternative** (keep the shares, send new money to
      the target fund) beside the swap.
    Metric:

    ```
    income_gain/mo = typical_income/mo(target, $ after costs) − typical_income/mo(source, $)
                     (conservative medians, each fund at its own cadence, net of spread)
    one_time_cost  = tax on gain (holding period → LT or ST rate)
                     + est. spreads/fees + buyback of any open calls on the shares sold
                     + leftover-cash drag (fragments that don't make a whole target lot)
    breakeven_months = one_time_cost / income_gain   (∞ if gain ≤ 0 → "worse")
    plus: Δ blocks-to-freedom, Δ freedom gauge, Δ index exposure (same index or a shift)
    ```

    Open: whether Travis wants a manual consolidation exception to "never sell" at all.
    **Follow-up (2026-11-30):** Travis asked for a *clean* way to move to a better-
    cash-flow ETF. Proposed "block swap" (manual, Travis-initiated, never automatic):

    1. **Timing:** at the old block's roll point (little extrinsic left to buy back),
       in regular hours (settle gate), not across an ex-dividend date.
    2. **Ticket 1:** `unwind_covered` on the old block. Calls + shares go as ONE net
       order (`executor._covered`, `schwab_api.build_covered_order`), never naked.
    3. **Ticket 2:** `buy_write` on the new ETF. Shares + first call go as ONE net
       order. Leftover proceeds become the next block's partial shares.
    4. **Ledger:** both tickets share a new `swap_group_id`. The buy's
       `funding_source = "swap_proceeds"` (share proceeds, not intrinsic, so the
       Martingale guard holds). The game shows "moved 1 SPYM block → IWM".
    5. **Tax helper (taxable):**
       - choose lots at Schwab (specific-lot ID: long-term or loss lots first);
       - warn on **wash-sale** risk when a loss is sold into a same-index fund within
         30 days (SPYM → SPY are the same index *and* the same issuer — ask a tax
         pro). A cross-index move (S&P → Russell) is not "substantially identical".

    **Decided (2026-11-30):**
    - **Selling is manual only.** Only Travis can sell shares, never automatically and
      never via a card or alert. This resolves Q16: the manual exit stays, Travis-
      initiated; the breaker auto-exit is structurally off in INDEX mode.
    - **The Fund Deck shows a quiet "swap opportunity" line** (information only) when
      ALL of these hold:
      1. **Tax-light shares:** the shares to sell are either held **≥ 1 year**
         (long-term) or **at a loss** (price < that lot's cost).
      2. **Proceeds buy ≥ 1 full lot** (100 shares) of the target fund.
      3. **Cash flow improves:** income gain > 0 and breakeven ≤ `SWAP_BREAKEVEN_MONTHS`
         (PROPOSED_DEFAULT 12).
      4. **No call left uncovered:** only whole covered blocks (via `unwind_covered`)
         or shares with no call on them may be sold.
      5. **Wash-sale guard (loss sales):**
         - the target must be a **different index** (S&P → Russell, not SPYM → SPY);
         - **no buys of the source fund in the 30 days before**, and it warns that
           the 30 days after are blocked too, which pauses that fund's contributions.
    - **Prerequisite: per-lot tax tracking.** Derive lots (date, qty, price) from
      `buy_shares` / `put_assigned` executions. The app's weighted-average basis
      (`executor.py:5780`) cannot answer "held ≥ 1 year" or "this lot is at a loss".
      Travis selects those lots at Schwab (specific-lot ID). This resolves Q7: per-lot
      FIFO tracking is needed.
    - **Caveat:** deep-ITM calls ("unqualified covered calls") can pause the 1-year
      holding clock. Lots that carried RED-depth ITM calls get flagged "confirm with
      a tax pro".
    - **New setting:** a long-term capital-gains rate (estimate, default 15%), beside
      the existing income-tax estimate.
    - **Amended (2026-11-30): swap opportunities may also be a card + push alert.**
      This **amends the prompt's DO-NOT "Do NOT recommend selling shares in INDEX
      mode under any condition"**, for this case only: an eligible swap (all five
      rules above).
      - The card is informational with a "Review swap" action that opens the two
        prefilled tickets (`unwind_covered` + `buy_write`). **Nothing sells without
        Travis's tap.**
      - Never part of autopilot or any grant.
      - Alerted once per opportunity (dedupe on source lots + target), not daily.
      - No other sell recommendation exists in INDEX mode.
    - **Built (2026-11-30): the Fund Deck's swap line** (`swap_opportunities.py`,
      read-only, tested). It adds per-purchase tax lots replayed from the log
      (FIFO for past sales) and settings for the LT rate and the payback limit.
      The card + push alert ship with the Phase 1 game layer (Step 7/8).
    - **Wash-sale partners (Travis asked).** Only *loss* sales need them; gains are
      never wash sales. Each color set can carry a **partner fund on a different
      index** as the loss-swap destination. Candidates to load onto the deck (option
      liquidity unverified; mostly cheap share prices):
      - S&P 500 → SCHX (DJ US Large-Cap), VTI / ITOT / SCHB (total market),
        IWB (Russell 1000)
      - Nasdaq-100 → SCHG (DJ US Large-Cap Growth), VUG (CRSP Growth),
        IWF (Russell 1000 Growth)
      - Russell 2000 → SCHA (DJ US Small-Cap), IJR / SPSM (S&P SmallCap 600),
        VB (CRSP Small)
      - Caveats: "substantially identical" is not IRS-defined (tax pro). The wash
        window counts buys in **every** account, IRAs included, and **dividend
        reinvestment**, so DRIP must be off on a fund being loss-swapped.
28. ~~Coverage rule~~ — **answered (2026-11-30): accepted.** The 0.10%/wk premium
    floor, plus 50% coverage in strong GREEN uptrends, measured in shadow first.
21. **Depth values:** accept the proposed OTM +0.5×ATR / ATM−0.5×ATR / ITM −1.0×ATR
    defaults, or give your own?

---

**HARD STOP.** Phase 0 is complete. No Phase 1 code will be written until Travis
approves this audit and answers the questions above.


---

## Phase 1 progress

**Approved by Travis 2026-11-30.** Steps land in order, each with tests.

- **Step 1 — strategy mode: DONE.**
  - `strategy_mode.py`: per-book `SINGLE_STOCK_LEGACY` (default) /
    `INDEX_ACCUMULATION`, with `/api/strategy-mode` and a Settings switch.
  - **Never evaluated in INDEX mode:**
    - the engine's kill switch, circuit breaker, whipsaw, delta-coverage EXIT,
      planned-exit DTE and juice-hurdle rules (with a hard assert if an EXIT ever
      appears);
    - single-stock ENTER recommendations;
    - the breaker auto-exit;
    - the kill-switch / whipsaw / breaker / juice-inadequate alerts;
    - the Level 5 entry gate, replaced by `index_entry_gate` (whole shares, partial
      blocks allowed, buy-writes in whole blocks, no margin above the reserve);
    - the RED "management only" chain lock.
  - **Legacy:** the full suite is unchanged (XLK / GDDY-stand-in / SPCX green).
  - **New tests:** `test_strategy_mode.py`, including the −20% / below-200-DMA
    zero-exit fixture with every exit rule booby-trapped.
- **Step 2 — ledger events: DONE.**
  - `index_ledger.py` + `/api/index/*`. New append-only events:
    - `contribution` — never income;
    - `doodad_logged` — display only; a test pins that no income, payout, P/L or
      contribution figure moves;
    - `index_entry_reversal` — a compensating undo, nothing edited in place.
  - Ledger totals by ISO week / month via `bucket_datetime`.
  - `buy_shares` / `buy_write` in INDEX mode carry a `funding_source`
    (contribution | extrinsic | dividend | swap_proceeds | reserve_excess, default
    contribution). **Martingale guard:** intrinsic / roll-credit / reserve sources
    raise `MartingaleGuard`, and nothing is booked. `reserve_excess` is refused
    until Step 4 derives one.
  - Dividends reuse `dividend_income`, and `SHARES_BOUGHT` reuses `buy_shares` (no
    duplicate types).
  - UI:
    - a Contributions panel on the Fund Deck (log / undo);
    - the order ticket in INDEX mode counts shares (partial blocks, 100 = one
      block) and asks "Paid from", with no circuit-breaker line;
    - the account-gate preview shows the index checks.
  - The reserve-first split of each contribution is derived in Step 4.
- **Step 3 — derived block metrics (shadow): DONE.**
  - `index_metrics.py` + `/api/index/metrics`, shown in an "Index blocks" card on
    the Calibration tab (violet SHADOW · NO AUTHORITY). It is derived on read and
    never persisted.
  - **Per deck fund:**
    - blocks, plus shares and dollars to the next block at the latest quote;
    - conservative weekly calls per block — the realized median over the fund's
      own call cycle once it has 20 weeks in the call program (weeks before its
      first call don't count), **never above the model** (no optimistic input),
      else the labelled model;
    - dividends per block: booked trailing-12-month once a year exists, else the
      quoted yield;
    - monthly per block at ×365/7/12.
  - **Book-wide:**
    - conservative monthly passive (whole blocks only);
    - weekly realized extrinsic (this week, 8-week average, per block);
    - 8-week inflow (realized extrinsic + dividends + contributions; doodads
      excluded);
    - the next-block target (cashflow-only: best income per dollar, deck funds
      only) with runner-up and ETA;
    - the freedom gauge vs the grossed-up $67k after-tax target, plus blocks to
      freedom.
  - Non-deck holdings are listed, never counted.
  - **Rollout:** ~14 days in shadow for Travis to compare against Schwab before
    Steps 4–6 / the game UI rely on it.
- **Step 4 — roll-up reserve and credit split: DONE.**
  - `rollup_reserve.py` + `/api/index/reserve`, plus a reserve panel on the
    Calibration "Index blocks" card. Replayed from the log in date order; never
    entered or stored.
  - **Roll credit split:** each `roll_id` pair is split by the change in intrinsic
    between the legs at their own stock prices.
    - Roll-down intrinsic goes into the reserve (spec fixture: 95→75 @ 80 puts
      $500 in, $110 of extrinsic is deployable, and exposure is $2,000 per block).
    - Roll-up intrinsic is paid out of it.
    - An overdrawn reserve is shown, not hidden.
  - **Exposure:** per open call, (highest strike in its roll chain − current
    strike) × contracts × 100.
  - **Reserve-first contributions:** each paycheck first tops the reserve up to 2%
    of covered block value (last stock price on the log). The weekly inflow and
    ETA count only the remainder.
  - **Excess:** reserve − max(exposure, target), released only if it held at the
    last 2 Friday closes and now. Shares bought with `reserve_excess` draw it down,
    and the funding-source check caps it at the released amount.
  - The index gate's no-margin check now subtracts the real reserve from cash.
  - **Open choice:** the target counts every covered block, legacy single stocks
    included.
- **Step 5 — index roll rules (advisory / shadow) + coverage invariant: DONE.**
  - **Coverage invariant (ENFORCED in INDEX mode):** `executor._enforce_index_coverage`
    refuses a `sell_short` beyond the fund's whole blocks, and a `sell_shares`
    that would leave an open call without 100 shares. It counts from the log
    (`owned_shares` + `replay_short_calls`), same symbol only, so 100 SPYM + 0 SPY
    means no SPY call. There is no override. Legacy is unchanged.
  - **`index_roll_rules.py` + `/api/index/roll-advice`** — a "Call management
    (index rules)" card on Calibration, ADVISORY · SHADOW. Not imported by any
    decision path (test-pinned). Per open deck-fund call:
    - depth from the light (GREEN +0.5 ATR, YELLOW −0.5, RED −1.0) with the
      0.25 ATR deadband;
    - the strike floor at cost basis (weighted average of the open lots). It cuts
      off roll-downs below basis and **never** turns one into a roll-up: a call
      already under the floor rolls out in time at its own strike;
    - due when ≥ 80% of its time value is captured, at expiry, or on the ex-div
      guard;
    - budget = min(reserve share, 4 × weekly premium per block, 25% of the
      reserve per week less this week's roll-ups);
    - ladder: the highest strike ≤ target, out to 6 weeks, whose net fits the
      budget — (a) credit, (b) reserve debit, (c) escalate with the cheapest
      assignment-avoiding fallback;
    - premium floor 0.10%/wk → "let it go";
    - ex-div guard: ≤ 3 trading days and time value < dividend;
    - strong-GREEN-uptrend half coverage (2+ blocks).
  - Floor binds and escalations are appended once per day per leg to
    `DATA_DIR/index_roll_binds.jsonl` for review.
  - Cap-cost shadow (upside given away − time value earned, by light at writing).
  - Premiums are model (BSM at realized vol). The live autopilot is untouched
    until these rules graduate.
- **Step 6 — block allocation (advisory): DONE.**
  - `index_allocation.py`, settings per book (`state.metadata.index_allocation`,
    `/api/index/allocation/settings`). It feeds `index_metrics` so there is
    exactly one next-block picker.
  - **Stages:**
    1. **Starter** — `starter_blocks` (default 1) of `starter_fund`. While
       Travis hasn't chosen, it suggests the cheapest block, labelled.
    2. **Core** — optional `core_fund` / `core_blocks`, OFF by default
       (cashflow-only decision).
    3. **Rotation** — `CASHFLOW` (default: conservative monthly income per block,
       calls + dividends, per dollar) or `DISCOUNT` (% below the 50/200-DMA).
  - **One block at a time:** a fund with a block in progress keeps new money until
    it is complete, so there is no target flip-flop and no scattered partials.
  - Shows target, stage, reason, runner-up and ranking.
  - **Deals feed:** deck funds ≥ 10% below their 30-day average.
  - Never sells; cycling happens only through where new money goes.
  - **UI:** stage badge, reason, deals and an "Allocation settings" form on the
    Calibration "Index blocks" card.
- **Step 7 — the game screen: DONE.**
  - A new **Freedom** tab (`FreedomGame.jsx`, `/api/index/game` → `game.view`). An
    account in INDEX mode opens on it; a legacy account sees a hint banner.
  - **Freedom gauge:** conservative passive vs the grossed-up target, with
    half-nut / freedom / quit-safe markers and "N of M blocks".
  - **Your turn — decision cards:** accumulate (cash above the reserve → shares of
    the next-block target, capped at what finishes the block), deal, roll (from the
    index rules: roll / let it go / your call, ex-div urgent), swap (manual sell
    only), light change, celebrate.
    - Each card only OPENS an existing flow (order ticket, Positions roll, Fund
      Deck). Nothing acts.
  - Next block (progress, ETA, stage/reason).
  - Financial statement (calls + dividends, target, gap, blocks as assets).
  - Block cards: per block — fund, conservative $/mo, the call on it, cost basis.
  - **Income statement** (`index_income.py`, Step 3b): weekly and monthly realized
    calls (net of intrinsic covered) + dividends, contributions shown but never
    income, with yield on cost and yield on market value (both annualized).
  - Deals feed; doodads with "pushed the next block back ~N days".
  - **Achievements** (`index_achievements.py`), replayed from the log every read,
    never stored, so a `txn_correction` revokes them (test-pinned):
    - first block, each block, first block per fund;
    - half-nut / quit-safe month reached;
    - streaks (credit-roll weeks, weeks without a reserve draw);
    - **Out of the Rat Race:** conservative passive ≥ target at 3 consecutive
      completed month-ends. 2 months doesn't unlock it, 3 does, a dip resets it,
      and the month in progress never counts.
  - A collapsed "More": account value, light, reserve, cash, other holdings.
- **Step 8 — alerts: DONE.**
  - `index_alerts.py` builds candidates; `alerts.check_index_game` (index mode only)
    feeds them through the existing pipeline: per-type on/off settings, fingerprint
    de-dup (one push per condition), auto-resolve, log, notifier.
  - **New types:** INDEX_ROLL_DUE, INDEX_EXDIV_RISK (HIGH), INDEX_STRIKE_FLOOR,
    INDEX_ROLL_ESCALATION (HIGH), INDEX_BLOCK_COMPLETE, INDEX_ACHIEVEMENT,
    INDEX_SWAP_OPPORTUNITY.
  - **Deep links:** roll-type alerts open the roll on Positions; blocks and
    achievements open Freedom; swaps open the Fund Deck.
  - **No alert ever triggers an execution:** `index_alerts` imports no execution
    path (test-pinned), and a test booby-traps the executor through a full
    `alerts.run`.
  - `alerts.py` still imports none of the zero-authority modules directly.

## Phase 1 status — all 8 steps landed (2026-11-30)

What still gates "live":
1. **Shadow review (~14 days):** compare the Calibration "Index blocks" numbers
   with Schwab statements.
2. **Graduating the index roll rules into autopilot** — they are advisory today;
   the existing autopilot still rolls by the legacy table — is a reviewed code
   change, per Travis's auto-management + budget decisions.
3. **Open inputs:** the starter fund, the contribution per paycheck, the tax rate,
   and whether the reserve covers non-index covered blocks.

## Gamification pass (Travis: "more like a mobile game", 2026-11-30)

`index_progression.py` (replayed from the log every read, never stored, zero
authority) plus `GameBits.jsx` on the Freedom tab.

- **XP and levels:** 250·L·(L+1) XP per level. Titles: Paycheck Player → Block
  Builder → Income Engineer → Cashflow Captain → Freedom Seeker → Free Agent.
- **XP sources:**
  - blocks (+500; +250 for the first block in a fund);
  - contributions (+1 per $10);
  - index-fund call income (+1 per $1);
  - dividends (+2 per $1);
  - credit rolls (+25);
  - weeks without a reserve draw (+10);
  - milestones;
  - weekly-quest bonuses.
- **Never rewarded:** selling, swaps, trade count, roll-up debits (test-pinned).
  Only deck (index) funds count, so legacy single-stock income doesn't level you up.
- **Weekly quests:** Payday (only in weeks holding the 15th or month-end), Builder,
  Collector, Steady hands. Past weeks' completions become bonus XP.
- **Badges:** 21, with locked progress — blocks 1/5/10/25/50, the index trifecta
  (S&P + Nasdaq + Russell), dividends, call income, freedom % (best reached),
  credit streaks, Rat Race.
- **UI:** player card (level, XP bar, chips, next-block and freedom rings), quests,
  badge grid, a confetti + "Level up!" / "Badge unlocked" pop-up, and a floating
  "Your turn" button on phones.
  - The pop-up plays once per new unlock per device; that "already seen" memory is
    browser-only (a per-viewer convenience). The first visit sets a baseline
    without confetti.
  - Respects reduced-motion.
- **Board path** (`game.board`, `BoardPath` in `GameBits.jsx`): a winding track from
  the Rat Race to Freedom with one space per block needed (owned + blocks to
  freedom, capped at 150).
  - Owned spaces are the blocks held now, in completion order, in their fund
    group's color.
  - The player token (your level) sits on the block in progress, which fills with
    its shares.
  - Future spaces assume the next-block fund at today's conservative per-block
    income.
  - 🚩 / 🏁 flags mark where half-nut, quit-safe and the freedom number are
    crossed.
  - Rows snake back and forth: 5 per row on phones, 10 on desktop.
- **Board special spaces (2026-12-01):**
  - 💵 **Payday** on every 3rd block — +150 XP if a contribution was logged in
    the 14 days up to that block's completion.
  - 🪙 **Dividend bonus** on every 5th block — +250 XP if an index fund paid a
    dividend in the 90 days up to it.
  - Otherwise the space is "missed" with no XP. Spaces ahead show what they're
    worth.
  - The rules live in `index_progression` (one source for the board and the XP);
    the bonuses are derived from the log like everything else.

## Paydays and bonuses (Travis, 2026-12-01)

- **Paydays are around the 15th and the 30th** (the last day in February); a payday
  on a weekend lands the Friday before (`index_progression.payday_dates`). The
  Payday quest uses those exact dates.
- **Two work bonuses a year:** contributions now have a `kind` — `paycheck`
  (default; older entries read as paychecks) or `bonus`.
  - Bonuses are kept **out of the regular inflow run-rate**, so the conservative
    next-block ETA is paycheck-pace only. They're shown separately, net of any
    reserve top-up they paid.
  - An optional, labelled **"with bonuses" ETA** appears when a typical bonus is
    entered (Fund Deck settings: bonuses per year = 2, typical bonus = blank).
  - **Game:** a "Bonus round" card (what's left after the reserve top-up, in
    shares of the next-block fund, and whether it finishes the block); +200 XP for
    putting a bonus to work (index shares bought within 14 days); "Bonus put to
    work" badges (1 and 4).

## Token hop + the Option Field (2026-12-01)

- **Token hop** (`BoardPath`):
  - When blocks were completed since this device last saw the board, the token
    walks forward one space at a time (550 ms per hop), each finished block pops
    into its fund color, and a "+N blocks!" chip shows.
  - Only the last-seen position is kept in the browser (a per-viewer
    convenience); the first visit just records it. Skipped under reduced motion.
- **The Option Field** (`game.option_field`, `OptionField`): one plot per block;
  its call is the crop, growing as its time value is captured.
  - 🌱 / 🌿 / 🌾 by % captured; 🌻 ready when the index rules say it's due;
    ❄️ frost for ex-dividend risk; ⛈️ storm when it's your call.
  - 🟫 resting for blocks the coverage rule leaves free in a strong GREEN
    uptrend; ➕ empty for a block with no call.
  - Shows this week's harvest (realized index-fund call income) and a harvest
    streak.
  - Tapping opens the roll on Positions, or the order ticket to plant a call —
    never a trade. Status comes only from the index rules; nothing new decides.

## Game shell (2026-12-01)

The Freedom tab is now a game screen rather than a page of cards:

- **HUD:** level badge, title and XP bar; chips for 💰 passive/mo, ▦ blocks of
  total, ◎ % free, 🔥 streak and 🏅 badges; a 📬 turn inbox with a count; and a
  ⛶ full-screen toggle.
- **Scenes** (tab bar at the bottom): 🗺 Board (home), 🌾 Farm (the Option Field,
  with a dot when crops are ready), 🎯 Quests (plus streaks / Rat Race), 🏅 Trophies
  (badges + achievements), 🏦 Bank (gauge, statement, next block, blocks, income
  statement, deals, doodads, account).
  - Each scene has its own color theme.
  - The last scene is remembered per browser.
- **📬 opens the decision cards** in a bottom sheet. A card's button closes the game
  and opens the real screen.
- **Full screen** hides the app's menus (Esc or ✕ to exit).

The numbers and rules are unchanged; this is layout only.

### Forecast — 🔮 Future scene (2026-12-01)

`backend/index_forecast.py` (pure, zero authority) plays a plan forward month by
month — paychecks + bonuses buy shares, the call reserve fills first, whole
blocks earn today's conservative income, income is reinvested after tax — and
runs the same plan without reinvesting so the gap is what compounding adds.
`/api/index/forecast` (GET = the book's numbers, POST `{inputs}` = what-if).
UI: the 🔮 Future scene in the game shell (inputs, milestone dates, passive-
income chart with/without reinvesting, year-by-year table). Labelled an estimate.

**Compounding speed (2026-12-01).** The forecast now shows how compounding speeds
up the game: months to buy one more block at year 1/5/10/… (with the "× faster"
figure; flat when not reinvesting), the ❄️ snowball point (first month the
reinvested after-tax income alone matches the average monthly contribution), and
a stacked bar per year of what bought shares — paychecks vs the blocks' income.

**Excitement + planning (2026-12-01).** Four additions to the 🔮 Future scene,
all planning only (zero authority, nothing touches the book's executions):
▶ *Play my future* (animated month-by-month run with the token racing Rat
race → Freedom, postcards popping, confetti at freedom); 📬 *Postcards from
future you* (`index_forecast.postcards` — next block, 10/25/50/100/250 blocks,
half-nut, snowball, quit-safe, freedom, a-block-a-month, double freedom);
🎯 *Pick your freedom date* (`needed_contribution` — bisection for the smallest
per-paycheck amount that reaches freedom by that month; `/api/index/forecast/goal`);
💾 *My plans* (up to 6 named what-if input sets in `state.metadata.forecast_plans`,
compared side by side with 🏆 on the fastest; `/api/index/forecast/plans`).

**Paycheck detection (2026-12-01).** Incoming Schwab cash (`ACH_RECEIPT`,
`CASH_RECEIPT`, `WIRE_IN`, `ELECTRONIC_FUND` — LIVE_VERIFY; `JOURNAL` excluded)
is recognized by the scheduled transaction ingestion and kept open in
`state.ingestion.deposit_proposals` until acted on. The Freedom inbox offers each
as Paycheck / Bonus / Not a contribution (guess from the paycheck setting or the
usual logged paycheck; a same-amount hand-logged contribution within 4 days is
flagged as a likely duplicate). A tap books the normal index_ledger contribution;
log or dismiss records the transaction id in the ingestion dedupe ledger. Never
auto-booked (NO_AUTO_REMEDIATION).

**Average dividend per fund (2026-12-02).** `dividend_history.py` pulls each
deck fund's real dividend history (Alpha Vantage `DIVIDENDS`, which covers ETFs;
LIVE_VERIFY on field names), cached a week, and averages the per-share payouts
over the last 3 FULL calendar years (the year in progress never counts). The
deed's dividend per block now prefers that average over the one-day quoted
yield; the metrics order is: your own booked dividends (after a year held) →
3-year average → quoted yield → unknown. Shown on the Fund Deck card and in the
Future split. Display/forecast only.

**Your pick for the next block (2026-12-02).** `index_allocation` gains
`chosen_fund`: set from any fund card ("⭐ Make this my next block") or the
compare table's star, it outranks every stage (starter, core, block in progress,
rotation) until cleared ("Back to automatic"). Validated against the deck;
advisory like the rest of allocation — it only names where new shares go. The
compare table adds calls %/yr, dividends %/yr, income return %/yr and the 1-year
price move, at each fund's tradeable cycle.

## CSP flywheel (2026-12-02)

Index mode's cash-secured-put strategy: get paid while waiting to buy an ETF;
if assigned, own the block at a discount. `csp_flywheel.py`, SUGGESTIONS ONLY.

Decisions (Travis, 2026-12-02): (1) the permanent log keeps assigned shares at
the STRIKE and premium as income (HARD_CFM_RULE); "adjusted cost basis = strike −
premiums (after commissions and buy-backs)" is a display figure per campaign;
(2) one contract per suggestion; (3) warn below 100 open interest; (4) ETF
ex-dates estimated from dividend history when the provider has none (labelled);
(5) lives on the Farm ("Seed bed").

Rules: next block's fund (⭐ pick or automatic); next weekly (1–10 DTE) by
default, monthly (3rd Friday, 14–45 DTE) optional, monthly-only funds use
monthly; strike at/below the price within 3%, |delta| closest to 0.45 inside
0.40–0.50, never above the price; cash required strike × 100 must fit above the
call reserve; light RED/YELLOW → sell a put, GREEN with no put open → buy shares;
spread warning over $0.10 or 10% of the premium; ex-dividend days with the
"assigned after the ex-date" note.

Tracking: campaigns = puts on one fund up to an assignment (flywheel-tagged, or
untagged puts on deck funds — Schwab adoptions carry no tag); per put premium,
commission, outcome; per campaign premium, fees, net, adjusted basis. Put events
gain optional `strategy` and `commission` fields (additive).

Forecast: "Buy blocks with puts" — cash builds to one contract, premium at the
fund's typical near-the-money weekly rate (yellow-light call yield at its
shortest cycle) for 100/assign% weeks (default 45% → ~2.2 weeks), then the block.
Compared against buying shares directly. The green-light rule is not modelled.

### CSP flywheel — the ladder, the price, and auto-roll (2026-12-02)

Decisions (Travis): entering stays manual; EXITS are automated. (1) at 80%
captured, roll to next week's put even on green ("roll anyway"); (2) re-entry
after a worthless expiry is manual, with a notification (index-mode wording on
the PUT_EXPIRY_ACTION page); (3) strike moved → the highest strike whose extra
collateral fits free cash inside today's ladder window, else close only;
(4) straight to automatic, no notify-first phase; (5) captured is measured
against the ASK. "We know we want the shares — get them at a discount with
CSPs": CSPs in every light, on a ladder that mirrors the covered calls (green
slightly ITM ≤3% above ~0.60 delta, yellow at/just below ~0.45, red below ≤5%
~0.35; never more than 3% above the price).

Recommended price: entry target = the mid (tick-rounded; $0.01 for SPY/QQQ/IWM
and under $3, else $0.05), floor = mid − ¼ spread (never below the bid), model
fair value from the chain's IV with a warning past 15%. Roll target = new mid −
old mid, floor = target − ½ the combined spread, never below a $0.05 credit.

Auto-roll (`csp_autoroll.py`, scheduler every minute, per account): gated by its
own grant (default off, confirm to enable) + Autopilot + live trading + index
mode + 9:45–15:45 ET. One order per put; durable record before the broker call;
step one tick toward the floor every 2 minutes, at most 3 steps, then cancel,
notify, cool down 15 minutes. A mid more than 15% from the model waits a cycle.
Fills book `put_closed` (reason `closed_profit_take`) + `put_opened` (mode live,
one roll id, the broker order id) via `executor.book_flywheel_profit_take`.

**Recommended buy price for the shares (2026-12-02).** "A price I'm happy to
pay", per fund, by the market light (`csp_flywheel.buy_price`): green ≈ today's
price (its 10-day average if lower); yellow = the lower of the 20-day average and
today − ½ ATR; red = the lower of the 50-day average and today − 1 ATR. It
DRIVES the put strike (decision 2): the put whose strike − premium (the cost if
assigned) is closest to the buy price without going over — inside the light's
delta band when possible, else anywhere in its window; if nothing gets under it,
the cheapest in the band, flagged. Auto-roll uses the day's buy price for the new
put (decision 3). Shown on the Seed bed, the Fund Deck card and the Forecast.

**Flywheel handoff: assignment → first covered call (2026-12-02).** When a put is
assigned the block joins the calls side with its put premium attached: the index
roll rules' strike floor now uses the ADJUSTED basis (weighted lot cost − the net
premium of the fund's assigned put campaigns, spread over the shares held), so a
call can never lock in a loss on shares the puts bought at a discount. Every block
without a call gets a FIRST-CALL suggestion (`index_roll_rules.first_call`): the
light's strike (green spot + ½ ATR, yellow − ½, red − 1 ATR), raised to the
adjusted-basis floor when it would sit below it, on the next weekly (monthly for
funds without weeklies) — model premium, advisory. Shown on the Farm's empty plot
("Plant: 504 call · 12-18 ≈ $252") and as a 📬 card for 14 days after the
assignment ("plant its first call", opening the ticket).

**Flywheel outcomes with fewer taps (2026-12-02).** `csp_outcomes.py`.
*Expired worthless* — recorded automatically (scheduler, every 30 min, per account)
only when every piece of evidence holds: the expiration has passed; a Schwab
holdings snapshot taken after that day's close (reconciliation, broker_ok) no
longer shows the put; Schwab's share count still matches the log; nothing
assignment-like on the transaction feed; the fund closed at/above the strike on
expiry. Otherwise the operator's "how did it end?" card stays. Booked through
`executor.book_flywheel_put_expired` (booking only — never the placement path,
even with put placement enabled), tagged `booked_by: auto_expiry`, and pushed.
Never in demo. *Assigned* — one tap: the Seed bed and the inbox show "Schwab shows
your IWM 498 put was assigned → Confirm"; `adopt_assignment` books put_assigned
and marks the transaction ingested (NO_AUTO_REMEDIATION kept: a human tap).

BUG FIXED: transaction ingestion recognized assignments and unrecognized put
activity but stored only counts in `ingestion.last`, so the PUT_ASSIGNED /
PUT_ACTIVITY_UNRECOGNIZED alerts never saw them. Both are now persisted
(assignments kept until adopted, like deposits).

**Flywheel scoreboard (2026-12-02).** `index_scoreboard.py`, the Farm's 🏁 panel —
display only, zero authority (in test_game's import guard). Each fund's shares are
numbered in arrival order (buys and assignments by date); every 100 is a BLOCK,
costed at what those shares cost (assigned at the strike) and complete on the day
its 100th share arrived; shares out (sold / called away) leave first-in-first-out.
Premium per block: an assigned campaign's net put premium rides on the shares it
delivered; each realized call (`close_short`, net of intrinsic covered — the
income statement's line) is split evenly across the fund's blocks held that day; a
still-running campaign is the next block's "head start". Shows % of each block
paid by premium, weeks to fill (first put → assignment), weeks between blocks
(average of the last 4 gaps), and FREE SHARES = all premium ÷ today's price.
Dividends are listed beside it, not counted as premium.

**Flywheel: more than one contract (2026-12-02).** Travis: "cash fits, with a
cap" and "one put, N contracts". The suggestion sizes to as many contracts as free
cash above the call reserve secures (strike × 100 each), capped by the operator's
max (`metadata.csp_flywheel_settings.max_contracts`, default 2, 1–10; the Seed
bed's − / + stepper, `POST /api/index/csp/settings`). All contracts sit on ONE put
— same strike and week, one order, one campaign. Auto-roll moves every contract
in one two-leg order (quantity n) and books both legs with n; a higher new strike
must fit free cash n times (extra strike ≤ free cash / (100 × n)), else the
lower-strike / close-only rules apply as before. "Log this put" takes the
contract count (defaults to the suggestion's). The first-call card asks for one
call per uncovered block. The forecast's CSP simulation already sold as many
contracts as the simulated cash covered.

**Flywheel shadow check (2026-12-02).** `csp_shadow.py`, `GET /api/index/csp/shadow`,
the Seed bed's 🔬 panel (violet NO AUTHORITY). Replays the fund's cached daily
history (~1 year; 60-bar warm-up, so ~40 weeks): the light for each past day is
recomputed from SPY with the app's own four-light rules + dwell; a put is sold
each week at the close on the next Friday expiration, strike by the variant's
target |delta| for that light (grid strikes, never > 3% ITM); prices are
Black–Scholes with IV = 20-day realized × 1.15 (no historical chains exist); every
leg pays $0.02/share slippage + $0.65/contract; capture is checked at daily
closes; rolls go to the week after the old expiration only for a ≥ $0.05 credit;
a close under the strike at expiry is an assignment. Variants: roll at 50/65/80
(live)/90 % or hold, on the light ladder; and the ladder vs flat 0.30/0.45/0.50 at
80%. RANKED by the result vs buying at the market — net premium minus what each
assignment paid above that day's price — because an ITM put's premium includes
intrinsic that comes back as a higher purchase price (ranking on premium alone
would always favour deeper strikes). Also shows the real puts' outcomes from the
log. Display only: CAPTURE_PCT and LADDER are untouched (a test pins them equal to
the shadow's "live" row); graduating a different rule is a reviewed change.
Caveats shown in the panel: small sample, model prices, daily vs per-minute checks.

**Flywheel early-assignment watch (2026-12-03).** `csp_flywheel.early_assignment`
(pure) + `csp_outcomes.early_watch` (scheduler, with the outcomes tick, weekdays
09:30–16:15 ET, per account). A put holder gains by exercising early when the put
is in the money and its remaining time value is worth less than the interest on
the strike cash received now: carry = strike × RISK_FREE_RATE × days left / 365.
Levels: time value ≤ max(carry, $0.05) → HIGH; ≤ max(2 × carry, $0.15) → WATCH;
else low. An ex-dividend date between today and expiration holds it LOW — the
dividend drop on the ex-date helps the holder's put, so they wait until after it
(this is the "puts are assigned after the ex-date" note, made concrete). Shown on
the open put in the Seed bed (live quote), as a 📬 card (urgent when high) from
the last scheduled read (`metadata.csp_early_watch`), and pushed ONCE per put when
it turns high. Warn only: early assignment still delivers the block with every
dollar of premium kept, and the no-defensive-put-roll rule stands — the message
is "the cash is set aside; confirm the assignment; plant the first call".

**Entry week: after Wednesday, next week (Travis, 2026-12-03).** "If I am entering a
new position with a put or a call and it's later than Wednesday, don't do the
weekly for that week — move on to the next week." One rule,
`market_calendar.entry_weekly_expiration(today)`: Monday–Wednesday → this week's
weekly (Thursday on a holiday week); Thursday–Sunday → next week's. Used by the
flywheel put suggestion (`csp_flywheel.choose_expiration`, weekly cadence — it now
takes the listed expiration on that date, never an earlier daily), the first-call
suggestion after an assignment (`index_roll_rules.first_call`; a Wednesday entry
previously jumped to next week), and, in index mode, the call ticket's default
week (`option_chain` flags `is_entry`; the full-week "juice comparison" week still
feeds the juice figures). Rolls (auto-roll, index roll advice) are not entries and
are unchanged. Single-stock mode keeps its own 5-session full-week rule.

**Calls: early assignment before an ex-dividend date (2026-12-03, flywheel next #1).**
The index roll rules already had an ex-dividend guard (≤ 3 trading days, time value
left < dividend → roll due, INDEX_EXDIV_RISK). Three gaps fixed:
1. It never saw index ETFs' dividends — `dividends.cached_dividend` is empty for
   IWM/SPY/QQQ. `index_roll_rules.dividend_for` now uses the provider's future
   ex-date when it has one, else the ex-date estimated from the fund's payout
   history (`csp_flywheel.estimate_next_ex_date`), with the last payment as the
   amount.
2. It compared TODAY's time value; the holder exercises on the EVE of the ex-date
   (`ex_eve`), so `exdiv_risk` projects the time value left then (`extrinsic_at`:
   the live time value scaled by the model's decay; only in-the-money calls whose
   ex-date falls inside their life). Due at ≤ 3 trading days (unchanged); a new
   WATCH stage at ≤ 7 trading days — INDEX_EXDIV_WATCH (MEDIUM), a non-urgent 📬
   card and "❄️ ex-div MM-DD ahead" on the Farm plot — so the roll can be planned.
3. The suggested roll is checked: `best_roll(ex_guard=(days to eve, dividend))`
   keeps only candidates still worth more than the dividend on the eve when any fit
   the budget; if none do, a flag says even the roll stays at risk (your call).
Also: `first_call` flags `ex_dividend_risk` when the suggested (in-the-money) first
call spans an ex-date with too little time value on the eve; the card and plot say
so. Advisory only, like the rest of the roll rules — nothing trades.

**One-tap put entry (2026-12-03, flywheel next #2).** Travis: "let's do a one tap
put entry … make sure that the entry gets logged automatically when the trade is
successful." The Seed bed's suggested put now has **Place at Schwab** (with a
contracts stepper up to what the suggestion sized). The tap is the authority —
nothing places on its own:
* `csp_entry.place` re-reads the suggestion (fresh chain) and refuses unless it is
  still "sell a put" on the SAME fund/strike/week (else 409 "the suggestion
  moved"), contracts ≤ the sized count, cash still secures it, the quote has a
  bid/ask and is within 15% of the model, the book is index mode + live + Schwab
  connected, it's 9:45–15:45 ET on a trading day, and no entry for that fund is
  already working. The record is saved before the broker call.
* Price: SELL_TO_OPEN limit at the mid; every 2 minutes unfilled it is cancelled
  and re-placed one tick lower, never below the floor (mid − ¼ spread, not under
  the bid), 3 steps at most; then cancelled with a push ("tap again to retry").
* **Logged automatically:** `csp_entry.run` (scheduler, every minute, every
  account; and each GET of /api/index/csp/entry from the open Seed bed) books
  every fill — whole or partial — at Schwab's execution price via
  `executor.book_flywheel_put_opened`: put_opened, mode live, strategy
  csp_flywheel, source csp_entry, broker_order_id + entry_id. A fill already
  booked under that order id is never booked again. A push confirms it.
* Cancel (operator): the part that filled first is still booked; nothing is
  re-placed. While an entry is working the manual "Log this put" form is hidden so
  the same put can't be booked twice. Doing it at Schwab by hand + logging stays
  available.
* Separate from the executor's CSP-entry route (and its
  CSP_ORDER_PLACEMENT_ENABLED flag), like auto-roll.

**The Farm as the action page (2026-12-03).** Travis: scoreboard at the top, then
"what is at each stage — how much cash do I have to move to a CSP … how many blocks
and CC I have going … highlight areas where I can take action." Order now:
🏁 scoreboard (tiles; the per-block list behind "See each block"), 🛞 Your flywheel
(the wheel, moved here from the Seed bed, plus one card per stage from
`game.flywheel_stages`: Cash — free above the call reserve and how many puts of
the next block's fund it secures at today's price, capped by the max-contracts
setting; Puts — open flywheel puts, cash held, premium; Blocks — owned per fund,
without a call, resting; Covered calls — working, due/ex-div/your-call, average
captured, this week's harvest), 🌱 Seed bed, 🌾 Option Field. A stage with
something to do (sell a put, confirm an assignment / early-assignment risk, first
calls, rolls) is amber with a ⚡ button and a dashed ring on the wheel; the button
only scrolls to the section that does it. Advisory; nothing trades from it.

**One-tap calls from the Farm (2026-12-03, flywheel next #1).** A 🌻 ready or ❄️ frost
plot now opens a roll sheet, an empty plot a first-call sheet (`call_ticket.py`,
GET /api/index/calls/ticket). The advice is model-priced, so the sheet resolves it on
the live chain: a roll buys back the open call at its mid and sells the advice's
choice at the listed expiration nearest its days-to-expiry (always later) and the
listed strike nearest its strike (ties up); a first call takes the suggested strike
snapped UP to a listed strike (it is floored at the adjusted basis), one contract per
block the coverage rule wants covered. Hold / pause / escalate / resting say why and
offer no order. On confirm the payload goes through /api/execute like any call
(`client_order_ref`, live re-pricing at the mids, every gate), and the existing
`order_status` / `settle_pending_orders` machinery books the fill — nothing to log by
hand. Growing and stormy plots still open the full ticket.

**Saturday recap (2026-12-03, flywheel next #2).** `index_recap.py`, display only.
Saturday from 9:00 ET (scheduler, per account, index mode, once per week — the stored
recap's week guards repeats) it pushes "Your week: $X premium, +N blocks" and keeps
the recap in metadata for a 📬 card through Monday. The week is the scoreboard cut at
the Friday that closed it minus the scoreboard cut at the Friday before (cut by the
scoreboard's own dates — an assignment on its assignment date): premium (puts net,
calls realized), blocks gained, % of each fund's held blocks paid by premium and the
change in points, free shares, and Monday's move (the flywheel Cash stage: sell N
puts, or how much more cash one contract needs). GET /api/index/recap (?fresh=1
builds it now).


**Puts on more than one fund (2026-12-03, flywheel next #3).** When the next block's
put is placeable (or already open), the cash left above the reserve goes to the other
deck funds: `csp_flywheel.more_puts` walks `fund_order` (next block's fund, then the
allocation ranking, then the rest of the deck), skips a fund with an open flywheel put
or an assignment waiting, skips a fund whose one contract (today's price × 100) no
longer fits, and builds each fund its OWN put on its own chain (`build_put`: same
ladder, buy price and limit as the next block's) sized to what is still free, capped
by the operator's max. At most 3 extra funds; chains are read only for funds that
fit. Nothing spreads while the next block's put is short of cash — that cash is saved
for it. The suggestion carries them as `more`; the Seed bed shows a "Cash left over"
card with a Place at Schwab button per fund, and `csp_entry.validate` accepts any of
them (matched by ticker; still re-read and refused if moved). The flywheel Cash stage
estimates the same spread at today's prices ("then 1 XLF, 1 XLV with what's left").

**Real prices in the shadow check (2026-12-03, flywheel next #4).** Schwab serves no
historical chains, so the replay prices puts with Black–Scholes at realized vol ×
1.15. `csp_shadow.real_prices` checks that guess against the puts the flywheel really
sold on the fund: each fill is priced by the same model on its open day (that day's
close, the same vol) and set against the premium it got, and the vol the real
premium implies (bisection) over realized gives that fill's iv/realized ratio. The
Seed bed shows avg paid vs model, the median ratio and a per-fill table. With at
least 3 fills (`MIN_REAL_FILLS`) the whole replay runs again at the median real ratio
("calibrated", cached per fund/day/ratio) with its own verdict. Still zero authority:
neither run changes `CAPTURE_PCT` or `LADDER`.

**Idle-cash nudge (2026-12-03, flywheel next #5).** When the cash above the reserve
can't secure one contract of the next block's put, the flywheel Cash stage carries
`game.idle_cash_nudge` (pure, advisory): how many days the cash has sat with no put
working (since the last flywheel put closed or was assigned), and when the money
coming in covers the shortfall — weeks = shortfall ÷ the trailing weekly inflow
(paychecks + call income + dividends; bonuses excluded, as everywhere), the Friday of
that week, and the paydays before it at the paycheck cadence (median gap of the last
paycheck dates). "Cash idle 20 days. 2 more paychecks → first IWM put ~Dec 18." It is
shown on the Cash card and carried into the Saturday recap's Monday line.

**Cash set aside for puts (2026-12-03, Travis).** A cash-secured put ties up strike ×
100 × contracts until it closes, rolls or is assigned. `csp_flywheel.set_aside` counts
it for every open flywheel put and every one-tap entry still working at Schwab, and
`cash_picture` takes it off before anything is sized: free = cash − set aside − call
reserve. Schwab's cash available for trading may already hold that cash back; when
`cashBalance − cashAvailableForTrading` covers the set-aside it is not subtracted
again (`held_by_broker`). The manual cash value always has it subtracted — before
this, an open put's collateral counted as free there. One helper (`cash_for`) feeds
the Seed bed suggestion, the leftover-cash puts, auto-roll's extra-collateral check
and the Farm Cash card, which shows Cash − 🔒 for N puts − Reserve = Free.

**Cash-ready push, assignment → first call, expiry-day plan (2026-12-03, flywheel
next round #1–#3).** `flywheel_nudges.py`, zero authority.
* Cash ready: every 15 min, 8:00–20:00 ET weekdays, index mode, the scheduler checks
  whether free cash (after the puts' set-aside and the call reserve) secures one
  contract of the next block's put. The first time it does, one push ("Your cash now
  secures 1 IWM put"); it re-arms only when the cash drops below a contract or a put
  is sold/working, or the next block's fund changes (`metadata.flywheel_cash_ready`).
* Assignment → first call: confirming a Schwab-reported assignment (Seed bed or 📬
  card, "Confirm & sell its first call") opens the one-tap first-call ticket for that
  fund right away; the operator still confirms the call.
* Expiry-day plan: on a flywheel put's last two days (Thu + Fri for a weekly),
  `expiry_plan` reads the price vs the strike — in the money: likely assigned (+N×100
  shares, blocks after, adjusted basis, Monday's first calls); more than 1% above:
  likely expires (premium kept, cash freed, next week's put); within 1%: too close to
  call (both). A 📅 card per put and a badge on the Farm's Puts stage.

**Covered-call auto-roll (2026-12-03, flywheel next round #4).** `call_autoroll.py` —
the second place the flywheel places REAL orders unattended, behind its OWN grant
(`call_autoroll_enabled`, default off, Option Field switch) + the Autopilot master
switch + live trading + index mode + 9:45–15:45 ET. It rolls only calls the index
roll rules call DUE because their time value is captured (never scheduled,
ex-dividend, defensive, hold/pause/escalate — those stay one-tap). The order is the
one-tap ticket (`call_ticket.ticket`) sent through the ordinary `executor.execute`
roll path (one two-leg order at the live mids, every gate) with `min_net_credit`
$0.05: `_place_live_roll` refuses if the live mids pay less, and still refuses a
credit→debit flip. One attempt per call per 30 min; never while the fund has an
order working; the stale-order sweep cancels an unfilled one and
`settle_pending_orders` books a fill. Each placement is pushed; the last ten
attempts show under the switch.

**Weekly premium chart (2026-12-03, flywheel next round #5).** `index_scoreboard.weekly`
(zero authority, display only) buckets the last 16 weeks Monday-keyed: puts net of
commission on the day opened (a buy-back debit on the day closed), calls as realized
`close_short` amounts; `avg4` is the trailing 4-week mean, `blocks` the blocks
completed that week. `PremiumChart.jsx` under the Farm scoreboard: stacked bars (puts
#338ced, calls #e76624 — validated on the dark surface), a dashed 4-week average, 🧱
over weeks a block completed (not a second line — that would need a second axis), a
tap tooltip and a table view.

**More than one put per fund (2026-12-03).** Travis: "I am wanting to be able to add
another put to EEM, but this is trying to have me do IEMG." The max-contracts setting
is now per FUND: with a put open, the next block's fund is offered one more put (the
Seed bed's "Add N more", the Cash card's "Add N FUND put") until its open contracts
reach the max; only then does leftover cash spread to other funds. `campaigns` carries
every open leg (`open_puts`; `open_put` stays the first), and the set-aside, put
auto-roll, worthless-expiry recording, early-assignment watch and expiry-day plan walk
all of them. A Schwab assignment row takes its contract count from the shares it
reports, not from the fund's first open put.

**No max on contracts (2026-12-03).** Travis: "I don't want a max on the amount of
block or contracts." The max-contracts cap (`max_contracts`, default 2, Seed bed
stepper, POST /api/index/csp/settings) is removed: `size` suggests as many contracts as
free cash secures, a fund with a put open is offered another whenever free cash
secures one, and the cash card / cash-ready push / leftover spread size the same way.
A previously saved max is ignored. The leftover spread still lists at most 3 other
funds, and the 18-block plan is a goal, not a limit.

**No limit on funds either (2026-12-03).** Travis: "remove the 3 fund limit too."
`MAX_MORE_FUNDS` is gone from `more_puts`, and the Cash card's spread no longer
stops at three: leftover cash reaches every deck fund it secures a contract of, in
allocation order. Each fund still gets one put (its contracts on one order); a
fund with a put open is skipped in the spread (the next block's fund gets "Add").

**Why new money may not count yet (2026-12-03).** Travis: "I moved money to my
schwab account it didn't update my cash to be able to use." The Farm's Cash card now
shows the Schwab account it read (last four digits), a pending deposit
(`pendingDeposits`) and unsettled cash (`unsettledCash`) from `cash_fields`, and a
warning when the Schwab read failed and the last saved cash was used instead
(`cash_picture(error=…)`). Free cash still counts only what Schwab says is available
to trade.

**One put booked twice (2026-12-03).** Travis: "This is saying that I have 4 CSPs
but I only did 3." The scheduler's minute tick and the UI's poll could both book the
same one-tap fill. The already-booked check and the booking now run under
`csp_entry._BOOK_LOCK` (one gunicorn process, threads). A fill already booked twice
shows in the Seed bed (`duplicate_fills`: booked contracts above the order's size in
the order journal; an order the journal doesn't know is never flagged) with one tap
to void the newest extra (POST /api/index/csp/duplicates/remove, a soft void
that can be restored from History).

**The Bank and Freedom count the puts (2026-12-03).** Travis: "I have this in the bank,
also can this entire freedom include CSP." Three fixes:
- Ingestion keyed a put sale as a call sale, so booked flywheel puts showed as "index
  trades the game hasn't counted". `_leg_action` is now put-aware and
  `existing_execution_keys` includes `put_opened`/`put_closed`. `adopt_broker_trade`
  refuses any PUT leg, because it would have booked a short call.
- The Bank's Free to build (`index_sync.status`) uses the Farm's `cash_picture`, so the
  put collateral is set aside there too, unless Schwab already holds it back. The Bank
  shows it as a "🔒 For your puts" tile.
- Freedom's passive income adds put premium (`index_metrics.weekly_put_income`: net
  premium in the week sold, a buy-back's debit in the week closed) as a trailing
  8-week average, `put_income.monthly`; the weekly inflow counts it too. Because it is
  a trailing average, it ramps up over the first 8 weeks. The Statement shows it as
  "Put income (CSPs, 8-wk avg)".

**Puts are part of the game (2026-12-03).** Travis: "can csp be included in the
board, quests, trophies, to make it part of the program". Everything is still replayed
from the log (`index_progression.put_legs`, built on `csp_flywheel.campaigns`), and
the design rule still holds: income and building earn points; trade count never does.
- XP: +1 per $1 of net put premium (premium − fees − buy-backs), +100 per put assigned.
  An assignment's shares count toward Builder and toward blocks (the block XP was
  already there).
- Quests: Collector now takes put income. A new **Seed bed** quest (+50) is done in any
  week a cash-secured put was working; it appears only once a put has been sold, the
  way Steady hands waits for the first call.
- Trophies: a **Puts** badge row ($500 / $5,000 / $25,000 in put income; 1 / 5 / 10
  assigned; 4 / 12 / 26 weeks in a row with a put working). The achievements "First put
  sold!" and "Put assigned!" also feed the 7-day celebrate cards.
- Board: an owned space whose block was completed by an assignment wears a 🌱
  (`via_put`), and the token's space shows 🌱 with the put contracts working on the
  target fund. The player card gets a 🌱 chip (put income · assigned · streak).

**Dividends adjusted for splits (2026-12-03).** Travis flagged that SCHD's card showed
$17/mo per block (5.8%/yr), which looked high. Alpha Vantage's DIVIDENDS returns each
payment per share *as paid*, so SCHD's payments before its 3-for-1 split (October
2024) were per old share. That made the 3-year average $2.05/yr against a real ~$1.05.
`dividend_history` now also fetches SPLITS (`alpha_vantage.splits`) and divides every
payment before a split by its factor (`split_adjust`) before averaging. The
ex-dividend guard's history estimate is adjusted the same way. A cached history from
before this change is treated as stale and refetched on the next warm-up. If the
SPLITS call fails, the dividends are kept and the split call is retried.

### Put progress and "roll or let it be assigned?" (Seed bed, read-only)

`csp_autoroll.progress()` (GET /api/index/csp/progress) lists every open flywheel put
with its progress to the 80% roll point. Captured is measured against the ask, the
same figure the auto-roll uses. When the fund has fallen below a put's strike, the
row also carries `decision` (`csp_autoroll.roll_or_assign`, pure and advisory).
It compares what the 100 shares would really cost:

- **assign**: strike − premium. A dividend whose ex-date falls between this expiry
  and next week's is subtracted too, since taking the shares collects it.
- **roll_same**: strike − premium − the roll credit.
- **roll_down**: the cheapest next-week strike below yours (no more than 10% under
  the fund) that still rolls for at least a $0.05 credit. It shows that strike −
  premium − credit and the cash it frees.

- **roll_out** ("down and out"): the same search at most two weeks past the current
  expiry (the week after next), so cash is never parked for a month. Later expirations hold more time value, so they can reach a lower strike
  for a credit.

A roll is recommended only when it beats assignment by at least
max($0.10, 0.3% of the strike) per share for every week it adds. The row also
shows the paper loss: what the shares would cost over today's price. At 5% or
more it adds a plain note. The drop is a loss either way. A roll only trims it
with premium. Buying the put back and selling a fresh one at today's price is
the same money with a fresh start. Otherwise assignment is recommended: the
shares are the goal. The why also compares against today's recommended buy price
(`csp_flywheel.buy_price`). Nothing places an order: the auto-roll still never
rolls a losing or debit put. Rolling stays a manual two-leg order at Schwab.

**50 / 200-day averages.** `csp_flywheel.ma_levels(df, spot, cost)` is pure and
display only. It gives each average, how far it sits from today's price, the trend
(50-day above the 200-day = up), and where the cost if assigned sits against them,
with a plain reading. Examples: "below both averages — no average under the price
to lean on". It's shown as a price ladder on every open put row (`levels` from
`progress()`) and on the new-put suggestion (`put.levels` from `build_put`).
Averages are guides where pullbacks often pause, not floors. Nothing reads them
for a decision.

### Each fund's own light (CFM Symbol Genius)

The put ladder used to follow only the market light (SPY), so a fund falling on its
own could still get a green, slightly in-the-money put. Each fund now has its own
light: `csp_flywheel.fund_light`, the CFM Symbol Genius engine (`symbol_genius`).
It has four checks:

- the close above its 50-day;
- the 50-day above the 200-day;
- Parabolic SAR under the price;
- 10-day momentum above zero.

4/4 green is GREEN, 3 is YELLOW, and 2 or fewer is RED. A fund with less than 200
days of history is also RED. A put follows the WORSE of the market light and the
fund's light (`put_light`). That applies to the new-put suggestion, the extra-fund
puts (`build_put`), the one-tap entry (it re-reads the suggestion) and the
auto-roll's new strike (`csp_autoroll.run`). A red fund on a green day therefore
gets the red rung: a put below the price, with the buy price at the lower of the
50-day average and today − 1 ATR. A worse light only ever lowers the strike;
covered calls are unchanged. The `FundLight.jsx` chip appears on each Fund Deck
card, the Seed bed suggestion, the extra-fund puts and each open put. Tapping it
shows the four checks.

### Put entry v2 (Index Accumulation Rules Spec, 2026-12-04)

The put-entry part of the spec is built behind a per-book switch,
`metadata.index_rules_version` (`v1` | `v2`, default `v1`). It's set in Settings →
Automation → Put entry rules (GET/POST `/api/index/csp/rules`). Every number is a
`PUT_V2_*` constant in `config.py`, not a UI setting. Changing one is a reviewed
change, because the auto-roll places real orders. Travis's decisions on the spec's
open points:

- **Entry days.** Routine entries are Thursday/Friday, 5–9 days out. A
  **re-entry** may happen any day, in the nearest expiration at least 5 days out.
  A re-entry means a put on the same fund expired or was closed in the last 7 days.
  On any other day the suggestion is `wait_day`: the put is shown as `preview`, and
  the one-tap entry refuses it.
- **Strike.** Green takes the strike nearest the price. Yellow and red take the
  **highest strike whose strike − premium is at or under the buy price**. The
  buy price picks; the delta band (0.35–0.40 yellow, 0.20–0.30 red) is only a
  check, and there is no 5% window. If no strike gets under the buy price, nothing
  is proposed and the reason is shown. With no price history, the strike nearest
  the middle of the delta band is used.
- **Caps.** Across all free cash together, total put collateral (already set
  aside, plus earlier puts in the same suggestion, plus this one) stays within
  80% (green/yellow) or 50% (red) of free cash + set-aside. When free cash covers
  exactly one contract, the first put is always allowed one. Leftover-cash puts get
  no exception. A put blocked by the cap shows `at_cap`.
- **Not applied yet.** The 0.25%-of-strike-per-week minimum time value and the
  high-IV-rank step-down (rank > 50 → one row down; red stays red) are computed and
  shown, but don't act yet (`PUT_V2_MIN_PREMIUM_ENFORCED` and
  `PUT_V2_IV_STEPDOWN_ENABLED` are off). The ATM IV of each fund's chain is
  recorded daily (`iv_history`), and the step-down waits for 200 readings.
- **Not built (Travis's call).** Splitting contracts across two strikes or
  expirations. The call reserve stays, so free cash is unchanged; v2 changes
  neither rolls nor calls.
- **Records.** Each filled one-tap entry stores `entry_context` (market/fund/used
  light, delta, IV, buy price, rules version) on its `put_opened`. Puts opened
  before this have none.

## Wheel-ready badge (Fund Deck, display only)

`wheel_ready.py` scores each deck fund on seven tests for starting the wheel with
a cash-secured put, measured on the v2 target put (5–9 days out, |delta| at the
middle of the light's band): own it (in the deck); liquid weekly options
(bid–ask ≤ max(10% of mid, $0.10); open interest ≥ 500 summed over the
expiration's strikes within ±5% of the price; a put with no live bid reads unknown); one block's collateral
≤ 30% of investable cash (spendable + set aside); trend (fund light green/yellow
and price above its 200-day); premium ≥ the 0.25%/week minimum; IV rank 30–70
(unknown until enough history); no ex-dividend date before the expiry. Verdict:
**not for puts** only with no weekly options or a spread over 3× the limit
(a thin market is an ordinary miss), **wait** if trend fails, **ready** with no
misses, **almost** with one, else **not yet**. Unknowns are not scored. Thresholds
are the `WHEEL_*` config constants. Zero authority: the Seed bed's suggestions are
unchanged.

## Roll at Schwab (operator-placed roll of an under-water put)

`csp_roll.py`. The Seed bed's roll-or-assign choices each get a "Roll at Schwab"
button. The operator's confirmed tap is the only authority. The auto-roll still
never rolls a losing put. The tap re-reads the put's row on a fresh chain and
places the chosen roll as ONE two-leg NET_CREDIT order (buy to close + sell to
open) at the mid-to-mid credit, stepping one tick toward the floor every 2
minutes (3 steps, never under $0.05), then cancelling. Refused when: not
index/live/connected or outside 9:45–15:45 ET; the put isn't open or under
water; the roll isn't on offer any more (409); not the whole position; a higher
strike; under a $0.05 credit; the campaign already used its roll
(`PUT_DEFENSIVE_ROLLS_MAX` = 1, the Rules Spec's "one roll, then take
assignment"); or an entry / auto-roll / roll order is working on the fund.
Fills book automatically via `executor.book_flywheel_defensive_roll`: one
put_closed per open lot (reason `closed_manual`, `roll_kind: "defensive"`) and
one put_opened for the new put, all mode live with the broker order id. A
partly filled roll books its part; `csp_flywheel.campaigns` splits a lot that
closes only in part, so the rest stays open with its share of the premium.
