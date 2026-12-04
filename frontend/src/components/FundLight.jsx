import React from "react";

// A fund's own CFM light (Symbol Genius): four checks — above its 50-day,
// 50-day above 200-day, SAR under the price, 10-day momentum up. 4/4 green =
// GREEN, 3 = YELLOW, 2 or fewer = RED. Puts follow the worse of this and the
// market light, so a red fund gets the low (red-rung) put.
const DOT = { green: "🟢", yellow: "🟡", red: "🔴" };
const TONE = {
  green: "border-emerald-500/50 bg-emerald-900/30 text-emerald-200",
  yellow: "border-amber-500/50 bg-amber-900/30 text-amber-200",
  red: "border-rose-500/50 bg-rose-900/30 text-rose-200",
};
const WORD = { green: "rising", yellow: "mixed", red: "falling" };

export function lightSummary(l) {
  if (!l) return "";
  const parts = (l.lights || []).map((x) => `${x.signal === "green" ? "✓" : x.signal == null ? "?" : "✗"} ${x.label}`);
  return `${l.greens}/4 CFM lights green${l.insufficient ? " (not enough history — read as red)" : ""}: ${parts.join(" · ")}`;
}

export default function FundLight({ light, putLight, detail = false, className = "" }) {
  const [open, setOpen] = React.useState(false);
  if (!light) return null;
  const c = light.color;
  const stepped = putLight?.source === "fund";
  return (
    <span className={`relative inline-flex ${className}`}>
      <button type="button" onClick={() => setOpen((o) => !o)} title={lightSummary(light)}
              aria-expanded={open} aria-label={`Fund light ${c}, ${light.greens} of 4 green`}
              className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[10px] font-bold ${TONE[c] || TONE.yellow}`}>
        {DOT[c] || "●"} {c} · {light.greens}/4{detail ? ` · ${WORD[c] || ""}` : ""}
        {stepped && <span className="font-normal opacity-80"> · puts go low</span>}
      </button>
      {open && (
        <span className="absolute left-0 top-full z-30 mt-1 block w-60 rounded-md border border-white/15 bg-slate-950 p-2 text-left text-[11px] font-normal tracking-normal text-slate-300 shadow-xl">
          {(light.lights || []).map((x) => (
            <span key={x.key} className="block">
              {x.signal === "green" ? "🟢" : x.signal == null ? "⚪" : "🔴"} {x.label}
            </span>
          ))}
          <span className="mt-0.5 block text-[10px] text-slate-500">
            4/4 green = green, 3 = yellow, 2 or fewer = red. A put follows the worse of this and the market
            light{putLight?.market ? ` (market: ${putLight.market})` : ""}.
          </span>
        </span>
      )}
    </span>
  );
}
