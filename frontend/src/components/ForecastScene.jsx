import React from "react";
import { api } from "../api.js";
import { Loading, ErrorState, money, fmt } from "./ui.jsx";
import { PlayFuture, Postcards, GoalPlanner, PlansPanel } from "./FutureExtras.jsx";
import { FundLink } from "./FundCard.jsx";

// 🔮 Future — the "what if" forecast. Plays a plan forward month by month and
// shows when the lines are crossed, with and without reinvesting the income, so
// the gap between the two lines is what compounding adds. An estimate at today's
// conservative income per block — never a promise.

// Two series, validated (dataviz validator, dark, surface #0f172a): all checks pass.
const C_REINVEST = "#338ced";
const C_NO_REINVEST = "#e76624";

const box = "w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-sm text-slate-100";

function when(m) {
  if (m == null) return "not within the horizon";
  if (m === 0) return "already there";
  const y = Math.floor(m / 12);
  const mo = m % 12;
  return [y ? `${y} yr` : "", mo ? `${mo} mo` : ""].filter(Boolean).join(" ");
}

function dateIn(m) {
  if (m == null) return "";
  const d = new Date();
  d.setMonth(d.getMonth() + m);
  return d.toLocaleDateString(undefined, { month: "short", year: "numeric" });
}

// Where the income per block comes from: covered-call premium + dividends, and
// what the call figure is based on — so a low number can be traced.
const CALLS_SOURCE = {
  realized: "from your real calls",
  realized_capped_at_model: "your real calls, capped at the model",
  estimated: "model estimate — no call history yet",
  unknown: "no call data yet",
};
const LIGHT = { green: "🟢 green", yellow: "🟡 yellow", red: "🔴 red" };
const DIV_SOURCE = {
  booked_ttm: "what you were paid, last 12 mo",
  avg_history: "the fund's 3-yr average",
  quoted_yield: "today's quoted yield",
  unknown: "not known yet",
};

function IncomeSplit({ f, typed }) {
  if (!f) return "type lower to stress-test";
  const calls = f.calls_per_block;
  const weeks = f.calls_source?.startsWith("realized") && f.realized_weeks ? ` (${f.realized_weeks} wks)` : "";
  return (
    <span className="block leading-snug">
      <span className="text-slate-300">Calls {calls == null ? "—" : money(calls)}</span>
      {" + "}
      <span className="text-slate-300">Dividends {money(f.dividends_per_block || 0)}</span>
      {" = "}
      <span className="font-semibold text-slate-200">{money(f.income_per_block)}</span>
      <span className="block">
        Calls: {CALLS_SOURCE[f.calls_source] || "model"}{weeks}
        {LIGHT[f.depth] ? ` · ${LIGHT[f.depth]}-light strike` : ""}
        {f.cadence ? ` · ${f.cadence}` : ""}
      </span>
      {f.dividends_source && <span className="block">Dividends: {DIV_SOURCE[f.dividends_source] || f.dividends_source}</span>}
      {typed !== "" && typed != null
        ? <span className="block text-amber-300">Using your {money(Number(typed) || 0)} instead.</span>
        : <span className="block">Type a lower number to stress-test.</span>}
    </span>
  );
}

// Under "Fund to build": is this fund your pick for the next block? One tap
// makes it so (or goes back to automatic). Advisory — it names where new shares
// go; nothing is bought.
function FundPick({ fund, chosen, onPick, buy }) {
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const go = async (t) => {
    setBusy(true); setErr(null);
    try { await onPick(t); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const mine = chosen === fund;
  return (
    <span className="block space-y-1 leading-snug">
      {mine ? (
        <span className="block">
          <span className="text-amber-300">⭐ your next block</span>{" "}
          <button type="button" disabled={busy} onClick={() => go("")} className="underline disabled:opacity-50">
            back to automatic
          </button>
        </span>
      ) : (
        <button type="button" disabled={busy} onClick={() => go(fund)}
                className="rounded-full bg-amber-400 px-2.5 py-0.5 text-[11px] font-bold text-slate-950 disabled:opacity-50">
          ⭐ Make {fund} my next block
        </button>
      )}
      {!mine && chosen && <span className="block">Your pick now: {chosen}</span>}
      {buy && (
        <span className="block text-sky-300">
          Recommended buy price ${Number(buy.price).toFixed(2)} ({buy.basis})
        </span>
      )}
      <FundLink ticker={fund} className="text-slate-300">🃏 see the {fund} card</FundLink>
      {err && <span className="block text-rose-300">{err}</span>}
    </span>
  );
}

function Field({ label, children, hint }) {
  return (
    <label className="block text-[11px] text-slate-400">
      {label}
      <div className="mt-1">{children}</div>
      {hint && <div className="mt-0.5 text-[10px] text-slate-500">{hint}</div>}
    </label>
  );
}

function Chart({ a, b, lines }) {
  const W = 640, H = 260, L = 52, R = 16, T = 12, B = 28;
  const [hover, setHover] = React.useState(null);
  const n = a.length - 1;
  const target = lines.find((l) => l.key === "freedom")?.value || 0;
  const peak = Math.max(...a.map((r) => r.passive), ...b.map((r) => r.passive), 1);
  const ymax = Math.max(target * 1.15, peak * 1.05, 1);
  const x = (m) => L + (m / n) * (W - L - R);
  const y = (v) => T + (1 - Math.min(v, ymax) / ymax) * (H - T - B);
  const path = (rows) => rows.map((r, i) => `${i ? "L" : "M"}${x(r.month).toFixed(1)},${y(r.passive).toFixed(1)}`).join("");
  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => ymax * f);
  const step = n > 240 ? 60 : n > 120 ? 24 : 12;
  const xTicks = [];
  for (let m = 0; m <= n; m += step) xTicks.push(m);
  const onMove = (e) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * W;
    const m = Math.max(0, Math.min(n, Math.round(((px - L) / (W - L - R)) * n)));
    setHover(m);
  };
  const hv = hover != null ? { m: hover, a: a[hover], b: b[hover] } : null;
  return (
    <div>
      <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-300">
        <span className="flex items-center gap-1.5"><span className="inline-block h-0.5 w-5" style={{ background: C_REINVEST }} />Reinvesting income</span>
        <span className="flex items-center gap-1.5"><span className="inline-block w-5 border-t-2 border-dashed" style={{ borderColor: C_NO_REINVEST }} />Not reinvesting</span>
      </div>
      <div className="relative mx-auto max-w-3xl">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full touch-none" role="img"
             aria-label="Projected passive income per month over time, reinvesting vs not"
             onMouseMove={onMove} onTouchMove={(e) => onMove(e.touches[0] ? { ...e, clientX: e.touches[0].clientX, currentTarget: e.currentTarget } : e)}
             onMouseLeave={() => setHover(null)}>
          <defs><clipPath id="fc-plot"><rect x={L} y={T} width={W - L - R} height={H - T - B} /></clipPath></defs>
          {yTicks.map((v) => (
            <g key={v}>
              <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke="#1e293b" strokeWidth="1" />
              <text x={L - 6} y={y(v) + 4} textAnchor="end" fontSize="10" fill="#64748b">
                {v >= 1000 ? `$${(v / 1000).toFixed(v >= 10000 ? 0 : 1)}k` : `$${Math.round(v)}`}
              </text>
            </g>
          ))}
          {xTicks.map((m) => (
            <text key={m} x={x(m)} y={H - 8} textAnchor="middle" fontSize="10" fill="#64748b">
              {m === 0 ? "now" : `${m / 12}y`}
            </text>
          ))}
          {lines.filter((l) => l.value && l.value <= ymax &&
              (l.key === "freedom" || Math.abs(l.value - target) > ymax * 0.06)).map((l) => (
            <g key={l.key}>
              <line x1={L} x2={W - R} y1={y(l.value)} y2={y(l.value)} stroke={l.key === "freedom" ? "#cbd5e1" : "#475569"}
                    strokeWidth="1" strokeDasharray={l.key === "freedom" ? "" : "2 4"} />
              <text x={W - R - 2} y={y(l.value) - 4} textAnchor="end" fontSize="10" fill={l.key === "freedom" ? "#e2e8f0" : "#94a3b8"}>
                {l.label} ${Math.round(l.value).toLocaleString()}
              </text>
            </g>
          ))}
          <g clipPath="url(#fc-plot)">
            <path d={path(b)} fill="none" stroke={C_NO_REINVEST} strokeWidth="2" strokeDasharray="6 4" strokeLinejoin="round" />
            <path d={path(a)} fill="none" stroke={C_REINVEST} strokeWidth="2" strokeLinejoin="round" />
          </g>
          {hv && (
            <g>
              <line x1={x(hv.m)} x2={x(hv.m)} y1={T} y2={H - B} stroke="#94a3b8" strokeWidth="1" />
              <circle cx={x(hv.m)} cy={y(hv.a.passive)} r="4" fill={C_REINVEST} stroke="#0f172a" strokeWidth="2" />
              <circle cx={x(hv.m)} cy={y(hv.b.passive)} r="4" fill={C_NO_REINVEST} stroke="#0f172a" strokeWidth="2" />
            </g>
          )}
        </svg>
        {hv && (
          <div className="pointer-events-none absolute top-1 rounded-lg border border-white/10 bg-slate-900/95 px-2 py-1.5 text-[11px] text-slate-200 shadow-xl"
               style={{ left: `${Math.min(70, Math.max(0, (x(hv.m) / W) * 100 - 15))}%` }}>
            <div className="font-semibold text-slate-100">{when(hv.m)} · {dateIn(hv.m)}</div>
            <div>Reinvesting: {money(hv.a.passive)}/mo · {hv.a.blocks} blocks</div>
            <div>Not reinvesting: {money(hv.b.passive)}/mo · {hv.b.blocks} blocks</div>
          </div>
        )}
      </div>
    </div>
  );
}

// What bought shares each year — validated pair (dark, surface #0f172a): all checks pass.
const C_PAY = "#00a888";
const C_INCOME = C_REINVEST;

function every(m) {
  if (m == null) return "—";
  if (m >= 1) return `${m} mo`;
  const d = Math.max(1, Math.round(m * 30.4));
  return `${d} day${d === 1 ? "" : "s"}`;
}

function MoneyBars({ years, snowYear }) {
  const rows = years.filter((r) => r.year > 0);
  const W = 640, H = 220, L = 52, R = 8, T = 16, B = 26;
  const [hover, setHover] = React.useState(null);
  const peak = Math.max(...rows.map((r) => (r.from_paychecks || 0) + (r.from_income || 0)), 1);
  const slot = (W - L - R) / rows.length;
  const bw = Math.max(3, Math.min(28, slot - 2));
  const y = (v) => T + (1 - v / peak) * (H - T - B);
  const ticks = [0, 0.5, 1].map((f) => peak * f);
  const k = (v) => (v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : v >= 1000 ? `$${Math.round(v / 1000)}k` : `$${Math.round(v)}`);
  const step = rows.length > 20 ? 5 : rows.length > 10 ? 2 : 1;
  const h = hover != null ? rows[hover] : null;
  return (
    <div>
      <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-300">
        <span className="flex items-center gap-1.5"><span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: C_PAY }} />Your paychecks & bonuses</span>
        <span className="flex items-center gap-1.5"><span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: C_INCOME }} />Your blocks' income (reinvested)</span>
      </div>
      <div className="relative mx-auto max-w-3xl">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img"
             aria-label="Money that bought shares each year: paychecks versus reinvested income"
             onMouseLeave={() => setHover(null)}>
          {ticks.map((v) => (
            <g key={v}>
              <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke="#1e293b" />
              <text x={L - 6} y={y(v) + 4} textAnchor="end" fontSize="10" fill="#64748b">{k(v)}</text>
            </g>
          ))}
          {rows.map((r, i) => {
            const cx = L + slot * i + slot / 2;
            const pay = r.from_paychecks || 0, inc = r.from_income || 0;
            const yPay = y(pay), yTop = y(pay + inc);
            const gap = inc > 0 && pay > 0 ? 2 : 0;
            const dim = h && h !== r ? 0.55 : 1;
            return (
              <g key={r.year} onMouseEnter={() => setHover(i)} onTouchStart={() => setHover(i)}>
                <rect x={L + slot * i} y={T} width={slot} height={H - T - B} fill="transparent" />
                {pay > 0 && <rect x={cx - bw / 2} y={yPay} width={bw} height={Math.max(0, y(0) - yPay)} fill={C_PAY} rx="1.5" opacity={dim} />}
                {inc > 0 && <rect x={cx - bw / 2} y={yTop} width={bw} height={Math.max(0, yPay - yTop - gap)} fill={C_INCOME} rx="1.5" opacity={dim} />}
                {(r.year === 1 || r.year % step === 0) && (
                  <text x={cx} y={H - 8} textAnchor="middle" fontSize="10" fill="#64748b">{r.year === 1 ? "yr 1" : r.year}</text>
                )}
                {snowYear === r.year && <text x={cx} y={yTop - 4} textAnchor="middle" fontSize="12">❄️</text>}
              </g>
            );
          })}
        </svg>
        {h && (
          <div className="pointer-events-none absolute top-1 rounded-lg border border-white/10 bg-slate-900/95 px-2 py-1.5 text-[11px] text-slate-200 shadow-xl"
               style={{ left: `${Math.min(55, Math.max(0, ((L + slot * hover) / W) * 100 - 15))}%` }}>
            <div className="font-semibold text-slate-100">Year {h.year}</div>
            <div>Paychecks & bonuses: {money(h.from_paychecks)}</div>
            <div>Blocks' income: {money(h.from_income)}</div>
            <div>A block every {every(h.months_per_block)} (vs {every(h.months_per_block_no_reinvest)} not reinvesting)</div>
          </div>
        )}
      </div>
    </div>
  );
}

function SpeedPanel({ data }) {
  const sp = data.speed || {};
  const marks = sp.marks || [];
  const snow = sp.snowball_month;
  const flat = marks[0]?.months_per_block_no_reinvest;
  if (!marks.length) return null;
  return (
    <div className="space-y-3 rounded-2xl border border-white/10 bg-slate-900/70 p-3">
      <div>
        <div className="text-sm font-bold text-slate-200">🚀 How compounding speeds it up</div>
        <div className="text-[11px] text-slate-400">How long it takes to buy one more 100-share block, reinvesting the income.</div>
      </div>
      <div className="grid grid-cols-3 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {marks.map((m, i) => (
          <div key={m.year} className="min-w-0">
            <div className={`rounded-xl border px-2 py-2 text-center ${i === 0 ? "border-white/10 bg-slate-950" : "border-sky-500/40 bg-sky-900/20"}`}>
              <div className="text-[10px] uppercase tracking-wide text-slate-400">Year {m.year}</div>
              <div className="text-base font-black text-slate-100">{every(m.months_per_block)}</div>
              <div className="text-[10px] text-emerald-300">{i === 0 ? "per block" : `${m.times_faster}× faster`}</div>
            </div>
          </div>
        ))}
      </div>
      <div className="text-[11px] text-slate-400">
        Without reinvesting it stays about <b className="text-slate-200">{every(flat)}</b> per block, every year.
      </div>
      {snow != null ? (
        <div className="rounded-xl border border-sky-500/40 bg-sky-900/20 p-3">
          <div className="text-xs text-slate-300">❄️ Snowball point</div>
          <div className="text-lg font-black text-slate-100">
            {when(snow)} <span className="text-xs font-normal text-slate-400">{snow ? dateIn(snow) : ""}</span>
          </div>
          <div className="text-[11px] text-slate-300">
            From here your blocks' income buys more shares each month than your paychecks do
            ({money(sp.avg_monthly_contribution)}/mo).
          </div>
        </div>
      ) : (
        <div className="text-[11px] text-slate-500">❄️ The snowball point (income out-buying your paychecks) isn't reached in this plan.</div>
      )}
      <div>
        <div className="mb-1 text-xs font-semibold text-slate-300">What bought your shares each year</div>
        <MoneyBars years={data.years} snowYear={snow != null ? Math.max(1, Math.ceil(snow / 12)) : null} />
      </div>
    </div>
  );
}

export default function ForecastScene() {
  const [data, setData] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [v, setV] = React.useState(null);
  const [showTable, setShowTable] = React.useState(false);
  // Your pick for the next block (index_allocation.chosen_fund; "" = automatic).
  const [chosen, setChosen] = React.useState(null);
  const pickFund = React.useCallback(async (t) => {
    await api.saveAllocationSettings({ chosen_fund: t });
    setChosen(t);
  }, []);
  const [playing, setPlaying] = React.useState(false);

  const run = React.useCallback(async (inputs) => {
    setBusy(true);
    setErr(null);
    try {
      const out = inputs ? await api.indexForecast(inputs) : await api.indexForecastDefaults();
      setData(out);
      if (!inputs) {
        const d = out.defaults || {};
        setV({
          fund: d.fund || "", start_blocks: d.start_blocks ?? 0, start_cash: d.start_cash ?? 0, contribution_per_paycheck: d.contribution_per_paycheck ?? 0,
          bonuses_per_year: d.bonuses_per_year ?? 0, typical_bonus: d.typical_bonus ?? 0,
          reinvest_pct: 100, tax_rate_pct: d.tax_rate_pct ?? 25, price_growth_pct_yr: 0,
          income_per_block: "", months: 360,
        });
      }
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  }, []);
  React.useEffect(() => { run(null); }, [run]);
  // Your pick arrives with the book's defaults; a tap here keeps it current after.
  React.useEffect(() => {
    if (data?.defaults && chosen === null) setChosen(data.defaults.chosen_fund || "");
  }, [data, chosen]);

  if (!data && !err) return <Loading label="Looking into the future…" />;
  if (err && !data) return <ErrorState error={err} onRetry={() => run(null)} />;
  const set = (k) => (e) => setV((x) => ({ ...x, [k]: e.target.value }));
  const go = () => run(v);
  const loadPlan = (inputs) => {
    const next = { ...v, income_per_block: "", ...inputs };
    setV(next);
    run(next);
  };
  const applyPerPaycheck = (amt) => {
    const next = { ...v, contribution_per_paycheck: amt };
    setV(next);
    run(next);
  };
  const d = data.defaults || {};
  const funds = Object.keys(d.funds || {});
  const ms = data.milestones || {};
  const lines = [
    { key: "half_nut", label: "Half-nut", value: ms.half_nut?.line },
    { key: "quit_safe", label: "Quit-safe", value: ms.quit_safe?.line },
    { key: "freedom", label: "Freedom", value: ms.freedom?.line },
  ];
  const last = data.with_reinvest[data.with_reinvest.length - 1];
  const lastNo = data.without_reinvest[data.without_reinvest.length - 1];
  const inp = data.inputs || {};

  return (
    <div className="space-y-3">
      <div>
        <div className="text-xl font-black tracking-tight text-slate-100">🔮 The future</div>
        <div className="text-xs text-slate-400">Play your plan forward. Change anything and press Forecast.</div>
      </div>

      <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Field label="Starting blocks" hint={`you have ${d.start_blocks ?? 0} now`}>
            <input className={box} inputMode="numeric" value={v?.start_blocks ?? ""} onChange={set("start_blocks")} />
          </Field>
          <Field label="Cash at Schwab ($)"
                 hint={d.start_cash_source === "schwab" ? "live from Schwab" : d.start_cash_source ? "last known value" : "goes to work in month 1"}>
            <input className={box} inputMode="decimal" value={v?.start_cash ?? ""} onChange={set("start_cash")} />
          </Field>
          <Field label="Per paycheck ($)" hint="paid the 15th & 30th">
            <input className={box} inputMode="decimal" value={v?.contribution_per_paycheck ?? ""} onChange={set("contribution_per_paycheck")} />
          </Field>
          <Field label="Bonuses / year">
            <input className={box} inputMode="numeric" value={v?.bonuses_per_year ?? ""} onChange={set("bonuses_per_year")} />
          </Field>
          <Field label="Typical bonus ($)">
            <input className={box} inputMode="decimal" value={v?.typical_bonus ?? ""} onChange={set("typical_bonus")} />
          </Field>
          <Field label="Fund to build"
                 hint={v?.fund ? (
                   <FundPick fund={v.fund} chosen={chosen} onPick={pickFund} buy={(d.funds || {})[v.fund]?.buy_price} />
                 ) : null}>
            <select className={box} value={v?.fund ?? ""} onChange={set("fund")}>
              {funds.map((t) => <option key={t} value={t}>{t === chosen ? `${t} ⭐ your pick` : t}</option>)}
            </select>
          </Field>
          <Field label="Income per block ($/mo)" hint={<IncomeSplit f={(d.funds || {})[v?.fund]} typed={v?.income_per_block} />}>
            <input className={box} inputMode="decimal" placeholder={String(Math.round(inp.income_per_block || 0))}
                   value={v?.income_per_block ?? ""} onChange={set("income_per_block")} />
          </Field>
          <Field label="Reinvest income (%)">
            <input className={box} inputMode="numeric" value={v?.reinvest_pct ?? ""} onChange={set("reinvest_pct")} />
          </Field>
          <Field label="Tax on income (%)">
            <input className={box} inputMode="numeric" value={v?.tax_rate_pct ?? ""} onChange={set("tax_rate_pct")} />
          </Field>
          <Field label="Price growth (%/yr)" hint="0 = conservative">
            <input className={box} inputMode="decimal" value={v?.price_growth_pct_yr ?? ""} onChange={set("price_growth_pct_yr")} />
          </Field>
          <Field label="Years to show">
            <select className={box} value={v?.months ?? 360} onChange={set("months")}>
              {[10, 15, 20, 30, 40].map((y) => <option key={y} value={y * 12}>{y} years</option>)}
            </select>
          </Field>
          <Field label="Buy blocks with puts (CSP)" hint="cash builds to one contract, then a put pays you until assigned">
            <select className={box} value={v?.use_csp ? "yes" : "no"}
                    onChange={(e) => setV((x) => ({ ...x, use_csp: e.target.value === "yes" }))}>
              <option value="no">No — buy shares</option>
              <option value="yes">Yes — sell puts</option>
            </select>
          </Field>
          {v?.use_csp && (
            <>
              <Field label="Put premium (%/wk of strike)"
                     hint={(d.funds || {})[v?.fund]?.put_weekly_pct != null
                       ? `${v.fund} typical: ${fmt((d.funds || {})[v.fund].put_weekly_pct, 2)}%` : "near-the-money weekly"}>
                <input className={box} inputMode="decimal"
                       placeholder={String((d.funds || {})[v?.fund]?.put_weekly_pct ?? "")}
                       value={v?.put_weekly_pct ?? ""} onChange={set("put_weekly_pct")} />
              </Field>
              <Field label="Chance assigned each week (%)" hint="≈ the delta you sell (0.45)">
                <input className={box} inputMode="numeric" value={v?.put_assign_pct ?? 45} onChange={set("put_assign_pct")} />
              </Field>
            </>
          )}
        </div>
        <div className="mt-3 flex items-center gap-3">
          <button type="button" onClick={go} disabled={busy}
                  className="rounded-full bg-gradient-to-r from-violet-500 to-sky-500 px-5 py-2 text-sm font-black text-white shadow-lg disabled:opacity-50">
            {busy ? "Forecasting…" : "🔮 Forecast"}
          </button>
          <button type="button" onClick={() => run(null)} disabled={busy} className="text-xs text-slate-400 underline">Reset to my numbers</button>
          {err && <span className="text-sm text-rose-300">{err}</span>}
        </div>
      </div>

      <button type="button" onClick={() => setPlaying(true)}
              className="w-full rounded-2xl bg-gradient-to-r from-fuchsia-600 via-violet-600 to-sky-600 py-3 text-lg font-black text-white shadow-xl">
        ▶ Play my future
      </button>
      {playing && <PlayFuture data={data} onClose={() => setPlaying(false)} />}

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        {[["half_nut", "🚩 Half-nut"], ["quit_safe", "🚩 Quit-safe"], ["freedom", "🏁 Freedom"]].map(([k, label]) => (
          ms[k] ? (
            <div key={k} className={`rounded-2xl border p-3 ${k === "freedom" ? "border-emerald-500/50 bg-emerald-900/20" : "border-white/10 bg-slate-900/70"}`}>
              <div className="text-xs text-slate-400">{label} · {money(ms[k].line)}/mo</div>
              <div className="text-xl font-black text-slate-100">{when(ms[k].with_reinvest)}</div>
              <div className="text-[11px] text-slate-400">{ms[k].with_reinvest ? `${dateIn(ms[k].with_reinvest)} reinvesting` : ""}</div>
              <div className="mt-1 text-[11px] text-slate-500">without reinvesting: {when(ms[k].without_reinvest)}</div>
            </div>
          ) : null
        ))}
      </div>

      <Postcards cards={data.postcards} />

      <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
        <div className="mb-1 text-sm font-bold text-slate-200">Passive income per month</div>
        <Chart a={data.with_reinvest} b={data.without_reinvest} lines={lines} />
        <div className="mt-2 text-xs text-slate-300">
          In {Math.round(inp.months / 12)} years: <b>{last.blocks} blocks · {money(last.passive)}/mo</b> reinvesting,
          vs {lastNo.blocks} blocks · {money(lastNo.passive)}/mo without — compounding adds{" "}
          <b className="text-emerald-300">{last.blocks - lastNo.blocks} blocks</b>. You'd have contributed {money(last.contributed)}.
        </div>
      </div>

      {data.csp && (
        <div className="rounded-2xl border border-emerald-500/40 bg-emerald-900/15 p-3">
          <div className="text-sm font-bold text-slate-200">🌱 Buying blocks with puts</div>
          <div className="mt-1 grid grid-cols-2 gap-2 text-center sm:grid-cols-4">
            <div className="rounded-xl bg-slate-950/60 p-2">
              <div className="text-[10px] text-slate-500">Put premium, 10 yrs</div>
              <div className="text-base font-black text-emerald-300">{money(data.csp.put_premium_10y)}</div>
            </div>
            <div className="rounded-xl bg-slate-950/60 p-2">
              <div className="text-[10px] text-slate-500">Put premium, {Math.round(inp.months / 12)} yrs</div>
              <div className="text-base font-black text-emerald-300">{money(data.csp.put_premium_total)}</div>
            </div>
            <div className="rounded-xl bg-slate-950/60 p-2">
              <div className="text-[10px] text-slate-500">Free in (puts)</div>
              <div className="text-base font-black text-slate-100">{when(data.csp.freedom_with_puts)}</div>
            </div>
            <div className="rounded-xl bg-slate-950/60 p-2">
              <div className="text-[10px] text-slate-500">Free in (buying shares)</div>
              <div className="text-base font-black text-slate-300">{when(data.csp.freedom_buying_shares)}</div>
            </div>
          </div>
          <div className="mt-2 text-[11px] text-slate-400">
            Each block: about {fmt(data.csp.expected_weeks_per_block, 1)} weeks of put premium before assignment.
            In {Math.round(inp.months / 12)} years: {data.csp.blocks_end_with_puts} blocks with puts vs{" "}
            {data.csp.blocks_end_buying_shares} buying shares. Puts only pay while a full block's cash is waiting,
            so they add a little each block rather than changing the whole plan. The 🟢 green-light rule (buy shares
            instead) isn't modelled — this assumes every block is bought by a put.
          </div>
        </div>
      )}
      <SpeedPanel data={data} />
      <GoalPlanner inputs={v} current={v?.contribution_per_paycheck} freedomMonth={ms.freedom?.with_reinvest}
                   onUse={applyPerPaycheck} />
      <PlansPanel inputs={v} onLoad={loadPlan} />

      <div className="rounded-2xl border border-white/10 bg-slate-900/70 p-3">
        <button type="button" onClick={() => setShowTable((s) => !s)} className="text-sm font-bold text-slate-200">
          {showTable ? "▾" : "▸"} Year by year
        </button>
        {showTable && (
          <div className="mt-2 divide-y divide-slate-800 sm:hidden">
            {data.years.map((r) => (
              <div key={r.year} className="py-2 text-[12px] text-slate-300">
                <div className="flex items-baseline justify-between">
                  <span className="font-semibold text-slate-200">{r.year === 0 ? "Now" : `Year ${r.year}`}</span>
                  <span className="text-sm font-black text-slate-100">{r.blocks} blocks · {money(r.passive)}/mo</span>
                </div>
                <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-slate-400">
                  <span>No reinvest {r.blocks_no_reinvest} · {money(r.passive_no_reinvest)}</span>
                  {r.year > 0 && <span>A block every {every(r.months_per_block)}</span>}
                  <span className="text-slate-500">Put in {money(r.contributed)}</span>
                </div>
              </div>
            ))}
          </div>
        )}
        {showTable && (
          <div className="mt-2 hidden sm:block">
            <table className="w-full text-sm">
              <thead className="text-left text-[11px] uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="py-1 pr-3">Year</th>
                  <th className="py-1 pr-3 text-right">Blocks</th>
                  <th className="py-1 pr-3 text-right">Passive/mo</th>
                  <th className="py-1 pr-3 text-right">No reinvest</th>
                  <th className="py-1 pr-3 text-right">A block every</th>
                  <th className="py-1 text-right">Contributed</th>
                </tr>
              </thead>
              <tbody>
                {data.years.map((r) => (
                  <tr key={r.year} className="border-t border-slate-800 text-slate-300">
                    <td className="py-1 pr-3">{r.year === 0 ? "Now" : r.year}</td>
                    <td className="py-1 pr-3 text-right">{r.blocks}</td>
                    <td className="py-1 pr-3 text-right">{money(r.passive)}</td>
                    <td className="py-1 pr-3 text-right text-slate-500">{r.blocks_no_reinvest} · {money(r.passive_no_reinvest)}</td>
                    <td className="py-1 pr-3 text-right">{r.year ? every(r.months_per_block) : "—"}</td>
                    <td className="py-1 text-right text-slate-500">{money(r.contributed)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <div className="text-[11px] text-slate-500">
        {data.note} Income is reinvested after tax, the call reserve fills first, and only whole blocks earn.
      </div>
    </div>
  );
}
