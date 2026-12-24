import React from "react";
import { api } from "../api.js";
import { think } from "../tradeThinking.js";
import { useApi } from "./ui.jsx";
import { liveOutlook, buyShare, candleAt, priceRange, priceTicks, spread, withLivePrice } from "../tradeChart.js";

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
const LEVELS_TIP = { 1: "the first 15 minutes", 5: "the first 15 minutes", 15: "last week" };
const levelsTip = (frame, futures) => (frame === "day" ? "last week, last month and 52 weeks"
  : `yesterday${futures ? ", overnight" : ""} and ${LEVELS_TIP[frame]}`);
const FRAME_KEY = "cfm-daytrader-frame", SHOWN_KEY = "cfm-daytrader-shown";
const SHOWN = { cap: true, vwap: true, ema9: true, ema20: true, signals: true, levels: true, fib: false, patterns: false };
const ZOOMS = [16, 11, 7.5, 5, 3.5];   // px per candle: a wider chart shows more of them
const MIN_H = 300, INFO_H = 52, VOL_H = 52, PAD_T = 8, PAD_B = 18, AXIS_W = 58;

const px = (n) => n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const dayOf = (t) => new Date(t).toLocaleDateString([], { month: "short", day: "numeric" });
/** The candle size on screen, also saved with each trade for the journal. */
export const readFrame = () => { try { return localStorage.getItem(FRAME_KEY) || "5"; } catch { return "5"; } };

const readShown = () => { try { return { ...SHOWN, ...JSON.parse(localStorage.getItem(SHOWN_KEY)) }; } catch { return SHOWN; } };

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

function Plot({ rows, daily, shown, levels, marks, patterns, fills, signals, live, label, width, height: H }) {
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
  const drawn = marks.filter((m) => m.price > lo && m.price < hi);
  const markY = spread(drawn.map((m) => y(m.price) - 4), 11);
  const seenPattern = patterns.find((p) => p.t === seen.t);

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
      <div className="mb-1 h-12 shrink-0 overflow-hidden text-[11px] tabular-nums text-slate-400">
        <span className="text-slate-300">{stamp(seen)}</span>{" "}
        open <b className="text-slate-100">{px(seen.o)}</b> high <b className="text-slate-100">{px(seen.h)}</b>{" "}
        low <b className="text-slate-100">{px(seen.l)}</b> close <b className="text-slate-100">{px(seen.c)}</b>
        {LINES.filter((l) => shown[l.id] && seen[l.id] != null).map((l) => (
          <span key={l.id}> · {l.label} <b className="text-slate-100">{px(seen[l.id])}</b></span>
        ))}
        {seen.v > 0 && <span> · volume <b className="text-slate-100">{Math.round(seen.v).toLocaleString()}</b>, about <b className="text-slate-100">{Math.round(buyShare(seen) * 100)}%</b> buyers</span>}
        {seenPattern && <b className="text-slate-100"> · {seenPattern.name}</b>}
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
                  {vh > 0 && <rect x={x(i) - body / 2} y={H - PAD_B - vh} width={body} height={vh} stroke={buyShare(r) >= 0.5 ? UP : DOWN} fill={buyShare(r) >= 0.5 ? SURFACE : DOWN} />}
                </g>
              );
            })}
            {LINES.filter((l) => shown[l.id]).map((l) => (
              <path key={l.id} d={path(l.id)} fill="none" stroke={l.color} strokeWidth="2" strokeDasharray={l.dash} strokeLinejoin="round" />
            ))}
            {drawn.map((m, k) => (
              <g key={m.label}>
                <line x1={0} x2={plotW} y1={y(m.price)} y2={y(m.price)} stroke={m.color} strokeDasharray={m.dash}
                      strokeWidth={m.grade === "strong" ? 2 : 1} strokeOpacity={m.grade === "weak" ? 0.6 : 1} />
                <text x={plotW - 4} y={markY[k]} fontSize="10" fill={m.color} stroke={SURFACE} strokeWidth="3" paintOrder="stroke" textAnchor="end">{m.label}{m.grade ? ` ${GRADE[m.grade][0]}` : ""}</text>
              </g>
            ))}
            {patterns.map((p) => {
              const i = rows.findIndex((r) => r.t === p.t);
              if (i < 0) return null;
              const up = p.way === "up";
              const yy = up ? Math.min(bottom - 2, y(rows[i].l) + 32) : Math.max(PAD_T + 8, y(rows[i].h) - 26);
              return (
                <text key={p.t} x={x(i)} y={yy} fontSize="10" fontWeight="800" fill="#fde68a" stroke={SURFACE} strokeWidth="3" paintOrder="stroke" textAnchor="middle">
                  {p.code}<title>{p.name}, leans {p.way}</title>
                </text>
              );
            })}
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

const GRADE = { strong: ["●●●", "Strong"], medium: ["●●○", "Medium"], weak: ["●○○", "Weak"] };
const WITH = { Prev: "yesterday's level", Night: "an overnight level", Open: "the opening range", "Last week": "last week's level",
  "Last month": "last month's level", "52-week": "the 52-week level", VWAP: "VWAP", Fib: "a Fib line" };
const reasons = (l) => [
  !l.grade && "still forming",
  l.held + l.broke > 0 ? `turned price back ${l.held} of ${l.held + l.broke} times` : l.grade && "not tested yet",
  l.volume && `${l.volume.word} volume for a turn (${l.volume.times.toFixed(1)}× usual)`,
  l.company?.length > 0 && `lines up with ${l.company.map((c) => WITH[c] || c).join(" and ")}`,
].filter(Boolean).join(", ");

/** Every level from high to low with the price among them, and how strong each one is. */
function Ladder({ levels, now }) {
  const rows = [...levels, { label: "Price now", price: now, now: true }].sort((a, b) => b.price - a.price);
  return (
    <div className="rounded-lg bg-slate-950 p-2">
      <ul>
        {rows.map((l) => (l.now ? (
          <li key="now" className="my-1 flex justify-between rounded bg-slate-700 px-1.5 py-0.5 font-bold tabular-nums text-slate-100"><span>{l.label}</span><span>{px(l.price)}</span></li>
        ) : (
          <li key={l.label} className="px-1.5 py-1">
            <div className="flex justify-between gap-2 tabular-nums">
              <span className={l.grade === "strong" ? "font-bold text-slate-100" : "text-slate-200"}>{l.label}{" "}
                {l.grade && <span className="ml-1 whitespace-nowrap text-amber-200"><span aria-hidden="true">{GRADE[l.grade][0]}</span> {GRADE[l.grade][1]}</span>}</span>
              <span className="text-slate-100">{px(l.price)}</span>
            </div>
            <p className="text-slate-400">{reasons(l)}</p>
          </li>
        )))}
      </ul>
      <p className="mt-1.5 px-1.5 text-slate-400">Strength is a rule of thumb: longer periods, levels that line up, levels that have turned price back, and heavy volume at those turns score higher. Price usually turns on extra volume, so heavy is at least twice the usual for that time of day, and light is no more than usual. The Day chart compares with the 20 days before. By chance, a level would turn price back about half the time.</p>
    </div>
  );
}

const CapLine = ({ word, cap }) => (
  <p className="text-slate-300">
    {word} <b className="tabular-nums text-slate-100">{px(cap.price)}</b>{cap.far !== cap.price ? ` to ${px(cap.far)}` : ""}
    <span className="text-slate-400"> · {cap.names.join(" + ")} · {cap.reached ? "price is there now" : `${px(cap.room)} away`}</span>
  </p>
);

const LEAN = { up: "text-emerald-300", down: "text-rose-300", wait: "text-amber-200" };

/** The chart's read as the questions to ask before a trade (tradeThinking.js). */
function Think({ thought }) {
  if (!thought) return null;
  return (
    <section aria-label="Think it through" className="mt-3 rounded-lg bg-slate-950 p-3 text-sm">
      <h3 className="text-xs font-semibold text-slate-400">Think it through</h3>
      <p className={`mb-2 text-base font-bold ${LEAN[thought.tone]}`}>{thought.verdict}</p>
      <ol className="space-y-1.5">
        {thought.steps.map((s) => (
          <li key={s.q}><b className="text-slate-100">{s.q}</b> <span className="text-slate-300">{s.a}</span></li>
        ))}
      </ol>
      <p className="mt-2 text-xs text-slate-400">This only knows the chart, not the news. It's a way to think, not a prediction.</p>
    </section>
  );
}

/** Everything combined: direction and what backs it, the cap ahead, then the entry. */
function Read({ read, outlook, shorts, compact, onUseExits }) {
  const [why, setWhy] = React.useState(false);
  if (!read || !outlook) return <p className="mb-2 text-xs text-slate-400">Direction, cap and entries show up after about 25 finished candles.</p>;
  const [word, color] = HEADLINE[read.direction];
  const s = read.setup, rec = read.record, past = outlook.history;
  const mixed = read.direction === "mixed";
  const cap = read.direction === "up" ? outlook.ceiling : read.direction === "down" ? outlook.floor : null;
  const wait = mixed ? "Wait: the trend lines disagree."
    : read.direction === "down" && !shorts ? "Wait: falling, and shares can only be bought here."
      : `No entry yet. Wait for a pullback to EMA 9 that turns back ${read.direction}.`;
  const agree = read.direction === "up" ? outlook.up : outlook.down;
  const exits = outlook.exits;
  return (
    <div className="mb-2 shrink-0 space-y-0.5 text-sm">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
        <span className="text-slate-400">Direction <b className={color}>{word}</b>{" "}
          {mixed ? `${outlook.up} up, ${outlook.down} down` : `${agree} of ${outlook.up + outlook.down} agree`}</span>
        {!compact && <button type="button" onClick={() => setWhy(!why)} aria-expanded={why} className="text-xs text-sky-300 underline">{why ? "Hide details" : "Why?"}</button>}
      </div>
      {mixed ? (
        <>
          {outlook.ceiling && <CapLine word="Ceiling" cap={outlook.ceiling} />}
          {outlook.floor && <CapLine word="Floor" cap={outlook.floor} />}
        </>
      ) : cap ? <CapLine word="Possible cap" cap={cap} /> : <p className="text-slate-300">No cap in sight: no known level ahead.</p>}
      {outlook.room === "tight" && <p className="text-amber-200">Little room: the cap is closer than a normal stop.</p>}
      {outlook.stretched && !compact && <p className="text-amber-200">Today has already moved as much as a usual day.</p>}
      <div className={compact ? "sideways:flex sideways:items-center sideways:justify-between sideways:gap-2" : ""}>
        <p className={s ? "font-bold text-slate-100" : "text-slate-300"}>{s ? `${s.side === "long" ? "Long" : "Short"} setup at ${px(s.price)}` : wait}</p>
        {onUseExits && (
          <button type="button" onClick={() => onUseExits(exits)} className={`mt-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 ${compact ? "sideways:mt-0" : ""}`}>
            Use stop {exits.stop} · target {exits.target}{exits.before_cap ? " (before the cap)" : ""}
          </button>
        )}
      </div>
      {why && !compact && (
        <div className="!mt-2 space-y-2 rounded-lg bg-slate-950 p-2 text-xs text-slate-300">
          <ul className="space-y-0.5">
            {outlook.votes.map((c) => <li key={c.id}>{c.up == null ? "·" : c.up ? "▲" : "▼"} {c.up == null ? c.unknown : c.up ? c.yes : c.no}</li>)}
          </ul>
          <p>The first three set the direction, and all three must agree. The rest show how much backs it up.</p>
          <p>An entry (Ⓛ or Ⓢ on the chart) is a dip to EMA 9 that closes back in that direction, past the last candle.</p>
          <p>
            <b className="text-slate-100">How entries did on the candles loaded:</b>{" "}
            {rec.trades ? `${rec.trades} entries, ${rec.targets} reached the target, ${rec.stops} hit the stop. Average ${rec.average >= 0 ? "+" : "−"}${px(Math.abs(rec.average))} ${shorts ? "points a trade after fees" : "a share, before the buy/sell gap"}. That's with a target twice the stop, ignoring the cap.` : "no finished entries yet."}
          </p>
          <p>
            <b className="text-slate-100">How caps did:</b>{" "}
            {past.reached ? `price reached ${past.reached} of ${past.caps}. It turned back at ${past.turned} and broke through ${past.broke}. A coin flip would turn back at about half.${past.joined.turned + past.joined.broke > 0 ? ` Where different levels met, it turned back ${past.joined.turned} of ${past.joined.turned + past.joined.broke} times.` : ""}` : "price hasn't reached one yet."}
          </p>
          <p className="text-slate-400">Fewer than 30 of either is too few to trust, and past results don't tell you the next one.</p>
        </div>
      )}
    </div>
  );
}

/** The words behind the Levels, Fib and Patterns switches. */
function Extras({ shown, levels, extras, now, unit, frame, tip }) {
  const fib = shown.fib ? extras?.fib : null;
  const latest = extras?.patterns.at(-1);
  return (
    <div className="mt-1.5 space-y-1.5 text-xs text-slate-300">
      {shown.levels && levels.length > 0 && <p>Levels on {frame}: {tip}.</p>}
      {shown.fib && <p>{fib ? `Fib is set for the ${frame} chart: its last 80 candles. It measures the ${fib.up ? "rise" : "drop"} from ${px(fib.from)} to ${px(fib.to)}. Many traders watch for a pullback to turn between 50% and 61.8%. It doesn't have to.` : `No swing big enough for Fib on the ${frame} chart right now.`}</p>}
      {((shown.levels && levels.length > 0) || fib) && <Ladder levels={[...(shown.levels ? levels : []), ...(fib?.levels || [])]} now={now} />}
      {shown.patterns && frame !== "Day" && (
        <div className="rounded-lg bg-slate-950 p-2">
          <p>{latest ? <>Latest: <b className="text-slate-100">{latest.name}</b>, {clock(latest.t)}, leans {latest.way}.</> : "No patterns on the candles loaded."}</p>
          {extras?.records.length > 0 && (
            <>
              <table className="mt-1.5 w-full tabular-nums">
                <thead><tr className="text-left text-slate-400"><th className="font-normal">On these candles</th><th className="text-right font-normal">Seen</th><th className="text-right font-normal">Hit target</th><th className="text-right font-normal">Average</th></tr></thead>
                <tbody>
                  {extras.records.map((r) => (
                    <tr key={r.name}><td><b className="text-amber-200">{r.code}</b> {r.name}</td><td className="text-right">{r.trades}</td><td className="text-right">{r.targets}</td>
                      <td className="text-right">{r.average >= 0 ? "+" : "−"}{px(Math.abs(r.average))}</td></tr>
                  ))}
                </tbody>
              </table>
              <p className="mt-1.5 text-slate-400">Average is {unit}, with a target twice the stop. Under 30 is too few to trust.</p>
            </>
          )}
        </div>
      )}
    </div>
  );
}

/** ``price`` is the live quote (null when it isn't live), ``levels`` [{label, price, dash}],
 *  ``fills`` [{side, price, at}]. ``standIn`` is the fund offered while a futures
 *  chart is still being recorded. ``controls`` are the trade buttons shown under the
 *  full-screen chart; ``onUseExits`` takes the suggested {stop, target} in points;
 *  ``position`` is the open trade, {side, stop}. */
export default function TradeChart({ symbol, price, levels = [], fills = [], standIn = null, controls = null, onUseExits = null, position = null }) {
  const [frame, setFrameState] = React.useState(readFrame);
  const [zoom, setZoom] = React.useState(2);
  const [shown, setShown] = React.useState(readShown);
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
  const toggle = (id) => {
    const next = { ...shown, [id]: !shown[id] };
    setShown(next);
    try { localStorage.setItem(SHOWN_KEY, JSON.stringify(next)); } catch { /* ignore */ }
  };
  const outlook = hasRead ? liveOutlook(data.outlook, data.read, all[all.length - 1].c) : null;
  const way = data?.read?.direction;
  const named = (id) => FRAMES.find(([f]) => f === id)[1];
  const thought = !hasRead ? null : think({
    read: data.read, outlook, last: all[all.length - 1], frame: named(active), position: own ? position : null, shorts: futures,
    bigger: data.bigger && { label: named(data.bigger.frame), direction: data.bigger.direction }, unit: futures && own ? "points after fees" : "dollars a share" });
  const capLines = !shown.cap || !outlook ? [] : [
    way !== "down" && outlook.ceiling && { label: way === "up" ? "Cap" : "Ceiling", price: outlook.ceiling.price, dash: "10 4" },
    way !== "up" && outlook.floor && { label: way === "down" ? "Cap" : "Floor", price: outlook.floor.price, dash: "10 4" },
  ].filter(Boolean);
  const hasTools = ready && all.length > 0;         // levels and Fib work on Day too
  const marks = !hasTools ? [] : [
    ...(shown.levels ? data.levels.map((l) => ({ ...l, color: "#cbd5e1", dash: "1 3" })) : []),
    ...(shown.fib && data.extras?.fib ? data.extras.fib.levels.map((l) => ({ ...l, color: "#a78bfa", dash: "8 4" })) : []),
  ];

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
      {hasRead && <Read read={data.read} outlook={outlook} shorts={futures && own} compact={full} onUseExits={own && data.read ? onUseExits : null} />}

      <div ref={ref} className={`relative ${full ? "min-h-0 flex-1" : ""}`} style={full ? undefined : { height: `clamp(${MIN_H + INFO_H}px, 56vh, 620px)` }}>
        {rows.length > 0 && width > 0 ? (
          <Plot rows={rows} daily={daily} shown={shown} live={own && price != null} width={width} height={Math.max(140, boxH - INFO_H)}
                marks={marks} patterns={shown.patterns && hasRead ? data.extras?.patterns || [] : []}
                levels={own ? [...levels, ...capLines] : capLines} fills={own && !daily ? fills.map((f) => ({ ...f, ms: Date.parse(f.at) })) : []}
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
            {!daily && <Chip on={shown.cap} title="Where the move may stall" onClick={() => toggle("cap")}>Cap</Chip>}
            {!daily && <Chip on={shown.signals} title="Pullback entries in the trend's direction" onClick={() => toggle("signals")}>Entries</Chip>}
            {hasTools && data.levels.length > 0 && <Chip on={shown.levels} title={`From ${levelsTip(active, futures && own)}`} onClick={() => toggle("levels")}>Levels</Chip>}
            <Chip on={shown.fib} title="How far price has pulled back along the last big swing" onClick={() => toggle("fib")}>Fib</Chip>
            {!daily && <Chip on={shown.patterns} title="Candle and double top / bottom patterns" onClick={() => toggle("patterns")}>Patterns</Chip>}
            {rows.length > 0 && <Chip on={table} onClick={() => setTable(!table)}>Table</Chip>}
            {futures && (recorded || !own) && <Chip on={!own} onClick={() => setUseStandIn(!useStandIn)}>{own ? `Show ${standIn} instead` : `Back to ${symbol}`}</Chip>}
          </div>
          <Think thought={thought} />
          <p className="mt-1.5 text-[11px] text-slate-400">
            Hollow candle = price rose, solid = fell. ▲ your buys, ▼ your sells.
            {rows.some((r) => r.v) ? " Volume bars: hollow = buyers likely led, solid = sellers. That's estimated from where each candle closed." : ""}
            {recorded && own ? ` Schwab has no past ${symbol} candles, so this chart only covers the time the app has been reading its price.` : ""}
          </p>
          {hasTools && rows.length > 0 && (
            <Extras tip={levelsTip(active, futures && own)} frame={FRAMES.find(([id]) => id === active)[1]} shown={shown} levels={data.levels} extras={data.extras} unit={futures ? "points after fees" : "dollars a share"} now={rows[rows.length - 1].c} />
          )}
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
