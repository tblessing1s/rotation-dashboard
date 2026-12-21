import React from "react";
import { api } from "../api.js";
import { Pill, ChartLink, Loading, fmt } from "./ui.jsx";
import { useTradeMode, useNonTransmittingActions, TradeModeBadge, LiveOrderConfirm } from "../tradeMode.jsx";
import { totalDollars } from "../units.js";
import { pageStrikes, useStrikePaging } from "../strikePaging.js";

// Dollar formatter that tolerates nulls (—) for thin/closed quotes.
function dollars(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  return "$" + Number(n).toFixed(2);
}
function bigDollars(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  return "$" + Number(n).toLocaleString(undefined, { maximumFractionDigits: 0 });
}

// Shares-primary: the base leg is 100 real shares and the weekly short is a
// COVERED CALL written against them. LEAP entry is retired (see config.
// LEGACY_LEAP_READONLY), so these are the only actions this ticket offers.
const ACTION_LABELS = {
  // Shares + first call on ONE ticket (both fill together or neither does) —
  // the default entry, so the shares are never held without their call.
  buy_write: "Open covered — buy 100 shares + sell call (one ticket)",
  buy_shares: "Buy shares only (no call yet)",
  sell_short: "Sell covered call (weekly)",
  close_short: "Close / roll covered call",
};

/**
 * Option chain viewer + order ticket. Auto-detects the next action from the
 * user's current position, auto-picks an ATR-suggested weekly strike, shows
 * whether IV is rich vs realized vol, and estimates the covered-call yield on
 * the share cost. The user typically only sets quantity, then executes straight
 * from the chain (or just fills the form).
 */
export default function OptionChainModal({ ticker, accountGate, needsManualReason, onExecute, onClose }) {
  const [chain, setChain] = React.useState(null);
  const [error, setError] = React.useState(null);
  const paging = useStrikePaging();
  const [loading, setLoading] = React.useState(true);
  const [manualReason, setManualReason] = React.useState("");
  const [weeklyStrike, setWeeklyStrike] = React.useState(null);
  // The short's expiration is selectable now that the chain offers this week's
  // AND next week's weekly — a strike alone is ambiguous across the two weeks.
  const [weeklyExp, setWeeklyExp] = React.useState(null);
  const [action, setAction] = React.useState(null);
  const [qty, setQty] = React.useState("");
  const [funding, setFunding] = React.useState("contribution");
  const [execErr, setExecErr] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  // Level 5 (Account & Juice): entries must store a line-in-the-sand price, and
  // a blocked gate needs a typed, logged override reason before executing.
  const [cbPrice, setCbPrice] = React.useState("");
  const [overrideReason, setOverrideReason] = React.useState("");
  const tradeMode = useTradeMode(); // "paper" | "live" | null — is this ticket routed to Schwab?
  // Some actions never transmit even in live mode (the equity path is
  // preview-only). The confirm dialog must say so rather than promise a send.
  const nonTransmitting = useNonTransmittingActions();
  const [pendingLive, setPendingLive] = React.useState(null); // live order awaiting explicit confirm
  // Live bid/ask freshness: the chain is re-pulled every QUOTE_POLL_MS while the
  // modal is open, so the operator prices off current quotes. lastUpdated/nowTs
  // drive the "quotes Ns ago" indicator; the backend re-prices at send regardless.
  const [lastUpdated, setLastUpdated] = React.useState(null);
  const [nowTs, setNowTs] = React.useState(() => Date.now());

  React.useEffect(() => {
    const sug = accountGate?.suggested_circuit_breaker?.price;
    if (sug != null) setCbPrice(String(sug));
  }, [accountGate]);

  React.useEffect(() => {
    let live = true;
    setLoading(true); setError(null);
    api.optionChain(ticker)
      .then((c) => {
        if (!live) return;
        setChain(c);
        // Default the short to the entry/comparison week's suggested strike,
        // falling back to the flat strike list for older chain payloads.
        const groups = c.weekly?.expirations
          || (c.weekly ? [{ expiration: c.weekly.expiration, strikes: c.weekly.strikes || [] }] : []);
        // Index mode flags the ENTRY week (Mon–Wed this week, Thursday on next
        // week's); otherwise the comparison (full) week.
        const cmp = groups.find((g) => g.is_entry) || groups.find((g) => g.is_comparison) || groups[0];
        const sug = cmp?.strikes?.find((s) => s.suggested) || cmp?.strikes?.[0];
        setWeeklyExp(cmp?.expiration ?? null);
        setWeeklyStrike(sug ? sug.strike : null);
        // An entry defaults to the one-ticket buy-write: shares + first call on a
        // single net order, so there is no uncovered stretch between two fills.
        // "Buy shares only" stays available (e.g. scaling toward a lot).
        const sa = c.suggested_action;
        setAction(sa === "buy_shares" || !ACTION_LABELS[sa] ? "buy_write" : sa);
        const defQty =
          sa === "close_short" && c.position?.open_short?.contracts ? c.position.open_short.contracts
          : c.quantity_default ?? 1;
        setQty(String(defQty));
        setLastUpdated(Date.now());
      })
      .catch((e) => { if (live) setError(e.message); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [ticker]);

  // Live bid/ask poll: re-pull the chain so the displayed quotes track the market.
  // Only the chain data is replaced — the operator's action/strike/qty selections
  // are separate state and persist. Paused while an order is in flight or a live
  // confirm is open so prices don't shift under the ticket; the backend re-prices
  // off a fresh quote at send anyway.
  //
  // CADENCE IS A BUDGET DECISION, not a UI one. The chain is the heaviest call in
  // the Schwab API and this poll asks for a forced pull, so an open ticket spends
  // a steady share of the paced request budget re-fetching strikes that did not
  // change — with the order that follows queued behind it. The server also floors
  // forced pulls per ticker (config.CHAIN_LIVE_REFRESH_MIN_SECONDS), so a faster
  // interval here would only re-serve the same cached chain. A hidden tab polls
  // nothing at all: a ticket parked in a background tab is not watching prices.
  const QUOTE_POLL_MS = 20000;
  React.useEffect(() => {
    if (error) return undefined;
    let alive = true;
    const id = setInterval(() => {
      if (busy || pendingLive) return;
      if (typeof document !== "undefined" && document.hidden) return;
      api.optionChain(ticker, "atr", true)
        .then((c) => { if (alive) { setChain(c); setLastUpdated(Date.now()); } })
        .catch(() => { /* transient poll failure — keep the last good chain */ });
    }, QUOTE_POLL_MS);
    return () => { alive = false; clearInterval(id); };
  }, [ticker, error, busy, pendingLive]);

  // 1s tick so the "quotes Ns ago" freshness label counts up between polls.
  React.useEffect(() => {
    const id = setInterval(() => setNowTs(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);

  const weekly = chain?.weekly;
  const iv = chain?.iv;
  const position = chain?.position;
  const openShort = position?.open_short;
  // Management-only (RED tape): entries are blocked, so the only move is closing
  // or rolling the open covered call.
  const mgmt = !!chain?.management_only;
  const sharesPerLot = chain?.shares_per_lot || 100;
  const actionOptions = mgmt
    ? {
        ...(position?.open_short_count ? { close_short: ACTION_LABELS.close_short } : {}),
      }
    : {
        // buy_write / buy_shares always available (establish OR scale the base);
        // covered call once a base is held; roll/close when a short is open.
        buy_write: ACTION_LABELS.buy_write,
        buy_shares: ACTION_LABELS.buy_shares,
        ...(position?.has_shares ? { sell_short: ACTION_LABELS.sell_short } : {}),
        ...(position?.open_short_count ? { close_short: ACTION_LABELS.close_short } : {}),
      };
  const showPayoff = !mgmt && action !== "close_short";
  // Weekly expiration groups: this week's boundary and next week's. Older chain
  // payloads (no `expirations`) collapse to a single group over weekly.strikes.
  const weeklyGroups = weekly?.expirations
    || (weekly ? [{ expiration: weekly.expiration, dte: weekly.dte, is_comparison: true, strikes: weekly.strikes || [] }] : []);
  const chosenGroup = weeklyGroups.find((g) => g.expiration === weeklyExp) || weeklyGroups[0] || null;
  const chosenWeekly = chosenGroup?.strikes?.find((s) => s.strike === weeklyStrike) || null;
  const qtyNum = Number(qty) || 0;
  const weeklyJuice = chosenWeekly?.extrinsic != null ? totalDollars(chosenWeekly.extrinsic, qtyNum) : null;

  // Shares-primary economics: a 100-share base costs spot × 100 × lots; the
  // covered-call yield is the weekly time premium (the chosen/suggested weekly's
  // extrinsic) as a % of share cost. Owning shares outright, there is nothing to
  // pay back — no extrinsic to cover, no burn.
  const sharesEntry = action === "buy_shares";
  const buyWrite = action === "buy_write";
  // Index accumulation (per-book strategy mode): a plain share buy is entered in
  // SHARES — partial blocks allowed, default one 100-share lot — and every buy
  // names where its cash came from (the backend's Martingale guard checks it).
  const indexMode = chain?.strategy_mode === "INDEX_ACCUMULATION";
  const shareUnits = indexMode && sharesEntry;
  const shareCount = shareUnits ? qtyNum : qtyNum * sharesPerLot;
  const coveredLots = Math.floor(shareCount / sharesPerLot);
  const spot = chain?.underlying_price ?? null;
  const sharesCost = spot != null ? spot * shareCount : null;
  const ccPremiumPs = chosenWeekly?.extrinsic ?? null;
  const ccWeeklyPremium = ccPremiumPs != null ? ccPremiumPs * sharesPerLot * coveredLots : null;
  // Switching between a block-counted ticket (buy-write: 1 = one block) and the
  // share-counted index buy keeps the same size: 1 block <-> 100 shares.
  const prevShareUnits = React.useRef(shareUnits);
  React.useEffect(() => {
    if (prevShareUnits.current === shareUnits) return;
    prevShareUnits.current = shareUnits;
    setQty((q) => {
      const n = Number(q) || 0;
      return shareUnits ? String((n || 1) * sharesPerLot)
        : String(Math.max(1, Math.floor((n || sharesPerLot) / sharesPerLot)));
    });
  }, [shareUnits, sharesPerLot]);
  const ccYieldPct = ccPremiumPs != null && spot ? (ccPremiumPs / spot) * 100 : null;

  function buildPayload() {
    const base = { action, ticker: chain.ticker, contracts: qtyNum };
    if (chain.underlying_price != null) base.stock_price = chain.underlying_price;
    if (action === "buy_shares") {
      // The 100-share base leg (schema v20). The executor's buy_shares reads `qty`
      // (a share count); "Quantity" here is 100-share lots, so qty = lots × 100.
      // The covered call is a SEPARATE next step (sell_short) — not on this ticket.
      base.qty = shareCount;
      if (shareUnits) base.contracts = coveredLots;
      if (indexMode) base.funding_source = funding;
      if (!indexMode && cbPrice !== "" && !Number.isNaN(Number(cbPrice))) base.circuit_breaker_price = Number(cbPrice);
      if (overrideReason.trim()) base.override_reason = overrideReason.trim();
    } else if (action === "buy_write" && chosenWeekly) {
      // Shares + the chosen call on ONE net order. qty is shares (lots × 100);
      // one call per lot. The backend re-prices both legs off fresh quotes.
      base.qty = qtyNum * sharesPerLot;
      base.contracts = qtyNum;
      if (indexMode) base.funding_source = funding;
      if (chain.underlying_price != null) base.price_per_share = chain.underlying_price;
      base.strike = chosenWeekly.strike;
      const exp = chosenWeekly.expiration || chosenGroup?.expiration || weekly?.expiration;
      if (exp) base.expiration = exp;
      if (chosenWeekly.symbol) base.option_symbol = chosenWeekly.symbol;
      if (chosenWeekly.mark != null) base.premium_per_share = chosenWeekly.mark;
      if (!indexMode && cbPrice !== "" && !Number.isNaN(Number(cbPrice))) base.circuit_breaker_price = Number(cbPrice);
      if (overrideReason.trim()) base.override_reason = overrideReason.trim();
    } else if (action === "sell_short" && chosenWeekly) {
      base.strike = chosenWeekly.strike;
      const sellExp = chosenWeekly.expiration || chosenGroup?.expiration || weekly?.expiration;
      if (sellExp) base.expiration = sellExp;
      if (chosenWeekly.symbol) base.option_symbol = chosenWeekly.symbol;
      if (chosenWeekly.mark != null) base.premium_per_share = chosenWeekly.mark;
    } else if (action === "close_short" && openShort) {
      base.strike = openShort.strike;
      base.contracts = qtyNum || openShort.contracts;
      if (openShort.expiration) base.expiration = openShort.expiration;
      if (openShort.symbol) base.option_symbol = openShort.symbol;
      if (openShort.current_mark != null) base.close_price_per_share = openShort.current_mark;
    }
    if (needsManualReason && manualReason.trim()) base.manual_reason = manualReason.trim();
    return base;
  }

  const isEntry = action === "buy_shares" || action === "buy_write";
  const gateBlocked = isEntry && accountGate && !accountGate.pass;
  const canExecute =
    qtyNum > 0 &&
    (!gateBlocked || overrideReason.trim().length > 0) &&
    (!needsManualReason || manualReason.trim().length > 0) &&
    ((action === "buy_shares") ||
      (action === "buy_write" && chosenWeekly) ||
      (action === "sell_short" && chosenWeekly) ||
      (action === "close_short" && openShort));

  function execute() {
    const payload = buildPayload();
    // Gate on an explicit confirmation unless we KNOW this is paper — an
    // unresolved mode (null) errs toward confirming so a live order can't slip
    // through on a stray click when the mode fetch is slow or failed.
    if (tradeMode !== "paper") { setPendingLive(payload); return; }
    doExecute(payload);
  }

  async function doExecute(payload) {
    setBusy(true); setExecErr(null);
    try {
      await onExecute?.(payload);
      setPendingLive(null);
      onClose?.();
    } catch (e) { setExecErr(e.message); setPendingLive(null); }
    finally { setBusy(false); }
  }

  const regimeBanner =
    chain?.regime === "green" ? "GREEN — uptrend"
    : chain?.regime === "yellow" ? "YELLOW — caution"
    : chain?.regime;
  const ivStatus = { rich: "green", cheap: "red", fair: "yellow" }[iv?.premium] || "unknown";

  return (
    <>
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      role="dialog" aria-modal="true" onClick={onClose}
    >
      <div
        className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-xl border border-slate-700 bg-slate-900 p-5 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-slate-100">Option Chain · {ticker}<ChartLink ticker={ticker} size="h-3.5 w-3.5" className="ml-1 align-middle" /></h2>
          <button onClick={onClose} className="rounded-lg px-2 py-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200">✕</button>
        </div>

        {loading && <Loading label="Loading chain…" className="py-8" />}

        {error && (
          <div className="rounded-lg border border-rose-800 bg-rose-500/10 p-4 text-sm text-rose-200">
            <p className="font-semibold">Could not load chain</p>
            <p className="mt-1 text-rose-300">{error}</p>
            <button onClick={onClose} className="mt-3 rounded-lg border border-rose-700 px-3 py-1.5 text-rose-200 hover:bg-rose-500/10">Close</button>
          </div>
        )}

        {chain && !loading && !error && (
          <div className="space-y-4">
            {/* Regime + IV banner */}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950 p-3 text-sm">
              <div className="flex items-center gap-2">
                <span className="text-slate-400">Regime</span>
                <Pill status={chain.regime}>{regimeBanner}</Pill>
                <span className="text-slate-400">
                  {chain.index_rule ? chain.index_rule.label : (
                    <>
                      {chain.posture && <span className="mr-1 capitalize">{chain.posture}</span>}
                      {chain.atr_mult}×ATR{chain.itm_pct != null ? ` / ${(chain.itm_pct * 100).toFixed(0)}% ITM floor` : ""}
                    </>
                  )}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-slate-400">IV</span>
                <Pill status={ivStatus}>{iv?.premium || "?"}</Pill>
                {chain.underlying_price != null && <span className="text-slate-400">Spot {dollars(chain.underlying_price)}</span>}
              </div>
            </div>
            {iv?.label && <p className="-mt-2 px-1 text-xs text-slate-500">{iv.label}</p>}

            {mgmt && (
              <div className="rounded-lg border border-rose-800 bg-rose-500/10 p-3 text-sm text-rose-200">
                Market is <span className="font-semibold">RED</span> — new entries are blocked. You can
                still close or roll an open short to de-risk and exit.
              </div>
            )}

            {/* Order ticket — auto-detected action, quantity, payoff, execute */}
            <div className="rounded-lg border border-sky-800 bg-sky-500/5 p-3">
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="text-xs uppercase tracking-wide text-sky-400">Order (auto-detected)</span>
                <div className="flex items-center gap-2">
                  {lastUpdated != null && (
                    <span
                      className="flex items-center gap-1 text-[11px] text-slate-500"
                      title="Live bid/ask — the chain re-pulls every ~10s, and the order re-prices off a fresh quote when you send"
                    >
                      <span className="h-1.5 w-1.5 rounded-full bg-emerald-400/80" aria-hidden />
                      quotes {Math.max(0, Math.round((nowTs - lastUpdated) / 1000))}s ago
                    </span>
                  )}
                  <TradeModeBadge mode={tradeMode} />
                </div>
              </div>
              <p className="mb-3 text-xs text-slate-400">{chain.action_reason}</p>
              {tradeMode === "paper" && (
                <p className="-mt-2 mb-3 text-[11px] text-amber-300/90">
                  Paper mode — this is logged to your ledger only; no order reaches Schwab.
                </p>
              )}
              <div className="grid grid-cols-2 gap-3 text-sm">
                <label className="text-slate-400">Action
                  <select
                    value={action || ""}
                    onChange={(e) => setAction(e.target.value)}
                    disabled={Object.keys(actionOptions).length <= 1}
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100 disabled:opacity-60"
                  >
                    {Object.entries(actionOptions).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                </label>
                <label className="text-slate-400">Quantity ({shareUnits ? "shares — 100 = one block" : isEntry ? "100-share lots" : "contracts"})
                  <input
                    value={qty}
                    onChange={(e) => setQty(e.target.value.replace(/[^0-9]/g, ""))}
                    inputMode="numeric"
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
                  />
                </label>
              </div>
              {indexMode && isEntry && (
                <label className="mt-2 block text-sm text-slate-400">Paid from
                  <select
                    value={funding}
                    onChange={(e) => setFunding(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
                  >
                    <option value="contribution">Contributions (paychecks)</option>
                    <option value="extrinsic">Call income (realized premium)</option>
                    <option value="dividend">Dividends</option>
                    <option value="swap_proceeds">Swap proceeds</option>
                    <option value="reserve_excess">Released reserve excess</option>
                  </select>
                  <span className="mt-0.5 block text-[11px] text-slate-500">
                    Never roll-down credits — that money is owed back if the price recovers.
                  </span>
                </label>
              )}

              {/* Level 5 (Account & Juice): circuit breaker is REQUIRED at entry;
                  a blocked gate needs a typed override reason, logged with the fill. */}
              {isEntry && (
                <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950 p-3">
                  {/* Index mode runs no circuit breakers — never sells on its own —
                      so there is no line-in-the-sand to set. */}
                  {indexMode ? (
                    <p className="text-xs text-slate-500">
                      Index mode: no exit line — the dashboard never sells on its own.
                    </p>
                  ) : (<>
                  <label className="text-sm text-slate-400">
                    Circuit breaker — line-in-the-sand exit price (required)
                    <input
                      value={cbPrice}
                      onChange={(e) => setCbPrice(e.target.value.replace(/[^0-9.]/g, ""))}
                      inputMode="decimal"
                      placeholder="e.g. 131.00"
                      className="mt-1 w-40 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
                    />
                  </label>
                  <p className="mt-1 text-xs text-slate-500">
                    Default: max(MA50, entry − 2×ATR)
                    {accountGate?.suggested_circuit_breaker?.price != null &&
                      ` = ${accountGate.suggested_circuit_breaker.price}`}
                    . Close at/below this = exit, no debate (CIRCUIT_BREAKER alert).
                  </p>
                  {accountGate?.suggested_circuit_breaker?.below_trend && (
                    <p className="mt-2 rounded-lg border border-amber-800 bg-amber-500/10 px-2 py-1.5 text-xs text-amber-300">
                      ⚠ Below trend: spot{" "}
                      {accountGate.suggested_circuit_breaker.spot != null &&
                        `$${accountGate.suggested_circuit_breaker.spot} `}
                      is under its 50-day MA
                      {accountGate.suggested_circuit_breaker.ma50 != null &&
                        ` ($${accountGate.suggested_circuit_breaker.ma50})`}
                      {accountGate.suggested_circuit_breaker.capped
                        ? ". The MA50 stop would sit above spot, so the suggestion is capped just below price — a new position here starts on a very tight leash. Consider whether to enter at all."
                        : "."}
                    </p>
                  )}
                  </>)}
                  {gateBlocked && (
                    <div className="mt-3 rounded-lg border border-rose-800 bg-rose-500/10 p-2">
                      <p className="text-xs font-semibold text-rose-300">
                        Level 5 gate BLOCKED: {accountGate.blocking_failures.join(", ")}
                      </p>
                      <label className="mt-2 block text-xs text-rose-200">
                        Type a reason to override (logged on the execution record):
                        <input
                          value={overrideReason}
                          onChange={(e) => setOverrideReason(e.target.value)}
                          placeholder="why this entry is justified anyway"
                          className="mt-1 w-full rounded-lg border border-rose-700 bg-slate-950 px-3 py-1.5 text-slate-100"
                        />
                      </label>
                    </div>
                  )}
                </div>
              )}

              {/* Payoff estimate — entry context only; irrelevant when exiting.
                  The covered-call economics: what the shares cost and what a week
                  of premium on them is worth. */}
              {showPayoff && (
                <>
                  <div className="mt-3 grid grid-cols-3 gap-2 rounded-lg border border-slate-800 bg-slate-950 p-3 text-center">
                    <div>
                      <div className="text-[10px] uppercase tracking-wide text-slate-500">Shares cost ({shareCount} sh)</div>
                      <div className="text-base font-semibold text-amber-300">{bigDollars(sharesCost)}</div>
                    </div>
                    <div>
                      <div className="text-[10px] uppercase tracking-wide text-slate-500">Est. weekly premium</div>
                      <div className="text-base font-semibold text-emerald-300">{bigDollars(ccWeeklyPremium)}</div>
                    </div>
                    <div>
                      <div className="text-[10px] uppercase tracking-wide text-slate-500">Covered-call yield</div>
                      <div className="text-base font-semibold text-slate-100">{ccYieldPct != null ? `${ccYieldPct.toFixed(2)}%/wk` : "—"}</div>
                    </div>
                  </div>
                  <p className="mt-1 text-[11px] text-slate-500">
                    Covered call on {coveredLots} × {sharesPerLot} shares: weekly time premium ÷ share cost.
                    {sharesEntry ? " The call is NOT on this ticket — until you sell it, the shares are uncovered." : ""}
                    {buyWrite ? " Shares and call go as ONE ticket — both fill together or neither does, so the shares are never uncovered." : ""}
                  </p>
                </>
              )}

              {needsManualReason && (
                <label className="mt-3 block text-xs text-amber-200">
                  No recommendation is behind this move — log why you're acting now
                  (feeds the trust layer so the rules can learn from it):
                  <textarea
                    value={manualReason}
                    onChange={(e) => setManualReason(e.target.value)}
                    placeholder="e.g. rotating out ahead of an earnings gap risk"
                    rows={2}
                    className="mt-1 w-full rounded-lg border border-amber-700 bg-slate-950 px-3 py-1.5 text-sm text-slate-100"
                  />
                </label>
              )}
              <div className="mt-3 flex items-center justify-end gap-2">
                <button onClick={onClose} className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-300 hover:bg-slate-800">
                  Cancel
                </button>
                <button
                  onClick={execute}
                  disabled={!canExecute || busy}
                  className="rounded-lg bg-emerald-500/20 px-4 py-2 text-sm font-semibold text-emerald-300 hover:bg-emerald-500/30 disabled:opacity-40"
                >
                  {busy
                    ? "Executing…"
                    : `${action === "open_position_atomic" || isEntry
                        ? "Open position"
                        : `Execute ${ACTION_LABELS[action]?.split(" ")[0] || ""}`} & log${tradeMode === "paper" ? " (paper)" : ""}`}
                </button>
              </div>
              {execErr && <p className="mt-2 text-right text-xs text-rose-400">{execErr}</p>}
            </div>

            {/* Shares base — the 100-share long leg (shares-primary). No strike to
                pick; you buy at market, so this is a plain cost summary. */}
            {sharesEntry && (
              <div className="rounded-lg border border-sky-700 bg-slate-950 p-3">
                <div className="mb-1 flex items-center justify-between">
                  <h3 className="text-sm font-semibold text-slate-200">Shares base (buy at market)</h3>
                  <span className="text-xs text-slate-500">delta 1.0 · no extrinsic · no expiry</span>
                </div>
                <div className="text-sm text-slate-300">
                  {shareUnits ? null : <>{qtyNum} × {sharesPerLot} = </>}<span className="font-semibold text-slate-100">{shareCount} shares</span>
                  {spot != null && <> @ {dollars(spot)} = <span className="font-semibold text-slate-100">{bigDollars(sharesCost)}</span></>}
                </div>
                <p className="mt-1 text-xs text-slate-500">
                  Buy the base first; once it's held, sell the weekly covered call (below) as the next step.
                </p>
              </div>
            )}

            {/* Open short buyback (only when rolling/closing) */}
            {openShort && (
              <div className={`rounded-lg border bg-slate-950 p-3 ${action === "close_short" ? "border-sky-700" : "border-slate-800"}`}>
                <h3 className="mb-2 text-sm font-semibold text-slate-200">Open short (buy to close)</h3>
                <div className="text-sm text-slate-300">
                  {fmt(openShort.strike, 2)} · {openShort.contracts}c · {openShort.dte} DTE · est. buyback{" "}
                  <span className="font-semibold text-slate-100">{dollars(openShort.current_mark)}/sh</span>
                </div>
              </div>
            )}

            {/* Weekly short — this week's boundary AND next week's. The comparison
                week (full DTE) is the default so the Level-5 juice gate prices
                against a real week's premium, not a 1–2 DTE stub. */}
            {!mgmt && (
            <div className={`rounded-lg border bg-slate-950 p-3 ${action === "sell_short" || action === "open_position_atomic" || isEntry ? "border-sky-700" : "border-slate-800"}`}>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-sm font-semibold text-slate-200">
                  Weekly covered call ({weekly?.posture || "…"}-suggested)
                  {sharesEntry && <span className="ml-1 text-xs font-normal text-slate-500">— sell after the shares fill</span>}
                  {buyWrite && <span className="ml-1 text-xs font-normal text-emerald-400">— on the same ticket as the shares</span>}
                </h3>
                {weekly && (
                  <span className="text-xs text-slate-500">
                    {weekly.index_rule ? `${weekly.index_rule.light} · ATR ${fmt(weekly.atr, 2)} · same as the Farm` : (
                      <>
                        {weekly.atr_mult}×ATR {fmt(weekly.atr, 2)}
                        {weekly.itm_pct != null ? ` / ${(weekly.itm_pct * 100).toFixed(0)}% ITM floor` : ""}
                      </>
                    )}
                  </span>
                )}
              </div>
              {weeklyGroups.some((g) => g.strikes?.length) ? (
                weeklyGroups.map((g, gi) => (
                  <div key={g.expiration ?? gi} className="mb-3 last:mb-0">
                    <div className="mb-1 flex items-center gap-2 text-xs text-slate-400">
                      <span className="font-semibold text-slate-300">{gi === 0 ? "This week" : "Next week"}</span>
                      <span className="text-slate-500">
                        {g.expiration ? `exp ${g.expiration} · ` : ""}{g.dte} DTE
                      </span>
                      {g.is_entry && (
                        <span className="rounded bg-sky-500/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-sky-300"
                              title="New positions sell this week's weekly Mon–Wed, next week's from Thursday on">
                          Entry week
                        </span>
                      )}
                      {g.is_comparison && (
                        <span className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-emerald-300">
                          Juice comparison
                        </span>
                      )}
                    </div>
                    {g.strikes?.length ? (
                      <>
                        <div className="grid grid-cols-[auto_repeat(5,1fr)] gap-2 text-xs uppercase tracking-wide text-slate-500">
                          <span className="w-6" /><span>Strike</span><span>Delta</span><span>Bid / Ask</span><span>Mark</span><span>Extrinsic</span>
                        </div>
                        {pageStrikes(g.strikes, paging.visible(g.expiration)).map((s) => {
                          const selected = g.expiration === weeklyExp && s.strike === weeklyStrike;
                          return (
                            <label
                              key={`${g.expiration}-${s.strike}`}
                              className={`grid grid-cols-[auto_repeat(5,1fr)] items-center gap-2 rounded-lg px-1 py-1 ${
                                selected ? "bg-emerald-500/10" : "hover:bg-slate-800/50"
                              }`}
                            >
                              <input
                                type="radio" name="weekly-strike"
                                checked={selected}
                                onChange={() => { setWeeklyExp(g.expiration); setWeeklyStrike(s.strike); }}
                                className="accent-emerald-400"
                              />
                              <span className="text-sm font-semibold tabular-nums text-slate-100">
                                {fmt(s.strike, 2)}
                                {s.suggested && <span className="ml-1 text-[10px] font-normal text-emerald-400">SUGGESTED</span>}
                              </span>
                              <span className="text-sm tabular-nums text-slate-400">{fmt(s.delta, 2)}</span>
                              <span className="text-sm tabular-nums text-slate-300">{dollars(s.bid)} / {dollars(s.ask)}</span>
                              <span className="text-sm tabular-nums text-slate-400">{dollars(s.mark)}</span>
                              <span className="text-sm tabular-nums text-emerald-300">{dollars(s.extrinsic)}</span>
                            </label>
                          );
                        })}
                        {g.strikes.length > paging.visible(g.expiration) && (
                          <button
                            type="button"
                            onClick={() => paging.more(g.expiration)}
                            className="mt-1 w-full rounded-lg border border-slate-700 py-1 text-xs text-slate-300 hover:bg-slate-800/50"
                          >
                            Show more strikes ({g.strikes.length - paging.visible(g.expiration)} more)
                          </button>
                        )}
                      </>
                    ) : <p className="text-sm text-slate-400">No strikes available.</p>}
                  </div>
                ))
              ) : <p className="text-sm text-slate-400">No weekly strikes available.</p>}
            </div>
            )}
          </div>
        )}
      </div>
    </div>
    {pendingLive && (
      <LiveOrderConfirm
        payload={pendingLive}
        busy={busy}
        nonTransmitting={nonTransmitting}
        onConfirm={() => doExecute(pendingLive)}
        onCancel={() => setPendingLive(null)}
      />
    )}
    </>
  );
}
