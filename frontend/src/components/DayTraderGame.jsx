import React from "react";
import PracticeTrading from "./PracticeTrading.jsx";
import PracticeFutures from "./PracticeFutures.jsx";

// Day Trader: a second game next to Freedom, on its own screen. Freedom is the real
// book; this one is play money (backend/practice_trading.py) and shares nothing
// with it — no XP, no blocks, no cash.
const MARKETS = [["shares", "Stocks & funds"], ["futures", "Micro futures"]];
const MARKET_KEY = "cfm-daytrader-market";
function readMarket() {
  try { return localStorage.getItem(MARKET_KEY) === "futures" ? "futures" : "shares"; } catch { return "shares"; }
}

export default function DayTraderGame({ onOpenFreedom, accountSwitcher = null, banner }) {
  const [market, setMarketState] = React.useState(readMarket);
  const setMarket = (m) => {
    setMarketState(m);
    try { localStorage.setItem(MARKET_KEY, m); } catch { /* ignore */ }
  };
  return (
    <div className="flex min-h-screen flex-col bg-gradient-to-b from-cyan-950 via-slate-950 to-slate-950">
      <header className="sticky top-0 z-40 border-b border-cyan-400/20 bg-slate-950/90 backdrop-blur"
              style={{ paddingTop: "env(safe-area-inset-top)" }}>
        <div className="mx-auto flex max-w-2xl items-center gap-2 px-3 py-2.5">
          <div className="min-w-0 flex-1">
            <h1 className="truncate text-lg font-black tracking-tight text-slate-100">🎮 Day Trader</h1>
            <div className="text-[11px] font-semibold text-cyan-300">Play money, live prices</div>
          </div>
          {accountSwitcher}
          <button type="button" onClick={onOpenFreedom}
                  className="shrink-0 rounded-full bg-emerald-500/15 px-3 py-2 text-sm font-bold text-emerald-200">
            🗺️ Freedom
          </button>
        </div>
      </header>
      <main className="mx-auto w-full max-w-2xl flex-1 px-3 pb-[max(2rem,env(safe-area-inset-bottom))] pt-3">
        {banner}
        <div className="mb-3 rounded-xl border border-sky-500/50 bg-sky-500/10 px-3 py-2 text-sm text-sky-100">
          <b>Play money.</b> Nothing here places a real order or touches your Schwab account.
        </div>
        <div className="mb-3 grid grid-cols-2 gap-1 rounded-xl bg-slate-900 p-1">
          {MARKETS.map(([id, label]) => (
            <button key={id} type="button" onClick={() => setMarket(id)} aria-pressed={market === id}
                    className={`rounded-lg py-2 text-sm font-semibold ${market === id ? "bg-cyan-500/25 text-cyan-100" : "text-slate-400"}`}>{label}</button>
          ))}
        </div>
        {market === "futures" ? <PracticeFutures /> : <PracticeTrading />}
      </main>
    </div>
  );
}
