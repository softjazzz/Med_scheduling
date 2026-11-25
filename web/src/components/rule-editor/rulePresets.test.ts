import { describe, expect, it } from "vitest";

import type { ShiftType } from "../../api/types";
import { buildPresetEntry, defaultPresetValues, RULE_PRESETS } from "./rulePresets";

const SAMPLE_SHIFTS: ShiftType[] = [
  {
    id: "s-day",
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
    is_night: false,
    sort_order: 1,
    version: 1,
    archived: false,
  },
  {
    id: "s-night",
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
    is_night: true,
    sort_order: 2,
    version: 1,
    archived: false,
  },
  {
    id: "s-post",
    code: "下",
    display_name: "夜下",
    color: "#13c2c2",
    state: "rest",
    segments: [],
    paid_minutes: 0,
    tags: ["post_night"],
    site: null,
    counts_as_rest_day: false,
    counts_as_work_day: false,
    is_night: false,
    sort_order: 3,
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
    is_night: false,
    sort_order: 4,
    version: 1,
    archived: false,
  },
];

describe("RULE_PRESETS (12 nursing rule chips)", () => {
  it("defines exactly 12 presets with unique ids", () => {
    expect(RULE_PRESETS).toHaveLength(12);
    const ids = new Set(RULE_PRESETS.map((p) => p.id));
    expect(ids.size).toBe(12);
  });

  it("compiles all 12 presets with default values into valid RuleEntry objects", () => {
    for (const preset of RULE_PRESETS) {
      const defaults = defaultPresetValues(preset.id, SAMPLE_SHIFTS);
      const entry = buildPresetEntry(preset.id, defaults, SAMPLE_SHIFTS);
      expect(entry.rule.id).toMatch(/^r-/);
      expect(entry.rule.template).toBe(preset.template);
      expect(entry.rule.priority).toBe(preset.defaultPriority);
      expect(entry.rule.business_label.trim().length).toBeGreaterThan(0);
      expect(entry.meta.source_level).toBe("ward");
      expect(entry.meta.origin).toBe("template");
    }
  });

  it("chip #2 (night-senior) automatically carries N3/N4 labels_any", () => {
    const defaults = defaultPresetValues("night-senior", SAMPLE_SHIFTS);
    const entry = buildPresetEntry("night-senior", defaults, SAMPLE_SHIFTS);
    expect(entry.rule.template).toBe("T02");
    expect(entry.rule.params.staff).toEqual({ labels_any: ["N3", "N4"] });
    expect(entry.rule.params.shifts).toEqual({ codes: ["N"] });
    expect(entry.rule.params.min).toBe(1);
  });

  it("chip #4 (night-sequence) compiles to 3-step T05.sequence matching night -> post_night -> off", () => {
    const defaults = defaultPresetValues("night-sequence", SAMPLE_SHIFTS);
    const entry = buildPresetEntry("night-sequence", defaults, SAMPLE_SHIFTS);
    expect(entry.rule.template).toBe("T05");
    expect(entry.rule.params).toEqual({
      kind: "sequence",
      steps: [{ codes: ["N"] }, { codes: ["下"] }, { codes: ["休"] }],
    });
  });

  it("chip #6 (weekly-rest-days) uses basis='rest_days', window='week' and NEVER includes shifts key", () => {
    const defaults = defaultPresetValues("weekly-rest-days", SAMPLE_SHIFTS);
    const entry = buildPresetEntry("weekly-rest-days", { ...defaults, min: 2 }, SAMPLE_SHIFTS);
    expect(entry.rule.template).toBe("T06");
    expect(entry.rule.params.basis).toBe("rest_days");
    expect(entry.rule.params.window).toBe("week");
    expect(entry.rule.params.min).toBe(2);
    expect("shifts" in entry.rule.params).toBe(false);
  });

  it("chip #8 (weekly-hours-cap) converts hours to minutes (40h -> 2400)", () => {
    const defaults = defaultPresetValues("weekly-hours-cap", SAMPLE_SHIFTS);
    const entry = buildPresetEntry("weekly-hours-cap", { ...defaults, maxHours: 40 }, SAMPLE_SHIFTS);
    expect(entry.rule.template).toBe("T06");
    expect(entry.rule.params.basis).toBe("minutes");
    expect(entry.rule.params.window).toBe("week");
    expect(entry.rule.params.max).toBe(2400);
  });

  it("chip #10 (mentor-pairing) uses T08 mode='mentor' and always provides non-empty meta.reason", () => {
    const defaults = defaultPresetValues("mentor-pairing", SAMPLE_SHIFTS);
    const entry = buildPresetEntry("mentor-pairing", { ...defaults, reason: "" }, SAMPLE_SHIFTS);
    expect(entry.rule.template).toBe("T08");
    expect(entry.rule.params.mode).toBe("mentor");
    expect(typeof entry.meta.reason).toBe("string");
    expect((entry.meta.reason ?? "").trim().length).toBeGreaterThan(0);

    const custom = buildPresetEntry("mentor-pairing", { ...defaults, reason: "护理部新入职带教制度" }, SAMPLE_SHIFTS);
    expect(custom.meta.reason).toBe("护理部新入职带教制度");
  });

  it("chip #11 (cross-period-fairness) uses T10 with priority='high' and ledger_key", () => {
    const defaults = defaultPresetValues("cross-period-fairness", SAMPLE_SHIFTS);
    const entry = buildPresetEntry("cross-period-fairness", defaults, SAMPLE_SHIFTS);
    expect(entry.rule.template).toBe("T10");
    expect(entry.rule.priority).toBe("high");
    expect(entry.rule.params.max_spread).toBe(1);
    expect(entry.rule.params.ledger_key).toBe("夜班");
  });

  it("chip #12 (monthly-full-weekend) uses T13 with weekdays=[5] and window='month'", () => {
    const defaults = defaultPresetValues("monthly-full-weekend", SAMPLE_SHIFTS);
    const entry = buildPresetEntry("monthly-full-weekend", defaults, SAMPLE_SHIFTS);
    expect(entry.rule.template).toBe("T13");
    expect(entry.rule.params.window).toBe("month");
    expect(entry.rule.params.dates).toEqual({ weekdays: [5] });
    expect(entry.rule.params.min_occurrences).toBe(1);
    expect(entry.rule.params.steps).toEqual([{ codes: ["休"] }, { codes: ["休"] }]);
  });
});
