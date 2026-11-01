import { describe, expect, it } from "vitest";

import type { ShiftType, Validation } from "../api/types";
import { dayCountRows, staffTotalText } from "./gridTotals";

const shift = (code: string, state: ShiftType["state"], sort_order: number) =>
  ({ code, display_name: `${code}班`, state, sort_order }) as ShiftType;

const validation = {
  day_counts: { "2026-12-07": { A: 4, N: 2 }, "2026-12-08": { A: 5, N: 0 } },
  staff_totals: { S001: { nights: 3, paid_minutes: 4800 }, S002: { nights: 0, paid_minutes: 4830 } },
  day_marks: { "2026-12-08": ["大夜班至少 1 人"] },
  violations: [
    { rule_id: "cov-N", staff: null, dates: ["2026-12-08"], shift_codes: ["N"], message: "", label: "大夜班至少 1 人" },
    { rule_id: "rest", staff: "S001", dates: ["2026-12-07"], shift_codes: ["A"], message: "", label: "个人规则" },
  ],
} as unknown as Validation;

describe("grid totals (S24 AC-03)", () => {
  const shifts = new Map([shift("N", "work", 2), shift("休", "rest", 9), shift("A", "work", 1)].map((s) => [s.code, s]));
  const dates = ["2026-12-07", "2026-12-08"];

  it("shows one row per work shift, numbers taken from the server", () => {
    const rows = dayCountRows(shifts, dates, validation, false);
    expect(rows.map((r) => r.code)).toEqual(["A", "N"]);
    expect(rows[0]!.cells.map((c) => c.text)).toEqual(["4", "5"]);
    expect(rows[1]!.cells.map((c) => c.text)).toEqual(["2", "0"]);
  });

  it("marks a day whose coverage the server flagged", () => {
    const rows = dayCountRows(shifts, dates, validation, false);
    expect(rows[1]!.cells.map((c) => c.violated)).toEqual([false, true]);
  });

  it("shows no stale numbers while a check is pending or missing", () => {
    expect(dayCountRows(shifts, dates, validation, true)[0]!.cells.every((c) => c.text === "…")).toBe(true);
    expect(dayCountRows(shifts, dates, null, false)[0]!.cells.every((c) => c.text === "—")).toBe(true);
    expect(staffTotalText(validation, "S001", true)).toEqual({ nights: "…", hours: "…" });
    expect(staffTotalText(null, "S001", false)).toEqual({ nights: "—", hours: "—" });
  });

  it("formats each person's nights and hours", () => {
    expect(staffTotalText(validation, "S001", false)).toEqual({ nights: "3", hours: "80" });
    expect(staffTotalText(validation, "S002", false)).toEqual({ nights: "0", hours: "80.5" });
    expect(staffTotalText(validation, "S999", false)).toEqual({ nights: "—", hours: "—" });
  });
});
