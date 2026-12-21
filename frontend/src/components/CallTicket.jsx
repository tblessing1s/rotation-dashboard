import React from "react";
import { api } from "../api.js";
import { submitOrder } from "../orderFlow.js";
import { useToast } from "./Toast.jsx";
import { money, fmt } from "./ui.jsx";

// One-tap call from the Farm: the index rules' suggested roll (or first call),
// resolved on the live chain (call_ticket.py). The operator confirms; the order
// goes through the ordinary order path, which re-prices at send time and books
// the fill on its own — nothing to log by hand.
const usd2 = (x) => (x == null ? "—" : `$${Number(x).toFixed(2)}`);
const newRef = () => (globalThis.crypto?.randomUUID?.() || `ref-${Date.now()}-${Math.random().toString(36).slice(2)}`);

function Leg({ verb, q, n }) {
  return (
    <div className="flex items-baseline justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950 p-2 text-[13px]">
      <span className="text-slate-300">{verb} {n > 1 ? `${n} × ` : ""}<b className="text-slate-100">{fmt(q.strike, 2)} call</b> · {q.expiration}</span>
      <span className="text-right text-slate-100">{usd2(q.mid)}<span className="ml-1 text-[11px] text-slate-500">bid {usd2(q.bid)} / ask {usd2(q.ask)}</span></span>
    </div>
  );
}

// The new call's premium split: intrinsic is protection already in the price
// (you hand it back if called), extrinsic is what you actually earn.
function Split({ s, n }) {
  if (!s) return null;
  const tot = (x) => money(x * 100 * (n || 1));
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2 text-[11px] text-slate-300">
      <div className="grid grid-cols-2 gap-x-3 gap-y-0.5">
        <span>🛡 Intrinsic <b className="text-slate-100">{usd2(s.intrinsic)}</b> <span className="text-slate-500">({tot(s.intrinsic)})</span></span>
        <span>⏳ Extrinsic <b className="text-emerald-300">{usd2(s.extrinsic)}</b> <span className="text-slate-500">({tot(s.extrinsic)})</span></span>
        <span>Cushion: falls to <b className="text-slate-100">{usd2(s.protects_to)}</b> ({fmt(s.protection_pct, 1)}%)</span>
        <span>Earned if it runs: {fmt(s.extrinsic_pct, 2)}% of the price</span>
      </div>
      {s.if_called != null && (
        <div className={`mt-0.5 ${s.if_called < 0 ? "text-rose-300" : "text-slate-400"}`}>
          If called away: {s.if_called < 0 ? "−" : "+"}{usd2(Math.abs(s.if_called))}/share vs your cost ({tot(s.if_called)})
        </div>
      )}
      <div className="mt-0.5 text-[10px] text-slate-500">
        Intrinsic is protection, not income: you give it back if the shares are called. Extrinsic is what the call pays you.
      </div>
    </div>
  );
}

export default function CallTicket({ req, onClose, onDone, onFullTicket }) {
  const toast = useToast();
  const [t, setT] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  React.useEffect(() => {
    api.callTicket(req).then(setT).catch((e) => setErr(e.message));
  }, [req]);
  React.useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const place = async () => {
    const n = t.contracts;
    const what = t.kind === "roll"
      ? `Roll ${n} ${t.ticker} call${n > 1 ? "s" : ""}: buy back the ${t.from.strike} (${t.from.expiration}) and sell the ${t.to.strike} (${t.to.expiration}) in one order, about ${usd2(Math.abs(t.net_per_share))}/share net ${t.direction}.`
      : `Sell ${n} ${t.ticker} ${t.to.strike} call${n > 1 ? "s" : ""} expiring ${t.to.expiration} at about ${usd2(t.to.mid)}.`;
    if (!window.confirm(`${t.live ? "Place a REAL order at Schwab?" : "Record this (paper — nothing is sent)?"}\n\n${what}\n\nThe limit is re-priced at the live mid when it's sent. When it fills, it's logged for you.`)) return;
    setBusy(true);
    try {
      await submitOrder(api, toast, { ...t.payload, client_order_ref: newRef() });
      onDone?.();
      onClose();
    } catch (e) {
      setErr(e.message);
    } finally { setBusy(false); }
  };
  const title = req.kind === "roll" ? `Roll ${req.ticker} call` : `Plant ${req.ticker} call`;
  return (
    <div className="fixed inset-0 z-[70] flex items-end justify-center bg-black/60 sm:items-center" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label={title} onClick={(e) => e.stopPropagation()}
           className="max-h-[85vh] w-full max-w-lg overflow-y-auto rounded-t-3xl border border-white/10 bg-slate-900 p-4 shadow-2xl sm:rounded-3xl">
        <div className="mx-auto mb-3 h-1.5 w-12 rounded-full bg-slate-700 sm:hidden" />
        <div className="mb-3 flex items-center justify-between">
          <div className="text-lg font-black text-slate-100">{req.kind === "roll" ? "🌻" : "🌱"} {title}</div>
          <button type="button" onClick={onClose} className="rounded-full bg-slate-800 px-3 py-1 text-sm text-slate-300">Close</button>
        </div>
        {!t && !err && <div className="text-sm text-slate-400">Pricing it on the live chain…</div>}
        {err && <div className="text-sm text-rose-300">{err}</div>}
        {t && !t.ok && (
          <div className="space-y-2 text-sm text-slate-300">
            <div>{t.why}</div>
            {(t.flags || []).map((f) => <div key={f} className="text-[12px] text-amber-300">⚠️ {f}</div>)}
          </div>
        )}
        {t?.ok && (
          <div className="space-y-2">
            <div className="text-[12px] text-slate-400">{(t.why || []).join(" · ")} · {t.ticker} at {usd2(t.spot)}</div>
            {t.kind === "roll" && <Leg verb="Buy back" q={t.from} n={t.contracts} />}
            <Leg verb="Sell" q={t.to} n={t.contracts} />
            <Split s={t.to?.split} n={t.contracts} />
            <div className={`rounded-lg border p-2 ${t.direction === "credit" ? "border-emerald-500/40 bg-emerald-950/30" : "border-amber-500/40 bg-amber-950/30"}`}>
              <div className="text-[11px] text-slate-400">{t.kind === "roll" ? "Net for the roll" : "Premium"}</div>
              <div className={`text-base font-black ${t.direction === "credit" ? "text-emerald-300" : "text-amber-300"}`}>
                {usd2(Math.abs(t.net_per_share))}/share {t.direction}
                <span className="ml-1 text-xs font-normal text-slate-300">= {money(Math.abs(t.net_total))}</span>
              </div>
              {t.direction === "debit" && <div className="text-[11px] text-amber-200">Paid from the roll-up reserve, as the rules budgeted.</div>}
            </div>
            {t.advice?.floor_binds && (
              <div className="text-[11px] text-amber-300">Strike raised to stay above your adjusted basis ${Number(t.advice.adjusted_basis).toFixed(2)}.</div>
            )}
            {(t.flags || []).map((f) => <div key={f} className="text-[12px] text-amber-300">⚠️ {f}</div>)}
            <button type="button" onClick={place} disabled={busy}
                    className="w-full rounded-full bg-emerald-500 px-4 py-2.5 text-sm font-bold text-slate-950 disabled:opacity-50">
              {busy ? "Placing…" : t.live ? "Place at Schwab" : "Record it (paper)"}
            </button>
            <div className="text-[11px] text-slate-500">
              You confirm first. Limit at the live mid when sent; if it doesn't fill quickly it's cancelled and
              nothing is logged. When it fills, it's logged for you.
            </div>
          </div>
        )}
        {onFullTicket && (
          <button type="button" onClick={onFullTicket} className="mt-3 text-xs text-sky-300 underline">
            Open the full ticket instead ›
          </button>
        )}
      </div>
    </div>
  );
}
