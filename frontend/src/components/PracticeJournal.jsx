import React from "react";
import { api } from "../api.js";
import { ErrorState, Loading, useApi } from "./ui.jsx";
import { Box, Figure, gain, tone, usd, when } from "./PracticeTrading.jsx";

// The Day Trader journal (backend/practice_journal.py): what the chart said at each
// entry, how the trade ended, and which conditions have been making or losing money.

const MARKETS = [["", "All"], ["futures", "Micro futures"], ["shares", "Stocks & funds"]];
const TREND = { with: "with the trend", against: "against the trend", mixed: "mixed trend" };
const share = (r) => `${Math.round((r.wins / r.trades) * 100)}%`;
const length = (t) => {
  const m = Math.round((Date.parse(t.closed) - Date.parse(t.opened)) / 60000);
  return m < 1 ? "under a minute" : m < 90 ? `${m} min` : `${(m / 60).toFixed(1)} hours`;
};

function Group({ title, rows, few }) {
  return (
    <div>
      <h3 className="mb-1 text-sm font-bold text-slate-200">{title}</h3>
      {title === "Checklist" && <p className="mb-1 text-xs text-slate-400">With the trend, 5 or more tools agree, a pullback entry, and enough room to the cap.</p>}
      <table className="w-full text-sm tabular-nums">
        <thead><tr className="text-xs text-slate-400"><th className="text-left font-normal"><span className="sr-only">{title}</span></th>
          <th className="w-14 text-right font-normal">Trades</th><th className="w-12 text-right font-normal">Won</th><th className="w-24 text-right font-normal">Average</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.name} className={`border-t border-slate-800 ${r.trades < few ? "text-slate-400" : "text-slate-100"}`}>
              <td className="py-1.5 pr-2">{r.name}</td><td className="text-right">{r.trades}</td><td className="text-right">{share(r)}</td>
              <td className={`text-right ${r.trades < few ? "" : tone(r.average)}`}>{gain(r.average)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Trade({ t, onSaved }) {
  const [editing, setEditing] = React.useState(false);
  const [text, setText] = React.useState(t.note);
  const [error, setError] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const save = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.practiceJournalNote(t.id, text);
      await onSaved();
      setEditing(false);
    } catch (err) { setError(err.message); } finally { setBusy(false); }
  };
  const s = t.seen;
  return (
    <div className="border-t border-slate-800 py-2 text-sm first:border-t-0">
      <div className="flex justify-between gap-2 tabular-nums">
        <span className="text-slate-100"><b>{t.symbol}</b> {t.side} {t.size}, {t.entry.toLocaleString()} → {t.exit.toLocaleString()}</span>
        <b className={tone(t.pnl)}>{gain(t.pnl)}</b>
      </div>
      <p className="text-xs text-slate-400">{when(t.opened)} · {length(t)} · {t.ended.toLowerCase()}</p>
      <p className="text-xs text-slate-300">
        {s ? `${s.setup}, ${TREND[s.trend]}, ${s.agree} of ${s.of} agreed${s.near ? `, near ${s.near}` : ""}${s.room === "tight" ? ", little room" : ""} (${s.frame}m chart)` : "The chart's reading wasn't recorded for this one."}
      </p>
      {editing ? (
        <form onSubmit={save} className="mt-1.5 flex gap-2">
          <input value={text} onChange={(e) => setText(e.target.value)} maxLength={500} autoFocus aria-label="Note" placeholder="Why did you take it? What would you change?"
                 className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-base text-slate-100" />
          <button type="submit" disabled={busy} className="rounded-lg bg-slate-700 px-3 text-sm font-semibold text-slate-100 disabled:opacity-40">Save</button>
        </form>
      ) : (
        <p className="text-xs">
          {t.note && <span className="text-slate-200">“{t.note}” </span>}
          {t.id && <button type="button" onClick={() => setEditing(true)} className="py-1 text-sky-300 underline">{t.note ? "Edit note" : "Add a note"}</button>}
        </p>
      )}
      {error && <p role="alert" className="text-xs text-rose-300">{error}</p>}
    </div>
  );
}

export default function PracticeJournal() {
  const [market, setMarket] = React.useState("");
  const { data: d, error, loading, reload } = useApi(() => api.practiceJournal(market), [market]);
  if (!d && loading) return <Loading label="Opening your journal…" />;
  if (!d) return <ErrorState error={error} onRetry={reload} />;
  const s = d.summary;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1.5">
        {MARKETS.map(([id, label]) => (
          <button key={id} type="button" onClick={() => setMarket(id)} aria-pressed={market === id}
                  className={`rounded-lg px-3 py-2 text-xs font-semibold ${market === id ? "bg-sky-500/25 text-sky-100" : "bg-slate-800 text-slate-300"}`}>{label}</button>
        ))}
      </div>
      {error && <p className="text-xs text-amber-300">Couldn't refresh: {error}</p>}
      {!s ? (
        <Box><p className="text-sm text-slate-300">No finished trades yet. Each one shows up here once it closes, with what the chart was saying when you got in.</p></Box>
      ) : (
        <>
          <Box>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Figure label={`Total from ${s.trades} trade${s.trades === 1 ? "" : "s"}`} value={gain(s.total)} cls={tone(s.total)} />
              <Figure label="Average trade" value={gain(s.average)} cls={tone(s.average)} />
              <Figure label="Average win" value={s.average_win == null ? "—" : usd(s.average_win)} />
              <Figure label="Average loss" value={s.average_loss == null ? "—" : usd(s.average_loss)} />
            </div>
            <p className="mt-2 text-sm text-slate-300">
              You've won {share(s)} of your trades.{s.needed != null && ` With wins and losses this size, you need about ${Math.round(s.needed)}% to break even.`}
            </p>
          </Box>
          <Box title="What's working">
            <p className="mb-3 text-xs text-slate-400">Gray rows have fewer than {d.few} trades, so they could easily be luck. Micro futures results are after fees.</p>
            <div className="grid gap-5 sm:grid-cols-2">
              {s.groups.map((g) => <Group key={g.title} {...g} few={d.few} />)}
            </div>
          </Box>
          <Box title={d.count > d.trades.length ? `Trades (last ${d.trades.length} of ${d.count})` : "Trades"}>
            {d.trades.map((t, i) => <Trade key={t.id || `old-${i}`} t={t} onSaved={reload} />)}
          </Box>
        </>
      )}
    </div>
  );
}
