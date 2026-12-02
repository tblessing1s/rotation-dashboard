import React from "react";
import { createPortal } from "react-dom";
import { api } from "../api.js";
import { Deed, SET_TONE, Toggle, DEPTH_LABEL, DEPTH_TONE, CADENCE_LABEL } from "./FundDeck.jsx";

// Tap any fund in the Freedom game to see its Fund Deck card. One provider at the
// top of the game holds the open ticker and a cached copy of the deck; anything
// inside renders <FundLink ticker="SPY" /> (or calls useFundCard()(ticker)).
// Read-only, like the deck itself.
const Ctx = React.createContext(null);
const STALE_MS = 5 * 60 * 1000;

export function useFundCard() {
  return React.useContext(Ctx)?.open || (() => {});
}

export function FundLink({ ticker, children, className = "" }) {
  const open = useFundCard();
  if (!ticker) return children ?? null;
  return (
    <button type="button" onClick={(e) => { e.stopPropagation(); open(ticker); }}
            title={`Open the ${ticker} card`}
            className={`underline decoration-dotted decoration-slate-500 underline-offset-2 hover:decoration-slate-200 ${className}`}>
      {children ?? ticker}
    </button>
  );
}

function Sheet({ ticker, deck, error, onClose, onOpenDeck, onChoose }) {
  const [depth, setDepth] = React.useState(null);
  const [cadence, setCadence] = React.useState(null);
  React.useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  let deed = null;
  let tone = SET_TONE.slate || Object.values(SET_TONE)[0];
  for (const s of deck?.sets || []) {
    const hit = (s.deeds || []).find((x) => x.ticker === ticker);
    if (hit) { deed = hit; tone = SET_TONE[s.color] || tone; break; }
  }
  const d = depth || deck?.default_depth || "yellow";
  const cad = cadence || deed?.min_cadence || "weekly";
  return createPortal(
    <div className="fixed inset-0 z-[80] flex items-end justify-center bg-black/60 sm:items-center"
         onClick={onClose} role="dialog" aria-label={`${ticker} fund card`}>
      <div className="max-h-[88vh] w-full max-w-md overflow-y-auto rounded-t-3xl border border-white/10 bg-slate-900 p-3 pb-[max(1rem,env(safe-area-inset-bottom))] shadow-2xl sm:rounded-3xl"
           onClick={(e) => e.stopPropagation()}>
        <div className="mx-auto mb-2 h-1.5 w-12 rounded-full bg-slate-700 sm:hidden" />
        <div className="mb-2 flex items-center justify-between">
          <div className="text-sm font-bold text-slate-200">🃏 {ticker}</div>
          <button type="button" onClick={onClose} className="rounded-full bg-white/10 px-3 py-1 text-sm text-slate-100">Close</button>
        </div>
        {!deck && !error && <div className="py-6 text-center text-sm text-slate-400">Dealing the card…</div>}
        {error && <div className="py-4 text-sm text-rose-300">{error}</div>}
        {deck && !deed && (
          <div className="py-4 text-sm text-slate-400">{ticker} isn't in your Fund Deck. Add it from the 🃏 Deck screen to see its card.</div>
        )}
        {deed && (
          <>
            <div className="mb-2 space-y-1.5">
              <Toggle options={["green", "yellow", "red"]} value={d} onChange={setDepth} labels={DEPTH_LABEL} tones={DEPTH_TONE} />
              <Toggle options={["weekly", "biweekly", "monthly"]} value={cad} onChange={setCadence} labels={CADENCE_LABEL} />
            </div>
            <Deed deed={deed} tone={tone} depth={d} cadence={cad}
                  chosen={deck?.chosen_fund || ""} onChoose={onChoose} />
          </>
        )}
        {onOpenDeck && (
          <button type="button" onClick={() => { onClose(); onOpenDeck(); }}
                  className="mt-3 w-full rounded-full bg-white/10 py-2 text-sm font-semibold text-slate-100">
            Open the whole deck
          </button>
        )}
      </div>
    </div>,
    document.body,
  );
}

export function FundCardProvider({ children, onOpenDeck, onChosen }) {
  const [ticker, setTicker] = React.useState(null);
  const [deck, setDeck] = React.useState(null);
  const [error, setError] = React.useState(null);
  const loadedAt = React.useRef(0);
  const open = React.useCallback((t) => {
    setTicker(String(t || "").toUpperCase() || null);
    if (Date.now() - loadedAt.current > STALE_MS) {
      setError(null);
      api.fundDeck()
        .then((d) => { setDeck(d); loadedAt.current = Date.now(); })
        .catch((e) => setError(e.message));
    }
  }, []);
  const value = React.useMemo(() => ({ open }), [open]);
  // Picking a fund for the next block from its card: save, then refresh the deck
  // here and tell the game (its next-block card and board) to reload.
  const choose = React.useCallback(async (t) => {
    await api.saveAllocationSettings({ chosen_fund: t });
    const d = await api.fundDeck();
    setDeck(d);
    loadedAt.current = Date.now();
    onChosen?.(t);
  }, [onChosen]);
  return (
    <Ctx.Provider value={value}>
      {children}
      {ticker && <Sheet ticker={ticker} deck={deck} error={error} onClose={() => setTicker(null)}
                        onOpenDeck={onOpenDeck} onChoose={choose} />}
    </Ctx.Provider>
  );
}
