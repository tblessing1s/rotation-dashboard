import React from "react";
import CspShadow from "./CspShadow.jsx";
import EntryLadder from "./EntryLadder.jsx";
import { api } from "../api.js";
import { money, fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";
import FundLight from "./FundLight.jsx";
import { localizeAll } from "../marketTime.js";

// 🌱 The put flywheel on the Farm: get paid while waiting to buy a block.
// Suggestions, plus ONE order the operator can place: "Place at Schwab" sells the
// suggested put after a confirm (csp_entry.py), and the app books it the moment
// Schwab reports the fill. Or place it at Schwab yourself and log it here; either
// way the same put events are booked, the ones a Schwab adoption would.
const usd2 = (x) => (x == null ? "—" : `${Number(x) < 0 ? "−" : ""}$${Math.abs(Number(x)).toFixed(2)}`);
const LIGHT_DOT = { green: "🟢", yellow: "🟡", red: "🔴" };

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
        {busy === "assigned" ? "…" : `I was assigned (${(put.contracts || 1) * 100} shares)`}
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
        {busy ? "…" : "Confirm & sell its first call"}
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
function PlacePut({ put, onDone, onWorking, skip }) {
  const [s, setS] = React.useState(null);
  const [qty, setQty] = React.useState(put?.contracts || 1);
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const [done, setDone] = React.useState(null);
  // One card per fund: a put card shows its fund's working order; the bare
  // card (no put to sell) shows the rest, minus funds another card shows.
  const mine = (o) => (put ? o.ticker === put.ticker : !(skip || []).includes(o.ticker));
  const working = (s?.orders || []).filter(mine);
  const doneRef = React.useRef(onDone);
  doneRef.current = onDone;
  const prev = React.useRef(0);
  const onWorkingRef = React.useRef(onWorking);
  onWorkingRef.current = onWorking;
  const load = React.useCallback(() => api.cspEntry().then((n) => {
    const filled = (n.events || []).find((e) => e.result === "filled" && (!put || !e.ticker || e.ticker === put.ticker));
    if (filled) setDone(`Filled: ${filled.contracts} × $${Number(filled.premium_per_share).toFixed(2)} — booked in your log.`);
    const count = (n.orders || []).filter((o) => (put ? o.ticker === put.ticker : !(skip || []).includes(o.ticker))).length;
    if (prev.current && !count) doneRef.current?.();
    prev.current = count;
    onWorkingRef.current?.(count);
    setS(n);
  }).catch((e) => setErr(e.message)), [put?.ticker, (skip || []).join()]);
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
      prev.current = (r.orders || []).filter((o) => o.ticker === put.ticker).length;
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
            {o.canceling ? " · cancelling…" : o.user_cancel ? " · cancel queued" : ""}
          </span>
          {!o.user_cancel && (
            <button type="button" onClick={() => cancel(o.entry_id)} disabled={busy}
                    className="rounded-full border border-slate-600 px-2 py-0.5 text-slate-200 disabled:opacity-50">Cancel</button>
          )}
          {o.cancel_error && <div className="w-full text-[11px] text-amber-300">⚠️ {o.cancel_error}</div>}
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
          {!s.ready && <div className="mt-1 text-[11px] text-amber-300">Can't place from here right now: {localizeAll(s.blockers).join(" · ")}.</div>}
          {s.ready && <div className="mt-1 text-[11px] text-slate-400">You confirm first. It's logged automatically when it fills.</div>}
        </>
      )}
      {done && <div className="mt-1 text-emerald-300">✅ {done}</div>}
      {err && <div className="mt-1 text-rose-300">{err}</div>}
    </div>
  );
}

// "Your puts": every open flywheel put and how far it is toward the auto-roll
// point — captured measured against the ASK, exactly as the auto-roll does.
const PROGRESS_TONE = {
  ready: "border-emerald-500/60 bg-emerald-900/20",
  rolling: "border-sky-500/60 bg-sky-900/20",
  behind: "border-rose-600/50 bg-rose-950/20",
  growing: "border-white/10 bg-slate-950/60",
  no_quote: "border-white/10 bg-slate-950/60",
};
const PROGRESS_BADGE = {
  ready: ["🌻 Ready to roll", "bg-emerald-500 text-slate-950"],
  rolling: ["🔁 Rolling", "bg-sky-500 text-slate-950"],
  behind: ["Under water", "bg-rose-500/80 text-white"],
};

// 50 / 200-day moving averages as a price ladder, highest first, with your cost
// if assigned slotted in — how far the fund could fall before reaching each.
export function MaLevels({ lv, compact = false }) {
  if (!lv) return null;
  const pct = (x) => (x == null ? "" : ` (${x > 0 ? "+" : "−"}${fmt(Math.abs(x), 1)}%)`);
  const rows = [
    { k: "today", label: "Today", v: lv.spot, tone: "text-slate-100 font-bold" },
    { k: "ma50", label: "50-day avg", v: lv.ma50, p: lv.ma50_pct, tone: "text-sky-200" },
    lv.ma200 != null && { k: "ma200", label: "200-day avg", v: lv.ma200, p: lv.ma200_pct, tone: "text-violet-200" },
    lv.cost != null && { k: "cost", label: "Your cost if assigned", v: lv.cost,
      p: lv.spot ? ((lv.cost - lv.spot) / lv.spot) * 100 : null, tone: "text-amber-200" },
  ].filter(Boolean).sort((a, b) => b.v - a.v);
  const trend = lv.trend === "up" ? "📈 50-day above 200-day (uptrend)"
    : lv.trend === "down" ? "📉 50-day below 200-day (downtrend)" : null;
  return (
    <div className={`rounded-md border border-white/10 bg-slate-950/40 ${compact ? "mt-1 p-1.5" : "my-2 p-2"}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 text-[11px] text-slate-400">
        <span className="font-bold text-slate-300">Price levels</span>
        {trend && <span>{trend}</span>}
      </div>
      <div className="mt-0.5 grid grid-cols-1 text-[11px] sm:grid-cols-2">
        {rows.map((r) => (
          <div key={r.k} className="flex justify-between gap-2 pr-3">
            <span className="text-slate-400">{r.label}</span>
            <span className={r.tone}>{usd2(r.v)}<span className="text-slate-500">{r.k === "today" ? "" : pct(r.p)}</span></span>
          </div>
        ))}
      </div>
      <div className="mt-1 text-[11px] text-slate-300">{lv.read}</div>
      <div className="text-[10px] text-slate-500">{lv.note}</div>
    </div>
  );
}

// Under water: roll it, or let it be assigned? Advice only — nothing trades.
const DECISION_ICON = { assign: "📦", roll_same: "🔁", roll_down: "⬇️", roll_out: "↘️" };
// "Roll at Schwab": the operator's confirmed tap sends the roll as ONE credit
// order (csp_roll.py) — the whole position, same strike or lower, never under a
// $0.05 credit, one roll per put — and its fill is logged automatically.
function rollConfirm(p, c) {
  return window.confirm(
    `Place a REAL order at Schwab?\n\nRoll ${p.contracts} ${p.ticker} put${p.contracts > 1 ? "s" : ""} in ONE order:\n`
    + `• Buy to close ${p.contracts} × ${p.strike} put (${p.expiration})\n`
    + `• Sell to open ${p.contracts} × ${c.strike} put (${c.expiration})\n\n`
    + `Net CREDIT limit ${usd2(c.credit)}/share (mid to mid). If it doesn't fill, the app lowers it one tick every `
    + `2 minutes (3 times at most), never below ${usd2(c.floor ?? 0.05)}, then cancels. Never a debit.\n\n`
    + `If assigned then, the shares cost ${usd2(c.cost_per_share)}. This uses the put's one roll — after it, the plan is assignment.\n`
    + `When it fills, it's logged for you.`);
}

const CUSHION_STYLE = {
  above: ["✅", "border-emerald-500/50 text-emerald-200"],
  between: ["🛬", "border-sky-500/50 text-sky-200"],
  under: ["⚠️", "border-rose-500/60 text-rose-200"],
};

// Zone + the gap between the fund's price and what the shares would cost if
// assigned (whole campaign), net of a dividend that drops the price before expiry.
function Cushion({ c }) {
  if (!c) return null;
  const [icon, cls] = CUSHION_STYLE[c.zone] || CUSHION_STYLE.between;
  const gap = c.after_dividend ?? c.per_share;
  const word = gap >= 0 ? "Cushion" : "Short by";
  return (
    <div className={`mt-1 rounded-md border-l-2 bg-slate-900/50 px-2 py-1 text-[11px] ${cls}`}>
      <div className="font-bold">{icon} {c.label}</div>
      <div className="text-slate-300">
        {word} <b className="text-slate-100">{usd2(Math.abs(gap))}/share</b> ({fmt(Math.abs(c.pct), 1)}%) · {money(Math.abs(c.total))}
        {" "}— price {usd2(c.spot)} vs your cost if assigned {usd2(c.cost)} (strike {fmt(c.strike, 2)})
      </div>
      {c.dividend && (
        <div className="text-slate-400">
          Counts the {usd2(c.dividend.amount)} dividend{c.dividend.estimated ? " (estimated)" : ""}: the price should drop by about that on
          the ex-date {c.dividend.ex_date}, before this put expires — {usd2(c.per_share)}/share today.
        </div>
      )}
      {c.thin && <div className="text-amber-300">Thin: a small dip puts the shares above what they're worth. Watch it into expiry.</div>}
    </div>
  );
}

function Decision({ d, p, roll, onRoll, onCancel, busy }) {
  if (!d) return null;
  const working = p?.roll_working;
  return (
    <div className="mt-1.5 rounded-lg border border-sky-500/40 bg-sky-950/30 p-2">
      <div className="text-[12px] font-bold text-sky-200">
        Under water — roll it or let it be assigned?
      </div>
      {d.loss && (
        <div className={`mt-1 text-[11px] ${d.loss.deep ? "font-bold text-rose-300" : "text-slate-400"}`}>
          Taking the shares now: {usd2(d.loss.per_share)}/share over today's price · {money(d.loss.total)} down on paper ({fmt(d.loss.pct, 1)}%)
        </div>
      )}
      <div className="mt-1 grid gap-1 sm:grid-cols-2 lg:grid-cols-4">
        {d.choices.map((c) => (
          <div key={c.kind}
               className={`rounded-md border px-2 py-1 text-[11px] ${c.best ? "border-emerald-400/70 bg-emerald-900/25 text-slate-100" : "border-white/10 text-slate-400"}`}>
            <div className="font-bold">{DECISION_ICON[c.kind]} {c.label}{c.best ? " ✓" : ""}</div>
            <div>Shares cost <b className="text-slate-100">{usd2(c.cost_per_share)}</b>
              {c.vs_market != null ? ` (${c.vs_market >= 0 ? "+" : "−"}${usd2(Math.abs(c.vs_market))} vs today's price)` : ""}</div>
            {c.credit != null && <div>Credit {usd2(c.credit)}{c.expiration ? ` · ${c.expiration}` : ""}</div>}
            {c.frees_cash > 0 && <div>Frees {money(c.frees_cash)} of cash</div>}
            {c.kind !== "assign" && onRoll && !working && (
              <button type="button" onClick={() => onRoll(p, c)} disabled={busy || !roll?.ready}
                      className={`mt-1 w-full rounded-full px-2 py-1 text-[11px] font-bold disabled:opacity-50 ${c.best ? "bg-emerald-500 text-slate-950" : "border border-sky-400/60 text-sky-200"}`}>
                {busy ? "Placing…" : `Roll at Schwab · ${usd2(c.credit)} credit`}
              </button>
            )}
          </div>
        ))}
      </div>
      {working && (
        <div className="mt-1 flex flex-wrap items-center justify-between gap-2 rounded-md border border-sky-500/50 bg-sky-950/40 px-2 py-1 text-[11px] text-sky-200">
          <span>
            ⏳ Rolling at Schwab: {working.ordered}× {fmt(working.old.strike, 2)}P → {fmt(working.new.strike, 2)}P {working.new.expiration} for
            a {usd2(working.limit)} credit (step {working.steps + 1} of {(roll?.max_steps || 3) + 1})
            {working.filled ? ` · ${working.filled} filled and logged` : ""}
            {working.canceling ? " · repricing…" : working.user_cancel ? " · cancel queued" : ""}
          </span>
          {!working.user_cancel && onCancel && (
            <button type="button" onClick={() => onCancel(working.roll_id)} disabled={busy}
                    className="rounded-full border border-slate-600 px-2 py-0.5 text-slate-200 disabled:opacity-50">Cancel</button>
          )}
          {working.cancel_error && <div className="w-full text-amber-300">⚠️ {working.cancel_error}</div>}
        </div>
      )}
      {roll && !roll.ready && !working && (
        <div className="mt-1 text-[11px] text-amber-300">Can't roll from here right now: {localizeAll(roll.blockers).join(" · ")}.</div>
      )}
      <div className="mt-1 text-[11px] text-slate-300">{d.why}</div>
      {d.earlier_note && <div className="mt-0.5 text-[11px] text-slate-400">{d.earlier_note}</div>}
      {d.roll_used && (
        <div className="mt-0.5 text-[11px] text-amber-300">
          This put already used its one roll, so there's no roll to place. Let it be assigned, then sell calls at or above your cost.
        </div>
      )}
      {d.dividend_note && <div className="mt-0.5 text-[11px] text-amber-300">{d.dividend_note}</div>}
      {d.loss?.note && <div className="mt-1 rounded-md bg-rose-950/40 p-1.5 text-[11px] text-rose-200">{d.loss.note}</div>}
      <div className="mt-0.5 text-[10px] text-slate-500">{d.note}</div>
    </div>
  );
}

export function PutProgress() {
  const [d, setD] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const [roll, setRoll] = React.useState(null);
  const [rollBusy, setRollBusy] = React.useState(false);
  const [rollMsg, setRollMsg] = React.useState(null);
  const load = React.useCallback(() => api.cspProgress().then((x) => { setD(x); setErr(null); })
    .catch((e) => setErr(e.message)), []);
  React.useEffect(() => {
    load();
    const id = setInterval(load, 60000);
    return () => clearInterval(id);
  }, [load]);
  const underWater = (d?.puts || []).some((p) => p.decision);
  const prevRolls = React.useRef(0);
  const loadRoll = React.useCallback(() => api.cspRoll().then((r) => {
    const filled = (r.events || []).find((e) => e.result === "filled");
    if (filled) setRollMsg(`✅ ${filled.ticker} put rolled — ${filled.contracts} contract${filled.contracts > 1 ? "s" : ""}, logged in your book.`);
    const n = (r.orders || []).length;
    if (prevRolls.current !== n) load();
    prevRolls.current = n;
    setRoll(r);
  }).catch(() => {}), [load]);
  React.useEffect(() => { if (underWater) loadRoll(); }, [underWater, loadRoll]);
  React.useEffect(() => {
    if (!(roll?.orders || []).length) return undefined;
    const id = setInterval(loadRoll, 15000);
    return () => clearInterval(id);
  }, [(roll?.orders || []).length, loadRoll]);
  const onRoll = async (p, c) => {
    if (!rollConfirm(p, c)) return;
    setRollBusy(true); setRollMsg(null);
    try {
      const r = await api.placeCspRoll({ ticker: p.ticker, strike: p.strike, expiration: p.expiration,
                                         new_strike: c.strike, new_expiration: c.expiration, contracts: p.contracts });
      prevRolls.current = (r.orders || []).length;
      setRoll(r);
      await load();
    } catch (e) {
      setRollMsg(`⚠️ ${e.message}`);
      if (/on offer|back above|dropped/.test(e.message)) load();
    } finally { setRollBusy(false); }
  };
  const onCancel = async (id) => {
    setRollBusy(true);
    try { setRoll(await api.cancelCspRoll(id)); await loadRoll(); } catch (e) { setRollMsg(`⚠️ ${e.message}`); }
    finally { setRollBusy(false); }
  };
  if (err && !d) return <div className="text-xs text-rose-300">Your puts: {err}</div>;
  if (!d || !d.puts.length) return null;
  const cap = d.capture_pct;
  return (
    <div className="rounded-xl border border-white/10 bg-slate-950/40 p-2">
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <div className="text-[13px] font-bold text-slate-200">Your puts · progress to {fmt(cap, 0)}%</div>
        <div className="text-[11px] text-slate-400">{money(d.total_captured)} of {money(d.total_premium)} captured</div>
      </div>
      <div className="space-y-2">
        {d.puts.map((p) => {
          const pct = p.captured_pct;
          const width = Math.max(0, Math.min(100, pct || 0));
          const badge = PROGRESS_BADGE[p.status];
          return (
            <div key={`${p.ticker}-${p.strike}-${p.expiration}`} className={`rounded-lg border p-2 ${PROGRESS_TONE[p.status] || PROGRESS_TONE.growing}`}>
              <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                <div className="text-sm text-slate-100">
                  <b><FundLink ticker={p.ticker} /></b> {fmt(p.strike, 2)}P{" "}
                  <FundLight light={p.fund_light} />
                  <span className="text-xs text-slate-400"> · {p.expiration}{p.dte != null ? ` (${p.dte}d)` : ""} · {p.contracts}×</span>
                </div>
                <div className="flex items-center gap-1.5">
                  {badge && <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${badge[1]}`}>{badge[0]}</span>}
                  <span className="text-sm font-black text-slate-100">{pct == null ? "—" : `${fmt(pct, 0)}%`}</span>
                </div>
              </div>
              <div className="relative mt-1.5 h-2.5 w-full overflow-hidden rounded-full bg-slate-800"
                   role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? 0}
                   aria-label={`${p.ticker} put ${pct == null ? "no quote" : `${fmt(pct, 0)}% captured`}`}>
                <div className={`h-full rounded-full ${p.status === "ready" || p.status === "rolling" ? "bg-emerald-400" : "bg-lime-400/80"}`}
                     style={{ width: `${width}%`, transition: "width 600ms ease-out" }} />
                <div className="absolute inset-y-0 w-0.5 bg-amber-300" style={{ left: `${cap}%` }} title={`Rolls at ${fmt(cap, 0)}%`} />
              </div>
              <div className="mt-1 grid grid-cols-2 gap-x-3 text-[11px] text-slate-400 sm:grid-cols-4">
                <span>Sold {p.lots?.length > 1 ? "avg " : ""}{usd2(p.premium_per_share)} · {money(p.premium_total)}</span>
                <span>Buy back now {usd2(p.ask)}{p.mid != null ? ` (mid ${usd2(p.mid)})` : ""}</span>
                <span>Captured {p.captured_dollars != null ? money(p.captured_dollars) : "—"}{p.to_go_dollars ? ` · ${money(p.to_go_dollars)} to go` : ""}</span>
                <span>{p.spot != null ? `${p.ticker} ${usd2(p.spot)} · ${p.itm ? "in the money" : `${fmt(p.distance_pct, 1)}% above`}` : ""}</span>
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500">{p.why}</div>
              {p.expired && (
                <div className="mt-1 rounded-md border border-amber-400/50 bg-amber-900/15 p-2 text-[11px] text-amber-100">
                  <div className="font-bold">📅 Expired {p.expiration} — what happened at Schwab?</div>
                  {p.assignment
                    ? <ConfirmAssignment a={p.assignment} onDone={load} />
                    : <Outcome fund={p.ticker} put={p} onDone={load} />}
                </div>
              )}
              {!p.expired && <Cushion c={p.cushion} />}
              {p.lots?.length > 1 && (
                <div className="mt-1 text-[11px] text-slate-400">
                  <b className="text-slate-300">{p.lots.length} fills combined</b> · average {usd2(p.premium_per_share)}/share:{" "}
                  {p.lots.map((l, i) => (
                    <span key={i}>{i ? " · " : ""}{l.contracts}× {usd2(l.premium_per_share)}{l.opened ? ` (${String(l.opened).slice(5, 10)})` : ""}</span>
                  ))}
                </div>
              )}
              <MaLevels lv={p.levels} compact />
              <Decision d={p.decision} p={p} roll={roll} onRoll={onRoll} onCancel={onCancel} busy={rollBusy} />
            </div>
          );
        })}
      </div>
      {rollMsg && <div className={`mt-1 text-[11px] ${rollMsg.startsWith("✅") ? "text-emerald-300" : "text-rose-300"}`}>{rollMsg}</div>}
      <div className="mt-1 text-[11px] text-slate-500">
        Captured = what you sold it for minus what buying it back costs now (the ask), the same figure auto-roll uses.
        {d.auto_roll?.active ? " Auto-roll is on: it rolls on its own at the line." :
          d.auto_roll?.granted ? ` Auto-roll is on but waiting: ${localizeAll(d.auto_roll.blockers).join(" · ")}.` :
            " Auto-roll is off — at the line, roll it yourself or switch auto-roll on."}
        {" "}Updates every minute.
      </div>
    </div>
  );
}

export function AutoRoll() {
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
        <div className="mt-1 text-[11px] text-amber-300">Not running yet: {localizeAll(s.blockers).join(" · ")}.</div>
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

// A one-tap put order booked more times than it filled (two checks raced to book
// the same fill). One tap voids the extra entry — restorable from History.
function Duplicates({ items, onDone }) {
  const [busy, setBusy] = React.useState(null);
  const [err, setErr] = React.useState(null);
  if (!items?.length) return null;
  const fix = async (oid) => {
    setBusy(oid); setErr(null);
    try { await api.removeCspDuplicate(oid); onDone(); } catch (e) { setErr(e.message); } finally { setBusy(null); }
  };
  return (
    <div className="rounded-xl border border-amber-500/50 bg-amber-900/15 p-3 text-[13px] text-amber-100">
      {items.map((d) => (
        <div key={d.order_id} className="mb-1">
          ⚠️ Your {d.ticker} {fmt(d.strike, 2)} put ({d.expiration}) was logged twice: {d.booked} contract{d.booked > 1 ? "s" : ""} booked,
          but Schwab order {d.order_id} was for {d.ordered}.
          <button type="button" disabled={busy === d.order_id} onClick={() => fix(d.order_id)}
                  className="ml-2 rounded-full bg-amber-400 px-3 py-1 text-xs font-bold text-slate-950 disabled:opacity-50">
            {busy === d.order_id ? "Removing…" : "Remove the extra entry"}
          </button>
        </div>
      ))}
      {err && <div className="text-rose-300">{err}</div>}
    </div>
  );
}

// How many contracts this put is sized to: as many as free cash secures, no cap.
function Sizing({ sizing }) {
  return (
    <div className="mt-1 text-[12px] text-slate-400">
      {sizing?.fits == null ? "cash unknown" : `free cash secures ${sizing.fits}`}
      {sizing?.held ? ` · ${sizing.held} already working` : ""}
      {sizing?.cap_pct != null && (
        <span>
          {" "}· cap {fmt(sizing.cap_pct, 0)}% of free cash{sizing.budget != null ? ` (${money(sizing.budget)} left for puts)` : ""}
          {sizing.limited_by === "cap" ? " — the cap sets the size" : ""}
          {sizing.single_contract_exception ? " — one contract is always allowed" : ""}
        </span>
      )}
    </div>
  );
}

// Put entry v2 (Rules Spec): the checks behind the put — minimum premium, IV and
// the light's delta band. Advisory lines; the minimum premium doesn't block yet.
function V2Checks({ put }) {
  if (put?.rules !== "v2") return null;
  const mp = put.min_premium;
  const iv = put.iv || {};
  const band = put.delta_band;
  const d = put.abs_delta;
  const inBand = d != null && band && d >= band[0] - 1e-9 && d <= band[1] + 1e-9;
  return (
    <div className="mt-1 grid gap-0.5 rounded-md border border-white/10 bg-slate-950/40 p-1.5 text-[11px] text-slate-400">
      <div className="font-bold text-slate-300">Put entry v2 checks</div>
      {mp && (
        <div className={mp.passes ? "" : "text-amber-300"}>
          {mp.passes ? "✓" : "⚠️"} Time value {fmt(mp.pct_per_week, 2)}% of the strike per week
          {" "}(minimum {fmt(mp.min_pct, 2)}%){!mp.passes && !mp.enforced ? " — shown only, not blocking yet" : ""}
        </div>
      )}
      {band && (
        <div className={inBand ? "" : "text-amber-300"}>
          {inBand ? "✓" : "ⓘ"} Delta {d == null ? "—" : Number(d).toFixed(2)} vs the {put.entry_light} target {band[0].toFixed(2)}–{band[1].toFixed(2)}
          {!inBand ? " — the buy price picked this strike" : ""}
        </div>
      )}
      <div>
        IV {iv.iv_now != null ? `${fmt(iv.iv_now, 1)}%` : "—"}
        {iv.iv_rank != null ? ` · rank ${fmt(iv.iv_rank, 0)}` : ""}
        {" "}· high-IV step-down {iv.step_down?.enabled ? (iv.step_down.stepped ? "moved this put one row down" : "on")
          : `off until ${iv.min_obs || 200} days of IV history (${iv.days || 0} so far)`}
      </div>
      {put.reentry && <div>Re-entry: a put on this fund just ended, so it can be sold today.</div>}
    </div>
  );
}

// Cash left after the next block's put, spread across the deck: one put per fund,
// in allocation order, each sized to what is still free (csp_flywheel.more_puts).
function MorePuts({ puts, light, onDone }) {
  const total = puts.reduce((a, p) => a + (p.cash_required || 0), 0);
  return (
    <div className="rounded-xl border border-emerald-500/30 bg-emerald-950/10 p-3">
      <div className="text-sm font-bold text-slate-200">{LIGHT_DOT[light] || "●"} Cash left over: more funds</div>
      <div className="text-[12px] text-slate-400">
        After the next block's put, your cash secures {puts.length === 1 ? "a put" : `${puts.length} more puts`} on
        {" "}other deck funds ({money(total)}). Each is its own order; tap the ones you want.
      </div>
      {puts.map((p) => (
        <div key={p.ticker} className="mt-2 rounded-lg border border-white/10 bg-slate-950/60 p-2">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div className="text-[15px] font-black text-slate-100">
              Sell {p.contracts} <FundLink ticker={p.ticker} /> {fmt(p.strike, 2)} put{p.contracts > 1 ? "s" : ""} · {p.expiration}
              {" "}<FundLight light={p.fund_light} putLight={p.put_light} />
            </div>
            <div className="text-sm font-bold text-emerald-300">{money(p.premium_total)}</div>
          </div>
          <div className="text-[11px] text-slate-400">
            {usd2(p.premium_per_share)}/share · cash {money(p.cash_required)} · Δ {p.abs_delta == null ? "—" : Number(p.abs_delta).toFixed(2)}
            {" "}· buys at {usd2(p.effective_cost)} ({p.effective_vs_spot_pct > 0 ? "+" : ""}{fmt(p.effective_vs_spot_pct, 1)}% vs {usd2(p.spot)})
            {" "}· {fmt(p.weekly_yield_pct, 2)}%/wk
          </div>
          {p.red_tranche && (
            <div className="mt-1 rounded-md bg-rose-950/40 p-1.5 text-[11px] text-rose-200">
              🔴 Red tranche, step {p.red_tranche.step} of {p.red_tranche.max_steps}: {p.red_tranche.new_fund ? "starting a new fund with one contract." : "one contract on a fund you already hold."}
              {p.red_tranche.cost_now != null && ` Your adjusted cost ${usd2(p.red_tranche.cost_now)} → ${usd2(p.red_tranche.cost_after)} if this fills and is assigned.`}
            </div>
          )}
          {(p.checks?.warnings || []).map((w) => <div key={w} className="mt-1 text-[11px] text-amber-300">⚠️ {w}</div>)}
          {p.price?.model_warning && <div className="mt-1 text-[11px] text-amber-300">⚠️ {p.price.model_warning}</div>}
          <PlacePut key={`m-${p.ticker}-${p.strike}-${p.expiration}-${p.contracts}`} put={p} onDone={onDone} />
        </div>
      ))}
    </div>
  );
}

export default function CspPanel({ onOpenTicket, onChanged, onFirstCall }) {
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
  const put = data.put || data.preview;   // v2: on a non-entry day the put is a preview only
  const cur = data.current_campaign;
  const op = cur?.open_put;
  const ex = data.ex_dividend || {};
  const more = data.more || [];
  return (
    <div className="space-y-3">
      <PutProgress key={nonce} />
      <AutoRoll />
      <Duplicates items={data.duplicates} onDone={refresh} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm text-slate-200">
          {data.fund ? (
            <>
              {LIGHT_DOT[data.light] || "●"} {data.red_skipped?.length ? "New money feeds" : "Next block"}: <b><FundLink ticker={data.fund} /></b>
              {data.chosen && !data.red_skipped?.length ? " ⭐" : ""}
              {" "}<FundLight light={data.put?.fund_light || data.fund_light} putLight={data.put?.put_light} detail />
            </>
          ) : data.action === "red_wait" ? <span>🔴 Every fund is red — new puts wait</span> : null}
          {data.red_skipped?.length > 0 && (
            <div className="mt-1 flex flex-wrap gap-1 text-[11px]">
              {data.red_skipped.map((r) => (
                <span key={r.ticker} className="rounded-full border border-rose-500/50 bg-rose-950/40 px-2 py-0.5 text-rose-200">
                  🔴 <FundLink ticker={r.ticker} /> red — waiting for yellow
                </span>
              ))}
            </div>
          )}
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
            ? <ConfirmAssignment a={reported} onDone={() => { refresh(); onFirstCall?.(reported.ticker || data.fund); }} />
            : <Outcome fund={data.fund} put={op} onDone={refresh} />;
        })()}
        {op && (
          <div className="mt-1 text-[11px] text-slate-500">
            Expired worthless? It records itself once Schwab confirms the put is gone after expiry.
          </div>
        )}
        {op && <EarlyWatch r={data.early_assignment} />}
        {["sell_put", "need_cash", "wait_day", "at_cap"].includes(data.action) && put && (
          <div className={`mt-2 ${data.action === "wait_day" ? "opacity-80" : ""}`}>
            <div className="text-lg font-black text-slate-100">
              {data.action === "wait_day" ? `${data.entry_window?.next_day ? new Date(`${data.entry_window.next_day}T12:00:00`).toLocaleDateString(undefined, { weekday: "long" }) : "Entry day"}: ` : ""}
              {data.adding ? "Add" : "Sell"} {put.contracts || 1} {data.adding ? "more " : ""}{put.ticker} {fmt(put.strike, 2)} put{(put.contracts || 1) > 1 ? "s" : ""} · {put.expiration}
            </div>
            <div className="text-[12px] text-slate-400">
              {(put.contracts || 1) > 1 ? `One order, ${put.contracts} contracts = ${put.contracts * 100} shares if assigned · they roll together` : "1 contract = 100 shares if assigned"}
              {data.adding && ` · a separate put next to your open ${fmt(op?.strike, 2)}; each rolls on its own`}
            </div>
            <Sizing sizing={put.sizing} />
            <V2Checks put={put} />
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
                  {put.rules === "v2" && put.entry_light === "green" ? " — green: the strike nearest the price (the buy price isn't used)"
                    : put.under_buy_price ? " ✓ at or under your price" : " — nothing gets under it today; this is the closest"}
                </div>
                <div className="text-[10px] text-slate-500">{data.buy_price.light} light: {data.buy_price.rule}</div>
              </div>
            )}
            <MaLevels lv={put.levels} />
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
                  {put.price.model_dividend && ` (counts the ${usd2(put.price.model_dividend.amount)} dividend, ex ${put.price.model_dividend.ex_date.slice(5)})`}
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
        {!(data.action === "sell_put" && put) && <PlacePut key="working" put={null} skip={more.map((m) => m.ticker)} onDone={refresh} onWorking={setEntryWorking} />}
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
      {more.length > 0 && <MorePuts puts={more} light={data.light} onDone={refresh} />}
      {(data.red_tranche?.waits || []).length > 0 && (
        <div className="rounded-lg border border-rose-500/20 bg-rose-950/10 p-2 text-[11px] text-slate-300">
          {data.red_tranche.waits.map((w) => (
            <div key={w.ticker}>🔴 Red tranche — <FundLink ticker={w.ticker} />: {w.why}</div>
          ))}
        </div>
      )}
      <div>
        <div className="mb-1 text-sm font-bold text-slate-200">Put campaigns</div>
        <Campaigns camps={data.campaigns} />
        {data.fund && <EntryLadder key={`ladder-${data.fund}`} fund={data.fund} />}
        {data.fund && <CspShadow key={data.fund} fund={data.fund} />}
      </div>
      <div className="text-[10px] text-slate-500">
        Nothing is placed without your tap. "Place at Schwab" sells the suggested put after you confirm and
        logs it when it fills; or place it at Schwab yourself and log it.
      </div>
    </div>
  );
}
