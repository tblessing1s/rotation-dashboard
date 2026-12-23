import React from "react";
import { api, getActiveAccount } from "../api.js";
import { Card, Loading, ErrorState, useApi, money, fmt } from "./ui.jsx";
import { PlayerCard, Quests, Badges, Celebration, useUnlocks, BoardPath, OptionField } from "./GameBits.jsx";
import ForecastScene from "./ForecastScene.jsx";
import FlywheelStages from "./FlywheelStages.jsx";
import CallTicket from "./CallTicket.jsx";

// Field plots a tap rolls (or plants) right from the Farm.
const ONE_TAP = new Set(["ready", "frost"]);
import SchwabSync from "./SchwabSync.jsx";
import DepositCards from "./DepositCards.jsx";
import FundDeck from "./FundDeck.jsx";
import IndexRollAdvice from "./IndexRollAdvice.jsx";
import IndexShadow from "./IndexShadow.jsx";
import { FundCardProvider, FundLink } from "./FundCard.jsx";
import CspPanel from "./CspPanel.jsx";
import CallAutoRoll from "./CallAutoRoll.jsx";
import PremiumChart from "./PremiumChart.jsx";
import Scoreboard from "./Scoreboard.jsx";
import FeedingPlan from "./FeedingPlan.jsx";

// The Cashflow game (index accumulation, Step 7). Blocks are how you get out of
// the Rat Race: this screen shows how far along you are, what each block pays,
// and the decisions waiting for you this week. Cards only OPEN an existing flow
// (the order ticket, a roll on Positions, the Fund Deck) — nothing here trades.

const KIND = {
  roll: { icon: "↻", tone: "border-sky-700/70" },
  accumulate: { icon: "+", tone: "border-emerald-700/70" },
  bonus: { icon: "🎁", tone: "border-amber-400/80" },
  deal: { icon: "%", tone: "border-emerald-700/70" },
  swap: { icon: "⇄", tone: "border-violet-700/70" },
  light: { icon: "●", tone: "border-amber-700/70" },
  celebrate: { icon: "★", tone: "border-amber-500/70" },
  csp: { icon: "🌱", tone: "border-emerald-500/70" },
  recap: { icon: "🗞️", tone: "border-sky-500/70" },
  expiry: { icon: "📅", tone: "border-amber-400/70" },
};

function Gauge({ f }) {
  const target = f.gross_monthly_target || 0;
  const max = Math.max(target, f.quit_safe || 0) * 1.08 || 1;
  const pos = (v) => `${Math.min(100, Math.max(0, (v / max) * 100))}%`;
  const marks = [
    { v: f.half_nut, label: "Half-nut", sub: money(f.half_nut) },
    { v: target, label: "Freedom", sub: money(target), strong: true },
    { v: f.quit_safe, label: "Quit-safe", sub: money(f.quit_safe) },
  ].filter((m) => m.v).sort((a, b) => a.v - b.v);
  // Two lines close together (your freedom number vs quit-safe, say) would print
  // their labels on top of each other: alternate the crowded one above the bar.
  marks.forEach((m, i) => {
    const prev = marks[i - 1];
    m.above = !!prev && !prev.above && (m.v - prev.v) / max < 0.12;
  });
  return (
    <div>
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <div className="text-[11px] uppercase tracking-wide text-slate-500">Passive income (conservative)</div>
          <div className="text-3xl font-bold text-emerald-300">{money(f.passive)}<span className="text-base text-slate-400">/mo</span></div>
        </div>
        <div className="text-right">
          <div className="text-[11px] uppercase tracking-wide text-slate-500">Blocks to freedom</div>
          <div className="text-3xl font-bold text-slate-100">
            {f.blocks_owned}
            <span className="text-base font-normal text-slate-400"> of {f.blocks_needed ?? "?"}</span>
          </div>
        </div>
      </div>
      <div className={`relative mb-12 h-4 rounded-full bg-slate-800 ${marks.some((m) => m.above) ? "mt-10" : "mt-4"}`}>
        <div className="h-4 rounded-full bg-emerald-500" style={{ width: pos(f.passive || 0) }} />
        {marks.map((m) => (
          <div key={m.label} className="absolute top-0 h-4" style={{ left: pos(m.v) }}>
            <div className={`h-6 w-0.5 -translate-y-1 ${m.strong ? "bg-white" : "bg-slate-400"}`} />
            <div className={`absolute left-1/2 -translate-x-1/2 whitespace-nowrap text-center text-[10px] text-slate-400 ${m.above ? "bottom-6" : "top-6"}`}>
              <div className={m.strong ? "font-semibold text-slate-100" : ""}>{m.label}</div>
              <div>{m.sub}</div>
            </div>
          </div>
        ))}
      </div>
      <div className="text-xs text-slate-400">
        {fmt(f.gauge_pct, 1)}% of your freedom number ({money(f.target_annual_after_tax)}/yr after tax ≈{" "}
        {money(f.gross_monthly_target)}/mo before tax at {fmt(f.tax_rate_pct, 0)}%).
        {f.gap_monthly > 0 ? ` ${money(f.gap_monthly)}/mo to go.` : " You're there."}
      </div>
    </div>
  );
}

function DecisionCards({ cards, onOpenTicket, onRoll, onNavigate, onScene, onAdopt, onCalledAway }) {
  const [busy, setBusy] = React.useState(null);
  const [err, setErr] = React.useState(null);
  if (!cards.length) {
    return <div className="text-sm text-slate-500">Nothing needs you right now. The dashboard is watching.</div>;
  }
  const go = (cta) => {
    if (!cta) return;
    if (cta.type === "ticket") onOpenTicket?.(cta.ticker);
    else if (cta.type === "roll") onRoll?.("roll", cta.ticker);
    else if (cta.type === "tab") onNavigate?.(cta.tab);
    else if (cta.type === "scene") {
      onScene?.(cta.scene);
    } else if (cta.type === "called_away") {
      setBusy(cta.diff_id); setErr(null);
      Promise.resolve(onCalledAway?.(cta.diff_id, cta.ticker))
        .catch((e) => setErr(e.message)).finally(() => setBusy(null));
    } else if (cta.type === "adopt_assignment") {
      setBusy(cta.transaction_id); setErr(null);
      Promise.resolve(onAdopt?.(cta.transaction_id, cta.ticker))
        .catch((e) => setErr(e.message)).finally(() => setBusy(null));
    }
  };
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      {cards.map((c) => {
        const k = KIND[c.kind] || KIND.light;
        return (
          <div key={c.id} className={`rounded-lg border ${k.tone} bg-slate-950 p-3`}>
            <div className="flex items-start gap-2">
              <span className="mt-0.5 text-lg leading-none text-slate-300">{k.icon}</span>
              <div className="min-w-0 flex-1">
                <div className="font-semibold text-slate-100">
                  {c.title}
                  {c.urgent && <span className="ml-2 rounded bg-rose-500/20 px-1.5 text-[10px] uppercase text-rose-300">urgent</span>}
                </div>
                {c.lines ? (
                  <ul className="mt-1 space-y-0.5 text-xs text-slate-300">{c.lines.map((l) => <li key={l}>{l}</li>)}</ul>
                ) : <div className="mt-1 text-xs text-slate-400">{c.body}</div>}
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  {c.cta && (
                    <button type="button" onClick={() => go(c.cta)} disabled={!!busy && (busy === c.cta.transaction_id || busy === c.cta.diff_id)}
                            className="rounded border border-slate-600 px-2 py-1 text-xs text-slate-200 hover:bg-slate-800">
                      {c.cta.label}
                    </button>
                  )}
                  {c.cta?.ticker && (
                    <FundLink ticker={c.cta.ticker} className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 no-underline">
                      🃏 {c.cta.ticker} card
                    </FundLink>
                  )}
                </div>
              </div>
            </div>
          </div>
        );
      })}
      {err && <div className="text-sm text-rose-300 sm:col-span-2">{err}</div>}
    </div>
  );
}

function NextBlock({ nb }) {
  if (!nb) return <div className="text-sm text-slate-500">Add funds on the Fund Deck to see your next block.</div>;
  const have = 100 - (nb.shares_to_go ?? 100);
  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="text-xl font-bold text-slate-100"><FundLink ticker={nb.target} /></span>
        <span className="text-xs uppercase tracking-wide text-slate-500">{nb.stage === "chosen" ? "⭐ your pick" : nb.stage}{nb.suggested ? " · suggested" : ""}</span>
      </div>
      <div className="mt-2 h-3 w-full overflow-hidden rounded-full bg-slate-800">
        <div className="h-full bg-sky-500" style={{ width: `${have}%` }} />
      </div>
      <div className="mt-1 text-sm text-slate-300">
        {have}/100 shares · {money(nb.dollars_to_go)} to go
        {nb.eta_weeks != null ? ` · ~${fmt(nb.eta_weeks, 1)} weeks at your paycheck pace` : ""}
      </div>
      {nb.eta_weeks_with_bonuses != null && (
        <div className="text-xs text-amber-300">🎁 ~{fmt(nb.eta_weeks_with_bonuses, 1)} weeks counting your yearly bonuses (planned)</div>
      )}
      <div className="mt-1 text-xs text-slate-500">{nb.reason}{nb.runner_up ? ` Runner-up: ${nb.runner_up}.` : ""}</div>
    </div>
  );
}

function Statement({ s }) {
  const rows = [
    ["Call income", s.calls_monthly],
    ["Put income (CSPs, 8-wk avg)", s.puts_monthly || 0],
    ["Dividends", s.dividends_monthly],
  ];
  return (
    <div className="text-sm">
      <div className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">Income (per month, conservative)</div>
      {rows.map(([l, v]) => (
        <div key={l} className="flex justify-between py-0.5 text-slate-300"><span>{l}</span><span>{money(v)}</span></div>
      ))}
      <div className="flex justify-between border-t border-slate-800 py-0.5 font-semibold text-slate-100">
        <span>Passive income</span><span>{money(s.passive_monthly)}</span>
      </div>
      <div className="flex justify-between py-0.5 text-slate-400"><span>Freedom target (pre-tax)</span><span>{money(s.target_monthly)}</span></div>
      <div className="flex justify-between py-0.5 text-slate-400"><span>Gap</span><span>{money(s.gap_monthly)}</span></div>
      <div className="mt-2 mb-1 text-[11px] uppercase tracking-wide text-slate-500">Assets</div>
      {s.blocks.length ? s.blocks.map((b) => (
        <div key={b.ticker} className="flex justify-between py-0.5 text-slate-300">
          <span>{b.blocks} × <FundLink ticker={b.ticker} /> block{b.blocks > 1 ? "s" : ""}</span>
          <span>{money(b.monthly_per_block)}/mo each</span>
        </div>
      )) : <div className="text-slate-500">No blocks yet — your first one is the starter.</div>}
    </div>
  );
}

function BlockCards({ cards }) {
  if (!cards.length) return <div className="text-sm text-slate-500">Blocks appear here as you complete them.</div>;
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
      {cards.map((b) => (
        <div key={`${b.ticker}-${b.block}`} className="rounded-lg border border-slate-800 bg-slate-950 p-2 text-xs">
          <div className="flex justify-between">
            <span className="font-semibold text-slate-100"><FundLink ticker={b.ticker} /></span>
            <span className="text-slate-500">#{b.block}</span>
          </div>
          <div className="mt-1 text-base font-semibold text-emerald-300">{money(b.monthly)}<span className="text-[10px] text-slate-500">/mo</span></div>
          <div className="text-slate-400">{b.call ? `Call ${b.call.strike} · ${b.call.expiration || "?"}` : "No call on it"}</div>
          <div className="text-[10px] text-slate-600">cost basis {b.cost_basis != null ? `$${fmt(b.cost_basis, 2)}` : "—"}</div>
        </div>
      ))}
    </div>
  );
}

function IncomeTable({ income }) {
  const [period, setPeriod] = React.useState("months");
  const rows = income[period] || [];
  return (
    <div>
      <div className="mb-2 flex gap-1">
        {["weeks", "months"].map((p) => (
          <button key={p} type="button" onClick={() => setPeriod(p)}
                  className={`rounded border px-2 py-1 text-xs ${period === p ? "border-slate-400 bg-slate-700 text-slate-100" : "border-slate-700 text-slate-400"}`}>
            {p === "weeks" ? "Weekly" : "Monthly"}
          </button>
        ))}
      </div>
      {/* Phones: one stacked row per period (every figure, no sideways scroll). */}
      <div className="divide-y divide-slate-800 sm:hidden">
        {rows.map((r) => (
          <div key={r.period} className="py-2 text-[12px] text-slate-300">
            <div className="flex items-baseline justify-between">
              <span className="font-semibold text-slate-200">{r.period}</span>
              <span className="text-sm font-black text-slate-100">{money(r.income)}</span>
            </div>
            <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-slate-400">
              <span>Calls {money(r.calls)}</span>
              <span>Dividends {money(r.dividends)}</span>
              <span>Yield on cost {r.yield_on_cost_pct == null ? "—" : `${fmt(r.yield_on_cost_pct, 1)}%`}</span>
              <span>on value {r.yield_on_value_pct == null ? "—" : `${fmt(r.yield_on_value_pct, 1)}%`}</span>
              <span className="text-slate-500">Added {money(r.contributions)}</span>
            </div>
          </div>
        ))}
      </div>
      <div className="hidden sm:block">
        <table className="w-full text-sm">
          <thead className="text-left text-[11px] uppercase tracking-wide text-slate-500">
            <tr>
              <th className="py-1 pr-3">{period === "weeks" ? "Week" : "Month"}</th>
              <th className="py-1 pr-3 text-right">Calls</th>
              <th className="py-1 pr-3 text-right">Dividends</th>
              <th className="py-1 pr-3 text-right">Income</th>
              <th className="py-1 pr-3 text-right">Yield on cost</th>
              <th className="py-1 pr-3 text-right">Yield on value</th>
              <th className="py-1 text-right">Added</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.period} className="border-t border-slate-800 text-slate-300">
                <td className="py-1 pr-3">{r.period}</td>
                <td className="py-1 pr-3 text-right">{money(r.calls)}</td>
                <td className="py-1 pr-3 text-right">{money(r.dividends)}</td>
                <td className="py-1 pr-3 text-right font-semibold text-slate-100">{money(r.income)}</td>
                <td className="py-1 pr-3 text-right">{r.yield_on_cost_pct == null ? "—" : `${fmt(r.yield_on_cost_pct, 1)}%`}</td>
                <td className="py-1 pr-3 text-right">{r.yield_on_value_pct == null ? "—" : `${fmt(r.yield_on_value_pct, 1)}%`}</td>
                <td className="py-1 text-right text-slate-500">{money(r.contributions)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-1 text-[11px] text-slate-500">
        Yields are annualized. "Added" is your contributions — shown, never counted as income.
      </div>
    </div>
  );
}

function Achievements({ a }) {
  const st = a.streaks || {};
  const rr = a.rat_race || {};
  return (
    <div className="text-sm">
      <div className="mb-2 grid grid-cols-3 gap-2 text-center">
        <div className="rounded bg-slate-950 p-2">
          <div className="text-lg font-semibold text-slate-100">{st.credit_roll_weeks ?? 0}</div>
          <div className="text-[10px] text-slate-500">weeks of credit rolls</div>
        </div>
        <div className="rounded bg-slate-950 p-2">
          <div className="text-lg font-semibold text-slate-100">{st.no_reserve_draw_weeks ?? 0}</div>
          <div className="text-[10px] text-slate-500">weeks without using the reserve</div>
        </div>
        <div className="rounded bg-slate-950 p-2">
          <div className="text-lg font-semibold text-slate-100">{rr.run ?? 0}/{rr.needed ?? 3}</div>
          <div className="text-[10px] text-slate-500">months at freedom (Rat Race)</div>
        </div>
      </div>
      {a.achievements.length ? (
        <div className="space-y-1">
          {a.achievements.slice().reverse().map((x) => (
            <div key={x.id} className="flex justify-between gap-2">
              <span><span className="text-amber-300">★</span> <span className="text-slate-100">{x.title}</span>
                <span className="text-xs text-slate-500"> — {x.detail}</span></span>
              <span className="shrink-0 text-xs text-slate-500">{x.date}</span>
            </div>
          ))}
        </div>
      ) : <div className="text-slate-500">Your first block unlocks the first achievement.</div>}
    </div>
  );
}

const SCENES = [
  { id: "board", icon: "🗺️", label: "Board", bg: "from-indigo-950 via-slate-950 to-slate-950" },
  { id: "deck", icon: "🃏", label: "Deck", bg: "from-sky-950 via-slate-950 to-slate-950" },
  { id: "farm", icon: "🌾", label: "Farm", bg: "from-emerald-950 via-slate-950 to-slate-950" },
  { id: "quests", icon: "🎯", label: "Quests", bg: "from-violet-950 via-slate-950 to-slate-950" },
  { id: "trophies", icon: "🏅", label: "Trophies", bg: "from-amber-950 via-slate-950 to-slate-950" },
  { id: "future", icon: "🔮", label: "Future", bg: "from-fuchsia-950 via-slate-950 to-slate-950" },
  { id: "bank", icon: "🏦", label: "Bank", bg: "from-slate-900 via-slate-950 to-slate-950" },
];
const SCENE_KEY = "cfm-game-scene";

function readScene() {
  try { return localStorage.getItem(SCENE_KEY) || "board"; } catch { return "board"; }
}

// The heads-up display: who you are, how far along, and the inbox of decisions.
function Hud({ g, onInbox, onOpenDashboard, onOpenDayTrader, lean, accountSwitcher }) {
  const p = g.progression || {};
  const flame = g.achievements?.streaks?.credit_roll_weeks || 0;
  const todo = g.cards.length + (g.deposits?.length || 0);
  return (
    <div className="px-3 pb-1.5 pt-[max(0.5rem,env(safe-area-inset-top))]">
      <div className="flex items-center gap-2">
        <div className="relative flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-amber-300 to-amber-600 shadow-lg shadow-amber-900/40">
          <span className="text-lg font-black text-slate-950">{p.level ?? 1}</span>
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline justify-between gap-2">
            <span className="truncate text-sm font-bold text-slate-100">{p.title || "Player"}</span>
            <span className="shrink-0 text-[10px] text-slate-400">{(p.xp ?? 0).toLocaleString()} XP</span>
          </div>
          <div className="mt-1 h-2 w-full overflow-hidden rounded-full bg-slate-800">
            <div className="h-full rounded-full bg-gradient-to-r from-amber-400 to-amber-200"
                 style={{ width: `${p.progress_pct ?? 0}%`, transition: "width 900ms ease-out" }} />
          </div>
        </div>
        <button type="button" onClick={onInbox} aria-label={`Your turn: ${todo} decisions`}
                className={`relative flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-xl ${todo ? "bg-emerald-500/20" : "bg-slate-800"}`}>
          📬
          {todo > 0 && (
            <span className="absolute -right-1 -top-1 flex h-5 min-w-5 items-center justify-center rounded-full bg-rose-500 px-1 text-[11px] font-black text-white motion-safe:animate-pulse">
              {todo}
            </span>
          )}
        </button>
        <button type="button" onClick={onOpenDashboard} aria-label={lean ? "Open settings" : "Open the dashboard"}
                title={lean ? "Settings" : "Dashboard"}
                className="flex h-11 shrink-0 flex-col items-center justify-center rounded-xl bg-slate-800 px-2 text-slate-200">
          <span className="text-lg leading-none">{lean ? "⚙️" : "📊"}</span>
          <span className="text-[9px] font-semibold text-slate-400">{lean ? "Settings" : "Dashboard"}</span>
        </button>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
        {accountSwitcher}
        <span className="shrink-0 rounded-full bg-emerald-500/15 px-2 py-0.5 font-semibold text-emerald-200">💰 {money(g.freedom?.passive)}/mo</span>
        <span className="shrink-0 rounded-full bg-sky-500/15 px-2 py-0.5 text-sky-200">▦ {g.freedom?.blocks_owned ?? 0} of {g.freedom?.blocks_needed ?? "?"} blocks</span>
        <span className="shrink-0 rounded-full bg-white/5 px-2 py-0.5 text-slate-200">◎ {fmt(g.freedom?.gauge_pct, 0)}% free</span>
        <span className={`shrink-0 rounded-full px-2 py-0.5 ${flame ? "bg-orange-500/20 text-orange-200" : "bg-white/5 text-slate-400"}`}>🔥 {flame}</span>
        <span className="shrink-0 rounded-full bg-white/5 px-2 py-0.5 text-slate-200">🏅 {p.badges_unlocked ?? 0}</span>
        <button type="button" onClick={onOpenDayTrader}
                className="ml-auto shrink-0 rounded-full border border-cyan-400/50 bg-cyan-500/15 px-3 py-1 font-semibold text-cyan-100">
          🎮 Day Trader →
        </button>
      </div>
    </div>
  );
}

function SceneTitle({ icon, title, sub }) {
  return (
    <div className="mb-3">
      <div className="text-xl font-black tracking-tight text-slate-100">{icon} {title}</div>
      {sub && <div className="text-xs text-slate-400">{sub}</div>}
    </div>
  );
}

function Panel({ title, right, children, id }) {
  return (
    <div id={id} className="scroll-mt-48 rounded-2xl border border-white/10 bg-slate-900/70 p-3 shadow-lg shadow-black/30">
      {(title || right) && (
        <div className="mb-2 flex items-center justify-between">
          {title && <div className="text-sm font-bold text-slate-200">{title}</div>}
          {right}
        </div>
      )}
      {children}
    </div>
  );
}

function TurnSheet({ open, onClose, children, count }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-[60] flex items-end justify-center bg-black/60 sm:items-center" onClick={onClose}>
      <div className="max-h-[85vh] w-full max-w-2xl overflow-y-auto rounded-t-3xl border border-white/10 bg-slate-900 p-4 shadow-2xl sm:rounded-3xl"
           onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <div className="mx-auto mb-3 h-1.5 w-12 rounded-full bg-slate-700 sm:hidden" />
        <div className="mb-3 flex items-center justify-between">
          <div className="text-lg font-black text-slate-100">📬 Your turn {count ? `· ${count}` : ""}</div>
          <button type="button" onClick={onClose} className="rounded-full bg-slate-800 px-3 py-1 text-sm text-slate-300">Close</button>
        </div>
        {children}
      </div>
    </div>
  );
}

export default function FreedomGame({ onOpenTicket, onAction, onNavigate, onOpenDashboard, onOpenDayTrader, banner,
                                     lean = false, accountSwitcher = null }) {
  const { data, error, loading, reload } = useApi(() => api.indexGame(), []);
  const [news, clearNews] = useUnlocks(data?.progression, getActiveAccount());
  const [scene, setSceneState] = React.useState(readScene);
  const [inbox, setInbox] = React.useState(false);
  const [callReq, setCallReq] = React.useState(null);
  const setScene = (id) => {
    setSceneState(id);
    try { localStorage.setItem(SCENE_KEY, id); } catch { /* ignore */ }
    if (typeof window !== "undefined") window.scrollTo?.({ top: 0, behavior: "smooth" });
  };
  // Another screen (a deep link, an alert) can ask for a scene, e.g. the Deck.
  React.useEffect(() => {
    const onScene = (e) => { if (SCENES.some((x) => x.id === e.detail?.scene)) setSceneState(e.detail.scene); };
    window.addEventListener("cfm-game-scene", onScene);
    return () => window.removeEventListener("cfm-game-scene", onScene);
  }, []);
  // Keep the board fresh. An auto-roll (or any fill the server books on its own)
  // happens with no click here, and this screen only read the book when it opened.
  // So re-read every minute while it's visible, and the moment you come back to it.
  React.useEffect(() => {
    let last = Date.now();
    let inFlight = false;          // never stack a refresh on one that hasn't come back yet
    const refresh = async () => {
      if (inFlight) return;
      inFlight = true; last = Date.now();
      try { await reload(); } finally { inFlight = false; }
    };
    const tick = setInterval(() => { if (document.visibilityState === "visible") refresh(); }, 60000);
    const onVisible = () => { if (document.visibilityState === "visible" && Date.now() - last > 20000) refresh(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => { clearInterval(tick); document.removeEventListener("visibilitychange", onVisible); };
  }, [reload]);
  if (loading && !data) return <Loading label="Setting up the board…" />;
  if (error && !data) return <ErrorState error={error} onRetry={reload} />;
  const g = data;
  const legacy = g.strategy_mode !== "INDEX_ACCUMULATION";
  const av = g.secondary?.account_value;
  const sc = SCENES.find((x) => x.id === scene) || SCENES[0];
  // Card buttons leave the game for the real screen (ticket, Positions, Fund Deck).
  const leave = (fn) => (...args) => { setInbox(false); fn?.(...args); };

  const scenes = {
    board: (
      <div className="space-y-3">
        <SceneTitle icon="🗺️" title="Rat Race → Freedom"
                    sub={`Block ${Math.min((g.board?.owned ?? 0) + 1, g.board?.total ?? 1)} of ${g.board?.total ?? "?"} — every block moves your token one space.`} />
        <Panel><BoardPath board={g.board} level={g.progression?.level ?? 1} account={getActiveAccount()} /></Panel>
        <div className="grid gap-3 sm:grid-cols-2">
          <Panel title="Next block"><NextBlock nb={g.next_block} /></Panel>
          <Panel title="Freedom"><Gauge f={g.freedom} /></Panel>
        </div>
      </div>
    ),
    farm: (
      <div className="space-y-3">
        <SceneTitle icon="🌾" title="The Farm"
                    sub="Where you act: the scoreboard, what's at each stage of the flywheel, then the puts and the calls." />
        <Panel title="🏁 Flywheel scoreboard">
          <Scoreboard s={g.scoreboard} />
          {g.scoreboard?.weekly && <div className="mt-2"><PremiumChart weeks={g.scoreboard.weekly} /></div>}
        </Panel>
        <Panel title="🛞 Your flywheel"
               right={g.flywheel?.actions ? <span className="rounded-full bg-amber-400 px-2 py-0.5 text-[11px] font-bold text-slate-950">{g.flywheel.actions} to do</span> : null}>
          <FlywheelStages f={g.flywheel} stage={g.csp?.stage} fund={g.csp?.fund} scoreboard={g.scoreboard} />
        </Panel>
        {g.feeding && (
          <Panel title="🍽 Feeding plan — where the next dollar goes">
            <FeedingPlan plan={g.feeding} onChanged={reload} />
          </Panel>
        )}
        <Panel id="farm-seedbed" title="🌱 Seed bed — cash → a put">
          <CspPanel onOpenTicket={leave(onOpenTicket)} onChanged={reload} onFirstCall={(ticker) => setCallReq({ kind: "first", ticker })} />
        </Panel>
        <Panel id="farm-field" title="🌾 The Option Field — blocks & covered calls">
          <CallAutoRoll />
          <OptionField field={g.field}
                       onRoll={(action, ticker, p) => (ONE_TAP.has(p?.status)
                         ? setCallReq({ kind: "roll", ticker, strike: p.strike, expiration: p.expiration })
                         : leave(onAction)(action, ticker))}
                       onPlant={(ticker) => setCallReq({ kind: "first", ticker })} />
          <div className="mt-2 text-[11px] text-slate-500">Tap a 🌻 ready or ❄️ frost plot to roll it, or an empty plot to plant its first call — one tap, you confirm, and the fill logs itself.</div>
        </Panel>
      </div>
    ),
    quests: (
      <div className="space-y-3">
        <SceneTitle icon="🎯" title="This week's quests"
                    sub={`${g.progression?.quests_done ?? 0} of ${g.progression?.quests?.length ?? 0} done · resets Monday`} />
        <Panel><Quests quests={g.progression?.quests || []} /></Panel>
        <Panel title="Streaks & the Rat Race"><Achievements a={{ ...g.achievements, achievements: [] }} /></Panel>
      </div>
    ),
    trophies: (
      <div className="space-y-3">
        <SceneTitle icon="🏅" title="Trophy room"
                    sub={`${g.progression?.badges_unlocked ?? 0} of ${g.progression?.badges?.length ?? 0} badges · level ${g.progression?.level ?? 1} ${g.progression?.title || ""}`} />
        <Panel title="Badges"><Badges badges={g.progression?.badges || []} /></Panel>
        <Panel title="Achievements"><Achievements a={g.achievements} /></Panel>
      </div>
    ),
    future: <ForecastScene />,
    deck: (
      <div className="space-y-3">
        <SceneTitle icon="🃏" title="The Fund Deck" sub="Every fund's card: what a block costs and what it pays." />
        <FundDeck />
        <IndexRollAdvice />
        <IndexShadow />
      </div>
    ),
    bank: (
      <div className="space-y-3">
        <SceneTitle icon="🏦" title="The bank" sub="The real numbers behind the game." />
        <SchwabSync onNavigate={leave(onNavigate)} />
        <Panel title="Freedom"><Gauge f={g.freedom} /></Panel>
        <div className="grid gap-3 lg:grid-cols-2">
          <Panel title="Financial statement"><Statement s={g.statement} /></Panel>
          <Panel title="Next block"><NextBlock nb={g.next_block} /></Panel>
        </div>
        <Panel title="Your blocks"><BlockCards cards={g.block_cards} /></Panel>
        <Panel title="Income statement"><IncomeTable income={g.income} /></Panel>
        {g.deals.length > 0 && (
          <Panel title="Deals">
            {g.deals.map((d) => (
              <div key={d.ticker} className="text-sm text-emerald-300">
                {d.text} <FundLink ticker={d.ticker} className="ml-1 text-xs text-slate-300">🃏 {d.ticker} card</FundLink>
              </div>
            ))}
          </Panel>
        )}
        {g.doodads.length > 0 && (
          <Panel title="Doodads">
            {g.doodads.slice().reverse().map((d) => (
              <div key={d.id} className="text-sm text-slate-300">
                {d.date} · {money(d.amount)}{d.note ? ` · ${d.note}` : ""}
                {d.pushed_back_days != null && (
                  <span className="text-xs text-slate-500"> — pushed the next block back ~{d.pushed_back_days} days</span>
                )}
              </div>
            ))}
          </Panel>
        )}
        <Panel title="Account">
          <div className="grid gap-2 text-sm text-slate-300 sm:grid-cols-2">
            <div>Account value: <span className="text-slate-100">{av ? money(av.total) : "—"}</span></div>
            <div>Market light: <span className="text-slate-100">{g.secondary?.light || "?"}</span></div>
            <div>Roll-up reserve: <span className="text-slate-100">{money(g.reserve?.balance)}</span>
              <span className="text-xs text-slate-500"> (exposure {money(g.reserve?.exposure)})</span></div>
            <div>Cash above the reserve: <span className="text-slate-100">{money(g.spendable_cash)}</span></div>
            <div>Weekly pace: <span className="text-slate-100">{money(g.weekly_inflow?.average)}/wk</span></div>
            {g.other_holdings?.length > 0 && (
              <div className="text-xs text-slate-500 sm:col-span-2">
                Other holdings (not index blocks): {g.other_holdings.map((o) => `${o.ticker} (${o.shares})`).join(", ")}
              </div>
            )}
          </div>
        </Panel>
      </div>
    ),
  };

  const shell = (
    <div className={`flex min-h-screen flex-col bg-gradient-to-b ${sc.bg}`}>
      <header className="sticky top-0 z-40 border-b border-white/10 bg-slate-950/90 backdrop-blur">
        <div className="mx-auto max-w-5xl">
          <Hud g={g} onInbox={() => setInbox(true)} onOpenDashboard={onOpenDashboard} onOpenDayTrader={onOpenDayTrader}
               lean={lean} accountSwitcher={accountSwitcher} />
          <nav aria-label="Freedom" className="px-2 pb-1.5">
            <div className="flex justify-between gap-1">
              {SCENES.map((x) => (
                <button key={x.id} type="button" onClick={() => setScene(x.id)} aria-current={x.id === sc.id ? "page" : undefined}
                        className={`relative flex flex-1 flex-col items-center rounded-xl py-1 text-[11px] font-semibold transition ${x.id === sc.id ? "bg-white/10 text-slate-100" : "text-slate-500 hover:text-slate-300"}`}>
                  <span className={`text-xl leading-none ${x.id === sc.id ? "scale-110" : "grayscale-[60%]"}`}>{x.icon}</span>
                  <span className="mt-0.5">{x.label}</span>
                  {x.id === "farm" && g.field?.counts?.ready ? (
                    <span className="absolute right-[30%] top-1 h-2.5 w-2.5 rounded-full bg-amber-400 ring-2 ring-slate-950" />
                  ) : null}
                </button>
              ))}
            </div>
          </nav>
        </div>
      </header>
      <main className="mx-auto w-full max-w-5xl flex-1 px-3 pb-[max(2rem,env(safe-area-inset-bottom))] pt-3">
        {banner}
        {legacy && (
          <div className="mb-3 rounded-xl border border-amber-700/60 bg-amber-500/10 p-3 text-sm text-amber-200">
            This account is in single-stock mode. Switch to <b>Index accumulation</b> in Settings → Trading to play
            for real — the numbers still show where your index blocks stand.
          </div>
        )}
        {scenes[sc.id]}
        {callReq && (
          <CallTicket req={callReq} onClose={() => setCallReq(null)} onDone={reload}
                      onFullTicket={() => {
                        const r = callReq;
                        setCallReq(null);
                        if (r.kind === "roll") leave(onAction)("roll", r.ticker);
                        else leave(onOpenTicket)(r.ticker);
                      }} />
        )}
      </main>
    </div>
  );

  return (
    <FundCardProvider onOpenDeck={() => setScene("deck")} onChosen={reload}>
      <Celebration news={news} onClose={clearNews} />
      {shell}
      <TurnSheet open={inbox} onClose={() => setInbox(false)} count={g.cards.length + (g.deposits?.length || 0)}>
        <DepositCards deposits={g.deposits} onChanged={reload} />
        {(g.cards.length > 0 || !g.deposits?.length) && (
          <DecisionCards cards={g.cards} onOpenTicket={leave(onOpenTicket)} onRoll={leave(onAction)}
                         onNavigate={leave(onNavigate)} onScene={(id) => { setInbox(false); setScene(id); }}
                         onAdopt={async (tid, ticker) => { await api.adoptCspAssignment(tid); reload(); if (ticker) setCallReq({ kind: "first", ticker }); }}
                         onCalledAway={async (diffId) => { await api.recordCalledAway(diffId); reload(); }} />
        )}
      </TurnSheet>
    </FundCardProvider>
  );
}
