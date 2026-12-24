import { describe, expect, it } from "vitest";
import { think } from "./tradeThinking.js";

const V = (id, up) => ({ id, up, yes: `${id} yes`, no: `${id} no` });
const checks = (a, b, c) => [V("vwap", a), V("cross", b), V("slope", c)];
const record = { trades: 0, average: null };
const last = { c: 100, vwap: 95, ema9: 99 };
function go(direction, { cs, votes = [], setup = null, room = "open", cap = {}, rec = record, ...rest } = {}) {
  const all = cs || checks(...Array(3).fill(direction === "up"));
  const level = { price: 110, room: 10, reached: false, names: ["Prev high"], ...cap };
  const v = [...all, ...votes];
  return think({ read: { direction, checks: all, setup, stop: 5, target: 10, record: rec }, last, frame: "5m", shorts: true, unit: "points after fees",
    outlook: { votes: v, up: v.filter((x) => x.up === true).length, down: v.filter((x) => x.up === false).length, ceiling: level, floor: level, room }, ...rest });
}
const answer = (t, words) => t.steps.find((s) => s.q.includes(words))?.a;

describe("think", () => {
  it("leans with a clean read and waits for the pullback", () => {
    const t = go("up", { bigger: { label: "15m", direction: "up" } });
    expect([t.verdict, t.tone]).toEqual(["It leans long. Wait for a better price.", "up"]);
    expect(answer(t, "bigger")).toContain("same way");
    expect(answer(t, "time")).toContain("EMA 9 (99.00)");
    expect(answer(t, "wrong")).toContain("closing below VWAP (95.00), EMA 9 crossing below EMA 20, or EMA 20 starting to fall");
  });
  it("names an entry when there is one, short as well", () => {
    expect(go("down", { setup: { price: 100 } }).verdict).toBe("It leans short, and there's an entry now.");
  });
  it("a bigger chart going the other way outranks room and an entry", () => {
    const t = go("up", { setup: { price: 100 }, room: "tight", bigger: { label: "15m", direction: "down" } });
    expect([t.verdict, t.tone]).toEqual(["Careful: it leans long, but the bigger chart disagrees.", "wait"]);
  });
  it("warns on little room and on a level already reached", () => {
    expect(go("up", { room: "tight" }).verdict).toContain("little room");
    expect(answer(go("up", { room: "tight", cap: { room: 0, reached: true } }), "room")).toContain("at the ceiling");
  });
  it("says what counts against it", () => {
    expect(answer(go("up", { votes: [V("volume", false)] }), "5m chart say")).toBe("Up, with 3 of 4 signs agreeing. Against it: volume no.");
  });
  it("mixed: both sides, and what each still needs", () => {
    const t = go("mixed", { cs: checks(true, false, null) });
    expect(t.verdict).toContain("No clear direction");
    expect(answer(t, "settle")).toBe("Up needs EMA 9 crossing above EMA 20 and EMA 20 starting to rise. Down needs a candle closing below VWAP (95.00) and EMA 20 starting to fall.");
    expect(answer(t, "room")).toBeUndefined();
  });
  it("never suggests selling shares short", () => {
    const t = go("down", { shorts: false });
    expect(t.verdict).toContain("Stand aside");
    expect(answer(t, "time")).toBeUndefined();
  });
  it("sees a pullback that already happened, both ways", () => {
    expect(answer(go("up", { last: { ...last, c: 98 } }), "time")).toContain("closes back above it");
    expect(answer(go("down", { last: { ...last, c: 100 } }), "time")).toContain("closes back below it");
  });
  it("calls a losing record what it is, once there are enough", () => {
    const say = (trades, average) => answer(go("up", { rec: { trades, average } }), "lately");
    expect(say(55, -3.53)).toContain("losing record");
    expect(say(12, -3.53)).toBe("The 12 entries on these candles averaged −3.53 points after fees. That's too few to trust.");
    expect(say(55, 2)).toBe("The 55 entries on these candles averaged +2.00 points after fees.");
  });
  it("flags chasing", () => {
    expect(answer(go("up", { last: { ...last, c: 106 } }), "time")).toContain("chasing");
  });
  it("starts with an open trade, for it, against it, and without a stop", () => {
    expect(go("up", { position: { side: "long", stop: 95 } }).steps[0].a).toBe("You're long and this chart agrees. Let your stop and target do the work.");
    expect(go("down", { position: { side: "long", stop: null } }).steps[0].a).toMatch(/points the other way.*It has no stop/);
    expect(go("mixed", { position: { side: "short", stop: 1 }, cs: checks(true, false, null) }).steps[0].a).toContain("no longer backs it");
  });
  it("needs no VWAP or bigger chart, and nothing without a read", () => {
    const t = go("up", { last: { ...last, vwap: null }, bigger: null });
    expect(t.steps.map((s) => s.a).join()).not.toMatch(/VWAP|undefined|null/);
    expect(think({ read: null })).toBe(null);
  });
});
