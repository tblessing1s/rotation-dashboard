import React from "react";
import { api } from "../api.js";
import { useLivePrices } from "../livePrices.js";
import TradeChart, { readFrame } from "./TradeChart.jsx";
import { ChartButton, EntryPicker, Field, WHY, WaitingCard, useChart, waitingLevels } from "./PracticeBits.jsx";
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

const ENDED = { expired: "the market closed", cash: "there wasn't enough free practice cash" };
const cents = (n) => (n == null ? "" : String(Math.round(n * 100) / 100));

/** The stop and target PRICES on shares already held. ``draft`` is null until edited. */
function HeldExits({ p, draft, onDraft, onSaved }) {
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState(null);
  const saved = { stop: cents(p.stop), target: cents(p.target) };
  const v = draft || saved;
  const changed = v.stop !== saved.stop || v.target !== saved.target;
  const result = (at) => (Number(at) > 0 ? `about ${gain((Number(at) - p.avg_cost) * p.shares)}` : "none");
  const save = async () => {
    setBusy(true);
    setError(null);
    try { await api.practiceExits({ ticker: p.ticker, ...v }); await onSaved(); onDraft(null); } catch (e) { setError(e.message); } finally { setBusy(false); }
  };
  return (
    <div className="mb-3">
      <p className="mb-1 text-xs text-slate-300">Sell all {p.shares} {p.ticker} on its own at:</p>
      <div className="grid grid-cols-[1fr_1fr_auto] items-start gap-2">
        <Field label="Stop price" value={v.stop} onChange={(x) => onDraft({ ...v, stop: x })} note={result(v.stop)} />
        <Field label="Target price" value={v.target} onChange={(x) => onDraft({ ...v, target: x })} note={result(v.target)} />
        <button type="button" onClick={save} disabled={busy || !changed}
                className="mt-5 rounded-lg bg-sky-700 px-4 py-2.5 text-sm font-bold text-white disabled:opacity-40">{changed || !(p.stop || p.target) ? "Save" : "Saved"}</button>
      </div>
      {error && <p role="alert" className="mt-1 text-sm text-rose-300">{error}</p>}
    </div>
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
  const waiting = d.waiting.map((w) => ({ ...w, now: quotes[w.ticker]?.price ?? w.now }));
  return { ...d, positions, waiting, quotes: { ...d.quotes, ...quotes }, total,
    pnl: total - d.starting_cash, pnl_pct: (total / d.starting_cash - 1) * 100 };
}

export default function PracticeTrading() {
  const [ticker, setTicker] = React.useState("SPY");
  const chart = useChart();
  const [typed, setTyped] = React.useState("");
  const [shares, setShares] = React.useState("1");
  const [guards, setGuards] = React.useState({}); // {ticker: {stop, target}} in dollars a share, for the next buy
  const [entries, setEntries] = React.useState({}); // {ticker: price} when waiting for a price
  const [drafts, setDrafts] = React.useState({}); // {ticker: {stop, target}} prices being edited on shares held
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

  const wait = d.waiting.find((w) => w.ticker === ticker);
  const guard = { stop: "", target: "", ...guards[ticker] };
  const setGuard = (k) => (v) => setGuards((g) => ({ ...g, [ticker]: { ...guard, [k]: v } }));
  const setEntry = (v) => setEntries((x) => ({ ...x, [ticker]: v }));
  const setDraft = (v) => setDrafts((x) => ({ ...x, [ticker]: v }));
  const planning = !held && !wait && entries[ticker] != null;
  const entry = Math.round(Number(entries[ticker]) * 100) / 100;
  const planned = entry > 0 && Number(guard.stop) > 0 && Number(guard.target) > 0;
  const from = planning ? entry : ask;
  const exitNote = (k, way) => (Number(guard[k]) > 0 && from > 0 && valid
    ? `at ${usd(from + way * guard[k])}, ${way > 0 ? "+" : "−"}${usd(guard[k] * n)}` : `no ${k}`);
  const useExits = (e) => (held ? setDraft({ stop: cents(q.price - e.stop), target: cents(q.price + e.target) })
    : setGuards((g) => ({ ...g, [ticker]: { stop: cents(e.stop), target: cents(e.target) } })));

  const pick = (t) => { setTicker(t); setTyped(""); setNote(null); if (t !== ticker) chart.setOpen(null); };
  const show = (t) => { pick(t); chart.call(t); };
  const trade = async (side) => {
    // The same id is re-sent only when the last try got no answer, so a retry
    // after a timeout can't fill twice.
    const extra = side !== "buy" || held ? {} : { stop_away: guard.stop, target_away: guard.target, ...(planning ? { entry_price: entry } : {}) };
    const key = JSON.stringify([side, ticker, n, extra]);
    if (attempt.current?.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    setNote(null);
    try {
      const { trade: t, waiting: w } = await api.practiceOrder({ side, ticker, shares: n, ...extra, client_id: attempt.current.id, frame: readFrame() });
      attempt.current = null;
      if (w) setEntry(null);
      setNote({ ok: true, text: w ? "Your trade is set. You can close the app: it gets in and out on its own." : `${side === "buy" ? "Bought" : "Sold"} ${t.shares} ${t.ticker} at ${usd(t.price)}.` });
      await reload();
    } catch (e) {
      if (e.status) attempt.current = null;
      setNote({ ok: false, text: e.message });
    } finally { setBusy(false); }
  };

  const cancel = async (w) => {
    setBusy(true);
    setNote(null);
    try { await api.practiceCancel(w.id); } catch (e) { setNote({ ok: false, text: e.message }); }
    await reload();
    setBusy(false);
  };
  const buttons = (
    <>
      {wait ? (
        <button type="button" disabled={busy} onClick={() => cancel(wait)}
                className="w-full rounded-xl bg-slate-700 py-3 text-sm font-bold text-slate-100 disabled:opacity-40">Cancel the waiting entry</button>
      ) : planning ? (
        <button type="button" onClick={() => trade("buy")} disabled={busy || !canTrade || !q || !valid || !planned || n * entry > d.free}
                className="w-full rounded-xl bg-emerald-700 py-3 text-sm font-bold text-white disabled:opacity-40">
          Buy {valid ? n : ""} {ticker}
          <span className="block text-xs font-normal tabular-nums">{!planned ? "set entry, stop and target"
            : valid && n * entry > d.free ? `needs ${usd(n * entry)}, you have ${usd(d.free)}`
              : `when it ${entry > ask ? "rises" : "drops"} to ${usd(entry)} · costs ${usd(n * entry)}`}</span>
        </button>
      ) : (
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
      )}
      {note && <p role="status" className={`mt-2 text-sm ${note.ok ? "text-emerald-300" : "text-rose-300"}`}>{note.text}</p>}
    </>
  );
  const controls = (
    <>
      <div className="mb-2 flex items-center justify-between gap-2 text-sm tabular-nums text-slate-300">
        <span>{wait ? `Waiting to buy ${wait.shares} at ${usd(wait.price)} · now ${usd(wait.now)}`
          : <>{valid ? `${n} share${n === 1 ? "" : "s"}` : "Set shares"}{held ? ` · you hold ${held.shares}` : ""} · stop {held ? (held.stop ? usd(held.stop) : "none") : guard.stop || "none"} · target {held ? (held.target ? usd(held.target) : "none") : guard.target || "none"}</>}</span>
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

      {d.waiting.map((w) => (
        <WaitingCard key={w.id} name={w.ticker} what={`buy ${w.shares} share${w.shares === 1 ? "" : "s"}`} w={w} fmt={usd} busy={busy} onCancel={() => cancel(w)} onChart={() => show(w.ticker)}
                     ends={`the close (${new Date(w.until).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZone: "America/New_York" })} ET)`} />
      ))}
      {d.entry_ended && (
        <p className="text-sm text-amber-200">Your entry to buy {d.entry_ended.ticker} at {usd(d.entry_ended.price)} didn't fill: {ENDED[d.entry_ended.why]}.</p>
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
          <div ref={chart.ref} className="mb-3 scroll-mt-28">
            <ChartButton symbol={ticker} open={chart.open === ticker} onClick={() => chart.setOpen(chart.open === ticker ? null : ticker)} className="w-full" />
          </div>
        )}
        {q && chart.open === ticker && (
          <TradeChart key={`TradeChart-${ticker}`} symbol={ticker} price={d.market_open && q.live ? q.price : null}
                      levels={held ? [{ label: "You paid", price: held.avg_cost, dash: "6 3" }, { label: "Stop", price: held.stop, dash: "2 3" }, { label: "Target", price: held.target, dash: "2 3" }]
                        : wait ? waitingLevels(wait) : []}
                      onUseExits={wait ? null : useExits}
                      fills={d.trades.filter((t) => t.ticker === ticker)} controls={controls} />
        )}

        {!held && !wait && <EntryPicker key={`EntryPicker-${ticker}`} value={entries[ticker] ?? null} onChange={setEntry} price={q?.price} />}
        {!wait && <div className="mb-3 flex flex-wrap items-center gap-2">
          <label className="text-sm text-slate-300">Shares{" "}
            <input type="number" inputMode="numeric" min="1" step="1" value={shares} onChange={(e) => setShares(e.target.value)}
                   className="w-24 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-base text-slate-100" />
          </label>
          {most > 0 && <button type="button" onClick={() => setShares(String(most))} className="rounded-lg bg-slate-800 px-3 py-2 text-xs text-slate-300">Most I can buy: {most}</button>}
          {held && <button type="button" onClick={() => setShares(String(held.shares))} className="rounded-lg bg-slate-800 px-3 py-2 text-xs text-slate-300">All I hold: {held.shares}</button>}
        </div>}
        {held && <HeldExits key={`HeldExits-${ticker}`} p={held} draft={drafts[ticker]} onDraft={setDraft} onSaved={reload} />}
        {!held && !wait && (
          <div className="mb-3 grid grid-cols-2 gap-2">
            <Field label="Stop, $ a share below" value={guard.stop} onChange={setGuard("stop")} note={exitNote("stop", -1)} />
            <Field label="Target, $ a share above" value={guard.target} onChange={setGuard("target")} note={exitNote("target", 1)} />
          </div>
        )}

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
          <div key={p.ticker} className="flex items-center gap-2 border-t border-slate-800 first:border-t-0">
          <button type="button" onClick={() => { pick(p.ticker); setShares(String(p.shares)); }}
                  className="flex min-w-0 flex-1 items-center justify-between gap-2 py-2 text-left">
            <span>
              <span className="font-bold text-slate-100">{p.ticker}</span>
              <span className="block text-xs tabular-nums text-slate-400">{p.shares} shares · paid {usd(p.avg_cost)} each</span>
              {(p.stop || p.target) && <span className="block text-xs tabular-nums text-slate-400">stop {p.stop ? usd(p.stop) : "none"} · target {p.target ? usd(p.target) : "none"}</span>}
            </span>
            <span className="text-right tabular-nums">
              <span className="text-sm text-slate-100">{usd(p.value)}</span>
              <span className={`block text-xs ${tone(p.pnl)}`}>{gain(p.pnl)} ({pctSigned(p.pnl_pct)})</span>
            </span>
          </button>
          <ChartButton symbol={p.ticker} onClick={() => show(p.ticker)} />
          </div>
        )) : <p className="text-sm text-slate-400">Nothing yet. Pick a ticker above and buy a few shares.</p>}
      </Box>

      {d.trades.length > 0 && (
        <Box title={d.trade_count > d.trades.length ? `Trades (last ${d.trades.length} of ${d.trade_count})` : "Trades"}>
          {d.trades.map((t, i) => (
            <div key={`${t.at}-${i}`} className="flex justify-between gap-2 border-t border-slate-800 py-1.5 text-sm tabular-nums first:border-t-0">
              <span className="text-slate-200">{t.side === "buy" ? "Bought" : "Sold"} {t.shares} {t.ticker} at {usd(t.price)}
                <span className="block text-xs text-slate-500">{when(t.at)}{WHY[t.reason] ? ` · ${WHY[t.reason]}` : ""}</span></span>
              {t.pnl != null && <span className={tone(t.pnl)}>{gain(t.pnl)}</span>}
            </div>
          ))}
        </Box>
      )}
      <StartOver onDone={() => { setNote(null); reload(); }} />
    </div>
  );
}
