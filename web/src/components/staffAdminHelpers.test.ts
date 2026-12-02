import { describe, expect, it } from "vitest";

import { ApiError } from "../api/client";
import type { OrgTree, StaffDetail } from "../api/s42aTypes";
import type { Me, UserScopes } from "../api/types";
import {
  buildStaffCreatePayload,
  buildStaffPatchPayload,
  canEditStaffPhone,
  canManagePregnancy,
  canOpenPregnancyDrawer,
  canViewPregnancyColumn,
  canViewSpecialistTab,
  canViewStaffPhoneColumn,
  canViewSupportWardTab,
  canWriteDepartment,
  filterGrantableScopes,
  flattenOrgTree,
  formatConflictMessage,
  getReadableDepartments,
  getTargetSupportWards,
  hasDuplicateScope,
  PREGNANCY_STATE_META,
  PREGNANCY_STATUS_TEXT,
  shouldShowStaffTabs,
  validateDateRange,
  validatePhone,
  validateStaffCode,
} from "./staffAdminHelpers";

const SAMPLE_STAFF: StaffDetail = {
  id: "staff-1",
  code: "S001",
  employee_no: "E001",
  name: "王敏",
  labels: ["N2", "ICU"],
  pools: ["rotating"],
  sites: ["MAIN"],
  employment_start: "2024-01-01",
  employment_end: null,
  target_minutes: 2400,
  long_absences: [{ start: "2026-06-01", end: "2026-06-15", category: "training" }],
  job_title: "护师",
  mentor_qualified: true,
  phone: "13800138000",
  version: 3,
  archived: false,
};

const SAMPLE_TREE: OrgTree = {
  campuses: [
    {
      id: "campus-1",
      code: "C1",
      name: "本院区",
      departments: [
        {
          id: "dept-1",
          code: "D1",
          name: "内科大科",
          campus_id: "campus-1",
          wards: [
            { id: "ward-1", code: "W1", name: "呼吸一区", department_id: "dept-1", can_write: true },
            { id: "ward-2", code: "W2", name: "心内二区", department_id: "dept-1", can_write: false },
          ],
        },
      ],
      wards: [
        { id: "ward-3", code: "W3", name: "直属急诊", department_id: null, can_write: true },
      ],
    },
  ],
  unassigned_departments: [
    {
      id: "dept-2",
      code: "D2",
      name: "独立大科",
      campus_id: null,
      wards: [
        { id: "ward-4", code: "W4", name: "独立一区", department_id: "dept-2", can_write: true },
      ],
    },
  ],
  unassigned_wards: [
    { id: "ward-5", code: "W5", name: "未归属病区", department_id: null, can_write: false },
  ],
};

describe("staffAdminHelpers RBAC gating", () => {
  it("enforces manager-only phone column and editability while hiding from scheduler_specialist", () => {
    expect(canViewStaffPhoneColumn("nursing_dept")).toBe(true);
    expect(canViewStaffPhoneColumn("dept_head_nurse")).toBe(true);
    expect(canViewStaffPhoneColumn("head_nurse")).toBe(true);
    expect(canViewStaffPhoneColumn("scheduler_specialist")).toBe(false);
    expect(canViewStaffPhoneColumn("nurse")).toBe(false);

    expect(canEditStaffPhone("head_nurse")).toBe(true);
    expect(canEditStaffPhone("scheduler_specialist")).toBe(false);
    expect(canEditStaffPhone("nurse")).toBe(false);
  });

  it("enforces pregnancy write strictly to head_nurse and hides pregnancy completely from scheduler_specialist", () => {
    expect(canViewPregnancyColumn("head_nurse")).toBe(true);
    expect(canViewPregnancyColumn("dept_head_nurse")).toBe(true);
    expect(canViewPregnancyColumn("nursing_dept")).toBe(true);
    expect(canViewPregnancyColumn("scheduler_specialist")).toBe(false);
    expect(canViewPregnancyColumn("nurse")).toBe(false);

    expect(canOpenPregnancyDrawer("head_nurse", null, "staff-1")).toBe(true);
    expect(canOpenPregnancyDrawer("dept_head_nurse", null, "staff-1")).toBe(true);
    expect(canOpenPregnancyDrawer("nursing_dept", null, "staff-1")).toBe(true);
    expect(canOpenPregnancyDrawer("scheduler_specialist", "staff-2", "staff-1")).toBe(false);
    expect(canOpenPregnancyDrawer("scheduler_specialist", "staff-1", "staff-1")).toBe(false);
    expect(canOpenPregnancyDrawer("nurse", "staff-1", "staff-1")).toBe(true);
    expect(canOpenPregnancyDrawer("nurse", "staff-1", "staff-2")).toBe(false);

    expect(canManagePregnancy("head_nurse", true)).toBe(true);
    expect(canManagePregnancy("head_nurse", false)).toBe(false);
    expect(canManagePregnancy("dept_head_nurse", true)).toBe(false);
    expect(canManagePregnancy("nursing_dept", true)).toBe(false);
    expect(canManagePregnancy("scheduler_specialist", true)).toBe(false);
    expect(canManagePregnancy("nurse", false)).toBe(false);
  });

  it("controls specialist and support-ward tabs by role and keeps flat layout for head_nurse/specialist/nurse", () => {
    expect(canViewSpecialistTab("nursing_dept")).toBe(true);
    expect(canViewSpecialistTab("dept_head_nurse")).toBe(false);
    expect(canViewSpecialistTab("head_nurse")).toBe(false);

    expect(canViewSupportWardTab("nursing_dept")).toBe(true);
    expect(canViewSupportWardTab("dept_head_nurse")).toBe(true);
    expect(canViewSupportWardTab("head_nurse")).toBe(false);
    expect(canViewSupportWardTab("scheduler_specialist")).toBe(false);

    expect(shouldShowStaffTabs("nursing_dept")).toBe(true);
    expect(shouldShowStaffTabs("dept_head_nurse")).toBe(true);
    expect(shouldShowStaffTabs("head_nurse")).toBe(false);
    expect(shouldShowStaffTabs("scheduler_specialist")).toBe(false);
    expect(shouldShowStaffTabs("nurse")).toBe(false);
  });

  it("checks writable department via me.scopes.write_department_ids", () => {
    const me: Me = {
      user: { id: "u1", display_name: "科护士长" },
      role: "dept_head_nurse",
      wards: [],
      scopes: {
        read_ward_ids: [],
        write_ward_ids: [],
        read_department_ids: ["dept-1", "dept-2"],
        write_department_ids: ["dept-1"],
        read_campus_ids: [],
        write_campus_ids: [],
        cross_ward_copy_ward_ids: [],
      },
    };
    expect(canWriteDepartment(me, "dept-1")).toBe(true);
    expect(canWriteDepartment(me, "dept-2")).toBe(false);
  });
});

describe("staffAdminHelpers validation & payload builders", () => {
  it("validates 11-digit mainland mobile numbers and allows empty", () => {
    expect(validatePhone("")).toBeNull();
    expect(validatePhone("   ")).toBeNull();
    expect(validatePhone(null)).toBeNull();
    expect(validatePhone("13800138000")).toBeNull();
    expect(validatePhone("19912345678")).toBeNull();
    expect(validatePhone("12800138000")).not.toBeNull();
    expect(validatePhone("1380013800")).not.toBeNull();
    expect(validatePhone("abc")).not.toBeNull();
  });

  it("validates optional staff code and date ranges", () => {
    expect(validateStaffCode("")).toBeNull();
    expect(validateStaffCode("S001")).toBeNull();
    expect(validateStaffCode("N_01-a.2:3")).toBeNull();
    expect(validateStaffCode("-bad")).not.toBeNull();
    expect(validateStaffCode("有空格 1")).not.toBeNull();

    expect(validateDateRange("2026-01-01", "2026-01-01")).toBeNull();
    expect(validateDateRange("2026-01-01", "2026-02-01")).toBeNull();
    expect(validateDateRange("2026-02-01", "2026-01-01")).not.toBeNull();
    expect(validateDateRange(null, "2026-01-01")).toBeNull();
  });

  it("builds create payload omitting blank code and converting hours to minutes", () => {
    const payload = buildStaffCreatePayload(
      {
        code: "   ",
        employee_no: " E100 ",
        name: " 林雪 ",
        job_title: " 主管护师 ",
        phone: "13912345678",
        mentor_qualified: true,
        labels: ["N3", " 质控 ", "N3"],
        pools: [],
        sites: ["MAIN"],
        employment_start: "2026-01-01",
        employment_end: null,
        target_hours: 40,
        long_absences: [],
      },
      { includePhone: true },
    );

    expect("code" in payload).toBe(false);
    expect(payload).toEqual({
      employee_no: "E100",
      name: "林雪",
      job_title: "主管护师",
      phone: "13912345678",
      mentor_qualified: true,
      labels: ["N3", "质控"],
      pools: ["rotating"],
      sites: ["MAIN"],
      employment_start: "2026-01-01",
      employment_end: null,
      target_minutes: 2400,
      long_absences: [],
    });
  });

  it("omits phone completely from create and patch payloads when includePhone=false (scheduler_specialist)", () => {
    const createPayload = buildStaffCreatePayload(
      {
        employee_no: "E101",
        name: "李青",
        phone: "13800000000",
        mentor_qualified: false,
        labels: ["N1"],
        pools: ["rotating"],
        sites: [],
        target_hours: null,
        long_absences: [],
      },
      { includePhone: false },
    );
    expect("phone" in createPayload).toBe(false);

    const patchPayload = buildStaffPatchPayload(
      SAMPLE_STAFF,
      {
        employee_no: "E001",
        name: "王敏（改名）",
        job_title: "护师",
        phone: "",
        mentor_qualified: true,
        labels: ["N2", "ICU"],
        pools: ["rotating"],
        sites: ["MAIN"],
        employment_start: "2024-01-01",
        employment_end: null,
        target_hours: 40,
        long_absences: [{ start: "2026-06-01", end: "2026-06-15", category: "training" }],
      },
      { includePhone: false },
    );

    expect(patchPayload).toEqual({
      expected_version: 3,
      name: "王敏（改名）",
    });
    expect("phone" in patchPayload).toBe(false);
    expect("code" in patchPayload).toBe(false);
  });

  it("allows managers to update or clear phone to null and sends expected_version without code", () => {
    const clearPatch = buildStaffPatchPayload(
      SAMPLE_STAFF,
      {
        code: "SHOULD_NOT_SEND",
        employee_no: "E001",
        name: "王敏",
        job_title: "",
        phone: "",
        mentor_qualified: false,
        labels: ["N2", "ICU"],
        pools: ["rotating"],
        sites: ["MAIN"],
        employment_start: "2024-01-01",
        employment_end: null,
        target_hours: 36,
        long_absences: [{ start: "2026-06-01", end: "2026-06-15", category: "training" }],
      },
      { includePhone: true },
    );

    expect(clearPatch).toEqual({
      expected_version: 3,
      job_title: null,
      phone: null,
      mentor_qualified: false,
      target_minutes: 2160,
    });
    expect("code" in clearPatch).toBe(false);
  });

  it("formats VERSION_CONFLICT and RULES_WOULD_BREAK clearly", () => {
    const verErr = new ApiError(409, {
      code: "VERSION_CONFLICT",
      title: "版本冲突",
      detail: "该人员信息已被他人修改",
      conflict: { current_version: 7 },
    });
    expect(formatConflictMessage(verErr)).toContain("7");
    expect(formatConflictMessage(verErr)).toContain("刷新");

    const rulesErr = new ApiError(409, {
      code: "RULES_WOULD_BREAK",
      title: "停用会破坏现有规则",
      detail: "规则「白班搭配」引用了该人员",
    });
    expect(formatConflictMessage(rulesErr)).toContain("规则");
  });
});

describe("staffAdminHelpers pregnancy labels and org tree helpers", () => {
  it("maps pregnancy status and states to Chinese labels", () => {
    expect(PREGNANCY_STATUS_TEXT.pregnancy).toBe("孕期");
    expect(PREGNANCY_STATUS_TEXT.lactation).toBe("哺乳期");
    expect(PREGNANCY_STATE_META.active.label).toBe("生效中");
    expect(PREGNANCY_STATE_META.scheduled.label).toBe("待生效");
    expect(PREGNANCY_STATE_META.expired.label).toBe("已到期");
    expect(PREGNANCY_STATE_META.terminated.label).toBe("已终止");
  });

  it("flattens org tree and filters grantable scopes by user write scopes", () => {
    const flat = flattenOrgTree(SAMPLE_TREE);
    expect(flat.campuses.map((c) => c.id)).toEqual(["campus-1"]);
    expect(flat.departments.map((d) => d.id)).toEqual(["dept-1", "dept-2"]);
    expect(flat.wards.map((w) => w.id)).toEqual(["ward-1", "ward-2", "ward-3", "ward-4", "ward-5"]);
    expect(flat.scopeLabelMap.get("ward:ward-1")).toBe("呼吸一区（W1）");
    expect(flat.scopeLabelMap.get("department:dept-1")).toBe("内科大科（D1）");
    expect(flat.scopeLabelMap.get("campus:campus-1")).toBe("本院区（C1）");

    const scopes: UserScopes = {
      read_ward_ids: ["ward-1", "ward-2", "ward-4"],
      write_ward_ids: ["ward-1", "ward-4"],
      read_department_ids: ["dept-1", "dept-2"],
      write_department_ids: ["dept-1"],
      read_campus_ids: ["campus-1"],
      write_campus_ids: ["campus-1"],
      cross_ward_copy_ward_ids: [],
    };
    const grantable = filterGrantableScopes(SAMPLE_TREE, scopes);
    expect(grantable.campuses.map((c) => c.id)).toEqual(["campus-1"]);
    expect(grantable.departments.map((d) => d.id)).toEqual(["dept-1"]);
    expect(grantable.wards.map((w) => w.id)).toEqual(["ward-1", "ward-4"]);

    const readableDepts = getReadableDepartments(SAMPLE_TREE, scopes);
    expect(readableDepts.map((d) => ({ id: d.id, canWrite: d.canWrite }))).toEqual([
      { id: "dept-1", canWrite: true },
      { id: "dept-2", canWrite: false },
    ]);

    const targets = getTargetSupportWards(readableDepts[0]!.wards, "ward-1");
    expect(targets.map((w) => w.id)).toEqual(["ward-2"]);
  });

  it("detects duplicate specialist scope items", () => {
    expect(
      hasDuplicateScope([
        { scope_level: "ward", scope_id: "w1", access_mode: "write", allow_cross_ward_copy: false },
        { scope_level: "department", scope_id: "d1", access_mode: "read", allow_cross_ward_copy: false },
      ]),
    ).toBe(false);
    expect(
      hasDuplicateScope([
        { scope_level: "ward", scope_id: "w1", access_mode: "write", allow_cross_ward_copy: false },
        { scope_level: "ward", scope_id: "w1", access_mode: "read", allow_cross_ward_copy: true },
      ]),
    ).toBe(true);
  });
});
