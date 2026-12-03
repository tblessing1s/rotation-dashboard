import React from "react";
import { api } from "../api.js";
import { money } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";

// 🔗 What the book knows vs what Schwab reports — read-only. A difference is
// shown with its fix (adopt the trade in Settings → Data health), never patched.
function ago(iso) {
  if (!iso) return "";
  const t = new Date(String(iso).slice(0, 19) + "Z");
  const h = Math.round((Date.now() - t.getTime()) / 3600000);
  return h < 1 ? "just now" : h < 48 ? `${h}h ago` : `${Math.round(h / 24)}d ago`;
}

export default function SchwabSync({ onNavigate }) {
  const [s, setS] = React.useState(null);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => {
    api.indexSync().then(setS).catch((e) => setErr(e.message));
  }, []);
  if (err) return <div className="rounded-2xl border border-rose-700/50 bg-rose-950/30 p-3 text-sm text-rose-200">Schwab sync: {err}</div>;
  if (!s) return <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3 text-sm text-slate-400">🔗 Checking Schwab…</div>;

  const c = s.cash || {};
  const live = c.source === "schwab";
  const badge = s.demo ? ["Demo data", "bg-amber-500/15 text-amber-300"]
    : live ? ["Live from Schwab", "bg-emerald-500/15 text-emerald-300"]
      : ["Last known value", "bg-slate-500/20 text-slate-300"];
  return (
    <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
      <div className="flex items-center justify-between gap-2">
        <div className="text-sm font-bold text-slate-200">🔗 Schwab</div>
        <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${badge[1]}`}>{badge[0]}</span>
      </div>

      <div className={`mt-2 grid ${c.put_set_aside > 0 ? "grid-cols-2 sm:grid-cols-4" : "grid-cols-3"} gap-2 text-center`}>
        <div className="rounded-xl bg-slate-950/60 p-2">
          <div className="text-[10px] text-slate-500">Cash</div>
          <div className="text-base font-black text-slate-100">{c.amount != null ? money(c.amount) : "—"}</div>
        </div>
        {c.put_set_aside > 0 && (
          <div className="rounded-xl bg-slate-950/60 p-2">
            <div className="text-[10px] text-slate-500">🔒 For your puts</div>
            <div className="text-base font-black text-amber-200">−{money(c.put_set_aside)}</div>
          </div>
        )}
        <div className="rounded-xl bg-slate-950/60 p-2">
          <div className="text-[10px] text-slate-500">Call reserve</div>
          <div className="text-base font-black text-slate-100">{money(c.reserve || 0)}</div>
        </div>
        <div className="rounded-xl bg-emerald-900/20 p-2">
          <div className="text-[10px] text-slate-500">Free to build</div>
          <div className="text-base font-black text-emerald-300">{c.spendable != null ? money(c.spendable) : "—"}</div>
        </div>
      </div>
      {c.held_by_broker && c.put_set_aside_total > 0 && (
        <div className="mt-1 text-[11px] text-slate-400">Schwab already holds {money(c.put_set_aside_total)} back for your puts — it's not in the cash above.</div>
      )}
      {c.pending_deposits > 0 && (
        <div className="mt-1 text-[11px] text-sky-300">⏳ {money(c.pending_deposits)} deposit pending at Schwab — counts once Schwab releases it for trading.</div>
      )}
      {c.error && !s.demo && (
        <div className="mt-1 text-[11px] text-amber-300">Couldn't reach Schwab just now ({c.error}) — showing the last known cash.</div>
      )}
      {s.demo && (
        <div className="mt-1 text-[11px] text-amber-300">The app is in demo mode, so it isn't reading Schwab. Switch to Live data in Settings.</div>
      )}

      {s.holdings?.length > 0 && (
        <div className="mt-3">
          <div className="mb-1 flex items-baseline justify-between text-[11px] text-slate-400">
            <span>Index-fund shares</span>
            <span>{s.holdings_known ? `Schwab checked ${ago(s.holdings_as_of)}${s.holdings_fresh ? "" : " (stale)"}` : "Schwab holdings not checked yet"}</span>
          </div>
          <table className="w-full text-sm">
            <thead className="text-left text-[10px] uppercase tracking-wide text-slate-500">
              <tr><th className="py-1">Fund</th><th className="py-1 text-right">In the game</th><th className="py-1 text-right">At Schwab</th><th className="py-1 text-right" /></tr>
            </thead>
            <tbody>
              {s.holdings.map((r) => (
                <tr key={r.ticker} className="border-t border-slate-800 text-slate-300">
                  <td className="py-1 font-semibold text-slate-100"><FundLink ticker={r.ticker} /></td>
                  <td className="py-1 text-right">{r.book_shares}</td>
                  <td className="py-1 text-right">{r.schwab_shares ?? "—"}</td>
                  <td className="py-1 text-right">
                    {r.difference == null ? "" : r.difference === 0 ? <span className="text-emerald-300">✓</span>
                      : <span className="text-amber-300">{r.difference > 0 ? "+" : ""}{r.difference}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {s.in_sync ? (
        <div className="mt-2 text-[11px] text-emerald-300">✓ The game matches your Schwab account.</div>
      ) : (s.mismatches > 0 || s.pending_trades > 0) && (
        <div className="mt-2 rounded-xl border border-amber-500/40 bg-amber-900/15 p-2 text-[12px] text-amber-100">
          {s.pending_trades > 0
            ? `Schwab has ${s.pending_trades} index trade${s.pending_trades > 1 ? "s" : ""} the game hasn't counted yet. Adopt ${s.pending_trades > 1 ? "them" : "it"} and the shares join your blocks.`
            : "Schwab holds shares the game hasn't counted — usually trades made at Schwab before or outside the app."}
          {onNavigate && (
            <button type="button" onClick={() => onNavigate("Settings")} className="ml-1 font-bold underline">
              Review in Settings → Data health
            </button>
          )}
        </div>
      )}
    </div>
  );
}
