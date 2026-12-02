import { describe, expect, it } from "vitest";

import type {
  AuditEvent,
  GovernanceKey,
  HospitalShiftTemplate,
  OrgTreeResponse,
} from "../api/s42bTypes";
import type { UserScopes } from "../api/types";
import {
  buildGovernancePutPayload,
  buildTemplateCreatePayload,
  buildTemplatePatchPayload,
  buildTemplateSyncPayload,
  calculateSegmentMinutes,
  canEditGovernanceScope,
  canManageTemplates,
  canViewAuditEvents,
  canViewTemplates,
  createEmptyTemplateDraft,
  filterAuditEvents,
  flattenOrgTree,
  formatAuditAction,
  formatAuditTargetType,
  formatBccSendSummary,
  getReadableGovernanceNodes,
  getWritableWardsFromTree,
  hasMultiLevelGovernanceRead,
  isTemplatePerfForbidden,
  NEVER_DELEGATABLE_KEYS,
  sanitizeWardOverridableKeys,
  templateToDraft,
  validateBccForm,
} from "./govOpsHelpers";

const SAMPLE_TREE: OrgTreeResponse = {
  campuses: [
    {
      id: "campus-1",
      code: "MAIN",
      name: "主院区",
      departments: [
        {
          id: "dept-1",
          code: "MED",
          name: "大内科",
          campus_id: "campus-1",
          wards: [
            { id: "ward-1", code: "CARD1", name: "心内一病区", department_id: "dept-1", can_write: true },
            { id: "ward-2", code: "CARD2", name: "心内二病区", department_id: "dept-1", can_write: false },
          ],
        },
      ],
      wards: [
        { id: "ward-3", code: "ICU", name: "重症监护室", department_id: null, can_write: true },
      ],
    },
    {
      id: "campus-2",
      code: "EAST",
      name: "东院区",
      departments: [],
      wards: [
        // Duplicate ward linked across two campuses via ward_site
        { id: "ward-3", code: "ICU", name: "重症监护室", department_id: null, can_write: true },
      ],
    },
  ],
  unassigned_departments: [
    {
      id: "dept-2",
      code: "SURG",
      name: "大外科",
      campus_id: null,
      wards: [
        { id: "ward-4", code: "ORTH1", name: "骨科一病区", department_id: "dept-2", can_write: true },
      ],
    },
  ],
  unassigned_wards: [
    { id: "ward-5", code: "EMER", name: "急诊观察室", department_id: null, can_write: false },
  ],
};

const FULL_SCOPES: UserScopes = {
  read_ward_ids: ["ward-1", "ward-2", "ward-3", "ward-4", "ward-5"],
  write_ward_ids: ["ward-1", "ward-3", "ward-4"],
  read_department_ids: ["dept-1", "dept-2"],
  write_department_ids: ["dept-1"],
  read_campus_ids: ["campus-1", "campus-2"],
  write_campus_ids: ["campus-1"],
  cross_ward_copy_ward_ids: [],
};

describe("S42-B role & org scope RBAC helpers", () => {
  it("enforces role permissions for templates and audit events", () => {
    expect(canViewTemplates("nursing_dept")).toBe(true);
    expect(canViewTemplates("dept_head_nurse")).toBe(true);
    expect(canViewTemplates("head_nurse")).toBe(true);
    expect(canViewTemplates("scheduler_specialist")).toBe(true);
    expect(canViewTemplates("nurse")).toBe(false);

    expect(canManageTemplates("nursing_dept")).toBe(true);
    expect(canManageTemplates("dept_head_nurse")).toBe(false);
    expect(canManageTemplates("head_nurse")).toBe(false);
    expect(canManageTemplates("scheduler_specialist")).toBe(false);
    expect(canManageTemplates("nurse")).toBe(false);

    expect(canViewAuditEvents("nursing_dept")).toBe(true);
    expect(canViewAuditEvents("dept_head_nurse")).toBe(true);
    expect(canViewAuditEvents("head_nurse")).toBe(true);
    expect(canViewAuditEvents("scheduler_specialist")).toBe(false);
    expect(canViewAuditEvents("nurse")).toBe(false);
  });

  it("enforces governance edit RBAC across all 5 roles and 3 scope levels", () => {
    // dept_head_nurse is ALWAYS read-only on PUT for campus, department, and ward
    expect(canEditGovernanceScope("dept_head_nurse", FULL_SCOPES, "campus", "campus-1")).toBe(false);
    expect(canEditGovernanceScope("dept_head_nurse", FULL_SCOPES, "department", "dept-1")).toBe(false);
    expect(canEditGovernanceScope("dept_head_nurse", FULL_SCOPES, "ward", "ward-1", false)).toBe(false);
    expect(canEditGovernanceScope("dept_head_nurse", FULL_SCOPES, "ward", "ward-1", true)).toBe(false);

    // scheduler_specialist and nurse are ALWAYS read-only
    expect(canEditGovernanceScope("scheduler_specialist", FULL_SCOPES, "ward", "ward-1", true)).toBe(false);
    expect(canEditGovernanceScope("nurse", FULL_SCOPES, "ward", "ward-1", true)).toBe(false);

    // head_nurse can only edit ward when server says can_edit_ward_governance=true
    expect(canEditGovernanceScope("head_nurse", FULL_SCOPES, "campus", "campus-1")).toBe(false);
    expect(canEditGovernanceScope("head_nurse", FULL_SCOPES, "department", "dept-1")).toBe(false);
    expect(canEditGovernanceScope("head_nurse", FULL_SCOPES, "ward", "ward-1", true)).toBe(true);
    expect(canEditGovernanceScope("head_nurse", FULL_SCOPES, "ward", "ward-1", false)).toBe(false);

    // nursing_dept can edit writable campus/department and server-editable ward
    expect(canEditGovernanceScope("nursing_dept", FULL_SCOPES, "campus", "campus-1")).toBe(true);
    expect(canEditGovernanceScope("nursing_dept", FULL_SCOPES, "campus", "campus-2")).toBe(false);
    expect(canEditGovernanceScope("nursing_dept", FULL_SCOPES, "department", "dept-1")).toBe(true);
    expect(canEditGovernanceScope("nursing_dept", FULL_SCOPES, "department", "dept-2")).toBe(false);
    expect(canEditGovernanceScope("nursing_dept", FULL_SCOPES, "ward", "ward-1", true)).toBe(true);
    expect(canEditGovernanceScope("nursing_dept", FULL_SCOPES, "ward", "ward-2", false)).toBe(false);
  });

  it("flattens org tree with deduplicated wards and filters readable governance nodes", () => {
    const flat = flattenOrgTree(SAMPLE_TREE);
    expect(flat.campuses.map((c) => c.id)).toEqual(["campus-1", "campus-2"]);
    expect(flat.departments.map((d) => d.id)).toEqual(["dept-1", "dept-2"]);
    expect(flat.wards.map((w) => w.id)).toEqual(["ward-1", "ward-2", "ward-3", "ward-4", "ward-5"]);

    const writable = getWritableWardsFromTree(SAMPLE_TREE);
    expect(writable.map((w) => w.id)).toEqual(["ward-1", "ward-3", "ward-4"]);

    const partialScopes: UserScopes = {
      ...FULL_SCOPES,
      read_campus_ids: ["campus-1"],
      read_department_ids: ["dept-2"],
    };
    expect(getReadableGovernanceNodes(SAMPLE_TREE, partialScopes, "campus").map((n) => n.id)).toEqual(["campus-1"]);
    expect(getReadableGovernanceNodes(SAMPLE_TREE, partialScopes, "department").map((n) => n.id)).toEqual(["dept-2"]);
    expect(hasMultiLevelGovernanceRead("dept_head_nurse", partialScopes)).toBe(true);
    expect(hasMultiLevelGovernanceRead("nurse", partialScopes)).toBe(false);
    expect(
      hasMultiLevelGovernanceRead("head_nurse", {
        ...FULL_SCOPES,
        read_campus_ids: [],
        read_department_ids: [],
      }),
    ).toBe(false);
  });
});

describe("S42-B rule governance payload & inheritance helpers", () => {
  it("strips never-delegatable hard safety switches and unknown keys from whitelist", () => {
    const sanitized = sanitizeWardOverridableKeys([
      "night_interval_hours",
      "pregnancy_prohibition_enabled",
      "independent_duty_check_enabled",
      "emergency_tier2_tier3_enabled",
      "monthly_night_max",
      "night_interval_hours",
      "nonexistent_key",
    ]);
    expect(sanitized).toEqual(["monthly_night_max", "night_interval_hours"]);
    expect(NEVER_DELEGATABLE_KEYS.has("pregnancy_prohibition_enabled")).toBe(true);
    expect(NEVER_DELEGATABLE_KEYS.has("independent_duty_check_enabled")).toBe(true);
    expect(NEVER_DELEGATABLE_KEYS.has("emergency_tier2_tier3_enabled")).toBe(true);
  });

  it("builds PUT payload with explicit null for inherit reset and sanitized whitelist for nursing_dept", () => {
    const res = buildGovernancePutPayload({
      expectedVersion: 3,
      role: "nursing_dept",
      scopeLevel: "department",
      draftValues: {
        monthly_night_max: 7,
        night_interval_hours: 36,
      },
      dirtyKeys: new Set<GovernanceKey>(["monthly_night_max"]),
      resetKeys: new Set<GovernanceKey>(["night_interval_hours"]),
      whitelist: ["night_interval_hours", "pregnancy_prohibition_enabled"],
      baselineWhitelist: [],
    });

    expect(res.hasChanges).toBe(true);
    expect(res.payload).toEqual({
      expected_version: 3,
      monthly_night_max: 7,
      night_interval_hours: null,
      ward_overridable_keys: ["night_interval_hours"],
    });
  });

  it("omits ward_overridable_keys and locked fields for head_nurse ward saves", () => {
    const res = buildGovernancePutPayload({
      expectedVersion: 1,
      role: "head_nurse",
      scopeLevel: "ward",
      draftValues: {
        night_interval_hours: 36,
        pregnancy_prohibition_enabled: false,
      },
      dirtyKeys: new Set<GovernanceKey>(["night_interval_hours", "pregnancy_prohibition_enabled"]),
      resetKeys: new Set<GovernanceKey>(["monthly_night_max"]),
      whitelist: ["night_interval_hours"],
      baselineWhitelist: [],
      allowedWardKeys: ["night_interval_hours"],
    });

    expect(res.hasChanges).toBe(true);
    expect(res.payload).toEqual({
      expected_version: 1,
      night_interval_hours: 36,
    });
    expect("ward_overridable_keys" in res.payload).toBe(false);
    expect("pregnancy_prohibition_enabled" in res.payload).toBe(false);
    expect("monthly_night_max" in res.payload).toBe(false);
  });

  it("reports hasChanges=false when nothing changed or caller is read-only", () => {
    const unchanged = buildGovernancePutPayload({
      expectedVersion: 2,
      role: "nursing_dept",
      scopeLevel: "campus",
      draftValues: {},
      dirtyKeys: new Set(),
      resetKeys: new Set(),
      whitelist: ["night_interval_hours"],
      baselineWhitelist: ["night_interval_hours"],
    });
    expect(unchanged.hasChanges).toBe(false);

    const forbidden = buildGovernancePutPayload({
      expectedVersion: 2,
      role: "dept_head_nurse",
      scopeLevel: "department",
      draftValues: { monthly_night_max: 6 },
      dirtyKeys: new Set<GovernanceKey>(["monthly_night_max"]),
      resetKeys: new Set(),
      whitelist: ["monthly_night_max"],
      baselineWhitelist: [],
    });
    expect(forbidden.hasChanges).toBe(false);
  });
});

describe("S42-B hospital shift template & sync helpers", () => {
  it("computes cross-midnight segment minutes and auto-locks perf_eligible on leave/rest/off tags", () => {
    expect(calculateSegmentMinutes([{ start: "22:00", end: "08:00", day_offset: 0 }])).toBe(600);
    expect(calculateSegmentMinutes([{ start: "08:00", end: "16:00", day_offset: 0 }])).toBe(480);

    expect(isTemplatePerfForbidden("leave", [])).toBe(true);
    expect(isTemplatePerfForbidden("rest", [])).toBe(true);
    expect(isTemplatePerfForbidden("work", ["public_holiday"])).toBe(true);
    expect(isTemplatePerfForbidden("work", ["day"])).toBe(false);
  });

  it("builds valid create & patch payloads with winter/summer schedule and sync_wards", () => {
    const draft = createEmptyTemplateDraft();
    draft.code = " T白 ";
    draft.display_name = " 全院白班 ";
    draft.summer_enabled = true;
    draft.summer_start_mmdd = "05-01";
    draft.summer_end_mmdd = "09-30";
    draft.summer_segments = [{ start: "07:30", end: "15:30", day_offset: 0 }];
    draft.perf_group = " 临床常规 ";
    draft.note = "  ";

    const createBody = buildTemplateCreatePayload(draft);
    expect(createBody.code).toBe("T白");
    expect(createBody.display_name).toBe("全院白班");
    expect(createBody.winter_summer_schedule).toEqual({
      enabled: true,
      summer_start_mmdd: "05-01",
      summer_end_mmdd: "09-30",
    });
    expect(createBody.summer_segments).toEqual([{ start: "07:30", end: "15:30", day_offset: 0 }]);
    expect(createBody.perf_group).toBe("临床常规");
    expect(createBody.note).toBeNull();

    // Leave state forces perf_eligible=false and clears segments/summer schedule
    const leaveDraft = { ...draft, state: "leave" as const, perf_eligible: true };
    const patchBody = buildTemplatePatchPayload(leaveDraft, 4, false);
    expect(patchBody.expected_version).toBe(4);
    expect(patchBody.sync_wards).toBe(false);
    expect("code" in patchBody).toBe(false);
    expect(patchBody.perf_eligible).toBe(false);
    expect(patchBody.segments).toEqual([]);
    expect(patchBody.summer_segments).toBeNull();
    expect(patchBody.winter_summer_schedule).toBeNull();
  });

  it("converts HospitalShiftTemplate to Draft and builds sync payloads", () => {
    const tmpl: HospitalShiftTemplate = {
      id: "t-1",
      code: "TN",
      display_name: "全院夜班",
      color: "#722ed1",
      state: "work",
      segments: [{ start: "22:00", end: "08:00", day_offset: 0 }],
      summer_segments: null,
      winter_summer_schedule: null,
      paid_minutes: 600,
      tags: ["night"],
      counts_as_rest_day: false,
      counts_as_work_day: true,
      is_night: true,
      night_allowance_eligible: true,
      overtime_eligible: false,
      perf_eligible: true,
      perf_group: "夜班组",
      note: "标准大夜",
      sort_order: 20,
      version: 2,
      archived: false,
    };
    const draft = templateToDraft(tmpl);
    expect(draft.id).toBe("t-1");
    expect(draft.version).toBe(2);
    expect(draft.rest).toBe("no");
    expect(draft.work).toBe("yes");
    expect(draft.sync_wards).toBe(true);

    expect(buildTemplateSyncPayload("all", ["ward-1"])).toEqual({
      valid: true,
      payload: { ward_ids: null },
    });
    expect(buildTemplateSyncPayload("selected", ["ward-1", "ward-1", "ward-2"])).toEqual({
      valid: true,
      payload: { ward_ids: ["ward-1", "ward-2"] },
    });
    expect(buildTemplateSyncPayload("selected", []).valid).toBe(false);
  });
});

describe("S42-B audit event filtering & label formatting", () => {
  const EVENTS: AuditEvent[] = [
    {
      id: "e-1",
      action: "notification.bcc_send",
      target_type: "bcc_notification",
      target_id: "ward-1",
      detail: { sent_count: 2, skipped_unbound_count: 1 },
      trace_id: "tr-bcc-001",
      at: "2026-11-10T09:00:00Z",
      actor: "张护士长",
    },
    {
      id: "e-2",
      action: "rule_governance.upsert",
      target_type: "rule_governance_switch",
      target_id: "gov-1",
      detail: { scope_level: "ward", version: 2 },
      trace_id: "tr-gov-002",
      at: "2026-11-10T08:00:00Z",
      actor: "演示护理部",
    },
    {
      id: "e-3",
      action: "custom.unknown_event",
      target_type: "unknown_target",
      target_id: "x-99",
      detail: null,
      trace_id: null,
      at: "2026-11-10T07:00:00Z",
      actor: null,
    },
  ];

  it("formats known Chinese labels and falls back safely for unknown codes", () => {
    expect(formatAuditAction("notification.bcc_send")).toBe("发送私发通知");
    expect(formatAuditAction("rule_governance.upsert")).toBe("更新规则治理配置");
    expect(formatAuditAction("pregnancy_lactation.create")).toBe("登记孕哺限制");
    expect(formatAuditAction("pregnancy_lactation.terminate")).toBe("提前终止孕哺限制");
    expect(formatAuditAction("staff_support_ward.grant")).toBe("授予跨区支援权限");
    expect(formatAuditAction("staff_support_ward.revoke")).toBe("撤销跨区支援权限");
    expect(formatAuditAction("custom.unknown_event")).toBe("custom.unknown_event");
    expect(formatAuditTargetType("bcc_notification")).toBe("私发通知");
    expect(formatAuditTargetType("unknown_target")).toBe("unknown_target");
  });

  it("filters audit events by action, targetType, actor, and keyword", () => {
    expect(filterAuditEvents(EVENTS, {}).length).toBe(3);
    expect(filterAuditEvents(EVENTS, { action: "notification.bcc_send" }).map((e) => e.id)).toEqual(["e-1"]);
    expect(filterAuditEvents(EVENTS, { targetType: "rule_governance_switch" }).map((e) => e.id)).toEqual(["e-2"]);
    expect(filterAuditEvents(EVENTS, { actor: "护理部" }).map((e) => e.id)).toEqual(["e-2"]);
    expect(filterAuditEvents(EVENTS, { keyword: "tr-bcc-001" }).map((e) => e.id)).toEqual(["e-1"]);
    expect(filterAuditEvents(EVENTS, { keyword: "私发通知" }).map((e) => e.id)).toEqual(["e-1"]);
    expect(filterAuditEvents(EVENTS, { keyword: "skipped_unbound_count" }).map((e) => e.id)).toEqual(["e-1"]);
  });
});

describe("S42-B manual BCC form validation & result formatting", () => {
  it("rejects empty recipients, empty title/body, or over-length inputs", () => {
    const empty = validateBccForm({
      wardId: "ward-1",
      recipientStaffIds: [],
      title: "   ",
      body: "",
    });
    expect(empty.valid).toBe(false);
    expect(empty.errors.recipients).toBeTruthy();
    expect(empty.errors.title).toBeTruthy();
    expect(empty.errors.body).toBeTruthy();

    const tooLong = validateBccForm({
      wardId: "ward-1",
      recipientStaffIds: ["s-1"],
      title: "a".repeat(121),
      body: "b".repeat(1001),
    });
    expect(tooLong.valid).toBe(false);
    expect(tooLong.errors.title).toContain("120");
    expect(tooLong.errors.body).toContain("1000");
  });

  it("trims title/body, deduplicates recipients, and formats sent/skipped counts", () => {
    const ok = validateBccForm({
      wardId: "ward-1",
      recipientStaffIds: ["s-1", "s-2", "s-1"],
      title: "  排班变更提醒  ",
      body: "  请查收下周最新排班  ",
    });
    expect(ok.valid).toBe(true);
    expect(ok.payload).toEqual({
      recipient_staff_ids: ["s-1", "s-2"],
      title: "排班变更提醒",
      body: "请查收下周最新排班",
      ref_type: "ward",
      ref_id: "ward-1",
    });

    expect(formatBccSendSummary({ sent_count: 3, skipped_unbound_count: 0 })).toContain("已发送 3 人");
    const withSkipped = formatBccSendSummary({ sent_count: 2, skipped_unbound_count: 4 });
    expect(withSkipped).toContain("已发送 2 人");
    expect(withSkipped).toContain("跳过 4 人");
  });
});
