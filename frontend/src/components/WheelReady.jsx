import React from "react";

// Wheel-ready badge (wheel_ready.py; display only, NO AUTHORITY): seven tests
// for starting the wheel with a cash-secured put on this fund — own it, liquid
// weekly options, one block fits your cash, trend (light + 200-day), premium,
// volatility, ex-dividend. The checklist opens as a full-width row of the
// card header (it sits in a flex-wrap row) so it never runs off a phone screen. It never sells a put or changes a suggestion.
const VERDICT = {
  ready: { icon: "✅", word: "Wheel-ready", tone: "border-emerald-500/50 bg-emerald-900/30 text-emerald-200" },
  almost: { icon: "🟡", word: "Almost", tone: "border-amber-500/50 bg-amber-900/30 text-amber-200" },
  wait: { icon: "⏸", word: "Wait", tone: "border-sky-500/50 bg-sky-900/30 text-sky-200" },
  not_ready: { icon: "⚪", word: "Not yet", tone: "border-slate-500/50 bg-slate-800/60 text-slate-300" },
  not_for_puts: { icon: "🚫", word: "Not for puts", tone: "border-rose-500/50 bg-rose-900/30 text-rose-200" },
};
const MISS = { own: "not in deck", liquid: "thin options", block: "block size", trend: "trend",
  premium: "premium", iv: "volatility", exdiv: "ex-dividend" };
const MARK = { pass: "✅", fail: "❌", warn: "⚠️", unknown: "⚪" };

export default function WheelReady({ wheel, className = "" }) {
  const [open, setOpen] = React.useState(false);
  if (!wheel) return null;
  const v = VERDICT[wheel.verdict] || VERDICT.not_ready;
  const extra = wheel.verdict === "wait" ? " (trend)"
    : wheel.verdict === "almost" && wheel.misses?.length ? ` (${MISS[wheel.misses[0]] || wheel.misses[0]})` : "";
  const tp = wheel.target_put;
  return (
    <>
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
              aria-label={`${v.word}: ${wheel.passed} of ${wheel.scored} wheel tests pass`}
              className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[10px] font-bold ${v.tone} ${className}`}>
        {v.icon} {v.word}{extra} · {wheel.passed}/{wheel.scored}
      </button>
      {open && (
        <span className="block basis-full rounded-md border border-white/15 bg-slate-950 p-2 text-left text-[11px] font-normal tracking-normal text-slate-300 shadow-xl">
          {(wheel.checks || []).map((c) => (
            <span key={c.key} className="mb-0.5 block">
              {MARK[c.status] || "⚪"} <span className="font-semibold text-slate-200">{c.label}</span>
              {c.detail && <span className="block pl-5 text-slate-400">{c.detail}</span>}
            </span>
          ))}
          {tp && (
            <span className="mt-1 block text-slate-400">
              Measured on the {tp.strike} put, {tp.expiration} (|Δ| {tp.abs_delta}).
            </span>
          )}
          <span className="mt-1 block text-[10px] text-violet-300">
            NO AUTHORITY — a checklist for choosing where to start; it never places or changes a put.
          </span>
        </span>
      )}
    </>
  );
}
