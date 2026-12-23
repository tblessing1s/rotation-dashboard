import React from "react";
import { api } from "../api.js";
import { useLivePrices } from "../livePrices.js";
import TradeChart, { readFrame } from "./TradeChart.jsx";
import { ChartLink, ErrorState, Loading, pctSigned, useApi } from "./ui.jsx";

// Practice trading (backend/practice_trading.py): buy and sell shares by hand with
// PLAY MONEY at live prices. Nothing on this screen can reach Schwab — it says so
// at the top, because the rest of the app can place real orders.

export const usd = (n) => (n == null ? "—"
  : `${n < 0 ? "−" : ""}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
export const gain = (n) => (n == null ? "—" : `${n > 0 ? "+" : ""}${usd(n)}`);
export const tone = (n) => (n > 0 ? "text-emerald-300" : n < 0 ? "text-rose-300" : "text-slate-300");
export const when = (iso) => new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
export const newId = () => `${Date.now()}-${Math.random().toString(36).slice(2)}`;

export function LiveBadge({ on }) {
  return on
    ? <span className="text-xs font-semibold text-emerald-300">● Streaming live</span>
    : <span className="text-xs text-slate-400">○ Updating every few seconds</span>;
}

export function Box({ title, right, children }) {
  return (
    <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3 shadow-lg shadow-black/30">
      {title && <div className="mb-2 flex items-baseline justify-between gap-2"><span className="text-sm font-bold text-slate-200">{title}</span>{right}</div>}
      {children}
    </div>
  );
}

export function Figure({ label, value, cls = "text-slate-100" }) {
  return (
    <div className="rounded-xl bg-slate-950 p-2 text-center">
      <div className={`text-base font-bold tabular-nums ${cls}`}>{value}</div>
      <div className="text-[11px] text-slate-400">{label}</div>
    </div>
  );
}

function StartOver({ onDone }) {
  const [open, setOpen] = React.useState(false);
  const [cash, setCash] = React.useState("10000");
  const [error, setError] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const go = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.practiceReset(Number(cash));
      setOpen(false);
      onDone();
    } catch (e) { setError(e.message); } finally { setBusy(false); }
  };
  if (!open) {
    return <button type="button" onClick={() => setOpen(true)} className="py-2 text-xs text-slate-400 underline">Start over with new practice cash</button>;
  }
  return (
    <Box title="Start over">
      <p className="mb-2 text-xs text-slate-400">This clears your practice positions and trades (shares and futures), and sets a new cash amount. Finished trades stay in your journal.</p>
      <div className="flex flex-wrap items-center gap-2">
        <label className="text-sm text-slate-300">Cash ${" "}
          <input type="number" inputMode="decimal" value={cash} onChange={(e) => setCash(e.target.value)}
                 className="w-28 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-base text-slate-100" />
        </label>
        <button type="button" disabled={busy || !cash} onClick={go} className="rounded-lg bg-rose-600 px-3 py-2 text-sm font-semibold text-white disabled:opacity-40">Start over</button>
        <button type="button" onClick={() => setOpen(false)} className="rounded-lg bg-slate-800 px-3 py-2 text-sm text-slate-300">Cancel</button>
      </div>
      {error && <p role="alert" className="mt-2 text-sm text-rose-300">{error}</p>}
    </Box>
  );
}

// The last poll with streamed prices laid over it, so totals move with the market.
function withStream(d, quotes) {
  if (!d) return d;
  let moved = 0;
  const positions = d.positions.map((p) => {
    const price = quotes[p.ticker]?.price;
    if (!price || p.price == null) return p;
    const value = p.shares * price, cost = p.shares * p.avg_cost;
    moved += value - p.shares * p.price;
    return { ...p, price, value, pnl: value - cost, pnl_pct: (value / cost - 1) * 100 };
  });
  const total = d.total + moved;
  return { ...d, positions, quotes: { ...d.quotes, ...quotes }, total,
    pnl: total - d.starting_cash, pnl_pct: (total / d.starting_cash - 1) * 100 };
}

export default function PracticeTrading() {
  const [ticker, setTicker] = React.useState("SPY");
  const [typed, setTyped] = React.useState("");
  const [shares, setShares] = React.useState("1");
  const [busy, setBusy] = React.useState(false);
  const [note, setNote] = React.useState(null);
  const attempt = React.useRef(null);
  const { data: polled, error, loading, reload } = useApi(() => api.practice(ticker), [ticker], 10000);
  const known = polled?.quotes[ticker] ? [ticker] : [];
  const stream = useLivePrices(polled ? [...new Set([...known, ...polled.watch])].slice(0, 20) : [], reload);
  const d = React.useMemo(() => withStream(polled, stream.quotes), [polled, stream.quotes]);

  if (!d && loading) return <Loading label="Opening your practice account…" />;
  if (!d) return <ErrorState error={error} onRetry={reload} />;

  const q = d.quotes[ticker];
  const held = d.positions.find((p) => p.ticker === ticker);
  const n = Number(shares);
  const valid = Number.isInteger(n) && n > 0;
  const ask = q?.ask || q?.price;
  const bid = q?.bid || q?.price;
  const canTrade = d.market_open || d.demo;
  const most = ask ? Math.max(0, Math.floor(d.free / ask)) : 0;

  const pick = (t) => { setTicker(t); setTyped(""); setNote(null); };
  const trade = async (side) => {
    // The same id is re-sent only when the last try got no answer, so a retry
    // after a timeout can't fill twice.
    const key = `${side}:${ticker}:${n}`;
    if (attempt.current?.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    setNote(null);
    try {
      const { trade: t } = await api.practiceOrder({ side, ticker, shares: n, client_id: attempt.current.id, frame: readFrame() });
      attempt.current = null;
      setNote({ ok: true, text: `${side === "buy" ? "Bought" : "Sold"} ${t.shares} ${t.ticker} at ${usd(t.price)}.` });
      await reload();
    } catch (e) {
      if (e.status) attempt.current = null;
      setNote({ ok: false, text: e.message });
    } finally { setBusy(false); }
  };

  const buttons = (
    <>
      <div className="grid grid-cols-2 gap-2">
        <button type="button" onClick={() => trade("buy")} disabled={busy || !canTrade || !q || !valid || n > most}
                className="rounded-xl bg-emerald-700 py-3 text-sm font-bold text-white disabled:opacity-40">
          Buy{valid && ask ? ` · ${usd(n * ask)}` : ""}
        </button>
        <button type="button" onClick={() => trade("sell")} disabled={busy || !canTrade || !q || !valid || n > (held?.shares || 0)}
                className="rounded-xl bg-rose-700 py-3 text-sm font-bold text-white disabled:opacity-40">
          Sell{valid && bid ? ` · ${usd(n * bid)}` : ""}
        </button>
      </div>
      {note && <p role="status" className={`mt-2 text-sm ${note.ok ? "text-emerald-300" : "text-rose-300"}`}>{note.text}</p>}
    </>
  );
  const controls = (
    <>
      <div className="mb-2 flex items-center justify-between gap-2 text-sm tabular-nums text-slate-300">
        <span>{valid ? `${n} share${n === 1 ? "" : "s"}` : "Set shares"}{held ? ` · you hold ${held.shares}` : ""}</span>
        {held && <b className={tone(held.pnl)}>{gain(held.pnl)}</b>}
      </div>
      {buttons}
    </>
  );

  return (
    <div className="space-y-3">
      {(d.demo || !d.market_open) && (
        <p className="text-sm text-amber-200">{d.demo ? "Demo prices." : "The stock market is closed, so buying and selling shares is off until it opens."}</p>
      )}

      <Box title="Buy or sell" right={<LiveBadge on={stream.live} />}>
        <div className="mb-3 flex flex-wrap gap-1.5">
          {d.watch.map((t) => (
            <button key={t} type="button" onClick={() => pick(t)} aria-pressed={t === ticker}
                    className={`rounded-lg px-3 py-2 text-xs font-semibold tabular-nums ${t === ticker ? "bg-sky-500/25 text-sky-100" : "bg-slate-800 text-slate-300"}`}>
              {t} <span className="font-normal text-slate-400">{usd(d.quotes[t]?.price)}</span>
            </button>
          ))}
        </div>
        <div className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-lg font-black text-slate-100">{ticker}<ChartLink ticker={ticker} className="ml-1 align-middle" /></span>
          <span className="text-lg font-bold tabular-nums text-slate-100">{usd(q?.price)}</span>
          {q?.bid && q?.ask ? <span className="text-xs tabular-nums text-slate-400">sell at {usd(q.bid)} · buy at {usd(q.ask)}</span> : null}
          {!q && !loading && !error && <span className="text-xs text-amber-300">No price found — check the ticker.</span>}
          {!q && error && <span className="text-xs text-amber-300">{error}</span>}
          {held && <span className="text-xs text-slate-400">You hold {held.shares}</span>}
        </div>

        {q && (
          <TradeChart key={ticker} symbol={ticker} price={d.market_open && q.live ? q.price : null}
                      levels={held ? [{ label: "You paid", price: held.avg_cost, dash: "6 3" }] : []}
                      fills={d.trades.filter((t) => t.ticker === ticker)} controls={controls} />
        )}

        <div className="mb-3 flex flex-wrap items-center gap-2">
          <label className="text-sm text-slate-300">Shares{" "}
            <input type="number" inputMode="numeric" min="1" step="1" value={shares} onChange={(e) => setShares(e.target.value)}
                   className="w-24 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-base text-slate-100" />
          </label>
          {most > 0 && <button type="button" onClick={() => setShares(String(most))} className="rounded-lg bg-slate-800 px-3 py-2 text-xs text-slate-300">Most I can buy: {most}</button>}
          {held && <button type="button" onClick={() => setShares(String(held.shares))} className="rounded-lg bg-slate-800 px-3 py-2 text-xs text-slate-300">All I hold: {held.shares}</button>}
        </div>

        {buttons}
        <form className="mt-3 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (typed.trim()) pick(typed.trim().toUpperCase()); }}>
          <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="Another ticker" aria-label="Ticker"
                 autoCapitalize="characters" autoCorrect="off" spellCheck="false"
                 className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-base uppercase text-slate-100 placeholder:normal-case" />
          <button type="submit" className="rounded-lg bg-slate-800 px-4 py-2 text-sm font-semibold text-slate-200">Look up</button>
        </form>
      </Box>

      <Box>
        <div className="mb-2 flex items-baseline justify-between gap-2">
          <div className="text-2xl font-black tabular-nums text-slate-100">{usd(d.total)}</div>
          <div className={`text-sm font-semibold tabular-nums ${tone(d.pnl)}`}>{gain(d.pnl)} ({pctSigned(d.pnl_pct)})</div>
        </div>
        <div className="grid grid-cols-3 gap-2">
          <Figure label="Cash" value={usd(d.cash)} />
          <Figure label="Made today (sold)" value={gain(d.realized_today)} cls={tone(d.realized_today)} />
          <Figure label="Winning sales" value={d.sales ? `${d.wins} of ${d.sales}` : "—"} />
        </div>
        {d.futures_margin > 0 && <p className="mt-2 text-xs text-slate-400">{usd(d.futures_margin)} of your cash is held as the deposit on open futures.</p>}
        {d.unpriced.length > 0 && <p className="mt-2 text-xs text-amber-300">No price for {d.unpriced.join(", ")} right now — counted at what you paid.</p>}
        {error && q && <p className="mt-2 text-xs text-amber-300">Prices aren't updating: {error}</p>}
      </Box>

      <Box title="What you hold">
        {d.positions.length ? d.positions.map((p) => (
          <button key={p.ticker} type="button" onClick={() => { pick(p.ticker); setShares(String(p.shares)); }}
                  className="flex w-full items-center justify-between gap-2 border-t border-slate-800 py-2 text-left first:border-t-0">
            <span>
              <span className="font-bold text-slate-100">{p.ticker}</span>
              <span className="block text-xs tabular-nums text-slate-400">{p.shares} shares · paid {usd(p.avg_cost)} each</span>
            </span>
            <span className="text-right tabular-nums">
              <span className="text-sm text-slate-100">{usd(p.value)}</span>
              <span className={`block text-xs ${tone(p.pnl)}`}>{gain(p.pnl)} ({pctSigned(p.pnl_pct)})</span>
            </span>
          </button>
        )) : <p className="text-sm text-slate-400">Nothing yet. Pick a ticker above and buy a few shares.</p>}
      </Box>

      {d.trades.length > 0 && (
        <Box title={d.trade_count > d.trades.length ? `Trades (last ${d.trades.length} of ${d.trade_count})` : "Trades"}>
          {d.trades.map((t, i) => (
            <div key={`${t.at}-${i}`} className="flex justify-between gap-2 border-t border-slate-800 py-1.5 text-sm tabular-nums first:border-t-0">
              <span className="text-slate-200">{t.side === "buy" ? "Bought" : "Sold"} {t.shares} {t.ticker} at {usd(t.price)}
                <span className="block text-xs text-slate-500">{when(t.at)}</span></span>
              {t.pnl != null && <span className={tone(t.pnl)}>{gain(t.pnl)}</span>}
            </div>
          ))}
        </Box>
      )}
      <StartOver onDone={() => { setNote(null); reload(); }} />
    </div>
  );
}
