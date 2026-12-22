import React from "react";
import { api } from "../api.js";
import { fmt } from "./ui.jsx";
import { localizeAll } from "../marketTime.js";

// The covered-call auto-roll switch (call_autoroll.py). Off by default; when on —
// and Autopilot + live trading are on — calls due at their capture point or on
// their last day to expiry are rolled by the app itself, credit only, through the ordinary order path.
export default function CallAutoRoll() {
  const [s, setS] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => { api.callAutoroll().then(setS).catch((e) => setErr(e.message)); }, []);
  const flip = async () => {
    const on = !s?.granted;
    if (on && !window.confirm(
      "Turn on call auto-roll? When a covered call is due because its time value is captured or it is on its last day to expiry, the app will place "
      + "a REAL order at Schwab on its own: buy it back and sell the call the roll rules pick, in one order, only for "
      + `a credit of at least $${Number(s?.min_credit ?? 0.05).toFixed(2)}/share. Scheduled, ex-dividend and defensive `
      + "rolls stay yours to tap.")) return;
    setBusy(true); setErr(null);
    try { setS(await api.setCallAutoroll(on)); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  if (!s) return err ? <div className="text-xs text-rose-300">{err}</div> : null;
  const last = (s.last || []).slice(0, 3);
  return (
    <div className={`mb-2 rounded-xl border p-2 ${s.active ? "border-emerald-500/50 bg-emerald-900/15" : "border-white/10 bg-slate-950/60"}`}>
      <div className="flex items-center justify-between gap-2">
        <div className="text-[13px] text-slate-200">
          🔁 <b>Auto-roll calls at capture or expiry</b>
          <span className="ml-1 text-[11px] text-slate-400">
            {s.active ? "on — credit rolls only" : s.granted ? "on, but waiting" : "off"}
          </span>
        </div>
        <button type="button" onClick={flip} disabled={busy} role="switch" aria-checked={!!s.granted}
                aria-label="Auto-roll covered calls"
                className={`relative h-6 w-11 shrink-0 rounded-full transition disabled:opacity-50 ${s.granted ? "bg-emerald-500" : "bg-slate-600"}`}>
          <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white transition ${s.granted ? "left-5" : "left-0.5"}`} />
        </button>
      </div>
      {s.granted && s.blockers.length > 0 && (
        <div className="mt-1 text-[11px] text-amber-300">Not running yet: {localizeAll(s.blockers).join(" · ")}.</div>
      )}
      {last.map((x) => (
        <div key={`${x.at}-${x.ticker}-${x.from}`} className={`mt-1 text-[11px] ${x.result === "placed" ? "text-sky-300" : "text-slate-400"}`}>
          {String(x.at).slice(5, 16).replace("T", " ")} · {x.result === "placed" ? "Placed" : "Refused"}: {x.ticker} {fmt(x.from, 2)}C → {fmt(x.to, 2)}C {x.to_expiration}
          {x.result === "placed" ? ` for ~$${fmt(x.net_per_share, 2)} credit` : ` — ${x.why}`}
        </div>
      ))}
      {err && <div className="mt-1 text-[11px] text-rose-300">{err}</div>}
    </div>
  );
}
