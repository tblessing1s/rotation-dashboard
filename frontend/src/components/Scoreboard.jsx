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
        <span className="font-semibold text-slate-100"><FundLink ticker={b.ticker} /> #{b.n}</span>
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

export default function Scoreboard({ s }) {
  const [all, setAll] = React.useState(false);
  const [open, setOpen] = React.useState(false);
  if (!s) return null;
  if (s.error) return <div className="text-sm text-slate-500">Scoreboard unavailable: {s.error}</div>;
  const t = s.totals || {};
  const blocks = [...(s.blocks || [])].reverse();
  const shown = all ? blocks : blocks.slice(0, 4);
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
      {blocks.length > 0 && !open && (
        <button type="button" onClick={() => setOpen(true)} className="text-xs text-sky-300 underline">
          See each block ({blocks.length}) ›
        </button>
      )}
      {blocks.length ? (open && (
        <div>
          <div className="flex items-center justify-between">
            <button type="button" onClick={() => setOpen(false)} className="text-[11px] uppercase tracking-wide text-slate-500">Each block ▲</button>
            <Key />
          </div>
          <div className="divide-y divide-slate-800">{shown.map((b) => <BlockRow key={`${b.ticker}-${b.n}`} b={b} />)}</div>
          {blocks.length > 4 && (
            <button type="button" onClick={() => setAll(!all)} className="mt-1 text-xs text-sky-300 underline">
              {all ? "Show fewer" : `Show all ${blocks.length} blocks`}
            </button>
          )}
        </div>
      )) : (
        <div className="text-sm text-slate-500">Blocks show up here once you complete one.</div>
      )}
      <div className="text-[11px] text-slate-500">
        Premium = flywheel put premium (net of fees and buy-backs) + realized covered calls, each call split
        across the blocks held that day. Dividends ({money(t.dividends)}) aren't counted as premium.
      </div>
    </div>
  );
}
