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
const FRAMES = [["1", "1m"], ["5", "5m"], ["15", "15m"], ["day", "Day"]];
const FRAME_KEY = "cfm-daytrader-frame";
const ZOOMS = [16, 11, 7.5, 5, 3.5];   // px per candle: a wider chart shows more of them
const MIN_H = 300, VOL_H = 40, PAD_T = 8, PAD_B = 18, AXIS_W = 58;

const px = (n) => n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const dayOf = (t) => new Date(t).toLocaleDateString([], { month: "short", day: "numeric" });
const readFrame = () => { try { return localStorage.getItem(FRAME_KEY) || "5"; } catch { return "5"; } };

function useSize() {
  const [size, setSize] = React.useState([0, 0]);
  const observer = React.useRef(null);
  const ref = React.useCallback((node) => {
    observer.current?.disconnect();
    if (!node) return;
    const measure = () => setSize([node.clientWidth, node.clientHeight]);
    measure();
    observer.current = new ResizeObserver(measure);
    observer.current.observe(node);
  }, []);
  return [ref, ...size];
}

const Chip = ({ on, children, ...p }) => (
  <button type="button" aria-pressed={on} {...p}
          className={`rounded-lg px-2.5 py-1.5 text-xs font-semibold ${on ? "bg-slate-700 text-slate-100" : "bg-slate-950 text-slate-400"}`}>{children}</button>
);

function Plot({ rows, daily, shown, levels, fills, signals, live, label, width, height: H }) {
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
    <div className="absolute inset-0 flex flex-col">
      <div className="mb-1 h-8 shrink-0 overflow-hidden text-[11px] tabular-nums text-slate-400">
        <span className="text-slate-300">{stamp(seen)}</span>{" "}
        open <b className="text-slate-100">{px(seen.o)}</b> high <b className="text-slate-100">{px(seen.h)}</b>{" "}
        low <b className="text-slate-100">{px(seen.l)}</b> close <b className="text-slate-100">{px(seen.c)}</b>
        {LINES.filter((l) => shown[l.id] && seen[l.id] != null).map((l) => (
          <span key={l.id}> · {l.label} <b className="text-slate-100">{px(seen[l.id])}</b></span>
        ))}
      </div>
      <div>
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
            {signals.map((s) => {
              const i = rows.findIndex((r) => r.t === s.t);
              if (i < 0) return null;
              const long = s.side === "long";
              const yy = long ? Math.min(bottom - 8, y(rows[i].l) + 14) : Math.max(PAD_T + 8, y(rows[i].h) - 14);
              return (
                <g key={s.t}>
                  <circle cx={x(i)} cy={yy} r="7" fill={SURFACE} stroke="#e2e8f0" strokeWidth="1.5" />
                  <text x={x(i)} y={yy + 3.5} fontSize="10" fontWeight="800" fill="#e2e8f0" textAnchor="middle">{long ? "L" : "S"}</text>
                  <title>{long ? "Long" : "Short"} setup at {px(s.price)}</title>
                </g>
              );
            })}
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

const HEADLINE = { up: ["▲ Up", "text-emerald-300"], down: ["▼ Down", "text-rose-300"], mixed: ["◆ Mixed", "text-amber-200"] };

/** What the lines say, in one place: direction, then whether there is an entry. */
function Read({ read, shorts, compact, onUseExits }) {
  const [why, setWhy] = React.useState(false);
  if (!read) return <p className="mb-2 text-xs text-slate-400">Direction and entries show up after about 25 finished candles.</p>;
  const [word, color] = HEADLINE[read.direction];
  const s = read.setup, rec = read.record;
  const wait = read.direction === "mixed" ? "Wait: the lines disagree."
    : read.direction === "down" && !shorts ? "Wait: falling, and shares can only be bought here."
      : `No entry yet. Wait for a pullback to EMA 9 that turns back ${read.direction}.`;
  return (
    <div className={`mb-2 shrink-0 text-sm ${compact ? "sideways:flex sideways:items-center sideways:justify-between sideways:gap-2" : ""}`}>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
        <span className="text-slate-400">Direction <b className={color}>{word}</b></span>
        {s ? <span className="font-bold text-slate-100">{s.side === "long" ? "Long" : "Short"} setup at {px(s.price)}</span>
          : <span className="text-slate-300">{wait}</span>}
        {!compact && <button type="button" onClick={() => setWhy(!why)} aria-expanded={why} className="text-xs text-sky-300 underline">{why ? "Hide details" : "Why?"}</button>}
      </div>
      {why && !compact && (
        <div className="mt-2 space-y-2 rounded-lg bg-slate-950 p-2 text-xs text-slate-300">
          <ul className="space-y-0.5">
            {read.checks.map((c) => <li key={c.id}>{c.up == null ? "·" : c.up ? "▲" : "▼"} {c.up == null ? c.unknown : c.up ? c.yes : c.no}</li>)}
          </ul>
          <p>Up or down needs every line to agree. An entry (Ⓛ or Ⓢ on the chart) is a dip to EMA 9 that closes back in that direction, past the last candle.</p>
          <p>
            <b className="text-slate-100">How it did on the candles loaded:</b>{" "}
            {rec.trades ? `${rec.trades} entries, ${rec.targets} reached the target, ${rec.stops} hit the stop. Average ${rec.average >= 0 ? "+" : "−"}${px(Math.abs(rec.average))} ${shorts ? "points a trade after fees" : "a share, before the buy/sell gap"}.` : "no finished entries yet."}
            {rec.trades > 0 && rec.trades < 30 ? " That's too few to trust." : ""} Past results don't tell you the next one.
          </p>
        </div>
      )}
      {onUseExits && (
        <button type="button" onClick={() => onUseExits(s || read)} className={`mt-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 ${compact ? "sideways:mt-0" : ""}`}>
          Use stop {(s || read).stop} · target {(s || read).target}
        </button>
      )}
    </div>
  );
}

/** ``price`` is the live quote (null when it isn't live), ``levels`` [{label, price, dash}],
 *  ``fills`` [{side, price, at}]. ``standIn`` is the fund offered while a futures
 *  chart is still being recorded. ``controls`` are the trade buttons shown under the
 *  full-screen chart; ``onUseExits`` takes the suggested {stop, target} in points. */
export default function TradeChart({ symbol, price, levels = [], fills = [], standIn = null, controls = null, onUseExits = null }) {
  const [frame, setFrameState] = React.useState(readFrame);
  const [zoom, setZoom] = React.useState(2);
  const [shown, setShown] = React.useState({ vwap: true, ema9: true, ema20: true, signals: true });
  const [useStandIn, setUseStandIn] = React.useState(false);
  const [table, setTable] = React.useState(false);
  const [full, setFull] = React.useState(false);
  const [ref, width, boxH] = useSize();
  const futures = standIn != null;
  const frames = futures ? FRAMES.slice(0, 3) : FRAMES;
  const active = frames.some(([id]) => id === frame) ? frame : "5";
  const sym = futures && useStandIn ? standIn : symbol;
  const { data, error, loading, reload } = useApi(() => api.practiceChart(sym, active), [sym, active], active === "day" ? null : 10000);
  const setFrame = (f) => {
    setFrameState(f);
    try { localStorage.setItem(FRAME_KEY, f); } catch { /* ignore */ }
  };
  React.useEffect(() => {
    if (!full) return undefined;
    const onKey = (e) => { if (e.key === "Escape") setFull(false); };
    const before = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    document.addEventListener("keydown", onKey);
    return () => { document.body.style.overflow = before; document.removeEventListener("keydown", onKey); };
  }, [full]);

  const own = sym === symbol;
  const ready = data && data.symbol === sym && data.frame === active;   // not the last symbol's candles
  const daily = active === "day";
  const all = ready ? withLivePrice(data.candles, own ? price : null, daily ? null : Number(active)) : [];
  const rows = all.slice(-Math.max(10, Math.floor((width - AXIS_W) / ZOOMS[zoom])));
  const recorded = ready && data.source === "recorded";
  const hasRead = ready && !daily && all.length > 0;
  const lines = LINES.filter((l) => !(l.id === "vwap" && (daily || (recorded && own))));
  const toggle = (id) => setShown((s) => ({ ...s, [id]: !s[id] }));

  return (
    <div className={full ? "fixed inset-0 z-[60] flex flex-col px-2 sideways:flex-row sideways:gap-3" : "-mx-2 mb-3 rounded-xl border border-white/10 p-2"}
         role={full ? "dialog" : undefined} aria-modal={full || undefined} aria-label={full ? `${sym} chart` : undefined}
         style={{ background: SURFACE, ...(full ? { paddingTop: "max(0.5rem, env(safe-area-inset-top))", paddingBottom: "max(0.5rem, env(safe-area-inset-bottom))" } : {}) }}>
      <div className={full ? "flex min-h-0 min-w-0 flex-1 flex-col" : ""}>
      <div className="mb-2 flex shrink-0 flex-wrap items-center gap-1">
        {full && <b className="mr-1 text-sm tabular-nums text-slate-100">{sym} {rows.length > 0 ? px(rows[rows.length - 1].c) : ""}</b>}
        {frames.map(([id, text]) => <Chip key={id} on={id === active} onClick={() => setFrame(id)}>{text}</Chip>)}
        <span className="ml-auto flex gap-1">
          <Chip on={false} aria-label="Zoom out" disabled={zoom === ZOOMS.length - 1} onClick={() => setZoom(Math.min(ZOOMS.length - 1, zoom + 1))}>−</Chip>
          <Chip on={false} aria-label="Zoom in" disabled={zoom === 0} onClick={() => setZoom(Math.max(0, zoom - 1))}>+</Chip>
          <Chip on={full} onClick={() => setFull(!full)}>{full ? "✕ Close" : "⛶ Full screen"}</Chip>
        </span>
      </div>
      {!own && <p className="mb-1 text-xs text-amber-200">Showing {sym}, not {symbol}. It moves the same way, but the price levels are different.</p>}
      {hasRead && <Read read={data.read} shorts={futures && own} compact={full} onUseExits={own && data.read ? onUseExits : null} />}

      <div ref={ref} className={`relative ${full ? "min-h-0 flex-1" : ""}`} style={full ? undefined : { height: `clamp(${MIN_H + 36}px, 56vh, 620px)` }}>
        {rows.length > 0 && width > 0 ? (
          <Plot rows={rows} daily={daily} shown={shown} live={own && price != null} width={width} height={Math.max(140, boxH - 36)}
                levels={own ? levels : []} fills={own && !daily ? fills.map((f) => ({ ...f, ms: Date.parse(f.at) })) : []}
                signals={shown.signals && hasRead ? data.read?.signals || [] : []}
                label={`${sym} candles, ${rows.length} shown, last price ${px(rows[rows.length - 1].c)}`} />
        ) : (
          <div className="flex h-full items-center justify-center px-4 text-center text-sm text-slate-400">
            {!ready && loading ? "Loading the chart…"
              : error ? <span>{error} <button type="button" onClick={reload} className="text-sky-300 underline">Try again</button></span>
                : recorded ? "The chart fills in here as live prices arrive."
                  : "No candles for this right now. Try the Day view, or check that Schwab is connected."}
          </div>
        )}
      </div>

      </div>

      {full ? <div className="mt-2 shrink-0 sideways:mt-0 sideways:w-56 sideways:self-center">{controls}</div> : (
        <>
          <div className="mt-2 flex flex-wrap items-center gap-1">
            {lines.map((l) => (
              <Chip key={l.id} on={shown[l.id]} title={l.tip} onClick={() => toggle(l.id)}>
                <svg width="16" height="6" className="mr-1 inline-block" aria-hidden="true"><line x1="0" x2="16" y1="3" y2="3" stroke={l.color} strokeWidth="2" strokeDasharray={l.dash} /></svg>
                {l.label}
              </Chip>
            ))}
            {!daily && <Chip on={shown.signals} title="Pullback entries in the trend's direction" onClick={() => toggle("signals")}>Entries</Chip>}
            {rows.length > 0 && <Chip on={table} onClick={() => setTable(!table)}>Table</Chip>}
            {futures && (recorded || !own) && <Chip on={!own} onClick={() => setUseStandIn(!useStandIn)}>{own ? `Show ${standIn} instead` : `Back to ${symbol}`}</Chip>}
          </div>
          <p className="mt-1.5 text-[11px] text-slate-400">
            Hollow candle = price rose, solid = fell. ▲ your buys, ▼ your sells.
            {recorded && own ? ` Schwab has no past ${symbol} candles, so this chart only covers the time the app has been reading its price.` : ""}
          </p>
        </>
      )}
      {table && !full && rows.length > 0 && (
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
