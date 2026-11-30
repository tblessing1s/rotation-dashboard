import React from "react";
import { api } from "../api.js";
import { Card, Loading, ErrorState, useApi, money, fmt } from "./ui.jsx";

// Index-accumulation block metrics (Phase 1, Step 3) — SHADOW. Every number is
// derived from the trade log and the Fund Deck's model, and has NO authority: it
// decides nothing. It sits here so it can be checked against broker statements
// before the game screen uses it.

function Shadow() {
  return (
    <span className="rounded bg-violet-500/15 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-violet-300">
      Shadow · no authority
    </span>
  );
}

const SOURCE = {
  realized: "realized (your fills)",
  realized_capped_at_model: "realized, capped at the model (conservative)",
  estimated: "estimated (model)",
  unknown: "unknown",
};
const DIV_BASIS = { booked_ttm: "booked, last 12 mo", quoted_yield: "quoted yield", unknown: "unknown" };

function Tile({ label, value, sub }) {
  return (
    <div className="min-w-0 rounded-lg bg-slate-950 px-3 py-2">
      <div className="text-[10px] uppercase tracking-wide text-slate-500">{label}</div>
      <div className="text-lg font-semibold text-slate-100">{value}</div>
      {sub && <div className="text-[11px] text-slate-500">{sub}</div>}
    </div>
  );
}

export default function IndexShadow() {
  const { data, error, loading, reload } = useApi(() => api.indexMetrics(), []);
  if (loading && !data) return <Card title="Index blocks"><Loading /></Card>;
  if (error && !data) return <Card title="Index blocks"><ErrorState error={error} onRetry={reload} /></Card>;
  const f = data.freedom || {};
  const nb = data.next_block;
  const inflow = data.weekly_inflow || {};
  const watch = Object.values(data.funds || {});

  return (
    <Card title="Index blocks" right={<Shadow />}>
      <p className="mb-3 text-xs text-slate-400">
        Block metrics for the index plan, computed from your trade log. Shown here first so you can check them
        against your Schwab statements before the game screen relies on them. Income per block is your real fills
        once a fund has 20 weeks of history, a labelled model estimate before that.
      </p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Tile label="Blocks owned" value={data.blocks_owned_total} />
        <Tile label="Conservative passive" value={`${money(data.conservative_monthly_passive)}/mo`}
              sub={f.gross_monthly_target ? `of ${money(f.gross_monthly_target)}/mo pre-tax` : null} />
        <Tile label="Freedom gauge" value={f.gauge_pct == null ? "—" : `${fmt(f.gauge_pct, 1)}%`}
              sub={f.blocks_to_freedom == null ? null : `${f.blocks_to_freedom} blocks to go`} />
        <Tile label="Weekly inflow" value={`${money(inflow.average)}/wk`}
              sub={`last ${inflow.weeks} wks: calls ${money(inflow.extrinsic)} · div ${money(inflow.dividends)} · added ${money(inflow.contributions)}`} />
      </div>
      {nb && (
        <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950 px-3 py-2 text-sm text-slate-300">
          Next block: <span className="font-semibold text-slate-100">{nb.target}</span>
          {" "}— {nb.shares_to_go} shares / {money(nb.dollars_to_go)} to go
          {nb.eta_weeks != null ? <> · about <span className="text-slate-100">{fmt(nb.eta_weeks, 1)} weeks</span></> : " · ETA needs some inflow first"}
          {nb.runner_up ? <span className="text-slate-500"> · runner-up {nb.runner_up}</span> : null}
          <span className="text-slate-500"> (best income per dollar)</span>
        </div>
      )}
      {data.passive_incomplete_for?.length > 0 && (
        <div className="mt-2 text-xs text-amber-300">
          No income figure yet for {data.passive_incomplete_for.join(", ")} — not counted in passive income.
        </div>
      )}
      <div className="mt-3 overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-[11px] uppercase tracking-wide text-slate-500">
            <tr>
              <th className="py-1 pr-3">Fund</th>
              <th className="py-1 pr-3 text-right">Shares</th>
              <th className="py-1 pr-3 text-right">Blocks</th>
              <th className="py-1 pr-3 text-right">To next</th>
              <th className="py-1 pr-3 text-right">Calls/block/wk</th>
              <th className="py-1 pr-3 text-right">Div/block/mo</th>
              <th className="py-1 pr-3 text-right">Per block/mo</th>
              <th className="py-1 text-right">Passive/mo</th>
            </tr>
          </thead>
          <tbody>
            {watch.filter((x) => x.shares > 0).concat(watch.filter((x) => !x.shares)).map((x) => (
              <tr key={x.ticker} className={`border-t border-slate-800 ${x.shares ? "" : "text-slate-500"}`}>
                <td className="py-1 pr-3 font-semibold">{x.ticker}</td>
                <td className="py-1 pr-3 text-right">{x.shares}</td>
                <td className="py-1 pr-3 text-right">{x.blocks_owned}</td>
                <td className="py-1 pr-3 text-right">{x.shares_to_next_block} sh · {money(x.dollars_to_next_block)}</td>
                <td className="py-1 pr-3 text-right" title={SOURCE[x.juice_source]}>
                  {money(x.conservative_weekly_juice_per_block)}
                  <span className="ml-1 text-[10px] text-slate-500">{x.juice_source.startsWith("realized") ? "real" : "est"} · {x.cadence}</span>
                </td>
                <td className="py-1 pr-3 text-right" title={DIV_BASIS[x.dividend_basis]}>{money(x.monthly_dividend_per_block)}</td>
                <td className="py-1 pr-3 text-right">{money(x.monthly_per_block)}</td>
                <td className="py-1 text-right">{x.blocks_owned ? money(x.monthly_passive) : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data.other_holdings?.length > 0 && (
        <div className="mt-2 text-xs text-slate-500">
          Other holdings, not counted as index blocks:{" "}
          {data.other_holdings.map((o) => `${o.ticker} (${o.shares})`).join(", ")}
        </div>
      )}
      <p className="mt-2 text-[11px] text-slate-500">
        Strike depth: {data.depth} light · month = {data.weeks_per_month} weeks · whole blocks only count toward
        passive income.
      </p>
    </Card>
  );
}
