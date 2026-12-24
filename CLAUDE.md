# CLAUDE.md

Guidance for Claude Code working in this repo. Keep it short; update it when the
facts below change.

## What this is

A full-stack "CFM" options-strategy dashboard (scan → gate → execute → track):

- **`backend/`** — Python 3.10+ / Flask API. Flat module layout (modules import
  each other by bare name: `import logging_handler`). Entry point: `app.py`,
  which is just the app factory (`create_app()`): request-scoped hooks (auth
  gate, fetch budget, account binding), the SPA catch-all, and startup wiring.
  Routes live in `backend/blueprints/`, one module per URL-prefix group (e.g.
  `blueprints/scan_bp.py`, `blueprints/positions_bp.py`); each defines its own
  `Blueprint` and imports the flat modules it needs. The shared `_err()` JSON-
  error helper lives in `backend/api_common.py`. Add a new route to the
  blueprint matching its prefix — create a new one only for a genuinely new
  domain, and register it in `app.py`'s `BLUEPRINTS` tuple.
- **`frontend/`** — React + Vite + Tailwind SPA. Entry: `src/index.jsx`.
- **`scripts/`** — operational helpers (calibration, VAPID keys, etc.).

`state.json` (on the Fly volume at `$DATA_DIR/state.json`, `backend/` locally) is
the **single source of truth** — per account (see below). The execution log is append-only and immutable;
positions and the theta/payback ledgers are **derived** from it by
`logging_handler.recompute_derived()`. Prefer fixing derivation over editing state.

## Commands

```bash
# Tests (deps are installed by the SessionStart hook)
python -m pytest backend -q                 # full suite
python -m pytest backend/test_payouts.py -q # one file

# Run locally
./start.sh                                   # backend + frontend (start.bat on Windows)
cd backend && python app.py                  # backend only
cd frontend && npm install && npm run build  # build the UI
```

There is **no configured linter/formatter** (no ruff/flake8/black/eslint config).
Match the surrounding style; don't introduce a linter unless asked.

## Conventions worth knowing

- **Shares-primary (permanent):** the base leg is **100 real shares** + weekly
  covered calls. `config.LEGACY_LEAP_READONLY` is a hard `True` — not env-
  overridable — so `executor.execute` refuses `buy_leap` / `roll_leap` /
  `open_position_atomic` (`LegacyLeapBlocked` → HTTP 400). The constant survives
  only as a **test/replay seam**: the suite (`conftest`) and `seed_demo_data` set
  the attribute directly to replay historical LEAP fills. LEAP *derivation* stays
  (recompute, migrations, `close_leap`, repair, `backend/units.py`) — the
  execution log is append-only, so old fills must keep pricing forever. The UI is
  shares-only; there is no LEAP surface left in `frontend/`.
- **One book per account:** the dashboard holds several accounts
  (`backend/accounts.py`, registry at `DATA_DIR/accounts.json`), each with its own
  state file — `state.json` for the `primary` account, `state.<id>.json` for the
  rest (and `state.demo[.<id>].json` in demo mode). `config.active_state_path()`
  delegates to the registry, so route new state access through it rather than
  touching `config.STATE_PATH` directly. The active account comes from the
  request (`X-CFM-Account` header / `?account=`) or the persisted choice; wrap
  background work in `accounts.use(id)`. Orders/transactions/cash/reconciliation
  resolve the brokerage account through the account's binding
  (`accounts.broker_hash`, `schwab_api.select_account_node`) — never
  `primary_account_hash()` at a new call site. A book whose brokerage account is
  under a DIFFERENT Schwab login holds its own OAuth grant
  (`accounts.connection_id`, `schwab_token.account-<id>.json`); market data may
  fall back to the shared grant (`data_handler.client`), broker calls never do
  (`data_handler.broker_client`). See `docs/accounts.md`.
- **Units:** short premiums/extrinsic are per-share; one contract = 100 shares.
  The ×100 factor lives in one place per side — `backend/units.py` (which still
  carries the per-contract LEAP conversions for historical records) and
  `frontend/src/units.js` (`SHARES_PER_CONTRACT` / `totalDollars`); route
  conversions through them rather than open-coding `* 100` at a new boundary.
- **Stock price at the fill (guaranteed):** a transmitting order refuses to leave
  without a captured underlying price (`executor.StockPriceUnavailable`); at the
  fill `executor._stamp_fill_spot` re-quotes within `FILL_SPOT_MAX_AGE_SECONDS`
  of the broker's fill time (else keeps the placement capture) and stamps
  `stock_price_at_placement/_at_fill/_source/_captured_at` on the execution.
  Every placement and fill is also appended to the **order journal**
  (`orders[.<account>].jsonl`, `logging_handler.append_order_journal`) — an
  append-only file OUTSIDE state.json, so the price survives a lost update or a
  restore; adoption and ingestion recover it by broker order id. Persist anything
  computed across a slow fetch through `logging_handler.mutate_state`, never by
  saving a copy loaded before the fetch.
- **Never uncovered between fills:** a roll is one two-leg ticket
  (`_place_live_roll`); the edges are too — `buy_write` (shares + first call) and
  `unwind_covered` (every call + the shares) go as ONE net order
  (`executor._covered`, `schwab_api.build_covered_order`), and `exit_position`
  uses the unwind whenever the shape is 100 shares per call. Their equity leg
  rides `EQUITY_ORDER_PLACEMENT_ENABLED` + the mandatory previewOrder; logged
  bookings stamp both legs with one timestamp and a `covered_group_id`.
- **Inherited figures are derived, not frozen:** a buy-back's `extrinsic_sold`
  and a share sale's cost basis / `realized_pnl` come from EARLIER fills, so
  `logging_handler._derive_from_history` recomputes them from the whole log in
  date order inside `derived_executions` (an explicit History correction of the
  field wins). Don't read them off a raw execution for anything derived.
  The position MIRROR (shares count + short calls) is rebuilt from the log by
  `position_heal` after any log-changing operation — but only when Schwab's
  last holdings (`reconciliation.last.broker_view`) confirm the log's version;
  otherwise it is held and alerted (`POSITION_DRIFT`). Call
  `executor._heal_positions(tickers)` from any new operation that edits the log. The SHORT PUTS mirror heals the same way (`executor.replay_short_puts` / `rebuild_short_puts_from_log`, `position_heal` part `short_puts`, only when Schwab's last holdings show the log's puts) — nothing else rebuilds it, so a voided duplicate put fill used to stay in it and freeze the fund after expiry.
- **Period bucketing:** bucket executions by date→expiration via
  `logging_handler.bucket_datetime()` — both the theta ledger and the Payouts view
  key off it so they can't disagree. Never re-derive week/month with a bespoke
  parser.
- **Shadow mode:** several features are computed, displayed and logged with ZERO
  authority pending real-data calibration — the weekly-juice floor
  (`scan_triggers.shadow_floor`), the composite SCORE (`scan_score`), the gate
  ruleset replay, the Level-4 structure metrics (`chart_structure`), and the
  trailing juice CAPACITY (`juice_capacity`), and the uncovered-gap P&L
  (`coverage_gaps` — stock moves while owned lots had no call). The
  load-bearing invariant is that none of them is ever appended to the `blocks`
  list feeding `scan_triggers.compose_row_verdict` — that list is what carries
  verdict authority. There is deliberately no config switch that grants a shadow
  metric authority; graduating one is a reviewed code change. Reuse the existing
  pattern (additive row keys → `scan_rejection_log` → violet "NO AUTHORITY"
  display) rather than inventing a parallel one.
- **Strategy mode (per book):** `strategy_mode.py` — `INDEX_ACCUMULATION`
  (the shipped default for a book that never chose, `config.DEFAULT_STRATEGY_MODE`;
  the suite's `conftest` pins fresh books to single-stock) or `SINGLE_STOCK_LEGACY`
  (every legacy path byte-identical; chosen per book in Settings). In index mode the
  single-stock exit rules (kill switch, breakers + auto-exit, whipsaw, etc.), the
  Level 5 limits and single-stock ENTERs are never evaluated and nothing sells on
  its own. Gate any new exit/limit rule on it. The UI is centered on it: the app has two views over
  the same data (`view` in `App.jsx`, remembered per device) — **Freedom**, the
  game as its own screen with its scene bar at the top and no dashboard nav
  (the default), and the **Dashboard** tabs; anything Freedom opens (a ticket,
  Positions, Settings) switches to the Dashboard. The Fund Deck lives inside
  Freedom (its 🃏 Deck scene; `?tab=Fund Deck` links open it), and any fund
  ticker in Freedom is a `FundLink` that opens that fund's card (`FundCard.jsx`). An INDEX book is run from Freedom alone: its HUD
  carries the account switcher (`AccountSwitcher always compact`, with "Add another
  account") and a ⚙️ Settings button, and the non-Freedom view is a slim
  Settings-only shell (`indexMode` branch in `App.jsx`, `LEAN_TABS`): Settings
  (`SettingsTab lean` adds Automation — the Autopilot master switch + put/call
  auto-roll —, Freedom goals and the Trade log), plus Positions / the order ticket
  only when Freedom sends you there. Old dashboard tabs map onto Freedom
  (`LEAN_REDIRECT`: Payouts, P/L, Overview → the Bank; History → Settings' Trade
  log). Single-stock books keep the full dashboard (display only — the mode is the
  operator's Settings switch). Background data follows the same split: when every scheduled book is in
  index mode, `alert_scheduler.universe_work_needed()` is False and the full-universe
  scan sweep, the dry-powder sweep and the single-stock recommendation pass are
  skipped (each also skips index books individually; `CFM_UNIVERSE_SCAN=1/0`
  forces it), and an index book's intraday hot set is its positions + Fund Deck
  funds (`refresh_policy.hot_tickers`), never scan candidates. Schwab cash deposits on the transactions feed
  (`transaction_ingest.DEPOSIT_TYPES`) are only ever OFFERED as contributions in
  the Freedom inbox (`index_deposits.py`) — booked on the operator's tap, never
  automatically. The CSP flywheel (`csp_flywheel.py`, Freedom's Farm "Seed bed")
  is index mode's put strategy — separate from the CSP-entry route and the
  dry-powder sleeve: ENTRIES are suggestions — placed only on the operator's
  confirmed tap ("Place at Schwab", `csp_entry.py`, below) — on the ENTRY WEEK
  (`market_calendar.entry_weekly_expiration`: Mon–Wed this week's weekly,
  Thursday or later next week's; also the first-call suggestion and, in index
  mode, the call ticket's default week; rolls are not entries) — sized to as many contracts as free cash
  above the call reserve secures (free = cash − SET ASIDE − reserve:
  `csp_flywheel.cash_for` / `cash_picture` set aside strike × 100 × contracts for
  every open flywheel put and working one-tap entry, unless Schwab's
  cashBalance − cashAvailableForTrading shows it already holds that cash back —
  never subtracted twice; the Farm Cash card shows the breakdown, the Schwab account it read, and why new money may not count yet: a pending deposit / unsettled cash from `cash_fields`, or a failed Schwab read falling back to the last saved cash) — NO cap on
  contracts or blocks (the old max-contracts setting is gone; a saved value is
  ignored): a fund with a put open is offered another put ("Add") whenever free cash
  secures one (`open_legs` / `open_contracts`; every open leg is set aside, watched
  and rolled on its own) — each put's contracts on ONE order
  that auto-roll moves together (the new strike's extra collateral must fit
  n times); cash left after that put spreads to other deck funds, one put each in
  allocation order (`csp_flywheel.more_puts`, the suggestion's `more`, as many funds as the cash covers,
  skipping funds with a put) — on the put
  LADDER by market light (green slightly ITM ≤3% above, |delta| ~0.60; yellow
  at/just below ~0.45; red below ~0.35; never deep ITM) — the light a put follows is the WORSE of the market light and the fund's OWN CFM light (`csp_flywheel.fund_light` = Symbol Genius: close>SMA50, SMA50>SMA200, SAR, ROC10; 4/4 green, 3 yellow, ≤2 red; `put_light`), for entries, the extra-fund puts and the auto-roll's new strike alike, so a falling fund gets the red rung's low put on a green market day (`FundLight.jsx` chip on the deck cards, the Seed bed and each put). NO NEW ENTRIES ON RED (`config.INDEX_SKIP_RED_ENTRIES`, on; the suite's `conftest` turns it off so the ladder tests can exercise the red rung): a fund whose put light is red gets no new put — `csp_flywheel.entry_fund` sends the money to the next non-red fund in allocation order (the suggestion's `fund`, `red_skipped`, `next_block_fund`), `more_puts` skips red funds, the cash-ready push names that fund, and if every fund is red the action is `red_wait` and the cash waits; puts, assignments and calls already on red funds are managed as before. PUT ENTRY v2 (the Rules Spec, per-book switch `index_rules_version` v1|v2 in Settings → Automation, default v1; constants `PUT_V2_*` in config, not UI settings): routine entries Thursday/Friday 5–9 days out (`entry_window_v2`, `choose_expiration_v2`), a re-entry — a put on the fund expired/closed in the last 7 days — any day, nearest ≥5 days; green = strike nearest the price, yellow/red = the HIGHEST strike whose strike − premium ≤ the buy price, none → propose nothing with the reason (`pick_strike_v2`; delta bands are a check); puts use ≤80% (green/yellow) / 50% (red) of free cash across all funds, one contract always allowed for the first put (`size_v2`); the 0.25%/week minimum time value and the high-IV-rank step-down are shown, not applied (`PUT_V2_MIN_PREMIUM_ENFORCED` / `PUT_V2_IV_STEPDOWN_ENABLED` off; IV is recorded daily); a non-entry day shows the put as `preview` (`wait_day`), refused by the one-tap entry; each filled entry stores `entry_context` (lights, delta, IV, rules). Rolls and calls are unchanged by v2. The strike is DRIVEN
  by a recommended BUY price for the shares (`csp_flywheel.buy_price`: green ≈
  today or its 10-day avg; yellow min(20-day avg, today − ½ ATR); red
  min(50-day avg, today − 1 ATR)) — strike − premium closest to it without
  going over — plus a recommended option limit (mid, floor, model fair value). It READS the existing put events (tagged
  `strategy: "csp_flywheel"`) and shows an adjusted basis (strike − premiums) as
  a display figure only — the log keeps assigned shares at the strike. EXITS
  are automated by `csp_autoroll.py` — the one place this strategy places REAL
  orders UNATTENDED: at 80% captured (vs the ask) it rolls to next week's put in one
  two-leg order, always for a ≥$0.05 credit (never a debit/defensive roll), or
  closes only when the new strike won't fit free cash. Gated by its own grant
  (`csp_autoroll_enabled`, default off) + the Autopilot master switch + live
  trading + index mode + 9:45–15:45 ET; fills book via
  `executor.book_flywheel_profit_take` (mode live). The Seed bed's "Your puts" panel shows every open
  flywheel put's progress to that line (`csp_autoroll.progress` / `leg_progress`, GET
  /api/index/csp/progress — captured vs the ask, the same figure the auto-roll uses;
  read-only, cached chains; puts on the same fund, strike and expiration show as ONE row — contracts and premium summed, the premium per share their weighted average, each fill under `lots` — `csp_autoroll.group_legs`); a put the fund has fallen through also gets `csp_autoroll.roll_or_assign` — pure, ADVISORY: what the shares would cost if assigned (strike − premium, − a dividend whose ex-date falls before next week's expiry) vs rolling next week at the same strike or down, or DOWN AND OUT (at most the week after next, 14 days past the expiry) to the lowest strike still paying ≥$0.05 credit; a roll is recommended only when it saves ≥ max($0.10, 0.3% of the strike)/share for EACH week it adds; every cost is the WHOLE campaign's — the earlier puts' premium − fees − buy-backs (`csp_autoroll.campaign_earlier`) count, so a roll that cost more to close shows up; once the put used its roll (`PUT_DEFENSIVE_ROLLS_MAX`) only assignment is offered (`roll_used`, no Roll at Schwab buttons); every put row also carries a CUSHION (`csp_autoroll.cushion`, display only): its zone — above the strike / between cost and strike / under the cost — and price − cost if assigned (whole campaign), net of a dividend whose ex-date falls before expiry, "thin" under 1%; the paper loss (cost over today's price) is shown plainly, with a deep-drop note at ≥5%; each put row and the new-put suggestion also show `csp_flywheel.ma_levels` — the 50/200-day averages as a price ladder with the cost if assigned, display only — the auto-roll still never rolls a losing put). ROLL AT SCHWAB (`csp_roll.py`, POST /api/index/csp/roll, the Seed bed's roll choices): the operator's confirmed tap places one of those rolls as ONE two-leg NET_CREDIT order — re-validated on a fresh chain (409 if the offer moved), the WHOLE position, same strike or lower, ≥$0.05 credit, never a debit, ONE roll per put campaign (`config.PUT_DEFENSIVE_ROLLS_MAX`, counted from put_closed `roll_kind: "defensive"`), not while an entry/auto-roll/roll order works on the fund, same blockers as the one-tap entry; steps one tick toward the floor every 2 min (3 steps) then cancels; every fill (partial too) books via `executor.book_flywheel_defensive_roll` (a put_closed per lot + one put_opened, mode live) from the scheduler tick and the UI poll; `campaigns` splits a lot that closes only in part. ONE-TAP ENTRY
  (`csp_entry.py`, POST /api/index/csp/entry): the confirmed tap re-reads the
  suggestion and refuses if it moved (409), the cash no longer secures it, the
  quote looks stale (mid >15% BELOW the model — a mid above it only warns, `model_blocks`), it's outside the OPERATOR window 9:45 ET–the close (`csp_autoroll.in_tap_window`, also Roll at Schwab's; 1:00 PM ET on early-close days, `market_calendar.close_time` — the unattended auto-rolls keep `in_window`, 9:45 to 15 min before the close), not live/index, or an entry for the
  fund is already working; then SELL_TO_OPEN at the mid, one tick toward the
  floor every 2 min (3 steps), then cancel. Every fill (partial too) is booked
  automatically — `executor.book_flywheel_put_opened` (mode live, csp_flywheel,
  broker_order_id; never twice per order id — the check and the booking run under
  `csp_entry._BOOK_LOCK`, since the two pollers can land together) — by the scheduler's minute tick
  and the UI's poll. A fill booked for more contracts than its order (from before the lock) shows in the
  Seed bed (`csp_entry.duplicate_fills`, order size from the order journal) with one tap to void the extra. Ingestion matches booked puts (`put_opened`/`put_closed` in `existing_execution_keys`) and records Schwab's FEES on every app-placed put fill (`transaction_ingest.fee_corrections`: the order's fees ÷ its leg-contracts × the fill's contracts, appended as a `txn_correction` setting `commission` — idempotent; fees come from CURRENCY `feeType` rows, else legs' cost − `netAmount`), and `executor.adopt_broker_trade` refuses any PUT leg (it would book a call). The Bank's Free to build uses the same `cash_picture` (`index_sync.status`), and Freedom's passive income counts put premium as a trailing 8-week average (`index_metrics.weekly_put_income`, `put_income`). The game counts puts too (`index_progression.put_legs`): +1 XP per $1 of net put premium, +100 per assignment, Collector takes put income, a Seed bed quest (a put working that week; shown once you've sold one), a Puts badge row, first-put / assignment achievements, and a 🌱 on board blocks a put delivered (`game.board` `via_put`) and on the token's space while puts work toward it — premium and assignments only, never trade count. After an ASSIGNMENT the
  index roll rules' call strike floor uses the ADJUSTED basis (lot cost −
  assigned campaigns' put premium, `csp_flywheel.put_credit`), and every block
  without a call gets a first-call suggestion (`index_roll_rules.first_call`:
  the light's strike, floored at that basis) on its Farm plot (CALLS follow the WORSE of the market light and the fund's own, like puts; on RED the floor is WAIVED for first calls and rolls alike — `config.INDEX_RED_ITM_BELOW_COST`, `index_roll_rules.floor_waived`: red writes in the money below cost for protection, and the plot / ticket show the cushion and what being called away would lock in, `below_cost`) plus a 📬 card for
  two weeks after the assignment. OUTCOMES (`csp_outcomes.py`): a worthless
  expiry is recorded automatically ONLY on Schwab evidence (post-expiry
  holdings snapshot without the put, shares unchanged, nothing assignment-like
  on the feed, close ≥ strike) via the booking-only
  `executor.book_flywheel_put_expired`; an assignment Schwab reports is one tap
  (`adopt_assignment`) — never auto-booked. Schwab posts assignments AFTER the close, so outside the weekday 9:30–16:30 ET reconcile window `alert_scheduler._maybe_post_expiry_ingest` runs reconciliation + ingestion hourly (evenings, weekends) for any book holding a flywheel put past its expiration (`expired_open_puts`); a put row past expiry shows `expired` + the reported `assignment` (confirm) or the expired / assigned buttons instead of the roll-or-assign check. Ingestion now persists
  `assignment_proposals` / `unrecognized_put_activity` (the PUT_ASSIGNED alert
  reads them). An EARLY-ASSIGNMENT WATCH (`csp_flywheel.early_assignment`,
  pure; `csp_outcomes.early_watch` every 30 min in market hours) rates each open
  put: ITM with time value ≤ the interest on the strike (strike × r × days/365)
  = high, ≤ 2× = watch; an ex-dividend date before expiry holds it low (holders
  wait until after it). Seed bed banner, 📬 card, one push per put when high —
  warn only, never a trade or a defensive roll. CALLS get the mirror-image
  guard in `index_roll_rules` (`exdiv_risk`): an ITM call whose time value
  expected on the ex-date's EVE (`extrinsic_at`, decayed from today's) is below
  the dividend is "watch" ≤ 7 trading days out (INDEX_EXDIV_WATCH, card, ❄️ on
  the plot) and due ≤ 3 (INDEX_EXDIV_RISK); the suggested roll must still beat
  the dividend on the eve (`best_roll(ex_guard=…)`); a first call spanning an
  ex-date warns; ETF ex-dates come from `dividend_for` (provider, else estimated
  from payout history). FEEDING PLAN (`feeding_plan.py`, zero authority; `game.view` `feeding`, `FeedingPlan.jsx` on the Farm after "Your flywheel"): the next dollar's fund (`csp_flywheel.entry_fund`, red skipped) and the cash until its next put, each fund's weight vs its TARGET weight (allocation mode `TARGET`, `index_allocation.weights` — new money goes to the fund furthest under its target; set on the card), and this week's checklist (put / first calls / due calls / let-go / inbox / monthly review); `feeding_plan.rules_in_force` is the playbook in plain words (GET /api/index/rules, Settings → Automation "Rules in force"). RED PUTS AT 80% CLOSE (keep the profit) instead of rolling when the fund is red (`csp_autoroll.plan`, under `INDEX_SKIP_RED_ENTRIES`). CALLED AWAY: a reconciliation `record_called_away` proposal on a deck fund is a 📬 Freedom card (`game._called_away_cards`, one tap → `executor.record_called_away`). The option chain screen uses the index rules for index funds (`index_roll_rules.screen_call_strike` → `call_strike`, the same strike as the Farm), and YELLOW calls may sit below cost when strike + premium still covers it (`INDEX_YELLOW_BREAKEVEN_FLOOR`, `breakeven_floor`). `/api/index/game` is a DISPLAY read that must never wait on a provider: `game.view_fast` primes stale quotes with ONE batched Schwab request (`data_handler.prime_quotes`) and runs `view` inside `data_handler.cached_reads()` (bars of any age, quotes up to `VIEW_QUOTE_MAX_AGE_SECONDS`, the last market regime refreshed in the background — `screening.regime`), and the endpoint is shared per account for `GAME_VIEW_CACHE_SECONDS` (single-flight, recomputed when the state file changes; `index_bp.cached_game_view`). The Schwab pacer (`schwab_api._RateLimiter`) books a slot per request, so a request that gives up on its deadline MUST `refund()` it — otherwise abandoned polls deepen the queue without bound (seen live: 378 s). `account_gate.resolve_operating_cash` persists via `mutate_state` (one field), never a stale whole-state save. Freedom re-reads `/api/index/game` every 60 s while visible and when the tab regains focus (a server-booked fill such as an auto-roll has no click to refresh it); the server books a pending order's fill from the scheduler's 30 s stale-order sweep (`settle_pending_orders`, orders older than `ORDER_FILL_WAIT_SECONDS` + 15 s). The Farm is the ACTION page, in this order: scoreboard,
  "Your flywheel" (`game.flywheel_stages`, pure/advisory: cash free above the
  reserve and the put contracts it secures, open puts, blocks + uncovered ones,
  calls working/due — stages with something to do are amber on the wheel and
  their ⚡ button only scrolls to the Seed bed or the Option Field; a Cash stage short of one contract carries `game.idle_cash_nudge`: days idle and the payday/ETA the inflow covers it), the Seed bed,
  then the Option Field. ONE-TAP CALLS: tapping a 🌻 ready / ❄️ frost plot (roll) or
  an empty plot (first call) opens `call_ticket.ticket` — the index rules' advice
  snapped to the live chain (read-only) — and the operator's confirm sends its
  payload through the ordinary `/api/execute` path (roll_short / sell_short; live
  re-pricing, every gate), whose `order_status` / `settle_pending_orders` books the
  fill automatically. The ticket splits the call it sells into INTRINSIC (protection already in the price — handed back if called) and EXTRINSIC (what the call earns), with the cushion (spot − premium) and, with a cost, the result if called (`call_ticket.split`); first-call plots show the same split (model) and open-call plots the intrinsic now and the time value left. Plots of one fund in the same state (same call, or the same first call) show as ONE card with ×N (`groupPlots` in `GameBits.jsx`) — the ticket already moves every contract of a leg together and sells one first call per block on one order. ROLL OR LET GO: a DUE, in-the-money call on a RED fund whose result if called (strike + this call's premium + the block's earlier closed calls' net since its oldest lot, `_earlier_call_credit_ps` − the adjusted cost; `if_called`) is within `config.INDEX_RED_LET_GO_TOLERANCE` ($0.10/share) of break-even or better gets action `let_go` — not rolled, the plot shows 📤 "Let it be called", and the cash then feeds the next non-red fund; red and further under cost rolls on for a credit, yellow/green roll to keep the block. Calls are monthly only when a fund is KNOWN to have no weeklies (`index_roll_rules.cadence_for`; unknown → weekly, the ticket snaps to what's listed). CALL AUTO-ROLL (`call_autoroll.py`, REAL orders, own grant `call_autoroll_enabled` default off + Autopilot + live + index + 9:45–15:45 ET): calls the rules call due because their time value is CAPTURED or they are on their last day(s) to expiry (`EXPIRY_WARN_DTE`; a call with no time value left never reads as captured) (action "roll" only — a `let_go` call and an ex-dividend roll are never auto-rolled) roll via the same ticket through `executor.execute` with `min_net_credit` 0.05 (refused at send time below it); one try per call per 30 min, never with an order working on the fund. FLYWHEEL NUDGES (`flywheel_nudges.py`, zero authority): one push when free cash first secures a contract of the next block's put (re-arms when it drops below / a put is sold); an expiry-day plan per put on its last two days (likely assigned / expires / too close, 📅 card + Puts-stage badge); confirming an assignment opens its first-call ticket. SATURDAY RECAP (`index_recap.py`, zero authority):
  from 9:00 ET each Saturday, once per account per week, one push + a 📬 card
  (Sat–Mon) — the scoreboard cut at this Friday minus the one cut at last Friday
  (premium puts/calls, blocks gained, % paid per fund, free shares) plus Monday's
  move from the Cash stage; GET /api/index/recap. The flywheel SCOREBOARD (`index_scoreboard.py`, Farm, zero
  authority) numbers each fund's shares in arrival order into 100-share blocks
  and attributes premium to them — an assigned campaign's net put premium to the
  shares it delivered, each realized call split across the blocks held that day —
  for % of each block paid by premium, weeks per block and "free shares"
  (all premium ÷ today's price), plus `weekly` — 16 weeks of puts/calls premium, a 4-week average and blocks completed, drawn by `PremiumChart.jsx` under it. The SHADOW CHECK (`csp_shadow.py`, Seed bed, zero
  authority) replays the 80% roll point (vs 50/65/90/hold) and the light ladder
  (vs flat 0.30/0.45/0.50) over the fund's last year: lights recomputed from
  SPY via `regime_genius.compute_trace`, Black–Scholes prices (IV = realized ×
  1.15), slippage + commission per leg, daily closes; ranked by the result vs
  buying at the market (premium − what assignments paid above that day's
  price); `real_prices` sets each real fill against the model and, with ≥3 fills,
  re-runs the replay at the iv/realized ratio they imply ("calibrated"). It never changes `CAPTURE_PCT` or `LADDER` — that is a reviewed change. The Fund Deck (`fund_deck.py`,
  `swap_opportunities.py`) is read-only with zero authority, like the shadow
  metrics; each deck card's WHEEL-READY badge (`wheel_ready.py`, GET
  /api/fund-deck/wheel-ready, chains cached 30 min, `WHEEL_*` in config) scores seven
  tests for starting a CSP there — own it, liquid options (spread ≤ max(10% of mid, $0.10),
  OI ≥ 500 summed within ±5% of the price; no live bid = unknown), one block ≤ 30% of cash, trend (light green/yellow + above the 200-day),
  premium, IV rank 30–70, no ex-date before expiry — as ready / almost / wait /
  not-for-puts (no weeklies or a spread > 3× the limit only), display only (it never steers the Seed bed). Plan + decisions: `docs/audit/index-accumulation-phase0.md`.
- **Entry ladder (zero authority):** `entry_ladder.py` (GET `/api/index/csp/ladder`,
  `EntryLadder.jsx` in the Seed bed) tracks a fund's adjusted cost (held shares + open
  puts) and, for a cash budget minus a reserve (default 20%), recommends the next put
  (the v2 pick) plus a projected step ladder where each step must lower the adjusted
  cost — green: two larger steps, yellow/red: up to three one-block steps, ½ / 1 ATR
  apart. Advice only; it places nothing and feeds no verdict. The RED TRANCHE
  (`csp_flywheel.red_tranche_puts`, per-book switch `index_red_tranche`, default OFF,
  Settings → Automation → Put entry rules; `INDEX_RED_TRANCHE_*` in config) lifts
  `INDEX_SKIP_RED_ENTRIES` for one case only: a RED fund the book already holds gets
  ONE-contract puts, at most one a week and three in 28 days, only when strike − premium
  is below the fund's adjusted cost (`red_tranche_gate`), after the normal entries have
  taken their cash. A sub-switch (`index_red_tranche_new`, default OFF) also lets it
  START a red fund the book doesn't hold — same one-contract steps and limits. Its puts join the suggestion's `more` (flagged `red_tranche`), so the
  ordinary one-tap entry validates and places them; nothing unattended.
- **Fund vet (zero authority):** `fund_vet.py` (GET `/api/fund-deck/vet?ticker=`, the Deck
  editor's "Check fit" and the automatic check on Add fund) reads a ticker live and
  reports weeklies (`weeklies.has_weeklies`; unknown warns), liquidity (the Wheel-ready
  spread/open-interest test) and a volatility rating from ATM implied vol (low <15,
  moderate 15–28, elevated 28–45, high >45; realized vol and IV rank alongside) as
  GOOD_FIT / CHECK / POOR_FIT. The bid–ask spread (and premium) are only judged in trading hours (`market_calendar.quotes_reliable`: 9:45 ET to the close) — off-hours they read unknown, in the badge too (`quotes_live`). It only warns — a save is confirmed, never blocked. The editor's "Add suggested funds" (`SUGGESTED_LAYOUT` in `FundDeck.jsx`) fills the DRAFT with a starter layout up to the 30-fund cap (priority order; IEMG moves to Emerging markets) — nothing is saved or vetted until the operator saves.
- **Day Trader game (play money, zero authority):** `practice_trading.py`
  (`/api/practice*`, `DayTraderGame.jsx` / `PracticeTrading.jsx`) — a second
  game with its own app view (`view` = `daytrader`), never a Freedom scene and sharing
  nothing with it (no XP, blocks or cash) — the operator's
  own manual buys and sells, separate from the rules-based day-trade sleeve
  (`backend/daytrade/`). One file per account under `DATA_DIR/practice_trading/`; cash,
  positions and P/L derive from its trade list. Buys fill at the ask, sales at the bid,
  only on a live quote in market hours (demo mode any time). Micro futures
  (`practice_futures.py`, MES / MNQ / M2K / MYM) share the same file and cash: quarterly contract
  symbols (`/MESH27`), $2.25 a side, stops / targets / margin and roll-day closes checked
  on each poll and by a watcher thread that runs only while a position is open
  or an entry waits (`CFM_PRACTICE_WATCH=0` disables it). WAITING ENTRIES (`place_entry`, the
  book's `waiting`): entry price + stop + target, one per contract while flat, limit or stop
  order by side of the market, ends at 5 PM ET. `practice_brackets.py` is the same for shares
  (stop / target on a held position, waiting buys, ends at the close), run by the same watcher. Charts (`practice_charts.py`, `TradeChart.jsx`):
  Schwab minute candles / daily bars, EMA 9/20 + session VWAP, and `practice_signals.py`'s
  read of them (direction, pullback entries, ATR stop/target, a replay of past entries —
  display only, finished candles only) plus `practice_patterns.py` (levels
  chosen per candle size — prior day / overnight, opening range on 1m and 5m, last week on 15m,
  week / month / 52-week on Day —, Fibonacci, candle and double-top patterns, same rules), `practice_strength.py` (strong / medium / weak per level: its
  period, other levels beside it, its held-vs-broke record since it formed, volume at its turns vs the usual for that time of day) and `practice_outlook.py` (all of it combined: what backs
  the direction, and the CAP — the nearest cluster of levels ahead — with a replay); `tradeThinking.js` words it all as the questions to ask before a trade ("Think it through" card, with the next chart size's direction, `practice_charts.bigger`); buyer / seller volume is an
  ESTIMATE from where each candle closed (`buyShare`); futures fall back to candles
  recorded in memory from the game's own quotes when Schwab has no futures history.
  JOURNAL (`practice_journal.py`, `PracticeJournal.jsx`): an order's route stores the chart's
  read on the fill (`seen`, best-effort, after it is saved); results by setup, trend, time and
  level are derived from the fills, finished games included.
  LIVE PRICES (`practice_stream.py`): one read-only WebSocket to Schwab's streamer, open
  only while a screen or the futures watcher wants a symbol, pushed to the browser as
  server-sent events (`/api/practice/stream`, `livePrices.js`; at most 3 screens, each
  holds a gunicorn thread); every consumer falls back to HTTP quotes when it is down
  (`CFM_PRACTICE_STREAM=0` disables it). It only reads quotes: never
  give it an executor / broker import, and never read its file from anything else.
- **Optional deps:** `pywebpush` (web-push) and `boto3` (S3 backup) are lazily
  imported and not required for the test suite. `pywebpush`'s `http-ece` sub-dep
  may fail to build in some containers; that's expected and non-fatal.
- Tests use `backend/conftest.py`'s scriptable `MockSchwabClient`; no live Schwab
  calls are ever made.

## Session startup

`.claude/hooks/session-start.sh` (registered in `.claude/settings.json`) installs
backend Python deps + `pytest` and frontend npm deps on remote (web) sessions, and
puts `backend/` on `PYTHONPATH`. It's idempotent and runs synchronously.
