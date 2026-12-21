import React from "react";
import { money, fmt } from "./ui.jsx";
import { FundLink, useFundCard } from "./FundCard.jsx";

const usd = (x) => (x == null ? "—" : `$${Number(x).toFixed(2)}`);

// Mobile-game pieces for the Freedom screen: the player card, progress rings,
// weekly quests, the badge collection and the unlock celebration. All figures
// come from the server's progression (replayed from the trade log); the only
// thing kept in the browser is "what you've already seen", so a celebration
// plays once per unlock on this device.

export function Ring({ pct, size = 88, stroke = 9, color = "#10b981", children }) {
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const p = Math.max(0, Math.min(100, pct || 0));
  return (
    <div className="relative inline-flex items-center justify-center" style={{ width: size, height: size }}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} stroke="#1e293b" strokeWidth={stroke} fill="none" />
        <circle cx={size / 2} cy={size / 2} r={r} stroke={color} strokeWidth={stroke} fill="none"
                strokeLinecap="round" strokeDasharray={c} strokeDashoffset={c * (1 - p / 100)}
                style={{ transition: "stroke-dashoffset 900ms ease-out" }} />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center text-center">{children}</div>
    </div>
  );
}

export function PlayerCard({ p, freedom, nextBlock, streaks }) {
  const have = nextBlock ? 100 - (nextBlock.shares_to_go ?? 100) : 0;
  const flame = Math.max(streaks?.credit_roll_weeks || 0, 0);
  return (
    <div className="overflow-hidden rounded-2xl border border-emerald-700/40 bg-gradient-to-br from-emerald-900/40 via-slate-900 to-sky-900/30 p-4">
      <div className="flex items-center gap-3">
        <div className="relative flex h-16 w-16 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br from-amber-300 to-amber-600 shadow-lg shadow-amber-900/40">
          <span className="text-2xl font-black text-slate-950">{p.level}</span>
          <span className="absolute -bottom-2 rounded-full bg-slate-950 px-1.5 text-[9px] font-bold uppercase tracking-wide text-amber-300">lvl</span>
        </div>
        <div className="min-w-0 flex-1">
          <div className="truncate text-lg font-bold text-slate-100">{p.title}</div>
          <div className="mt-1 h-3 w-full overflow-hidden rounded-full bg-slate-800">
            <div className="h-full rounded-full bg-gradient-to-r from-amber-400 to-amber-200"
                 style={{ width: `${p.progress_pct}%`, transition: "width 900ms ease-out" }} />
          </div>
          <div className="mt-0.5 text-[11px] text-slate-400">
            {p.xp.toLocaleString()} XP · {(p.next_level_at - p.xp).toLocaleString()} to level {p.level + 1}
          </div>
        </div>
      </div>
      <div className="mt-3 flex flex-wrap gap-2 text-xs">
        <span className="rounded-full bg-slate-950/70 px-2 py-1 text-slate-200">▦ {freedom.blocks_owned} blocks</span>
        <span className="rounded-full bg-slate-950/70 px-2 py-1 text-slate-200">🏅 {p.badges_unlocked}/{p.badges.length} badges</span>
        <span className={`rounded-full px-2 py-1 ${flame ? "bg-orange-500/20 text-orange-200" : "bg-slate-950/70 text-slate-400"}`}>
          🔥 {flame}-week credit streak
        </span>
        <span className="rounded-full bg-slate-950/70 px-2 py-1 text-slate-200">✓ {p.quests_done}/{p.quests.length} quests</span>
        {p.puts && (p.puts.income > 0 || p.puts.assigned > 0) && (
          <span className={`rounded-full px-2 py-1 ${p.puts.working_streak ? "bg-lime-500/15 text-lime-200" : "bg-slate-950/70 text-slate-400"}`}>
            🌱 {money(p.puts.income)} puts{p.puts.assigned ? ` · ${p.puts.assigned} assigned` : ""}{p.puts.working_streak ? ` · ${p.puts.working_streak}-wk streak` : ""}
          </span>
        )}
      </div>
      <div className="mt-4 flex justify-around">
        <div className="text-center">
          <Ring pct={have} color="#38bdf8">
            <span className="text-lg font-bold text-slate-100">{have}</span>
            <span className="text-[9px] text-slate-400">/100</span>
          </Ring>
          <div className="mt-1 text-[11px] text-slate-400">
            Next block{nextBlock?.target ? <> · <FundLink ticker={nextBlock.target} /></> : ""}
          </div>
        </div>
        <div className="text-center">
          <Ring pct={freedom.gauge_pct} color="#10b981">
            <span className="text-lg font-bold text-slate-100">{fmt(freedom.gauge_pct, 0)}%</span>
            <span className="text-[9px] text-slate-400">freedom</span>
          </Ring>
          <div className="mt-1 text-[11px] text-slate-400">{money(freedom.passive)}/mo of {money(freedom.gross_monthly_target)}</div>
        </div>
      </div>
    </div>
  );
}

export function Quests({ quests }) {
  if (!quests.length) return null;
  return (
    <div className="space-y-2">
      {quests.map((q) => (
        <div key={q.id}
             className={`flex items-center gap-3 rounded-xl border p-3 ${q.done ? "border-emerald-700/60 bg-emerald-900/20" : "border-slate-800 bg-slate-950"}`}>
          <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-sm font-bold ${q.done ? "bg-emerald-500 text-slate-950" : "border-2 border-slate-600 text-slate-600"}`}>
            {q.done ? "✓" : ""}
          </span>
          <div className="min-w-0 flex-1">
            <div className={`font-semibold ${q.done ? "text-emerald-200" : "text-slate-100"}`}>{q.title}</div>
            <div className="text-xs text-slate-400">{q.goal}</div>
          </div>
          <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-xs font-semibold text-amber-300">+{q.xp} XP</span>
        </div>
      ))}
      <div className="text-[11px] text-slate-500">Quests reset every Monday. Points only ever reward saving, building and income (calls, puts, dividends) — never selling or trading more.</div>
    </div>
  );
}

export function Badges({ badges }) {
  const groups = [...new Set(badges.map((b) => b.group))];
  return (
    <div className="space-y-3">
      {groups.map((g) => (
        <div key={g}>
          <div className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">{g}</div>
          <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
            {badges.filter((b) => b.group === g).map((b) => (
              <div key={b.id} title={b.name}
                   className={`flex flex-col items-center rounded-xl border p-2 text-center ${b.unlocked ? "border-amber-500/50 bg-amber-500/10" : "border-slate-800 bg-slate-950 opacity-70"}`}>
                <div className={`flex h-10 w-10 items-center justify-center rounded-full text-lg ${b.unlocked ? "bg-gradient-to-br from-amber-300 to-amber-600 text-slate-950" : "bg-slate-800 text-slate-500 grayscale"}`}>
                  {b.unlocked ? b.icon : "🔒"}
                </div>
                <div className={`mt-1 text-[10px] leading-tight ${b.unlocked ? "text-amber-200" : "text-slate-400"}`}>{b.name}</div>
                {!b.unlocked && (
                  <div className="mt-1 h-1 w-full overflow-hidden rounded-full bg-slate-800">
                    <div className="h-full bg-slate-500" style={{ width: `${(b.progress / b.target) * 100}%` }} />
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

// --- The Option Field: weekly calls as crops ----------------------------------------
const PLOT = {
  sprout: { emoji: "🌱", label: "Growing", tone: "border-emerald-800 bg-emerald-950/40" },
  leafy: { emoji: "🌿", label: "Growing", tone: "border-emerald-700 bg-emerald-950/50" },
  grain: { emoji: "🌾", label: "Almost ripe", tone: "border-lime-600 bg-lime-950/40" },
  ready: { emoji: "🌻", label: "Ready to harvest", tone: "border-amber-400 bg-amber-900/30 ring-2 ring-amber-400/40" },
  frost: { emoji: "❄️", label: "Frost warning", tone: "border-sky-400 bg-sky-950/50 ring-2 ring-sky-400/40" },
  storm: { emoji: "⛈️", label: "Storm — your call", tone: "border-rose-500 bg-rose-950/40 ring-2 ring-rose-500/40" },
  resting: { emoji: "🟫", label: "Resting — free to run", tone: "border-stone-700 bg-stone-900/50" },
  letgo: { emoji: "📤", label: "Let it be called", tone: "border-rose-400 bg-rose-950/40 ring-2 ring-rose-400/40" },
  empty: { emoji: "➕", label: "Ready to plant", tone: "border-slate-700 border-dashed bg-slate-950" },
};

// Blocks of one fund in the same state — the same call (strike + expiration), or
// all waiting for the same first call — show as ONE card: the ticket already
// covers every contract of the leg (a roll moves them together; a first call
// sells one per block on one order), so there's nothing to manage per block.
function groupPlots(plots) {
  const out = [];
  const byKey = new Map();
  for (const p of plots) {
    const fc = p.first_call ? `${p.first_call.strike}|${p.first_call.expiration}` : "";
    const key = [p.ticker, p.status, p.strike ?? "", p.expiration ?? "", fc].join("|");
    const g = byKey.get(key);
    if (g) {
      g.blocks.push(p.block);
      g.count += 1;
    } else {
      const ng = { ...p, blocks: [p.block], count: 1 };
      byKey.set(key, ng);
      out.push(ng);
    }
  }
  return out;
}

function blockLabel(g) {
  const b = g.blocks;
  if (b.length === 1) return `${g.ticker} #${b[0]}`;
  const run = b.every((x, i) => i === 0 || x === b[i - 1] + 1);
  return run ? `${g.ticker} #${b[0]}–${b[b.length - 1]}` : `${g.ticker} #${b.join(", ")}`;
}

export function OptionField({ field, onRoll, onPlant }) {
  if (!field?.plots?.length) {
    return <div className="text-sm text-slate-500">Your field opens with your first block — each block is a plot for one call.</div>;
  }
  return (
    <div>
      <div className="mb-3 flex flex-wrap gap-2 text-xs">
        <span className="rounded-full bg-emerald-500/15 px-2 py-1 font-semibold text-emerald-200">
          🧺 This week's harvest {money(field.harvest_this_week)}
        </span>
        <span className={`rounded-full px-2 py-1 ${field.harvest_streak_weeks ? "bg-orange-500/20 text-orange-200" : "bg-slate-800 text-slate-400"}`}>
          🔥 {field.harvest_streak_weeks}-week harvest streak
        </span>
        {field.counts?.ready ? <span className="rounded-full bg-amber-500/20 px-2 py-1 text-amber-200">🌻 {field.counts.ready} ready</span> : null}
        {field.counts?.frost ? <span className="rounded-full bg-sky-500/20 px-2 py-1 text-sky-200">❄️ {field.counts.frost} frost</span> : null}
        {field.counts?.storm ? <span className="rounded-full bg-rose-500/20 px-2 py-1 text-rose-200">⛈️ {field.counts.storm} storm</span> : null}
        {field.counts?.letgo ? <span className="rounded-full bg-rose-500/20 px-2 py-1 text-rose-200">📤 {field.counts.letgo} let go</span> : null}
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
        {groupPlots(field.plots).map((p) => {
          const k = PLOT[p.status] || PLOT.empty;
          const hasCall = p.strike != null;
          const act = () => (hasCall ? onRoll?.("roll", p.ticker, p) : p.status === "empty" ? onPlant?.(p.ticker, p) : null);
          const tip = [k.label, ...(p.reasons || []), ...(p.flags || [])].join(" — ");
          return (
            <button key={`${p.ticker}-${p.block}`} type="button" onClick={act} title={tip}
                    disabled={p.status === "resting"}
                    className={`relative flex flex-col items-center rounded-xl border-2 p-2 text-center transition hover:brightness-125 disabled:cursor-default disabled:hover:brightness-100 ${k.tone}`}>
              <span className="absolute left-1.5 top-1 text-[10px] font-semibold text-slate-400">{blockLabel(p)}</span>
              {p.count > 1 && (
                <span className="absolute right-1.5 top-1 rounded-full bg-white/10 px-1.5 text-[10px] font-bold text-slate-200">
                  ×{p.count}
                </span>
              )}
              <span className={`mt-3 text-3xl leading-none ${p.status === "ready" ? "motion-safe:animate-bounce" : ""}`}>{k.emoji}</span>
              <span className="mt-1 text-[11px] font-semibold text-slate-200">{k.label}</span>
              {hasCall ? (
                <>
                  <span className="text-[10px] text-slate-400">{p.count > 1 ? `${p.count} × ` : ""}{p.strike} call · {p.dte ?? "?"}d left</span>
                  <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                    <div className="h-full bg-emerald-400" style={{ width: `${Math.min(100, p.captured_pct || 0)}%` }} />
                  </div>
                  <span className="mt-0.5 text-[10px] text-slate-400">{money(p.grown * p.count)} of {money(p.crop_value * p.count)} grown</span>
                  {p.extrinsic_left_ps != null && (
                    <span className="text-[10px] text-slate-400">
                      {p.intrinsic_ps > 0 ? `🛡 ${usd(p.intrinsic_ps)} intrinsic · ` : ""}⏳ {usd(p.extrinsic_left_ps)} time left
                    </span>
                  )}
                  {p.status === "letgo" && p.if_called != null && (
                    <span className="mt-0.5 text-[10px] font-semibold text-rose-200">
                      red · if called {p.if_called < 0 ? "−" : "+"}{usd(Math.abs(p.if_called))}/sh · cash → next non-red fund
                    </span>
                  )}
                  {p.exdiv_ahead && p.status !== "frost" && (
                    <span className="mt-0.5 text-[10px] font-semibold text-sky-300">❄️ ex-div {p.exdiv_ahead.slice(5)} ahead</span>
                  )}
                </>
              ) : p.first_call ? (
                <>
                  <span className="text-[10px] font-semibold text-emerald-300">
                    Plant: {p.count > 1 ? `${p.count} × ` : ""}{p.first_call.strike} call · {p.first_call.expiration.slice(5)}
                  </span>
                  <span className="text-[10px] text-slate-400">≈ {money(p.first_call.premium_total * p.count)} (model){p.count > 1 ? " · one order" : ""}</span>
                  {p.first_call.premium_per_share != null && (
                    <span className="text-[10px] text-slate-400">
                      🛡 {usd(p.first_call.intrinsic_per_share)} intrinsic · ⏳ {usd(p.first_call.extrinsic_per_share)} time · cushion to {usd(p.first_call.protects_to)}
                    </span>
                  )}
                  {p.first_call.ex_dividend_risk && (
                    <span className="text-[10px] text-sky-300">❄️ ex-div {p.first_call.ex_dividend_risk.ex_date.slice(5)} inside — could be called away</span>
                  )}
                  {p.first_call.below_cost && (
                    <span className="text-[10px] text-rose-300">
                      🔴 ITM below your ${Number(p.first_call.adjusted_basis).toFixed(2)} cost · cushions to ${Number(p.first_call.below_cost.protects_to).toFixed(2)} · if called {p.first_call.below_cost.if_called_per_share < 0 ? "−" : "+"}${Math.abs(p.first_call.below_cost.if_called_per_share).toFixed(2)}/sh
                    </span>
                  )}
                  {p.first_call.floor_binds && (
                    <span className="text-[10px] text-amber-300">raised to your basis ${Number(p.first_call.adjusted_basis).toFixed(2)}</span>
                  )}
                </>
              ) : (
                <span className="text-[10px] text-slate-500">
                  {p.status === "resting" ? "strong uptrend — let it run" : "no call yet · tap to plant"}
                </span>
              )}
            </button>
          );
        })}
      </div>
      <div className="mt-2 text-[11px] text-slate-500">
        Each block is a plot; its call is the crop, growing as its time value is captured. Blocks of one fund in the
        same state share one card (×3 = three blocks): one tap manages them all, on one order. 🌻 means the index
        rules say it's due to roll. Resting plots are left free on purpose. Tapping only opens a ticket; nothing
        trades until you confirm.
      </div>
    </div>
  );
}

// --- Board path: the Rat Race -> Freedom track --------------------------------------
const SPACE_TONE = {
  blue: "bg-sky-500 text-slate-950 border-sky-300",
  purple: "bg-violet-500 text-white border-violet-300",
  green: "bg-emerald-500 text-slate-950 border-emerald-300",
  amber: "bg-amber-500 text-slate-950 border-amber-300",
  cyan: "bg-cyan-500 text-slate-950 border-cyan-300",
  rose: "bg-rose-500 text-white border-rose-300",
  slate: "bg-slate-500 text-white border-slate-300",
};

function useBoardCols() {
  const query = "(min-width: 640px)";
  const get = () => (typeof window !== "undefined" && window.matchMedia?.(query).matches ? 10 : 5);
  const [cols, setCols] = React.useState(get);
  React.useEffect(() => {
    const mq = window.matchMedia?.(query);
    if (!mq) return undefined;
    const on = () => setCols(get());
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return cols;
}

const SPECIAL = {
  payday: { icon: "💵", name: "Payday" },
  dividend: { icon: "🪙", name: "Dividend bonus" },
};
const SPECIAL_STATUS = {
  collected: "collected",
  missed: "missed — no paycheck/dividend in the window",
  in_play: "land here with the money in the window to collect",
  ahead: "ahead",
};

function SpecialIcons({ specials }) {
  if (!specials?.length) return null;
  return (
    <span className="absolute -bottom-1.5 -left-1 z-10 flex gap-0.5">
      {specials.map((x) => (
        <span key={x.kind}
              className={`relative flex h-5 w-5 items-center justify-center rounded-full border text-[11px] leading-none ${
                x.status === "collected" ? "border-emerald-300 bg-slate-950"
                  : x.status === "missed" ? "border-slate-700 bg-slate-950 opacity-40 grayscale"
                    : "border-amber-300/70 bg-slate-950"}`}>
          {SPECIAL[x.kind]?.icon}
          {x.status === "collected" && (
            <span className="absolute -right-1 -top-1 flex h-3 w-3 items-center justify-center rounded-full bg-emerald-400 text-[8px] font-black text-slate-950">✓</span>
          )}
        </span>
      ))}
    </span>
  );
}

function Space({ s, level }) {
  const openFund = useFundCard();
  const flag = s.milestones?.length ? s.milestones[s.milestones.length - 1] : null;
  const title = [
    `Block ${s.index}${s.ticker ? ` · ${s.ticker}` : ""}`,
    s.kind === "owned" ? `completed ${s.date || ""}` : s.kind === "current" ? `${s.progress}/100 shares` : "ahead",
    s.passive_after != null ? `~$${Math.round(s.passive_after).toLocaleString()}/mo after it` : "",
    ...(s.milestones || []).map((m) => `${m.name} reached here`),
    ...(s.specials || []).map((x) => `${SPECIAL[x.kind]?.name} +${x.xp} XP: ${SPECIAL_STATUS[x.status]}`),
    s.via_put ? "🌱 a cash-secured put delivered this block" : "",
    s.put_contracts ? `🌱 ${s.put_contracts} put contract${s.put_contracts > 1 ? "s" : ""} working toward it` : "",
  ].filter(Boolean).join(" — ");
  const special = s.specials?.length ? s.specials[s.specials.length - 1].kind : null;
  let cls;
  if (s.kind === "owned") cls = SPACE_TONE[s.color] || SPACE_TONE.slate;
  else if (s.kind === "current") cls = "bg-slate-900 text-slate-100 border-amber-400";
  else if (special === "dividend") cls = "bg-amber-950/40 text-amber-200/70 border-amber-600/60 border-dashed";
  else if (special === "payday") cls = "bg-emerald-950/40 text-emerald-200/70 border-emerald-700/60 border-dashed";
  else cls = "bg-slate-950 text-slate-600 border-slate-800 border-dashed";
  // A filled (or filling) space opens its fund's card.
  const tap = s.ticker && (s.kind === "owned" || s.kind === "current") ? () => openFund(s.ticker) : null;
  return (
    <div title={title}
         role={tap ? "button" : undefined} tabIndex={tap ? 0 : undefined}
         onClick={tap || undefined}
         onKeyDown={tap ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); tap(); } } : undefined}
         style={s.justFilled && s.kind === "owned" ? { animation: "cfm-fill 600ms ease-out" } : undefined}
         className={`relative flex aspect-square min-w-0 flex-col items-center justify-center rounded-lg border-2 text-center transition-colors duration-300 ${tap ? "cursor-pointer" : ""} ${cls}`}>
      {s.kind === "current" && (
        <div className="absolute inset-x-0 bottom-0 rounded-b-md bg-amber-400/30"
             style={{ height: `${s.progress || 0}%` }} />
      )}
      {s.kind === "current" ? (
        <span className="relative z-10 flex h-7 w-7 items-center justify-center rounded-full bg-gradient-to-br from-amber-300 to-amber-600 text-xs font-black text-slate-950 shadow-lg shadow-amber-900/60 ring-2 ring-amber-200 motion-safe:animate-bounce">
          {level}
        </span>
      ) : (
        <span className={`text-[10px] font-bold leading-none ${s.kind === "owned" ? "" : "opacity-80"}`}>
          {s.kind === "owned" ? (s.ticker || "").slice(0, 4) : s.index}
        </span>
      )}
      {flag && (
        <span className="absolute -right-1 -top-2 z-10 text-base drop-shadow" aria-label={`${flag.name} milestone`}>
          {flag.name === "Freedom" ? "🏁" : "🚩"}
        </span>
      )}
      <SpecialIcons specials={s.specials} />
      {(s.via_put || s.put_contracts) && (
        <span className="absolute -bottom-1.5 -right-1 z-10 flex h-5 min-w-5 items-center justify-center rounded-full border border-lime-300/80 bg-slate-950 px-0.5 text-[11px] leading-none"
              aria-label={s.via_put ? "delivered by a put" : `${s.put_contracts} put contracts working`}>
          🌱{s.put_contracts > 1 ? <span className="text-[9px] font-bold text-lime-200">{s.put_contracts}</span> : null}
        </span>
      )}
    </div>
  );
}

// Token hop: when blocks were completed since this device last saw the board, the
// token walks forward one space at a time and each finished block pops into its
// color. Only "where the token was last seen" lives in the browser (a per-viewer
// convenience); the first visit just records it. Skipped under reduced motion.
const HOP_MS = 550;

function boardSeenKey(account) {
  return `cfm-board-seen:${account || "primary"}`;
}

function useTokenHop(owned, account) {
  const [shown, setShown] = React.useState(owned);
  const [gain, setGain] = React.useState(0);
  React.useEffect(() => {
    let prev = null;
    try {
      const raw = localStorage.getItem(boardSeenKey(account));
      prev = raw == null ? null : Number(raw);
    } catch { /* storage unavailable: no animation */ }
    try { localStorage.setItem(boardSeenKey(account), String(owned)); } catch { /* ignore */ }
    const reduce = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (prev == null || !(owned > prev) || reduce) {
      setShown(owned);
      return undefined;
    }
    setShown(prev);
    setGain(owned - prev);
    let cur = prev;
    const id = setInterval(() => {
      cur += 1;
      setShown(cur);
      if (cur >= owned) clearInterval(id);
    }, HOP_MS);
    const done = setTimeout(() => setGain(0), HOP_MS * (owned - prev) + 3500);
    return () => { clearInterval(id); clearTimeout(done); };
  }, [owned, account]);
  return { shown, gain, animating: shown < owned };
}

export function BoardPath({ board, level, account }) {
  const cols = useBoardCols();
  const { shown, gain } = useTokenHop(board?.owned ?? 0, account);
  if (!board || !board.spaces?.length) return null;
  // While the token walks, blocks it hasn't reached yet still look like road ahead;
  // each newly completed block pops as the token passes it.
  const animating = shown < board.owned;
  const spaces = board.spaces.map((s) => {
    const fresh = gain > 0 && s.index > board.owned - gain && s.index <= board.owned;
    if (!animating) return fresh ? { ...s, justFilled: true } : s;
    if (s.index <= shown) return { ...s, justFilled: fresh };
    if (s.index === shown + 1) return { ...s, kind: "current", progress: s.kind === "owned" ? 100 : (s.progress || 0) };
    return { ...s, kind: "future" };
  });
  const rows = [];
  for (let i = 0; i < spaces.length; i += cols) rows.push(spaces.slice(i, i + cols));
  const flags = board.spaces.flatMap((s) => (s.milestones || []).map((m) => ({ ...m, index: s.index })));
  return (
    <div className="mx-auto max-w-3xl">
      <style>{`@keyframes cfm-fill { 0% { transform: scale(0.5); opacity: 0.2 } 60% { transform: scale(1.12) }
        100% { transform: scale(1); opacity: 1 } }
        @keyframes cfm-rise { 0% { transform: translateY(6px); opacity: 0 } 15% { opacity: 1 }
        85% { opacity: 1 } 100% { transform: translateY(-6px); opacity: 0 } }`}</style>
      <div className="mb-2 flex items-center gap-2 text-sm">
        <span className="rounded-full bg-slate-800 px-2 py-1 font-semibold text-slate-300">🐀 Rat Race</span>
        {gain > 0 && (
          <span className="rounded-full bg-amber-400 px-2 py-0.5 text-xs font-black text-slate-950"
                style={{ animation: "cfm-rise 4s ease-out forwards" }}>
            +{gain} block{gain > 1 ? "s" : ""}!
          </span>
        )}
        <span className="text-xs text-slate-500">
          {board.owned} of {board.total} spaces · you're on block {Math.min(board.owned + 1, board.total)}
        </span>
      </div>
      <div className="space-y-1.5">
        {rows.map((row, r) => {
          const reversed = r % 2 === 1;
          const cells = reversed ? [...row].reverse() : row;
          const pad = cols - row.length;
          return (
            <div key={r} className="grid gap-1.5" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}>
              {reversed && Array.from({ length: pad }, (_, k) => <div key={`p${k}`} />)}
              {cells.map((s) => <Space key={s.index} s={s} level={level} />)}
            </div>
          );
        })}
      </div>
      <div className={`mt-2 flex ${rows.length % 2 === 0 ? "justify-start" : "justify-end"}`}>
        <span className="rounded-full bg-gradient-to-r from-emerald-500 to-cyan-500 px-3 py-1 text-sm font-bold text-slate-950">
          🏝 Freedom
        </span>
      </div>
      {flags.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-400">
          {flags.map((f) => (
            <span key={f.name}>{f.name === "Freedom" ? "🏁" : "🚩"} {f.name} (${Math.round(f.monthly).toLocaleString()}/mo) at block {f.index}</span>
          ))}
        </div>
      )}
      {board.special_rules && (() => {
        const r = board.special_rules;
        const all = board.spaces.flatMap((s) => s.specials || []);
        const got = (k) => all.filter((x) => x.kind === k && x.status === "collected").length;
        const done = (k) => all.filter((x) => x.kind === k && (x.status === "collected" || x.status === "missed")).length;
        return (
          <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2">
            <div className="rounded-lg border border-emerald-800/60 bg-emerald-950/30 p-2 text-slate-300">
              <span className="text-base">💵</span> <b>Payday space</b> — every {r.payday_every}rd block.
              {" "}+{r.payday_xp} XP when a paycheck (logged within {r.payday_window_days} days) helped build it.
              <div className="mt-0.5 text-slate-500">Collected {got("payday")} of {done("payday")} so far</div>
            </div>
            <div className="rounded-lg border border-amber-700/60 bg-amber-950/30 p-2 text-slate-300">
              <span className="text-base">🪙</span> <b>Dividend bonus</b> — every {r.dividend_every}th block.
              {" "}+{r.dividend_xp} XP when an index fund paid you a dividend in the {r.dividend_window_days} days before it.
              <div className="mt-0.5 text-slate-500">Collected {got("dividend")} of {done("dividend")} so far</div>
            </div>
            <div className="rounded-lg border border-lime-800/60 bg-lime-950/20 p-2 text-slate-300 sm:col-span-2">
              <span className="text-base">🌱</span> <b>Put-built block</b> — a cash-secured put that was assigned
              delivered the shares (+100 XP), paid down by its premium. On your current space, 🌱 shows puts
              working toward it.
              <div className="mt-0.5 text-slate-500">{board.via_put || 0} block{board.via_put === 1 ? "" : "s"} built by puts so far</div>
            </div>
          </div>
        );
      })()}
      <div className="mt-1 text-[11px] text-slate-500">
        Each space is one 100-share block. Spaces ahead assume {board.target || "your next-block fund"} at today's
        conservative income per block{board.truncated ? ` (showing the first ${board.total})` : ""}.
      </div>
    </div>
  );
}

// --- Celebration ------------------------------------------------------------------
const COLORS = ["#fbbf24", "#34d399", "#38bdf8", "#f472b6", "#a78bfa", "#fb923c"];

function seenKey(account) {
  return `cfm-game-seen:${account || "primary"}`;
}

function readSeen(account) {
  try {
    return JSON.parse(localStorage.getItem(seenKey(account)) || "null");
  } catch {
    return null;
  }
}

function writeSeen(account, v) {
  try {
    localStorage.setItem(seenKey(account), JSON.stringify(v));
  } catch { /* private window etc. — just celebrate again next time */ }
}

// What's new since this device last saw the screen: a level-up and newly
// unlocked badges. The first visit just records the baseline (no confetti for
// history you already had).
export function useUnlocks(p, account) {
  const [news, setNews] = React.useState(null);
  React.useEffect(() => {
    if (!p) return;
    const unlocked = p.badges.filter((b) => b.unlocked).map((b) => b.id);
    const seen = readSeen(account);
    if (seen) {
      const fresh = p.badges.filter((b) => b.unlocked && !seen.badges.includes(b.id));
      const levelUp = p.level > (seen.level || 1);
      if (fresh.length || levelUp) setNews({ level: levelUp ? p.level : null, title: p.title, badges: fresh });
    }
    writeSeen(account, { level: p.level, badges: unlocked });
  }, [p, account]);
  return [news, () => setNews(null)];
}

export function Celebration({ news, onClose }) {
  const pieces = React.useMemo(() => Array.from({ length: 60 }, (_, i) => ({
    left: Math.random() * 100, delay: Math.random() * 0.8, dur: 2.2 + Math.random() * 1.6,
    color: COLORS[i % COLORS.length], rot: Math.random() * 360, size: 6 + Math.random() * 6,
  })), []);
  React.useEffect(() => {
    if (!news) return undefined;
    const t = setTimeout(onClose, 6000);
    return () => clearTimeout(t);
  }, [news, onClose]);
  if (!news) return null;
  return (
    <div className="pointer-events-none fixed inset-0 z-50 overflow-hidden" aria-live="polite">
      <style>{`@keyframes cfm-fall { 0% { transform: translateY(-10vh) rotate(0deg); opacity: 1 }
        100% { transform: translateY(105vh) rotate(720deg); opacity: 0.9 } }
        @keyframes cfm-pop { 0% { transform: scale(0.6); opacity: 0 } 60% { transform: scale(1.06); opacity: 1 }
        100% { transform: scale(1) } }
        @media (prefers-reduced-motion: reduce) { .cfm-confetti { display: none } }`}</style>
      {pieces.map((c, i) => (
        <span key={i} className="cfm-confetti absolute top-0 block rounded-sm"
              style={{ left: `${c.left}%`, width: c.size, height: c.size * 0.6, background: c.color,
                       transform: `rotate(${c.rot}deg)`,
                       animation: `cfm-fall ${c.dur}s ${c.delay}s ease-in forwards` }} />
      ))}
      <div className="pointer-events-auto absolute inset-x-4 top-24 mx-auto max-w-sm rounded-2xl border border-amber-400/60 bg-slate-900/95 p-5 text-center shadow-2xl"
           style={{ animation: "cfm-pop 500ms ease-out" }}>
        {news.level && (
          <>
            <div className="text-xs uppercase tracking-widest text-amber-300">Level up!</div>
            <div className="text-4xl font-black text-slate-100">Level {news.level}</div>
            <div className="text-sm text-slate-300">{news.title}</div>
          </>
        )}
        {news.badges.length > 0 && (
          <div className={news.level ? "mt-3" : ""}>
            <div className="text-xs uppercase tracking-widest text-amber-300">
              {news.heading || `Badge${news.badges.length > 1 ? "s" : ""} unlocked`}
            </div>
            {news.badges.map((b) => (
              <div key={b.id} className="mt-1 text-base font-semibold text-slate-100">{b.icon} {b.name}</div>
            ))}
          </div>
        )}
        <button type="button" onClick={onClose}
                className="mt-4 rounded-full bg-amber-400 px-4 py-1.5 text-sm font-bold text-slate-950 hover:bg-amber-300">
          Nice!
        </button>
      </div>
    </div>
  );
}
