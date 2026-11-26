// Pure helpers for SmartSolveDrawer (S32 AC-07, S33 AC-07).

import type { JointSolveJob, JointSolveWardResult, Me, Period, ShiftType, WardSummary } from "../api/types";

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

export interface FortnightWardPeriodEntry {
  ward_id: string;
  week1_period_id: string;
  week2_period_id: string;
}

export interface FortnightWardPeriodMatch {
  entries: FortnightWardPeriodEntry[];
  missingWeek1WardIds: string[];
  missingWeek2WardIds: string[];
  publishedWardIds: string[];
  week2Range: { start_date: string; end_date: string } | null;
}

export interface FortnightWardResultGroup {
  ward_id: string;
  week1?: JointSolveWardResult;
  week2?: JointSolveWardResult;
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

function addDaysIso(iso: string, offsetDays: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  const dt = new Date(Date.UTC(y ?? 1970, (m ?? 1) - 1, (d ?? 1) + offsetDays));
  const yy = String(dt.getUTCFullYear()).padStart(4, "0");
  const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(dt.getUTCDate()).padStart(2, "0");
  return `${yy}-${mm}-${dd}`;
}

function periodLengthDays(p: Period): number {
  const [y1, m1, d1] = p.start_date.split("-").map(Number);
  const [y2, m2, d2] = p.end_date.split("-").map(Number);
  const t1 = Date.UTC(y1 ?? 1970, (m1 ?? 1) - 1, d1 ?? 1);
  const t2 = Date.UTC(y2 ?? 1970, (m2 ?? 1) - 1, d2 ?? 1);
  return Math.round((t2 - t1) / 86400000) + 1;
}

export function matchFortnightWardPeriods(
  selectedWardIds: string[],
  periodsByWard: Record<string, Period[]>,
  anchorPeriod: Period | null,
): FortnightWardPeriodMatch {
  if (!anchorPeriod || periodLengthDays(anchorPeriod) !== 7) {
    return {
      entries: [],
      missingWeek1WardIds: [...selectedWardIds],
      missingWeek2WardIds: [],
      publishedWardIds: [],
      week2Range: null,
    };
  }
  const week2Start = addDaysIso(anchorPeriod.end_date, 1);
  const week2End = addDaysIso(week2Start, 6);
  const entries: FortnightWardPeriodEntry[] = [];
  const missingWeek1WardIds: string[] = [];
  const missingWeek2WardIds: string[] = [];
  const publishedWardIds: string[] = [];

  for (const wardId of selectedWardIds) {
    const list = periodsByWard[wardId] ?? [];
    const w1 = list.find(
      (p) => p.start_date === anchorPeriod.start_date && p.end_date === anchorPeriod.end_date,
    );
    if (!w1) {
      missingWeek1WardIds.push(wardId);
      continue;
    }
    const w2 = list.find((p) => p.start_date === week2Start && p.end_date === week2End);
    if (!w2) {
      missingWeek2WardIds.push(wardId);
      continue;
    }
    if (w1.published_version !== null || w2.published_version !== null) {
      publishedWardIds.push(wardId);
      continue;
    }
    entries.push({
      ward_id: wardId,
      week1_period_id: w1.id,
      week2_period_id: w2.id,
    });
  }

  return {
    entries,
    missingWeek1WardIds,
    missingWeek2WardIds,
    publishedWardIds,
    week2Range: { start_date: week2Start, end_date: week2End },
  };
}

export function groupFortnightWardResults(wards: JointSolveWardResult[]): FortnightWardResultGroup[] {
  const byWard = new Map<string, FortnightWardResultGroup>();
  for (const item of wards) {
    let group = byWard.get(item.ward_id);
    if (!group) {
      group = { ward_id: item.ward_id };
      byWard.set(item.ward_id, group);
    }
    if (item.week_index === 2) {
      group.week2 = item;
    } else {
      group.week1 = item;
    }
  }
  return [...byWard.values()];
}
