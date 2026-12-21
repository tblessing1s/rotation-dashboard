import React from "react";
import { api } from "../api.js";
import { money, fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";

// The feeding plan: where the next dollar goes, weights vs targets, cash until the
// next put, and this week's checklist. Advisory — it only reads what the
// allocation, the lights and the Farm already decided.
const LIGHT = { green: "🟢", yellow: "🟡", red: "🔴" };
const STATE = {
  todo: ["⬜", "text-slate-100"],
  done: ["✅", "text-slate-400"],
  wait: ["⏳", "text-slate-400"],
  skip: ["⏸", "text-slate-400"],
  info: ["ℹ️", "text-slate-300"],
};

function Targets({ funds, onSaved }) {
  const [vals, setVals] = React.useState(() => Object.fromEntries(funds.map((f) => [f.ticker, f.target_pct ?? ""])));
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const total = Object.values(vals).reduce((a, v) => a + (Number(v) || 0), 0);
  const save = async () => {
    setBusy(true); setErr(null);
    try {
      const targets = Object.fromEntries(Object.entries(vals).filter(([, v]) => Number(v) > 0).map(([t, v]) => [t, Number(v)]));
      await api.saveAllocationSettings({ targets, mode: Object.keys(targets).length ? "TARGET" : "CASHFLOW" });
      onSaved?.();
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  return (
    <div className="mt-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2 text-xs text-slate-300">
      <div className="mb-1 text-slate-400">Target weights (%) — new money goes to the fund furthest under its target. Leave blank to use income per dollar.</div>
      <div className="flex flex-wrap gap-2">
        {funds.map((f) => (
          <label key={f.ticker} className="flex items-center gap-1">
            <span className="w-12">{f.ticker}</span>
            <input className="w-16 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-slate-100" inputMode="decimal"
                   value={vals[f.ticker]} onChange={(e) => setVals({ ...vals, [f.ticker]: e.target.value })} />
          </label>
        ))}
      </div>
      <div className="mt-1 flex items-center gap-2">
        <span className={total > 100 ? "text-rose-300" : "text-slate-500"}>Total {fmt(total, 0)}%</span>
        <button type="button" onClick={save} disabled={busy || total > 100}
                className="rounded-full bg-emerald-500 px-3 py-1 font-bold text-slate-950 disabled:opacity-50">
          {busy ? "Saving…" : "Save targets"}
        </button>
        {err && <span className="text-rose-300">{err}</span>}
      </div>
    </div>
  );
}

export default function FeedingPlan({ plan, onChanged }) {
  const [editing, setEditing] = React.useState(false);
  if (!plan) return null;
  const nd = plan.next_dollar || {};
  return (
    <div className="space-y-2 text-sm">
      <div className="rounded-lg border border-emerald-500/40 bg-emerald-950/20 p-2">
        {nd.all_red ? (
          <div className="text-slate-200">🔴 Every fund is red — new money waits (and earns) until one turns yellow.</div>
        ) : (
          <div className="text-slate-200">
            Next dollar → <b><FundLink ticker={nd.fund} /></b>
            {nd.contracts ? <span className="text-emerald-300"> · your cash secures {nd.contracts} put contract{nd.contracts > 1 ? "s" : ""}</span>
              : nd.short_by != null ? <span className="text-slate-400"> · {money(nd.short_by)} more for a contract ({money(nd.cash_per_contract)})</span> : null}
          </div>
        )}
        {nd.skipped_red?.length > 0 && (
          <div className="mt-0.5 text-[11px] text-rose-200">Skipping red: {nd.skipped_red.map((r) => r.ticker).join(", ")} — waiting for yellow.</div>
        )}
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-slate-500">
            <tr><th className="py-1 text-left">Fund</th><th className="text-right">Blocks</th><th className="text-right">Weight</th><th className="text-right">Target</th><th className="text-right">Gap</th></tr>
          </thead>
          <tbody className="divide-y divide-slate-800 text-slate-300">
            {plan.funds.map((f) => (
              <tr key={f.ticker} className={f.ticker === nd.fund ? "text-emerald-200" : ""}>
                <td className="py-1">{LIGHT[f.light] || "●"} <FundLink ticker={f.ticker} /></td>
                <td className="text-right">{f.blocks}</td>
                <td className="text-right">{fmt(f.weight_pct, 1)}%</td>
                <td className="text-right">{f.target_pct != null ? `${fmt(f.target_pct, 0)}%` : "—"}</td>
                <td className={`text-right ${f.gap_pct > 0 ? "text-amber-200" : ""}`}>{f.gap_pct != null ? `${f.gap_pct > 0 ? "+" : ""}${fmt(f.gap_pct, 1)}` : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <button type="button" onClick={() => setEditing(!editing)} className="text-[11px] text-sky-300 underline">
        {editing ? "Close" : plan.targets_set ? "Edit target weights" : "Set target weights"}
      </button>
      {editing && <Targets funds={plan.funds} onSaved={() => { setEditing(false); onChanged?.(); }} />}

      <div>
        <div className="mb-1 text-xs font-semibold text-slate-300">This week</div>
        <ul className="space-y-1 text-xs">
          {plan.checklist.map((c) => {
            const [icon, tone] = STATE[c.state] || STATE.info;
            return (
              <li key={c.id} className={tone}>
                {icon} <b>{c.label}</b> <span className="text-slate-500">— {c.detail}</span>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}

// Settings → Automation: the playbook in force, in plain words.
export function RulesInForce() {
  const [rules, setRules] = React.useState(null);
  React.useEffect(() => { api.indexRules().then((r) => setRules(r.rules)).catch(() => setRules([])); }, []);
  if (!rules?.length) return null;
  return (
    <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
      <div className="mb-1 text-sm font-semibold text-slate-200">Rules in force</div>
      <ul className="space-y-1 text-xs text-slate-300">
        {rules.map((r) => <li key={r.topic}><b className="text-slate-100">{r.topic}:</b> {r.text}</li>)}
      </ul>
      <div className="mt-1 text-[10px] text-slate-500">These are fixed in the app's rules — changing one is a reviewed code change, not a setting.</div>
    </div>
  );
}
