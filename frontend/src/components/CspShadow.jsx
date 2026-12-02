import React from "react";
import { api } from "../api.js";
import { fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";

// Shadow check of the flywheel's 80% roll point and put ladder, replayed over the
// fund's own history on model prices. Zero authority: nothing here changes what
// the flywheel or auto-roll does. Loaded only when opened.

const pct = (v, d = 1) => (v == null ? "—" : `${fmt(v, d)}%`);

function Variant({ r }) {
  return (
    <div className={`rounded-lg border p-2 text-[12px] ${r.live ? "border-emerald-500/50 bg-emerald-950/20" : "border-slate-800 bg-slate-950"}`}>
      <div className="flex items-baseline justify-between gap-2">
        <span className="font-semibold text-slate-100">{r.label}{r.live && <span className="ml-1 text-[10px] font-bold text-emerald-300">LIVE</span>}</span>
        <span className="text-sm font-black text-slate-100">{pct(r.edge_annual_pct)}<span className="text-[10px] font-normal text-slate-500">/yr vs market</span></span>
      </div>
      <div className="mt-0.5 flex flex-wrap gap-x-3 text-slate-400">
        <span>premium {pct(r.annual_yield_pct)}/yr</span>
        <span>{r.rolls} rolls</span>
        <span>{r.expired} expired</span>
        <span>{r.assigned} assigned{r.avg_vs_spot_pct != null ? `, ${fmt(Math.abs(r.avg_vs_spot_pct), 1)}% ${r.avg_vs_spot_pct <= 0 ? "under" : "over"} that day's price` : ""}</span>
      </div>
    </div>
  );
}

export default function CspShadow({ fund }) {
  const [open, setOpen] = React.useState(false);
  const [data, setData] = React.useState(null);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => {
    if (!open || data) return;
    api.cspShadow(fund).then(setData).catch((e) => setErr(e.message));
  }, [open, fund, data]);
  const v = data?.verdict || {};
  const real = data?.real;
  const lights = data?.period?.light_days || {};
  return (
    <div className="rounded-xl border border-violet-500/40 bg-violet-950/20 p-2">
      <button type="button" onClick={() => setOpen(!open)} className="flex w-full items-center justify-between gap-2 text-left">
        <span className="text-[13px] font-semibold text-slate-100">🔬 Shadow check — is 80% the right roll point?</span>
        <span className="flex items-center gap-2">
          <span className="rounded bg-violet-700/60 px-1.5 py-0.5 text-[9px] font-bold tracking-wide text-violet-100">NO AUTHORITY</span>
          <span className="text-slate-400">{open ? "▲" : "▼"}</span>
        </span>
      </button>
      {open && (
        <div className="mt-2 space-y-2">
          {err && <div className="text-sm text-rose-300">{err}</div>}
          {!data && !err && <div className="text-sm text-slate-400">Replaying the last year…</div>}
          {data?.error && <div className="text-sm text-slate-400">{data.error}</div>}
          {data && !data.error && (
            <>
              <div className="text-[12px] text-slate-300">
                <FundLink ticker={data.ticker} /> · {data.period.from} → {data.period.to} ({fmt(data.period.weeks, 0)} weeks)
                · lights 🟢 {lights.green || 0} · 🟡 {lights.yellow || 0} · 🔴 {lights.red || 0} days
              </div>
              <div className="rounded-lg border border-white/10 bg-slate-950/70 p-2 text-[12px] text-slate-200">
                <div>• {v.threshold}</div>
                <div>• {v.ladder}</div>
                <div className="mt-1 text-[11px] text-slate-400">{v.note}</div>
              </div>
              <div className="text-[11px] uppercase tracking-wide text-slate-500">When to roll (on the light ladder)</div>
              <div className="space-y-1.5">{data.thresholds.map((r) => <Variant key={r.id} r={r} />)}</div>
              <div className="text-[11px] uppercase tracking-wide text-slate-500">Which strikes (rolling at 80%)</div>
              <div className="space-y-1.5">{data.ladders.map((r) => <Variant key={r.id} r={r} />)}</div>
              {real && real.puts > 0 && (
                <div className="text-[12px] text-slate-300">
                  Your real puts so far: {real.puts} — {real.rolled_or_closed} rolled/closed
                  {real.avg_captured_on_close_pct != null ? ` (avg ${fmt(real.avg_captured_on_close_pct, 0)}% captured)` : ""},
                  {" "}{real.expired} expired, {real.assigned} assigned, {real.open} open.
                </div>
              )}
              <div className="text-[11px] text-slate-500">
                The big number is the result vs. buying at the market: premium, minus what assignments paid above
                that day's price (an in-the-money put's extra premium comes back that way). Per contract, a year
                of daily closes; option prices from the model (implied vol = realized × {data.assumptions.iv_vs_realized}),
                ${fmt(data.assumptions.slippage_per_share, 2)}/share slippage and ${fmt(data.assumptions.commission_per_contract, 2)} commission
                per leg. Auto-roll checks every minute, so live rolls fire a bit sooner than this daily replay.
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
