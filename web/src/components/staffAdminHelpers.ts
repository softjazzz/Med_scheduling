// Pure RBAC gating, validation, payload builders, and org-tree helpers for S42-A.

import { ApiError } from "../api/client";
import type {
  AccessMode,
  LongAbsence,
  LongAbsenceCategory,
  OrgTree,
  OrgWardNode,
  PregnancyEffectiveState,
  PregnancyRestrictions,
  PregnancyStatusType,
  SpecialistScopeItem,
  SpecialistScopeLevel,
  StaffCreatePayload,
  StaffDetail,
  StaffPatchPayload,
  StaffPool,
} from "../api/s42aTypes";
import type { Me, UserRole, UserScopes } from "../api/types";

export const PHONE_REGEX = /^1[3-9]\d{9}$/;
export const STAFF_CODE_REGEX = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/;
export const MAX_TARGET_HOURS = 62 * 24;

export const PREGNANCY_STATUS_TEXT: Record<PregnancyStatusType, string> = {
  pregnancy: "孕期",
  lactation: "哺乳期",
};

export const PREGNANCY_STATE_META: Record<PregnancyEffectiveState, { label: string; color: string }> = {
  active: { label: "生效中", color: "magenta" },
  scheduled: { label: "待生效", color: "blue" },
  expired: { label: "已到期", color: "default" },
  terminated: { label: "已终止", color: "warning" },
};

export const PREGNANCY_RESTRICTION_LABELS: ReadonlyArray<{
  key: keyof PregnancyRestrictions;
  label: string;
}> = [
  { key: "forbid_night", label: "禁止夜班" },
  { key: "forbid_oncall_tier2", label: "禁止二值听班" },
  { key: "forbid_high_risk", label: "禁止高危/辐射/隔离班次" },
  { key: "enforce_daily_hours_cap", label: "执行单日工时上限" },
  { key: "prefer_day", label: "优先安排白班" },
];

export const LONG_ABSENCE_CATEGORY_TEXT: Record<LongAbsenceCategory, string> = {
  leave: "休假",
  training: "进修/培训",
  other: "其他",
};

export const SCOPE_LEVEL_TEXT: Record<SpecialistScopeLevel, string> = {
  tenant: "全院",
  campus: "院区",
  department: "大科",
  ward: "病区",
};

export const ACCESS_MODE_TEXT: Record<AccessMode, string> = {
  read: "只读",
  write: "读写",
};

// -- RBAC helpers -------------------------------------------------------------

export function isManagerRole(role: UserRole): boolean {
  return role === "nursing_dept" || role === "dept_head_nurse" || role === "head_nurse";
}

/** Managers see the full phone column; scheduler_specialist never sees it; nurse only sees self phone. */
export function canViewStaffPhoneColumn(role: UserRole): boolean {
  return isManagerRole(role);
}

/** Only managers may edit or submit staff phone numbers. */
export function canEditStaffPhone(role: UserRole): boolean {
  return isManagerRole(role);
}

/** Managers see pregnancy summary column; scheduler_specialist has zero entry points or requests. */
export function canViewPregnancyColumn(role: UserRole): boolean {
  return isManagerRole(role);
}

/** Managers may inspect ward pregnancy records; nurse may only inspect their own bound staff record. */
export function canOpenPregnancyDrawer(
  role: UserRole,
  viewerStaffId: string | null | undefined,
  targetStaffId: string,
): boolean {
  if (isManagerRole(role)) return true;
  if (role === "nurse") return Boolean(viewerStaffId) && viewerStaffId === targetStaffId;
  return false;
}

/** Write (register / early terminate) is strictly head_nurse on a writable ward. */
export function canManagePregnancy(role: UserRole, canWriteWard: boolean): boolean {
  return role === "head_nurse" && canWriteWard;
}

export function canViewSpecialistTab(role: UserRole): boolean {
  return role === "nursing_dept";
}

export function canViewSupportWardTab(role: UserRole): boolean {
  return role === "dept_head_nurse" || role === "nursing_dept";
}

export function shouldShowStaffTabs(role: UserRole): boolean {
  return canViewSpecialistTab(role) || canViewSupportWardTab(role);
}

export function canWriteDepartment(me: Me, departmentId: string): boolean {
  return Boolean(me.scopes?.write_department_ids.includes(departmentId));
}

// -- Validation ---------------------------------------------------------------

export function validatePhone(value: string | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (!PHONE_REGEX.test(trimmed)) {
    return "手机号格式不正确，请填写 11 位中国大陆手机号";
  }
  return null;
}

export function validateStaffCode(value: string | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (!STAFF_CODE_REGEX.test(trimmed)) {
    return "代号须以字母或数字开头，仅含字母、数字、_ . : -，最长 64 位";
  }
  return null;
}

export function validateDateRange(
  start: string | null | undefined,
  end: string | null | undefined,
  message = "结束日期不能早于开始日期",
): string | null {
  if (start && end && end < start) return message;
  return null;
}

// -- Form values & payload builders ------------------------------------------

export interface StaffFormValues {
  code?: string;
  employee_no: string;
  name: string;
  job_title?: string | null;
  phone?: string | null;
  mentor_qualified: boolean;
  labels: string[];
  pools: StaffPool[];
  sites: string[];
  employment_start?: string | null;
  employment_end?: string | null;
  target_hours?: number | null;
  long_absences: LongAbsence[];
}

function normalizeStringList(items: readonly string[] | undefined): string[] {
  if (!items) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of items) {
    const trimmed = raw.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
  }
  return out;
}

function normalizeNullableString(value: string | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function normalizeLongAbsences(items: readonly LongAbsence[] | undefined): LongAbsence[] {
  if (!items) return [];
  return items
    .filter((a) => Boolean(a.start) && Boolean(a.end))
    .map((a) => ({
      start: a.start,
      end: a.end,
      category: a.category ?? "other",
    }));
}

function sortedEqual(a: readonly string[], b: readonly string[]): boolean {
  const sa = [...new Set(a)].sort();
  const sb = [...new Set(b)].sort();
  if (sa.length !== sb.length) return false;
  return sa.every((v, i) => v === sb[i]);
}

function absencesEqual(a: readonly LongAbsence[], b: readonly LongAbsence[]): boolean {
  if (a.length !== b.length) return false;
  return a.every(
    (item, i) =>
      item.start === b[i]?.start && item.end === b[i]?.end && item.category === b[i]?.category,
  );
}

export function buildStaffCreatePayload(
  values: StaffFormValues,
  options: { includePhone: boolean },
): StaffCreatePayload {
  const code = normalizeNullableString(values.code);
  const pools: StaffPool[] = values.pools.length > 0 ? [...new Set(values.pools)] : ["rotating"];
  const targetMinutes =
    values.target_hours !== null && values.target_hours !== undefined && !Number.isNaN(values.target_hours)
      ? Math.round(values.target_hours * 60)
      : null;

  const payload: StaffCreatePayload = {
    employee_no: values.employee_no.trim(),
    name: values.name.trim(),
    job_title: normalizeNullableString(values.job_title),
    mentor_qualified: Boolean(values.mentor_qualified),
    labels: normalizeStringList(values.labels),
    pools,
    sites: normalizeStringList(values.sites),
    employment_start: normalizeNullableString(values.employment_start),
    employment_end: normalizeNullableString(values.employment_end),
    target_minutes: targetMinutes,
    long_absences: normalizeLongAbsences(values.long_absences),
  };

  if (code) {
    payload.code = code;
  }
  if (options.includePhone) {
    payload.phone = normalizeNullableString(values.phone);
  }

  return payload;
}

export function buildStaffPatchPayload(
  initial: StaffDetail,
  values: StaffFormValues,
  options: { includePhone: boolean },
): StaffPatchPayload {
  const payload: StaffPatchPayload = {
    expected_version: initial.version ?? 0,
  };

  const nextEmpNo = values.employee_no.trim();
  if (nextEmpNo !== (initial.employee_no ?? "")) {
    payload.employee_no = nextEmpNo;
  }

  const nextName = values.name.trim();
  if (nextName !== initial.name) {
    payload.name = nextName;
  }

  const nextJobTitle = normalizeNullableString(values.job_title);
  if (nextJobTitle !== (initial.job_title ?? null)) {
    payload.job_title = nextJobTitle;
  }

  const nextMentor = Boolean(values.mentor_qualified);
  if (nextMentor !== Boolean(initial.mentor_qualified)) {
    payload.mentor_qualified = nextMentor;
  }

  const nextLabels = normalizeStringList(values.labels);
  if (!sortedEqual(nextLabels, initial.labels ?? [])) {
    payload.labels = nextLabels;
  }

  const nextPools: StaffPool[] = values.pools.length > 0 ? [...new Set(values.pools)] : ["rotating"];
  if (!sortedEqual(nextPools, initial.pools ?? ["rotating"])) {
    payload.pools = nextPools;
  }

  const nextSites = normalizeStringList(values.sites);
  if (!sortedEqual(nextSites, initial.sites ?? [])) {
    payload.sites = nextSites;
  }

  const nextStart = normalizeNullableString(values.employment_start);
  if (nextStart !== (initial.employment_start ?? null)) {
    payload.employment_start = nextStart;
  }

  const nextEnd = normalizeNullableString(values.employment_end);
  if (nextEnd !== (initial.employment_end ?? null)) {
    payload.employment_end = nextEnd;
  }

  const nextTargetMinutes =
    values.target_hours !== null && values.target_hours !== undefined && !Number.isNaN(values.target_hours)
      ? Math.round(values.target_hours * 60)
      : null;
  if (nextTargetMinutes !== (initial.target_minutes ?? null)) {
    payload.target_minutes = nextTargetMinutes;
  }

  const nextAbsences = normalizeLongAbsences(values.long_absences);
  if (!absencesEqual(nextAbsences, initial.long_absences ?? [])) {
    payload.long_absences = nextAbsences;
  }

  // Strictly omit `phone` for non-manager editors (e.g. scheduler_specialist) so existing phones are never cleared.
  if (options.includePhone) {
    const nextPhone = normalizeNullableString(values.phone);
    if (nextPhone !== (initial.phone ?? null)) {
      payload.phone = nextPhone;
    }
  }

  return payload;
}

export function formatConflictMessage(err: unknown): string {
  if (!(err instanceof ApiError)) {
    return "操作失败，请稍后重试";
  }
  if (err.code === "VERSION_CONFLICT") {
    const current = err.conflict?.current_version;
    const versionHint = current !== undefined ? `（当前最新版本 v${String(current)}）` : "";
    return `${err.display}${versionHint}，请点击刷新获取最新数据后重试`;
  }
  if (err.code === "RULES_WOULD_BREAK") {
    return `${err.display}（请先前往「规则」页面调整引用该人员的规则后再操作）`;
  }
  return err.display;
}

// -- Org tree & scope helpers -------------------------------------------------

export interface FlatCampus {
  id: string;
  code: string;
  name: string;
}

export interface FlatDepartment {
  id: string;
  code: string;
  name: string;
  campus_id: string | null;
  campus_name: string | null;
  wards: OrgWardNode[];
}

export interface FlatWard {
  id: string;
  code: string;
  name: string;
  department_id: string | null;
  department_name: string | null;
  campus_id: string | null;
  can_write: boolean;
}

export interface FlattenedOrgTree {
  campuses: FlatCampus[];
  departments: FlatDepartment[];
  wards: FlatWard[];
  scopeLabelMap: Map<string, string>;
}

export function flattenOrgTree(tree: OrgTree | null | undefined): FlattenedOrgTree {
  const campuses: FlatCampus[] = [];
  const departments: FlatDepartment[] = [];
  const wards: FlatWard[] = [];
  const seenWards = new Set<string>();
  const scopeLabelMap = new Map<string, string>();

  if (!tree) {
    return { campuses, departments, wards, scopeLabelMap };
  }

  const addWard = (w: OrgWardNode, departmentName: string | null, campusId: string | null) => {
    if (seenWards.has(w.id)) return;
    seenWards.add(w.id);
    wards.push({
      id: w.id,
      code: w.code,
      name: w.name,
      department_id: w.department_id,
      department_name: departmentName,
      campus_id: campusId,
      can_write: w.can_write,
    });
    scopeLabelMap.set(`ward:${w.id}`, `${w.name}（${w.code}）`);
  };

  for (const campus of tree.campuses) {
    campuses.push({ id: campus.id, code: campus.code, name: campus.name });
    scopeLabelMap.set(`campus:${campus.id}`, `${campus.name}（${campus.code}）`);
    for (const dept of campus.departments) {
      departments.push({
        id: dept.id,
        code: dept.code,
        name: dept.name,
        campus_id: campus.id,
        campus_name: campus.name,
        wards: dept.wards,
      });
      scopeLabelMap.set(`department:${dept.id}`, `${dept.name}（${dept.code}）`);
      for (const ward of dept.wards) {
        addWard(ward, dept.name, campus.id);
      }
    }
    for (const ward of campus.wards) {
      addWard(ward, null, campus.id);
    }
  }

  for (const dept of tree.unassigned_departments) {
    departments.push({
      id: dept.id,
      code: dept.code,
      name: dept.name,
      campus_id: null,
      campus_name: null,
      wards: dept.wards,
    });
    scopeLabelMap.set(`department:${dept.id}`, `${dept.name}（${dept.code}）`);
    for (const ward of dept.wards) {
      addWard(ward, dept.name, null);
    }
  }

  for (const ward of tree.unassigned_wards) {
    addWard(ward, null, null);
  }

  return { campuses, departments, wards, scopeLabelMap };
}

export function filterGrantableScopes(
  tree: OrgTree | null | undefined,
  scopes: UserScopes | undefined,
): { campuses: FlatCampus[]; departments: FlatDepartment[]; wards: FlatWard[] } {
  const flat = flattenOrgTree(tree);
  if (!scopes) {
    return {
      campuses: flat.campuses,
      departments: flat.departments,
      wards: flat.wards.filter((w) => w.can_write),
    };
  }
  const writeCampuses = new Set(scopes.write_campus_ids);
  const writeDepts = new Set(scopes.write_department_ids);
  const writeWards = new Set(scopes.write_ward_ids);

  return {
    campuses: flat.campuses.filter((c) => writeCampuses.has(c.id)),
    departments: flat.departments.filter((d) => writeDepts.has(d.id)),
    wards: flat.wards.filter((w) => writeWards.has(w.id)),
  };
}

export interface ReadableDepartment extends FlatDepartment {
  canWrite: boolean;
}

export function getReadableDepartments(
  tree: OrgTree | null | undefined,
  scopes: UserScopes | undefined,
): ReadableDepartment[] {
  const flat = flattenOrgTree(tree);
  if (!scopes) {
    return flat.departments.map((d) => ({ ...d, canWrite: false }));
  }
  const readSet = new Set(scopes.read_department_ids);
  const writeSet = new Set(scopes.write_department_ids);
  return flat.departments
    .filter((d) => readSet.has(d.id))
    .map((d) => ({
      ...d,
      canWrite: writeSet.has(d.id),
    }));
}

export function getTargetSupportWards(
  departmentWards: readonly OrgWardNode[],
  homeWardId: string | null | undefined,
): OrgWardNode[] {
  if (!homeWardId) return [...departmentWards];
  return departmentWards.filter((w) => w.id !== homeWardId);
}

export function hasDuplicateScope(items: readonly SpecialistScopeItem[]): boolean {
  const seen = new Set<string>();
  for (const item of items) {
    const key = `${item.scope_level}:${item.scope_id}`;
    if (seen.has(key)) return true;
    seen.add(key);
  }
  return false;
}

export function formatScopeLabel(
  scopeLevel: SpecialistScopeLevel,
  scopeId: string,
  scopeLabelMap: ReadonlyMap<string, string>,
): string {
  if (scopeLevel === "tenant") return "全院（当前医院）";
  return scopeLabelMap.get(`${scopeLevel}:${scopeId}`) ?? scopeId;
}
