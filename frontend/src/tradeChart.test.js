import { describe, expect, it } from "vitest";
import { liveOutlook, buyShare, spread, candleAt, priceRange, priceTicks, withLivePrice } from "./tradeChart.js";

const c = (t, o, h, l, cl) => ({ t, o, h, l, c: cl, v: 10 });
const M = 60000;

describe("tradeChart", () => {
  it("moves the current candle with the live price without changing the input", () => {
    const rows = [c(0, 10, 12, 9, 11)];
    expect(withLivePrice(rows, 13, 5, 2 * M)).toEqual([c(0, 10, 13, 9, 13)]);
    expect(rows[0].h).toBe(12);
  });
  it("starts a new candle when its time comes", () => {
    const out = withLivePrice([c(0, 10, 12, 9, 11)], 11.5, 5, 6 * M);
    expect(out).toHaveLength(2);
    expect(out[1]).toMatchObject({ t: 5 * M, o: 11.5, c: 11.5, v: 0 });
  });
  it("leaves daily candles (no minutes) and empty charts alone", () => {
    const rows = [c(0, 1, 1, 1, 1)];
    expect(withLivePrice(rows, 2, null)).toBe(rows);
    expect(withLivePrice([], 2, 5)).toEqual([]);
  });
  it("includes a near level but not one that would flatten the candles", () => {
    const rows = [c(0, 100, 110, 100, 105)];
    expect(priceRange(rows, [97])[0]).toBeLessThan(97);
    expect(priceRange(rows, [50])[0]).toBeGreaterThan(95);
  });
  it("handles a flat price", () => {
    const [lo, hi] = priceRange([c(0, 100, 100, 100, 100)]);
    expect(hi).toBeGreaterThan(lo);
    expect(priceTicks(lo, hi).length).toBeGreaterThan(1);
  });
  it("gives round ticks inside the range", () => {
    expect(priceTicks(6990, 7010, 4)).toEqual([6990, 6995, 7000, 7005, 7010]);
  });
  it("finds the candle a trade belongs to", () => {
    const rows = [c(100, 1, 1, 1, 1), c(200, 1, 1, 1, 1)];
    expect([candleAt(rows, 50), candleAt(rows, 150), candleAt(rows, 999)]).toEqual([-1, 0, 1]);
  });
});

describe("buyShare and spread", () => {
  it("reads buying from where the candle closed", () => {
    expect(buyShare({ h: 10, l: 0, c: 8 })).toBe(0.8);
    expect(buyShare({ h: 5, l: 5, c: 5 })).toBe(0.5);
  });
  it("keeps labels apart without reordering them", () => {
    expect(spread([50, 10, 12], 11)).toEqual([50, 10, 21]);
  });
});

describe("liveOutlook", () => {
  const cap = (price, room) => ({ price, far: price, room, names: ["Open high"] });
  const from = (direction, ceiling, floor) => [{ ceiling, floor, room: "tight", tick: 0.25, exits: {}, up: 5 }, { direction, stop: 31.25, target: 62.5 }];

  it("measures the cap from the price on screen, not the last refresh", () => {
    const o = liveOutlook(...from("up", cap(28342.75, 0.75), cap(28300, 40)), 28330.25);
    expect([o.ceiling.room, o.floor.room, o.ceiling.reached, o.room, o.up]).toEqual([12.5, 30.25, false, "tight", 5]);
    expect(o.exits).toEqual({ stop: 31.25, target: 62.5, before_cap: false });
  });
  it("pulls the target in front of the cap as the server does, and lets it go again", () => {
    const args = from("up", cap(28342.75, 0.75), null);
    const some = liveOutlook(...args, 28300);
    expect([some.room, some.exits.target, some.exits.before_cap]).toEqual(["some", 42.5, true]);
    const open = liveOutlook(...args, 28270);
    expect([open.room, open.exits.target, open.exits.before_cap]).toEqual(["open", 62.5, false]);
  });
  it("works downward and says when the cap is reached", () => {
    const args = from("down", null, cap(28300, 5));
    expect(liveOutlook(...args, 28310).floor.room).toBe(10);
    const there = liveOutlook(...args, 28299);
    expect([there.floor.room, there.floor.reached, there.room]).toEqual([0, true, "tight"]);
  });
  it("counts whole ticks despite decimals", () => {
    const o = liveOutlook({ ceiling: cap(2720.8, 1), floor: null, tick: 0.1 }, { direction: "up", stop: 0.1, target: 5 }, 2720.1);
    expect([o.ceiling.room, o.exits.target]).toEqual([0.7, 0.6]);
  });
  it("leaves a missing read, price or cap alone", () => {
    expect(liveOutlook(null, null, 1)).toBe(null);
    const [o, r] = from("mixed", null, null);
    expect(liveOutlook(o, r, null)).toBe(o);
    expect(liveOutlook(o, r, 5).room).toBe(null);
  });
});
