import React from "react";
import { createPortal } from "react-dom";
import { api } from "../api.js";
import { money } from "./ui.jsx";
import { Celebration } from "./GameBits.jsx";

// Excitement + planning extras for the 🔮 Future scene. All planning only: a
// saved plan or a goal never touches the book or any order.

export function whenIn(m) {
  if (m == null) return "not in this horizon";
  if (m === 0) return "already there";
  const y = Math.floor(m / 12);
  const mo = m % 12;
  return [y ? `${y} yr` : "", mo ? `${mo} mo` : ""].filter(Boolean).join(" ");
}

export function dateAt(m) {
  if (m == null) return "";
  const d = new Date();
  d.setMonth(d.getMonth() + m);
  return d.toLocaleDateString(undefined, { month: "short", year: "numeric" });
}

const box = "rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-sm text-slate-100";

// ── 1. ▶ Play my future ──────────────────────────────────────────────────────
export function PlayFuture({ data, onClose }) {
  const rows = data.with_reinvest;
  const cards = data.postcards || [];
  const free = data.milestones?.freedom?.with_reinvest;
  const end = Math.min(rows.length - 1, free != null ? free + 36 : rows.length - 1);
  const reduce = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  const [m, setM] = React.useState(reduce ? end : 0);
  const [playing, setPlaying] = React.useState(!reduce);
  const [fast, setFast] = React.useState(false);
  const [party, setParty] = React.useState(null);
  const partied = React.useRef(false);

  React.useEffect(() => {
    if (!playing || m >= end) return undefined;
    const t = setTimeout(() => setM((x) => Math.min(end, x + 1)), fast ? 25 : 70);
    return () => clearTimeout(t);
  }, [playing, m, end, fast]);

  React.useEffect(() => {
    if (free != null && m >= free && !partied.current) {
      partied.current = true;
      setPlaying(false);
      setParty({ heading: "You made it", badges: [{ id: "free", icon: "🏁", name: `FREEDOM — ${dateAt(free)}` }] });
    }
  }, [m, free]);

  const r = rows[m];
  const target = data.milestones?.freedom?.line || 1;
  const pct = Math.min(100, (r.passive / target) * 100);
  const seen = cards.filter((c) => c.month <= m);
  const latest = seen[seen.length - 1];
  const done = m >= end;

  return createPortal(
    <div className="fixed inset-0 z-[60] flex flex-col bg-gradient-to-b from-fuchsia-950 via-slate-950 to-slate-950 p-4 text-slate-100"
         role="dialog" aria-label="Play my future">
      <style>{`@keyframes fx-pop { 0% { transform: scale(.85); opacity: 0 } 100% { transform: scale(1); opacity: 1 } }`}</style>
      <div className="flex items-center justify-between">
        <div className="text-sm font-bold text-fuchsia-200">▶ Your future</div>
        <button type="button" onClick={onClose} className="rounded-full bg-white/10 px-3 py-1 text-sm">Close</button>
      </div>

      <div className="mx-auto mt-6 w-full max-w-md flex-1 space-y-5 overflow-y-auto">
        <div className="text-center">
          <div className="text-xs uppercase tracking-widest text-slate-400">{dateAt(m)}</div>
          <div className="text-5xl font-black tabular-nums">{m === 0 ? "Today" : `Year ${(m / 12).toFixed(1)}`}</div>
        </div>

        <div className="grid grid-cols-2 gap-3 text-center">
          <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
            <div className="text-[11px] text-slate-400">Blocks</div>
            <div className="text-3xl font-black tabular-nums">▦ {r.blocks}</div>
          </div>
          <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
            <div className="text-[11px] text-slate-400">Passive income</div>
            <div className="text-3xl font-black tabular-nums text-emerald-300">{money(r.passive)}</div>
            <div className="text-[10px] text-slate-500">per month</div>
          </div>
        </div>

        <div>
          <div className="mb-1 flex justify-between text-[11px] text-slate-400">
            <span>🐀 Rat race</span><span>🏁 Freedom {money(target)}/mo</span>
          </div>
          <div className="relative h-4 rounded-full bg-slate-800">
            <div className="h-4 rounded-full bg-gradient-to-r from-violet-500 via-sky-500 to-emerald-400" style={{ width: `${pct}%` }} />
            <div className="absolute -top-2.5 text-2xl transition-[left] duration-100" style={{ left: `calc(${pct}% - 14px)` }}>🧑‍🚀</div>
          </div>
          <div className="mt-1 text-right text-[11px] text-slate-400">{Math.round(pct)}% free</div>
        </div>

        {latest && (
          <div key={latest.key} className="rounded-2xl border border-amber-400/50 bg-amber-900/20 p-4" style={{ animation: "fx-pop 350ms ease-out" }}>
            <div className="text-[11px] uppercase tracking-widest text-amber-300">📬 Postcard · {dateAt(latest.month)}</div>
            <div className="mt-1 text-xl font-black">{latest.icon} {latest.title}</div>
            <div className="text-sm text-slate-300">{latest.text}</div>
          </div>
        )}
        <div className="flex flex-wrap gap-1.5">
          {seen.map((c) => (
            <span key={c.key} className="rounded-full bg-white/10 px-2 py-0.5 text-[11px]">{c.icon} {c.title}</span>
          ))}
        </div>
      </div>

      <div className="mx-auto mt-3 flex w-full max-w-md gap-2">
        {done ? (
          <button type="button" onClick={() => { partied.current = false; setM(0); setPlaying(true); }}
                  className="flex-1 rounded-full bg-gradient-to-r from-violet-500 to-sky-500 py-3 font-black">↺ Play again</button>
        ) : (
          <button type="button" onClick={() => setPlaying((p) => !p)}
                  className="flex-1 rounded-full bg-gradient-to-r from-violet-500 to-sky-500 py-3 font-black">
            {playing ? "❚❚ Pause" : "▶ Play"}
          </button>
        )}
        <button type="button" onClick={() => setFast((f) => !f)} className="rounded-full bg-white/10 px-4 font-bold">
          {fast ? "1×" : "3×"}
        </button>
        <button type="button" onClick={() => { setPlaying(false); setM(end); }} className="rounded-full bg-white/10 px-4 font-bold">⏭</button>
      </div>
      <Celebration news={party} onClose={() => { setParty(null); setPlaying(true); }} />
    </div>,
    document.body,
  );
}

// ── 2. 📬 Postcards from future you ──────────────────────────────────────────
export function Postcards({ cards }) {
  const [all, setAll] = React.useState(false);
  if (!cards?.length) return null;
  const shown = all ? cards : cards.slice(0, 5);
  return (
    <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
      <div className="text-sm font-bold text-slate-200">📬 Postcards from future you</div>
      <ol className="mt-2 space-y-2 border-l border-amber-400/30 pl-3">
        {shown.map((c) => (
          <li key={c.key} className="relative">
            <span className="absolute -left-[19px] top-1 h-2.5 w-2.5 rounded-full bg-amber-400" />
            <div className="text-[11px] text-amber-300">{dateAt(c.month)} · in {whenIn(c.month)}</div>
            <div className="text-sm font-bold text-slate-100">{c.icon} {c.title}</div>
            <div className="text-[12px] text-slate-400">{c.text}</div>
          </li>
        ))}
      </ol>
      {cards.length > 5 && (
        <button type="button" onClick={() => setAll((a) => !a)} className="mt-2 text-xs text-slate-400 underline">
          {all ? "Show fewer" : `Show all ${cards.length}`}
        </button>
      )}
    </div>
  );
}

// ── 4. 🎯 Free by a date ─────────────────────────────────────────────────────
function monthsUntil(ym) {
  const [y, mo] = String(ym).split("-").map(Number);
  if (!y || !mo) return 0;
  const now = new Date();
  return (y - now.getFullYear()) * 12 + (mo - (now.getMonth() + 1));
}

export function GoalPlanner({ inputs, current, freedomMonth, onUse }) {
  const start = React.useMemo(() => {
    const d = new Date();
    d.setMonth(d.getMonth() + Math.max(12, (freedomMonth ?? 120) - 24));
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }, [freedomMonth]);
  const [ym, setYm] = React.useState(start);
  const [res, setRes] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const solve = async () => {
    setBusy(true); setErr(null);
    try {
      setRes(await api.indexForecastGoal(inputs, monthsUntil(ym)));
    } catch (e) { setErr(e.message); setRes(null); } finally { setBusy(false); }
  };
  const extra = res?.per_paycheck != null ? res.per_paycheck - (Number(current) || 0) : null;
  return (
    <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
      <div className="text-sm font-bold text-slate-200">🎯 Pick your freedom date</div>
      <div className="text-[11px] text-slate-400">Choose when you want to be free; see what each paycheck needs to put in.</div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <input type="month" className={box} value={ym} onChange={(e) => setYm(e.target.value)} aria-label="Freedom by" />
        <button type="button" onClick={solve} disabled={busy}
                className="rounded-full bg-emerald-500 px-4 py-1.5 text-sm font-black text-slate-950 disabled:opacity-50">
          {busy ? "Working…" : "What does it take?"}
        </button>
      </div>
      {err && <div className="mt-2 text-sm text-rose-300">{err}</div>}
      {res && (
        <div className="mt-3 rounded-xl border border-emerald-500/40 bg-emerald-900/20 p-3">
          {!res.reachable ? (
            <div className="text-sm text-slate-300">That date isn't reachable with these numbers — try a later date.</div>
          ) : res.per_paycheck === 0 ? (
            <div className="text-sm text-slate-200">You get there by then even with <b>$0</b> more per paycheck. 🎉</div>
          ) : (
            <>
              <div className="text-xs text-slate-400">To be free by {dateAt(res.by_month)}</div>
              <div className="text-2xl font-black text-slate-100">{money(res.per_paycheck)} <span className="text-sm font-normal text-slate-400">per paycheck</span></div>
              <div className="text-[12px] text-slate-300">
                {extra > 0 ? `That's ${money(extra)} more than your ${money(current)} now.`
                  : extra < 0 ? `You're already ${money(-extra)} ahead of that. 💪` : "Exactly your plan now."}
              </div>
              <button type="button" onClick={() => onUse(res.per_paycheck)}
                      className="mt-2 rounded-full bg-white/10 px-3 py-1 text-xs font-bold text-slate-100">Use this amount</button>
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ── 3. 💾 Save + compare plans ───────────────────────────────────────────────
export function PlansPanel({ inputs, onLoad }) {
  const [data, setData] = React.useState(null);
  const [name, setName] = React.useState("");
  const [err, setErr] = React.useState(null);
  const load = React.useCallback(async (p) => {
    setErr(null);
    try { setData(await p); } catch (e) { setErr(e.message); }
  }, []);
  React.useEffect(() => { load(api.indexForecastPlans()); }, [load]);
  const save = async () => {
    await load(api.saveForecastPlan(name.trim(), inputs));
    setName("");
  };
  const rows = data?.compare || [];
  return (
    <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
      <div className="text-sm font-bold text-slate-200">💾 My plans</div>
      <div className="text-[11px] text-slate-400">Save the plan above under a name, then compare plans side by side.</div>
      <div className="mt-2 flex gap-2">
        <input className={`${box} min-w-0 flex-1`} placeholder="Name this plan (e.g. Steady $1,000)" maxLength={40}
               value={name} onChange={(e) => setName(e.target.value)} aria-label="Plan name" />
        <button type="button" onClick={save} disabled={!name.trim()}
                className="rounded-full bg-sky-500 px-4 text-sm font-black text-slate-950 disabled:opacity-40">Save</button>
      </div>
      {err && <div className="mt-2 text-sm text-rose-300">{err}</div>}
      {rows.length > 0 && (
        <div className="mt-3 space-y-2">
          {rows.map((r) => (
            <div key={r.name} className={`rounded-xl border p-3 ${r.fastest ? "border-amber-400/60 bg-amber-900/15" : "border-white/10 bg-slate-950/60"}`}>
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="text-sm font-bold text-slate-100">{r.fastest && "🏆 "}{r.name}</div>
                  {!r.error && (
                    <div className="text-[11px] text-slate-400">
                      {money(r.per_paycheck)}/paycheck{r.bonus_per_year ? ` · ${money(r.bonus_per_year)}/yr bonuses` : ""}{r.fund ? ` · ${r.fund}` : ""}
                    </div>
                  )}
                </div>
                <div className="flex shrink-0 gap-2 text-xs">
                  <button type="button" onClick={() => onLoad(r.inputs)} className="rounded-full bg-white/10 px-2.5 py-1 text-slate-100">Load</button>
                  <button type="button" onClick={() => load(api.deleteForecastPlan(r.name))}
                          className="rounded-full px-2 py-1 text-slate-500 hover:text-rose-300" aria-label={`Delete ${r.name}`}>✕</button>
                </div>
              </div>
              {r.error ? (
                <div className="mt-1 text-xs text-rose-300">{r.error}</div>
              ) : (
                <div className="mt-2 grid grid-cols-3 gap-2 text-center">
                  <div><div className="text-[10px] text-slate-500">🏁 Free in</div><div className="text-sm font-black text-slate-100">{whenIn(r.freedom_month)}</div><div className="text-[10px] text-slate-500">{dateAt(r.freedom_month)}</div></div>
                  <div><div className="text-[10px] text-slate-500">❄️ Snowball</div><div className="text-sm font-black text-slate-100">{whenIn(r.snowball_month)}</div></div>
                  <div><div className="text-[10px] text-slate-500">In 10 yrs</div><div className="text-sm font-black text-slate-100">{r.blocks_10y} blocks</div><div className="text-[10px] text-slate-500">{money(r.passive_10y)}/mo</div></div>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
