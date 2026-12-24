import React from "react";
import { Box } from "./PracticeTrading.jsx";

// The order-form pieces the Day Trader's shares and micro futures screens share.

export const WHY = { entry: "your entry price", stop: "stop hit", target: "target hit", margin: "closed: deposit too low", roll: "closed: contract month ending" };

export function Field({ label, value, onChange, note }) {
  return (
    <label className="min-w-0 text-xs text-slate-300">{label}
      <input type="number" inputMode="decimal" min="0" step="any" value={value} onChange={(e) => onChange(e.target.value)}
             className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-base text-slate-100" />
      <span className="mt-0.5 block text-[11px] tabular-nums text-slate-400">{note}</span>
    </label>
  );
}

// One chart, always on screen, following the symbol picked. Keys on the pieces beside it
// must differ from each other as well as per symbol: siblings that share a key make React
// leave the old chart on the page.

/** ``jump`` scrolls to where ``ref`` is, for a position's Chart button further away. */
export function useJump() {
  const [jumps, setJumps] = React.useState(0);
  const ref = React.useRef(null);
  React.useEffect(() => { if (jumps) ref.current?.scrollIntoView({ block: "start" }); }, [jumps]);
  return [ref, () => setJumps((n) => n + 1)];
}

export function ChartButton({ symbol, onClick, className = "" }) {
  return (
    <button type="button" onClick={onClick} aria-label={`Go to the ${symbol} chart`}
            className={`shrink-0 rounded-lg bg-slate-800 px-3 py-2 text-sm font-semibold text-sky-200 ${className}`}>Chart</button>
  );
}

/** Trade now, or wait for a price. ``value`` is null for now, else the price typed. */
export function EntryPicker({ value, onChange, price }) {
  const last = React.useRef(null);
  const waiting = value != null;
  const pick = (on) => {
    if (waiting) last.current = value;
    onChange(on ? value ?? last.current ?? String(price) : null);
  };
  return (
    <div className="mb-3">
      <div className="flex items-center gap-2 text-xs text-slate-300">
        <span>Get in</span>
        {[["Now", false], ["At my price", true]].map(([label, on]) => (
          <button key={label} type="button" aria-pressed={waiting === on} disabled={on && !price} onClick={() => pick(on)}
                  className={`rounded-lg px-3 py-2 text-sm font-semibold ${waiting === on ? "bg-sky-500/25 text-slate-100" : "bg-slate-800 text-slate-300"}`}>{label}</button>
        ))}
      </div>
      {waiting && (
        <div className="mt-2">
          <Field label="Entry price" value={value} onChange={onChange} note="Set it, then you can close the app. It gets in at this price and out at your stop or target." />
        </div>
      )}
    </div>
  );
}

export function WaitingCard({ name, what, w, fmt, ends, busy, onCancel, onChart }) {
  return (
    <Box>
      <div className="flex items-center justify-between gap-2">
        <div className="tabular-nums">
          <div className="font-bold text-slate-100">{name} <span className="text-sky-300">waiting to {what}</span></div>
          <div className="text-xs text-slate-300">gets in at {fmt(w.price)} · now {fmt(w.now)}{w.now != null && `, ${fmt(Math.abs(w.now - w.price))} away`}</div>
          <div className="text-xs text-slate-300">then stop {fmt(w.stop)} · target {fmt(w.target)}</div>
          <div className="text-xs text-slate-400">Ends at {ends} if it hasn't filled.</div>
        </div>
        <div className="flex shrink-0 flex-col gap-1.5">
        <ChartButton symbol={name} onClick={onChart} />
        <button type="button" disabled={busy} onClick={onCancel}
                className="rounded-lg bg-slate-700 px-4 py-2 text-sm font-bold text-slate-100 disabled:opacity-40">Cancel</button>
        </div>
      </div>
    </Box>
  );
}

export const waitingLevels = (w) => [{ label: "Waiting entry", price: w.price, dash: "6 3" }, { label: "Stop", price: w.stop, dash: "2 3" }, { label: "Target", price: w.target, dash: "2 3" }];
