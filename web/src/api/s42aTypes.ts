// TypeScript contracts for S42-A (Capabilities 1–4: staff CRUD/phone/archive,
// pregnancy/lactation, specialist authorization, and cross-ward support).

import type { SupportWardGrant, UserRole } from "./types";

export type { SupportWardGrant };

export type StaffPool = "rotating" | "fixed_admin" | "fixed_night";
export type LongAbsenceCategory = "leave" | "training" | "other";

export interface LongAbsence {
  start: string;
  end: string;
  category: LongAbsenceCategory;
}

export type PregnancyStatusType = "pregnancy" | "lactation";
export type PregnancyEffectiveState = "active" | "scheduled" | "expired" | "terminated";

export interface PregnancyRestrictions {
  forbid_night: boolean;
  forbid_oncall_tier2: boolean;
  forbid_high_risk: boolean;
  enforce_daily_hours_cap: boolean;
  prefer_day: boolean;
}

export interface PregnancySummary {
  id: string;
  status_type: PregnancyStatusType;
  start_date: string;
  end_date: string;
  effective_state: "active";
  active: true;
  restrictions: PregnancyRestrictions;
}

export interface PregnancyRecord {
  id: string;
  ward_id: string;
  staff_id: string;
  status_type: PregnancyStatusType;
  start_date: string;
  end_date: string;
  effective_state: PregnancyEffectiveState;
  active: boolean;
  restrictions: PregnancyRestrictions;
  version: number;
  created_at: string;
  terminated_at: string | null;
  termination_note: string | null;
}

/** Three-tier projected staff record returned by GET/POST/PATCH /wards/{ward_id}/staff. */
export interface StaffDetail {
  id: string;
  code: string;
  name: string;
  archived: boolean;
  employee_no?: string;
  labels?: string[];
  pools?: StaffPool[];
  sites?: string[];
  employment_start?: string | null;
  employment_end?: string | null;
  target_minutes?: number | null;
  long_absences?: LongAbsence[];
  job_title?: string | null;
  mentor_qualified?: boolean;
  version?: number;
  phone?: string | null;
  pregnancy_lactation?: PregnancySummary | null;
}

export interface StaffCreatePayload {
  code?: string;
  employee_no: string;
  name: string;
  labels?: string[];
  pools?: StaffPool[];
  sites?: string[];
  employment_start?: string | null;
  employment_end?: string | null;
  target_minutes?: number | null;
  long_absences?: LongAbsence[];
  phone?: string | null;
  job_title?: string | null;
  mentor_qualified?: boolean;
}

export interface StaffPatchPayload {
  expected_version: number;
  employee_no?: string;
  name?: string;
  labels?: string[];
  pools?: StaffPool[];
  sites?: string[];
  employment_start?: string | null;
  employment_end?: string | null;
  target_minutes?: number | null;
  long_absences?: LongAbsence[];
  phone?: string | null;
  job_title?: string | null;
  mentor_qualified?: boolean;
}

export interface PregnancyCreatePayload {
  status_type: PregnancyStatusType;
  start_date: string;
  end_date: string;
}

export interface PregnancyTerminatePayload {
  expected_version: number;
  note?: string | null;
}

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

export interface OrgTree {
  campuses: OrgCampusNode[];
  unassigned_departments: OrgDepartmentNode[];
  unassigned_wards: OrgWardNode[];
}

export type SpecialistScopeLevel = "tenant" | "campus" | "department" | "ward";
export type GrantableScopeLevel = "campus" | "department" | "ward";
export type AccessMode = "read" | "write";

export interface SpecialistScopeItem {
  scope_level: GrantableScopeLevel;
  scope_id: string;
  access_mode: AccessMode;
  allow_cross_ward_copy: boolean;
}

export interface SpecialistGrant {
  id: string;
  user_id: string;
  scope_level: SpecialistScopeLevel;
  scope_id: string;
  access_mode: AccessMode;
  allow_cross_ward_copy: boolean;
  granted_by: string | null;
  granted_at: string;
  revoked_at: string | null;
  user_display_name?: string;
  user_role?: UserRole;
  employee_no?: string | null;
  job_title?: string | null;
}

export interface SpecialistCandidate {
  user_id: string;
  staff_id: string | null;
  role: UserRole;
  employee_no: string | null;
  name: string;
  job_title: string | null;
  ward_id: string | null;
  department_id: string | null;
  current_scopes: SpecialistGrant[];
}

export interface SpecialistGrantCreatePayload {
  user_id: string;
  scopes: SpecialistScopeItem[];
}

export interface SpecialistGrantCreateResponse {
  user_id: string;
  role: UserRole;
  grants: SpecialistGrant[];
}

export interface SpecialistRevokeResponse {
  id: string;
  user_id: string;
  revoked_at: string;
  demoted: boolean;
  role: UserRole;
}

export interface SupportWardCreatePayload {
  staff_id: string;
  home_ward_id: string;
  support_ward_id: string;
}
