import React from "react";
import { api } from "../api.js";
import { useLivePrices, useVisible } from "../livePrices.js";
import TradeChart, { readFrame } from "./TradeChart.jsx";
import { ErrorState, Loading, useApi } from "./ui.jsx";
import { Box, Figure, LiveBadge, gain, newId, tone, usd, when } from "./PracticeTrading.jsx";

// Play-money micro futures (backend/practice_futures.py). The server fills stops and
// targets, on this screen's poll and in the background when the app is closed.

const POLL_MS = 2000;
const pts = (n) => (n == null ? "—" : n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const plural = (n) => `${n} contract${n === 1 ? "" : "s"}`;
const STAND_IN = { MES: "SPY", MNQ: "QQQ", M2K: "IWM", MYM: "DIA" }; // same index, as a fund
const WHY = { entry: "your entry price", stop: "stop hit", target: "target hit", margin: "closed: deposit too low", roll: "closed: contract month ending" };
const ENDED = { expired: "the futures day ended at 5 PM ET", roll: "the contract month was ending", cash: "there wasn't enough free practice cash" };

// The last poll with streamed prices laid over it, so P/L moves with the market.
function withStream(d, quotes) {
  if (!d) return d;
  const contracts = d.contracts.map((c) => (quotes[c.root] ? { ...c, quote: { ...c.quote, ...quotes[c.root] } } : c));
  const positions = d.positions.map((p) => {
    const c = contracts.find((x) => x.root === p.root);
    const price = quotes[p.root] && c.contract === p.contract ? quotes[p.root].price : p.price;
    return price == null ? p : { ...p, price, pnl: (price - p.avg) * p.qty * c.point_value };
  });
  const waiting = d.waiting.map((w) => ({ ...w, now: quotes[w.root]?.price ?? w.now }));
  return { ...d, contracts, positions, waiting, open_pnl: positions.reduce((a, p) => a + (p.pnl || 0), 0) };
}

function Field({ label, value, onChange, note }) {
  return (
    <label className="min-w-0 text-xs text-slate-300">{label}
      <input type="number" inputMode="decimal" min="0" value={value} onChange={(e) => onChange(e.target.value)}
             className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-base text-slate-100" />
      <span className="mt-0.5 block text-[11px] tabular-nums text-slate-400">{note}</span>
    </label>
  );
}

export default function PracticeFutures() {
  const visible = useVisible();
  const { data: polled, error, loading, reload } = useApi(() => api.practiceFutures(), [], visible ? POLL_MS : null);
  // Kept on every contract, so all the charts keep recording while the tab is open.
  const stream = useLivePrices(Object.keys(STAND_IN), reload);
  const d = React.useMemo(() => withStream(polled, stream.quotes), [polled, stream.quotes]);
  const [root, setRoot] = React.useState("MES");
  const [qty, setQty] = React.useState("1");
  const [guards, setGuards] = React.useState({}); // {root: {stop, target}} once edited
  const [entries, setEntries] = React.useState({}); // {root: price} when waiting for a price; absent = trade now
  const [busy, setBusy] = React.useState(false);
  const [note, setNote] = React.useState(null);
  const attempt = React.useRef(null);

  if (!d && loading) return <Loading label="Getting futures prices…" />;
  if (!d) return <ErrorState error={error} onRetry={reload} />;

  const c = d.contracts.find((x) => x.root === root);
  const q = c.quote;
  const pos = d.positions.find((p) => p.root === root);
  const guard = { stop: String(c.stop), target: String(c.target), ...guards[root] };
  const setGuard = (k) => (v) => setGuards((g) => ({ ...g, [root]: { ...guard, [k]: v } }));
  const n = Number(qty);
  const valid = Number.isInteger(n) && n > 0;
  const deposit = q ? q.price * c.point_value * c.margin_pct : null;
  const risk = (v) => (Number(v) > 0 && valid ? Number(v) * c.point_value * n : null);
  const ready = d.open && !d.demo && q?.live;
  const wait = d.waiting.find((w) => w.root === root);
  const planning = !pos && !wait && entries[root] != null;
  const entry = Math.round(Number(entries[root]) / c.tick) * c.tick;
  const planned = entry > 0 && Number(guard.stop) > 0 && Number(guard.target) > 0;
  const setEntry = (v) => setEntries((x) => ({ ...x, [root]: v }));
  // What each side would do at the entry price typed.
  const plan = (way) => (!planned ? "set entry, stop and target"
    : `${(entry - (way > 0 ? q?.ask ?? q?.price : q?.bid ?? q?.price)) > 0 ? "when it rises to" : "when it drops to"} ${pts(entry)}`);
  const planExits = (way) => (planned ? <>stop {pts(entry - way * guard.stop)}<br />target {pts(entry + way * guard.target)}</> : null);

  const send = async (order) => {
    // Re-send the same id only when the last try got no answer, so a retry after a
    // timeout can't fill twice.
    const key = JSON.stringify(order);
    if (attempt.current?.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    setNote(null);
    try {
      const { fill: f, waiting: w } = await api.practiceFuturesOrder({ ...order, client_id: attempt.current.id, frame: readFrame() });
      attempt.current = null;
      if (w) setEntry(null);
      setNote({ ok: true, text: w ? "Your trade is set. You can close the app: it gets in and out on its own." : `${f.side === "buy" ? "Bought" : "Sold"} ${plural(f.qty)} of ${order.root} at ${pts(f.price)}.` });
      await reload();
    } catch (e) {
      if (e.status) attempt.current = null;
      setNote({ ok: false, text: e.message });
    } finally { setBusy(false); }
  };
  const trade = (side) => send({ side, root, qty: n, stop_points: guard.stop, target_points: guard.target, ...(planning ? { entry_price: entry } : {}) });
  const cancel = async (w) => {
    setBusy(true);
    setNote(null);
    try { await api.practiceFuturesCancel(w.id); } catch (e) { setNote({ ok: false, text: e.message }); }
    await reload();
    setBusy(false);
  };

  const close = (p) => send({ side: p.qty > 0 ? "sell" : "buy", root: p.root, qty: Math.abs(p.qty), close_only: true });
  const buttons = (
    <>
      {wait ? (
        <button type="button" disabled={busy} onClick={() => cancel(wait)}
                className="w-full rounded-xl bg-slate-700 py-3 text-sm font-bold text-slate-100 disabled:opacity-40">
          Cancel the waiting entry
        </button>
      ) : <div className="grid grid-cols-2 gap-2">
        <button type="button" onClick={() => trade("buy")} disabled={busy || !ready || !valid}
                className="rounded-xl bg-emerald-700 py-3 text-sm font-bold text-white disabled:opacity-40">
          Buy<span className="block text-xs font-normal">{pos?.qty < 0 ? "reduces your short" : planning ? plan(1) : "you want it to rise"}</span>
          {planning && <span className="block text-xs font-normal tabular-nums">{planExits(1)}</span>}
        </button>
        <button type="button" onClick={() => trade("sell")} disabled={busy || !ready || !valid}
                className="rounded-xl bg-rose-700 py-3 text-sm font-bold text-white disabled:opacity-40">
          Sell<span className="block text-xs font-normal">{pos?.qty > 0 ? "reduces your long" : planning ? plan(-1) : "you want it to fall"}</span>
          {planning && <span className="block text-xs font-normal tabular-nums">{planExits(-1)}</span>}
        </button>
      </div>}
      {note && <p role="status" className={`mt-2 text-sm ${note.ok ? "text-emerald-300" : "text-rose-300"}`}>{note.text}</p>}
    </>
  );
  // Under the full-screen chart: the open trade, or what the next one risks.
  const controls = (
    <>
      <div className="mb-2 flex items-center justify-between gap-2 text-sm tabular-nums text-slate-300">
        {pos ? (
          <>
            <span>{pos.qty > 0 ? "Long" : "Short"} {Math.abs(pos.qty)} from {pts(pos.avg)} <b className={tone(pos.pnl)}>{gain(pos.pnl)}</b></span>
            <button type="button" disabled={busy || !d.open} onClick={() => close(pos)}
                    className="rounded-lg bg-amber-400 px-4 py-2 text-sm font-bold text-slate-950 disabled:opacity-40">Close trade</button>
          </>
        ) : wait ? <span>Waiting to {wait.side} {wait.qty} at {pts(wait.price)} · now {pts(wait.now)}</span> : <span>{valid ? plural(n) : "Set contracts"} · stop {guard.stop || "none"} · target {guard.target || "none"}</span>}
      </div>
      {buttons}
    </>
  );

  return (
    <div className="space-y-3">
      {(d.demo || !d.open || !q?.live) && (
        <p className="text-sm text-amber-200">
          {d.demo ? "Micro futures need live prices, so they don't work in demo mode."
            : !d.open ? "Futures are closed right now. They trade Sunday 6 PM to Friday 5 PM ET, with a break from 5 to 6 PM each day."
              : `No live ${root} price from Schwab right now, so trading is off.`}
        </p>
      )}
      {error && <p className="text-xs text-amber-300">Prices aren't updating: {error}</p>}

      {d.positions.map((p) => (
        <Box key={p.contract}>
          <div className="flex items-center justify-between gap-2">
            <div className="tabular-nums">
              <div className="font-bold text-slate-100">{p.root} <span className={p.qty > 0 ? "text-emerald-300" : "text-rose-300"}>{p.qty > 0 ? "long" : "short"} {plural(Math.abs(p.qty))}</span></div>
              <div className="text-xs text-slate-400">in at {pts(p.avg)} · now {pts(p.price)}</div>
              <div className="text-xs text-slate-400">stop {p.stop == null ? "none" : pts(p.stop)} · target {p.target == null ? "none" : pts(p.target)}</div>
            </div>
            <div className="text-right">
              <div className={`text-lg font-bold tabular-nums ${tone(p.pnl)}`}>{gain(p.pnl)}</div>
              <button type="button" disabled={busy || !d.open}
                      onClick={() => close(p)}
                      className="mt-1 rounded-lg bg-amber-400 px-4 py-2 text-sm font-bold text-slate-950 disabled:opacity-40">Close</button>
            </div>
          </div>
        </Box>
      ))}

      {d.waiting.map((w) => (
        <Box key={w.id}>
          <div className="flex items-center justify-between gap-2">
            <div className="tabular-nums">
              <div className="font-bold text-slate-100">{w.root} <span className="text-sky-300">waiting to {w.side} {plural(w.qty)}</span></div>
              <div className="text-xs text-slate-300">gets in at {pts(w.price)} · now {pts(w.now)}{w.now != null && `, ${pts(Math.abs(w.now - w.price))} away`}</div>
              <div className="text-xs text-slate-300">then stop {pts(w.stop)} · target {pts(w.target)}</div>
              <div className="text-xs text-slate-400">Ends at 5 PM ET if it hasn't filled.</div>
            </div>
            <button type="button" disabled={busy} onClick={() => cancel(w)}
                    className="shrink-0 rounded-lg bg-slate-700 px-4 py-2 text-sm font-bold text-slate-100 disabled:opacity-40">Cancel</button>
          </div>
        </Box>
      ))}
      {d.entry_ended && (
        <p className="text-sm text-amber-200">Your entry to {d.entry_ended.side} {d.entry_ended.root} at {pts(d.entry_ended.price)} didn't fill: {ENDED[d.entry_ended.why]}.</p>
      )}

      <Box title="Trade" right={<LiveBadge on={stream.live} />}>
        <div className="mb-3 grid grid-cols-4 gap-1.5">
          {d.contracts.map((x) => (
            <button key={x.root} type="button" onClick={() => { setRoot(x.root); setNote(null); }} aria-pressed={x.root === root}
                    className={`rounded-xl px-1.5 py-2 text-left sm:px-2 ${x.root === root ? "bg-sky-500/25" : "bg-slate-800"}`}>
              <span className="text-sm font-bold text-slate-100">{x.root}</span> <span className="hidden text-xs text-slate-300 sm:inline">{x.name}</span>
              <span className="block text-[13px] font-bold tabular-nums text-slate-100 sm:text-lg">{pts(x.quote?.price)}</span>
            </button>
          ))}
        </div>
        <TradeChart key={root} symbol={root} standIn={STAND_IN[root]} price={d.open && q?.live ? q.price : null}
                    levels={pos ? [{ label: "Entry", price: pos.avg, dash: "6 3" }, { label: "Stop", price: pos.stop, dash: "2 3" }, { label: "Target", price: pos.target, dash: "2 3" }]
                      : wait ? [{ label: "Waiting entry", price: wait.price, dash: "6 3" }, { label: "Stop", price: wait.stop, dash: "2 3" }, { label: "Target", price: wait.target, dash: "2 3" }] : []}
                    fills={d.fills.filter((f) => f.contract === c.contract)} controls={controls}
                    onUseExits={(e) => setGuards((g) => ({ ...g, [root]: { stop: String(e.stop), target: String(e.target) } }))} />
        <p className="mb-3 text-xs tabular-nums text-slate-400">
          {q?.bid && q?.ask ? `Sell at ${pts(q.bid)} · buy at ${pts(q.ask)}. ` : ""}
          {root} follows the {c.name}. One point is {usd(c.point_value)}, one tick ({c.tick}) is {usd(c.tick_value)}.
          {" "}<a href={`https://www.tradingview.com/chart/?symbol=${root === "MYM" ? "CBOT" : "CME"}_MINI%3A${root}1!`} target="_blank" rel="noreferrer" className="text-sky-300 underline">TradingView</a>
        </p>
        {!pos && !wait && (
          <div className="mb-3">
            <div className="flex items-center gap-2 text-xs text-slate-300">
              <span>Get in</span>
              {[["Now", false], ["At my price", true]].map(([label, on]) => (
                <button key={label} type="button" aria-pressed={planning === on} disabled={on && !q}
                        onClick={() => setEntry(on ? entries[root] ?? String(q.price) : null)}
                        className={`rounded-lg px-3 py-2 text-sm font-semibold ${planning === on ? "bg-sky-500/25 text-slate-100" : "bg-slate-800 text-slate-300"}`}>{label}</button>
              ))}
            </div>
            {planning && (
              <div className="mt-2">
                <Field label="Entry price" value={entries[root]} onChange={setEntry} note="Set it, then you can close the app. It gets in at this price and out at your stop or target." />
              </div>
            )}
          </div>
        )}
        {!wait && <div className="mb-3 grid grid-cols-3 gap-2">
          <Field label="Contracts" value={qty} onChange={setQty} note={deposit && valid ? `deposit ${usd(deposit * n)}` : ""} />
          <Field label="Stop, points" value={guard.stop} onChange={setGuard("stop")} note={risk(guard.stop) ? `about −${usd(risk(guard.stop))}` : "no stop"} />
          <Field label="Target, points" value={guard.target} onChange={setGuard("target")} note={risk(guard.target) ? `+${usd(risk(guard.target))}` : "no target"} />
        </div>}
        {buttons}
        <p className="mt-2 text-xs text-slate-400">Fees: {usd(d.fee)} per contract each way, so {usd(d.fee * 2)} to get in and out.</p>
      </Box>

      <Box>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Figure label="Open profit / loss" value={gain(d.open_pnl)} cls={tone(d.open_pnl)} />
          <Figure label="Closed today, after fees" value={gain(d.today)} cls={tone(d.today)} />
          <Figure label="Free cash" value={usd(d.free)} />
          <Figure label="Fees paid so far" value={usd(d.fees)} />
        </div>
        {d.closes > 0 && <p className="mt-2 text-xs text-slate-400">{d.wins} of {d.closes} closing trades made money after fees.</p>}
      </Box>

      {d.fills.length > 0 && (
        <Box title={d.fill_count > d.fills.length ? `Futures trades (last ${d.fills.length} of ${d.fill_count})` : "Futures trades"}>
          {d.fills.map((f, i) => (
            <div key={`${f.at}-${i}`} className="flex justify-between gap-2 border-t border-slate-800 py-1.5 text-sm tabular-nums first:border-t-0">
              <span className="text-slate-200">{f.side === "buy" ? "Bought" : "Sold"} {f.qty} {f.contract.slice(1, -3)} at {pts(f.price)}
                <span className="block text-xs text-slate-500">{when(f.at)}{WHY[f.reason] ? ` · ${WHY[f.reason]}` : ""}</span></span>
              {f.pnl != null && <span className={tone(f.pnl)}>{gain(f.pnl)}</span>}
            </div>
          ))}
        </Box>
      )}
    </div>
  );
}
