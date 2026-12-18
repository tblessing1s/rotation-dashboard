import { describe, expect, it } from "vitest";
import { localizeEt } from "./marketTime.js";

const DAY = new Date("2026-12-18T20:08:00Z");          // a Friday, 3:08 PM Central

describe("localizeEt", () => {
  it("adds Central time next to an Eastern range", () => {
    expect(localizeEt("Orders go 9:45–3:45 ET on trading days", "America/Chicago", DAY))
      .toBe("Orders go 9:45–3:45 ET (8:45 AM–2:45 PM CST your time) on trading days");
  });
  it("handles an early close", () => {
    expect(localizeEt("Orders go 9:45–1:00 ET on trading days (early close today)", "America/Chicago", DAY))
      .toBe("Orders go 9:45–1:00 ET (8:45 AM–12:00 PM CST your time) on trading days (early close today)");
  });
  it("leaves it alone on Eastern time", () => {
    const s = "Orders go 9:45–3:45 ET on trading days";
    expect(localizeEt(s, "America/New_York", DAY)).toBe(s);
  });
  it("handles Pacific in summer", () => {
    expect(localizeEt("9:45–3:45 ET", "America/Los_Angeles", new Date("2026-07-15T16:00:00Z")))
      .toBe("9:45–3:45 ET (6:45 AM–12:45 PM PDT your time)");
  });
  it("passes through text without a range", () => {
    expect(localizeEt("Live trading is off", "America/Chicago", DAY)).toBe("Live trading is off");
  });
});
