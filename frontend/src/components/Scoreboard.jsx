import React from "react";
import { money, fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";

// The flywheel scoreboard (display only): how much of each block premium paid
// for, how fast blocks arrive, and how many shares premium has bought outright.
// Put premium and call premium keep one color each everywhere on this card.
const PUT = "#338ced";
const CALL = "#e76624";

function Tile({ label, value, sub }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950 p-2">
      <div className="text-[11px] uppercase tracking-wide text-slate-500">{label}</div>
      <div className="text-lg font-black text-slate-100">{value}</div>
      {sub && <div className="text-[11px] text-slate-400">{sub}</div>}
    </div>
  );
}

function Key() {
  return (
    <div className="flex gap-3 text-[11px] text-slate-400">
      <span className="flex items-center gap-1"><span className="inline-block h-2 w-2 rounded-sm" style={{ background: PUT }} />Puts</span>
      <span className="flex items-center gap-1"><span className="inline-block h-2 w-2 rounded-sm" style={{ background: CALL }} />Calls</span>
    </div>
  );
}

// One block's cost as a track; the filled part is what premium has paid so far.
function PaidBar({ b }) {
  const put = b.cost ? Math.min(100, (b.put_premium / b.cost) * 100) : 0;
  const call = b.cost ? Math.min(100 - put, (Math.max(0, b.call_premium) / b.cost) * 100) : 0;
  const title = `Puts ${money(b.put_premium)} · Calls ${money(b.call_premium)} of ${money(b.cost)}`;
  return (
    <div className="flex h-2 w-full gap-[2px] overflow-hidden rounded-full bg-slate-800" title={title} aria-label={title}>
      {put > 0 && <div style={{ width: `${put}%`, background: PUT }} className="h-full rounded-l-full" />}
      {call > 0 && <div style={{ width: `${call}%`, background: CALL }} className="h-full rounded-r-full" />}
    </div>
  );
}

function BlockRow({ b }) {
  const how = b.how === "assigned" ? `🌱 assigned after ${b.puts_sold} put${b.puts_sold === 1 ? "" : "s"}` : b.how === "bought" ? "🛒 bought" : "mixed";
  return (
    <div className={`py-2 text-[12px] ${b.held ? "text-slate-300" : "text-slate-500"}`}>
      <div className="flex items-baseline justify-between gap-2">
        <span className="font-semibold text-slate-100">Block #{b.n}</span>
        <span className="text-sm font-black text-slate-100">{b.paid_pct == null ? "—" : `${fmt(b.paid_pct, 1)}%`}<span className="text-[10px] font-normal text-slate-500"> paid by premium</span></span>
      </div>
      <div className="my-1"><PaidBar b={b} /></div>
      <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-slate-400">
        <span>{how}</span>
        <span>{b.complete}</span>
        <span>{money(b.premium)} of {money(b.cost)}</span>
        {b.weeks_to_build > 0 && b.how === "assigned" && <span>{fmt(b.weeks_to_build, 1)} wk to fill</span>}
        {b.weeks_since_last > 0 && <span>{fmt(b.weeks_since_last, 1)} wk after the last block</span>}
        {!b.held && <span>sold</span>}
      </div>
    </div>
  );
}

// Every block of one fund, summed: held blocks, what they cost, the premium that
// has paid for them, and the next block in progress.
export function fundTotals(ticker, blocks, fund) {
  const mine = blocks.filter((b) => b.ticker === ticker);
  const held = mine.filter((b) => b.held);
  const sum = (k) => held.reduce((a, b) => a + (b[k] || 0), 0);
  const cost = sum("cost");
  const premium = sum("premium");
  return {
    ticker, blocks: mine, held: held.length, sold: mine.length - held.length, cost, premium,
    put_premium: sum("put_premium"), call_premium: sum("call_premium"),
    paid_pct: cost ? (premium / cost) * 100 : null,
    assigned: held.filter((b) => b.how === "assigned").length,
    next: fund?.next_block, free_shares: fund?.free_shares,
  };
}

function FundRow({ f, onOpen }) {
  const bar = { cost: f.cost, put_premium: f.put_premium, call_premium: f.call_premium };
  return (
    <button type="button" onClick={onOpen}
            className="w-full rounded-lg border border-slate-800 bg-slate-950 p-2 text-left hover:border-slate-600">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-sm font-bold text-slate-100">
          {f.ticker} <span className="font-normal text-slate-400">· {f.held} block{f.held === 1 ? "" : "s"}</span>
        </span>
        <span className="text-sm font-black text-slate-100">
          {f.paid_pct == null ? "—" : `${fmt(f.paid_pct, 1)}%`}
          <span className="text-[10px] font-normal text-slate-500"> paid by premium</span>
        </span>
      </div>
      <div className="my-1"><PaidBar b={bar} /></div>
      <div className="flex flex-wrap items-center justify-between gap-x-3 text-[12px] text-slate-400">
        <span>{money(f.premium)} of {money(f.cost)}</span>
        <span>{f.assigned ? `🌱 ${f.assigned} from puts` : "🛒 bought"}{f.sold ? ` · ${f.sold} sold` : ""}</span>
        <span className="text-sky-300">Breakdown ›</span>
      </div>
    </button>
  );
}

export function FundSheet({ f, onClose }) {
  React.useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const rows = [...f.blocks].reverse();
  return (
    <div className="fixed inset-0 z-[70] flex items-end justify-center bg-black/60 sm:items-center" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label={`${f.ticker} blocks`} onClick={(e) => e.stopPropagation()}
           className="max-h-[85vh] w-full max-w-lg overflow-y-auto rounded-t-3xl border border-white/10 bg-slate-900 p-4 shadow-2xl sm:rounded-3xl">
        <div className="mx-auto mb-3 h-1.5 w-12 rounded-full bg-slate-700 sm:hidden" />
        <div className="mb-3 flex items-center justify-between">
          <div className="text-lg font-black text-slate-100">{f.ticker} · {f.held} block{f.held === 1 ? "" : "s"}</div>
          <button type="button" onClick={onClose} className="rounded-full bg-slate-800 px-3 py-1 text-sm text-slate-300">Close</button>
        </div>
        <div className="grid grid-cols-2 gap-2">
          <Tile label="Cost" value={money(f.cost)} sub={`${f.held * 100} shares held`} />
          <Tile label="Paid by premium" value={f.paid_pct == null ? "—" : `${fmt(f.paid_pct, 1)}%`}
                sub={`${money(f.premium)} so far`} />
          <Tile label="Put premium" value={money(f.put_premium)} sub={`${f.assigned} block${f.assigned === 1 ? "" : "s"} from puts`} />
          <Tile label="Call premium" value={money(f.call_premium)}
                sub={f.free_shares != null ? `${fmt(f.free_shares, 1)} free shares (all premium)` : null} />
        </div>
        {f.next && (
          <div className="mt-2 rounded-lg border border-emerald-900/60 bg-emerald-950/30 p-2 text-[12px] text-slate-300">
            Next block: {f.next.shares} of 100 shares
            {f.next.head_start > 0 && <> · head start {money(f.next.head_start)} from {f.next.puts_so_far} put{f.next.puts_so_far === 1 ? "" : "s"}</>}
          </div>
        )}
        <div className="mt-3 flex items-center justify-between">
          <div className="text-[11px] uppercase tracking-wide text-slate-500">Each block</div><Key />
        </div>
        <div className="divide-y divide-slate-800">{rows.map((b) => <BlockRow key={b.n} b={b} />)}</div>
      </div>
    </div>
  );
}

export default function Scoreboard({ s }) {
  const [sheet, setSheet] = React.useState(null);
  if (!s) return null;
  if (s.error) return <div className="text-sm text-slate-500">Scoreboard unavailable: {s.error}</div>;
  const t = s.totals || {};
  const blocks = s.blocks || [];
  const fundInfo = Object.fromEntries((s.funds || []).map((f) => [f.ticker, f]));
  const byFund = [...new Set(blocks.map((b) => b.ticker))]
    .map((t) => fundTotals(t, blocks, fundInfo[t]))
    .sort((a, b) => b.held - a.held || a.ticker.localeCompare(b.ticker));
  const pace = t.weeks_per_block_recent ?? t.weeks_per_block;
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Tile label="Premium earned" value={money(t.premium)}
              sub={`puts ${money(t.put_premium)} · calls ${money(t.call_premium)}`} />
        <Tile label="Free shares" value={fmt(t.free_shares || 0, 1)}
              sub="bought outright by premium, at today's price" />
        <Tile label="Weeks per block" value={pace == null ? "—" : fmt(pace, 1)}
              sub={t.weeks_per_block_recent != null ? "average of the last 4 gaps" : `${t.blocks_done || 0} block${t.blocks_done === 1 ? "" : "s"} so far`} />
        <Tile label="Avg paid by premium" value={t.avg_paid_pct == null ? "—" : `${fmt(t.avg_paid_pct, 1)}%`}
              sub={`${t.assigned_blocks || 0} of ${t.blocks_done || 0} blocks came from puts`} />
      </div>
      {(s.funds || []).filter((f) => f.next_block).map((f) => (
        <div key={f.ticker} className="rounded-lg border border-emerald-900/60 bg-emerald-950/30 p-2 text-[12px] text-slate-300">
          Next <FundLink ticker={f.ticker} /> block: {f.next_block.shares} of 100 shares
          {f.next_block.head_start > 0 && <> · head start {money(f.next_block.head_start)} from {f.next_block.puts_so_far} put{f.next_block.puts_so_far === 1 ? "" : "s"}</>}
          {f.free_shares != null && <> · premium so far = {fmt(f.free_shares, 1)} free shares</>}
        </div>
      ))}
      {byFund.length ? (
        <div>
          <div className="mb-1 flex items-center justify-between">
            <div className="text-[11px] uppercase tracking-wide text-slate-500">Blocks by fund · tap for each block</div>
            <Key />
          </div>
          <div className="space-y-1.5">
            {byFund.map((f) => <FundRow key={f.ticker} f={f} onOpen={() => setSheet(f.ticker)} />)}
          </div>
        </div>
      ) : (
        <div className="text-sm text-slate-500">Blocks show up here once you complete one.</div>
      )}
      {sheet && byFund.find((f) => f.ticker === sheet) && (
        <FundSheet f={byFund.find((f) => f.ticker === sheet)} onClose={() => setSheet(null)} />
      )}
      <div className="text-[11px] text-slate-500">
        Premium = flywheel put premium (net of fees and buy-backs) + realized covered calls, each call split
        across the blocks held that day. Dividends ({money(t.dividends)}) aren't counted as premium.
      </div>
    </div>
  );
}
