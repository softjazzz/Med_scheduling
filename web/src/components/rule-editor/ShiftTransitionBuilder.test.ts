import { describe, expect, it } from "vitest";

import type { ShiftType } from "../../api/types";
import { buildTransitionRule } from "./ShiftTransitionBuilder";

const SHIFTS: ShiftType[] = [
  {
    id: "s-a",
    code: "A",
    display_name: "白班",
    color: "#4096ff",
    state: "work",
    segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
    paid_minutes: 480,
    tags: ["day"],
    site: null,
    counts_as_rest_day: null,
    counts_as_work_day: null,
    sort_order: 1,
    version: 1,
    archived: false,
  },
  {
    id: "s-n",
    code: "N",
    display_name: "大夜班",
    color: "#722ed1",
    state: "work",
    segments: [{ start: "00:00", end: "08:00", day_offset: 0 }],
    paid_minutes: 480,
    tags: ["night"],
    site: null,
    counts_as_rest_day: null,
    counts_as_work_day: null,
    sort_order: 2,
    version: 1,
    archived: false,
  },
  {
    id: "s-off",
    code: "休",
    display_name: "休息",
    color: "#52c41a",
    state: "rest",
    segments: [],
    paid_minutes: 0,
    tags: ["off"],
    site: null,
    counts_as_rest_day: true,
    counts_as_work_day: false,
    sort_order: 3,
    version: 1,
    archived: false,
  },
];

describe("buildTransitionRule (4-tuple shift transition builder)", () => {
  it("compiles 'forbid' into strict T05.forbid hard rule", () => {
    const entry = buildTransitionRule("N", "forbid", "A", SHIFTS);
    expect(entry.rule.id).toMatch(/^r-/);
    expect(entry.rule.template).toBe("T05");
    expect(entry.rule.priority).toBe("hard");
    expect(entry.rule.params).toEqual({
      kind: "forbid",
      from_shifts: { codes: ["N"] },
      to_shifts: { codes: ["A"] },
    });
    expect(entry.rule.business_label).toContain("大夜班");
    expect(entry.rule.business_label).toContain("白班");
    expect(entry.meta.source_level).toBe("ward");
  });

  it("compiles 'sequence' into strict T05.sequence hard rule", () => {
    const entry = buildTransitionRule("N", "sequence", "休", SHIFTS);
    expect(entry.rule.id).toMatch(/^r-/);
    expect(entry.rule.template).toBe("T05");
    expect(entry.rule.priority).toBe("hard");
    expect(entry.rule.params).toEqual({
      kind: "sequence",
      steps: [{ codes: ["N"] }, { codes: ["休"] }],
    });
    expect(entry.rule.business_label).toContain("大夜班");
    expect(entry.rule.business_label).toContain("休息");
  });
});
