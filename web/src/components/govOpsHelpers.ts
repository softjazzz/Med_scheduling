// Pure helpers for S42-B: org scope RBAC, hospital shift template & sync payloads,
// multi-level rule governance diff/reset/whitelist normalization, audit event
// filtering & Chinese labels, and manual BCC notification validation.

import type {
  AuditEvent,
  GovernanceKey,
  GovernanceScopeLevel,
  HospitalShiftTemplate,
  ManualBccSendPayload,
  ManualBccSendResponse,
  OrgTreeResponse,
  ShiftSegment,
} from "../api/s42bTypes";
import type { UserRole, UserScopes } from "../api/types";

export interface GovernanceItemDef {
  key: GovernanceKey;
  label: string;
  kind: "bool" | "int";
  unit?: string;
  min?: number;
  max?: number;
  neverDelegatable?: boolean;
}

export const GOVERNANCE_ITEMS: readonly GovernanceItemDef[] = [
  { key: "pregnancy_prohibition_enabled", label: "孕哺禁排硬开关", kind: "bool", neverDelegatable: true },
  { key: "independent_duty_check_enabled", label: "独立值班资质校验开关", kind: "bool", neverDelegatable: true },
  { key: "department_load_balance_enabled", label: "大科负荷均衡开关", kind: "bool" },
  { key: "emergency_tier2_tier3_enabled", label: "应急二值+三值开关", kind: "bool", neverDelegatable: true },
  { key: "night_interval_hours", label: "夜班最小间隔", kind: "int", unit: "小时", min: 12, max: 96 },
  { key: "monthly_night_max", label: "自然月夜班上限", kind: "int", unit: "次", min: 1, max: 31 },
  { key: "daily_work_minutes_max", label: "单日工时上限", kind: "int", unit: "分钟", min: 240, max: 1440 },
  { key: "consecutive_night_max", label: "连续夜班上限", kind: "int", unit: "天", min: 1, max: 7 },
  { key: "mentor_capacity", label: "带教容量（1 师带实习生）", kind: "int", unit: "人", min: 1, max: 5 },
];

export const ALL_GOVERNANCE_KEYS: ReadonlySet<GovernanceKey> = new Set(
  GOVERNANCE_ITEMS.map((item) => item.key),
);

export const NEVER_DELEGATABLE_KEYS: ReadonlySet<GovernanceKey> = new Set(
  GOVERNANCE_ITEMS.filter((item) => item.neverDelegatable).map((item) => item.key),
);

export const TEMPLATE_STATE_TEXT: Record<HospitalShiftTemplate["state"], string> = {
  work: "上班",
  rest: "休息",
  leave: "假",
};

export const TEMPLATE_TAG_OPTIONS: readonly { value: string; label: string }[] = [
  { value: "day", label: "白班类" },
  { value: "evening", label: "小夜（晚班）类" },
  { value: "night", label: "夜班类" },
  { value: "admin", label: "行政班" },
  { value: "standby", label: "备班" },
  { value: "post_night", label: "夜下" },
  { value: "off", label: "休息类" },
  { value: "leave", label: "休假" },
  { value: "public_holiday", label: "公休" },
  { value: "training", label: "外出培训" },
];

export const PERF_FORBIDDEN_TAGS: ReadonlySet<string> = new Set([
  "off",
  "leave",
  "training",
  "public_holiday",
]);

export const TRI_OPTIONS: readonly { value: "default" | "yes" | "no"; label: string }[] = [
  { value: "default", label: "按类型默认" },
  { value: "yes", label: "计入" },
  { value: "no", label: "不计入" },
];

export interface OrgScopeOption {
  id: string;
  code: string;
  name: string;
  label: string;
  canWrite: boolean;
  parentLabel?: string;
}

export interface FlattenedOrgTree {
  campuses: OrgScopeOption[];
  departments: OrgScopeOption[];
  wards: OrgScopeOption[];
}

export function canViewTemplates(role: UserRole): boolean {
  return role !== "nurse";
}

export function canManageTemplates(role: UserRole): boolean {
  return role === "nursing_dept";
}

export function canViewAuditEvents(role: UserRole): boolean {
  return role === "nursing_dept" || role === "dept_head_nurse" || role === "head_nurse";
}

export function hasMultiLevelGovernanceRead(
  role: UserRole,
  scopes: UserScopes | undefined,
): boolean {
  if (role === "nurse" || !scopes) return false;
  return scopes.read_campus_ids.length > 0 || scopes.read_department_ids.length > 0;
}

export function canEditGovernanceScope(
  role: UserRole,
  scopes: UserScopes | undefined,
  level: GovernanceScopeLevel,
  scopeId: string,
  wardCanEditFromServer?: boolean,
): boolean {
  // Server strictly rejects dept_head_nurse, scheduler_specialist, and nurse on PUT.
  if (role === "dept_head_nurse" || role === "scheduler_specialist" || role === "nurse") {
    return false;
  }
  if (role === "head_nurse") {
    return level === "ward" && Boolean(wardCanEditFromServer);
  }
  // nursing_dept
  if (level === "ward") {
    if (wardCanEditFromServer !== undefined) return Boolean(wardCanEditFromServer);
    return Boolean(scopes?.write_ward_ids.includes(scopeId));
  }
  if (level === "department") {
    return Boolean(scopes?.write_department_ids.includes(scopeId));
  }
  if (level === "campus") {
    return Boolean(scopes?.write_campus_ids.includes(scopeId));
  }
  return false;
}

export function flattenOrgTree(tree: OrgTreeResponse | null | undefined): FlattenedOrgTree {
  if (!tree) return { campuses: [], departments: [], wards: [] };
  const campuses: OrgScopeOption[] = [];
  const departments: OrgScopeOption[] = [];
  const wards: OrgScopeOption[] = [];
  const seenWardIds = new Set<string>();
  const seenDeptIds = new Set<string>();

  const pushWard = (
    w: { id: string; code: string; name: string; can_write: boolean },
    parentLabel?: string,
  ) => {
    if (seenWardIds.has(w.id)) return;
    seenWardIds.add(w.id);
    wards.push({
      id: w.id,
      code: w.code,
      name: w.name,
      label: parentLabel ? `${w.name}（${w.code} · ${parentLabel}）` : `${w.name}（${w.code}）`,
      canWrite: w.can_write,
      parentLabel,
    });
  };

  for (const campus of tree.campuses ?? []) {
    campuses.push({
      id: campus.id,
      code: campus.code,
      name: campus.name,
      label: `${campus.name}（${campus.code}）`,
      canWrite: false,
    });
    for (const dept of campus.departments ?? []) {
      if (!seenDeptIds.has(dept.id)) {
        seenDeptIds.add(dept.id);
        departments.push({
          id: dept.id,
          code: dept.code,
          name: dept.name,
          label: `${dept.name}（${dept.code} · ${campus.name}）`,
          canWrite: false,
          parentLabel: campus.name,
        });
      }
      for (const ward of dept.wards ?? []) {
        pushWard(ward, `${campus.name} / ${dept.name}`);
      }
    }
    for (const ward of campus.wards ?? []) {
      pushWard(ward, campus.name);
    }
  }

  for (const dept of tree.unassigned_departments ?? []) {
    if (!seenDeptIds.has(dept.id)) {
      seenDeptIds.add(dept.id);
      departments.push({
        id: dept.id,
        code: dept.code,
        name: dept.name,
        label: `${dept.name}（${dept.code}）`,
        canWrite: false,
      });
    }
    for (const ward of dept.wards ?? []) {
      pushWard(ward, dept.name);
    }
  }

  for (const ward of tree.unassigned_wards ?? []) {
    pushWard(ward);
  }

  return { campuses, departments, wards };
}

export function getReadableGovernanceNodes(
  tree: OrgTreeResponse | null | undefined,
  scopes: UserScopes | undefined,
  level: "campus" | "department",
): OrgScopeOption[] {
  if (!tree || !scopes) return [];
  const flat = flattenOrgTree(tree);
  if (level === "campus") {
    const allowed = new Set(scopes.read_campus_ids);
    return flat.campuses.filter((c) => allowed.has(c.id));
  }
  const allowed = new Set(scopes.read_department_ids);
  return flat.departments.filter((d) => allowed.has(d.id));
}

export function getWritableWardsFromTree(tree: OrgTreeResponse | null | undefined): OrgScopeOption[] {
  return flattenOrgTree(tree).wards.filter((w) => w.canWrite);
}

// -- Rule governance payload & whitelist helpers -----------------------------

export function sanitizeWardOverridableKeys(keys: readonly string[]): string[] {
  const out = new Set<string>();
  for (const key of keys) {
    if (
      ALL_GOVERNANCE_KEYS.has(key as GovernanceKey) &&
      !NEVER_DELEGATABLE_KEYS.has(key as GovernanceKey)
    ) {
      out.add(key);
    }
  }
  return [...out].sort();
}

export function isWhitelistChanged(
  nextKeys: readonly string[] | null,
  baselineKeys: readonly string[] | undefined,
): boolean {
  if (nextKeys === null) return false;
  const a = sanitizeWardOverridableKeys(nextKeys);
  const b = sanitizeWardOverridableKeys(baselineKeys ?? []);
  if (a.length !== b.length) return true;
  return a.some((val, idx) => val !== b[idx]);
}

export interface BuildGovernancePutParams {
  expectedVersion: number;
  role: UserRole;
  scopeLevel: GovernanceScopeLevel;
  draftValues: Partial<Record<GovernanceKey, boolean | number>>;
  dirtyKeys: ReadonlySet<GovernanceKey>;
  resetKeys: ReadonlySet<GovernanceKey>;
  whitelist: readonly string[] | null;
  baselineWhitelist: readonly string[] | undefined;
  allowedWardKeys?: readonly string[];
  strictMonotonic?: {
    value: boolean | null;
    dirty: boolean;
  };
}

export function buildGovernancePutPayload(params: BuildGovernancePutParams): {
  payload: Record<string, unknown>;
  hasChanges: boolean;
} {
  const payload: Record<string, unknown> = {
    expected_version: params.expectedVersion,
  };
  if (
    params.role === "dept_head_nurse" ||
    params.role === "scheduler_specialist" ||
    params.role === "nurse"
  ) {
    return { payload, hasChanges: false };
  }
  if (params.role === "head_nurse" && params.scopeLevel !== "ward") {
    return { payload, hasChanges: false };
  }

  const allowedSet = new Set(params.allowedWardKeys ?? []);
  const keyPermitted = (key: GovernanceKey): boolean => {
    if (params.role === "nursing_dept") return true;
    return allowedSet.has(key);
  };

  for (const key of params.resetKeys) {
    if (keyPermitted(key)) {
      payload[key] = null;
    }
  }

  for (const key of params.dirtyKeys) {
    if (params.resetKeys.has(key)) continue;
    if (!keyPermitted(key)) continue;
    const val = params.draftValues[key];
    if (val !== undefined) {
      payload[key] = val;
    }
  }

  if (
    params.role === "nursing_dept" &&
    params.scopeLevel !== "ward" &&
    params.strictMonotonic?.dirty
  ) {
    payload.enforce_strict_monotonic = params.strictMonotonic.value;
  }

  if (
    params.role === "nursing_dept" &&
    params.whitelist !== null &&
    isWhitelistChanged(params.whitelist, params.baselineWhitelist)
  ) {
    payload.ward_overridable_keys = sanitizeWardOverridableKeys(params.whitelist);
  }

  return {
    payload,
    hasChanges: Object.keys(payload).length > 1,
  };
}

// -- Hospital shift template helpers -----------------------------------------

export interface TemplateDraft {
  id: string | null;
  version: number;
  code: string;
  display_name: string;
  color: string;
  state: HospitalShiftTemplate["state"];
  segments: ShiftSegment[];
  summer_enabled: boolean;
  summer_start_mmdd: string;
  summer_end_mmdd: string;
  summer_segments: ShiftSegment[];
  paid_minutes: number;
  paidTouched: boolean;
  tags: string[];
  rest: "default" | "yes" | "no";
  work: "default" | "yes" | "no";
  is_night: boolean;
  night_allowance_eligible: boolean;
  overtime_eligible: boolean;
  perf_eligible: boolean;
  perf_group: string;
  note: string;
  sort_order: number;
  sync_wards: boolean;
}

export function isTemplatePerfForbidden(
  state: HospitalShiftTemplate["state"],
  tags: readonly string[],
): boolean {
  return state === "rest" || state === "leave" || tags.some((t) => PERF_FORBIDDEN_TAGS.has(t));
}

export function calculateSegmentMinutes(segments: readonly ShiftSegment[]): number {
  return segments.reduce((sum, s) => {
    const [sh = 0, sm = 0] = s.start.split(":").map(Number);
    const [eh = 0, em = 0] = s.end.split(":").map(Number);
    let d = eh * 60 + em - (sh * 60 + sm);
    if (d <= 0) d += 24 * 60;
    return sum + (s.start === s.end ? 0 : d);
  }, 0);
}

export function formatShiftSegments(segments: readonly ShiftSegment[] | null | undefined): string {
  if (!segments || segments.length === 0) return "—";
  return segments.map((g) => `${g.day_offset === 1 ? "次日" : ""}${g.start}–${g.end}`).join("，");
}

function toTri(v: boolean | null | undefined): "default" | "yes" | "no" {
  return v === true ? "yes" : v === false ? "no" : "default";
}

function fromTri(v: "default" | "yes" | "no"): boolean | null {
  return v === "yes" ? true : v === "no" ? false : null;
}

export function createEmptyTemplateDraft(): TemplateDraft {
  return {
    id: null,
    version: 0,
    code: "",
    display_name: "",
    color: "#2f6bff",
    state: "work",
    segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
    summer_enabled: false,
    summer_start_mmdd: "05-01",
    summer_end_mmdd: "09-30",
    summer_segments: [],
    paid_minutes: 480,
    paidTouched: false,
    tags: [],
    rest: "default",
    work: "default",
    is_night: false,
    night_allowance_eligible: false,
    overtime_eligible: false,
    perf_eligible: true,
    perf_group: "",
    note: "",
    sort_order: 100,
    sync_wards: true,
  };
}

export function templateToDraft(t: HospitalShiftTemplate): TemplateDraft {
  const forbidden = isTemplatePerfForbidden(t.state, t.tags);
  return {
    id: t.id,
    version: t.version,
    code: t.code,
    display_name: t.display_name,
    color: t.color,
    state: t.state,
    segments: t.segments.map((g) => ({ ...g })),
    summer_enabled: Boolean(t.winter_summer_schedule?.enabled),
    summer_start_mmdd: t.winter_summer_schedule?.summer_start_mmdd ?? "05-01",
    summer_end_mmdd: t.winter_summer_schedule?.summer_end_mmdd ?? "09-30",
    summer_segments: (t.summer_segments ?? []).map((g) => ({ ...g })),
    paid_minutes: t.paid_minutes,
    paidTouched: true,
    tags: [...t.tags],
    rest: toTri(t.counts_as_rest_day),
    work: toTri(t.counts_as_work_day),
    is_night: Boolean(t.is_night),
    night_allowance_eligible: Boolean(t.night_allowance_eligible),
    overtime_eligible: Boolean(t.overtime_eligible),
    perf_eligible: forbidden ? false : Boolean(t.perf_eligible),
    perf_group: t.perf_group ?? "",
    note: t.note ?? "",
    sort_order: t.sort_order,
    sync_wards: true,
  };
}

function buildTemplateCommonFields(draft: TemplateDraft): Record<string, unknown> {
  const isWork = draft.state === "work";
  const segments = isWork ? draft.segments : [];
  const hasSummer = isWork && (draft.summer_enabled || draft.summer_segments.length > 0);
  return {
    display_name: draft.display_name.trim(),
    color: draft.color,
    state: draft.state,
    segments,
    summer_segments: hasSummer && draft.summer_segments.length > 0 ? draft.summer_segments : null,
    winter_summer_schedule:
      isWork && draft.summer_enabled
        ? {
            enabled: true,
            summer_start_mmdd: draft.summer_start_mmdd.trim() || null,
            summer_end_mmdd: draft.summer_end_mmdd.trim() || null,
          }
        : null,
    paid_minutes: draft.paid_minutes,
    tags: draft.tags,
    counts_as_rest_day: fromTri(draft.rest),
    counts_as_work_day: fromTri(draft.work),
    is_night: draft.is_night,
    night_allowance_eligible: draft.night_allowance_eligible,
    overtime_eligible: draft.overtime_eligible,
    perf_eligible: isTemplatePerfForbidden(draft.state, draft.tags) ? false : draft.perf_eligible,
    perf_group: draft.perf_group.trim() ? draft.perf_group.trim() : null,
    note: draft.note.trim() ? draft.note.trim() : null,
    sort_order: draft.sort_order,
  };
}

export function buildTemplateCreatePayload(draft: TemplateDraft): Record<string, unknown> {
  return {
    code: draft.code.trim(),
    ...buildTemplateCommonFields(draft),
  };
}

export function buildTemplatePatchPayload(
  draft: TemplateDraft,
  expectedVersion: number,
  syncWards: boolean,
): Record<string, unknown> {
  return {
    expected_version: expectedVersion,
    sync_wards: syncWards,
    ...buildTemplateCommonFields(draft),
  };
}

export function buildTemplateSyncPayload(
  mode: "all" | "selected",
  selectedWardIds: readonly string[],
): { valid: true; payload: { ward_ids: string[] | null } } | { valid: false; error: string } {
  if (mode === "all") {
    return { valid: true, payload: { ward_ids: null } };
  }
  const uniqueIds = [...new Set(selectedWardIds.filter((id) => id.trim().length > 0))];
  if (uniqueIds.length === 0) {
    return { valid: false, error: "请至少选择一个目标病区" };
  }
  if (uniqueIds.length > 200) {
    return { valid: false, error: "单次最多同步 200 个病区" };
  }
  return { valid: true, payload: { ward_ids: uniqueIds } };
}

// -- Audit event labels & filtering ------------------------------------------

export const AUDIT_ACTION_TEXT: Record<string, string> = {
  "hospital_shift_template.create": "新建全院班种模板",
  "hospital_shift_template.update": "修改全院班种模板",
  "hospital_shift_template.sync": "同步全院班种模板",
  "hospital_shift_template.archive": "停用全院班种模板",
  "rule_governance.upsert": "更新规则治理配置",
  "notification.bcc_send": "发送私发通知",
  "staff.create": "新增人员",
  "staff.update": "编辑人员",
  "staff.archive": "停用人员",
  "staff.import": "批量导入人员",
  "pregnancy_lactation.create": "登记孕哺限制",
  "pregnancy_lactation.terminate": "提前终止孕哺限制",
  "specialist.grant": "授予排班专员权限",
  "specialist.revoke": "撤销排班专员权限",
  "staff_support_ward.grant": "授予跨区支援权限",
  "staff_support_ward.revoke": "撤销跨区支援权限",
  "shift_type.create": "新增病区班种",
  "shift_type.update": "修改病区班种",
  "shift_type.archive": "停用病区班种",
  "rule_set.update": "更新病区规则集",
  "rule_set.apply_template": "套用科室模板",
  "roster.solve": "自动生成班表",
  "roster.manual_edit": "手工调整班表",
  "roster.batch_edit": "批量编辑班表",
  "roster.publish": "发布班表",
  "approval.submit": "提交班表审批",
  "approval.approve": "通过班表审批",
  "approval.reject": "驳回班表审批",
  "change_request.create": "提交变更申请",
  "change_request.approve": "审批通过变更申请",
  "change_request.reject": "驳回变更申请",
  "open_shift.create": "发布开放班",
  "open_shift.claim": "认领开放班",
  "open_shift.approve": "审批开放班",
  "user.bind_staff": "实名绑定档案",
  "period.create": "新建排班周期",
  "support_ward_request.create": "发起跨区支援申请",
  "support_ward_request.approve": "通过跨区支援申请",
  "support_ward_request.reject": "驳回跨区支援申请",
  "support_ward_request.withdraw": "撤回跨区支援申请",
  "auth.change_password": "修改本人登录密码",
  "auth.admin_set_credentials": "管理员设置账号凭据",
};

export const AUDIT_TARGET_TYPE_TEXT: Record<string, string> = {
  hospital_shift_template: "全院班种模板",
  rule_governance_switch: "规则治理配置",
  bcc_notification: "私发通知",
  staff: "人员档案",
  pregnancy_lactation: "孕哺限制",
  user: "用户账号",
  user_org_scope: "组织范围授权",
  staff_support_ward: "跨区支援授权",
  support_ward_request: "跨区支援申请",
  shift_type: "病区班种",
  rule_set: "规则集",
  roster: "班表版本",
  period: "排班周期",
  approval: "班表审批",
  change_request: "变更申请",
  open_shift: "开放班",
  app_user: "用户账号",
};

export function formatAuditAction(action: string): string {
  return AUDIT_ACTION_TEXT[action] ?? action;
}

export function formatAuditTargetType(targetType: string): string {
  return AUDIT_TARGET_TYPE_TEXT[targetType] ?? targetType;
}

export interface AuditEventFilter {
  action?: string;
  targetType?: string;
  actor?: string;
  keyword?: string;
}

export function filterAuditEvents(
  events: readonly AuditEvent[],
  filter: AuditEventFilter,
): AuditEvent[] {
  const actionNeedle = (filter.action ?? "").trim();
  const targetNeedle = (filter.targetType ?? "").trim();
  const actorNeedle = (filter.actor ?? "").trim().toLowerCase();
  const kwNeedle = (filter.keyword ?? "").trim().toLowerCase();

  return events.filter((ev) => {
    if (actionNeedle && ev.action !== actionNeedle) return false;
    if (targetNeedle && ev.target_type !== targetNeedle) return false;
    if (actorNeedle) {
      const actorText = (ev.actor ?? "").toLowerCase();
      if (!actorText.includes(actorNeedle)) return false;
    }
    if (kwNeedle) {
      const detailText = ev.detail ? JSON.stringify(ev.detail) : "";
      const haystack = [
        ev.action,
        formatAuditAction(ev.action),
        ev.target_type,
        formatAuditTargetType(ev.target_type),
        ev.target_id ?? "",
        ev.actor ?? "",
        ev.trace_id ?? "",
        detailText,
      ]
        .join(" ")
        .toLowerCase();
      if (!haystack.includes(kwNeedle)) return false;
    }
    return true;
  });
}

// -- Manual BCC notification validation & summary ----------------------------

export interface BccFormValidationResult {
  valid: boolean;
  errors: {
    recipients?: string;
    title?: string;
    body?: string;
  };
  payload?: ManualBccSendPayload;
}

export function validateBccForm(input: {
  wardId: string;
  recipientStaffIds: readonly string[];
  title: string;
  body: string;
}): BccFormValidationResult {
  const errors: BccFormValidationResult["errors"] = {};
  const uniqueIds = [...new Set(input.recipientStaffIds.filter((id) => id.trim().length > 0))];
  const title = input.title.trim();
  const body = input.body.trim();

  if (uniqueIds.length === 0) {
    errors.recipients = "请至少选择 1 位本病区在册收件人";
  } else if (uniqueIds.length > 500) {
    errors.recipients = "单次最多向 500 位人员发送私发通知";
  }

  if (title.length === 0) {
    errors.title = "请输入通知标题";
  } else if (title.length > 120) {
    errors.title = "通知标题不能超过 120 个字";
  }

  if (body.length === 0) {
    errors.body = "请输入通知正文";
  } else if (body.length > 1000) {
    errors.body = "通知正文不能超过 1000 个字";
  }

  if (errors.recipients || errors.title || errors.body) {
    return { valid: false, errors };
  }

  return {
    valid: true,
    errors: {},
    payload: {
      recipient_staff_ids: uniqueIds,
      title,
      body,
      ref_type: "ward",
      ref_id: input.wardId,
    },
  };
}

export function formatBccSendSummary(result: ManualBccSendResponse): string {
  if (result.skipped_unbound_count > 0) {
    return `私发通知已发送 ${result.sent_count} 人；另有 ${result.skipped_unbound_count} 人尚未绑定登录账号，已跳过 ${result.skipped_unbound_count} 人。`;
  }
  return `私发通知已发送 ${result.sent_count} 人。`;
}
