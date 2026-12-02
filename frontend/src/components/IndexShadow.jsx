import React from "react";
import { api } from "../api.js";
import { Card, Loading, ErrorState, useApi, money, fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";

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

const MOVE_LABEL = {
  roll_down_intrinsic: "Roll-down — in-the-money part set aside",
  roll_up_paid: "Roll-up — paid from the reserve",
  contribution_topup: "Paycheck — topped up first",
  spent_on_shares: "Released excess spent on shares",
};

// Step 4: the roll-up reserve, derived from the log. Money set aside to raise
// call strikes back up after a drop; share buys can never spend it.
function ReservePanel({ r }) {
  const [open, setOpen] = React.useState(false);
  const covered = r.exposure ? Math.min(100, Math.max(0, (r.balance / r.exposure) * 100)) : 100;
  return (
    <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950 p-3 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-semibold text-slate-200">Roll-up reserve</span>
        <button type="button" onClick={() => setOpen((v) => !v)} className="text-xs text-slate-400 underline">
          {open ? "Hide history" : "History"}
        </button>
      </div>
      <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Tile label="Reserve" value={money(r.balance)}
              sub={r.balance < 0 ? "overdrawn — roll-ups cost more than was set aside" : `target ${money(r.target)} (${r.target_pct}% of covered blocks)`} />
        <Tile label="Roll-up exposure" value={money(r.exposure)}
              sub="cost to climb back to pre-drop strikes" />
        <Tile label="Covers" value={r.exposure ? `${fmt(r.coverage_pct, 0)}%` : "—"}
              sub={r.exposure ? "of the exposure" : "no strikes below their high"} />
        <Tile label="Released for shares" value={money(r.excess_released)}
              sub={r.excess_now > r.excess_released ? `${money(r.excess_now)} pending 2 weekly closes` : "above exposure & target"} />
      </div>
      {r.exposure > 0 && (
        <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-800">
          <div className="h-full bg-emerald-500" style={{ width: `${covered}%` }} />
        </div>
      )}
      {r.shortfall > 0 && (
        <div className="mt-2 text-xs text-amber-300">
          {money(r.shortfall)} below target — the next paycheck tops it up before buying shares.
        </div>
      )}
      {open && (
        <div className="mt-2 divide-y divide-slate-800 text-xs">
          {!r.moves.length && <div className="py-1 text-slate-500">Nothing yet.</div>}
          {r.moves.slice().reverse().map((m, i) => (
            <div key={i} className="flex justify-between gap-2 py-1">
              <span className="text-slate-400">
                {m.date} · {MOVE_LABEL[m.kind] || m.kind}
                {m.ticker ? ` · ${m.ticker}` : ""}
                {m.from_strike != null ? ` ${m.from_strike}→${m.to_strike}` : ""}
                {m.extrinsic_part != null ? ` (time value ${money(m.extrinsic_part)} is income)` : ""}
              </span>
              <span className={m.amount >= 0 ? "text-emerald-300" : "text-rose-300"}>{money(m.amount)}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

const box = "rounded border border-slate-700 bg-slate-900/60 px-2 py-1 text-sm text-slate-200";

// Step 6 settings: which fund gets the starter block(s), an optional core stage,
// and how the rotation scores funds. Saved per account.
function AllocationSettings({ alloc, tickers, onSaved }) {
  const [open, setOpen] = React.useState(false);
  const [v, setV] = React.useState(() => ({ ...alloc.settings }));
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState(null);
  const set = (k) => (e) => setV((x) => ({ ...x, [k]: e.target.value }));
  const save = async () => {
    setBusy(true);
    setMsg(null);
    try {
      await api.saveAllocationSettings({
        ...v,
        starter_blocks: Number(v.starter_blocks),
        core_blocks: Number(v.core_blocks),
        discount_ma: Number(v.discount_ma),
      });
      setMsg({ ok: true, text: "Saved." });
      onSaved();
    } catch (e) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setBusy(false);
    }
  };
  const fundSelect = (k, none) => (
    <select className={box} value={v[k] || ""} onChange={set(k)} aria-label={k}>
      <option value="">{none}</option>
      {tickers.map((t) => <option key={t} value={t}>{t}</option>)}
    </select>
  );
  return (
    <div className="mt-2 text-xs">
      <button type="button" onClick={() => setOpen((o) => !o)} className="text-slate-400 underline">
        {open ? "Hide allocation settings" : "Allocation settings"}
      </button>
      {open && (
        <div className="mt-2 flex flex-wrap items-end gap-3 rounded-lg border border-slate-800 bg-slate-950 p-3 text-slate-400">
          <label>Starter fund<div className="mt-1">{fundSelect("starter_fund", "not chosen (suggest)")}</div></label>
          <label>Starter blocks
            <input className={`${box} mt-1 block w-16`} inputMode="numeric" value={v.starter_blocks}
                   onChange={set("starter_blocks")} />
          </label>
          <label>Core fund (optional)<div className="mt-1">{fundSelect("core_fund", "none")}</div></label>
          <label>Core blocks
            <input className={`${box} mt-1 block w-16`} inputMode="numeric" value={v.core_blocks}
                   onChange={set("core_blocks")} />
          </label>
          <label>Then pick by
            <select className={`${box} mt-1 block`} value={v.mode} onChange={set("mode")}>
              <option value="CASHFLOW">Best income per dollar</option>
              <option value="DISCOUNT">Biggest discount to its average</option>
            </select>
          </label>
          {v.mode === "DISCOUNT" && (
            <label>Average
              <select className={`${box} mt-1 block`} value={v.discount_ma} onChange={set("discount_ma")}>
                <option value={50}>50-day</option>
                <option value={200}>200-day</option>
              </select>
            </label>
          )}
          <button type="button" disabled={busy} onClick={save}
                  className="rounded bg-sky-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50">
            {busy ? "Saving…" : "Save"}
          </button>
          {msg && <span className={msg.ok ? "text-emerald-300" : "text-rose-300"}>{msg.text}</span>}
        </div>
      )}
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
              sub={`last ${inflow.weeks} wks: calls ${money(inflow.extrinsic)} · div ${money(inflow.dividends)} · added ${money(inflow.contributions)}${inflow.reserve_topups ? ` − reserve ${money(inflow.reserve_topups)}` : ""}`} />
      </div>
      {nb && (
        <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950 px-3 py-2 text-sm text-slate-300">
          <div>
            Next block: <span className="font-semibold text-slate-100"><FundLink ticker={nb.target} /></span>
            <span className="ml-2 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-slate-400">
              {nb.stage}{nb.suggested ? " · suggested" : ""}
            </span>
            {" "}— {nb.shares_to_go} shares / {money(nb.dollars_to_go)} to go
            {nb.eta_weeks != null
              ? <> · about <span className="text-slate-100">{fmt(nb.eta_weeks, 1)} weeks</span></>
              : " · ETA needs some inflow first"}
          </div>
          <div className="mt-0.5 text-xs text-slate-500">
            {nb.reason}
            {nb.runner_up ? ` Runner-up: ${nb.runner_up}.` : ""}
          </div>
        </div>
      )}
      {data.allocation?.deals?.length > 0 && (
        <div className="mt-2 space-y-0.5 text-xs text-emerald-300">
          {data.allocation.deals.map((d) => <div key={d.ticker}>{d.text}</div>)}
        </div>
      )}
      {data.allocation && (
        <AllocationSettings key={JSON.stringify(data.allocation.settings)} alloc={data.allocation}
                            tickers={Object.keys(data.funds || {})} onSaved={reload} />
      )}
      {data.reserve && <ReservePanel r={data.reserve} />}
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
                <td className="py-1 pr-3 font-semibold"><FundLink ticker={x.ticker} /></td>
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
