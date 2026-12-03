// TypeScript contracts for S43-B: Workbench Quick-Swap, Canvas PNG Export,
// Two-Level Cross-Ward Support Requests, Admin User Credentials, and
// Strict Monotonic Rule Governance.

import type { ScopeRuleGovernanceResponse } from "./s42bTypes";
import type { RuleGovernanceResponse, UserRole } from "./types";

// -- Workbench Quick-Swap & Swap Candidates -----------------------------------

export interface SwapCandidateItem {
  staff: string;
  staff_id?: string;
  staff_name?: string;
  their_shift: string;
  my_shift: string | null;
}

export interface SwapCandidatesResponse {
  version: number;
  date: string;
  staff: string;
  my_shift: string | null;
  candidates: SwapCandidateItem[];
  unsuitable: number;
}

// -- Two-Level Cross-Ward Support Requests (Cap 6A) ---------------------------

export type SupportApprovalLevel = "department" | "nursing_dept";
export type SupportRequestStatus = "pending" | "approved" | "rejected" | "withdrawn";

export interface SupportWardTarget {
  ward_id: string;
  ward_code: string;
  ward_name: string;
  department_id: string | null;
  department_code: string | null;
  department_name: string | null;
}

export interface SupportWardRequest {
  id: string;
  staff_id: string;
  staff_code: string | null;
  staff_name: string | null;
  home_ward_id: string;
  home_ward_code: string | null;
  home_ward_name: string | null;
  home_department_id: string;
  home_department_name: string | null;
  support_ward_id: string;
  support_ward_code: string | null;
  support_ward_name: string | null;
  support_department_id: string;
  support_department_name: string | null;
  approval_level: SupportApprovalLevel;
  status: SupportRequestStatus;
  note: string | null;
  requested_by: string;
  requested_by_name: string | null;
  requested_at: string;
  decided_by: string | null;
  decided_by_name: string | null;
  decided_at: string | null;
  decision_note: string | null;
  grant_id: string | null;
  version: number;
}

export interface SupportWardRequestCreatePayload {
  staff_id: string;
  home_ward_id: string;
  support_ward_id: string;
  note?: string | null;
}

// -- Admin User Credentials (Cap 5) -------------------------------------------

export interface AdminUserItem {
  id: string;
  username: string | null;
  display_name: string;
  role: UserRole;
  staff_id: string | null;
  employee_no: string | null;
  ward_ids: string[];
  has_password: boolean;
  locked_until: string | null;
  active: boolean;
}

export interface AdminCredentialsSetPayload {
  username?: string | null;
  password?: string | null;
}

// -- Strict Monotonic Governance (Cap 6B) -------------------------------------

export type StrictMonotonicOp = "ge" | "le" | "no_disable";

export interface StrictBoundEntry {
  op: StrictMonotonicOp;
  limit: boolean | number;
  source_level: string;
}

export interface StrictGovernanceExtras {
  enforce_strict_monotonic?: boolean | null;
  strict_monotonic_enforced?: boolean;
  strict_bounds?: Record<string, StrictBoundEntry>;
}

export type S43RuleGovernanceResponse = RuleGovernanceResponse & StrictGovernanceExtras;
export type S43ScopeRuleGovernanceResponse = ScopeRuleGovernanceResponse & StrictGovernanceExtras;
