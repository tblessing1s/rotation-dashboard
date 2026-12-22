import { describe, expect, it } from "vitest";
import { applyEvent } from "./livePrices.js";

const q = (last) => ({ last, bid: last - 1, ask: last + 1, quoteTimeMs: 1, live: true });

describe("applyEvent", () => {
  it("keeps symbols the event doesn't mention", () => {
    const one = applyEvent({ live: false, quotes: {} }, { live: true, quotes: { SPY: q(10), QQQ: q(20) } });
    const two = applyEvent(one, { live: true, quotes: { SPY: q(11) } });
    expect(two.quotes.SPY).toEqual({ price: 11, bid: 10, ask: 12, live: true });
    expect(two.quotes.QQQ.price).toBe(20);
  });
  it("drops every streamed price when the feed goes down", () => {
    const up = applyEvent({ live: false, quotes: {} }, { live: true, quotes: { SPY: q(10) } });
    expect(applyEvent(up, { live: false, quotes: {} })).toEqual({ live: false, quotes: {} });
  });
});
