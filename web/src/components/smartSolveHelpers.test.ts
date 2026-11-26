import { describe, expect, it } from "vitest";

import type { JointSolveJob, Me, Period, ShiftType, WardSummary } from "../api/types";
import {
  buildRotationMatrixPresets,
  canUseDeptJointMode,
  extractDeptBalanceScore,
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
