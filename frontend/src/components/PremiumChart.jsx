import React from "react";
import { money } from "./ui.jsx";

// Premium per week (index_scoreboard.weekly): puts (net) and realized calls,
// stacked; the trailing 4-week average as a dashed line; 🧱 over weeks a block
// completed. One $ axis. Tap/hover a week for its numbers; a table view for all.
// Colors: the dataviz reference palette's dark slots 1–2, validated against the
// Farm surface (#0f172a): CVD ΔE 27.5, normal 33.3, both ≥ 3:1.
const PUT = "#338ced";
const CALL = "#e76624";
const W = 340, H = 150, PAD_L = 34, PAD_R = 6, PAD_T = 16, PAD_B = 18;

const short = (v) => {
  const a = Math.abs(v);
  return `${v < 0 ? "−" : ""}$${a >= 1000 ? `${(a / 1000).toFixed(a >= 10000 ? 0 : 1)}k` : Math.round(a)}`;
};

function niceMax(v) {
  if (v <= 0) return 100;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].map((m) => m * p).find((m) => m >= v);
}

export default function PremiumChart({ weeks }) {
  const [hover, setHover] = React.useState(null);
  const [table, setTable] = React.useState(false);
  if (!weeks?.length) return null;
  const pos = weeks.map((w) => Math.max(w.puts, 0) + Math.max(w.calls, 0));
  const neg = weeks.map((w) => Math.min(w.puts, 0) + Math.min(w.calls, 0));
  const top = niceMax(Math.max(...pos, ...weeks.map((w) => w.avg4)));
  const bot = Math.min(0, ...neg);
  const plotH = H - PAD_T - PAD_B;
  const y = (v) => PAD_T + ((top - v) / (top - bot)) * plotH;
  const slot = (W - PAD_L - PAD_R) / weeks.length;
  const bw = Math.max(4, Math.min(14, slot * 0.6));
  const x = (i) => PAD_L + slot * i + slot / 2;
  const total = weeks.reduce((a, w) => a + w.total, 0);
  const h = hover != null ? weeks[hover] : null;
  const ticks = [0, top / 2, top];

  const seg = (i, from, to, color, roundTop) => {
    if (Math.abs(to - from) < 1e-9) return null;
    const y1 = y(Math.max(from, to)), y2 = y(Math.min(from, to));
    const hgt = Math.max(1, y2 - y1 - (roundTop ? 0 : 2));          // 2px surface gap between segments
    const r = roundTop ? Math.min(4, hgt / 2, bw / 2) : 0;
    const x0 = x(i) - bw / 2;
    const d = r
      ? `M${x0},${y1 + hgt} V${y1 + r} Q${x0},${y1} ${x0 + r},${y1} H${x0 + bw - r} Q${x0 + bw},${y1} ${x0 + bw},${y1 + r} V${y1 + hgt} Z`
      : `M${x0},${y1 + hgt} V${y1} H${x0 + bw} V${y1 + hgt} Z`;
    return <path key={`${i}-${color}-${from}`} d={d} fill={color} />;
  };

  return (
    <div className="rounded-xl border border-white/10 bg-slate-900/60 p-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="text-[13px] font-semibold text-slate-100">Premium per week</div>
        <div className="flex items-center gap-3 text-[11px] text-slate-300">
          <span className="flex items-center gap-1"><span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: PUT }} />Puts</span>
          <span className="flex items-center gap-1"><span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: CALL }} />Calls</span>
          <span className="flex items-center gap-1"><span className="inline-block w-3 border-t-2 border-dashed border-slate-300" />4-wk avg</span>
        </div>
      </div>
      <div className="text-[11px] text-slate-400">
        {money(total)} over {weeks.length} weeks · last 4 weeks avg {money(weeks[weeks.length - 1].avg4)}/wk · 🧱 = a block completed
      </div>
      {!table ? (
        <div className="relative">
          <svg viewBox={`0 0 ${W} ${H}`} className="mt-1 w-full" role="img"
               aria-label={`Premium per week for ${weeks.length} weeks, ${money(total)} in all`}
               onMouseLeave={() => setHover(null)}>
            {ticks.map((t) => (
              <g key={t}>
                <line x1={PAD_L} x2={W - PAD_R} y1={y(t)} y2={y(t)} stroke="#334155" strokeWidth="1" strokeDasharray={t ? "2 3" : undefined} />
                <text x={PAD_L - 4} y={y(t) + 3} textAnchor="end" fontSize="8" fill="#94a3b8">{short(t)}</text>
              </g>
            ))}
            {bot < 0 && y(bot) - y(0) > 10 && <text x={PAD_L - 4} y={y(bot) + 3} textAnchor="end" fontSize="8" fill="#94a3b8">{short(bot)}</text>}
            {weeks.map((w, i) => {
              const p = Math.max(w.puts, 0), c = Math.max(w.calls, 0);
              return (
                <g key={w.week} opacity={hover == null || hover === i ? 1 : 0.45}>
                  {seg(i, 0, p, PUT, c === 0)}
                  {seg(i, p, p + c, CALL, true)}
                  {w.puts < 0 && seg(i, 0, w.puts, PUT, false)}
                  {w.calls < 0 && seg(i, Math.min(w.puts, 0), Math.min(w.puts, 0) + w.calls, CALL, false)}
                  {w.blocks > 0 && <text x={x(i)} y={y(p + c) - 3} textAnchor="middle" fontSize="9">🧱</text>}
                  {(i === 0 || i === weeks.length - 1 || i % 4 === 0) && (
                    <text x={x(i)} y={H - 5} textAnchor="middle" fontSize="8" fill={w.current ? "#e2e8f0" : "#94a3b8"}>
                      {w.current ? "now" : w.week.slice(5).replace("-", "/")}
                    </text>
                  )}
                  <rect x={PAD_L + slot * i} y={PAD_T} width={slot} height={plotH} fill="transparent"
                        onMouseEnter={() => setHover(i)} onClick={() => setHover(hover === i ? null : i)} />
                </g>
              );
            })}
            <polyline fill="none" stroke="#cbd5e1" strokeWidth="2" strokeDasharray="4 3" pointerEvents="none"
                      points={weeks.map((w, i) => `${x(i)},${y(w.avg4)}`).join(" ")} />
          </svg>
          {h && (
            <div className="pointer-events-none absolute top-1 rounded-lg border border-white/15 bg-slate-950/95 px-2 py-1 text-[11px] text-slate-200 shadow-lg"
                 style={{ left: `${Math.min(70, Math.max(0, (x(hover) / W) * 100 - 15))}%` }}>
              <div className="font-semibold text-slate-100">Week of {h.week}{h.current ? " (so far)" : ""}</div>
              <div>Puts {money(h.puts)} · Calls {money(h.calls)}</div>
              <div>Total <b>{money(h.total)}</b> · 4-wk avg {money(h.avg4)}</div>
              {h.blocks > 0 && <div>🧱 {h.blocks} block{h.blocks > 1 ? "s" : ""} completed</div>}
            </div>
          )}
        </div>
      ) : (
        <table className="mt-1 w-full text-[11px] text-slate-300">
          <thead className="text-slate-500">
            <tr><th className="text-left font-normal">Week</th><th className="text-right font-normal">Puts</th>
              <th className="text-right font-normal">Calls</th><th className="text-right font-normal">Total</th>
              <th className="text-right font-normal">4-wk avg</th><th className="text-right font-normal">🧱</th></tr>
          </thead>
          <tbody>
            {[...weeks].reverse().map((w) => (
              <tr key={w.week} className="border-t border-slate-800">
                <td>{w.week}{w.current ? " *" : ""}</td><td className="text-right">{money(w.puts)}</td>
                <td className="text-right">{money(w.calls)}</td><td className="text-right text-slate-100">{money(w.total)}</td>
                <td className="text-right">{money(w.avg4)}</td><td className="text-right">{w.blocks || ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <button type="button" onClick={() => setTable(!table)} className="mt-1 text-[11px] text-sky-300 underline">
        {table ? "Show the chart" : "Show as a table"}
      </button>
    </div>
  );
}
