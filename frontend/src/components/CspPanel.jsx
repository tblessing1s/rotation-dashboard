import React from "react";
import CspShadow from "./CspShadow.jsx";
import { api } from "../api.js";
import { money, fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";

// 🌱 The put flywheel on the Farm: get paid while waiting to buy a block.
// Suggestions, plus ONE order the operator can place: "Place at Schwab" sells the
// suggested put after a confirm (csp_entry.py), and the app books it the moment
// Schwab reports the fill. Or place it at Schwab yourself and log it here; either
// way the same put events are booked, the ones a Schwab adoption would.
const STAGES = [
  { id: "cash", icon: "💵", label: "Cash" },
  { id: "put", icon: "🌱", label: "Sell a put" },
  { id: "shares", icon: "🧱", label: "Assigned: a block", lines: ["Assigned", "a block"] },
  { id: "calls", icon: "🌾", label: "Covered calls", lines: ["Covered", "calls"] },
];
const usd2 = (x) => (x == null ? "—" : `$${Number(x).toFixed(2)}`);
const LIGHT_DOT = { green: "🟢", yellow: "🟡", red: "🔴" };

// The flywheel itself: four stations on a rim, turning clockwise. The station
// you're at glows, the rim segment that brought you there lights up, and the
// spokes turn slowly (still under reduced motion).
const WHEEL = { c: 150, r: 104, node: 33, gap: 24 };
const STAGE_ANGLE = { cash: -90, put: 0, shares: 90, calls: 180 };
const NOW_LINE = {
  cash: "Cash waiting — sell a put to get paid while you wait",
  put: "A put is working — paid now, shares at a discount if assigned",
  shares: "You own a block — time to sell covered calls",
  calls: "Calls are paying — premium spins back to cash",
};
const polar = (deg, r = WHEEL.r) => {
  const t = (deg * Math.PI) / 180;
  return [WHEEL.c + r * Math.cos(t), WHEEL.c + r * Math.sin(t)];
};
function arc(from, to) {
  const [x1, y1] = polar(from + WHEEL.gap);
  const [x2, y2] = polar(to - WHEEL.gap);
  return `M ${x1.toFixed(1)} ${y1.toFixed(1)} A ${WHEEL.r} ${WHEEL.r} 0 0 1 ${x2.toFixed(1)} ${y2.toFixed(1)}`;
}

function Wheel({ stage, fund }) {
  const idx = Math.max(0, STAGES.findIndex((s) => s.id === stage));
  const cur = STAGES[idx];
  const label = `The flywheel: ${STAGES.map((s) => s.label).join(" → ")} → back to cash. Now: ${cur.label}.`;
  return (
    <div className="mx-auto w-full max-w-[320px]">
      <svg viewBox="0 0 300 300" role="img" aria-label={label} className="block h-auto w-full">
        <defs>
          <marker id="fw-arrow" viewBox="0 0 10 10" refX="6" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
            <path d="M0,0 L10,5 L0,10 z" fill="#475569" />
          </marker>
          <marker id="fw-arrow-on" viewBox="0 0 10 10" refX="6" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
            <path d="M0,0 L10,5 L0,10 z" fill="#34d399" />
          </marker>
          <radialGradient id="fw-hub" cx="50%" cy="45%" r="60%">
            <stop offset="0%" stopColor="#0f2a24" />
            <stop offset="100%" stopColor="#020617" />
          </radialGradient>
        </defs>
        {/* The rim and slowly turning spokes */}
        <circle cx={WHEEL.c} cy={WHEEL.c} r={WHEEL.r} fill="none" stroke="#1e293b" strokeWidth="16" />
        <circle cx={WHEEL.c} cy={WHEEL.c} r={WHEEL.r + 8} fill="none" stroke="#0f172a" strokeWidth="1" />
        <g className="animate-[spin_48s_linear_infinite] motion-reduce:animate-none"
           style={{ transformOrigin: "150px 150px", transformBox: "view-box" }}>
          {Array.from({ length: 8 }, (_, i) => {
            const d = i * 45 + 22.5;
            const [x1, y1] = polar(d, 44);
            const [x2, y2] = polar(d, WHEEL.r - 9);
            return <line key={i} x1={x1} y1={y1} x2={x2} y2={y2} stroke="#1e293b" strokeWidth="3" strokeLinecap="round" />;
          })}
        </g>
        {/* Rim segments: cash → put → shares → calls → cash */}
        {STAGES.map((s, i) => {
          const nxt = STAGES[(i + 1) % STAGES.length];
          const from = STAGE_ANGLE[s.id];
          const to = STAGE_ANGLE[nxt.id] + (i === STAGES.length - 1 ? 360 : 0);
          const on = nxt.id === stage;
          return (
            <path key={s.id} d={arc(from, to)} fill="none" stroke={on ? "#34d399" : "#475569"}
                  strokeWidth={on ? 4 : 2.5} strokeLinecap="round" markerEnd={`url(#${on ? "fw-arrow-on" : "fw-arrow"})`} />
          );
        })}
        {/* "premium back to cash" along the return segment */}
        {(() => {
          const [x, y] = polar(-135, WHEEL.r + 22);
          return <text x={x} y={y} textAnchor="middle" fontSize="9" fill="#64748b" transform={`rotate(-45 ${x} ${y})`}>premium ↺ cash</text>;
        })()}
        {/* Hub */}
        <circle cx={WHEEL.c} cy={WHEEL.c} r="44" fill="url(#fw-hub)" stroke="#34d399" strokeOpacity="0.45" strokeWidth="1.5" />
        <text x={WHEEL.c} y={WHEEL.c - 16} textAnchor="middle" fontSize="8.5" letterSpacing="1.5" fill="#6ee7b7">NOW</text>
        <text x={WHEEL.c} y={WHEEL.c + 5} textAnchor="middle" fontSize="18">{cur.icon}</text>
        <text x={WHEEL.c} y={WHEEL.c + 24} textAnchor="middle" fontSize="11" fontWeight="700" fill="#f1f5f9">{fund || "—"}</text>
        {/* Stations */}
        {STAGES.map((s) => {
          const [x, y] = polar(STAGE_ANGLE[s.id]);
          const on = s.id === stage;
          const words = s.lines || [s.label];
          return (
            <g key={s.id}>
              {on && <circle cx={x} cy={y} r={WHEEL.node + 6} fill="#34d399" opacity="0.18" />}
              <circle cx={x} cy={y} r={WHEEL.node} fill={on ? "#064e3b" : "#020617"}
                      stroke={on ? "#34d399" : "#334155"} strokeWidth={on ? 2.5 : 1.5} />
              <text x={x} y={y - (words.length > 1 ? 6 : 2)} textAnchor="middle" fontSize="16">{s.icon}</text>
              {words.map((w, k) => (
                <text key={k} x={x} y={y + (words.length > 1 ? 10 : 15) + k * 10} textAnchor="middle"
                      fontSize="8.5" fontWeight="600" fill={on ? "#f1f5f9" : "#94a3b8"}>{w}</text>
              ))}
            </g>
          );
        })}
      </svg>
      <div className="-mt-1 text-center text-[12px] text-slate-300">{NOW_LINE[cur.id]}</div>
    </div>
  );
}

function Row({ label, value, sub, warn }) {
  return (
    <div className="flex items-baseline justify-between gap-2 py-0.5 text-[13px]">
      <span className="text-slate-400">{label}</span>
      <span className={`text-right ${warn ? "text-amber-300" : "text-slate-100"}`}>
        {value}{sub && <span className="ml-1 text-[11px] text-slate-500">{sub}</span>}
      </span>
    </div>
  );
}

function LogPut({ put, onDone }) {
  const [premium, setPremium] = React.useState(String(put.premium_per_share));
  const [qty, setQty] = React.useState(String(put.contracts || 1));
  const [commission, setCommission] = React.useState("0.65");
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const box = "w-24 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-sm text-slate-100";
  const save = async () => {
    setBusy(true); setErr(null);
    try {
      await api.execute({
        action: "put_opened", ticker: put.ticker, strike: put.strike, expiration: put.expiration,
        contracts: Math.max(1, parseInt(qty, 10) || 1), premium_per_share: Number(premium), commission: commission === "" ? undefined : Number(commission),
        strategy: "csp_flywheel",
      });
      onDone();
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  return (
    <div className="mt-2 rounded-xl border border-white/10 bg-slate-950/70 p-2 text-xs text-slate-300">
      <div className="mb-1 text-slate-400">Placed it at Schwab yourself? Log what you got:</div>
      <div className="flex flex-wrap items-end gap-2">
        <label>Contracts<br /><input className="w-16 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-sm text-slate-100" inputMode="numeric" value={qty} onChange={(e) => setQty(e.target.value)} /></label>
        <label>Premium / share<br /><input className={box} inputMode="decimal" value={premium} onChange={(e) => setPremium(e.target.value)} /></label>
        <label>Commission<br /><input className={box} inputMode="decimal" value={commission} onChange={(e) => setCommission(e.target.value)} /></label>
        <button type="button" onClick={save} disabled={busy}
                className="rounded-full bg-emerald-500 px-3 py-1.5 font-bold text-slate-950 disabled:opacity-50">
          {busy ? "Logging…" : "Log this put"}
        </button>
      </div>
      {err && <div className="mt-1 text-rose-300">{err}</div>}
    </div>
  );
}

function Outcome({ fund, put, onDone }) {
  const [busy, setBusy] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const book = async (kind) => {
    setBusy(kind); setErr(null);
    try {
      const base = { ticker: fund, strike: put.strike, expiration: put.expiration, contracts: put.contracts || 1,
                     strategy: "csp_flywheel" };
      if (kind === "expired") await api.execute({ ...base, action: "put_closed", reason: "expired_worthless" });
      else await api.execute({ ...base, action: "put_assigned", assignment_date: put.expiration });
      onDone();
    } catch (e) { setErr(e.message); } finally { setBusy(null); }
  };
  return (
    <div className="mt-2 flex flex-wrap gap-2">
      <button type="button" disabled={!!busy} onClick={() => book("expired")}
              className="rounded-full bg-white/10 px-3 py-1.5 text-xs font-bold text-slate-100 disabled:opacity-50">
        {busy === "expired" ? "…" : "It expired (keep the premium)"}
      </button>
      <button type="button" disabled={!!busy} onClick={() => book("assigned")}
              className="rounded-full bg-amber-400 px-3 py-1.5 text-xs font-bold text-slate-950 disabled:opacity-50">
        {busy === "assigned" ? "…" : "I was assigned (100 shares)"}
      </button>
      {err && <div className="w-full text-xs text-rose-300">{err}</div>}
    </div>
  );
}

// Schwab already reported the assignment: one tap books it (the shares join the
// blocks, then the Farm suggests their first call).
function ConfirmAssignment({ a, onDone }) {
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const go = async () => {
    setBusy(true); setErr(null);
    try { await api.adoptCspAssignment(a.transaction_id); onDone(); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  return (
    <div className="mt-2 rounded-lg border border-amber-400/50 bg-amber-900/20 p-2 text-[12px] text-amber-100">
      Schwab shows this {usd2(a.strike)} put was <b>assigned</b>{a.time ? ` (${String(a.time).slice(0, 10)})` : ""}.
      <button type="button" onClick={go} disabled={busy}
              className="ml-2 rounded-full bg-amber-400 px-3 py-1 text-xs font-bold text-slate-950 disabled:opacity-50">
        {busy ? "…" : "Confirm the assignment"}
      </button>
      {err && <div className="mt-1 text-rose-300">{err}</div>}
    </div>
  );
}

function Campaigns({ camps }) {
  if (!camps?.length) return <div className="text-xs text-slate-500">No puts yet — your first one starts the wheel.</div>;
  return (
    <div className="space-y-2">
      {camps.slice().reverse().map((c, i) => (
        <div key={`${c.ticker}-${c.started}-${i}`} className="rounded-xl border border-white/10 bg-slate-950/60 p-2 text-xs text-slate-300">
          <div className="flex items-baseline justify-between gap-2">
            <span className="font-bold text-slate-100"><FundLink ticker={c.ticker} /> · {c.status === "assigned" ? "✅ assigned" : "🌱 in progress"}</span>
            <span className="text-emerald-300">{money(c.net_premium)} kept</span>
          </div>
          <div className="mt-1 divide-y divide-slate-800">
            {c.puts.map((p) => (
              <div key={p.id || `${p.strike}-${p.expiration}`} className="flex flex-wrap justify-between gap-x-3 py-0.5">
                <span>{fmt(p.strike, 2)} put · exp {p.expiration}</span>
                <span className="text-slate-400">
                  {money(p.premium)} · fee {usd2(p.commission)}{p.debit ? ` · paid ${money(p.debit)}` : ""} ·{" "}
                  <b className={p.outcome === "assigned" ? "text-amber-300" : p.outcome === "open" ? "text-sky-300" : "text-slate-200"}>{p.outcome}</b>
                  {p.auto && <span className="ml-1 text-[10px] text-slate-500">(auto-recorded)</span>}
                </span>
              </div>
            ))}
          </div>
          <div className="mt-1 text-slate-400">
            Premium {usd2(c.premium_total)} − fees {usd2(c.commission_total)}{c.debit_total ? ` − buy-backs ${usd2(c.debit_total)}` : ""} = {usd2(c.net_premium)}
          </div>
          {c.status === "assigned" ? (
            <div className="font-semibold text-slate-100">
              Adjusted cost basis {usd2(c.adjusted_cost_basis)}/share
              <span className="ml-1 font-normal text-slate-500">(strike {usd2(c.assigned_strike)} − premiums)</span>
              <div className="text-[11px] font-normal text-slate-400">
                🌾 Its covered calls never go below this — see the plot above to plant its first call.
              </div>
            </div>
          ) : c.basis_if_assigned != null && (
            <div className="text-slate-300">If assigned: adjusted basis {usd2(c.basis_if_assigned)}/share</div>
          )}
        </div>
      ))}
      <div className="text-[10px] text-slate-500">
        Adjusted basis is for your planning. The trade log keeps assigned shares at the strike and the premium as
        income — it isn't your tax record.
      </div>
    </div>
  );
}

// "Auto-roll at 80%": when on (and Autopilot + live trading are on), the app
// places the roll itself — buy back + next week's put, one order, for a credit.
// One-tap entry: place the suggested put at Schwab; the fill books itself.
function PlacePut({ put, onDone, onWorking }) {
  const [s, setS] = React.useState(null);
  const [qty, setQty] = React.useState(put?.contracts || 1);
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const [done, setDone] = React.useState(null);
  const working = s?.orders || [];
  const doneRef = React.useRef(onDone);
  doneRef.current = onDone;
  const prev = React.useRef(0);
  const onWorkingRef = React.useRef(onWorking);
  onWorkingRef.current = onWorking;
  const load = React.useCallback(() => api.cspEntry().then((n) => {
    const filled = (n.events || []).find((e) => e.result === "filled");
    if (filled) setDone(`Filled: ${filled.contracts} × $${Number(filled.premium_per_share).toFixed(2)} — booked in your log.`);
    const count = (n.orders || []).length;
    if (prev.current && !count) doneRef.current?.();
    prev.current = count;
    onWorkingRef.current?.(count);
    setS(n);
  }).catch((e) => setErr(e.message)), []);
  React.useEffect(() => { load(); }, [load]);
  React.useEffect(() => {
    if (!working.length) return undefined;
    const id = setInterval(load, 15000);
    return () => clearInterval(id);
  }, [working.length, load]);
  const place = async () => {
    const n = Math.max(1, Math.min(put.contracts || 1, qty));
    if (!window.confirm(
      `Place a REAL order at Schwab?\n\nSell to open ${n} ${put.ticker} ${put.strike} put${n > 1 ? "s" : ""} `
      + `expiring ${put.expiration}, limit $${Number(put.price.target).toFixed(2)} (the mid). If it doesn't fill, `
      + `the app lowers it one tick every 2 minutes (3 times at most), never below $${Number(put.price.floor).toFixed(2)}, then cancels.\n\n`
      + `Cash secured: $${(put.strike * 100 * n).toLocaleString()}. When it fills, it's logged for you.`)) return;
    setBusy(true); setErr(null); setDone(null);
    try {
      const r = await api.placeCspEntry({ ticker: put.ticker, strike: put.strike, expiration: put.expiration, contracts: n });
      prev.current = (r.orders || []).length;
      onWorkingRef.current?.(prev.current);
      setS(r);
    } catch (e) {
      setErr(e.message);
      if (/moved/.test(e.message)) onDone();
    } finally { setBusy(false); }
  };
  const cancel = async (id) => {
    setBusy(true); setErr(null);
    try { setS(await api.cancelCspEntry(id)); await load(); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  if (!s) return null;
  if (!working.length && !put) return done ? <div className="mt-2 text-xs text-emerald-300">✅ {done}</div> : null;
  return (
    <div className="mt-2 rounded-xl border border-emerald-500/50 bg-emerald-950/30 p-2 text-xs text-slate-300">
      {working.map((o) => (
        <div key={o.entry_id} className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-sky-300">
            ⏳ Working at Schwab: sell {o.contracts} {o.ticker} {fmt(o.strike, 2)}P {o.expiration} at ${fmt(o.limit, 2)}
            {" "}(step {o.steps + 1} of {(s.max_steps || 3) + 1}){o.filled ? ` · ${o.filled} filled and booked` : ""}
            {o.canceling ? " · cancelling…" : ""}
          </span>
          {!o.user_cancel && (
            <button type="button" onClick={() => cancel(o.entry_id)} disabled={busy}
                    className="rounded-full border border-slate-600 px-2 py-0.5 text-slate-200 disabled:opacity-50">Cancel</button>
          )}
        </div>
      ))}
      {!working.length && put && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            {(put.contracts || 1) > 1 && (
              <span className="flex items-center gap-1">
                <button type="button" aria-label="Fewer contracts" onClick={() => setQty(Math.max(1, qty - 1))}
                        className="h-7 w-7 rounded-full border border-slate-600 text-slate-200">−</button>
                <span className="w-6 text-center text-sm font-bold text-slate-100">{qty}</span>
                <button type="button" aria-label="More contracts" onClick={() => setQty(Math.min(put.contracts, qty + 1))}
                        className="h-7 w-7 rounded-full border border-slate-600 text-slate-200">+</button>
              </span>
            )}
            <button type="button" onClick={place} disabled={busy || !s.ready || put.price?.target == null}
                    className="rounded-full bg-emerald-500 px-4 py-2 text-sm font-bold text-slate-950 disabled:opacity-50">
              {busy ? "Placing…" : `Place at Schwab · ${usd2(put.price?.target)}`}
            </button>
          </div>
          {!s.ready && <div className="mt-1 text-[11px] text-amber-300">Can't place from here right now: {s.blockers.join(" · ")}.</div>}
          {s.ready && <div className="mt-1 text-[11px] text-slate-400">You confirm first. It's logged automatically when it fills.</div>}
        </>
      )}
      {done && <div className="mt-1 text-emerald-300">✅ {done}</div>}
      {err && <div className="mt-1 text-rose-300">{err}</div>}
    </div>
  );
}

function AutoRoll() {
  const [s, setS] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => { api.cspAutoroll().then(setS).catch((e) => setErr(e.message)); }, []);
  const flip = async () => {
    const on = !s?.granted;
    if (on && !window.confirm(
      "Turn on auto-roll? When a put has captured 80% of its premium, the app will place a REAL order at "
      + "Schwab on its own: buy it back and sell next week's put in one order, always for a credit. If the new "
      + "put doesn't fit your cash, it just buys the old one back. Entering new puts stays manual.")) return;
    setBusy(true); setErr(null);
    try { setS(await api.setCspAutoroll(on)); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  if (!s) return err ? <div className="text-xs text-rose-300">{err}</div> : null;
  return (
    <div className={`rounded-xl border p-2 ${s.active ? "border-emerald-500/50 bg-emerald-900/15" : "border-white/10 bg-slate-950/60"}`}>
      <div className="flex items-center justify-between gap-2">
        <div className="text-[13px] text-slate-200">
          🔁 <b>Auto-roll at {fmt(s.capture_pct, 0)}%</b>
          <span className="ml-1 text-[11px] text-slate-400">
            {s.active ? "on — rolls itself to next week's put" : s.granted ? "on, but waiting" : "off"}
          </span>
        </div>
        <button type="button" onClick={flip} disabled={busy} role="switch" aria-checked={!!s.granted}
                aria-label="Auto-roll at 80%"
                className={`relative h-6 w-11 shrink-0 rounded-full transition disabled:opacity-50 ${s.granted ? "bg-emerald-500" : "bg-slate-600"}`}>
          <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white transition ${s.granted ? "left-5" : "left-0.5"}`} />
        </button>
      </div>
      {s.granted && s.blockers.length > 0 && (
        <div className="mt-1 text-[11px] text-amber-300">Not running yet: {s.blockers.join(" · ")}.</div>
      )}
      {(s.orders || []).map((o) => (
        <div key={o.roll_id} className="mt-1 text-[11px] text-sky-300">
          Working: {o.kind === "roll" ? "roll" : "close"} {o.ticker} {fmt(o.old?.strike, 2)}P
          {o.new ? ` → ${fmt(o.new.strike, 2)}P ${o.new.expiration}` : ""} at ${fmt(o.limit, 2)}
          {o.kind === "roll" ? " credit" : ""} (step {o.steps + 1} of 4)
        </div>
      ))}
      {err && <div className="mt-1 text-[11px] text-rose-300">{err}</div>}
    </div>
  );
}

// Early-assignment watch on the open put (warn only — nothing trades).
const EARLY_TONE = {
  high: { box: "border-amber-400/70 bg-amber-950/40", tag: "⚠️ May be assigned early" },
  watch: { box: "border-amber-700/60 bg-amber-950/20", tag: "👀 Watch: near early assignment" },
  low: { box: "border-white/10 bg-slate-950/50", tag: "Early assignment: unlikely" },
};
function EarlyWatch({ r }) {
  if (!r || r.level === "none" || r.level === "unknown") return null;
  const t = EARLY_TONE[r.level] || EARLY_TONE.low;
  return (
    <div className={`mt-2 rounded-lg border p-2 text-[12px] text-slate-200 ${t.box}`}>
      <div className="font-semibold">{t.tag}</div>
      <div className="text-slate-300">{r.why}</div>
      {r.what_to_do && <div className="mt-0.5 text-slate-400">{r.what_to_do}</div>}
      {r.extrinsic != null && (
        <div className="mt-0.5 text-[11px] text-slate-500">
          time value {usd2(r.extrinsic)} vs interest on the strike {usd2(r.carry)} · {r.days_left} day{r.days_left === 1 ? "" : "s"} left
          {r.ex_date ? ` · ex-dividend ${r.ex_date}` : ""}
        </div>
      )}
    </div>
  );
}

// The cap on contracts per put; the suggestion sizes to what free cash secures, up to it.
function MaxContracts({ sizing, limit, onDone }) {
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const cap = sizing?.cap ?? 1;
  const set = async (n) => {
    if (n < 1 || n > (limit || 10)) return;
    setBusy(true); setErr(null);
    try { await api.setCspMaxContracts(n); onDone(); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const btn = "h-7 w-7 rounded-full border border-slate-600 text-sm font-bold text-slate-200 disabled:opacity-40";
  return (
    <div className="mt-1 flex flex-wrap items-center gap-2 text-[12px] text-slate-300">
      <span>Max contracts</span>
      <button type="button" aria-label="Fewer" className={btn} disabled={busy || cap <= 1} onClick={() => set(cap - 1)}>−</button>
      <b className="w-4 text-center text-slate-100">{cap}</b>
      <button type="button" aria-label="More" className={btn} disabled={busy || cap >= (limit || 10)} onClick={() => set(cap + 1)}>+</button>
      <span className="text-slate-400">
        {sizing?.fits == null ? "cash unknown"
          : sizing.limited_by === "cap" ? `cash would secure ${sizing.fits} — capped at ${cap}`
          : `cash secures ${sizing.fits}`}
      </span>
      {err && <span className="text-rose-300">{err}</span>}
    </div>
  );
}

export default function CspPanel({ onOpenTicket, onChanged }) {
  const [cadence, setCadence] = React.useState("weekly");
  const [data, setData] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const [nonce, setNonce] = React.useState(0);
  const [entryWorking, setEntryWorking] = React.useState(0);
  React.useEffect(() => {
    let live = true;
    setErr(null);
    api.indexCsp(cadence).then((d) => { if (live) setData(d); }).catch((e) => { if (live) setErr(e.message); });
    return () => { live = false; };
  }, [cadence, nonce]);
  const refresh = () => { setNonce((n) => n + 1); onChanged?.(); };
  if (err) return <div className="text-sm text-rose-300">Puts: {err}</div>;
  if (!data) return <div className="text-sm text-slate-400">Checking the put market…</div>;
  const put = data.put;
  const cur = data.current_campaign;
  const op = cur?.open_put;
  const ex = data.ex_dividend || {};
  const stage = op ? "put" : (data.campaigns || []).some((c) => c.status === "assigned") ? "calls" : "cash";
  return (
    <div className="space-y-3">
      <Wheel stage={stage} fund={data.fund} />
      <AutoRoll />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm text-slate-200">
          {LIGHT_DOT[data.light] || "●"} Next block: <b><FundLink ticker={data.fund} /></b>{data.chosen ? " ⭐" : ""}
        </div>
        <div className="flex gap-1 text-xs">
          {["weekly", "monthly"].map((c) => (
            <button key={c} type="button" onClick={() => setCadence(c)}
                    className={`rounded-full px-2.5 py-1 ${cadence === c ? "bg-white/15 text-slate-100" : "text-slate-400"}`}>
              {c === "weekly" ? "Weekly" : "Monthly"}
            </button>
          ))}
        </div>
      </div>
      <div className={`rounded-xl border p-3 ${data.action === "sell_put" ? "border-emerald-500/50 bg-emerald-900/15"
        : data.action === "buy_shares" ? "border-sky-500/50 bg-sky-900/15" : "border-white/10 bg-slate-950/60"}`}>
        <div className="text-[13px] text-slate-200">{data.why}</div>
        {data.action === "buy_shares" && data.fund && (
          <button type="button" onClick={() => onOpenTicket?.(data.fund)}
                  className="mt-2 rounded-full bg-sky-500 px-3 py-1.5 text-xs font-bold text-slate-950">
            Buy {data.fund} shares
          </button>
        )}
        {op && (() => {
          const reported = (data.pending_assignments || []).find((a) => a.ticker === data.fund);
          return reported
            ? <ConfirmAssignment a={reported} onDone={refresh} />
            : <Outcome fund={data.fund} put={op} onDone={refresh} />;
        })()}
        {op && (
          <div className="mt-1 text-[11px] text-slate-500">
            Expired worthless? It records itself once Schwab confirms the put is gone after expiry.
          </div>
        )}
        {op && <EarlyWatch r={data.early_assignment} />}
        {(data.action === "sell_put" || data.action === "need_cash") && put && (
          <div className="mt-2">
            <div className="text-lg font-black text-slate-100">
              Sell {put.contracts || 1} {put.ticker} {fmt(put.strike, 2)} put{(put.contracts || 1) > 1 ? "s" : ""} · {put.expiration}
            </div>
            <div className="text-[12px] text-slate-400">
              {(put.contracts || 1) > 1 ? `One order, ${put.contracts} contracts = ${put.contracts * 100} shares if assigned · they roll together` : "1 contract = 100 shares if assigned"}
            </div>
            <MaxContracts sizing={put.sizing} limit={data.rules?.max_contracts_limit} onDone={refresh} />
            {data.buy_price && (
              <div className="my-2 rounded-lg border border-sky-500/40 bg-sky-950/30 p-2">
                <div className="text-[11px] text-slate-400">Recommended buy price for the shares</div>
                <div className="text-base font-black text-sky-200">
                  {usd2(data.buy_price.price)}
                  <span className="ml-1 text-xs font-normal text-slate-300">({data.buy_price.basis})</span>
                </div>
                <div className="text-[12px] text-slate-300">
                  This put buys at <b>{usd2(put.effective_cost)}</b> after premium
                  {" "}({put.effective_vs_spot_pct > 0 ? "+" : ""}{fmt(put.effective_vs_spot_pct, 1)}% vs today's {usd2(put.spot)})
                  {put.under_buy_price ? " ✓ at or under your price" : " — nothing gets under it today; this is the closest"}
                </div>
                <div className="text-[10px] text-slate-500">{data.buy_price.light} light: {data.buy_price.rule}</div>
              </div>
            )}
            <Row label="Premium" value={`${money(put.premium_total)}`}
                 sub={`${usd2(put.premium_per_share)}/share${(put.contracts || 1) > 1 ? ` × ${put.contracts * 100} shares` : ""}`} />
            <Row label="Strike vs price" value={`${usd2(put.strike)} vs ${usd2(put.spot)}`}
                 sub={put.below_spot_pct < 0 ? `${fmt(-put.below_spot_pct, 1)}% above (in the money)`
                   : put.below_spot_pct === 0 ? "at the money" : `${fmt(put.below_spot_pct, 1)}% below`} />
            <Row label="Delta" value={put.abs_delta == null ? "—" : Number(put.abs_delta).toFixed(2)}
                 sub={(() => {
                   const band = data.ladder?.[put.rung]?.band;
                   const label = band ? `${band[0].toFixed(2)}–${band[1].toFixed(2)}` : "";
                   return put.in_delta_band ? `in the ${put.rung || ""} band ${label}` : `closest to the ${put.rung || ""} band ${label}`;
                 })()} warn={!put.in_delta_band} />
            <Row label="Cash required" value={money(put.cash_required)}
                 sub={(put.contracts || 1) > 1 ? `${money(put.cash_per_contract)} each × ${put.contracts}` : "strike × 100"}
                 warn={put.cash_ok === false} />
            {put.itm && (
              <Row label="In the money" value={`${usd2(put.intrinsic_per_share)} + ${usd2(put.extrinsic_per_share)}`}
                   sub="intrinsic + time value" />
            )}
            <Row label="Return on the cash" value={`${fmt(put.yield_on_cash_pct, 2)}%`}
                 sub={`${fmt(put.weekly_yield_pct, 2)}%/wk · ${fmt(put.annualized_yield_pct, 0)}%/yr${put.itm ? " (time value only)" : ""}`} />
            {put.price?.target != null && (
              <div className="mt-2 rounded-lg border border-emerald-500/40 bg-emerald-950/30 p-2">
                <div className="text-[11px] text-slate-400">Recommended limit at Schwab</div>
                <div className="text-base font-black text-emerald-300">
                  Sell at {usd2(put.price.target)}
                  <span className="ml-1 text-xs font-normal text-slate-300">(the mid)</span>
                </div>
                <div className="text-[11px] text-slate-400">
                  Don't go below {usd2(put.price.floor)} · natural (bid) {usd2(put.price.natural)}
                  {put.price.model != null && ` · model fair value ${usd2(put.price.model)}`}
                </div>
                {put.price.model_warning && <div className="mt-1 text-[11px] text-amber-300">⚠️ {put.price.model_warning}</div>}
              </div>
            )}
            <Row label="If assigned, basis" value={`${usd2(put.basis_if_assigned)}/share`} sub="strike − premiums" />
            <Row label="Bid / ask" value={`${usd2(put.checks.bid)} / ${usd2(put.checks.ask)}`}
                 sub={put.checks.spread == null ? null : `spread ${usd2(put.checks.spread)}`} />
            <Row label="Open interest" value={put.checks.open_interest ?? "—"} warn={(put.checks.open_interest ?? 0) < 100} />
            {put.checks.warnings.map((w) => <div key={w} className="mt-1 text-[12px] text-amber-300">⚠️ {w}</div>)}
            {data.action === "sell_put" && <PlacePut key={`p-${put.strike}-${put.expiration}-${put.contracts}`} put={put} onDone={refresh} onWorking={setEntryWorking} />}
            {data.action === "sell_put" && !entryWorking && <LogPut key={`${put.strike}-${put.expiration}-${put.contracts}`} put={put} onDone={refresh} />}
          </div>
        )}
        {!(data.action === "sell_put" && put) && <PlacePut key="working" put={null} onDone={refresh} onWorking={setEntryWorking} />}
        {data.chain_error && (data.action === "sell_put" || data.action === "need_cash") && (
          <div className="mt-2 text-[12px] text-slate-400">Couldn't read the put chain ({data.chain_error}).</div>
        )}
        {data.fund && (
          <div className="mt-2 text-[11px] text-slate-400">
            Ex-dividend: {ex.ex_date ? `${ex.ex_date} · in ${ex.days} day${ex.days === 1 ? "" : "s"}${ex.source === "estimated" ? " (estimated from its history)" : ""}` : "unknown"}.{" "}
            {ex.note}
          </div>
        )}
      </div>
      <div>
        <div className="mb-1 text-sm font-bold text-slate-200">Put campaigns</div>
        <Campaigns camps={data.campaigns} />
        {data.fund && <CspShadow key={data.fund} fund={data.fund} />}
      </div>
      <div className="text-[10px] text-slate-500">
        Nothing is placed without your tap. "Place at Schwab" sells the suggested put after you confirm and
        logs it when it fills; or place it at Schwab yourself and log it.
      </div>
    </div>
  );
}
