import { describe, expect, it } from "vitest";

import { stageText } from "./labels";

describe("stageText", () => {
  it("shows a proven bound", () => {
    expect(stageText({ tier: "high", objective: 0, bound: 0, optimal: true, seconds: 1 })).toBe(
      "尽量满足（高）：偏离 0，理论下限 0（已证明最优）",
    );
  });

  it("never prints null when the solver found no bound in time", () => {
    const text = stageText({ tier: "high", objective: 60, bound: null, optimal: false, seconds: 142 });
    expect(text).not.toContain("null");
    expect(text).toBe("尽量满足（高）：偏离 60，理论下限未求出");
  });
});
