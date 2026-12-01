import React from "react";
import { api } from "../api.js";
import { money } from "./ui.jsx";

// 💵 Money that landed at Schwab, waiting for one tap: log it as a paycheck or a
// bonus (a contribution — never income), or dismiss it (a transfer, a refund).
// Nothing is logged until the operator taps.
function when(d) {
  if (!d) return "";
  return new Date(`${d}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export default function DepositCards({ deposits, onChanged }) {
  const [busy, setBusy] = React.useState(null);
  const [err, setErr] = React.useState(null);
  if (!deposits?.length) return null;
  const act = async (d, kind) => {
    setBusy(d.transaction_id);
    setErr(null);
    try {
      if (kind) await api.logDeposit(d.transaction_id, kind);
      else await api.dismissDeposit(d.transaction_id);
      onChanged?.();
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(null);
    }
  };
  const btn = (on) => `flex-1 rounded-full px-3 py-1.5 text-xs font-bold disabled:opacity-50 ${on
    ? "bg-emerald-500 text-slate-950" : "bg-white/10 text-slate-100"}`;
  return (
    <div className="space-y-2">
      {deposits.map((d) => (
        <div key={d.transaction_id} className="rounded-2xl border border-emerald-500/40 bg-emerald-900/15 p-3">
          <div className="flex items-baseline justify-between gap-2">
            <div className="text-sm font-bold text-slate-100">💵 {money(d.amount)} landed at Schwab</div>
            <div className="shrink-0 text-[11px] text-slate-400">{when(d.date)}</div>
          </div>
          <div className="text-[12px] text-slate-300">
            Looks like a <b>{d.guess}</b>. Log it so it counts toward your next block.
            {d.description ? <span className="text-slate-500"> · {d.description}</span> : null}
          </div>
          {d.possible_duplicate && (
            <div className="mt-1 text-[11px] text-amber-300">
              You already logged {money(d.amount)} around then by hand — dismiss this one if it's the same paycheck.
            </div>
          )}
          <div className="mt-2 flex gap-2">
            <button type="button" disabled={busy === d.transaction_id} onClick={() => act(d, "paycheck")}
                    className={btn(d.guess === "paycheck" && !d.possible_duplicate)}>Paycheck</button>
            <button type="button" disabled={busy === d.transaction_id} onClick={() => act(d, "bonus")}
                    className={btn(d.guess === "bonus" && !d.possible_duplicate)}>Bonus</button>
            <button type="button" disabled={busy === d.transaction_id} onClick={() => act(d, null)}
                    className={btn(!!d.possible_duplicate)}>Not a contribution</button>
          </div>
        </div>
      ))}
      {err && <div className="text-sm text-rose-300">{err}</div>}
    </div>
  );
}
