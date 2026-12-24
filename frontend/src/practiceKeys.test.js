import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// Two pieces sharing a key under one parent made React leave every old chart on the
// page when the ticker changed.
describe("Day Trader screens", () => {
  it.each(["PracticeTrading", "PracticeFutures"])("%s gives each keyed piece its own key", (name) => {
    const source = readFileSync(new URL(`./components/${name}.jsx`, import.meta.url), "utf8");
    const keys = [...source.matchAll(/<(TradeChart|EntryPicker|HeldExits) key=\{(.+?)\} /g)].map((m) => m[2]);
    expect(keys.length).toBeGreaterThan(1);
    expect(new Set(keys).size).toBe(keys.length);
  });
});
