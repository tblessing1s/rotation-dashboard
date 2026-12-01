import React from "react";
import { api } from "../api.js";
import { Card, Loading, ErrorState, useApi, money } from "./ui.jsx";

// Contributions (paydays) and doodads (big personal expenses, display only).
// Every entry is appended to the trade log; "Undo" appends a reversal rather than
// deleting anything. Contributions are never counted as income.

const box = "rounded border border-slate-700 bg-slate-900/60 px-2 py-1 text-sm text-slate-200";

function today() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function Entries({ title, rows, onUndo, busy }) {
  if (!rows.length) return null;
  return (
    <div>
      <div className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">{title}</div>
      <div className="divide-y divide-slate-800 text-sm">
        {rows.slice().reverse().slice(0, 8).map((r) => (
          <div key={r.id} className="flex items-center justify-between gap-2 py-1">
            <span className="text-slate-300">
              {r.kind === "bonus" ? "🎁 " : ""}{r.date} · <span className="text-slate-100">{money(r.amount)}</span>
              {r.note ? <span className="text-slate-500"> · {r.note}</span> : null}
            </span>
            <button type="button" disabled={busy} onClick={() => onUndo(r)}
                    className="text-xs text-slate-400 hover:text-rose-300 disabled:opacity-50">Undo</button>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function IndexLedger() {
  const { data, error, loading, reload } = useApi(() => api.indexLedger(), []);
  const [kind, setKind] = React.useState("contribution");
  const [amount, setAmount] = React.useState("");
  const [date, setDate] = React.useState(today());
  const [note, setNote] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState(null);

  const run = async (fn, ok) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setMsg({ ok: true, text: ok });
      reload();
    } catch (e) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setBusy(false);
    }
  };
  const save = () => run(async () => {
    if (kind === "contribution") await api.logContribution(amount, date, note, "paycheck");
    else if (kind === "bonus") await api.logContribution(amount, date, note, "bonus");
    else await api.logDoodad(amount, note, date);
    setAmount("");
    setNote("");
  }, kind === "contribution" ? "Contribution logged."
    : kind === "bonus" ? "Bonus logged 🎁 — put it to work within 2 weeks for +200 XP."
      : "Doodad logged (display only).");
  const undo = (r) => {
    const reason = window.prompt(`Undo the ${money(r.amount)} entry from ${r.date}? Why?`);
    if (!reason || !reason.trim()) return;
    run(() => api.reverseIndexEntry(r.id, reason.trim()), "Entry reversed.");
  };

  if (loading && !data) return <Card title="Contributions"><Loading /></Card>;
  if (error && !data) return <Card title="Contributions"><ErrorState error={error} onRetry={reload} /></Card>;
  const c = data.contributions;
  const thisMonth = c.by_month[today().slice(0, 7)] || 0;

  return (
    <Card title="Contributions" right={
      <span className="text-xs text-slate-400">
        {money(thisMonth)} this month · {money(c.total)} total
        {c.by_kind?.bonus ? ` (🎁 ${money(c.by_kind.bonus)} in bonuses)` : ""}
      </span>
    }>
      <div className="flex flex-wrap items-end gap-2">
        <select className={box} value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Entry type">
          <option value="contribution">Contribution (payday · 15th / 30th)</option>
          <option value="bonus">🎁 Work bonus</option>
          <option value="doodad">Doodad (big expense)</option>
        </select>
        <input className={`${box} w-28`} inputMode="decimal" placeholder="$ amount" aria-label="Amount"
               value={amount} onChange={(e) => setAmount(e.target.value.replace(/[^0-9.]/g, ""))} />
        <input className={box} type="date" value={date} max={today()} aria-label="Date"
               onChange={(e) => setDate(e.target.value)} />
        <input className={`${box} min-w-0 flex-1`} placeholder="note (optional)" aria-label="Note"
               value={note} onChange={(e) => setNote(e.target.value)} />
        <button type="button" disabled={busy || !amount} onClick={save}
                className="rounded bg-sky-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50">
          {busy ? "Saving…" : "Log it"}
        </button>
      </div>
      {msg && <div className={`mt-2 text-sm ${msg.ok ? "text-emerald-300" : "text-rose-300"}`}>{msg.text}</div>}
      <p className="mt-2 text-[11px] text-slate-500">
        Contributions fund new shares (and top up the call reserve first); they are never counted as income.
        Doodads are just a note — they change no number.
      </p>
      <div className="mt-3 grid gap-4 sm:grid-cols-2">
        <Entries title="Recent contributions" rows={c.records} onUndo={undo} busy={busy} />
        <Entries title="Doodads" rows={data.doodads.records} onUndo={undo} busy={busy} />
      </div>
    </Card>
  );
}
