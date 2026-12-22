import React from "react";
import { api } from "../api.js";
import { useApi } from "./ui.jsx";
import { candleAt, priceRange, priceTicks, withLivePrice } from "../tradeChart.js";

// Candles for the Day Trader game (backend/practice_charts.py), with the player's own
// entry, stop, target and trades drawn on. Up candles are HOLLOW and down candles
// solid, so direction never depends on telling green from red. Line colors are the
// dataviz palette's dark steps, validated all-pairs on the panel surface (#0f172a).
const UP = "#10b981", DOWN = "#f43f5e", INK = "#94a3b8", GRID = "#1e293b", SURFACE = "#0f172a";
const LINES = [
  { id: "vwap", label: "VWAP", color: "#3987e5", tip: "The day's average price, weighted by volume" },
  { id: "ema9", label: "EMA 9", color: "#c98500", dash: "6 3", tip: "Average of about the last 9 candles" },
  { id: "ema20", label: "EMA 20", color: "#d55181", dash: "2 3", tip: "Average of about the last 20 candles" },
];
const FRAMES = [["1", "1 min"], ["5", "5 min"], ["15", "15 min"], ["day", "Day"]];
const FRAME_KEY = "cfm-daytrader-frame";
const ZOOMS = [25, 40, 60, 90, 140];
const H = 300, VOL_H = 40, PAD_T = 8, PAD_B = 18, AXIS_W = 58;

const px = (n) => n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const dayOf = (t) => new Date(t).toLocaleDateString([], { month: "short", day: "numeric" });
const readFrame = () => { try { return localStorage.getItem(FRAME_KEY) || "5"; } catch { return "5"; } };

function useWidth() {
  const [width, setWidth] = React.useState(0);
  const observer = React.useRef(null);
  const ref = React.useCallback((node) => {
    observer.current?.disconnect();
    if (!node) return;
    setWidth(node.clientWidth);
    observer.current = new ResizeObserver(() => setWidth(node.clientWidth));
    observer.current.observe(node);
  }, []);
  return [ref, width];
}

const Chip = ({ on, children, ...p }) => (
  <button type="button" aria-pressed={on} {...p}
          className={`rounded-lg px-2.5 py-1.5 text-xs font-semibold ${on ? "bg-slate-700 text-slate-100" : "bg-slate-950 text-slate-400"}`}>{children}</button>
);

function Plot({ rows, daily, shown, levels, fills, live, label }) {
  const [ref, width] = useWidth();
  const [at, setAt] = React.useState(null);           // the inspected candle's time
  const plotW = Math.max(0, width - AXIS_W);
  const slot = plotW / rows.length;
  const body = Math.max(1, Math.min(12, Math.floor(slot * 0.7)));
  const hasVolume = rows.some((r) => r.v);
  const bottom = H - PAD_B - (hasVolume ? VOL_H : 4);
  const [lo, hi] = priceRange(rows, levels.map((l) => l.price));
  const y = (v) => PAD_T + ((hi - v) / (hi - lo)) * (bottom - PAD_T);
  const x = (i) => slot * (i + 0.5);
  const maxV = Math.max(1, ...rows.map((r) => r.v || 0));
  const hover = at == null ? -1 : rows.findIndex((r) => r.t === at);
  const seen = hover >= 0 ? rows[hover] : rows[rows.length - 1];
  const stamp = (r) => (daily ? dayOf(r.t) : `${dayOf(r.t)}, ${clock(r.t)}`);
  const visible = levels.filter((l) => l.price != null && l.price > lo && l.price < hi);
  const last = rows[rows.length - 1];

  // Time labels: about one per 80px; a new day shows its date.
  const every = Math.max(1, Math.ceil(80 / slot));
  const times = rows.map((r, i) => ({ r, i })).filter(({ i }) => i % every === Math.floor(every / 2));
  const breaks = daily ? [] : rows.map((r, i) => i).filter((i) => i && dayOf(rows[i].t) !== dayOf(rows[i - 1].t));

  const path = (key) => {
    let d = "", pen = false;
    rows.forEach((r, i) => {
      const v = r[key];
      if (v == null || v < lo || v > hi) { pen = false; return; }
      d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    });
    return d;
  };
  const inspect = (e) => {
    const i = Math.floor((e.clientX - e.currentTarget.getBoundingClientRect().left) / slot);
    setAt(rows[Math.max(0, Math.min(rows.length - 1, i))].t);
  };
  const step = (e) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!move) return;
    e.preventDefault();
    const i = (hover >= 0 ? hover : rows.length - 1) + move;
    setAt(rows[Math.max(0, Math.min(rows.length - 1, i))].t);
  };

  return (
    <div>
      <div className="mb-1 min-h-[2rem] text-[11px] tabular-nums text-slate-400">
        <span className="text-slate-300">{stamp(seen)}</span>{" "}
        open <b className="text-slate-100">{px(seen.o)}</b> high <b className="text-slate-100">{px(seen.h)}</b>{" "}
        low <b className="text-slate-100">{px(seen.l)}</b> close <b className="text-slate-100">{px(seen.c)}</b>
        {LINES.filter((l) => shown[l.id] && seen[l.id] != null).map((l) => (
          <span key={l.id}> · {l.label} <b className="text-slate-100">{px(seen[l.id])}</b></span>
        ))}
      </div>
      <div ref={ref} style={{ height: H }}>
        {width > 0 && (
          <svg width={width} height={H} role="img" tabIndex={0} aria-label={label} onKeyDown={step} onBlur={() => setAt(null)}
               onPointerMove={inspect} onPointerDown={inspect} onPointerLeave={() => setAt(null)}
               style={{ touchAction: "pan-y", display: "block" }}>
            {priceTicks(lo, hi).map((v) => (
              <g key={v}>
                <line x1={0} x2={plotW} y1={y(v)} y2={y(v)} stroke={GRID} />
                <text x={plotW + 5} y={y(v) + 3.5} fontSize="10" fill={INK}>{px(v)}</text>
              </g>
            ))}
            {breaks.map((i) => <line key={i} x1={slot * i} x2={slot * i} y1={PAD_T} y2={H - PAD_B} stroke="#475569" strokeDasharray="2 4" />)}
            {times.map(({ r, i }) => (
              <text key={r.t} x={Math.max(16, Math.min(plotW - 16, x(i)))} y={H - 5} fontSize="10" fill={INK} textAnchor="middle">
                {daily ? dayOf(r.t) : clock(r.t)}
              </text>
            ))}
            {rows.map((r, i) => {
              const up = r.c >= r.o, color = up ? UP : DOWN;
              const top = y(Math.max(r.o, r.c)), h = Math.max(1, y(Math.min(r.o, r.c)) - top);
              const vh = hasVolume ? ((r.v || 0) / maxV) * (VOL_H - 8) : 0;
              return (
                <g key={r.t}>
                  <line x1={x(i)} x2={x(i)} y1={y(r.h)} y2={y(r.l)} stroke={color} />
                  <rect x={x(i) - body / 2} y={top} width={body} height={h} stroke={color} fill={up ? SURFACE : color} />
                  {vh > 0 && <rect x={x(i) - body / 2} y={H - PAD_B - vh} width={body} height={vh} fill="#475569" />}
                </g>
              );
            })}
            {LINES.filter((l) => shown[l.id]).map((l) => (
              <path key={l.id} d={path(l.id)} fill="none" stroke={l.color} strokeWidth="2" strokeDasharray={l.dash} strokeLinejoin="round" />
            ))}
            {visible.map((l) => (
              <g key={l.label}>
                <line x1={0} x2={plotW} y1={y(l.price)} y2={y(l.price)} stroke="#e2e8f0" strokeDasharray={l.dash} />
                <text x={4} y={y(l.price) - 4} fontSize="10" fontWeight="700" fill="#e2e8f0" stroke={SURFACE} strokeWidth="3" paintOrder="stroke">
                  {l.label} {px(l.price)}
                </text>
              </g>
            ))}
            {fills.map((f, k) => {
              const i = candleAt(rows, f.ms);
              if (i < 0 || f.price < lo || f.price > hi) return null;
              const s = f.side === "buy" ? 1 : -1, yy = y(f.price);
              return (
                <path key={k} d={`M${x(i)},${yy + s * 2} l-6,${s * 10} h12 Z`} fill="#f8fafc" stroke={SURFACE} strokeWidth="2" paintOrder="stroke">
                  <title>{f.side === "buy" ? "Bought" : "Sold"} at {px(f.price)}</title>
                </path>
              );
            })}
            <g>
              <rect x={plotW + 1} y={y(last.c) - 8} width={AXIS_W - 2} height={16} rx="3" fill={live ? "#e2e8f0" : "#64748b"} />
              <text x={plotW + 5} y={y(last.c) + 3.5} fontSize="10" fontWeight="700" fill={SURFACE}>{px(last.c)}</text>
            </g>
            {hover >= 0 && <line x1={x(hover)} x2={x(hover)} y1={PAD_T} y2={H - PAD_B} stroke="#cbd5e1" strokeDasharray="3 3" />}
          </svg>
        )}
      </div>
    </div>
  );
}

/** ``price`` is the live quote (null when it isn't live), ``levels`` [{label, price, dash}],
 *  ``fills`` [{side, price, at}]. ``standIn`` is the fund offered while a futures
 *  chart is still being recorded. */
export default function TradeChart({ symbol, price, levels = [], fills = [], standIn = null }) {
  const [frame, setFrameState] = React.useState(readFrame);
  const [zoom, setZoom] = React.useState(1);
  const [shown, setShown] = React.useState({ vwap: true, ema9: true, ema20: false });
  const [useStandIn, setUseStandIn] = React.useState(false);
  const [table, setTable] = React.useState(false);
  const futures = standIn != null;
  const frames = futures ? FRAMES.slice(0, 3) : FRAMES;
  const active = frames.some(([id]) => id === frame) ? frame : "5";
  const sym = futures && useStandIn ? standIn : symbol;
  const { data, error, loading, reload } = useApi(() => api.practiceChart(sym, active), [sym, active], active === "day" ? null : 10000);
  const setFrame = (f) => {
    setFrameState(f);
    try { localStorage.setItem(FRAME_KEY, f); } catch { /* ignore */ }
  };

  const own = sym === symbol;
  const ready = data && data.symbol === sym && data.frame === active;   // not the last symbol's candles
  const daily = active === "day";
  const all = ready ? withLivePrice(data.candles, own ? price : null, daily ? null : Number(active)) : [];
  const rows = all.slice(-ZOOMS[zoom]);
  const recorded = ready && data.source === "recorded";

  return (
    <div className="mb-3 rounded-xl border border-white/10 p-2" style={{ background: SURFACE }}>
      <div className="mb-2 flex flex-wrap items-center gap-1">
        {frames.map(([id, text]) => <Chip key={id} on={id === active} onClick={() => setFrame(id)}>{text}</Chip>)}
        <span className="ml-auto flex gap-1">
          <Chip on={false} aria-label="Zoom out" disabled={zoom === ZOOMS.length - 1} onClick={() => setZoom(Math.min(ZOOMS.length - 1, zoom + 1))}>−</Chip>
          <Chip on={false} aria-label="Zoom in" disabled={zoom === 0} onClick={() => setZoom(Math.max(0, zoom - 1))}>+</Chip>
        </span>
      </div>
      {!own && <p className="mb-1 text-xs text-amber-200">Showing {sym}, not {symbol}. It moves the same way, but the price levels are different.</p>}

      {rows.length > 0 ? (
        <Plot rows={rows} daily={daily} shown={shown} live={own && price != null}
              levels={own ? levels : []} fills={own && !daily ? fills.map((f) => ({ ...f, ms: Date.parse(f.at) })) : []}
              label={`${sym} candles, ${rows.length} shown, last price ${px(rows[rows.length - 1].c)}`} />
      ) : (
        <div className="flex items-center justify-center px-4 text-center text-sm text-slate-400" style={{ height: H }}>
          {!ready && loading ? "Loading the chart…"
            : error ? <span>{error} <button type="button" onClick={reload} className="text-sky-300 underline">Try again</button></span>
              : recorded ? "The chart fills in here as live prices arrive."
                : "No candles for this right now. Try the Day view, or check that Schwab is connected."}
        </div>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-1">
        {LINES.filter((l) => !(l.id === "vwap" && (daily || (recorded && own)))).map((l) => (
          <Chip key={l.id} on={shown[l.id]} title={l.tip} onClick={() => setShown((s) => ({ ...s, [l.id]: !s[l.id] }))}>
            <svg width="16" height="6" className="mr-1 inline-block" aria-hidden="true"><line x1="0" x2="16" y1="3" y2="3" stroke={l.color} strokeWidth="2" strokeDasharray={l.dash} /></svg>
            {l.label}
          </Chip>
        ))}
        {rows.length > 0 && <Chip on={table} onClick={() => setTable(!table)}>Table</Chip>}
        {futures && (recorded || !own) && <Chip on={!own} onClick={() => setUseStandIn(!useStandIn)}>{own ? `Show ${standIn} instead` : `Back to ${symbol}`}</Chip>}
      </div>
      <p className="mt-1.5 text-[11px] text-slate-400">
        Hollow candle = price rose, solid = fell. ▲ your buys, ▼ your sells.
        {recorded && own ? ` Schwab has no past ${symbol} candles, so this chart only covers the time the app has been reading its price.` : ""}
      </p>
      {table && rows.length > 0 && (
        <div className="mt-2 max-h-56 overflow-auto">
          <table className="w-full text-right text-xs tabular-nums text-slate-300">
            <thead><tr className="text-slate-500"><th className="text-left font-normal">Time</th>{["Open", "High", "Low", "Close"].map((h) => <th key={h} className="font-normal">{h}</th>)}</tr></thead>
            <tbody>
              {rows.slice().reverse().map((r) => (
                <tr key={r.t}><td className="text-left">{daily ? dayOf(r.t) : clock(r.t)}</td><td>{px(r.o)}</td><td>{px(r.h)}</td><td>{px(r.l)}</td><td>{px(r.c)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
