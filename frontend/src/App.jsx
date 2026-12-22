import React from "react";
import { api, setActiveAccount } from "./api.js";
import { ErrorBoundary, Modal } from "./components/ui.jsx";
import AlertsPanel from "./components/AlertsPanel.jsx";
import Navbar from "./components/Navbar.jsx";
import TickerStrip from "./components/TickerStrip.jsx";
import GateTelemetry from "./components/GateTelemetry.jsx";
import ShadowCalibration from "./components/ShadowCalibration.jsx";
import DryPowderSleeve from "./components/DryPowderSleeve.jsx";
import Login from "./components/Login.jsx";
import SchwabStatus from "./components/SchwabStatus.jsx";
import ExecuteTab from "./components/ExecuteTab.jsx";
import PositionTracker from "./components/PositionTracker.jsx";
import HistoryTab from "./components/HistoryTab.jsx";
import ReadyToEnter from "./components/ReadyToEnter.jsx";
import ScanProgress from "./components/ScanProgress.jsx";
import Overview from "./components/Overview.jsx";
import RecommendationsTab from "./components/RecommendationsTab.jsx";
import SettingsTab from "./components/SettingsTab.jsx";
import PayoutsTab from "./components/PayoutsTab.jsx";
import PnLTab from "./components/PnLTab.jsx";
import DayTradePanel from "./components/DayTradePanel.jsx";
import IndexShadow from "./components/IndexShadow.jsx";
import IndexRollAdvice from "./components/IndexRollAdvice.jsx";
import FreedomGame from "./components/FreedomGame.jsx";
import DayTraderGame from "./components/DayTraderGame.jsx";
import AccountSwitcher from "./components/AccountSwitcher.jsx";

// "Calibration" is a DIAGNOSTIC surface, deliberately its own tab and
// deliberately off the daily monitoring path (Overview / Scan): the gate
// rejection telemetry must be reached on purpose, never encountered while
// deciding an entry, where it could subtly pressure the decision.
//
// "Day Trade" is its own tab, not stacked into Calibration like DryPowderSleeve:
// unlike that shadow sleeve, the day-trade engine takes real (paper) trades and
// has its own daily rhythm (screener, signal feed, trade log) worth a dedicated
// monitoring surface, not a diagnostic one.
// The app is centered on index accumulation: "Freedom" (the Cashflow game) is the
// landing screen for every book, and the index tabs come first. The single-stock
// tools are hidden while the book is in INDEX_ACCUMULATION mode (they come back
// when the book is switched to single-stock in Settings). Hiding is display only;
// the book's mode is still the operator's switch.
// The Fund Deck lives inside Freedom now (its 🃏 Deck screen); links that still
// name the old tab (alerts, ?tab=Fund Deck) open that screen.
const FREEDOM_SCENES = { "Fund Deck": "deck" };
const DAY_TRADER = "Day Trader"; // the second game (play money) — ?tab=Day Trader opens it
const isTarget = (t) => TABS.includes(t) || t in FREEDOM_SCENES || t === DAY_TRADER;
const TABS = ["Freedom", "Positions", "History", "Payouts", "P/L", "Overview", "Recommendations", "Scan", "Day Trade", "Calibration", "Settings"];
const SINGLE_STOCK_TABS = new Set(["Recommendations", "Scan", "Day Trade", "Calibration"]);
// An INDEX book is run from Freedom: the only other screen is Settings (with the
// trade log inside it). Positions and the order ticket still open when Freedom
// sends you there (a roll that isn't one tap, the full ticket), with a way back.
// The old dashboard tabs map onto Freedom: the money views are the Bank, the trade
// history is Settings' Trade log. Single-stock books keep the full dashboard.
const LEAN_TABS = new Set(["Settings", "Positions"]);
const LEAN_REDIRECT = { Payouts: "bank", "P/L": "bank", Overview: "bank" };
const openSettingsSection = (id) => {
  try { localStorage.setItem(`cfm.settings.${id}`, "1"); } catch { /* ignore */ }
};
// Two app views over the same data: "freedom" (the game, its own screen with no
// dashboard navigation) and "dashboard" (the tabs). "daytrader" is a separate game
// with its own play-money data. Which one is open is a per-device convenience;
// Freedom is the default.
const VIEW_KEY = "cfm-view";
function readView() {
  try { const v = localStorage.getItem(VIEW_KEY); return v === "dashboard" || v === "daytrader" ? v : "freedom"; } catch { return "freedom"; }
}

export default function App() {
  const [tab, setTab] = React.useState("Positions");
  const [view, setViewState] = React.useState(readView);
  const setView = React.useCallback((v) => {
    setViewState(v);
    try { localStorage.setItem(VIEW_KEY, v); } catch { /* ignore */ }
  }, []);
  const [indexMode, setIndexMode] = React.useState(false);
  const visibleTabs = React.useMemo(
    () => (indexMode ? TABS.filter((t) => !SINGLE_STOCK_TABS.has(t)) : TABS), [indexMode]);
  const [regimeStatus, setRegimeStatus] = React.useState("unknown");
  // The order flow: a non-null value renders the entry-gate + ticket view over
  // the current tab (ticker may be "" for a blank gate). Cleared on tab change.
  const [execute, setExecute] = React.useState(null);
  const [execNonce, setExecNonce] = React.useState(0);
  const [demo, setDemo] = React.useState(false);
  const [modeBusy, setModeBusy] = React.useState(false);
  // Accounts (books). `accountRegistry` is the list + the server's persisted
  // choice; `accountId` is the book THIS tab reads, sent as a header on every
  // request (see api.js) so two tabs can watch two accounts at once.
  const [accountRegistry, setAccountRegistry] = React.useState(null);
  const [accountId, setAccountId] = React.useState(null);
  const [accountBusy, setAccountBusy] = React.useState(false);
  // Bumped on every account switch: the tab panels are keyed on it, so switching
  // books remounts them and every panel refetches against the new store.
  const [accountNonce, setAccountNonce] = React.useState(0);
  const [posture, setPosture] = React.useState(null);
  const [postureBusy, setPostureBusy] = React.useState(false);
  // null = still checking, true = signed in (or auth disabled), false = show login.
  const [authed, setAuthed] = React.useState(null);
  // Navbar bell: the number of alerts the operator has NOT read yet. Seen
  // alerts stay active server-side until their condition clears, but they no
  // longer count here — the bell means "something new", not "something true".
  const [alertCount, setAlertCount] = React.useState(0);
  // The alerts drawer (a modal over whatever tab is open) — the bell opens it.
  const [alertsOpen, setAlertsOpen] = React.useState(false);
  // Deep-link intent for the Positions tab: {action:"roll"|"focus", ticker, reason, id}.
  // Set from the ?action=…&ticker=… URL (a tapped push notification) or an
  // in-app "Act" click, so an alert lands you on the prefilled ticket, not a tab.
  const [positionIntent, setPositionIntent] = React.useState(null);
  // Bumped when the detached background scan finishes, so the Scan panels reload
  // with the freshly-warmed data (see ScanProgress).
  const [scanNonce, setScanNonce] = React.useState(0);
  // Whether a full-universe sweep is in flight, lifted out of ScanProgress. The
  // panels that read that sweep hold their fetch while it runs instead of racing
  // it — see ReadyToEnter.
  const [scanRunning, setScanRunning] = React.useState(false);
  // Build identity shown in the footer (version · commit). Fetched once; the
  // /api/version endpoint is open, so this works before/without a session too.
  const [version, setVersion] = React.useState(null);

  // Navbar bell badge: poll the unseen-alert count once a minute. An older
  // backend without unacknowledged_count falls back to counting the flags.
  const pollAlerts = React.useCallback(() =>
    api.alerts().then((a) => {
      const n = a.unacknowledged_count != null
        ? a.unacknowledged_count
        : (a.active || []).filter((x) => !x.acknowledged).length;
      setAlertCount(n);
    }).catch(() => {}), []);
  React.useEffect(() => {
    if (authed !== true) return;
    let stop = false;
    const poll = () => { if (!stop) pollAlerts(); };
    poll();
    const id = setInterval(poll, 60000);
    return () => { stop = true; clearInterval(id); };
  }, [authed, execNonce, accountNonce, pollAlerts]);

  React.useEffect(() => {
    api.version().then(setVersion).catch(() => {});
  }, []);

  // The book's strategy mode decides which tabs show (fetched per account, and
  // updated live when Settings flips it).
  // An index book opens on Freedom unless a deep link (a tapped push) already
  // sent this load somewhere.
  const deepLinked = React.useRef(false);
  const landed = React.useRef(false);
  React.useEffect(() => {
    if (!authed) return;
    let live = true;
    api.strategyMode()
      .then((m) => {
        if (!live) return;
        const index = m.mode === "INDEX_ACCUMULATION";
        setIndexMode(index);
        if (index && !deepLinked.current && !landed.current) { setTab("Settings"); if (readView() !== "daytrader") setView("freedom"); }
        landed.current = true;
      })
      .catch(() => {});
    const onMode = (e) => setIndexMode(e.detail?.mode === "INDEX_ACCUMULATION");
    window.addEventListener("cfm-strategy-mode", onMode);
    return () => { live = false; window.removeEventListener("cfm-strategy-mode", onMode); };
  }, [authed, accountNonce, setView]);

  // A tab an index book doesn't show (e.g. an old ?tab=Scan push link, or a
  // dashboard tab left open from before) lands on Freedom.
  React.useEffect(() => {
    if (indexMode && !LEAN_TABS.has(tab)) { setTab("Settings"); setView("freedom"); }
  }, [indexMode, tab, setView]);

  React.useEffect(() => {
    api.authStatus()
      .then((s) => setAuthed(!s.required || s.authenticated))
      .catch(() => setAuthed(false));
    const onAuthRequired = () => setAuthed(false);
    window.addEventListener("auth-required", onAuthRequired);
    return () => window.removeEventListener("auth-required", onAuthRequired);
  }, []);

  const goToTab = React.useCallback((t) => {
    setExecute(null); // leaving the order flow — a tab tap always lands on the tab
    if (t === DAY_TRADER) { setView("daytrader"); return; }
    if (indexMode && t === "History") {
      openSettingsSection("tradelog");
      t = "Settings";
    }
    const scene = FREEDOM_SCENES[t] || (indexMode ? LEAN_REDIRECT[t] : undefined);
    if (t === "Freedom" || scene || (indexMode && !LEAN_TABS.has(t))) {
      if (scene) {
        try { localStorage.setItem("cfm-game-scene", scene); } catch { /* ignore */ }
        window.dispatchEvent(new CustomEvent("cfm-game-scene", { detail: { scene } }));
      }
      setView("freedom");
      return;
    }
    setView("dashboard");
    setTab(t);
  }, [setView, indexMode]);

  // Route an alert action (from a tapped push or an in-app "Act" click) to the
  // Positions tab with a prefilled intent. Each call gets a fresh id so the same
  // ticker/action re-triggers the modal. recId (optional) is the recommendation
  // that staged the action — it travels with the intent into the roll ticket so
  // the resulting execution carries source_rec_id (trust-layer matching).
  const goToAction = React.useCallback((action, ticker, reason, recId) => {
    if (!action || !ticker) return;
    deepLinked.current = true;
    // "enter" is the one action with no position to land on — it opens the
    // entry-gate + order-ticket flow directly, carrying the rec id with it.
    setView("dashboard");
    if (action === "enter") {
      setExecute({ ticker, recId, id: Date.now() });
      return;
    }
    setPositionIntent({ action, ticker, reason, recId, id: Date.now() });
    setExecute(null);
    setTab("Positions");
  }, [setView]);

  // On load: a ?action=…&ticker=… deep link (the push's target URL). Consume it
  // and strip the query so a refresh doesn't replay the action.
  React.useEffect(() => {
    if (authed !== true) return;
    const params = new URLSearchParams(window.location.search);
    const action = params.get("action");
    const ticker = params.get("ticker");
    if (action && ticker) {
      goToAction(action, ticker, params.get("reason") || undefined, params.get("rec_id") || undefined);
      params.delete("action"); params.delete("ticker"); params.delete("reason"); params.delete("rec_id");
      const qs = params.toString();
      window.history.replaceState({}, "", window.location.pathname + (qs ? `?${qs}` : ""));
    }
    // A ?tab=… deep link (e.g. the monthly-payout push targets /?tab=Payouts):
    // land on that tab, then strip the query so a refresh doesn't re-force it.
    const target = params.get("tab");
    if (target && isTarget(target)) {
      deepLinked.current = true;
      goToTab(target);
      // A scan-transition push targets /?tab=Scan — the Scan tab itself, since
      // the per-name universe row it used to open no longer exists in the UI.
      // Any stray ticker on such a link is dropped rather than left in the URL.
      params.delete("ticker");
      params.delete("tab");
      const qs = params.toString();
      window.history.replaceState({}, "", window.location.pathname + (qs ? `?${qs}` : ""));
    }
    // In-app "Act" clicks from the Alerts panel (and recommendation-card
    // Execute buttons, which additionally carry rec_id) dispatch this event.
    const onAction = (e) =>
      goToAction(e.detail?.action, e.detail?.ticker, e.detail?.reason, e.detail?.rec_id);
    // A tab-targeted alert (payout ready, scan transition) asks for a tab.
    const onNavigate = (e) => {
      const t = e.detail?.tab;
      if (t && isTarget(t)) goToTab(t);
    };
    window.addEventListener("cfm-action", onAction);
    window.addEventListener("cfm-navigate", onNavigate);
    return () => {
      window.removeEventListener("cfm-action", onAction);
      window.removeEventListener("cfm-navigate", onNavigate);
    };
  }, [authed, goToAction, goToTab]);

  React.useEffect(() => {
    if (authed !== true) return;
    api.mode().then((m) => setDemo(!!m.demo)).catch(() => {});
  }, [authed]);

  // Load the account registry once signed in. A ?account=… deep link (an alert
  // push is raised against ONE book) wins over the server's persisted choice, so
  // a tapped notification lands on the account the alert is about.
  const loadAccounts = React.useCallback(async () => {
    const registry = await api.accounts();
    setAccountRegistry(registry);
    return registry;
  }, []);

  React.useEffect(() => {
    if (authed !== true) return;
    loadAccounts()
      .then((registry) => {
        const params = new URLSearchParams(window.location.search);
        const requested = params.get("account");
        const known = (registry.accounts || []).some((a) => a.id === requested);
        const id = known ? requested : registry.active;
        setActiveAccount(id);
        setAccountId(id);
        if (known) {
          params.delete("account");
          const qs = params.toString();
          window.history.replaceState({}, "", window.location.pathname + (qs ? `?${qs}` : ""));
        }
      })
      .catch(() => {}); // an older backend has no accounts endpoint — stay single-book
  }, [authed, loadAccounts]);

  // Switch the book this tab reads. The server's persisted choice moves too, so
  // background alerting/reconciliation reporting and the next session agree with
  // what's on screen.
  const switchAccount = React.useCallback(async (id) => {
    if (!id || id === accountId) return;
    setAccountBusy(true);
    try {
      setActiveAccount(id);          // every subsequent request carries the header
      setAccountId(id);
      await api.setActiveAccountOnServer(id).catch(() => {});
      await loadAccounts().catch(() => {});
      setExecute(null);              // an order ticket belongs to the book it was opened in
      setPositionIntent(null);
      setAccountNonce((n) => n + 1); // remount the tabs -> every panel refetches
    } finally {
      setAccountBusy(false);
    }
  }, [accountId, loadAccounts]);

  React.useEffect(() => {
    if (authed !== true) return;
    api.strikePosture().then((p) => setPosture(p.posture)).catch(() => {});
  }, [authed, demo, accountNonce]); // re-read on demo/live/account switch — posture is per-store

  async function logout() {
    try {
      await api.logout();
    } finally {
      setAuthed(false);
    }
  }

  async function toggleDemo() {
    setModeBusy(true);
    try {
      await api.setMode(!demo); // seeds the demo store on first switch-on
      window.location.reload(); // refetch every tab against the newly active source
    } catch {
      setModeBusy(false);
    }
  }

  async function togglePosture() {
    const next = posture === "aggressive" ? "conservative" : "aggressive";
    setPostureBusy(true);
    try {
      const r = await api.setStrikePosture(next);
      setPosture(r.posture);
    } catch {
      // leave the previous posture displayed on failure
    } finally {
      setPostureBusy(false);
    }
  }

  // Open the entry-gate + order-ticket flow (from a scan pick, a position card,
  // an ENTER recommendation card, or the blank "check a ticker" button on Scan).
  // recId (optional) is the recommendation that staged the entry — it rides into
  // the order payload as source_rec_id, the same way a roll's does.
  function openTicket(ticker = "", recId = undefined) {
    setView("dashboard");
    setExecute({ ticker, recId, id: Date.now() });
  }

  if (authed === null) {
    return (
      <div className="flex min-h-full items-center justify-center bg-slate-950 text-sm text-slate-500">
        Loading…
      </div>
    );
  }
  if (!authed) return <Login onSuccess={() => setAuthed(true)} />;

  // The Day Trader game: play money, nothing shared with Freedom or the book.
  if (view === "daytrader" && !execute) {
    return (
      <div className="min-h-full bg-slate-950 text-slate-100">
        <ErrorBoundary key={`daytrader:${accountNonce}`} label="Day Trader">
          <DayTraderGame
            banner={<SchwabStatus demo={demo} />}
            onOpenFreedom={() => goToTab("Freedom")}
            accountSwitcher={
              <AccountSwitcher accounts={accountRegistry?.accounts} activeId={accountId} busy={accountBusy}
                               onSelect={switchAccount}
                               onManage={() => { openSettingsSection("accounts"); goToTab("Settings"); }} />
            }
          />
        </ErrorBoundary>
      </div>
    );
  }

  // The Freedom app view: the game is the whole screen, reading the same data
  // the dashboard uses. Anything that needs a dashboard screen (an order ticket,
  // Positions, Settings) switches views.
  if (view === "freedom" && !execute) {
    return (
      <div className="min-h-full bg-slate-950 text-slate-100">
        <ErrorBoundary key={`freedom:${accountNonce}`} label="Freedom">
          <FreedomGame
            key={`freedom:${accountNonce}:${execNonce}`}
            banner={<SchwabStatus demo={demo} />}
            onOpenTicket={openTicket}
            onAction={goToAction}
            onNavigate={goToTab}
            lean={indexMode}
            onOpenDayTrader={() => goToTab(DAY_TRADER)}
            onOpenDashboard={() => goToTab(indexMode ? "Settings" : tab)}
            accountSwitcher={
              <AccountSwitcher accounts={accountRegistry?.accounts} activeId={accountId} busy={accountBusy}
                               onSelect={switchAccount} always compact
                               onManage={() => { openSettingsSection("accounts"); goToTab("Settings"); }} />
            }
          />
        </ErrorBoundary>
      </div>
    );
  }

  const alertsModal = alertsOpen && (
    <Modal onClose={() => setAlertsOpen(false)} maxWidth="max-w-3xl">
      <div className="max-h-[85vh] overflow-y-auto rounded-xl">
        <AlertsPanel onChanged={pollAlerts} onNavigate={() => setAlertsOpen(false)} />
      </div>
    </Modal>
  );

  // An index book: Settings (or the screen Freedom sent you to) under a slim
  // header whose main button goes back to Freedom.
  if (indexMode) {
    const title = execute ? "Order ticket" : tab === "Positions" ? "Positions" : "Settings";
    return (
      <div className="min-h-full bg-slate-950 text-slate-100">
        <nav className="sticky top-0 z-20 border-b border-slate-800 bg-slate-950/90 backdrop-blur"
             style={{ paddingTop: "env(safe-area-inset-top)" }}>
          <div className="mx-auto flex max-w-5xl items-center gap-2 px-3 py-2.5">
            <button type="button" onClick={() => goToTab("Freedom")}
                    className="flex shrink-0 items-center gap-1.5 rounded-full bg-emerald-500/15 px-3 py-1.5 text-sm font-bold text-emerald-200 hover:bg-emerald-500/25">
              ← 🗺️ Freedom
            </button>
            <span className="min-w-0 truncate text-sm font-semibold text-slate-300">{title}</span>
            <div className="ml-auto flex shrink-0 items-center gap-2">
              <AccountSwitcher accounts={accountRegistry?.accounts} activeId={accountId} busy={accountBusy}
                               onSelect={switchAccount}
                               onManage={() => { openSettingsSection("accounts"); setTab("Settings"); setExecute(null); setAccountNonce((n) => n + 1); }} />
              <button type="button" onClick={() => setAlertsOpen(true)}
                      title={alertCount ? `${alertCount} new alert${alertCount === 1 ? "" : "s"}` : "Alerts — nothing new"}
                      className={`rounded-full border px-2.5 py-1.5 text-xs font-semibold ${alertCount ? "border-rose-500/50 bg-rose-500/10 text-rose-300" : "border-slate-700 bg-slate-800/60 text-slate-400"}`}>
                🔔{alertCount ? ` ${alertCount}` : ""}
              </button>
            </div>
          </div>
        </nav>
        {alertsModal}
        <main className="mx-auto max-w-5xl px-3 py-4 sm:px-4 sm:py-6">
          <SchwabStatus demo={demo} />
          <ErrorBoundary key={execute ? `execute:${execute.id}` : `lean:${tab}:${accountNonce}`}
                         label={execute ? "The order ticket" : title}>
            {execute ? (
              <ExecuteTab key={execute.id} initialTicker={execute.ticker} sourceRecId={execute.recId}
                          onBack={() => { setExecute(null); setView("freedom"); }}
                          onExecuted={() => setExecNonce((n) => n + 1)} />
            ) : tab === "Positions" ? (
              <PositionTracker key={`${accountNonce}:${execNonce}`} intent={positionIntent}
                               onIntentHandled={() => setPositionIntent(null)}
                               onOpenTicket={openTicket} />
            ) : (
              <SettingsTab key={`settings:${accountNonce}`} lean demo={demo} modeBusy={modeBusy}
                           onToggleDemo={toggleDemo}
                           posture={posture} postureBusy={postureBusy}
                           onTogglePosture={togglePosture}
                           accountRegistry={accountRegistry} accountId={accountId}
                           onSelectAccount={switchAccount}
                           onAccountsChanged={loadAccounts} onLogout={logout} />
            )}
          </ErrorBoundary>
        </main>
      </div>
    );
  }

  return (
    <div className="min-h-full bg-slate-950 text-slate-100">
      <Navbar tabs={visibleTabs} active={tab} onChange={goToTab} regimeStatus={regimeStatus}
              alertCount={alertCount}
              onAlertsClick={() => setAlertsOpen(true)}
              accounts={accountRegistry?.accounts}
              accountId={accountId} accountBusy={accountBusy}
              onSelectAccount={switchAccount}
              onManageAccounts={() => goToTab("Settings")}>
        {/* Keyed on the account and on fills so it refetches when either changes. */}
        <TickerStrip key={`${accountNonce}:${execNonce}`} />
      </Navbar>
      {alertsOpen && (
        <Modal onClose={() => setAlertsOpen(false)} maxWidth="max-w-3xl">
          {/* The list can run long on a busy day — scroll inside the drawer so
              the header (count, Mark all seen) stays reachable. */}
          <div className="max-h-[85vh] overflow-y-auto rounded-xl">
            <AlertsPanel onChanged={pollAlerts} onNavigate={() => setAlertsOpen(false)} />
          </div>
        </Modal>
      )}
      <main className="mx-auto max-w-7xl px-3 py-4 sm:px-4 sm:py-6">
        <SchwabStatus demo={demo} />
        {/* One boundary around the tab content, keyed on the view: a render throw
            inside a tab (or the order ticket) degrades to a single error card
            instead of tearing down the whole app, and the nav above stays live so
            switching tabs remounts the boundary and clears the error. */}
        <ErrorBoundary key={execute ? `execute:${execute.id}` : `tab:${tab}`}
                       label={execute ? "The order ticket" : tab}>
        {execute ? (
          <ExecuteTab
            key={execute.id}
            initialTicker={execute.ticker}
            sourceRecId={execute.recId}
            onBack={() => setExecute(null)}
            onExecuted={() => setExecNonce((n) => n + 1)}
          />
        ) : (
          <>
            {tab === "Overview" && (
              <Overview
                key={`overview:${accountNonce}`}
                onNavigate={goToTab}
                onSelectStock={openTicket}
                onAction={goToAction}
                onRegimeStatus={setRegimeStatus}
                accountId={accountId}
                accountNonce={accountNonce}
                onSelectAccount={switchAccount}
              />
            )}
            {tab === "Recommendations" && (
              <RecommendationsTab
                key={`${accountNonce}:${execNonce}`}
                onNavigate={goToTab}
                onSelectStock={openTicket}
                onAction={goToAction}
              />
            )}
            {tab === "Scan" && (
              <div className="grid gap-4">
                <ScanProgress onComplete={() => setScanNonce((n) => n + 1)}
                              onRunningChange={setScanRunning} />
                <ReadyToEnter onSelectStock={openTicket} refreshKey={scanNonce}
                              scanRunning={scanRunning} />
                <button
                  onClick={() => openTicket("")}
                  className="rounded-lg border border-slate-800 bg-slate-900/40 px-4 py-2 text-left text-sm text-slate-400 hover:bg-slate-900/70"
                >
                  Check any ticker — entry gate &amp; order ticket →
                </button>
              </div>
            )}
            {tab === "Positions" && (
              <PositionTracker key={`${accountNonce}:${execNonce}`} intent={positionIntent}
                               onIntentHandled={() => setPositionIntent(null)}
                               onOpenTicket={openTicket} />
            )}
            {tab === "History" && <HistoryTab key={`${accountNonce}:${execNonce}`} />}
            {tab === "P/L" && <PnLTab key={`${accountNonce}:${execNonce}`} />}
            {tab === "Payouts" && <PayoutsTab key={`${accountNonce}:${execNonce}`} />}
            {tab === "Day Trade" && <DayTradePanel key={accountNonce} />}
            {tab === "Calibration" && (
              <div className="space-y-4">
                <IndexShadow key={accountNonce} />
                <IndexRollAdvice key={`roll-${accountNonce}`} />
                <GateTelemetry />
                <ShadowCalibration />
                <DryPowderSleeve />
              </div>
            )}
            {tab === "Settings" && (
              <SettingsTab demo={demo} modeBusy={modeBusy} onToggleDemo={toggleDemo}
                           posture={posture} postureBusy={postureBusy}
                           onTogglePosture={togglePosture}
                           accountRegistry={accountRegistry} accountId={accountId}
                           onSelectAccount={switchAccount}
                           onAccountsChanged={loadAccounts} onLogout={logout} />
            )}
          </>
        )}
        </ErrorBoundary>
      </main>
      <footer
        className="mx-auto max-w-7xl px-4 pb-8 pt-4 text-center text-xs text-slate-600"
        style={{ paddingBottom: "calc(2rem + env(safe-area-inset-bottom))" }}
      >
        <div>CFM dashboard · scan → gate → execute → track · state.json is the source of truth</div>
        {version?.version && (
          <div className="mt-1 text-slate-700" title={version.built_at ? `Built ${version.built_at}` : undefined}>
            v{version.display || version.version}
            {version.commit ? ` · ${version.commit}` : ""}
          </div>
        )}
      </footer>
    </div>
  );
}
