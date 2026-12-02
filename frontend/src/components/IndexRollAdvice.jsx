import React from "react";
import { api } from "../api.js";
import { Card, Loading, ErrorState, useApi, money, fmt } from "./ui.jsx";
import { FundLink } from "./FundCard.jsx";

// Step 5 — what the index rulebook WOULD do with each open call (advisory,
// shadow first). Nothing here places an order; the existing autopilot is
// unchanged until these rules are reviewed and graduated.

const ACTION = {
  hold: { label: "Hold", tone: "text-slate-300" },
  roll: { label: "Roll", tone: "text-emerald-300" },
  pause: { label: "Let it go — don't re-write", tone: "text-amber-300" },
  escalate: { label: "Your call", tone: "text-rose-300" },
};
const BRANCH = {
  a_credit: "credit roll",
  b_reserve_debit: "debit paid from the reserve",
  c_escalate: "nothing fits the budget",
};
const BINDING = {
  reserve_share: "this block's share of the reserve",
  payback: "4 weeks of its premium",
  weekly_cap: "this week's 25% limit",
};

function Badge() {
  return (
    <span className="rounded bg-violet-500/15 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-violet-300">
      Advisory · shadow
    </span>
  );
}

function rollText(a) {
  const c = a.choice;
  const cost = c.net >= 0 ? `a ${money(c.net)} credit` : `a ${money(-c.net)} debit`;
  return `${c.strike} strike, ${c.dte} days for ${cost} (${BRANCH[a.branch]}) · earns ~${money(c.extrinsic_per_week)}/wk`;
}

function Leg({ a }) {
  const act = ACTION[a.action] || ACTION.hold;
  const parts = [`Light ${a.light || "?"} → target ${a.light_target}`];
  if (a.floor != null) parts.push(`floor ${a.floor} (cost basis)`);
  if (a.target !== a.light_target) parts.push(`using ${a.target}`);
  if (a.captured_pct != null) parts.push(`${fmt(a.captured_pct, 0)}% captured`);
  parts.push(`time value left $${fmt(a.extrinsic_left_ps, 2)}`);
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-semibold text-slate-100">
          <FundLink ticker={a.ticker} /> {a.strike} call{a.contracts > 1 ? ` ×${a.contracts}` : ""}
          <span className="ml-2 text-xs font-normal text-slate-500">
            {a.expiration} · {a.dte} DTE · stock ${fmt(a.spot, 2)}
          </span>
        </span>
        <span className={`font-semibold ${act.tone}`}>{act.label}</span>
      </div>
      <div className="mt-1 text-xs text-slate-400">{parts.join(" · ")}</div>
      {a.due && (
        <div className="mt-1 text-xs text-slate-300">
          Due: {a.due_reasons.join(", ")}.{a.choice ? ` Best: ${rollText(a)}` : ""}
        </div>
      )}
      <div className="mt-1 text-[11px] text-slate-500">
        Budget {money(a.budget.amount)} — limited by {BINDING[a.budget.binding] || a.budget.binding}
      </div>
      {a.flags.map((f, i) => <div key={i} className="mt-1 text-xs text-amber-300">{f}</div>)}
    </div>
  );
}

function CapCost({ rows }) {
  if (!rows.length) return null;
  return (
    <div className="mt-3 text-xs text-slate-400">
      <div className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">Cap cost by light (shadow)</div>
      {rows.map(([light, g]) => (
        <div key={light}>
          {light}: {g.calls} calls · upside given away {money(g.given_away)} · time value earned {money(g.earned)} ·{" "}
          <span className={g.cap_cost > 0 ? "text-rose-300" : "text-emerald-300"}>
            {g.cap_cost > 0
              ? `calls cost ${money(g.cap_cost)} more than they paid`
              : `calls paid ${money(-g.cap_cost)} more than they cost`}
          </span>
        </div>
      ))}
    </div>
  );
}

export default function IndexRollAdvice() {
  const { data, error, loading, reload } = useApi(() => api.indexRollAdvice(), []);
  const title = "Call management (index rules)";
  if (loading && !data) return <Card title={title}><Loading /></Card>;
  if (error && !data) return <Card title={title}><ErrorState error={error} onRetry={reload} /></Card>;
  const notes = (data.coverage || []).filter((c) => c.note);
  const cap = Object.entries((data.cap_cost && data.cap_cost.by_light) || {});
  const binds = (data.recent_binds || []).slice().reverse().slice(0, 8);
  return (
    <Card title={title} right={<Badge />}>
      <p className="mb-3 text-xs text-slate-400">
        What the index rulebook would do with each open call: strike depth from the light, never below your cost
        basis, rolls paid within the budget (credit first, then the reserve, then your call), the ex-dividend check
        and the coverage rule. Premiums are model estimates. Nothing here trades.
      </p>
      <div className="mb-3 text-xs text-slate-400">
        Reserve {money(data.reserve)} · spent on roll-ups this week {money(data.spent_this_week)} · light {data.light || "?"}
      </div>
      <div className="space-y-2">
        {!data.legs.length && <div className="text-sm text-slate-500">No open calls on deck funds.</div>}
        {data.legs.map((a, i) => <Leg key={i} a={a} />)}
      </div>
      {notes.length > 0 && (
        <div className="mt-3 space-y-1 text-xs text-amber-300">
          {notes.map((c) => (
            <div key={c.ticker}>{c.ticker}: {c.note} (keep {c.suggested_calls} of {c.blocks} covered)</div>
          ))}
        </div>
      )}
      <CapCost rows={cap} />
      {binds.length > 0 && (
        <div className="mt-3 text-xs text-slate-500">
          <div className="mb-1 text-[11px] uppercase tracking-wide">Rule binds (review log)</div>
          {binds.map((b, i) => (
            <div key={i}>
              {b.date} · {b.ticker} {b.strike} · {b.kind === "strike_floor" ? `floor held at ${b.floor}` : "escalated to you"}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
