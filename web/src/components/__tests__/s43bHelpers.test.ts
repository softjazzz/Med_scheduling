import { describe, expect, it } from "vitest";

import type { StrictBoundEntry, SupportWardRequest } from "../../api/s43bTypes";
import type { Assignment } from "../../api/types";
import { canRedo, canUndo, changedCells, load, redo, swapCells, undo } from "../../state/draft";
import { buildGovernancePutPayload } from "../govOpsHelpers";
import {
  buildRosterPngFilename,
  canDecideSupportRequest,
  canManageUserCredentials,
  canWithdrawSupportRequest,
  checkLocalStrictBoundViolation,
  deriveSupportApprovalLevel,
  formatStrictBoundHint,
  isCrossWardCell,
  isUpperRuleLocked,
  shouldDrawDraftWatermark,
  validateCredentialsInput,
  validateQuickSwap,
} from "../s43bHelpers";

const BASE_CELLS = {
  S001: ["A", "N", "休"],
  S002: ["P", "A", "休"],
};
const DATES = ["2027-06-07", "2027-06-08", "2027-06-09"];

describe("draft.swapCells (S43 AC-04)", () => {
  it("swaps two cells atomically across different staff and undoes/redoes in a single step", () => {
    const d0 = load(BASE_CELLS, [], DATES);
    const d1 = swapCells(d0, { staff: "S001", index: 0 }, { staff: "S002", index: 0 });
    expect(d1).not.toBe(d0);
    expect(d1.dirty).toBe(true);
    expect(d1.cells.S001).toEqual(["P", "N", "休"]);
    expect(d1.cells.S002).toEqual(["A", "A", "休"]);
    expect(d1.past.length).toBe(1);
    expect(canUndo(d1)).toBe(true);
    expect(changedCells(d1)).toHaveLength(2);

    const undone = undo(d1);
    expect(undone.dirty).toBe(false);
    expect(undone.cells).toEqual(BASE_CELLS);
    expect(canUndo(undone)).toBe(false);
    expect(canRedo(undone)).toBe(true);

    const redone = redo(undone);
    expect(redone.cells.S001).toEqual(["P", "N", "休"]);
    expect(redone.cells.S002).toEqual(["A", "A", "休"]);
  });

  it("swaps two different dates on the same staff row atomically", () => {
    const d0 = load(BASE_CELLS, [], DATES);
    const d1 = swapCells(d0, { staff: "S001", index: 0 }, { staff: "S001", index: 2 });
    expect(d1.cells.S001).toEqual(["休", "N", "A"]);
    expect(undo(d1).cells.S001).toEqual(["A", "N", "休"]);
  });

  it("returns original draft unchanged for same cell, same shift, locked cell, or invalid target", () => {
    const d0 = load(BASE_CELLS, [{ staff: "S001", date: "2027-06-07" }], DATES);
    expect(swapCells(d0, { staff: "S002", index: 0 }, { staff: "S002", index: 0 })).toBe(d0);
    expect(swapCells(d0, { staff: "S001", index: 2 }, { staff: "S002", index: 2 })).toBe(d0);
    expect(swapCells(d0, { staff: "S001", index: 0 }, { staff: "S002", index: 0 })).toBe(d0);
    expect(swapCells(d0, { staff: "S002", index: 0 }, { staff: "S001", index: 0 })).toBe(d0);
    expect(swapCells(d0, { staff: "UNKNOWN", index: 0 }, { staff: "S002", index: 0 })).toBe(d0);
    expect(swapCells(d0, { staff: "S002", index: 99 }, { staff: "S001", index: 1 })).toBe(d0);
  });
});

describe("S43B Quick-Swap validation & cross-ward guard (AC-04)", () => {
  const WARD_ID = "ward-a1";
  const OTHER_WARD_ID = "ward-a2";
  const assignments: Assignment[] = [
    {
      assignment_id: "a-float",
      staff: "S001",
      date: "2027-06-07",
      slot: "primary",
      shift_code: "A",
      shift_version: 1,
      service_scope: { level: "ward", id: OTHER_WARD_ID },
      segments: [],
      paid_minutes: 480,
      source: "joint_solve",
    },
    {
      assignment_id: "a-ext",
      staff: "S002",
      date: "2027-06-08",
      slot: "primary",
      shift_code: "A",
      shift_version: 1,
      service_scope: { level: "ward", id: WARD_ID },
      segments: [],
      paid_minutes: 480,
      source: "joint_solve",
      is_external_support: true,
      home_ward_id: OTHER_WARD_ID,
    },
    {
      assignment_id: "a-local",
      staff: "S001",
      date: "2027-06-08",
      slot: "primary",
      shift_code: "N",
      shift_version: 1,
      service_scope: { level: "ward", id: WARD_ID },
      segments: [],
      paid_minutes: 600,
      source: "manual",
    },
  ];

  it("detects outgoing float-out and incoming external-support cells", () => {
    expect(isCrossWardCell(assignments, WARD_ID, "S001", "2027-06-07")).toEqual({
      blocked: true,
      reason: "float_out",
    });
    expect(isCrossWardCell(assignments, WARD_ID, "S002", "2027-06-08")).toEqual({
      blocked: true,
      reason: "external_support",
    });
    expect(isCrossWardCell(assignments, WARD_ID, "S001", "2027-06-08")).toEqual({
      blocked: false,
    });
  });

  it("validates quick-swap targets and blocks same cell, locked, cross-ward, and identical shift", () => {
    const d0 = load(BASE_CELLS, [{ staff: "S002", date: "2027-06-07" }], DATES, assignments);

    const sameCell = validateQuickSwap({
      draft: d0,
      assignments,
      wardId: WARD_ID,
      a: { staff: "S001", index: 1 },
      b: { staff: "S001", index: 1 },
    });
    expect(sameCell.valid).toBe(false);
    if (!sameCell.valid) expect(sameCell.code).toBe("SAME_CELL");

    const locked = validateQuickSwap({
      draft: d0,
      assignments,
      wardId: WARD_ID,
      a: { staff: "S002", index: 0 },
      b: { staff: "S001", index: 1 },
    });
    expect(locked.valid).toBe(false);
    if (!locked.valid) expect(locked.code).toBe("LOCKED");

    const floatOut = validateQuickSwap({
      draft: d0,
      assignments,
      wardId: WARD_ID,
      a: { staff: "S001", index: 0 },
      b: { staff: "S001", index: 1 },
    });
    expect(floatOut.valid).toBe(false);
    if (!floatOut.valid) {
      expect(floatOut.code).toBe("CROSS_WARD");
      expect(floatOut.reason).toContain("跨区");
    }

    const extIn = validateQuickSwap({
      draft: d0,
      assignments,
      wardId: WARD_ID,
      a: { staff: "S001", index: 1 },
      b: { staff: "S002", index: 1 },
    });
    expect(extIn.valid).toBe(false);
    if (!extIn.valid) {
      expect(extIn.code).toBe("CROSS_WARD");
      expect(extIn.reason).toContain("跨区");
    }

    const sameShift = validateQuickSwap({
      draft: d0,
      assignments,
      wardId: WARD_ID,
      a: { staff: "S001", index: 2 },
      b: { staff: "S002", index: 2 },
    });
    expect(sameShift.valid).toBe(false);
    if (!sameShift.valid) expect(sameShift.code).toBe("SAME_SHIFT");

    const ok = validateQuickSwap({
      draft: d0,
      assignments,
      wardId: WARD_ID,
      a: { staff: "S001", index: 1 },
      b: { staff: "S001", index: 2 },
    });
    expect(ok).toEqual({ valid: true, shiftA: "N", shiftB: "休" });
  });
});

describe("S43B Canvas PNG watermark & filename logic (AC-05)", () => {
  it("requires draft watermark whenever unpublished, hard_violations > 0, or dirty", () => {
    expect(shouldDrawDraftWatermark({ published: false, hardViolations: 0, dirty: false })).toBe(true);
    expect(shouldDrawDraftWatermark({ published: true, hardViolations: 1, dirty: false })).toBe(true);
    expect(shouldDrawDraftWatermark({ published: true, hardViolations: 0, dirty: true })).toBe(true);
    expect(shouldDrawDraftWatermark({ published: true, hardViolations: 0, dirty: false })).toBe(false);
  });

  it("formats PNG filenames with -草案 suffix only for drafts", () => {
    expect(buildRosterPngFilename({ startDate: "2027-06-14", version: 2, isDraft: true })).toBe(
      "排班-2027-06-14-第2版-草案.png",
    );
    expect(buildRosterPngFilename({ startDate: "2027-06-07", version: 1, isDraft: false })).toBe(
      "排班-2027-06-07-第1版.png",
    );
  });
});

describe("S43B Two-level cross-ward support RBAC & credentials validation (AC-06/AC-07)", () => {
  it("derives department vs nursing_dept approval level accurately", () => {
    expect(deriveSupportApprovalLevel("dept-a", "dept-a")).toBe("department");
    expect(deriveSupportApprovalLevel("dept-a", "dept-b")).toBe("nursing_dept");
    expect(deriveSupportApprovalLevel(null, "dept-b")).toBe("nursing_dept");
  });

  it("enforces two-level support approval RBAC across roles", () => {
    expect(canDecideSupportRequest("nursing_dept", "department")).toBe(true);
    expect(canDecideSupportRequest("nursing_dept", "nursing_dept")).toBe(true);
    expect(canDecideSupportRequest("dept_head_nurse", "department")).toBe(true);
    expect(canDecideSupportRequest("dept_head_nurse", "nursing_dept")).toBe(false);
    expect(canDecideSupportRequest("head_nurse", "department")).toBe(false);
    expect(canDecideSupportRequest("scheduler_specialist", "department")).toBe(false);
    expect(canDecideSupportRequest("nurse", "department")).toBe(false);
  });

  it("allows only requester to withdraw pending support requests", () => {
    const baseReq = {
      id: "r1",
      status: "pending",
      requested_by: "u-head",
    } as SupportWardRequest;
    expect(canWithdrawSupportRequest("u-head", baseReq)).toBe(true);
    expect(canWithdrawSupportRequest("u-other", baseReq)).toBe(false);
    expect(canWithdrawSupportRequest("u-head", { ...baseReq, status: "approved" })).toBe(false);
  });

  it("gates admin user credentials access and validates username/password rules", () => {
    expect(canManageUserCredentials("nursing_dept")).toBe(true);
    expect(canManageUserCredentials("dept_head_nurse")).toBe(true);
    expect(canManageUserCredentials("head_nurse")).toBe(true);
    expect(canManageUserCredentials("scheduler_specialist")).toBe(false);
    expect(canManageUserCredentials("nurse")).toBe(false);

    expect(validateCredentialsInput({ username: "", password: "" }).valid).toBe(false);
    expect(validateCredentialsInput({ username: "ab", password: "" }).valid).toBe(false);
    expect(validateCredentialsInput({ username: "bad space", password: "" }).valid).toBe(false);
    expect(validateCredentialsInput({ username: "valid_user01", password: "onlyletters" }).valid).toBe(false);
    expect(validateCredentialsInput({ username: "valid_user01", password: "12345678" }).valid).toBe(false);
    expect(validateCredentialsInput({ username: "valid_user01", password: "Short1" }).valid).toBe(false);
    expect(validateCredentialsInput({ username: "valid_user01", password: "NewPass123" })).toEqual({
      valid: true,
      payload: { username: "valid_user01", password: "NewPass123" },
    });
    expect(validateCredentialsInput({ username: "", password: "NewPass123" })).toEqual({
      valid: true,
      payload: { password: "NewPass123" },
    });
  });
});

describe("S43B Strict monotonic bounds formatting & upper-rule lock (AC-08)", () => {
  it("locks national/hospital rules only for non-nursing_dept when strict monotonic is active", () => {
    expect(isUpperRuleLocked("national", true, "head_nurse")).toBe(true);
    expect(isUpperRuleLocked("hospital", true, "dept_head_nurse")).toBe(true);
    expect(isUpperRuleLocked("national", true, "scheduler_specialist")).toBe(true);
    expect(isUpperRuleLocked("ward", true, "head_nurse")).toBe(false);
    expect(isUpperRuleLocked("personal", true, "head_nurse")).toBe(false);
    expect(isUpperRuleLocked("national", true, "nursing_dept")).toBe(false);
    expect(isUpperRuleLocked("national", false, "head_nurse")).toBe(false);
  });

  it("formats strict bounds hints and detects loosening locally", () => {
    const geBound: StrictBoundEntry = { op: "ge", limit: 48, source_level: "department" };
    const leBound: StrictBoundEntry = { op: "le", limit: 6, source_level: "department" };
    const boolBound: StrictBoundEntry = { op: "no_disable", limit: true, source_level: "campus" };

    expect(formatStrictBoundHint(geBound, "小时")).toContain("≥ 48小时");
    expect(formatStrictBoundHint(leBound, "次")).toContain("≤ 6次");
    expect(formatStrictBoundHint(boolBound)).toContain("不可关闭");

    expect(checkLocalStrictBoundViolation(36, geBound)).toBe(true);
    expect(checkLocalStrictBoundViolation(48, geBound)).toBe(false);
    expect(checkLocalStrictBoundViolation(54, geBound)).toBe(false);

    expect(checkLocalStrictBoundViolation(8, leBound)).toBe(true);
    expect(checkLocalStrictBoundViolation(6, leBound)).toBe(false);
    expect(checkLocalStrictBoundViolation(5, leBound)).toBe(false);

    expect(checkLocalStrictBoundViolation(false, boolBound)).toBe(true);
    expect(checkLocalStrictBoundViolation(true, boolBound)).toBe(false);
  });

  it("includes enforce_strict_monotonic in PUT payload only for nursing_dept at upper scopes", () => {
    const deptOn = buildGovernancePutPayload({
      expectedVersion: 1,
      role: "nursing_dept",
      scopeLevel: "department",
      draftValues: {},
      dirtyKeys: new Set(),
      resetKeys: new Set(),
      whitelist: [],
      baselineWhitelist: [],
      strictMonotonic: { value: true, dirty: true },
    });
    expect(deptOn.hasChanges).toBe(true);
    expect(deptOn.payload).toEqual({ expected_version: 1, enforce_strict_monotonic: true });

    const deptReset = buildGovernancePutPayload({
      expectedVersion: 2,
      role: "nursing_dept",
      scopeLevel: "campus",
      draftValues: {},
      dirtyKeys: new Set(),
      resetKeys: new Set(),
      whitelist: [],
      baselineWhitelist: [],
      strictMonotonic: { value: null, dirty: true },
    });
    expect(deptReset.payload).toEqual({ expected_version: 2, enforce_strict_monotonic: null });

    const wardIgnored = buildGovernancePutPayload({
      expectedVersion: 1,
      role: "nursing_dept",
      scopeLevel: "ward",
      draftValues: {},
      dirtyKeys: new Set(),
      resetKeys: new Set(),
      whitelist: [],
      baselineWhitelist: [],
      strictMonotonic: { value: true, dirty: true },
    });
    expect(wardIgnored.hasChanges).toBe(false);
    expect("enforce_strict_monotonic" in wardIgnored.payload).toBe(false);

    const headIgnored = buildGovernancePutPayload({
      expectedVersion: 1,
      role: "head_nurse",
      scopeLevel: "ward",
      draftValues: {},
      dirtyKeys: new Set(),
      resetKeys: new Set(),
      whitelist: null,
      baselineWhitelist: undefined,
      allowedWardKeys: ["monthly_night_max"],
      strictMonotonic: { value: true, dirty: true },
    });
    expect(headIgnored.hasChanges).toBe(false);
  });
});
