import React from "react";
import { getActiveAccount } from "./api.js";

// Streamed prices for the Day Trader game (GET /api/practice/stream, server-sent
// events). When the stream is down or refused, ``live`` is false, ``quotes`` is empty
// and the screen simply shows what it polls.

const NONE = { live: false, quotes: {} };
const RETRY_MS = 30000;

/** Fold one event into the state. Streamed names become the polled ones. */
export function applyEvent(state, event) {
  if (!event.live) return NONE;
  const quotes = { ...state.quotes };
  for (const [name, q] of Object.entries(event.quotes || {})) {
    quotes[name] = { price: q.last, bid: q.bid, ask: q.ask, live: q.live };
  }
  return { live: true, quotes };
}

export function useVisible() {
  const [visible, setVisible] = React.useState(!document.hidden);
  React.useEffect(() => {
    const f = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", f);
    return () => document.removeEventListener("visibilitychange", f);
  }, []);
  return visible;
}

/** ``onBookChange`` runs when the server itself closed a position (a stop or target). */
export function useLivePrices(symbols, onBookChange) {
  const visible = useVisible();
  const key = [...symbols].sort().join(",");
  const [state, setState] = React.useState(NONE);
  const changed = React.useRef(onBookChange);
  changed.current = onBookChange;
  React.useEffect(() => {
    if (!key || !visible) return undefined;
    let source, timer, rev = null;
    const open = () => {
      const account = getActiveAccount();
      source = new EventSource(`/api/practice/stream?symbols=${encodeURIComponent(key)}${account ? `&account=${encodeURIComponent(account)}` : ""}`);
      source.onmessage = (m) => {
        const event = JSON.parse(m.data);
        setState((s) => applyEvent(s, event));
        if (rev !== null && event.rev !== rev) changed.current?.();
        rev = event.rev;
      };
      source.onerror = () => {
        setState(NONE);
        // The browser reconnects by itself after a drop, but not after a refusal.
        if (source.readyState === EventSource.CLOSED) timer = setTimeout(open, RETRY_MS);
      };
    };
    open();
    return () => { source.close(); clearTimeout(timer); setState(NONE); };
  }, [key, visible]);
  return state;
}
