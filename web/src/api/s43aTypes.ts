// Wave 3A incremental API types (S43 Caps 1, 2, 3, 5).
// Kept separate from web/src/api/types.ts to avoid parallel-wave file conflicts.

import type {
  ChangeRequestStatus,
  Me,
  ScheduleChangeRequest,
  UserRole,
  WardSummary,
} from "./types";

// -- Cap 1: Nurse self-service leave requests with validated RLS attachment --

export type LeaveRequestType = "annual" | "sick" | "personal" | "maternity" | "other";

export type LeaveRequestStatus = "pending_approval" | "approved" | "rejected" | "withdrawn";

export interface LeaveRequest {
  id: string;
  ward_id: string;
  period_id: string;
  staff_id: string;
  staff_code: string;
  staff_name: string;
  leave_type: LeaveRequestType;
  start_date: string;
  end_date: string;
  note: string | null;
  has_attachment: boolean;
  attachment_filename: string | null;
  attachment_content_type: string | null;
  attachment_size_bytes: number | null;
  status: LeaveRequestStatus;
  submitted_by: string;
  submitted_at: string;
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string | null;
  period_request_id: string | null;
  version: number;
}

// -- Cap 2: Peer-consent shift swap, eligible candidates, and ward auto-approve --

export type S43ChangeRequestStatus = ChangeRequestStatus | "pending_peer" | "peer_declined";

export interface S43ScheduleChangeRequest extends Omit<ScheduleChangeRequest, "status"> {
  status: S43ChangeRequestStatus;
  peer_responded_by?: string | null;
  peer_responded_at?: string | null;
  peer_note?: string | null;
  auto_approved?: boolean;
  auto_approve_fallback_reason?: string | null;
}

export interface SwapCandidate {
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
  candidates: SwapCandidate[];
  unsuitable: number;
}

export interface S43WardSummary extends WardSummary {
  swap_auto_approve_enabled?: boolean;
}

// -- Cap 5: Formal username/password login & self-service password change --

export interface S43Me extends Omit<Me, "user" | "wards"> {
  user: {
    id: string;
    display_name: string;
    username?: string | null;
  };
  wards: S43WardSummary[];
}

export interface AuthLoginResponse {
  token: string;
  expires_at: string;
  user: {
    id: string;
    username: string | null;
    display_name: string;
  };
  role: UserRole;
  staff_id: string | null;
}

export interface ChangePasswordPayload {
  current_password: string;
  new_password: string;
}
