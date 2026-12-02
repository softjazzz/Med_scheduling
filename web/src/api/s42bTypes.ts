// S42-B types for hospital shift templates, multi-level rule governance,
// ward audit events, and manual BCC notifications (Capabilities 5-7).

import type {
  GovernanceEffectiveEntry,
  GovernanceKey,
  HospitalShiftTemplate,
  ShiftSegment,
  SoftObjectiveItem,
  WinterSummerSchedule,
} from "./types";

export interface OrgWardNode {
  id: string;
  code: string;
  name: string;
  department_id: string | null;
  can_write: boolean;
}

export interface OrgDepartmentNode {
  id: string;
  code: string;
  name: string;
  campus_id: string | null;
  wards: OrgWardNode[];
}

export interface OrgCampusNode {
  id: string;
  code: string;
  name: string;
  departments: OrgDepartmentNode[];
  wards: OrgWardNode[];
}

export interface OrgTreeResponse {
  campuses: OrgCampusNode[];
  unassigned_departments: OrgDepartmentNode[];
  unassigned_wards: OrgWardNode[];
}

export interface ShiftTemplateSyncResponse {
  synced_ward_ids: string[];
  created_count: number | null;
  updated_count: number | null;
  count_reconciliation_unavailable?: boolean;
}

export type GovernanceScopeLevel = "campus" | "department" | "ward";
export type FullGovernanceScopeLevel = "tenant" | GovernanceScopeLevel;

export interface ScopeRuleGovernanceResponse {
  scope_level: FullGovernanceScopeLevel;
  scope_id: string;
  version: number;
  values: Record<GovernanceKey, boolean | number | null>;
  ward_overridable_keys: string[];
  effective: Record<GovernanceKey, GovernanceEffectiveEntry>;
  effective_ward_overridable_keys: string[];
  soft_objective_order: SoftObjectiveItem[];
}

export interface AuditEvent {
  id: string;
  action: string;
  target_type: string;
  target_id: string | null;
  detail: Record<string, unknown> | null;
  trace_id: string | null;
  at: string;
  actor: string | null;
}

export interface ManualBccSendPayload {
  recipient_staff_ids: string[];
  title: string;
  body: string;
  ref_type: "ward";
  ref_id: string;
}

export interface ManualBccSendResponse {
  sent_count: number;
  skipped_unbound_count: number;
}

export type {
  GovernanceEffectiveEntry,
  GovernanceKey,
  HospitalShiftTemplate,
  ShiftSegment,
  SoftObjectiveItem,
  WinterSummerSchedule,
};
