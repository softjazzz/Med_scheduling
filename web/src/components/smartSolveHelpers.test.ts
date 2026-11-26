import { describe, expect, it } from "vitest";

import type { JointSolveJob, Me, Period, ShiftType, WardSummary } from "../api/types";
import {
  buildRotationMatrixPresets,
  canUseDeptJointMode,
  extractDeptBalanceScore,
  groupFortnightWardResults,
  matchFortnightWardPeriods,
  matchJointWardPeriods,
} from "./smartSolveHelpers";

const wardA: WardSummary = {
  id: "w-a",
  code: "WA",
  name: "内一病区",
  timezone: "Asia/Shanghai",
  config_version: 1,
  rule_set_version: 1,
  department_id: "dept-1",
  department_name: "内科大科",
  sites: [],
};

const wardB: WardSummary = {
  id: "w-b",
  code: "WB",
  name: "内二病区",
  timezone: "Asia/Shanghai",
  config_version: 1,
  rule_set_version: 1,
  department_id: "dept-1",
  department_name: "内科大科",
  sites: [],
};

const makeMe = (role: Me["role"], writeDeptIds: string[], wards = [wardA, wardB]): Me => ({
  user: { id: "u-1", display_name: "测试用户" },
  role,
  wards,
  scopes: {
    read_ward_ids: wards.map((w) => w.id),
    write_ward_ids: wards.map((w) => w.id),
    read_department_ids: ["dept-1"],
    write_department_ids: writeDeptIds,
    read_campus_ids: [],
    write_campus_ids: [],
    cross_ward_copy_ward_ids: [],
  },
});

describe("canUseDeptJointMode", () => {
  it("allows dept_head_nurse and nursing_dept with write scope and >=2 wards in same dept", () => {
    expect(canUseDeptJointMode(makeMe("dept_head_nurse", ["dept-1"]), wardA)).toBe(true);
    expect(canUseDeptJointMode(makeMe("nursing_dept", ["dept-1"]), wardA)).toBe(true);
  });

  it("denies head_nurse, scheduler_specialist, nurse, read-only dept_head_nurse, or single-ward dept", () => {
    expect(canUseDeptJointMode(makeMe("head_nurse", ["dept-1"]), wardA)).toBe(false);
    expect(canUseDeptJointMode(makeMe("scheduler_specialist", ["dept-1"]), wardA)).toBe(false);
    expect(canUseDeptJointMode(makeMe("nurse", []), wardA)).toBe(false);
    expect(canUseDeptJointMode(makeMe("dept_head_nurse", []), wardA)).toBe(false);
    expect(canUseDeptJointMode(makeMe("dept_head_nurse", ["dept-1"], [wardA]), wardA)).toBe(false);
  });
});

describe("matchJointWardPeriods", () => {
  const mkPeriod = (id: string, start: string, end: string, pub: number | null = null): Period => ({
    id,
    start_date: start,
    end_date: end,
    days: 7,
    holidays: [],
    roster_version: 0,
    requests_version: 1,
    version: 1,
    published_version: pub,
  });

  it("matches wards with identical date range and flags missing or published periods", () => {
    const anchor = mkPeriod("p-a", "2027-03-01", "2027-03-07");
    const res = matchJointWardPeriods(
      ["w-a", "w-b", "w-c"],
      {
        "w-a": [anchor],
        "w-b": [mkPeriod("p-b", "2027-03-01", "2027-03-07", 1)],
        "w-c": [mkPeriod("p-c", "2027-04-01", "2027-04-07")],
      },
      anchor,
    );
    expect(res.pairs).toEqual([{ ward_id: "w-a", period_id: "p-a" }]);
    expect(res.publishedWardIds).toEqual(["w-b"]);
    expect(res.missingWardIds).toEqual(["w-c"]);
  });
});

describe("buildRotationMatrixPresets", () => {
  const mkShift = (code: string, state: ShiftType["state"]): ShiftType => ({
    id: code,
    code,
    display_name: code,
    color: "#1677ff",
    state,
    segments: [],
    paid_minutes: state === "work" ? 480 : 0,
    tags: [],
    site: null,
    counts_as_rest_day: null,
    counts_as_work_day: null,
    sort_order: 1,
    version: 1,
    archived: false,
  });

  it("returns APN presets when A, P, N, 夜下, 休 exist", () => {
    const shifts = [mkShift("A", "work"), mkShift("P", "work"), mkShift("N", "work"), mkShift("夜下", "rest"), mkShift("休", "rest")];
    const presets = buildRotationMatrixPresets(shifts);
    expect(presets.length).toBeGreaterThanOrEqual(2);
    expect(presets[0]?.pattern).toEqual(["A", "P", "N", "夜下", "休"]);
  });
});

describe("extractDeptBalanceScore", () => {
  it("reads dept_balance objective from stages", () => {
    const job = {
      stages: [{ tier: "dept_balance", objective: 0, bound: 0, optimal: true, seconds: 0.2 }],
      measures: {},
    } as unknown as JointSolveJob;
    expect(extractDeptBalanceScore(job)).toBe(0);
  });
});

describe("matchFortnightWardPeriods", () => {
  const mkPeriod = (id: string, start: string, end: string, days = 7, pub: number | null = null): Period => ({
    id,
    start_date: start,
    end_date: end,
    days,
    holidays: [],
    roster_version: 0,
    requests_version: 1,
    version: 1,
    published_version: pub,
  });

  it("matches contiguous 7+7 unpublished periods across wards and classifies missing/published", () => {
    const w1a = mkPeriod("p-a1", "2027-04-05", "2027-04-11");
    const w2a = mkPeriod("p-a2", "2027-04-12", "2027-04-18");
    const w1b = mkPeriod("p-b1", "2027-04-05", "2027-04-11");
    const w2b = mkPeriod("p-b2", "2027-04-12", "2027-04-18");
    const w1c = mkPeriod("p-c1", "2027-04-05", "2027-04-11");
    const w2cGap = mkPeriod("p-c2", "2027-04-13", "2027-04-19"); // gap, not contiguous
    const w1d = mkPeriod("p-d1", "2027-04-05", "2027-04-11");
    const w2dPub = mkPeriod("p-d2", "2027-04-12", "2027-04-18", 7, 1); // published

    const res = matchFortnightWardPeriods(
      ["w-a", "w-b", "w-c", "w-d", "w-e"],
      {
        "w-a": [w1a, w2a],
        "w-b": [w1b, w2b],
        "w-c": [w1c, w2cGap],
        "w-d": [w1d, w2dPub],
        "w-e": [],
      },
      w1a,
    );
    expect(res.entries).toEqual([
      { ward_id: "w-a", week1_period_id: "p-a1", week2_period_id: "p-a2" },
      { ward_id: "w-b", week1_period_id: "p-b1", week2_period_id: "p-b2" },
    ]);
    expect(res.missingWeek1WardIds).toEqual(["w-e"]);
    expect(res.missingWeek2WardIds).toEqual(["w-c"]);
    expect(res.publishedWardIds).toEqual(["w-d"]);
    expect(res.week2Range).toEqual({ start_date: "2027-04-12", end_date: "2027-04-18" });
  });

  it("rejects non-7-day anchor period", () => {
    const anchor14 = mkPeriod("p-14", "2027-04-05", "2027-04-18", 14);
    const res = matchFortnightWardPeriods(["w-a", "w-b"], { "w-a": [anchor14], "w-b": [anchor14] }, anchor14);
    expect(res.entries).toEqual([]);
    expect(res.missingWeek1WardIds).toEqual(["w-a", "w-b"]);
    expect(res.week2Range).toBeNull();
  });

  it("handles month boundary contiguous weeks cleanly", () => {
    const w1 = mkPeriod("p-m1", "2027-04-26", "2027-05-02");
    const w2 = mkPeriod("p-m2", "2027-05-03", "2027-05-09");
    const res = matchFortnightWardPeriods(["w-a"], { "w-a": [w1, w2] }, w1);
    expect(res.entries).toEqual([{ ward_id: "w-a", week1_period_id: "p-m1", week2_period_id: "p-m2" }]);
    expect(res.week2Range).toEqual({ start_date: "2027-05-03", end_date: "2027-05-09" });
  });
});

describe("groupFortnightWardResults", () => {
  it("groups week1 and week2 ward results by ward_id", () => {
    const grouped = groupFortnightWardResults([
      {
        ward_id: "w-a",
        period_id: "p-a1",
        week_index: 1,
        period_start_date: "2027-04-05",
        period_end_date: "2027-04-11",
        base_roster_version: 0,
        result_roster_version: 1,
        adopted: true,
        stale_rejected: false,
      },
      {
        ward_id: "w-a",
        period_id: "p-a2",
        week_index: 2,
        period_start_date: "2027-04-12",
        period_end_date: "2027-04-18",
        base_roster_version: 0,
        result_roster_version: 1,
        adopted: true,
        stale_rejected: false,
      },
      {
        ward_id: "w-b",
        period_id: "p-b1",
        week_index: 1,
        base_roster_version: 0,
        result_roster_version: 2,
        adopted: true,
        stale_rejected: false,
      },
    ]);
    expect(grouped).toHaveLength(2);
    expect(grouped[0]?.ward_id).toBe("w-a");
    expect(grouped[0]?.week1?.period_id).toBe("p-a1");
    expect(grouped[0]?.week2?.period_id).toBe("p-a2");
    expect(grouped[1]?.ward_id).toBe("w-b");
    expect(grouped[1]?.week1?.result_roster_version).toBe(2);
    expect(grouped[1]?.week2).toBeUndefined();
  });
});
