import React from "react";
import { api } from "../api.js";
import { money, fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";

const ACTION = {
  go: ["Sell the next put", "text-emerald-300"],
  wait: ["Wait", "text-amber-300"],
  wait_day: ["Preview — not an entry day", "text-amber-300"],
  none: ["Nothing to recommend", "text-slate-400"],
};

// Cost-basis entry planner: your adjusted cost, the next put, the step ladder for a
// budget. Advice only — nothing here places an order.
export default function EntryLadder({ fund }) {
  const [open, setOpen] = React.useState(false);
  const [budget, setBudget] = React.useState("");
  const [reserve, setReserve] = React.useState("20");
  const [d, setD] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const load = React.useCallback(() => {
    setBusy(true);
    api.cspLadder(fund, budget, reserve).then((x) => { setD(x); setErr(null); })
      .catch((e) => setErr(e.message)).finally(() => setBusy(false));
  }, [fund, budget, reserve]);
  React.useEffect(() => { if (open && !d && !err) load(); }, [open, d, err, load]);
  const act = ACTION[d?.action] || ACTION.none;
  const cur = d?.current;
  const sum = d?.summary;
  return (
    <div className="mb-2 rounded-xl border border-violet-500/40 bg-violet-950/20 p-2">
      <button type="button" onClick={() => setOpen(!open)} className="flex w-full items-center justify-between gap-2 text-left">
        <span className="text-[13px] font-semibold text-slate-100">🪜 Cost-basis entry plan — {fund}</span>
        <span className="flex items-center gap-2">
          <span className="rounded bg-violet-700/60 px-1.5 py-0.5 text-[9px] font-bold tracking-wide text-violet-100">ADVICE ONLY</span>
          <span className="text-slate-400">{open ? "▲" : "▼"}</span>
        </span>
      </button>
      {open && (
        <div className="mt-2 space-y-2 text-[12px] text-slate-200">
          <div className="flex flex-wrap items-end gap-2">
            <label className="text-[11px] text-slate-400">Cash for this position ($)
              <input value={budget} onChange={(e) => setBudget(e.target.value)} inputMode="decimal" placeholder="free cash"
                     className="mt-0.5 block w-28 rounded bg-slate-900 px-1.5 py-1 text-slate-100" />
            </label>
            <label className="text-[11px] text-slate-400">Reserve (%)
              <input value={reserve} onChange={(e) => setReserve(e.target.value)} inputMode="decimal"
                     className="mt-0.5 block w-16 rounded bg-slate-900 px-1.5 py-1 text-slate-100" />
            </label>
            <button type="button" onClick={load} disabled={busy}
                    className="rounded bg-violet-600 px-2 py-1 text-[12px] font-semibold text-white disabled:opacity-50">
              {busy ? "…" : "Plan"}
            </button>
          </div>
          {err && <div className="text-rose-300">{err}</div>}
          {d && (
            <>
              <div className="text-[11px] text-slate-400">
                <FundLink ticker={d.ticker} /> · light {d.light || "?"} · price {d.spot != null ? money(d.spot) : "—"}
                {d.atr != null ? ` · ATR ${fmt(d.atr, 2)}` : ""} · {d.light_plan}
              </div>
              <div className="rounded-lg border border-white/10 bg-slate-950/70 p-2">
                <div className="text-[11px] uppercase tracking-wide text-slate-500">Where your cost stands</div>
                <div>
                  {cur.held_shares} shares at {cur.held_cost != null ? `$${fmt(cur.held_cost, 2)}` : "—"} adjusted
                  {cur.open_put_contracts > 0 && ` · ${cur.open_put_contracts} put${cur.open_put_contracts > 1 ? "s" : ""} working → $${fmt(cur.cost_if_puts_assigned, 2)} if assigned`}
                </div>
                <div className="text-slate-400">
                  Budget {money(d.budget)} − reserve {money(d.reserve)} − already secured {money(d.committed)} = {money(d.deployable)} to deploy.
                </div>
              </div>
              <div className={`font-semibold ${act[1]}`}>{act[0]}: <span className="font-normal text-slate-200">{d.why}</span></div>
              {d.put_error && <div className="text-amber-300">{d.put_error}</div>}
              {d.steps.length > 0 && (
                <table className="w-full text-left text-[11px]">
                  <thead className="text-slate-500">
                    <tr><th>Step</th><th>Put</th><th>Premium</th><th>You enter at</th><th>Cash</th><th>Adjusted cost</th></tr>
                  </thead>
                  <tbody>
                    {d.steps.map((s) => (
                      <tr key={s.step} className={s.projected ? "text-slate-400" : "text-slate-100"}>
                        <td>{s.step}{s.projected ? " (projected)" : " (today)"}</td>
                        <td>{s.contracts} × {fmt(s.strike, 2)}</td>
                        <td>${fmt(s.premium_per_share, 2)}</td>
                        <td>${fmt(s.effective_entry, 2)}</td>
                        <td>{money(s.collateral)}</td>
                        <td>${fmt(s.adjusted_cost_after, 2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {sum && (
                <div className="rounded-lg border border-white/10 bg-slate-950/70 p-2">
                  <div>
                    Break-even after the ladder: <b>${fmt(sum.break_even, 2)}</b> — keep calls at or above it.
                    {sum.saved_vs_all_at_once_per_share > 0 && ` That's $${fmt(sum.saved_vs_all_at_once_per_share, 2)}/share under buying every contract at today's put.`}
                  </div>
                  <div className="text-slate-400">Cash secured {money(sum.collateral)} · cash left {money(sum.cash_left)}.</div>
                  <div className="mt-1 text-[10px] text-slate-500">{sum.note}</div>
                </div>
              )}
              {d.entry_day === false && <div className="text-[11px] text-amber-300">v2 rules enter Thursday/Friday (or on a re-entry) — today this is a preview.</div>}
            </>
          )}
        </div>
      )}
    </div>
  );
}
