import React from "react";
import { api } from "../api.js";
import { Card, Loading, ErrorState, useApi, money, fmt } from "./ui.jsx";
import IndexLedger from "./IndexLedger.jsx";
import FundLight from "./FundLight.jsx";
import WheelReady from "./WheelReady.jsx";

// Fund deck — "title deed" cards for the index funds Travis is choosing between.
// READ-ONLY: nothing here places an order or feeds a decision. Every income figure
// is a MODEL estimate (Black-Scholes at trailing realized vol from daily bars), the
// "typical" figure is a MEDIAN, and only the call's extrinsic counts as income.

export const SET_TONE = {
  blue: { band: "bg-sky-600", ring: "border-sky-700/60", text: "text-sky-300" },
  purple: { band: "bg-violet-600", ring: "border-violet-700/60", text: "text-violet-300" },
  green: { band: "bg-emerald-600", ring: "border-emerald-700/60", text: "text-emerald-300" },
  amber: { band: "bg-amber-600", ring: "border-amber-700/60", text: "text-amber-300" },
  cyan: { band: "bg-cyan-600", ring: "border-cyan-700/60", text: "text-cyan-300" },
  rose: { band: "bg-rose-600", ring: "border-rose-700/60", text: "text-rose-300" },
  slate: { band: "bg-slate-600", ring: "border-slate-600/60", text: "text-slate-300" },
};

const ROLE_LABEL = {
  core: "Core · liquid options",
  clone: "Cheaper · same index",
  partner: "Tax partner · different index",
  dividend: "Dividend",
  international: "International",
  other: "Other",
};

export const DEPTH_LABEL = { green: "Green · OTM", yellow: "Yellow · near the money", red: "Red · ITM" };
export const DEPTH_TONE = {
  green: "bg-emerald-500/20 text-emerald-200 border-emerald-600",
  yellow: "bg-amber-500/20 text-amber-200 border-amber-600",
  red: "bg-rose-500/20 text-rose-200 border-rose-600",
};
export const CADENCE_LABEL = { weekly: "Weekly", biweekly: "Bi-weekly", monthly: "Monthly" };

const box = "rounded border border-slate-700 bg-slate-900/60 px-2 py-1 text-sm text-slate-200";
const inp = `w-full ${box}`;

function cash(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  return "$" + Number(n).toLocaleString(undefined, { maximumFractionDigits: 0 });
}

export function Toggle({ options, value, onChange, labels, tones }) {
  return (
    <div className="flex flex-wrap gap-1">
      {options.map((o) => (
        <button
          key={o}
          type="button"
          onClick={() => onChange(o)}
          className={`rounded border px-2 py-1 text-xs ${
            value === o
              ? (tones && tones[o]) || "border-slate-400 bg-slate-700 text-slate-100"
              : "border-slate-700 bg-slate-900 text-slate-400 hover:text-slate-200"
          }`}
        >
          {labels[o] || o}
        </button>
      ))}
    </div>
  );
}

function Row({ label, value, sub }) {
  return (
    <div className="flex items-baseline justify-between gap-2 py-0.5">
      <span className="text-slate-400">{label}</span>
      <span className="text-right text-slate-100">
        {value}
        {sub && <span className="ml-1 text-[11px] text-slate-500">{sub}</span>}
      </span>
    </div>
  );
}

function Section({ title, children }) {
  return (
    <div className="border-t border-slate-800 px-3 py-2">
      <div className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">{title}</div>
      {children}
    </div>
  );
}

// "Make this my next block": the operator's pick (index_allocation.chosen_fund)
// wins over the automatic choice until they switch back. Advisory — it only
// names where the next shares go; nothing is bought without a tap.
export function PickBar({ ticker, chosen, onChoose }) {
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  if (!onChoose) return null;
  const mine = chosen === ticker;
  const go = async (t) => {
    setBusy(true); setErr(null);
    try { await onChoose(t); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  return (
    <div className={`flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs ${mine ? "bg-amber-500/10" : "bg-slate-900/60"}`}>
      {mine ? (
        <>
          <span className="font-semibold text-amber-200">⭐ Your next block — new shares go here</span>
          <button type="button" disabled={busy} onClick={() => go("")}
                  className="rounded-full border border-slate-600 px-2.5 py-1 text-slate-300 disabled:opacity-50">
            Back to automatic
          </button>
        </>
      ) : (
        <>
          <span className="text-slate-400">{chosen ? `Your pick is ${chosen}` : "Next block is picked automatically"}</span>
          <button type="button" disabled={busy} onClick={() => go(ticker)}
                  className="rounded-full bg-amber-400 px-3 py-1 font-bold text-slate-950 disabled:opacity-50">
            ⭐ Make this my next block
          </button>
        </>
      )}
      {err && <span className="w-full text-rose-300">{err}</span>}
    </div>
  );
}

export function Deed({ deed, tone, depth, cadence, chosen, onChoose, wheel }) {
  const head = (
    <div className={`${tone.band} flex items-center justify-between px-3 py-2`}>
      <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-lg font-bold tracking-wide text-white">{deed.ticker}</span>
        {deed.role && <span className="text-[11px] text-white/80">{ROLE_LABEL[deed.role] || deed.role}</span>}
        <FundLight light={deed.light} putLight={deed.put_light} detail />
        <WheelReady wheel={wheel} />
      </span>
      {deed.blocks_owned > 0 && (
        <span className="rounded bg-black/30 px-2 py-0.5 text-xs text-white">
          You own {deed.blocks_owned} block{deed.blocks_owned === 1 ? "" : "s"}
        </span>
      )}
    </div>
  );
  if (!deed.data_ok) {
    return (
      <div className={`overflow-hidden rounded-lg border ${tone.ring} bg-slate-950`}>
        {head}
        <PickBar ticker={deed.ticker} chosen={chosen} onChoose={onChoose} />
        <div className="px-3 py-4 text-sm text-slate-400">
          {deed.why || "No data yet"} — loading in the background. Check back shortly.
        </div>
      </div>
    );
  }
  // A fund without weeklies can only sell its shortest real cycle (monthly):
  // the card uses that cycle — its premium spread across its weeks — whatever
  // cadence is toggled.
  const avail = deed.available_cadences || Object.keys(CADENCE_LABEL);
  const eff = avail.includes(cadence) ? cadence : (deed.min_cadence || "monthly");
  const r = (deed.rent?.[depth] || {})[eff] || {};
  const allCad = deed.rent?.[depth] || {};
  const w = r.windows_wk_pct || {};
  const perWk = (p) => (p === null || p === undefined ? null : (p / 100) * deed.block_price);
  const weeklies = deed.weeklies === true ? "Yes"
    : deed.weeklies === false ? "No (monthly only)"
      : deed.weeklies_known ? "Unknown — counted as monthly" : "checking… (counted as monthly)";
  return (
    <div className={`overflow-hidden rounded-lg border ${tone.ring} bg-slate-950 text-sm`}>
      {head}
      <PickBar ticker={deed.ticker} chosen={chosen} onChoose={onChoose} />
      <Section title="Block price (100 shares)">
        <Row label="Now" value={cash(deed.block_price)} sub={`@ $${fmt(deed.price, 2)}`} />
        {deed.buy_price && (
          <Row label={<span className="text-sky-300">Recommended buy price</span>}
               value={<span className="text-sky-200">${Number(deed.buy_price.price).toFixed(2)}</span>}
               sub={`${deed.buy_price.basis} · ${fmt(deed.buy_price.discount_pct, 1)}% under today`} />
        )}
        <Row
          label="30-day avg"
          value={cash(deed.block_price_30d_avg)}
          sub={deed.deal_pct === null ? null
            : deed.deal_pct > 0 ? `${fmt(deed.deal_pct, 1)}% off` : `${fmt(-deed.deal_pct, 1)}% above`}
        />
      </Section>
      <Section title={`Rent per block · ${DEPTH_LABEL[depth]}`}>
        {Object.keys(CADENCE_LABEL).map((c) => {
          const x = allCad[c] || {};
          if (!avail.includes(c)) {
            return (
              <Row key={c} label={<span className="text-slate-600">Calls · {CADENCE_LABEL[c]}</span>}
                   value={<span className="text-xs text-slate-600">not offered</span>} />
            );
          }
          const perCall = x.calls_per_cycle != null && x.weeks_per_cycle > 1
            ? `${cash(x.calls_per_cycle)}/call ÷ ${fmt(x.weeks_per_cycle, 0)} = ` : "";
          return (
            <Row
              key={c}
              label={<span className={c === eff ? "font-semibold text-slate-200" : ""}>Calls · {CADENCE_LABEL[c]}</span>}
              value={x.calls_per_block_month === null || x.calls_per_block_month === undefined
                ? "—" : `${cash(x.calls_per_block_month)}/mo`}
              sub={x.calls_per_block_week === null || x.calls_per_block_week === undefined
                ? null : `${perCall}${cash(x.calls_per_block_week)}/wk`}
            />
          );
        })}
        {eff !== cadence && (
          <div className="pb-0.5 text-[10px] text-amber-300/80">
            {deed.weeklies === false ? "No weekly options" : "Weekly options not confirmed"} — uses its shortest
            cycle ({CADENCE_LABEL[eff].toLowerCase()}), premium spread across its weeks.
          </div>
        )}
        <Row
          label="Dividend"
          value={deed.dividend_per_block_month == null ? "unknown" : `${cash(deed.dividend_per_block_month)}/mo`}
          sub={deed.dividend_source === "avg_history"
            ? `${fmt(deed.dividend_avg_yield_pct, 2)}%/yr avg`
            : deed.dividend_yield_pct == null ? null : `${fmt(deed.dividend_yield_pct, 2)}%/yr quoted`}
        />
        {deed.dividend_source === "avg_history" && (
          <div className="pb-0.5 text-right text-[10px] text-slate-500">
            avg ${fmt(deed.dividend_avg_annual_per_share, 2)}/share/yr over {(deed.dividend_avg_years || []).join(", ")}
            {deed.dividend_ttm_per_share != null && ` · last 12 mo $${fmt(deed.dividend_ttm_per_share, 2)}`}
          </div>
        )}
        <div className="mt-1 rounded bg-slate-900 px-2 py-1">
          <Row label={<span className="font-semibold text-slate-200">Total ({CADENCE_LABEL[eff]})</span>}
               value={<span className="font-semibold">{r.total_per_block_month === null || r.total_per_block_month === undefined ? "—" : `${cash(r.total_per_block_month)}/mo`}</span>}
               sub={r.yield_on_block_pct_yr === null || r.yield_on_block_pct_yr === undefined ? null : `${fmt(r.yield_on_block_pct_yr, 1)}%/yr`} />
        </div>
        {r.estimated && (
          <div className="mt-1 text-[11px] text-amber-300">Estimated — only {r.obs} days of history.</div>
        )}
      </Section>
      <Section title={`Potential annual return · ${CADENCE_LABEL[eff]}`}>
        <Row label="Calls" value={r.calls_pct_yr == null ? "—" : `${fmt(r.calls_pct_yr, 1)}%/yr`}
             sub={r.calls_per_block_month == null ? null : `${cash(r.calls_per_block_month * 12)}/yr`} />
        <Row label="Dividends" value={r.dividend_pct_yr == null ? "unknown" : `${fmt(r.dividend_pct_yr, 1)}%/yr`}
             sub={deed.dividend_per_block_month == null ? null : `${cash(deed.dividend_per_block_month * 12)}/yr`} />
        <div className="mt-1 rounded bg-emerald-950/40 px-2 py-1">
          <Row label={<span className="font-semibold text-emerald-200">Income return</span>}
               value={<span className="font-semibold text-emerald-300">{r.income_pct_yr == null ? "—" : `${fmt(r.income_pct_yr, 1)}%/yr`}</span>}
               sub={r.total_per_block_month == null ? null : `${cash(r.total_per_block_month * 12)}/yr per block`} />
        </div>
        {deed.price_change_1y_pct != null && (
          <>
            <Row label="Price, last 12 mo" value={`${deed.price_change_1y_pct > 0 ? "+" : ""}${fmt(deed.price_change_1y_pct, 1)}%`} />
            {r.income_pct_yr != null && (
              <Row label="Income + last year's price move"
                   value={`${fmt(r.income_pct_yr + deed.price_change_1y_pct, 1)}%`} />
            )}
          </>
        )}
        <div className="text-[10px] text-slate-500">
          Income return is the typical premium at this market light plus dividends, on today's block price. The
          price move is last year's history — not a promise for the next.
        </div>
      </Section>
      <Section title={`Typical call income (median, ${CADENCE_LABEL[eff]})`}>
        <div className="grid grid-cols-3 gap-1 text-center">
          {[["4wk", "4 wk"], ["13wk", "13 wk"], ["52wk", "52 wk"]].map(([k, lbl]) => (
            <div key={k} className="rounded bg-slate-900 py-1">
              <div className="text-[10px] text-slate-500">{lbl}</div>
              <div className="text-slate-100">
                {w[k] === null || w[k] === undefined ? "—" : `${cash(perWk(w[k]) * (365 / 7 / 12))}`}
              </div>
              <div className="text-[10px] text-slate-500">{w[k] === null || w[k] === undefined ? "" : `${fmt(w[k], 2)}%/wk`}</div>
            </div>
          ))}
        </div>
      </Section>
      <Section title="Liquidity & risk">
        <Row label="Weekly options" value={weeklies} />
        <Row label="1-yr max drop" value={deed.max_drawdown_1y_pct === null ? "—" : `${fmt(deed.max_drawdown_1y_pct, 1)}%`} />
        <Row label="Volatility" value={deed.volatility_pct === null ? "—" : `${fmt(deed.volatility_pct, 1)}%/yr`} />
      </Section>
      <Section title="Your next block">
        <Row label="Shares owned" value={fmt(deed.shares_owned, 0)} sub={`${deed.shares_to_next_block} to next`} />
        <Row label="Cost to finish it" value={cash(deed.dollars_to_next_block)} />
        <Row
          label="Takes"
          value={deed.paychecks_to_next_block === null ? "set your contribution"
            : `${deed.paychecks_to_next_block} paycheck${deed.paychecks_to_next_block === 1 ? "" : "s"}`}
          sub={deed.months_to_next_block === null ? null : `~${fmt(deed.months_to_next_block, 1)} mo`}
        />
        <Row label="Blocks to freedom (all this fund)" value={r.blocks_to_freedom ?? "—"} />
      </Section>
    </div>
  );
}

function CompareTable({ sets, depth, cadence, chosen, onChoose }) {
  const rows = [];
  for (const s of sets) {
    for (const d of s.deeds) {
      if (!d.data_ok) continue;
      // Each fund at the cycle it can actually trade (monthly-only funds use
      // their shortest real cycle, whatever cadence is toggled).
      const eff = (d.available_cadences || [cadence]).includes(cadence) ? cadence : (d.min_cadence || "monthly");
      const r = (d.rent?.[depth] || {})[eff] || {};
      rows.push({ ...d, r, eff, tone: SET_TONE[s.color] || SET_TONE.slate });
    }
  }
  rows.sort((a, b) => (b.r.income_pct_yr ?? b.r.yield_on_block_pct_yr ?? -1) - (a.r.income_pct_yr ?? a.r.yield_on_block_pct_yr ?? -1));
  if (!rows.length) return null;
  const pct = (v, plus) => (v == null ? "—" : `${plus && v > 0 ? "+" : ""}${fmt(v, 1)}%`);
  const weekly = (d) => (d.weeklies === true ? "Yes"
    : `${d.weeklies === false ? "No" : "?"} · ${CADENCE_LABEL[d.eff].toLowerCase()}`);
  const Star = ({ d }) => (onChoose ? (
    <button type="button" onClick={() => onChoose(chosen === d.ticker ? "" : d.ticker)}
            title={chosen === d.ticker ? "Your next block — tap to go back to automatic" : `Make ${d.ticker} my next block`}
            aria-label={chosen === d.ticker ? `${d.ticker} is your next block` : `Make ${d.ticker} my next block`}
            className={`text-base leading-none ${chosen === d.ticker ? "" : "opacity-40 grayscale hover:opacity-100 hover:grayscale-0"}`}>
      ⭐
    </button>
  ) : null);
  return (
    <div>
      {/* Phones: one stacked row per fund — every figure, no sideways scroll. */}
      <div className="divide-y divide-slate-800 sm:hidden">
        {rows.map((d) => (
          <div key={d.ticker} className={`py-2 text-[12px] text-slate-300 ${chosen === d.ticker ? "bg-amber-500/5" : ""}`}>
            <div className="flex items-baseline justify-between gap-2">
              <span className="flex items-center gap-2">
                <Star d={d} />
                <span className={`text-sm font-bold ${d.tone.text}`}>{d.ticker}</span>
                <span className="text-slate-500">{cash(d.block_price)}</span>
              </span>
              <span className="text-sm font-black text-emerald-300">
                {pct(d.r.income_pct_yr ?? d.r.yield_on_block_pct_yr)}<span className="text-[10px] font-normal text-slate-500">/yr</span>
              </span>
            </div>
            <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-slate-400">
              <span>Calls {pct(d.r.calls_pct_yr)}</span>
              <span>Div {pct(d.r.dividend_pct_yr)}</span>
              <span>{cash(d.r.total_per_block_month)}/mo</span>
              <span>Price 1y {pct(d.price_change_1y_pct, true)}</span>
              <span>Freedom in {d.r.blocks_to_freedom ?? "—"} blocks</span>
              <span>Weeklies {weekly(d)}</span>
            </div>
          </div>
        ))}
      </div>
      <div className="hidden sm:block">
        <table className="w-full text-sm">
          <thead className="text-left text-[11px] uppercase tracking-wide text-slate-500">
            <tr>
              <th className="py-1 pr-2" aria-label="Next block" />
              <th className="py-1 pr-3">Fund</th>
              <th className="py-1 pr-3 text-right">Block</th>
              <th className="py-1 pr-3 text-right">Income/mo</th>
              <th className="py-1 pr-3 text-right">Calls/yr</th>
              <th className="py-1 pr-3 text-right">Div/yr</th>
              <th className="py-1 pr-3 text-right">Income return/yr</th>
              <th className="py-1 pr-3 text-right">Price 1y</th>
              <th className="py-1 pr-3 text-right">Blocks to freedom</th>
              <th className="py-1 pr-3 text-right">Next block</th>
              <th className="py-1 text-right">Weeklies</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.ticker} className={`border-t border-slate-800 ${chosen === d.ticker ? "bg-amber-500/5" : ""}`}>
                <td className="py-1 pr-2"><Star d={d} /></td>
                <td className={`py-1 pr-3 font-semibold ${d.tone.text}`}>{d.ticker}</td>
                <td className="py-1 pr-3 text-right">{cash(d.block_price)}</td>
                <td className="py-1 pr-3 text-right">{cash(d.r.total_per_block_month)}</td>
                <td className="py-1 pr-3 text-right">{pct(d.r.calls_pct_yr)}</td>
                <td className="py-1 pr-3 text-right">{pct(d.r.dividend_pct_yr)}</td>
                <td className="py-1 pr-3 text-right font-semibold text-emerald-300">{pct(d.r.income_pct_yr ?? d.r.yield_on_block_pct_yr)}</td>
                <td className="py-1 pr-3 text-right">{pct(d.price_change_1y_pct, true)}</td>
                <td className="py-1 pr-3 text-right">{d.r.blocks_to_freedom ?? "—"}</td>
                <td className="py-1 pr-3 text-right">
                  {d.paychecks_to_next_block == null ? cash(d.dollars_to_next_block) : `${d.paychecks_to_next_block} paychecks`}
                </td>
                <td className="py-1 text-right">{weekly(d)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-1 text-[11px] text-slate-500">
        Income return = typical call premium + dividends, per year, on today's block price. Price 1y is last
        year's move — history, not a promise. ⭐ picks where your next block goes.
      </div>
    </div>
  );
}

function SwapLine({ swaps }) {
  const [open, setOpen] = React.useState(null);
  const ops = (swaps && swaps.opportunities) || [];
  const notes = Object.entries((swaps && swaps.notes) || {});
  if (swaps && swaps.error) {
    return <div className="text-xs text-slate-500">Swap check unavailable: {swaps.error}</div>;
  }
  return (
    <div className="space-y-2 text-sm">
      {!ops.length && (
        <div className="text-xs text-slate-400">
          No swaps right now. One shows up when shares you've held over a year (or that are at a loss) could buy a
          full lot of a fund that pays more, and would pay back within your limit.
        </div>
      )}
      {ops.map((o, i) => {
        const key = `${o.source}-${o.target}`;
        const kinds = new Set(o.sell_lots.map((l) => l.kind));
        const why = kinds.has("loss") && kinds.has("long_term") ? "held over a year / at a loss"
          : kinds.has("loss") ? "at a loss" : "held over a year";
        return (
          <div key={key} className="rounded border border-emerald-800/60 bg-emerald-950/30 px-3 py-2">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <span>
                <span className="font-semibold text-slate-100">{o.source} → {o.target}</span>
                <span className="ml-2 text-emerald-300">+{cash(o.income_change_month)}/mo</span>
                <span className="ml-2 text-slate-400">
                  one-time ~{cash(o.one_time_cost)} · pays back in{" "}
                  {o.breakeven_months === 0 ? "no time" : `${fmt(o.breakeven_months, 1)} mo`}
                </span>
              </span>
              <button type="button" onClick={() => setOpen(open === key ? null : key)}
                      className="text-xs text-slate-300 underline hover:text-white">
                {open === key ? "Hide details" : "Details"}
              </button>
            </div>
            <div className="text-xs text-slate-400">
              Sell {o.sell_qty} {o.source} ({why}){o.calls_to_close ? `, closing ${o.calls_to_close} call${o.calls_to_close === 1 ? "" : "s"}` : ""}
              {" "}→ buy {o.buy_qty} {o.target} to complete a block.
            </div>
            {open === key && (
              <div className="mt-2 space-y-1 text-xs text-slate-300">
                <div>Shares to pick at Schwab (specific-lot ID):</div>
                <ul className="ml-4 list-disc">
                  {o.sell_lots.map((l, j) => (
                    <li key={j}>
                      {l.qty} bought {l.date} at ${fmt(l.price, 2)} —{" "}
                      {l.kind === "loss" ? `loss of ${cash(-l.gain)}` : `long-term gain of ${cash(l.gain)}`}
                    </li>
                  ))}
                </ul>
                <div>
                  Income: lose {cash(o.income_lost_month)}/mo from {o.source} ({o.cadence[o.source]} calls + dividends),
                  gain {cash(o.income_gained_month)}/mo from {o.target} ({o.cadence[o.target]} calls + dividends).
                </div>
                <div>
                  One-time: tax ~{cash(o.tax_estimate)} + trading ~{cash(o.trading_cost)}
                  {o.loss_realized > 0 ? ` · books a ${cash(o.loss_realized)} loss (may lower other taxes)` : ""}
                  {" "}· about {cash(o.leftover_cash)} left over toward the next block.
                </div>
                {o.used_loss_shares && (
                  <div className="text-amber-300">
                    Wash-sale: don't buy {o.source} (or reinvest its dividends) for 30 days after selling.
                  </div>
                )}
                {o.wash_note && <div className="text-amber-300">Loss shares skipped: {o.wash_note}.</div>}
                {o.holding_period_flag && (
                  <div className="text-amber-300">
                    In-the-money calls were sold on these shares — confirm with a tax pro that they still count as
                    held over a year.
                  </div>
                )}
                {!o.dividends_known && <div className="text-slate-500">A dividend figure is still loading.</div>}
                <div className="text-slate-500">
                  Information only — selling is always your call, done by hand.
                </div>
              </div>
            )}
          </div>
        );
      })}
      {notes.length > 0 && (
        <div className="space-y-0.5 text-xs text-slate-500">
          {notes.map(([t, why]) => <div key={t}><span className="text-slate-300">{t}:</span> {why}</div>)}
        </div>
      )}
    </div>
  );
}

// The Freedom goals form (target, tax rate, paychecks…) — also on the Settings
// screen, where it loads the settings alone instead of the whole deck.
export function FreedomGoals() {
  const [settings, setSettings] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const load = React.useCallback(() => {
    api.fundDeckSettings().then((d) => setSettings(d.settings)).catch((e) => setErr(e.message));
  }, []);
  React.useEffect(load, [load]);
  if (err) return <div className="text-sm text-rose-300">{err}</div>;
  if (!settings) return <div className="text-sm text-slate-500">Loading…</div>;
  return <SettingsPanel key={JSON.stringify(settings)} settings={settings} onSaved={load} />;
}

function SettingsPanel({ settings, onSaved }) {
  const [vals, setVals] = React.useState(() =>
    Object.fromEntries(settings.map((s) => [s.key, s.value ?? ""])));
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState(null);
  const save = async () => {
    setBusy(true);
    setMsg(null);
    try {
      await api.saveFundDeckSettings(vals);
      setMsg({ ok: true, text: "Saved." });
      onSaved();
    } catch (e) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {settings.map((s) => (
        <label key={s.key} className="text-xs text-slate-400">
          {s.label}
          <input
            className={`${inp} mt-1`}
            type="number"
            inputMode="decimal"
            min={s.min}
            max={s.max}
            step={s.kind === "int" ? 1 : "any"}
            placeholder={s.key === "contribution_per_paycheck" ? "not set" : String(s.default)}
            value={vals[s.key]}
            onChange={(e) => setVals((v) => ({ ...v, [s.key]: e.target.value }))}
          />
          <span className="mt-0.5 block text-[11px] text-slate-500">{s.help}</span>
        </label>
      ))}
      <div className="flex items-center gap-3 sm:col-span-2">
        <button
          type="button"
          disabled={busy}
          onClick={save}
          className="rounded bg-sky-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
        >
          {busy ? "Saving…" : "Save settings"}
        </button>
        {msg && <span className={`text-sm ${msg.ok ? "text-emerald-300" : "text-rose-300"}`}>{msg.text}</span>}
      </div>
    </div>
  );
}

const VET_TONE = {
  good_fit: ["Good fit", "bg-emerald-900/50 text-emerald-200"],
  check: ["Check", "bg-amber-900/50 text-amber-200"],
  poor_fit: ["Poor fit", "bg-rose-900/50 text-rose-200"],
};
const VET_MARK = { pass: "✅", fail: "❌", warn: "⚠️", unknown: "❔" };

// What the vet found for one fund: weeklies, liquidity, volatility. Advice only.
function VetCard({ v }) {
  if (!v) return null;
  if (v.loading) return <div className="ml-16 text-[11px] text-slate-500">Checking weeklies, liquidity and volatility…</div>;
  if (v.error) return <div className="ml-16 text-[11px] text-amber-300">Couldn't check it: {v.error}</div>;
  const tone = VET_TONE[v.verdict] || VET_TONE.check;
  const vol = v.volatility || {};
  return (
    <div className="ml-16 rounded-md border border-white/10 bg-slate-950/60 p-2 text-[11px] text-slate-300">
      <div className="flex flex-wrap items-center gap-2">
        <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${tone[1]}`}>{tone[0]}</span>
        <span>{v.text}</span>
      </div>
      {v.quotes_live === false && (
        <div className="mt-1 text-amber-300">
          🕒 The market is closed, so the bid–ask spread isn't judged — it's only a fair read from 9:45 ET to the close. Re-check then.
        </div>
      )}
      <div className="mt-1">{VET_MARK[v.weeklies.status]} Weeklies: {v.weeklies.detail}</div>
      <div>{VET_MARK[v.liquidity.status]} Liquidity: {v.liquidity.detail}</div>
      <div>
        📈 Volatility: <b>{vol.rating || "unknown"}</b>
        {vol.value != null && ` (${vol.basis} ${vol.value}%${vol.realized != null && vol.basis === "implied" ? `, realized ${vol.realized}%` : ""}${vol.iv_rank != null ? `, IV rank ${vol.iv_rank}` : ""})`}
        {" "}— {vol.text}
        {vol.premium_vs_realized && ` Options are ${vol.premium_vs_realized}.`}
      </div>
      {v.premium && <div>{VET_MARK[v.premium.status]} Premium: {v.premium.detail}</div>}
    </div>
  );
}

// A starter layout for the Deck editor's "Add suggested funds" (group, colour, ticker, role). It only
// fills the editor — nothing is saved until "Save fund list", and no fund is vetted for you: tap
// "Check fit" on each. Rows are in priority order, so when the 30-fund cap is reached the later
// ones are the ones left out. IEMG is the one MOVE (International -> Emerging markets, as the cheaper clone of EEM).
const SUGGESTED_LAYOUT = [
  ["Emerging markets", "cyan", "EEM", "core"], ["Emerging markets", "cyan", "IEMG", "clone"],
  ["International", "cyan", "FXI", "international"], ["International", "cyan", "EWZ", "international"],
  ["S&P 500", "blue", "DIA", "partner"],
  ["Dividend", "amber", "VYM", "dividend"], ["Dividend", "amber", "DVY", "dividend"],
  ["Sectors", "rose", "XLF", "other"], ["Sectors", "rose", "XLK", "other"], ["Sectors", "rose", "XLE", "other"],
  ["Diversifiers", "slate", "TLT", "other"], ["Diversifiers", "slate", "GLD", "other"], ["Diversifiers", "slate", "HYG", "other"],
  ["Mid caps", "slate", "IJH", "core"],
  ["S&P 500", "blue", "VTI", "partner"],
  ["Satellites", "rose", "XBI", "other"], ["Satellites", "rose", "KRE", "other"],
  ["Satellites", "rose", "ARKK", "other"], ["Satellites", "rose", "GDX", "other"],
  ["Sectors", "rose", "XLV", "other"], ["Sectors", "rose", "XLU", "other"],
  ["Sectors", "rose", "XLP", "other"], ["Sectors", "rose", "SMH", "other"],
];
const SUGGESTED_MOVES = new Set(["IEMG"]);

function FundsEditor({ data, onSaved }) {
  const [groups, setGroups] = React.useState(() =>
    data.fund_list.map((g) => ({ ...g, funds: g.funds.map((f) => ({ ...f })) })));
  const [adding, setAdding] = React.useState({});
  const [vets, setVets] = React.useState({});
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState(null);
  const total = groups.reduce((n, g) => n + g.funds.length, 0);

  const edit = (i, patch) => setGroups((gs) => gs.map((g, j) => (j === i ? { ...g, ...patch } : g)));
  const removeFund = (i, t) => edit(i, { funds: groups[i].funds.filter((f) => f.ticker !== t) });
  const setRole = (i, t, role) =>
    edit(i, { funds: groups[i].funds.map((f) => (f.ticker === t ? { ...f, role } : f)) });
  const vet = (t) => {
    setVets((x) => ({ ...x, [t]: { loading: true } }));
    api.vetFund(t).then((r) => setVets((x) => ({ ...x, [t]: r })))
      .catch((e) => setVets((x) => ({ ...x, [t]: { error: e.message } })));
  };
  const addFund = (i) => {
    const a = adding[i] || {};
    const t = (a.ticker || "").trim().toUpperCase();
    if (!t) return;
    edit(i, { funds: [...groups[i].funds, { ticker: t, role: a.role || "other" }] });
    vet(t);
    setAdding((x) => ({ ...x, [i]: { ticker: "", role: a.role || "other" } }));
  };
  const addGroup = () =>
    setGroups((gs) => [...gs, { key: "", name: "New group", color: "slate", funds: [] }]);
  const removeGroup = (i) => setGroups((gs) => gs.filter((_, j) => j !== i));

  const addSuggested = () => {
    const next = groups.map((g) => ({ ...g, funds: g.funds.map((f) => ({ ...f })) }));
    const where = (t) => next.findIndex((g) => g.funds.some((f) => f.ticker === t));
    let count = total;
    const added = [];
    const skipped = [];
    for (const [gname, color, t, role] of SUGGESTED_LAYOUT) {
      let gi = next.findIndex((g) => g.name.trim().toLowerCase() === gname.toLowerCase());
      const at = where(t);
      if (at >= 0 && (!SUGGESTED_MOVES.has(t) || at === gi)) continue;     // already on the deck
      if (at < 0 && count >= data.max_funds) { skipped.push(t); continue; }
      if (at >= 0) next[at].funds = next[at].funds.filter((f) => f.ticker !== t);   // a move: count unchanged
      else count += 1;
      if (gi < 0) { next.push({ key: "", name: gname, color, funds: [] }); gi = next.length - 1; }
      next[gi].funds.push({ ticker: t, role });
      added.push(t);
    }
    setGroups(next);
    setMsg({ ok: !skipped.length, text: added.length
      ? `Added ${added.join(", ")}${skipped.length ? ` — no room for ${skipped.join(", ")} (${data.max_funds}-fund cap)` : ""}. Tap Check fit on each, then Save fund list.`
      : "Nothing to add — they're all on the deck already." });
  };

  const run = async (fn, okText) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setMsg({ ok: true, text: okText });
      onSaved();
    } catch (e) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setBusy(false);
    }
  };
  const save = () => {
    const kept = new Set(groups.flatMap((g) => g.funds.map((f) => f.ticker)));
    const poor = Object.entries(vets).filter(([t, v]) => kept.has(t) && v?.verdict === "poor_fit").map(([t]) => t);
    if (poor.length && !window.confirm(`${poor.join(", ")} ${poor.length > 1 ? "look" : "looks"} like a poor fit for the wheel (see the warning). Save anyway?`)) return;
    return saveNow();
  };
  const saveNow = () => run(() => api.saveFundDeckFunds(
    groups.filter((g) => g.funds.length).map(({ key, name, color, funds }) => ({ key, name, color, funds }))),
  "Saved. New funds load their data in the background.");
  const reset = () => run(() => api.resetFundDeckFunds(), "Back to the default shortlist.");

  return (
    <div className="space-y-3">
      <p className="text-xs text-slate-400">
        Add or remove funds and groups. A group is any set of funds you want side by side — usually one index with its
        core fund, cheaper version and tax partner. {total} of {data.max_funds} funds.
      </p>
      {groups.map((g, i) => {
        const tone = SET_TONE[g.color] || SET_TONE.slate;
        const a = adding[i] || { ticker: "", role: "other" };
        return (
          <div key={i} className={`rounded-lg border ${tone.ring} p-3`}>
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <input className={`${box} w-56`} value={g.name} aria-label="Group name"
                     onChange={(e) => edit(i, { name: e.target.value })} />
              <select className={box} value={g.color} aria-label="Group color"
                      onChange={(e) => edit(i, { color: e.target.value })}>
                {data.colors.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
              <button type="button" onClick={() => removeGroup(i)}
                      className="ml-auto text-xs text-rose-300 hover:text-rose-200">Remove group</button>
            </div>
            <div className="space-y-1">
              {g.funds.map((f) => (
                <React.Fragment key={f.ticker}>
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className={`w-16 font-semibold ${tone.text}`}>{f.ticker}</span>
                  <select className={box} value={f.role} aria-label={`${f.ticker} role`}
                          onChange={(e) => setRole(i, f.ticker, e.target.value)}>
                    {data.roles.map((r) => <option key={r} value={r}>{ROLE_LABEL[r] || r}</option>)}
                  </select>
                  <button type="button" onClick={() => vet(f.ticker)}
                          className="text-xs text-slate-400 hover:text-sky-300">Check fit</button>
                  <button type="button" onClick={() => removeFund(i, f.ticker)}
                          className="text-xs text-slate-400 hover:text-rose-300">Remove</button>
                </div>
                <VetCard v={vets[f.ticker]} />
                </React.Fragment>
              ))}
              {!g.funds.length && <div className="text-xs text-slate-500">No funds — empty groups are dropped on save.</div>}
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <input className={`${box} w-24 uppercase`} placeholder="Ticker" value={a.ticker} aria-label="Add ticker"
                     onChange={(e) => setAdding((x) => ({ ...x, [i]: { ...a, ticker: e.target.value } }))}
                     onKeyDown={(e) => { if (e.key === "Enter") addFund(i); }} />
              <select className={box} value={a.role} aria-label="New fund role"
                      onChange={(e) => setAdding((x) => ({ ...x, [i]: { ...a, role: e.target.value } }))}>
                {data.roles.map((r) => <option key={r} value={r}>{ROLE_LABEL[r] || r}</option>)}
              </select>
              <button type="button" onClick={() => addFund(i)}
                      className="rounded border border-slate-600 px-2 py-1 text-xs text-slate-200 hover:bg-slate-800">
                Add fund
              </button>
            </div>
          </div>
        );
      })}
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" onClick={addGroup}
                className="rounded border border-slate-600 px-3 py-1.5 text-sm text-slate-200 hover:bg-slate-800">
          Add group
        </button>
        <button type="button" onClick={addSuggested}
                className="rounded border border-slate-600 px-3 py-1.5 text-sm text-slate-200 hover:bg-slate-800">
          Add suggested funds
        </button>
        <button type="button" disabled={busy} onClick={save}
                className="rounded bg-sky-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50">
          {busy ? "Saving…" : "Save fund list"}
        </button>
        {!data.fund_list_is_default && (
          <button type="button" disabled={busy} onClick={reset}
                  className="text-sm text-slate-400 underline hover:text-slate-200 disabled:opacity-50">
            Reset to default shortlist
          </button>
        )}
        {msg && <span className={`text-sm ${msg.ok ? "text-emerald-300" : "text-rose-300"}`}>{msg.text}</span>}
      </div>
    </div>
  );
}

export default function FundDeck() {
  const { data, error, loading, reload } = useApi(() => api.fundDeck(), []);
  const [wheel, setWheel] = React.useState({});
  React.useEffect(() => {
    api.wheelReady().then((w) => setWheel(w?.funds || {})).catch(() => {});
  }, []);
  const choose = async (t) => {
    await api.saveAllocationSettings({ chosen_fund: t });
    reload();
  };
  const [depth, setDepth] = React.useState(null);
  const [cadence, setCadence] = React.useState("weekly");
  const [showSettings, setShowSettings] = React.useState(false);
  const [showFunds, setShowFunds] = React.useState(false);

  if (loading && !data) return <Loading label="Dealing the deck…" />;
  if (error && !data) return <ErrorState error={error} onRetry={reload} />;
  if (!data) return null;
  const d = depth || data.default_depth || "yellow";
  const contribution = (data.settings || []).find((s) => s.key === "contribution_per_paycheck")?.value;

  return (
    <div className="space-y-4">
      <Card
        title="Fund deck"
        right={
          <div className="flex gap-2">
            <button type="button" onClick={() => setShowFunds((v) => !v)}
                    className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:text-white">
              {showFunds ? "Done editing" : "Edit funds"}
            </button>
            <button type="button" onClick={() => setShowSettings((v) => !v)}
                    className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:text-white">
              {showSettings ? "Hide settings" : "Settings"}
            </button>
          </div>
        }
      >
        <p className="mb-3 text-xs text-slate-400">
          Every fund's "title deed": what a 100-share block costs and what it pays. Call income is a
          model estimate (typical = median); dividends are the fund's average payout over its last 3 full
          years when its history is available, else the quoted yield. Read-only — nothing here
          places a trade.
        </p>
        <div className="flex flex-wrap items-center gap-4">
          <div>
            <div className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">
              Strike depth {data.regime ? `(market light now: ${data.regime})` : ""}
            </div>
            <Toggle options={["green", "yellow", "red"]} value={d} onChange={setDepth}
                    labels={DEPTH_LABEL} tones={DEPTH_TONE} />
          </div>
          <div>
            <div className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">Call cadence</div>
            <Toggle options={["weekly", "biweekly", "monthly"]} value={cadence} onChange={setCadence}
                    labels={CADENCE_LABEL} />
          </div>
          <div className="text-xs text-slate-400">
            Freedom needs <span className="text-slate-100">{money(data.gross_monthly_target)}/mo</span> pre-tax
            {contribution ? <> · you add <span className="text-slate-100">{money(contribution)}</span> per paycheck</> : null}
          </div>
        </div>
        {showSettings && (
          <div className="mt-4 border-t border-slate-800 pt-4">
            <SettingsPanel key={JSON.stringify(data.settings)} settings={data.settings} onSaved={reload} />
          </div>
        )}
        {showFunds && (
          <div className="mt-4 border-t border-slate-800 pt-4">
            <FundsEditor key={JSON.stringify(data.fund_list)} data={data} onSaved={reload} />
          </div>
        )}
        {data.warming && data.warming.length > 0 && (
          <div className="mt-3 text-xs text-amber-300">
            Still fetching some data (price history, dividends or weekly options) for{" "}
            {data.warming.join(", ")} in the background —{" "}
            <button type="button" className="underline" onClick={reload}>refresh</button> in a minute.
          </div>
        )}
      </Card>

      <IndexLedger />

      <Card title={`Swap opportunities · ${DEPTH_LABEL[data.default_depth] || ""}`}>
        <SwapLine swaps={data.swaps} />
      </Card>

      <Card title={`Compare · ${DEPTH_LABEL[d]} · ${CADENCE_LABEL[cadence]}`}>
        <CompareTable sets={data.sets} depth={d} cadence={cadence} chosen={data.chosen_fund} onChoose={choose} />
      </Card>

      {data.sets.map((s) => {
        const tone = SET_TONE[s.color] || SET_TONE.slate;
        return (
          <div key={s.key}>
            <div className={`mb-2 text-sm font-semibold ${tone.text}`}>{s.name}</div>
            <div className="grid items-start gap-3 sm:grid-cols-2">
              {s.deeds.map((deed) => (
                <Deed key={deed.ticker} deed={deed} tone={tone} depth={d} cadence={cadence}
                      chosen={data.chosen_fund} onChoose={choose} wheel={wheel[deed.ticker]} />
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}
