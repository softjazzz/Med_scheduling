// S41 AC-01: the 200/1440 scroll verdict, local vs explicit CI profile.
import { describe, expect, test } from "vitest";
import { desktopScrollVerdicts, resolvePerfProfile } from "./grid-200-gate.mjs";

const f = 16.7;
const d = 33.3;
// Cloud run 46690433348 (baseline cb493f5): 5 of 66 frames dropped one vsync, no long task.
const cloudNoise = { framesMs: [...Array(61).fill(f), d, d, d, d, d], p95Ms: 33.3, maxFrameMs: 33.4, longTasks: [] };
// Shape of the S08 red light (before row memo): long tasks and a frame past 100ms.
const realJank = { framesMs: [...Array(60).fill(f), 50.3, 66.9, 120], p95Ms: 50.3, maxFrameMs: 120, longTasks: [{ startTime: 1, duration: 80 }] };
const quiet = { framesMs: Array(66).fill(f), p95Ms: 16.8, maxFrameMs: 16.8, longTasks: [] };

const blockingFailures = (verdicts) => verdicts.filter((v) => v.blocking && !v.pass).map((v) => v.label);

describe("resolvePerfProfile", () => {
  test("unset or empty is local; only the exact value ci selects ci", () => {
    expect(resolvePerfProfile({})).toBe("local");
    expect(resolvePerfProfile({ NSCHED_PERF_PROFILE: "" })).toBe("local");
    expect(resolvePerfProfile({ NSCHED_PERF_PROFILE: "ci" })).toBe("ci");
  });
  test("anything else is refused instead of silently relaxing", () => {
    for (const value of ["CI", "local", "true", " ci"]) expect(() => resolvePerfProfile({ NSCHED_PERF_PROFILE: value })).toThrow();
  });
});

describe("desktopScrollVerdicts", () => {
  test("local keeps the original two blocking checks verbatim", () => {
    const verdicts = desktopScrollVerdicts("local", cloudNoise);
    expect(verdicts.filter((v) => v.blocking).map((v) => v.label)).toEqual([
      "200/1440: scroll frame p95 <= 33ms (33.30ms)",
      "200/1440: maximum frame <= 100ms (33.40ms)",
    ]);
    expect(blockingFailures(verdicts)).toEqual(["200/1440: scroll frame p95 <= 33ms (33.30ms)"]);
    expect(verdicts.find((v) => !v.blocking).label).toMatch(/long task/);
  });
  test("local still passes a quiet run", () => {
    expect(blockingFailures(desktopScrollVerdicts("local", quiet))).toEqual([]);
  });
  test("ci reports p95 but does not block on vsync noise", () => {
    const verdicts = desktopScrollVerdicts("ci", cloudNoise);
    expect(blockingFailures(verdicts)).toEqual([]);
    const p95 = verdicts.find((v) => v.label.includes("p95"));
    expect(p95.blocking).toBe(false);
    expect(p95.pass).toBe(false);
  });
  test("ci still blocks real jank: long tasks and frames past 100ms", () => {
    expect(blockingFailures(desktopScrollVerdicts("ci", realJank))).toEqual([
      "200/1440: maximum frame <= 100ms (120.00ms)",
      "200/1440: no >50ms long task during scrolling (1)",
    ]);
  });
  test("unknown profile throws", () => {
    expect(() => desktopScrollVerdicts("fast", quiet)).toThrow();
  });
});
