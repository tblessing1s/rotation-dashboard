import React from "react";
import { api, getActiveAccount } from "../api.js";
import { Card, Loading, ErrorState, useApi, money, fmt } from "./ui.jsx";
import { PlayerCard, Quests, Badges, Celebration, useUnlocks, BoardPath, OptionField } from "./GameBits.jsx";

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

function DecisionCards({ cards, onOpenTicket, onRoll, onNavigate }) {
  if (!cards.length) {
    return <div className="text-sm text-slate-500">Nothing needs you right now. The dashboard is watching.</div>;
  }
  const go = (cta) => {
    if (!cta) return;
    if (cta.type === "ticket") onOpenTicket?.(cta.ticker);
    else if (cta.type === "roll") onRoll?.("roll", cta.ticker);
    else if (cta.type === "tab") onNavigate?.(cta.tab);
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
                <div className="mt-1 text-xs text-slate-400">{c.body}</div>
                {c.cta && (
                  <button type="button" onClick={() => go(c.cta)}
                          className="mt-2 rounded border border-slate-600 px-2 py-1 text-xs text-slate-200 hover:bg-slate-800">
                    {c.cta.label}
                  </button>
                )}
              </div>
            </div>
          </div>
        );
      })}
    </div>
  );
}

function NextBlock({ nb }) {
  if (!nb) return <div className="text-sm text-slate-500">Add funds on the Fund Deck to see your next block.</div>;
  const have = 100 - (nb.shares_to_go ?? 100);
  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="text-xl font-bold text-slate-100">{nb.target}</span>
        <span className="text-xs uppercase tracking-wide text-slate-500">{nb.stage}{nb.suggested ? " · suggested" : ""}</span>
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
          <span>{b.blocks} × {b.ticker} block{b.blocks > 1 ? "s" : ""}</span>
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
            <span className="font-semibold text-slate-100">{b.ticker}</span>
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
      <div className="overflow-x-auto">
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

export default function FreedomGame({ onOpenTicket, onAction, onNavigate }) {
  const { data, error, loading, reload } = useApi(() => api.indexGame(), []);
  const [showMore, setShowMore] = React.useState(false);
  const [news, clearNews] = useUnlocks(data?.progression, getActiveAccount());
  const turnRef = React.useRef(null);
  if (loading && !data) return <Loading label="Setting up the board…" />;
  if (error && !data) return <ErrorState error={error} onRetry={reload} />;
  const g = data;
  const legacy = g.strategy_mode !== "INDEX_ACCUMULATION";
  const av = g.secondary?.account_value;

  return (
    <div className="space-y-4 pb-20 sm:pb-0">
      {legacy && (
        <div className="rounded-xl border border-amber-700/60 bg-amber-500/10 p-3 text-sm text-amber-200">
          This account is in single-stock mode. Switch to <b>Index accumulation</b> in Settings → Trading to play
          for real — the numbers below still show where your index blocks stand.
        </div>
      )}
      <Celebration news={news} onClose={clearNews} />
      {g.progression && (
        <PlayerCard p={g.progression} freedom={g.freedom} nextBlock={g.next_block}
                    streaks={g.achievements?.streaks} />
      )}
      {g.board?.spaces?.length > 0 && (
        <Card title="The board — Rat Race to Freedom">
          <BoardPath board={g.board} level={g.progression?.level ?? 1} account={getActiveAccount()} />
        </Card>
      )}
      {g.field && (
        <Card title="The Option Field — your weekly calls">
          <OptionField field={g.field} onRoll={onAction} onPlant={onOpenTicket} />
        </Card>
      )}
      {g.progression?.quests?.length > 0 && (
        <Card title="This week's quests" right={
          <span className="text-xs text-slate-500">{g.progression.quests_done}/{g.progression.quests.length} done</span>
        }>
          <Quests quests={g.progression.quests} />
        </Card>
      )}
      <Card title="Freedom">
        <Gauge f={g.freedom} />
      </Card>

      <div ref={turnRef} />
      <Card title="Your turn" right={<span className="text-xs text-slate-500">{g.cards.length} card{g.cards.length === 1 ? "" : "s"}</span>}>
        <DecisionCards cards={g.cards} onOpenTicket={onOpenTicket} onRoll={onAction} onNavigate={onNavigate} />
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Next block"><NextBlock nb={g.next_block} /></Card>
        <Card title="Financial statement"><Statement s={g.statement} /></Card>
      </div>

      <Card title="Your blocks"><BlockCards cards={g.block_cards} /></Card>

      {(g.deals.length > 0 || g.doodads.length > 0) && (
        <div className="grid gap-4 lg:grid-cols-2">
          {g.deals.length > 0 && (
            <Card title="Deals">
              {g.deals.map((d) => <div key={d.ticker} className="text-sm text-emerald-300">{d.text}</div>)}
            </Card>
          )}
          {g.doodads.length > 0 && (
            <Card title="Doodads">
              {g.doodads.slice().reverse().map((d) => (
                <div key={d.id} className="text-sm text-slate-300">
                  {d.date} · {money(d.amount)}{d.note ? ` · ${d.note}` : ""}
                  {d.pushed_back_days != null && (
                    <span className="text-xs text-slate-500"> — pushed the next block back ~{d.pushed_back_days} days</span>
                  )}
                </div>
              ))}
            </Card>
          )}
        </div>
      )}

      <Card title="Income statement"><IncomeTable income={g.income} /></Card>
      {g.progression?.badges?.length > 0 && (
        <Card title="Badges" right={
          <span className="text-xs text-slate-500">{g.progression.badges_unlocked}/{g.progression.badges.length} collected</span>
        }>
          <Badges badges={g.progression.badges} />
        </Card>
      )}
      <Card title="Achievements"><Achievements a={g.achievements} /></Card>

      <Card title="More" right={
        <button type="button" onClick={() => setShowMore((v) => !v)} className="text-xs text-slate-400 underline">
          {showMore ? "Hide" : "Show"}
        </button>
      }>
        {showMore ? (
          <div className="grid gap-2 text-sm text-slate-300 sm:grid-cols-2">
            <div>Account value: <span className="text-slate-100">{av ? money(av.total) : "—"}</span></div>
            <div>Market light: <span className="text-slate-100">{g.secondary?.light || "?"}</span></div>
            <div>Roll-up reserve: <span className="text-slate-100">{money(g.reserve?.balance)}</span>
              <span className="text-xs text-slate-500"> (exposure {money(g.reserve?.exposure)})</span></div>
            <div>Cash above the reserve: <span className="text-slate-100">{money(g.spendable_cash)}</span></div>
            <div>Weekly inflow: <span className="text-slate-100">{money(g.weekly_inflow?.average)}/wk</span></div>
            {g.other_holdings?.length > 0 && (
              <div className="sm:col-span-2 text-xs text-slate-500">
                Other holdings (not index blocks): {g.other_holdings.map((o) => `${o.ticker} (${o.shares})`).join(", ")}
              </div>
            )}
          </div>
        ) : <div className="text-xs text-slate-500">Account value, market light, reserve and cash.</div>}
      </Card>
      {g.cards.length > 0 && (
        <button type="button"
                onClick={() => turnRef.current?.scrollIntoView({ behavior: "smooth", block: "start" })}
                className="fixed bottom-4 right-4 z-40 rounded-full bg-emerald-500 px-4 py-3 text-sm font-bold text-slate-950 shadow-xl shadow-emerald-900/50 sm:hidden">
          Your turn · {g.cards.length}
        </button>
      )}
    </div>
  );
}
