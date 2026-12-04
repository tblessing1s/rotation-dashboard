import React from "react";

// Shared presentational primitives used across the CFM tabs.

export const STATUS_COLORS = {
  green: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  yellow: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  red: "bg-rose-500/15 text-rose-300 border-rose-500/40",
  ready: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  wait: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  no: "bg-rose-500/15 text-rose-300 border-rose-500/40",
  // Scorecard verdicts share the Kill Switch traffic-light convention.
  go: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  caution: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  avoid: "bg-rose-500/15 text-rose-300 border-rose-500/40",
  // Composed scan verdict (READY/CAUTION/WATCH/BLOCKED): watch = a monitoring
  // "wait" state distinct from CAUTION's amber; blocked shares the avoid rose.
  watch: "bg-sky-500/15 text-sky-300 border-sky-500/40",
  blocked: "bg-rose-500/15 text-rose-300 border-rose-500/40",
  unknown: "bg-slate-700/30 text-slate-300 border-slate-600/40",
};

export function Pill({ status, children }) {
  const cls = STATUS_COLORS[status] || STATUS_COLORS.unknown;
  return (
    <span className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold uppercase tracking-wide ${cls}`}>
      {children || status}
    </span>
  );
}

// Staleness badge — surfaces when a panel's data is older than its tier tolerance
// (the tiered market-data scheduler's freshness contract). Amber "STALE", with an
// optional tooltip explaining which datum aged out. Renders nothing when fresh, so
// callers can drop `<StaleBadge stale={...} />` inline without layout churn.
export function StaleBadge({ stale, title, label = "Stale" }) {
  if (!stale) return null;
  return (
    <span
      title={title || "Data older than its freshness tolerance"}
      className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-300"
    >
      <span className="inline-block h-1.5 w-1.5 rounded-full bg-amber-400" />
      {label}
    </span>
  );
}

export function Light({ status, size = "h-3 w-3" }) {
  const c = { green: "bg-emerald-400", yellow: "bg-amber-400", red: "bg-rose-400" }[status] || "bg-slate-500";
  return <span className={`inline-block rounded-full ${size} ${c} shadow`} />;
}

// The per-name Genius four lights, in vote order — the SAME indicator system as
// the market regime, applied per name. Compact colored dots (no labels) for use
// in table cells and list rows; the tooltip names each one.
export const GENIUS_LIGHT_ORDER = ["close_vs_ma", "fast_vs_slow", "sar", "momentum"];
export const GENIUS_LIGHT_LABELS = {
  close_vs_ma: "Close > MA",
  fast_vs_slow: "Fast > Slow",
  sar: "SAR",
  momentum: "Momentum",
};

export function StockLights({ lights, size = "h-3 w-3", className = "" }) {
  if (!lights) return <span className="text-slate-600">—</span>;
  return (
    <span className={`inline-flex items-center gap-1 ${className}`}
          title={GENIUS_LIGHT_ORDER.map((k) => GENIUS_LIGHT_LABELS[k]).join(" · ")}>
      {GENIUS_LIGHT_ORDER.map((k) => (
        <Light key={k} status={lights[k]?.signal || "unknown"} size={size} />
      ))}
    </span>
  );
}

// ── External candlestick charts ────────────────────────────────────────────
// We don't draw charts in-app; we deep-link the ticker to a site that already
// does it well. Each provider takes an uppercased ticker and returns its
// quote/chart URL. Finviz is the default because its quote page bakes the whole
// read we want into one URL with no login or per-user chart setup: a daily
// candlestick chart (where price sits) PLUS "Avg Volume" and "Rel Volume"
// (current vs. average) in the stat table — the buyers-vs-sellers interest cue.
// Swap CHART_PROVIDER to retarget every ChartLink in the app at once.
export const CHART_PROVIDERS = {
  finviz: (t) => `https://finviz.com/quote.ashx?t=${encodeURIComponent(t)}`,
  tradingview: (t) => `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(t)}`,
  stockcharts: (t) => `https://stockcharts.com/h-sc/ui?s=${encodeURIComponent(t)}`,
  barchart: (t) => `https://www.barchart.com/stocks/quotes/${encodeURIComponent(t)}/interactive-chart`,
};
export const CHART_PROVIDER = "finviz";

export function chartUrl(ticker) {
  if (!ticker) return null;
  const build = CHART_PROVIDERS[CHART_PROVIDER] || CHART_PROVIDERS.finviz;
  return build(String(ticker).trim().toUpperCase());
}

// A tiny two-candle glyph (one filled/down, one hollow/up) so a ChartLink reads
// as "candlestick chart" at 16px without a label.
export function CandlestickIcon({ className = "h-4 w-4" }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="none" stroke="currentColor"
         strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
      <line x1="8" y1="3" x2="8" y2="21" />
      <rect x="5.5" y="7" width="5" height="9" rx="1" fill="currentColor" stroke="none" />
      <line x1="16" y1="4" x2="16" y2="20" />
      <rect x="13.5" y="9" width="5" height="7" rx="1" />
    </svg>
  );
}

// A candlestick icon that opens a ticker's external chart in a new tab (see
// CHART_PROVIDER). stopPropagation so it never triggers a parent row/card click.
// Safe to drop next to a ticker anywhere it's rendered.
export function ChartLink({ ticker, size = "h-4 w-4", className = "" }) {
  const href = chartUrl(ticker);
  if (!href) return null;
  const sym = String(ticker).trim().toUpperCase();
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e) => e.stopPropagation()}
      title={`Open ${sym} candlestick chart — price on the chart + volume vs. average (new tab)`}
      aria-label={`Open ${sym} candlestick chart in a new tab`}
      className={`inline-flex items-center justify-center rounded p-0.5 text-slate-500 hover:bg-slate-700/60 hover:text-sky-300 ${className}`}
    >
      <CandlestickIcon className={size} />
    </a>
  );
}

export function Card({ title, right, children, className = "" }) {
  return (
    // min-w-0: when a Card is a flex/grid item, let it shrink to its track so a
    // wide inner table scrolls inside its own overflow-x-auto wrapper instead of
    // stretching the card past the viewport (mobile horizontal-overflow guard).
    <div className={`min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-4 ${className}`}>
      {(title || right) && (
        <div className="mb-3 flex items-center justify-between">
          {title && <h3 className="text-sm font-semibold text-slate-200">{title}</h3>}
          {right}
        </div>
      )}
      {children}
    </div>
  );
}

export function Stat({ label, value, sub, tone = "text-slate-100" }) {
  return (
    <div className="min-w-0">
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className={`text-xl font-semibold leading-tight sm:text-2xl ${tone}`}>{value}</div>
      {sub && <div className="text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

export function Spinner({ size = "h-4 w-4", className = "" }) {
  return (
    <span
      role="status"
      aria-label="loading"
      className={`inline-block animate-spin rounded-full border-2 border-slate-600 border-t-slate-200 ${size} ${className}`}
    />
  );
}

// Centered spinner + label for a section that's waiting on data.
export function Loading({ label = "Loading…", className = "" }) {
  return (
    <div className={`flex items-center justify-center gap-2 py-6 text-sm text-slate-400 ${className}`}>
      <Spinner />
      <span>{label}</span>
    </div>
  );
}

// Income sleeve (schema v21) — the ONE place the badge text, tone and provenance
// blurb live, so the disclaimer can't drift into contradicting itself across the
// scan table and the position cards.
export const SLEEVE = {
  DIVIDEND_COMPOUNDER: {
    badge: "DIV",
    tone: "bg-cyan-500/15 text-cyan-300",
    title: "DIVIDEND_COMPOUNDER — Travis's dividend sleeve. NOT a CFM rule: the source "
      + "methodology prefers volatile names for their juice and warns against 'safe' "
      + "low-vol stocks. It changes exactly two things — the RS peer benchmark for the "
      + "sector leg, and which shadow floor the name is measured against. Trend quality, "
      + "the YELLOW watchlist lockout, the earnings-window exclusion and the RS-vs-SPY "
      + "kill switch are identical to JUICE_ENGINE.",
  },
  JUICE_ENGINE: {
    badge: "JUICE",
    tone: "bg-slate-500/15 text-slate-400",
    title: "JUICE_ENGINE — the CFM default. Judged on weekly extrinsic alone against its "
      + "own shadow floor.",
  },
};

export function sleeveOf(profile) {
  return SLEEVE[profile] || SLEEVE.JUICE_ENGINE;
}

export function SleeveBadge({ profile, className = "" }) {
  const s = sleeveOf(profile);
  return (
    <span
      title={s.title}
      className={`inline-flex rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${s.tone} ${className}`}
    >
      {s.badge}
    </span>
  );
}

export function Meter({ pct, tone = "bg-emerald-500" }) {
  const w = Math.max(0, Math.min(100, pct || 0));
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-slate-800">
      <div className={`h-full ${tone}`} style={{ width: `${w}%` }} />
    </div>
  );
}

export function fmt(n, digits = 2) {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  return Number(n).toLocaleString(undefined, { maximumFractionDigits: digits });
}

// A SIGNED fixed-decimal percent for figures where the sign carries meaning and a
// dropped decimal misleads — net juice above all: "-0.08%", never a bare "-0%".
// Forces `digits` decimals (no trailing-zero drop) and clamps negative zero to a
// clean 0 so a value that rounds to -0.00 never renders with a phantom sign.
export function pctSigned(n, digits = 2) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  const v = Number(n) === 0 ? 0 : Number(n);   // -0 -> 0 (kills the "-0%" render)
  return v.toLocaleString(undefined, { minimumFractionDigits: digits,
                                       maximumFractionDigits: digits }) + "%";
}

export function money(n) {
  if (n === null || n === undefined) return "—";
  const v = Number(n);
  return (v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 });
}

export function pct(n) {
  if (n === null || n === undefined) return "—";
  return `${n > 0 ? "+" : ""}${fmt(n, 1)}%`;
}

// Retrying a 401 (auth-required) or a 4xx client error is pointless — the app
// swaps in the login screen on 401, and a bad request won't fix itself. Only a
// timeout, a network drop, or a 5xx server error is worth retrying.
function isTransient(e) {
  if (e.timeout) return true;
  if (e.status && e.status >= 400 && e.status < 500) return false;
  return true;
}

export function useApi(fn, deps = [], interval = null, retries = 2) {
  const [data, setData] = React.useState(null);
  const [error, setError] = React.useState(null);
  const [loading, setLoading] = React.useState(true);
  const load = React.useCallback(async () => {
    setError(null);
    setLoading(true);
    // A cold full-universe scan can be slow or blip on a transient provider
    // hiccup; retry a few times with backoff before surfacing the error, so the
    // panel self-heals instead of stranding the operator on a dead message.
    for (let attempt = 0; ; attempt++) {
      try {
        const d = await fn();
        setData(d);
        setLoading(false);
        return;
      } catch (e) {
        if (attempt >= retries || !isTransient(e)) {
          setError(e.message);
          setLoading(false);
          return;
        }
        await new Promise((r) => setTimeout(r, 1000 * 2 ** attempt));
      }
    }
  }, deps); // eslint-disable-line react-hooks/exhaustive-deps
  React.useEffect(() => {
    load();
    if (interval) {
      const id = setInterval(load, interval);
      return () => clearInterval(id);
    }
  }, [load, interval]);
  return { data, error, loading, reload: load };
}

// A lightweight centered modal: dim backdrop, click-outside / Esc to close, and
// a floating ✕. The caller passes the content (typically a Card), so the same
// detail card that used to sit inline can now pop over on click. Matches the
// OptionChainModal/RollModal overlay convention (fixed inset-0 z-50 bg-black/70).
export function Modal({ onClose, children, maxWidth = "max-w-2xl" }) {
  React.useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose?.(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/70 p-4 sm:items-center"
      role="dialog" aria-modal="true" onClick={onClose}
    >
      <div className={`relative my-6 w-full ${maxWidth}`} onClick={(e) => e.stopPropagation()}>
        <button
          onClick={onClose} aria-label="Close"
          className="absolute -right-2 -top-2 z-10 rounded-full border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-300 shadow-lg hover:bg-slate-800 hover:text-slate-100"
        >
          ✕
        </button>
        {children}
      </div>
    </div>
  );
}

// Inline error with a Retry button — for a panel whose fetch failed, so the
// operator can re-try in place instead of reloading the whole dashboard.
export function ErrorState({ error, onRetry, className = "" }) {
  return (
    <div className={`flex flex-col items-start gap-2 py-4 text-sm ${className}`}>
      <p className="text-rose-400">{error || "Something went wrong."}</p>
      {onRetry && (
        <button
          onClick={onRetry}
          className="rounded-md border border-slate-700 px-3 py-1 text-xs text-slate-200 hover:bg-slate-800"
        >
          Retry
        </button>
      )}
    </div>
  );
}

// Containment for a RENDER-time throw. React tears the whole tree down when a
// component throws and nothing catches it — one bad card blanks the entire app,
// nav and all, with no clue why (this is exactly how a temporal-dead-zone read in
// Scorecard made the Scan tab a black screen). A boundary around each tab turns
// that into a single broken card: the rest of the app keeps working and the
// operator can read the error and move on.
//
// Must be a class — there is no hook equivalent of componentDidCatch. Note the
// limits: this catches errors thrown while RENDERING its subtree, not ones thrown
// in event handlers, timers, or async callbacks (those never break the tree, and
// the fetch paths already surface through ErrorState).
//
// `label` names the area in the fallback. Give the element a `key` that changes
// with the view (tab name, ticket id) so navigating away remounts it and clears a
// stuck error; "Try again" also remounts the subtree in place.
export class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null, nonce: 0 };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    // The fallback shows the message only; the stack belongs in the console so a
    // bug like this is one glance to diagnose instead of a bisect.
    console.error(`[${this.props.label || "UI"}] render error:`, error, info?.componentStack);
  }

  render() {
    const { error, nonce } = this.state;
    if (!error) {
      // Keyed so "Try again" throws away the failed subtree's state rather than
      // re-rendering straight back into the same broken condition.
      return <React.Fragment key={nonce}>{this.props.children}</React.Fragment>;
    }
    const { label } = this.props;
    return (
      <Card title={label ? `${label} hit an error` : "Something went wrong"}>
        <p className="text-sm text-rose-400">{String(error?.message || error)}</p>
        <p className="mt-1 text-xs text-slate-500">
          This section failed to render — the rest of the dashboard is unaffected, and
          nothing was sent to your broker. The full stack is in the browser console.
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <button
            onClick={() => this.setState((s) => ({ error: null, nonce: s.nonce + 1 }))}
            className="rounded-md border border-slate-700 px-3 py-1 text-xs text-slate-200 hover:bg-slate-800"
          >
            Try again
          </button>
          <button
            onClick={() => window.location.reload()}
            className="rounded-md border border-slate-700 px-3 py-1 text-xs text-slate-400 hover:bg-slate-800"
          >
            Reload page
          </button>
        </div>
      </Card>
    );
  }
}
