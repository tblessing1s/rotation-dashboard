// Thin fetch wrapper for the CFM API. Returns parsed JSON or throws.
const BASE = "";

// A full-universe scan (cold cache) can legitimately take a while, but a request
// that never returns must not spin the UI forever — abort it and surface a clear
// timeout the caller (useApi) can retry, instead of an indefinite spinner.
const TIMEOUT_MS = 60000;

// The account (book) every request is answered from. The server also persists an
// active account for background work; sending it explicitly is what lets two
// browser tabs watch two accounts at once, and stops a tab from silently
// switching books because something else moved the persisted selection.
let activeAccount = null;

export function setActiveAccount(id) {
  activeAccount = id || null;
}

export function getActiveAccount() {
  return activeAccount;
}

async function request(path, opts = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), opts.timeoutMs || TIMEOUT_MS);
  let res;
  try {
    res = await fetch(BASE + path, {
      credentials: "same-origin", // send/receive the session cookie
      headers: {
        "Content-Type": "application/json",
        // opts.account addresses ONE call at a specific book (connecting another
        // account's Schwab login, say) without moving the tab's own selection.
        ...(opts.account || activeAccount
          ? { "X-CFM-Account": opts.account || activeAccount }
          : {}),
      },
      signal: controller.signal,
      ...opts,
    });
  } catch (e) {
    // AbortError (our timeout) or a network failure — both are transient and
    // worth retrying; give them a message the UI can show and useApi can catch.
    if (e.name === "AbortError") {
      const err = new Error("Request timed out — the server is taking too long.");
      err.timeout = true;
      throw err;
    }
    throw new Error("Network error — couldn't reach the server.");
  } finally {
    clearTimeout(timer);
  }
  const text = await res.text();
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { error: text };
  }
  // The session expired or is missing — let the app swap in the login screen
  // instead of surfacing the error inside whichever tab made the call.
  if (res.status === 401 && data.auth_required && path !== "/api/login") {
    window.dispatchEvent(new CustomEvent("auth-required"));
  }
  if (!res.ok || data.error) {
    const err = new Error(data.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data; // e.g. a 409 freeze carries {frozen, ticker, review}
    throw err;
  }
  return data;
}

// Save a server-generated file (CSV / JSON export). A plain <a download> can't send
// the X-CFM-Account header, so it would export whichever book the server last
// persisted; fetching with the header keeps the export to the book on screen.
async function fetchBlob(path) {
  let res;
  try {
    res = await fetch(BASE + path, {
      credentials: "same-origin",
      headers: activeAccount ? { "X-CFM-Account": activeAccount } : {},
    });
  } catch {
    throw new Error("Network error — couldn't reach the server.");
  }
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try { msg = (await res.json()).error || msg; } catch { /* not JSON */ }
    if (res.status === 401) window.dispatchEvent(new CustomEvent("auth-required"));
    throw new Error(msg);
  }
  return res.blob();
}

export async function downloadFile(path, filename) {
  const url = URL.createObjectURL(await fetchBlob(path));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Same account-scoped fetch as downloadFile, but returns the text (for clipboard copy).
export async function fetchText(path) {
  return (await fetchBlob(path)).text();
}

export const api = {
  // One-call landing payload: regime + positions/capital + theta + kill-switch.
  overview: () => request("/api/overview"),
  regime: () => request("/api/regime"),
  // The full-universe sweep. No UI reads it any more — the scorecard view is
  // gone and Ready to Enter is the scan surface — but the endpoint (and the
  // sweep, the rejection log and the gate telemetry built on it) is intact for
  // drill-down, so this wrapper stays as the way back in.
  scorecard: (tickers, opts = {}) => {
    const q = new URLSearchParams();
    if (tickers) q.set("tickers", tickers);
    if (opts.includeUnaffordable) q.set("include_unaffordable", "1");
    const qs = q.toString();
    return request(`/api/scan/scorecard${qs ? `?${qs}` : ""}`);
  },
  scanReady: (tickers) => request(`/api/scan/ready${tickers ? `?tickers=${tickers}` : ""}`),
  // Kick a detached server-side scan (keeps running if the tab is backgrounded)
  // and poll its status. The refresh POST returns immediately.
  scanRefresh: () => request("/api/scan/refresh", { method: "POST" }),
  scanStatus: () => request("/api/scan/status"),
  // One-time bootstrap of the trailing juice-CAPACITY history (juice_capacity.py)
  // by replaying the scan's juice math over cached bars, so capacity reads on
  // day one instead of ~a month from now. Same detached-job shape as
  // scanRefresh/scanStatus: POST kicks it off, GET polls.
  juiceCapacityBackfill: (opts = {}) =>
    request("/api/scan/juice-capacity-backfill", { method: "POST", body: JSON.stringify(opts) }),
  juiceCapacityBackfillStatus: () => request("/api/scan/juice-capacity-backfill/status"),
  // Calibration rollup over the append-only scan rejection log — including the
  // SHADOW income-floor pass/fail tallies per profile. Read-only telemetry.
  scanRejectionStats: (window) =>
    request(`/api/scan/rejection-stats${window ? `?window=${window}` : ""}`),
  // Gate rejection telemetry — the per-gate calibration rollup (sole-blocker
  // rate, co-block matrix, near-miss distribution). Read-only diagnostics; never
  // pools across gate rulesets.
  gateTelemetry: ({ days, ruleset, symbols } = {}) => {
    const q = new URLSearchParams();
    if (days) {
      const end = new Date();
      const start = new Date(end.getTime() - (days - 1) * 86400000);
      q.set("start", start.toISOString().slice(0, 10));
      q.set("end", end.toISOString().slice(0, 10));
    }
    if (ruleset) q.set("ruleset", ruleset);
    if (symbols) q.set("symbols", symbols);
    const qs = q.toString();
    return request(`/api/scan/gate-telemetry${qs ? `?${qs}` : ""}`);
  },
  // Dry-powder CSP shadow sleeve (csp_dry_powder.py) — a second, distinct
  // income sweep run nightly on idle cash. SHADOW ONLY: never places an
  // order. Read-only rollup; optional days= bounds it to the N most recent
  // stored scan days.
  cspDryPowderSummary: (days) =>
    request(`/api/csp-dry-powder/summary${days ? `?days=${days}` : ""}`),
  // Practice trading (backend/practice_trading.py) — play money, never a real order.
  practice: (ticker) => request(`/api/practice?ticker=${encodeURIComponent(ticker)}`),
  practiceOrder: (order) => request("/api/practice/order", { method: "POST", body: JSON.stringify(order) }),
  practiceCancel: (id) => request("/api/practice/cancel", { method: "POST", body: JSON.stringify({ id }) }),
  practiceExits: (exits) => request("/api/practice/exits", { method: "POST", body: JSON.stringify(exits) }),
  practiceChart: (symbol, frame) =>
    request(`/api/practice/chart?symbol=${encodeURIComponent(symbol)}&frame=${frame}`),
  practiceFutures: () => request("/api/practice/futures"),
  practiceFuturesOrder: (order) =>
    request("/api/practice/futures/order", { method: "POST", body: JSON.stringify(order) }),
  practiceFuturesCancel: (id) =>
    request("/api/practice/futures/cancel", { method: "POST", body: JSON.stringify({ id }) }),
  practiceJournal: (market) => request(`/api/practice/journal?market=${market}`),
  practiceJournalNote: (id, note) =>
    request("/api/practice/journal/note", { method: "POST", body: JSON.stringify({ id, note }) }),
  practiceReset: (starting_cash) =>
    request("/api/practice/reset", { method: "POST", body: JSON.stringify({ starting_cash }) }),
  // Day-trade sleeve (daytrade/ package) — a separate, rules-based intraday
  // strategy for capital too small to fit a CFM position; the rotation
  // regime gate does not feed into it. All read-only: the in-process
  // scheduler is what populates them. `date` defaults to today (server-side,
  // in ET) when omitted. Universe/bars are SHARED (market-wide, no account
  // param — which stocks qualify doesn't depend on account data); signals/
  // trades/budget/trial/enabled are PER ACCOUNT (daytrade/settings.py —
  // one book can run the trial while another sits out), resolved from the
  // X-CFM-Account header every request already carries, same as the rest
  // of this file.
  daytradeUniverse: (date) => request(`/api/daytrade/universe${date ? `?date=${date}` : ""}`),
  // On-demand rescan (forces the nightly screener to run again right now).
  // Detached server-side job, same shape as api.scanRefresh/scanStatus for
  // CFM's own universe: POST kicks it off and returns immediately, GET polls.
  daytradeUniverseRescan: () => request("/api/daytrade/universe/rescan", { method: "POST" }),
  daytradeUniverseRescanStatus: () => request("/api/daytrade/universe/rescan/status"),
  // Last successful screen per trigger ("scheduled" — the once-per-trading-
  // day after-close job — vs "manual" — the last Rescan-now click) — the
  // operator's actual "did last night's job run" answer. SHARED, like
  // daytradeUniverse/Prices.
  daytradeScreenHealth: () => request("/api/daytrade/screen-health"),
  // The handful of DAYTRADE_* tunables the UI displays as text (e.g. "max
  // N/day") — reads the live value instead of a hardcoded string that a
  // config change could silently leave lying. SHARED, like the above.
  daytradeConfig: () => request("/api/daytrade/config"),
  daytradeSignals: (date, symbol) => {
    const q = new URLSearchParams();
    if (date) q.set("date", date);
    if (symbol) q.set("symbol", symbol);
    const qs = q.toString();
    return request(`/api/daytrade/signals${qs ? `?${qs}` : ""}`);
  },
  daytradeBars: (symbol, date) =>
    request(`/api/daytrade/bars/${symbol}${date ? `?date=${date}` : ""}`),
  // The latest ingested 5-min bar per symbol — discrete OHLC candles for the
  // strategy's own breakout/stop rules, NOT a live quote (it freezes outside
  // the 9:30-11:00 ET ingestion window). Use daytradeQuotes below for "what's
  // the current price." SHARED, like daytradeUniverse/Bars above.
  daytradePrices: (date) => request(`/api/daytrade/prices${date ? `?date=${date}` : ""}`),
  // TRUE live quotes for the day's picks — the same centralized quote path
  // (data_handler.latest_quotes) api.tickerStrip reads from, so this can
  // never disagree with the price shown anywhere else in the app. SHARED,
  // like daytradeUniverse/Bars/Prices above.
  daytradeQuotes: (date) => request(`/api/daytrade/quotes${date ? `?date=${date}` : ""}`),
  // Active account's symbols currently armed/in_trade, for a fill/close
  // proximity meter (backend/daytrade/signals.py's current_status —
  // display-only, re-derived from the persisted signals log, never
  // authoritative). Per account, like daytradeSignals/Trades.
  daytradeLiveStatus: (date) => request(`/api/daytrade/live-status${date ? `?date=${date}` : ""}`),
  daytradeTrades: (date) => request(`/api/daytrade/trades${date ? `?date=${date}` : ""}`),
  // Live sizing budget for the ACTIVE ACCOUNT — its own dry powder right
  // now, or the static fallback (see backend/daytrade/budget.py). Always
  // "now", not scoped to the selected date, so it's polled independent of
  // `date`. Per account, unlike daytradeUniverse/daytradeBars above — the
  // account comes from the X-CFM-Account header every request already
  // carries, same as the rest of this file.
  daytradeBudget: () => request("/api/daytrade/budget"),
  // Paper-trading trial progress for the active account
  // (backend/daytrade/trial.py) — aggregated across every day, not scoped
  // to `date`, same as daytradeBudget.
  daytradeTrial: () => request("/api/daytrade/trial"),
  // Running realized paper P&L over the last `days` days (0 = all) — per account.
  // Period rollups (total/year/month/week/day + per-trade rows) and exports
  // (backend/daytrade/report.py). Markdown is the chat-ready pack.
  daytradeReport: () => request("/api/daytrade/report"),
  daytradeExport: (format = "md", view = "trades") =>
    downloadFile(`/api/daytrade/export?format=${format}&view=${view}`,
      format === "csv" ? `daytrade_${view}.csv` : `daytrade_report.${format}`),
  daytradeExportText: () => fetchText("/api/daytrade/export?format=md"),
  daytradePnlSeries: (days = 0) => request(`/api/daytrade/pnl-series?days=${days}`),
  // Whether the day-trade sleeve is turned ON for the active account
  // (backend/daytrade/settings.py — default on for the primary book, off
  // for every other). GET reads it, POST {enabled} sets it.
  daytradeEnabled: () => request("/api/daytrade/enabled"),
  daytradeSetEnabled: (on) =>
    request("/api/daytrade/enabled", { method: "POST", body: JSON.stringify({ enabled: on }) }),
  // The day-trade sleeve's OWN ticker roster (backend/daytrade/tickers.py) —
  // separate from CFM's universe (api.universe above), seeded from it once
  // but independent from then on. SHARED, like daytradeUniverse/Bars.
  daytradeTickers: () => request("/api/daytrade/tickers"),
  daytradeTickersAdd: (ticker) =>
    request("/api/daytrade/tickers/add", { method: "POST", body: JSON.stringify({ ticker }) }),
  daytradeTickersAddBulk: (tickers) =>
    request("/api/daytrade/tickers/add", { method: "POST", body: JSON.stringify({ tickers }) }),
  daytradeTickersRemove: (ticker) =>
    request("/api/daytrade/tickers/remove", { method: "POST", body: JSON.stringify({ ticker }) }),
  // Force a live quote + bars pull for specific stale Ready-to-Enter names, so
  // they can clear the STALE_BLOCKS_GO gate on the next scan.
  refreshReadyQuote: (tickers) =>
    request("/api/scan/refresh-quote", { method: "POST", body: JSON.stringify({ tickers }) }),
  entryGate: (ticker) => request(`/api/entry-gate?ticker=${ticker}`),
  accountGate: (ticker, params = {}) => {
    const q = Object.entries(params)
      .filter(([, v]) => v !== null && v !== undefined && v !== "")
      .map(([k, v]) => `&${k}=${encodeURIComponent(v)}`)
      .join("");
    return request(`/api/account-gate?ticker=${ticker}${q}`);
  },
  rollSuggestion: (ticker) => request(`/api/roll-suggestion?ticker=${ticker}`),
  defend: (ticker) => request(`/api/defend?ticker=${ticker}`),
  universeHealth: (weeklies = false) => request(`/api/universe-health${weeklies ? "?weeklies=1" : ""}`),
  universe: () => request("/api/universe"),
  universeAdd: (ticker, sector) =>
    request("/api/universe/add", { method: "POST", body: JSON.stringify({ ticker, sector }) }),
  universeRemove: (ticker) =>
    request("/api/universe/remove", { method: "POST", body: JSON.stringify({ ticker }) }),
  universeRemoveBulk: (tickers) =>
    request("/api/universe/remove", { method: "POST", body: JSON.stringify({ tickers }) }),
  universeVet: (symbols) =>
    request("/api/universe/vet", { method: "POST", body: JSON.stringify({ symbols }) }),
  universeSync: () => request("/api/universe/sync", { method: "POST" }),
  strikePosture: () => request("/api/strike-posture"),
  setStrikePosture: (posture) =>
    request("/api/strike-posture", { method: "POST", body: JSON.stringify({ posture }) }),
  rollOptions: (ticker) => request(`/api/roll-options?ticker=${ticker}`),
  coverage: (ticker) => request(`/api/coverage?ticker=${ticker}`),
  optionChain: (ticker, strategy = "atr", refresh = false) =>
    request(`/api/option-chain/${ticker}?strategy=${strategy}${refresh ? "&refresh=1" : ""}`),
  // Cash-secured put ticket (schema v22). Separate from optionChain because it
  // answers a different question — not "what do I sell against shares I hold"
  // but "where would I be happy to be assigned". Same Schwab payload underneath.
  putChain: (ticker, refresh = false) =>
    request(`/api/put-chain/${ticker}${refresh ? "?refresh=1" : ""}`),
  putPlacementStatus: () => request("/api/put-placement-status"),
  execute: (payload) => request("/api/execute", { method: "POST", body: JSON.stringify(payload) }),
  // Retire positions holding nothing. Cannot touch a position with any leg, so
  // it can never remove a real holding.
  closeEmptyPositions: (reason) =>
    request("/api/positions/close-empty", { method: "POST", body: JSON.stringify({ reason }) }),
  // Live order lifecycle (used when an order comes back "working"; paper fills immediately).
  orderStatus: (orderId) => request(`/api/order-status?order_id=${encodeURIComponent(orderId)}`),
  cancelOrder: (orderId) => request("/api/order-cancel", { method: "POST", body: JSON.stringify({ order_id: orderId }) }),
  // Truthful status by client_order_ref (incident hotfix): resolves an order whose
  // broker outcome isn't confirmed yet — recovers a missing orderId and never lies
  // (UNKNOWN stays "confirming", a rejection carries Schwab's verbatim reason).
  submissionStatus: (ref) => request(`/api/order-submission-status?ref=${encodeURIComponent(ref)}`),
  positions: () => request("/api/positions"),
  // Full exit: close every open short call, then sell every owned share, in
  // one blocking call (executor.exit_position). Each leg waits for its own
  // fill (live mode included), so this can run well past the default request
  // timeout — give it more room than a normal call.
  exitPosition: (ticker, { exit_reason, exit_note, source_rec_id } = {}) =>
    request(`/api/positions/${encodeURIComponent(ticker)}/exit`, {
      method: "POST",
      body: JSON.stringify({ exit_reason, exit_note, source_rec_id }),
      timeoutMs: 120000,
    }),
  // On-demand live quote for one position (stock + its open short-call legs),
  // bypassing the caches the position card otherwise reads from — the Roll
  // ticket already gets this implicitly; this is the same pull without opening it.
  refreshPositionQuote: (ticker) =>
    request("/api/positions/refresh-quote", { method: "POST", body: JSON.stringify({ ticker }) }),
  // The chrome's ticker strip: spot + distance to each short strike, per open position.
  tickerStrip: () => request("/api/ticker-strip"),
  burn: (ticker) => request(`/api/burn/${ticker}`),
  thetaLedger: (params = "") => request(`/api/theta-ledger${params}`),
  killSwitch: () => request("/api/kill-switch"),
  // Monthly payout tracker: current-month estimate + past months + finalize/paid.
  payouts: () => request("/api/payouts"),
  // Overall + per-ticker P/L split: underlying vs short calls, uncovered gap.
  pnlBreakdown: () => request("/api/pnl-breakdown"),
  finalizePayout: (month, amount, note) =>
    request("/api/payouts/finalize", {
      method: "POST",
      body: JSON.stringify({ month, amount, note }),
    }),
  unfinalizePayout: (month) =>
    request("/api/payouts/unfinalize", { method: "POST", body: JSON.stringify({ month }) }),
  markPayoutPaid: (month, note, amount) =>
    request("/api/payouts/mark-paid", {
      method: "POST",
      body: JSON.stringify({ month, note, amount }),
    }),
  unmarkPayoutPaid: (month) =>
    request("/api/payouts/unmark-paid", { method: "POST", body: JSON.stringify({ month }) }),
  history: () => request("/api/history"),
  // Daily mark-to-market account-value points for the History tab's value chart.
  accountValueHistory: () => request("/api/account-value-history"),
  // Drop stored daily points recorded while the book was wrong (typed reason).
  removeAccountValuePoints: (dates, reason) =>
    request("/api/account-value-history/remove", { method: "POST", body: JSON.stringify({ dates, reason }) }),
  // Raw executions + live position legs, for the History validation table.
  executionsRaw: () => request("/api/executions/raw"),
  // Exports: the Transactions table (CSV) and the full raw execution log (JSON / CSV).
  exportTransactions: () => downloadFile("/api/export/transactions", "transactions.csv"),
  exportExecutions: (format = "json") =>
    downloadFile(`/api/export/executions?format=${format}`, `executions.${format}`),
  // Durable order journal (outside state.json) — real captured stock prices for
  // broker orders the app itself placed, filterable by ticker.
  orderJournal: (ticker) =>
    request(`/api/executions/order-journal${ticker ? `?ticker=${encodeURIComponent(ticker)}` : ""}`),
  // Single-spot position editor: directly set a position's legs.
  setPositionLegs: (ticker, legs, reason) =>
    request("/api/positions/set-legs", { method: "POST", body: JSON.stringify({ ticker, legs, reason }) }),
  // Replace a position's owned-shares mirror with a full date-order replay of
  // its transaction log — fixes drift from a historical trade recovered out
  // of chronological order (see executor.rebuild_shares_from_log).
  rebuildShares: (ticker, reason) =>
    request("/api/positions/rebuild-shares", { method: "POST", body: JSON.stringify({ ticker, reason }) }),
  // Same, for short calls: replaces the live short_calls mirror with a full
  // date-order FIFO replay of sell_short/close_short (see
  // executor.rebuild_short_calls_from_log).
  rebuildShortCalls: (ticker, reason) =>
    request("/api/positions/rebuild-short-calls", { method: "POST", body: JSON.stringify({ ticker, reason }) }),
  // Retroactively tag an already-booked close_short + sell_short as one
  // linked roll — for two legs recovered separately through ingestion that
  // were really one deliberate roll at the broker (see executor.link_as_roll).
  linkAsRoll: (closeId, openId, reason) =>
    request("/api/executions/link-roll", { method: "POST", body: JSON.stringify({ close_id: closeId, open_id: openId, reason }) }),
  // Editable transaction table: apply per-transaction edits + derive position.
  saveTransactions: (edits, ticker) =>
    request("/api/transactions/save", { method: "POST", body: JSON.stringify({ edits, ticker }) }),
  // Void (soft-delete) or restore executions — prune pre-trading/test entries.
  voidExecutions: (ids, reason) =>
    request("/api/executions/void", { method: "POST", body: JSON.stringify({ ids, reason }) }),
  restoreExecutions: (ids) =>
    request("/api/executions/void", { method: "POST", body: JSON.stringify({ ids, restore: true }) }),
  // Rebuild a position's legs from the broker's actual holdings (ground truth).
  // dry_run returns a proposal to review/edit; passing edited `legs` commits it.
  rebuildPosition: (ticker, opts = {}) =>
    request("/api/reconcile/rebuild-position", { method: "POST", body: JSON.stringify({ ticker, ...opts }) }),
  portfolioRisk: () => request("/api/portfolio-risk"),
  dataHealth: () => request("/api/data-health"),
  dataBudget: () => request("/api/data-budget"),
  maintenanceRefresh: () => request("/api/maintenance/refresh", { method: "POST" }),
  refreshHot: () => request("/api/refresh/hot", { method: "POST" }),
  // Force-pull a live quote for one name / a whole sector (ETF + constituents),
  // bypassing the daily cache; returns fresh scorecard rows to patch into the Scan.
  refreshTicker: (ticker) =>
    request("/api/refresh/ticker", { method: "POST", body: JSON.stringify({ ticker }) }),
  refreshSector: (sector) =>
    request("/api/refresh/sector", { method: "POST", body: JSON.stringify({ sector }) }),
  alerts: () => request("/api/alerts"),
  runAlerts: (dryRun) =>
    request("/api/alerts/run", {
      method: "POST",
      body: JSON.stringify(dryRun === undefined ? {} : { dry_run: dryRun }),
    }),
  ackAlert: (id) => request("/api/alerts/ack", { method: "POST", body: JSON.stringify({ id }) }),
  ackAllAlerts: () => request("/api/alerts/ack-all", { method: "POST" }),
  testAlert: () => request("/api/alerts/test", { method: "POST" }),
  // Recommendation trust layer: open recs + the derived trust scoreboard.
  recommendations: () => request("/api/recommendations"),
  runRecommendations: (opts = {}) =>
    request("/api/recommendations/run", { method: "POST", body: JSON.stringify(opts) }),
  dismissRecommendation: (recId, reason, note) =>
    request("/api/recommendations/dismiss", {
      method: "POST",
      body: JSON.stringify({ rec_id: recId, reason, ...(note ? { note } : {}) }),
    }),
  // Toggle pre-approval on a PENDING_SETTLE rec: it auto-submits when its settle
  // window opens, but only if its trigger re-validates at that moment.
  preapproveRecommendation: (recId, approve = true) =>
    request("/api/recommendations/preapprove", {
      method: "POST",
      body: JSON.stringify({ rec_id: recId, approve }),
    }),
  trustScoreboard: () => request("/api/trust-scoreboard"),
  // Circuit-breaker auto-exit permission — per condition (drawdown / ma_fast /
  // ma_slow), default OFF. Granting one lets the engine close the position
  // UNATTENDED the moment that specific condition trips (still through the
  // normal Paper/Live gate). See circuit_breaker.py's AUTO-EXIT PERMISSIONS.
  setCircuitBreakerAutoExit: (condition, on) =>
    request("/api/recommendations/circuit-breaker-auto-exit", {
      method: "POST", body: JSON.stringify({ condition, on }),
    }),
  // Master autopilot switch — on/off for every unattended action, grants untouched.
  getAutopilot: () => request("/api/autopilot"),
  // The adjustable parameters behind the autopilot pop-up (values, defaults, ranges,
  // posture, armed triggers, fixed rules). Saving never turns autopilot on or off.
  // Why autopilot did / didn't act: preconditions, per-position readings, decision log.
  getAutopilotDiagnostics: () => request("/api/autopilot/diagnostics"),
  getAutopilotParams: () => request("/api/autopilot/params"),
  saveAutopilotParams: (body) =>
    request("/api/autopilot/params", { method: "POST", body: JSON.stringify(body) }),
  setAutopilot: (on) =>
    request("/api/autopilot", { method: "POST", body: JSON.stringify({ on }) }),
  // Roll/defend auto-execute permission — per trigger rule (ROLL_SCHEDULED_WEEKLY /
  // ROLL_75PCT / ROLL_EXTRINSIC_CAPTURED / DEFEND_BELOW_STRIKE), default OFF.
  // Granting one lets the engine roll the short UNATTENDED the moment that
  // specific trigger fires (still through the normal Paper/Live gate). See
  // recommendation_auto_execute.py.
  setRollDefendAutoExecute: (triggerRule, on) =>
    request("/api/recommendations/roll-defend-auto-execute", {
      method: "POST", body: JSON.stringify({ trigger_rule: triggerRule, on }),
    }),
  // Classify a coverage miss with a coded reason. The miss stays counted (and
  // still blocks graduation); it stops re-paging and reads as acknowledged.
  acknowledgeMiss: (executionIds, reason, note) =>
    request("/api/recommendations/acknowledge-miss", {
      method: "POST",
      body: JSON.stringify({ execution_ids: executionIds, reason, ...(note ? { note } : {}) }),
    }),
  reconcile: () => request("/api/reconcile"),
  // Trade-history audit: this book's fills vs Schwab's transactions.
  historyAudit: () => request("/api/reconcile/history-audit"),
  runHistoryAudit: () => request("/api/reconcile/history-audit", { method: "POST", body: "{}" }),
  crossBook: () => request("/api/reconcile/cross-book"),
  runCrossBook: () => request("/api/reconcile/cross-book", { method: "POST", body: "{}" }),
  ackCrossBook: (duplicateId, reason) =>
    request("/api/reconcile/cross-book/acknowledge", {
      method: "POST", body: JSON.stringify({ duplicate_id: duplicateId, reason }),
    }),
  ackHistoryFinding: (findingId, reason) =>
    request("/api/reconcile/history-audit/acknowledge", {
      method: "POST", body: JSON.stringify({ finding_id: findingId, reason }),
    }),
  runReconcile: () => request("/api/reconcile", { method: "POST" }),
  verifyFills: (limit) =>
    request("/api/verify-fills", { method: "POST", body: JSON.stringify(limit ? { limit } : {}) }),
  resolveExpiry: (diffId) =>
    request("/api/reconcile/resolve-expiry", { method: "POST", body: JSON.stringify({ diff_id: diffId }) }),
  // A covered call was assigned: book the called-away (short call dropped, shares sold at
  // the strike) from an EQUITY share-reduction diff, and clear it.
  recordCalledAway: (diffId, body = {}) =>
    request("/api/reconcile/record-called-away", {
      method: "POST", body: JSON.stringify({ diff_id: diffId, ...body }),
    }),
  acknowledgeDiff: (diffId, ackReason) =>
    request("/api/reconcile/acknowledge", { method: "POST", body: JSON.stringify({ diff_id: diffId, ack_reason: ackReason }) }),
  // Record an already-executed out-of-band roll from captured fills.
  recordManualRoll: (body) =>
    request("/api/reconcile/record-manual-roll", { method: "POST", body: JSON.stringify(body) }),
  // Rolls booked without a Schwab fill behind them (paper / untransmitted), and
  // the undo for one that never filled — optionally booking the old call's
  // assignment (executor.undo_unfilled_roll).
  unfilledRolls: (ticker) =>
    request(`/api/reconcile/unfilled-rolls?ticker=${encodeURIComponent(ticker)}`),
  undoUnfilledRoll: (body) =>
    request("/api/reconcile/undo-unfilled-roll", { method: "POST", body: JSON.stringify(body) }),
  // The global reconciliation-freeze verdict + minutes staleness (spec §5).
  freezeStatus: () => request("/api/reconcile/freeze-status"),
  // Pending (placed, not yet settled) orders for this book + an on-demand
  // re-poll against Schwab that books a fill the app never got to commit.
  pendingOrders: () => request("/api/orders/pending"),
  // Orders as Schwab sees them (last 24h) + unconfirmed app submissions, and a
  // cancel-by-broker-id that works for an order the app never recorded.
  brokerOrders: () => request("/api/orders/broker"),
  // Clear an order the app sent that never filled (records only — nothing goes to Schwab).
  clearOrder: (body) => request("/api/orders/clear", { method: "POST", body: JSON.stringify(body) }),
  cancelBrokerOrder: (orderId) => request("/api/orders/cancel-broker", { method: "POST", body: JSON.stringify({ order_id: orderId }) }),
  repollPendingOrders: () => request("/api/orders/repoll", { method: "POST" }),
  // Execution ingestion from Schwab transactions (spec §4).
  ingestion: () => request("/api/ingestion"),
  runIngestion: (lookbackDays) =>
    request("/api/ingestion", {
      method: "POST",
      body: JSON.stringify(lookbackDays ? { lookback_days: lookbackDays } : {}),
    }),
  // Adopt one out-of-band broker trade (a proposal) into state.json.
  // stockPrice (optional) is the underlying at fill time — it sets the
  // intrinsic/extrinsic split of an adopted short; without it the whole premium
  // books as extrinsic.
  adoptBrokerTrade: (proposalId, stockPrice) =>
    request("/api/ingestion/adopt", {
      method: "POST",
      body: JSON.stringify({ proposal_id: proposalId,
                             ...(stockPrice != null && stockPrice !== "" ? { stock_price: Number(stockPrice) } : {}) }),
    }),
  // List booked broker_manual adoptions + reverse (undo) one exactly.
  adoptions: () => request("/api/ingestion/adoptions"),
  reverseAdoption: (proposalId) =>
    request("/api/ingestion/reverse", { method: "POST", body: JSON.stringify({ proposal_id: proposalId }) }),
  // Un-forget an already-ingested transaction id (removes only the dedupe
  // marker) so the next "Ingest now" re-classifies it instead of silently
  // skipping it as a duplicate forever — recovery for one wrongly marked
  // "matched" by a known-but-unfulfilled app order id.
  releaseIngested: (transactionIds) =>
    request("/api/ingestion/release", { method: "POST", body: JSON.stringify({ transaction_ids: transactionIds }) }),
  alertSettings: (patch) =>
    request("/api/alerts/settings", { method: "POST", body: JSON.stringify(patch) }),
  pushVapidKey: () => request("/api/push/vapid-key"),
  pushSubscribe: (subscription) =>
    request("/api/push/subscribe", { method: "POST", body: JSON.stringify({ subscription }) }),
  pushUnsubscribe: (endpoint) =>
    request("/api/push/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint }) }),
  pushTest: () => request("/api/push/test", { method: "POST" }),
  version: () => request("/api/version"),
  config: () => request("/api/config"),
  mode: () => request("/api/mode"),
  setMode: (demo) => request("/api/mode", { method: "POST", body: JSON.stringify({ demo }) }),
  liveTrading: () => request("/api/live-trading"),
  setLiveTrading: (enabled) =>
    request("/api/live-trading", { method: "POST", body: JSON.stringify({ enabled }) }),
  accountStatus: () => request("/api/account/status"),
  // Accounts (one book per brokerage account; see backend/accounts.py).
  accounts: () => request("/api/accounts"),
  accountsSummary: (includeArchived = false) =>
    request(`/api/accounts/summary${includeArchived ? "?include_archived=1" : ""}`),
  createAccount: (body) =>
    request("/api/accounts", { method: "POST", body: JSON.stringify(body) }),
  updateAccount: (id, patch) =>
    request(`/api/accounts/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteAccount: (id, purge = false) =>
    request(`/api/accounts/${encodeURIComponent(id)}${purge ? "?purge=1" : ""}`, { method: "DELETE" }),
  setActiveAccountOnServer: (id) =>
    request("/api/accounts/active", { method: "POST", body: JSON.stringify({ id }) }),
  // The brokerage accounts this Schwab login can reach, for the binding picker.
  brokerAccounts: () => request("/api/accounts/broker-accounts"),
  // Start the Schwab consent flow. With an account id it re-consents THAT book's
  // own login (see backend/accounts.py — connections); without one, the shared
  // deployment login.
  schwabAuth: (accountId) => request("/auth/schwab", accountId ? { account: accountId } : {}),
  accountConnections: () => request("/api/accounts/connections"),
  disconnectAccount: (id) =>
    request(`/api/accounts/${encodeURIComponent(id)}/connection`, { method: "DELETE" }),
  authStatus: () => request("/api/auth/status"),
  login: (password) => request("/api/login", { method: "POST", body: JSON.stringify({ password }) }),
  logout: () => request("/api/logout", { method: "POST" }),
  // Fund deck — read-only "title deed" cards for the index funds + its settings.
  fundDeck: () => request("/api/fund-deck"),
  wheelReady: () => request("/api/fund-deck/wheel-ready"),
  // Index-accumulation ledger: contributions, doodads (display only) and their
  // compensating reversals — each an appended event, never an edit.
  indexLedger: () => request("/api/index/ledger"),
  // Step 3 block metrics — SHADOW (zero authority), shown on the Calibration tab.
  indexMetrics: () => request("/api/index/metrics"),
  // Step 5 index roll rules — ADVISORY / shadow; places nothing.
  indexRollAdvice: () => request("/api/index/roll-advice"),
  // Step 7 — the Cashflow game screen in one read.
  indexGame: () => request("/api/index/game"),
  // The 'what if' forecast — an estimate, decides nothing.
  indexForecastDefaults: () => request("/api/index/forecast"),
  // The book vs Schwab (cash, index-fund shares, trades to adopt) — read-only.
  indexSync: () => request("/api/index/sync"),
  // One tap: confirm an assignment Schwab reported (books put_assigned).
  removeCspDuplicate: (orderId) =>
    request("/api/index/csp/duplicates/remove", { method: "POST", body: JSON.stringify({ order_id: orderId }) }),
  adoptCspAssignment: (transactionId) =>
    request("/api/index/csp/assignment", { method: "POST", body: JSON.stringify({ transaction_id: transactionId }) }),
  // CSP auto-roll at 80% captured: its grant + live status (real orders when on).
  // Cost-basis entry planner (zero authority): adjusted cost, next put, step ladder.
  cspLadder: (ticker, budget, reserve) => {
    const q = new URLSearchParams({ ticker });
    if (budget !== "" && budget != null) q.set("budget", budget);
    if (reserve !== "" && reserve != null) q.set("reserve", reserve);
    return request(`/api/index/csp/ladder?${q}`);
  },
  cspShadow: (ticker) => request(`/api/index/csp/shadow${ticker ? `?ticker=${encodeURIComponent(ticker)}` : ""}`),
  callTicket: ({ ticker, kind, strike, expiration }) => {
    const q = new URLSearchParams({ ticker, kind });
    if (strike != null) q.set("strike", strike);
    if (expiration) q.set("expiration", expiration);
    return request(`/api/index/calls/ticket?${q}`);
  },
  cspEntry: () => request("/api/index/csp/entry"),
  placeCspEntry: (t) => request("/api/index/csp/entry", { method: "POST", body: JSON.stringify(t) }),
  cancelCspEntry: (entryId) =>
    request("/api/index/csp/entry/cancel", { method: "POST", body: JSON.stringify({ entry_id: entryId }) }),
  // Covered-call auto-roll at capture: its grant + status (real orders when on).
  callAutoroll: () => request("/api/index/calls/autoroll"),
  setCallAutoroll: (enabled) =>
    request("/api/index/calls/autoroll", { method: "POST", body: JSON.stringify({ enabled }) }),
  cspAutoroll: () => request("/api/index/csp/autoroll"),
  // Which put-entry rules the book runs: v1 (before the Rules Spec) or v2.
  cspRules: () => request("/api/index/csp/rules"),
  setCspRules: (version) =>
    request("/api/index/csp/rules", { method: "POST", body: JSON.stringify({ version }) }),
  // The red-tranche switch (default off): step into a red fund you already hold.
  setRedTranche: (on) =>
    request("/api/index/csp/rules", { method: "POST", body: JSON.stringify({ red_tranche: !!on }) }),
  // …and its sub-switch: also start a red fund you don't hold yet.
  setRedTrancheNew: (on) =>
    request("/api/index/csp/rules", { method: "POST", body: JSON.stringify({ red_tranche_new: !!on }) }),
  // Every open flywheel put and its progress toward the 80% roll point.
  cspProgress: () => request("/api/index/csp/progress"),
  cspRoll: () => request("/api/index/csp/roll"),
  placeCspRoll: (t) => request("/api/index/csp/roll", { method: "POST", body: JSON.stringify(t) }),
  cancelCspRoll: (rollId) =>
    request("/api/index/csp/roll/cancel", { method: "POST", body: JSON.stringify({ roll_id: rollId }) }),
  setCspAutoroll: (enabled) =>
    request("/api/index/csp/autoroll", { method: "POST", body: JSON.stringify({ enabled }) }),
  // The CSP flywheel's suggestion + put campaigns (suggestions only).
  indexCsp: (cadence = "weekly") => request(`/api/index/csp?cadence=${encodeURIComponent(cadence)}`),
  // Schwab deposits -> one-tap contributions (paycheck / bonus / not one).
  indexDeposits: () => request("/api/index/deposits"),
  logDeposit: (transactionId, kind) =>
    request("/api/index/deposits/log", { method: "POST", body: JSON.stringify({ transaction_id: transactionId, kind }) }),
  dismissDeposit: (transactionId) =>
    request("/api/index/deposits/dismiss", { method: "POST", body: JSON.stringify({ transaction_id: transactionId }) }),
  indexForecastGoal: (inputs, byMonth) =>
    request("/api/index/forecast/goal", { method: "POST", body: JSON.stringify({ inputs, by_month: byMonth }) }),
  indexForecastPlans: () => request("/api/index/forecast/plans"),
  saveForecastPlan: (name, inputs) =>
    request("/api/index/forecast/plans", { method: "POST", body: JSON.stringify({ name, inputs }) }),
  deleteForecastPlan: (name) =>
    request(`/api/index/forecast/plans?name=${encodeURIComponent(name)}`, { method: "DELETE" }),
  indexForecast: (inputs) =>
    request("/api/index/forecast", { method: "POST", body: JSON.stringify({ inputs }) }),
  // Step 6 allocation settings (starter / core / scoring mode), per account.
  indexRules: () => request("/api/index/rules"),
  saveAllocationSettings: (values) =>
    request("/api/index/allocation/settings", { method: "POST", body: JSON.stringify({ values }) }),
  // kind: "paycheck" (default) or "bonus" (kept out of the regular pace).
  logContribution: (amount, date, note, kind = "paycheck") =>
    request("/api/index/contribution", { method: "POST", body: JSON.stringify({ amount, date, note, kind }) }),
  logDoodad: (amount, note, date) =>
    request("/api/index/doodad", { method: "POST", body: JSON.stringify({ amount, note, date }) }),
  reverseIndexEntry: (id, reason) =>
    request("/api/index/reverse", { method: "POST", body: JSON.stringify({ id, reason }) }),
  // Strategy mode (per book): SINGLE_STOCK_LEGACY or INDEX_ACCUMULATION.
  strategyMode: () => request("/api/strategy-mode"),
  setStrategyMode: (mode) =>
    request("/api/strategy-mode", { method: "POST", body: JSON.stringify({ mode }) }),
  fundDeckSettings: () => request("/api/fund-deck/settings"),
  saveFundDeckSettings: (values) =>
    request("/api/fund-deck/settings", { method: "POST", body: JSON.stringify({ values }) }),
  saveFundDeckFunds: (sets) =>
    request("/api/fund-deck/funds", { method: "POST", body: JSON.stringify({ sets }) }),
  // Does a ticker suit the wheel? Weeklies, liquidity, volatility rating (advice only).
  vetFund: (ticker) => request(`/api/fund-deck/vet?ticker=${encodeURIComponent(ticker)}`),
  resetFundDeckFunds: () => request("/api/fund-deck/funds/reset", { method: "POST" }),
};
