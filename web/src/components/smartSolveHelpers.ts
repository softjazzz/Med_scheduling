// Pure helpers for SmartSolveDrawer (S32 AC-07).

import type { JointSolveJob, Me, Period, ShiftType, WardSummary } from "../api/types";

export type SmartSolveMode = "single_auto" | "rotation_matrix" | "dept_joint";

export interface RotationPreset {
  id: string;
  label: string;
  pattern: string[];
}

export interface JointWardPeriodMatch {
  pairs: { ward_id: string; period_id: string }[];
  missingWardIds: string[];
  publishedWardIds: string[];
}

const JOINT_ROLES = new Set(["dept_head_nurse", "nursing_dept"]);

export function sameDepartmentWards(wards: WardSummary[], departmentId: string | null | undefined): WardSummary[] {
  if (!departmentId) return [];
  return wards.filter((w) => w.department_id === departmentId);
}

export function canUseDeptJointMode(me: Me, currentWard: WardSummary): boolean {
  if (!JOINT_ROLES.has(me.role)) return false;
  const deptId = currentWard.department_id;
  if (!deptId) return false;
  if (me.scopes && !me.scopes.write_department_ids.includes(deptId)) return false;
  return sameDepartmentWards(me.wards, deptId).length >= 2;
}

export function matchJointWardPeriods(
  selectedWardIds: string[],
  periodsByWard: Record<string, Period[]>,
  anchorPeriod: Period | null,
): JointWardPeriodMatch {
  if (!anchorPeriod) {
    return { pairs: [], missingWardIds: [...selectedWardIds], publishedWardIds: [] };
  }
  const pairs: { ward_id: string; period_id: string }[] = [];
  const missingWardIds: string[] = [];
  const publishedWardIds: string[] = [];
  for (const wardId of selectedWardIds) {
    const list = periodsByWard[wardId] ?? [];
    const matched = list.find(
      (p) => p.start_date === anchorPeriod.start_date && p.end_date === anchorPeriod.end_date,
    );
    if (!matched) {
      missingWardIds.push(wardId);
    } else if (matched.published_version !== null) {
      publishedWardIds.push(wardId);
    } else {
      pairs.push({ ward_id: wardId, period_id: matched.id });
    }
  }
  return { pairs, missingWardIds, publishedWardIds };
}

export function buildRotationMatrixPresets(shifts: ShiftType[]): RotationPreset[] {
  const active = shifts.filter((s) => !s.archived);
  const codes = new Set(active.map((s) => s.code));
  const candidates: RotationPreset[] = [
    { id: "apn_5", label: "APN 标准轮转（A-P-N-夜下-休）", pattern: ["A", "P", "N", "夜下", "休"] },
    { id: "an_4", label: "白夜轮转（A-N-夜下-休）", pattern: ["A", "N", "夜下", "休"] },
    { id: "ap_3", label: "白小轮转（A-P-休）", pattern: ["A", "P", "休"] },
  ];
  const valid = candidates.filter((c) => c.pattern.every((code) => codes.has(code)));
  if (valid.length > 0) return valid;

  const workCodes = active.filter((s) => s.state === "work").map((s) => s.code);
  const restCodes = active.filter((s) => s.state === "rest").map((s) => s.code);
  const fallback = [...workCodes.slice(0, 3), ...restCodes.slice(0, 1)].slice(0, 7);
  if (fallback.length >= 2) {
    return [{ id: "default_auto", label: `科室默认轮转（${fallback.join("-")}）`, pattern: fallback }];
  }
  return [];
}

export function extractDeptBalanceScore(job: JointSolveJob): number | null {
  const stage = job.stages.find((s) => s.tier === "dept_balance");
  if (stage) return stage.objective;
  for (const [k, v] of Object.entries(job.measures ?? {})) {
    if (k.toLowerCase().includes("dept") || k.toLowerCase().includes("balance") || k.toLowerCase().includes("t14")) {
      return v;
    }
  }
  return null;
}
