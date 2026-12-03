import React from "react";
import { money, fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";
import { fundTotals, FundSheet } from "./Scoreboard.jsx";

// 🛞 Your flywheel (the Farm's action hub): the wheel, then what sits at each
// stage — cash ready for a put, puts working, blocks owned, calls growing — with
// the stages that need a tap marked in amber. Each action only scrolls to the
// Farm section that does it; nothing here trades.
const STAGES = [
  { id: "cash", icon: "💵", label: "Cash" },
  { id: "put", icon: "🌱", label: "Sell a put" },
  { id: "shares", icon: "🧱", label: "Assigned: a block", lines: ["Assigned", "a block"] },
  { id: "calls", icon: "🌾", label: "Covered calls", lines: ["Covered", "calls"] },
];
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

export function Wheel({ stage, fund, act = {}, onPick }) {
  const idx = Math.max(0, STAGES.findIndex((s) => s.id === stage));
  const cur = STAGES[idx];
  const todo = STAGES.filter((s) => act[s.id]).map((s) => s.label);
  const label = `The flywheel: ${STAGES.map((s) => s.label).join(" → ")} → back to cash. Now: ${cur.label}.`
    + (todo.length ? ` Something to do at: ${todo.join(", ")}.` : "");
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
          const todo = act[s.id];
          const words = s.lines || [s.label];
          return (
            <g key={s.id} onClick={onPick ? () => onPick(s.id) : undefined}
               style={onPick ? { cursor: "pointer" } : undefined}>
              {on && <circle cx={x} cy={y} r={WHEEL.node + 6} fill="#34d399" opacity="0.18" />}
              {todo && (
                <circle cx={x} cy={y} r={WHEEL.node + 5} fill="none" stroke="#fbbf24" strokeWidth="2.5"
                        strokeDasharray="5 4" className="animate-[spin_12s_linear_infinite] motion-reduce:animate-none"
                        style={{ transformOrigin: `${x}px ${y}px`, transformBox: "view-box" }} />
              )}
              <circle cx={x} cy={y} r={WHEEL.node} fill={on ? "#064e3b" : "#020617"}
                      stroke={on ? "#34d399" : "#334155"} strokeWidth={on ? 2.5 : 1.5} />
              <text x={x} y={y - (words.length > 1 ? 6 : 2)} textAnchor="middle" fontSize="16">{s.icon}</text>
              {words.map((w, k) => (
                <text key={k} x={x} y={y + (words.length > 1 ? 10 : 15) + k * 10} textAnchor="middle"
                      fontSize="8.5" fontWeight="600" fill={on ? "#f1f5f9" : "#94a3b8"}>{w}</text>
              ))}
              {todo && (
                <g>
                  <circle cx={x + WHEEL.node * 0.72} cy={y - WHEEL.node * 0.72} r="9" fill="#fbbf24" />
                  <text x={x + WHEEL.node * 0.72} y={y - WHEEL.node * 0.72 + 3.5} textAnchor="middle"
                        fontSize="11" fontWeight="900" fill="#0f172a">!</text>
                </g>
              )}
            </g>
          );
        })}
      </svg>
      <div className="-mt-1 text-center text-[12px] text-slate-300">{NOW_LINE[cur.id]}</div>
    </div>
  );
}

// Wheel station id -> stage key in game.flywheel_stages.
const KEY = { cash: "cash", put: "puts", shares: "blocks", calls: "calls" };
const SECTION = { seedbed: "farm-seedbed", field: "farm-field" };

export function goTo(target) {
  const el = document.getElementById(SECTION[target] || target);
  el?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function StageCard({ icon, title, act, children, id }) {
  const tone = act?.tone === "warn" ? "border-amber-400/80 bg-amber-950/40" : "border-amber-400/70 bg-amber-950/25";
  return (
    <div id={id} className={`flex flex-col rounded-xl border p-2 ${act ? tone : "border-white/10 bg-slate-950/60"}`}>
      <div className="flex items-center justify-between gap-1">
        <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{icon} {title}</div>
        {act && <span className="h-2 w-2 animate-pulse rounded-full bg-amber-400 motion-reduce:animate-none" aria-hidden="true" />}
      </div>
      <div className="mt-1 flex-1 text-[12px] text-slate-300">{children}</div>
      {act && (
        <button type="button" onClick={() => goTo(act.target)}
                className="mt-2 w-full rounded-full bg-amber-400 px-2 py-1.5 text-xs font-bold text-slate-950">
          ⚡ {act.label} ›
        </button>
      )}
    </div>
  );
}

const Big = ({ children }) => <div className="text-xl font-black leading-tight text-slate-100">{children}</div>;

export default function FlywheelStages({ f, stage, fund, scoreboard }) {
  const [sheet, setSheet] = React.useState(null);
  if (!f) return null;
  if (f.error) return <div className="text-sm text-slate-500">Flywheel unavailable: {f.error}</div>;
  const { cash, puts, blocks, calls } = f.stages;
  const act = Object.fromEntries(Object.entries(KEY).map(([w, k]) => [w, !!f.stages[k]?.action]));
  const pick = (w) => {
    const a = f.stages[KEY[w]]?.action;
    if (a) goTo(a.target);
    else document.getElementById(`stage-${KEY[w]}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };
  return (
    <div className="space-y-3">
      <Wheel stage={stage} fund={fund} act={act} onPick={pick} />
      <div className="grid grid-cols-2 gap-2">
        <StageCard id="stage-cash" icon="💵" title="Cash" act={cash.action}>
          <Big>{cash.spendable == null ? "—" : money(cash.spendable)}</Big>
          <div>free to use</div>
          {cash.amount != null && (
            <div className="mt-1 space-y-0.5 rounded-lg border border-white/10 bg-slate-950/60 p-1.5 text-[11px]">
              <div className="flex justify-between gap-2"><span>Cash</span><span className="text-slate-100">{money(cash.amount)}</span></div>
              {cash.set_aside > 0 && (
                <div className="flex justify-between gap-2">
                  <span>🔒 For {cash.set_aside_items.length} put{cash.set_aside_items.length > 1 ? "s" : ""}</span>
                  <span className="whitespace-nowrap text-amber-200">−{money(cash.set_aside)}</span>
                </div>
              )}
              <div className="flex justify-between gap-2"><span>Reserve</span><span className="whitespace-nowrap">−{money(cash.reserve)}</span></div>
              <div className="flex justify-between gap-2 border-t border-slate-800 pt-0.5 font-semibold">
                <span>Free</span><span className="text-emerald-300">{cash.spendable == null ? "—" : money(cash.spendable)}</span>
              </div>
              {cash.set_aside > 0 && (
                <div className="text-slate-500">
                  {cash.set_aside_items.map((i) => `${i.contracts} ${i.ticker} ${i.strike}P${i.kind === "working" ? " (order working)" : ""}`).join(" · ")}
                  {" "}— the cash to buy the shares if assigned{cash.held_by_broker ? "; Schwab already holds it" : ""}.
                </div>
              )}
              {cash.source === "schwab"
                ? <div className="text-slate-500">Schwab's cash available to trade{cash.account ? ` · account ${cash.account}` : ""}</div>
                : <div className="text-amber-300">⚠️ Couldn't read Schwab{cash.error ? ` (${cash.error})` : ""} — showing the last cash it reported.</div>}
              {cash.pending_deposits > 0 && (
                <div className="text-sky-300">⏳ {money(cash.pending_deposits)} deposit pending at Schwab — usable here once Schwab releases it for trading.</div>
              )}
              {cash.unsettled > 0 && (
                <div className="text-slate-400">⏳ {money(cash.unsettled)} unsettled — counts once it settles.</div>
              )}
            </div>
          )}
          {cash.cash_per_contract != null && (
            <div className="mt-1">
              {cash.contracts
                ? <>secures <b className="text-slate-100">{cash.contracts}</b> <FundLink ticker={cash.fund} /> put{cash.contracts > 1 ? "s" : ""} ({money(cash.cash_per_contract)} each)</>
                : <><FundLink ticker={cash.fund} /> needs {money(cash.cash_per_contract)} a contract</>}
            </div>
          )}
          {(cash.spread || []).length > 0 && (
            <div className="mt-1">
              then{" "}
              {cash.spread.map((x, i) => (
                <span key={x.fund}>{i ? ", " : ""}<b className="text-slate-100">{x.contracts}</b> <FundLink ticker={x.fund} /></span>
              ))}
              {" "}with what's left
            </div>
          )}
          {cash.note && <div className="mt-1 text-slate-400">{cash.nudge ? cash.note.replace(cash.nudge.label, "").trim() : cash.note}</div>}
          {cash.nudge && (
            <div className="mt-1 rounded-lg border border-amber-500/40 bg-amber-950/30 px-2 py-1 text-amber-200">
              ⏳ {cash.nudge.label}
            </div>
          )}
        </StageCard>
        <StageCard id="stage-puts" icon="🌱" title="Puts" act={puts.action}>
          <Big>{puts.contracts} <span className="text-sm font-semibold text-slate-400">contract{puts.contracts === 1 ? "" : "s"}</span></Big>
          {puts.open.length ? (
            <>
              {puts.open.map((p) => (
                <div key={`${p.ticker}-${p.strike}-${p.expiration}`}>
                  <FundLink ticker={p.ticker} /> {fmt(p.strike, 2)}P · {String(p.expiration).slice(5)}{p.contracts > 1 ? ` ×${p.contracts}` : ""}
                </div>
              ))}
              <div className="mt-1">holding {money(puts.collateral)} · {money(puts.premium)} premium</div>
            </>
          ) : <div>none open</div>}
          {puts.working_orders > 0 && <div className="mt-1 text-sky-300">⏳ order working at Schwab</div>}
          {(puts.expiry || []).map((x) => (
            <div key={`x-${x.ticker}-${x.strike}`} className={`mt-1.5 rounded-lg border p-1.5 text-[11px] ${
              x.likely === "assigned" ? "border-sky-500/50 bg-sky-950/30"
                : x.likely === "close" ? "border-amber-500/50 bg-amber-950/30" : "border-emerald-500/40 bg-emerald-950/20"}`}>
              <div className="font-semibold text-slate-100">
                {x.likely === "assigned" ? "🧱" : x.likely === "close" ? "⚖️" : "💵"} {x.title.replace(`${x.ticker} ${x.strike} put: `, "")}
              </div>
              {x.lines.map((l) => <div key={l}>{l}</div>)}
            </div>
          ))}
        </StageCard>
        <StageCard id="stage-calls" icon="🌾" title="Covered calls" act={calls.action}>
          <Big>{calls.working} <span className="text-sm font-semibold text-slate-400">working</span></Big>
          {calls.avg_captured_pct != null && <div>avg {fmt(calls.avg_captured_pct, 0)}% captured</div>}
          {(calls.ready + calls.frost + calls.storm) > 0 && (
            <div className="mt-1 text-amber-200">
              {[calls.ready && `${calls.ready} due`, calls.frost && `${calls.frost} ex-div risk`, calls.storm && `${calls.storm} your call`].filter(Boolean).join(" · ")}
            </div>
          )}
          <div className="mt-1">harvested {money(calls.harvest_this_week || 0)} this week</div>
        </StageCard>
        <StageCard id="stage-blocks" icon="🧱" title="Blocks" act={blocks.action}>
          <Big>{blocks.owned} <span className="text-sm font-semibold text-slate-400">owned</span></Big>
          <div className="mt-0.5 flex flex-wrap gap-1">{Object.entries(blocks.by_fund).map(([t, n]) => (
            <button key={t} type="button" onClick={() => setSheet(t)} aria-label={`${t}: ${n} blocks — see each block`}
                    className="rounded-full border border-slate-600 bg-slate-900 px-2 py-0.5 text-slate-100 hover:border-slate-400">
              {t} {n} ›
            </button>
          ))}</div>
          {blocks.uncovered > 0 && <div className="mt-1 text-amber-200">{blocks.uncovered} without a call</div>}
          {blocks.resting > 0 && <div className="mt-1 text-slate-400">{blocks.resting} resting (left free on purpose)</div>}
        </StageCard>
      </div>
      {sheet && (() => {
        const sb = scoreboard?.blocks || [];
        const info = (scoreboard?.funds || []).find((x) => x.ticker === sheet);
        return <FundSheet f={fundTotals(sheet, sb, info)} onClose={() => setSheet(null)} />;
      })()}
      <div className="text-[11px] text-slate-500">
        {f.actions ? `${f.actions} stage${f.actions > 1 ? "s need" : " needs"} you — tap ⚡ to jump there.` : "Nothing needs you right now — the wheel is turning."}
        {" "}Cards read clockwise with the wheel: cash → puts → blocks → calls → cash.
      </div>
    </div>
  );
}
