import React from "react";
import PracticeTrading from "./PracticeTrading.jsx";

// Day Trader: a second game next to Freedom, on its own screen. Freedom is the real
// book; this one is play money (backend/practice_trading.py) and shares nothing
// with it — no XP, no blocks, no cash.
export default function DayTraderGame({ onOpenFreedom, accountSwitcher = null, banner }) {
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
        <PracticeTrading />
      </main>
    </div>
  );
}
