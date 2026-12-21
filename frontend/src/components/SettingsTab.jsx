import React from "react";
import { api } from "../api.js";
import { Card } from "./ui.jsx";
import { RulesInForce } from "./FeedingPlan.jsx";
import LiveTradingSwitch from "./LiveTradingSwitch.jsx";
import { AlertSettings } from "./AlertsPanel.jsx";
import DataHealth from "./DataHealth.jsx";
import AccountsPanel from "./AccountsPanel.jsx";
import HistoryTab from "./HistoryTab.jsx";
import CallAutoRoll from "./CallAutoRoll.jsx";
import { AutoRoll as PutAutoRoll } from "./CspPanel.jsx";
import { FreedomGoals } from "./FundDeck.jsx";

// Settings, in the order they matter on a trading day: the two switches that
// change what the app DOES (posture, live trading) are always in view; the
// admin surfaces (accounts, notification plumbing, engine diagnostics, data
// health) sit behind one-line section headers so the page reads as four
// choices, not a console. Each section remembers whether you left it open.

function ToggleRow({ title, desc, on, busy, onToggle, onLabel, offLabel, onTone, offTone, trackOn }) {
  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <div className="min-w-0">
        <div className="text-sm font-medium text-slate-200">{title}</div>
        <div className="mt-0.5 text-xs text-slate-500">{desc}</div>
      </div>
      <button
        onClick={onToggle}
        disabled={busy}
        className={`flex shrink-0 items-center gap-2 rounded-full border px-2.5 py-1.5 text-xs font-semibold transition disabled:opacity-50 ${on ? onTone : offTone}`}
      >
        <span className={`relative inline-flex h-3.5 w-6 items-center rounded-full transition ${on ? trackOn : "bg-slate-600"}`}>
          <span className={`inline-block h-2.5 w-2.5 transform rounded-full bg-white transition ${on ? "translate-x-3" : "translate-x-0.5"}`} />
        </span>
        {busy ? "Switching…" : on ? onLabel : offLabel}
      </button>
    </div>
  );
}

// A collapsible section. `defaultOpen` seeds the first visit; after that the
// operator's last choice wins (kept per section in localStorage — a per-device
// convenience, so every read is guarded).
function Section({ id, title, summary, defaultOpen = false, children }) {
  const key = `cfm.settings.${id}`;
  const [open, setOpen] = React.useState(() => {
    try {
      const v = localStorage.getItem(key);
      return v == null ? defaultOpen : v === "1";
    } catch { return defaultOpen; }
  });
  const toggle = () => {
    const next = !open;
    setOpen(next);
    try { localStorage.setItem(key, next ? "1" : "0"); } catch { /* ignore */ }
  };
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/40">
      <button onClick={toggle}
              className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-slate-900/70">
        <span className={`text-xs text-slate-500 transition ${open ? "rotate-90" : ""}`}>▶</span>
        <span className="text-sm font-semibold text-slate-200">{title}</span>
        {summary && <span className="ml-auto truncate text-xs text-slate-500">{summary}</span>}
      </button>
      {open && <div className="grid gap-4 border-t border-slate-800 p-4">{children}</div>}
    </div>
  );
}

// Strategy mode (per book). Index mode never runs the single-stock exit rules
// (kill switch, circuit breakers, whipsaw) or the position/sector/size limits, and
// never sells on its own; selling stays a manual action. Asks before switching.
function StrategyModeRow() {
  const [mode, setMode] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => {
    api.strategyMode().then((d) => setMode(d.mode)).catch((e) => setErr(e.message));
  }, []);
  const index = mode === "INDEX_ACCUMULATION";
  const toggle = async () => {
    const next = index ? "SINGLE_STOCK_LEGACY" : "INDEX_ACCUMULATION";
    const msg = index
      ? "Switch this account back to single-stock mode? The exit rules (kill switch, circuit breakers, whipsaw) and position limits come back on."
      : "Switch this account to index accumulation? The single-stock exit rules and position limits stop running, nothing is ever sold automatically, and partial-block share buys are allowed. Your trade history is unchanged.";
    if (!window.confirm(msg)) return;
    setBusy(true);
    setErr(null);
    try {
      const d = await api.setStrategyMode(next);
      setMode(d.mode);
      // The app shell shows/hides the single-stock tabs by mode.
      window.dispatchEvent(new CustomEvent("cfm-strategy-mode", { detail: { mode: d.mode } }));
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      <ToggleRow
        title="Strategy"
        desc={index
          ? "Index accumulation: build 100-share blocks of index funds and manage their calls. No automatic selling; no single-stock exit rules or position limits."
          : "Single-stock: the original scan → gate → exit rules, with the 2-position and sector limits."}
        on={index}
        busy={busy || !mode}
        onToggle={toggle}
        onLabel="Index accumulation"
        offLabel={mode ? "Single-stock" : "Strategy…"}
        onTone="border-emerald-500/50 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20"
        offTone="border-slate-500/50 bg-slate-500/10 text-slate-300 hover:bg-slate-500/20"
        trackOn="bg-emerald-500/70"
      />
      {err && <div className="pb-2 text-xs text-rose-300">{err}</div>}
    </div>
  );
}

// The Autopilot master switch, for index-mode books (whose Recommendations tab,
// where the full autopilot pop-up lives, is hidden). It only turns every
// unattended action on or off; each auto-roll still needs its own switch below.
// Put entry rules: v1 (before the Rules Spec) or v2 (the spec's put entry).
function PutRules() {
  const [s, setS] = React.useState(null);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => { api.cspRules().then(setS).catch((e) => setErr(e.message)); }, []);
  const pick = async (v) => {
    setErr(null);
    try { setS(await api.setCspRules(v)); } catch (e) { setErr(e.message); }
  };
  if (!s) return err ? <div className="text-xs text-rose-300">{err}</div> : null;
  const OPTS = [
    ["v1", "Current", "This week's put Mon–Wed; green slightly in the money; all free cash."],
    ["v2", "Rules Spec v2", "Thursday/Friday 5–9 days out (re-entry any day); green at the price; yellow/red the highest strike under the buy price; puts use at most 80% of free cash (50% in red)."],
  ];
  return (
    <div className="mb-2 rounded-xl border border-white/10 bg-slate-950/60 p-2">
      <div className="text-[13px] font-bold text-slate-200">🌱 Put entry rules</div>
      <div className="mt-1 grid gap-1 sm:grid-cols-2" role="radiogroup" aria-label="Put entry rules">
        {OPTS.map(([v, label, desc]) => (
          <button key={v} type="button" role="radio" aria-checked={s.version === v} onClick={() => pick(v)}
                  className={`rounded-lg border p-2 text-left ${s.version === v ? "border-emerald-500/60 bg-emerald-900/20" : "border-white/10 hover:bg-white/5"}`}>
            <div className="text-[12px] font-bold text-slate-100">{s.version === v ? "● " : "○ "}{label}</div>
            <div className="text-[11px] text-slate-400">{desc}</div>
          </button>
        ))}
      </div>
      <label className="mt-2 flex cursor-pointer items-start gap-2 rounded-lg border border-white/10 p-2">
        <input type="checkbox" checked={!!s.red_tranche} className="mt-0.5"
               onChange={async (e) => { setErr(null); try { setS(await api.setRedTranche(e.target.checked)); } catch (x) { setErr(x.message); } }} />
        <span>
          <span className="block text-[12px] font-bold text-slate-100">🔴 Red tranche</span>
          <span className="block text-[11px] text-slate-400">
            On a red fund you already hold, still suggest one-contract steps: at most one a week, three in 28 days,
            and only when the put's entry (strike − premium) is below your adjusted cost. Funds you don't hold stay blocked.
          </span>
        </span>
      </label>
      {s.red_tranche && (
        <label className="mt-1 flex cursor-pointer items-start gap-2 rounded-lg border border-white/10 p-2">
          <input type="checkbox" checked={!!s.red_tranche_new} className="mt-0.5"
                 onChange={async (e) => { setErr(null); try { setS(await api.setRedTrancheNew(e.target.checked)); } catch (x) { setErr(x.message); } }} />
          <span>
            <span className="block text-[12px] font-bold text-slate-100">Also start new funds on red</span>
            <span className="block text-[11px] text-slate-400">
              Let the red tranche open a red fund you don't hold yet — its first step is one contract, then it
              steps in the same way. Same limits: one a week, three in 28 days.
            </span>
          </span>
        </label>
      )}
      <div className="mt-1 text-[10px] text-slate-500">Every new put is still confirmed by you. Rolls aren't affected.</div>
      {err && <div className="mt-1 text-[11px] text-rose-300">{err}</div>}
    </div>
  );
}

function AutopilotRow() {
  const [s, setS] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => { api.getAutopilot().then(setS).catch((e) => setErr(e.message)); }, []);
  const on = s ? s.enabled !== false : false;
  const toggle = async () => {
    if (!on && !window.confirm("Turn Autopilot on? Only the auto-rolls you switch on below will act on their own (and only with Live trading on).")) return;
    setBusy(true); setErr(null);
    try {
      setS(await api.setAutopilot(!on));
      window.dispatchEvent(new Event("cfm:autopilot-changed"));
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  return (
    <div>
      <ToggleRow
        title="Autopilot"
        desc="The master switch for anything the app does on its own. Off = nothing acts unattended, whatever is switched on below."
        on={on} busy={busy || !s} onToggle={toggle}
        onLabel="On" offLabel={s ? "Off" : "Autopilot…"}
        onTone="border-emerald-500/50 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20"
        offTone="border-slate-700 bg-slate-800/60 text-slate-300 hover:bg-slate-800"
        trackOn="bg-emerald-500/70"
      />
      {err && <div className="pb-2 text-xs text-rose-300">{err}</div>}
    </div>
  );
}

export default function SettingsTab({ demo, modeBusy, onToggleDemo, posture, postureBusy,
                                     onTogglePosture, accountRegistry, accountId,
                                     onSelectAccount, onAccountsChanged, onLogout, lean = false }) {
  const [summary, setSummary] = React.useState(null);
  React.useEffect(() => {
    api.accountsSummary(true).then(setSummary).catch(() => setSummary(null));
  }, [accountRegistry, accountId]);

  const accounts = accountRegistry?.accounts || [];
  const activeLabel = accounts.find((a) => a.id === accountId)?.label || accountId || "";
  const accountSummary = accounts.length > 1
    ? `${accounts.length} accounts · viewing ${activeLabel}`
    : activeLabel ? `1 account · ${activeLabel}` : undefined;

  return (
    <div className="grid gap-4">
      <Card title="Trading">
        <div className="divide-y divide-slate-800">
          <StrategyModeRow key={accountId} />
          <ToggleRow
            title="Strike posture"
            desc="Aggressive sells weekly calls closer to the stock (more juice, less room). Conservative sells further out (less juice, more protection)."
            on={posture === "aggressive"}
            busy={postureBusy || !posture}
            onToggle={onTogglePosture}
            onLabel="Aggressive"
            offLabel={posture ? "Conservative" : "Posture…"}
            onTone="border-rose-500/50 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20"
            offTone="border-sky-500/50 bg-sky-500/10 text-sky-300 hover:bg-sky-500/20"
            trackOn="bg-rose-500/70"
          />
          <ToggleRow
            title="Data source"
            desc="Demo shows a seeded practice book; Live reads your real book. This only picks the data — sending orders to Schwab is the Live trading switch below. Switching reloads the app."
            on={demo}
            busy={modeBusy}
            onToggle={onToggleDemo}
            onLabel="Demo data"
            offLabel="Live data"
            onTone="border-amber-500/50 bg-amber-500/10 text-amber-300 hover:bg-amber-500/20"
            offTone="border-slate-700 bg-slate-800/60 text-slate-300 hover:bg-slate-800"
            trackOn="bg-amber-500/70"
          />
        </div>
      </Card>
      <LiveTradingSwitch />

      {lean && (
        <Section id="automation" title="Automation" summary="autopilot · put & call auto-roll" defaultOpen>
          <div className="divide-y divide-slate-800"><AutopilotRow key={accountId} /></div>
          <PutRules key={`rules-${accountId}`} />
          <PutAutoRoll key={`put-${accountId}`} />
          <CallAutoRoll key={`call-${accountId}`} />
          <RulesInForce key={`rif-${accountId}`} />
        </Section>
      )}

      {lean && (
        <Section id="goals" title="Freedom goals" summary="target · tax rate · paychecks · bonuses">
          <FreedomGoals key={accountId} />
        </Section>
      )}

      <Section id="accounts" title="Accounts & Schwab connection" summary={accountSummary}
               defaultOpen={accounts.length > 1}>
        <AccountsPanel registry={accountRegistry} summary={summary} activeId={accountId}
                       onSelect={onSelectAccount} onChanged={onAccountsChanged} />
      </Section>

      <Section id="notifications" title="Notifications"
               summary="push · email · which alerts fire">
        <AlertSettings />
      </Section>

      {lean && (
        <Section id="tradelog" title="Trade log" summary="every logged fill · corrections · restore a removed entry">
          <HistoryTab key={accountId} />
        </Section>
      )}

      <Section id="diagnostics" title="Diagnostics"
               summary="data sources · universe">
        <p className="text-xs text-slate-500">
          Read-only instruments for checking on the machine. Nothing here changes what the
          engine recommends or what the gates allow. The recommendation engine's trust
          scoreboard has moved to its own Recommendations tab.
        </p>
        <DataHealth />
      </Section>

      {onLogout && (
        <div className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-900/40 px-4 py-3">
          <div className="text-sm text-slate-400">Signed in to the CFM dashboard</div>
          <button type="button" onClick={onLogout}
                  className="rounded-full border border-rose-700/60 bg-rose-500/10 px-4 py-1.5 text-sm font-semibold text-rose-200 transition hover:bg-rose-500/20">
            Sign out
          </button>
        </div>
      )}
    </div>
  );
}
