// Pure helpers for S43-B: Quick-Swap validation & cross-ward guard, Canvas PNG watermark
// & filename logic, two-level cross-ward support RBAC, admin user credentials validation,
// and strict monotonic governance bounds / upper-rule lock helpers.

import type {
  AdminCredentialsSetPayload,
  StrictBoundEntry,
  SupportApprovalLevel,
  SupportRequestStatus,
  SupportWardRequest,
} from "../api/s43bTypes";
import type { Assignment, RuleMeta, UserRole } from "../api/types";
import { type Draft, isLocked, type SwapCellTarget } from "../state/draft";

// -- Quick-Swap validation (Cap 4A / AC-04) -----------------------------------

export type CrossWardCheckResult =
  | { blocked: false }
  | { blocked: true; reason: "float_out" | "external_support" };

export function isCrossWardCell(
  assignments: readonly Assignment[] | undefined,
  wardId: string,
  staffCode: string,
  date: string,
): CrossWardCheckResult {
  if (!assignments || !date) return { blocked: false };
  for (const item of assignments) {
    if (item.slot !== "primary") continue;
    if (item.staff !== staffCode || item.date !== date) continue;
    if (item.is_external_support) {
      return { blocked: true, reason: "external_support" };
    }
    if (
      item.service_scope?.level === "ward" &&
      item.service_scope.id &&
      item.service_scope.id !== wardId
    ) {
      return { blocked: true, reason: "float_out" };
    }
  }
  return { blocked: false };
}

export type QuickSwapValidationResult =
  | { valid: true; shiftA: string; shiftB: string }
  | {
      valid: false;
      code: "INVALID_TARGET" | "SAME_CELL" | "LOCKED" | "CROSS_WARD" | "SAME_SHIFT";
      reason: string;
    };

export function validateQuickSwap(input: {
  draft: Draft;
  assignments?: readonly Assignment[];
  wardId: string;
  a: SwapCellTarget;
  b: SwapCellTarget;
}): QuickSwapValidationResult {
  const { draft, assignments, wardId, a, b } = input;
  const rowA = draft.cells[a.staff];
  const rowB = draft.cells[b.staff];
  const dateA = draft.dates[a.index];
  const dateB = draft.dates[b.index];

  if (!rowA || !rowB || !dateA || !dateB) {
    return { valid: false, code: "INVALID_TARGET", reason: "请选择有效的人员与日期格子" };
  }
  if (a.staff === b.staff && a.index === b.index) {
    return { valid: false, code: "SAME_CELL", reason: "不能与同一格子对调，请选择不同的班次格子" };
  }
  if (isLocked(draft, a.staff, a.index) || isLocked(draft, b.staff, b.index)) {
    return { valid: false, code: "LOCKED", reason: "所选格子包含已锁定班次，请先解除锁定后再对调" };
  }

  const sourceAssignments = assignments && assignments.length > 0 ? assignments : draft.baseAssignments;
  const cwA = isCrossWardCell(sourceAssignments, wardId, a.staff, dateA);
  if (cwA.blocked) {
    return {
      valid: false,
      code: "CROSS_WARD",
      reason:
        cwA.reason === "float_out"
          ? "格 A 属于跨区外派支援班次，工作台快捷对调不可直接变更，请通过大科联合排班或跨区支援流程处理"
          : "格 A 属于跨区入援班次，工作台快捷对调不可直接变更，请联系所属病区或科护士长协调",
    };
  }
  const cwB = isCrossWardCell(sourceAssignments, wardId, b.staff, dateB);
  if (cwB.blocked) {
    return {
      valid: false,
      code: "CROSS_WARD",
      reason:
        cwB.reason === "float_out"
          ? "格 B 属于跨区外派支援班次，工作台快捷对调不可直接变更，请通过大科联合排班或跨区支援流程处理"
          : "格 B 属于跨区入援班次，工作台快捷对调不可直接变更，请联系所属病区或科护士长协调",
    };
  }

  const shiftA = rowA[a.index] ?? "";
  const shiftB = rowB[b.index] ?? "";
  if (shiftA === shiftB) {
    return { valid: false, code: "SAME_SHIFT", reason: "两个格子当前班次相同，无需对调" };
  }

  return { valid: true, shiftA, shiftB };
}

// -- Canvas PNG Export watermark & filename (Cap 4B / AC-05) ------------------

export function shouldDrawDraftWatermark(input: {
  published: boolean;
  hardViolations: number;
  dirty: boolean;
}): boolean {
  return !input.published || input.hardViolations > 0 || input.dirty;
}

export function buildRosterPngFilename(input: {
  startDate: string;
  version: number;
  isDraft: boolean;
}): string {
  return `排班-${input.startDate}-第${input.version}版${input.isDraft ? "-草案" : ""}.png`;
}

// -- Two-Level Cross-Ward Support Requests (Cap 6A / AC-07) -------------------

export const SUPPORT_APPROVAL_LEVEL_TEXT: Record<SupportApprovalLevel, string> = {
  department: "大科审批（同大科）",
  nursing_dept: "护理部终审（跨大科）",
};

export const SUPPORT_REQUEST_STATUS_META: Record<
  SupportRequestStatus,
  { label: string; color: string }
> = {
  pending: { label: "待审批", color: "processing" },
  approved: { label: "已通过", color: "green" },
  rejected: { label: "已驳回", color: "red" },
  withdrawn: { label: "已撤回", color: "default" },
};

export function deriveSupportApprovalLevel(
  homeDepartmentId: string | null | undefined,
  supportDepartmentId: string | null | undefined,
): SupportApprovalLevel {
  if (homeDepartmentId && supportDepartmentId && homeDepartmentId === supportDepartmentId) {
    return "department";
  }
  return "nursing_dept";
}

export function canDecideSupportRequest(
  role: UserRole,
  approvalLevel: SupportApprovalLevel,
): boolean {
  if (role === "nursing_dept") return true;
  if (role === "dept_head_nurse") return approvalLevel === "department";
  return false;
}

export function canWithdrawSupportRequest(
  currentUserId: string | null | undefined,
  req: Pick<SupportWardRequest, "status" | "requested_by">,
): boolean {
  return Boolean(currentUserId && req.status === "pending" && req.requested_by === currentUserId);
}

// -- Admin User Credentials (Cap 5 / AC-06) -----------------------------------

const USERNAME_REGEX = /^[A-Za-z0-9._@-]{3,64}$/;
const HAS_LETTER_REGEX = /[A-Za-z]/;
const HAS_DIGIT_REGEX = /[0-9]/;

export function canManageUserCredentials(role: UserRole): boolean {
  return role === "nursing_dept" || role === "dept_head_nurse" || role === "head_nurse";
}

export function validateCredentialsInput(input: {
  username?: string | null;
  password?: string | null;
}):
  | { valid: true; payload: AdminCredentialsSetPayload }
  | { valid: false; error: string } {
  const cleanUser = (input.username ?? "").trim();
  const rawPass = input.password ?? "";

  if (!cleanUser && !rawPass) {
    return { valid: false, error: "请至少填写登录账号或新密码" };
  }
  if (cleanUser && !USERNAME_REGEX.test(cleanUser)) {
    return {
      valid: false,
      error: "登录账号须为 3–64 位，仅支持字母、数字及 . _ @ - 字符",
    };
  }
  if (rawPass) {
    if (
      rawPass.length < 8 ||
      rawPass.length > 128 ||
      !HAS_LETTER_REGEX.test(rawPass) ||
      !HAS_DIGIT_REGEX.test(rawPass)
    ) {
      return {
        valid: false,
        error: "密码长度至少 8 位且须同时包含字母和数字",
      };
    }
  }

  const payload: AdminCredentialsSetPayload = {};
  if (cleanUser) payload.username = cleanUser;
  if (rawPass) payload.password = rawPass;
  return { valid: true, payload };
}

// -- Strict Monotonic Governance & Upper-Rule Lock (Cap 6B / AC-08) -----------

export function isUpperRuleLocked(
  sourceLevel: RuleMeta["source_level"],
  strictMonotonicEnforced: boolean | undefined,
  role: UserRole,
): boolean {
  if (!strictMonotonicEnforced) return false;
  if (role === "nursing_dept") return false;
  return sourceLevel === "national" || sourceLevel === "hospital";
}

export function formatStrictBoundHint(bound: StrictBoundEntry, unit?: string): string {
  const suffix = unit ?? "";
  if (bound.op === "ge") {
    return `加严底线：≥ ${String(bound.limit)}${suffix}`;
  }
  if (bound.op === "le") {
    return `加严上限：≤ ${String(bound.limit)}${suffix}`;
  }
  return bound.limit === true ? "上级已开启，下级不可关闭" : "无收紧限制";
}

export function checkLocalStrictBoundViolation(
  value: boolean | number | undefined,
  bound: StrictBoundEntry | undefined,
): boolean {
  if (value === undefined || !bound) return false;
  if (bound.op === "ge" && typeof value === "number" && typeof bound.limit === "number") {
    return value < bound.limit;
  }
  if (bound.op === "le" && typeof value === "number" && typeof bound.limit === "number") {
    return value > bound.limit;
  }
  if (bound.op === "no_disable" && bound.limit === true && value === false) {
    return true;
  }
  return false;
}
