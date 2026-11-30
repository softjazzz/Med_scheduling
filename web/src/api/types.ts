// Response types of nsched-api (S08-Q8: hand-written in one place until the API
// publishes response models; then generate from OpenAPI).

export type Cells = Record<string, string[]>;

export interface Site {
  code: string;
  name: string;
}

export interface WardSummary {
  id: string;
  code: string;
  name: string;
  timezone: string;
  config_version: number;
  rule_set_version: number;
  department_id?: string | null;
  department_code?: string | null;
  department_name?: string | null;
  campus_id?: string | null;
  sites: Site[];
}

export type UserRole =
  | "nursing_dept"
  | "dept_head_nurse"
  | "head_nurse"
  | "scheduler_specialist"
  | "nurse";

export interface UserScopes {
  read_ward_ids: string[];
  write_ward_ids: string[];
  read_department_ids: string[];
  write_department_ids: string[];
  read_campus_ids: string[];
  write_campus_ids: string[];
  cross_ward_copy_ward_ids: string[];
}

export interface Me {
  user: { id: string; display_name: string };
  role: UserRole;
  staff_id?: string | null;
  wards: WardSummary[];
  scopes?: UserScopes;
}

export interface Staff {
  id: string;
  code: string;
  employee_no: string;
  name: string;
  labels: string[];
  pools: string[];
  sites: string[];
  employment_start: string | null;
  employment_end: string | null;
  target_minutes: number | null;
  version: number;
  archived: boolean;
}

export interface ShiftSegment {
  start: string;
  end: string;
  day_offset: number;
}

export interface WinterSummerSchedule {
  enabled: boolean;
  summer_start_mmdd: string | null;
  summer_end_mmdd: string | null;
}

export interface ShiftType {
  id: string;
  code: string;
  display_name: string;
  color: string;
  state: "work" | "rest" | "leave";
  segments: ShiftSegment[];
  summer_segments?: ShiftSegment[] | null;
  winter_summer_schedule?: WinterSummerSchedule | null;
  paid_minutes: number;
  tags: string[];
  site: string | null;
  counts_as_rest_day: boolean | null;
  counts_as_work_day: boolean | null;
  is_night?: boolean;
  night_allowance_eligible?: boolean;
  overtime_eligible?: boolean;
  perf_eligible?: boolean;
  perf_group?: string | null;
  note?: string | null;
  template_id?: string | null;
  template_version?: number | null;
  locked_fields?: string[];
  sort_order: number;
  version: number;
  archived: boolean;
}

export interface HospitalShiftTemplate {
  id: string;
  code: string;
  display_name: string;
  color: string;
  state: "work" | "rest" | "leave";
  segments: ShiftSegment[];
  summer_segments: ShiftSegment[] | null;
  winter_summer_schedule: WinterSummerSchedule | null;
  paid_minutes: number;
  tags: string[];
  counts_as_rest_day: boolean | null;
  counts_as_work_day: boolean | null;
  is_night: boolean;
  night_allowance_eligible: boolean;
  overtime_eligible: boolean;
  perf_eligible: boolean;
  perf_group: string | null;
  note: string | null;
  sort_order: number;
  version: number;
  archived: boolean;
}

export type GovernanceKey =
  | "pregnancy_prohibition_enabled"
  | "independent_duty_check_enabled"
  | "department_load_balance_enabled"
  | "emergency_tier2_tier3_enabled"
  | "night_interval_hours"
  | "monthly_night_max"
  | "daily_work_minutes_max"
  | "consecutive_night_max"
  | "mentor_capacity";

export type GovernanceSourceLevel = "default" | "tenant" | "campus" | "department" | "ward";

export interface SoftObjectiveItem {
  rank: number;
  key: string;
  label: string;
}

export interface GovernanceEffectiveEntry {
  value: boolean | number;
  source_level: GovernanceSourceLevel;
  source_scope_id: string | null;
  locked_for_ward: boolean;
}

export interface RuleGovernanceResponse {
  ward_id?: string;
  /** Full object entries for management roles; redacted scalar values for nurse role. */
  effective: Record<string, GovernanceEffectiveEntry | boolean | number>;
  ward_overridable_keys?: string[];
  ward_record_version?: number;
  can_edit_ward_governance?: boolean;
  soft_objective_order: SoftObjectiveItem[];
}

export interface RuleEntry {
  rule: {
    id: string;
    template: string;
    priority?: "hard" | "dept_balance" | "high" | "normal" | "low";
    weight?: number;
    business_label: string;
    params: Record<string, unknown>;
  };
  meta: RuleMeta;
  description?: string;
  confirmed_by_name?: string | null;
}

export type RuleOrigin = "manual" | "interview" | "history_pattern" | "change_followup" | "nurse_request" | "template";

/** Rule memory (S05 AC-01). confirmed_* are written by the server. */
export interface RuleMeta {
  source_level: "national" | "hospital" | "ward" | "personal";
  reason: string | null;
  origin?: RuleOrigin;
  quote?: string | null;
  valid_from?: string | null;
  valid_until?: string | null;
  review_on?: string | null;
  reason_sensitive?: boolean;
  confirmed_by?: string | null;
  confirmed_at?: string | null;
}

export interface RuleAttention {
  rule_id: string;
  kind: "expired" | "expiring" | "review_due";
  date: string;
  business_label: string;
  description: string;
}

export interface FieldDef {
  name: string;
  kind: "staff" | "shifts" | "dates" | "int" | "hours" | "enum" | "shift_steps" | "date_ranges" | "text" | "bool";
  label: string;
  required: boolean;
  help: string | null;
  min: number | null;
  max: number | null;
  options: { value: string; label: string }[];
}

export interface RuleType {
  id: string;
  template: string;
  name: string;
  group: "安全覆盖" | "休息与工时" | "公平与意愿" | "变更稳定";
  description: string;
  fields: FieldDef[];
  defaults: Record<string, unknown>;
  default_priority: "hard" | "dept_balance" | "high" | "normal" | "low";
  soft_only: boolean;
}

export interface RuleIssue {
  path: string;
  code: string;
  message: string;
  rule_id: string | null;
}

export interface RuleCheck {
  valid: boolean;
  errors: RuleIssue[];
  warnings: RuleIssue[];
  descriptions: string[];
}

export interface RuleSetVersionSummary {
  version: number;
  note: string | null;
  created_at: string;
  created_by: string;
  rule_count: number;
}

export interface RuleSet {
  version: number;
  rules: RuleEntry[];
  note: string | null;
  created_at: string | null;
  created_by: string | null;
}

export interface WardTemplate {
  id: string;
  name: string;
  description: string;
}

export type WorkflowStatus = "draft" | "pending_approval" | "approved" | "published";

export type ApprovalStatus =
  | "pending_approval"
  | "approved"
  | "rejected"
  | "withdrawn"
  | "invalidated";

export interface ApprovalRecord {
  id: string;
  ward_id: string;
  ward_name: string | null;
  period_id: string;
  period_start_date: string | null;
  period_end_date: string | null;
  roster_version: number;
  rule_set_version: number;
  config_version: number;
  requests_version: number;
  status: ApprovalStatus;
  submitted_by: string;
  submitted_by_name: string | null;
  submitted_at: string;
  submit_note: string | null;
  decided_by: string | null;
  decided_by_name: string | null;
  decided_at: string | null;
  decision_note: string | null;
  invalidated_reason: string | null;
  invalidated_at: string | null;
  version: number;
}

export interface Period {
  id: string;
  start_date: string;
  end_date: string;
  days: number;
  holidays: string[];
  roster_version: number;
  requests_version: number;
  version: number;
  published_version: number | null;
  origin?: string;
  approval_required?: boolean;
  workflow_status?: WorkflowStatus;
  active_approval?: ApprovalRecord | null;
  week1_dependency_stale?: boolean;
  depends_on_period_id?: string | null;
  depends_on_week1_version?: number | null;
  current_week1_version?: number | null;
  preference_deadline_at?: string | null;
  effective_preference_deadline_at?: string | null;
  preference_locked?: boolean;
}

export interface PeriodRequest {
  id: string;
  staff_id: string;
  staff_code: string;
  kind: "leave" | "wish";
  start_date: string;
  end_date: string;
  wish_mode: "prefer" | "avoid" | null;
  wish_target: "shifts" | "work" | "rest" | null;
  shift_codes: string[];
  version: number;
  withdrawn: boolean;
}

export interface Stage {
  tier: string;
  objective: number;
  /** null when the tier found no improving solution in time (no bound reported). */
  bound: number | null;
  optimal: boolean;
  seconds: number;
}

export interface DiagnosisGap {
  rule_id: string;
  label: string;
  date: string;
  shift_names: string[];
  required: number;
  available: number;
  shortfall: number;
  excluded: { staff: string; reason: string }[];
}

export interface Diagnosis {
  publishable: false;
  complete: boolean;
  gaps: DiagnosisGap[];
  fixed_conflicts: { staff: string; date: string; shift_code: string; reason: string }[];
  conflicts: { rule_ids: string[]; labels: string[] }[];
  suggestions: { kind: string; text: string; publishable: false }[];
}

export interface SolveResult {
  status: "optimal" | "feasible" | "time_limit" | "infeasible" | "unknown" | "error";
  publishable: boolean;
  message: string;
  stages: Stage[];
  diagnosis: Diagnosis | null;
  roster_version: number | null;
  adopted: boolean;
}

export interface Job {
  id: string;
  period_id: string;
  kind: "generate" | "repair";
  repair: RepairContext | null;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  attempts: number;
  cancel_requested: boolean;
  time_limit_s: number;
  elapsed_s: number | null;
  error: string | null;
  result: SolveResult | null;
  diff?: RepairDiff | null;
}

export interface RepairContext {
  staff: string;
  start_date: string;
  end_date: string;
  base_version: number;
}

export interface RepairDiff extends Diff {
  from: number;
  to: number;
}

export interface VersionSummary {
  version: number;
  source: "solve" | "manual" | "repair" | "swap" | "import" | "joint_solve";
  published: boolean;
  parent_version: number | null;
  hard_violations: number;
  publishable: boolean;
  stale: boolean;
  is_head: boolean;
  note: string | null;
  created_at: string;
  week1_dependency_stale?: boolean;
  depends_on_period_id?: string | null;
  depends_on_week1_version?: number | null;
  current_week1_version?: number | null;
  preference_deadline_at?: string | null;
  effective_preference_deadline_at?: string | null;
  preference_locked?: boolean;
}

export interface RevalidateDependencyResponse {
  version: number;
  hard_violations: number;
  publishable: boolean;
  week1_dependency_stale: boolean;
  depends_on_period_id: string | null;
  depends_on_version: number | null;
  depends_on_published_version: number | null;
}

export type AssignmentSlot = "primary" | "standby" | "oncall_tier2" | "oncall_tier3";
export type OncallSlot = "standby" | "oncall_tier2" | "oncall_tier3";

export interface ServiceScope {
  level: "ward" | "department" | "campus";
  id: string;
}

export interface OncallEntry {
  slot: OncallSlot;
  shift_code: string;
  assignment_id?: string;
  service_scope?: ServiceScope;
}

export interface AssignmentSegment {
  start: string;
  end: string;
  day_offset?: number;
}

export interface AssignmentInputPayload {
  assignment_id?: string;
  staff: string;
  staff_id?: string | null;
  date: string;
  slot: AssignmentSlot;
  shift_code: string;
  shift_version?: number | null;
  service_scope?: ServiceScope;
  segments?: AssignmentSegment[];
  paid_minutes?: number | null;
  is_night?: boolean | null;
  night_status?: "true" | "false" | "unknown" | null;
  source?: string | null;
  is_external_support?: boolean;
  home_ward_id?: string | null;
}

export interface CellCandidateOption {
  shift_code: string;
  display_name: string;
  slot: AssignmentSlot;
  compliant: boolean;
  hard_violations: number;
  reasons: string[];
}

export interface CellCandidatesResponse {
  staff: string;
  date: string;
  elapsed_ms: number;
  options: CellCandidateOption[];
}

export interface Assignment {
  assignment_id: string;
  staff: string;
  staff_id?: string | null;
  date: string;
  slot: AssignmentSlot;
  shift_code: string;
  shift_version: number | null;
  service_scope: ServiceScope;
  segments: AssignmentSegment[];
  paid_minutes: number;
  is_night?: boolean | null;
  night_status?: "true" | "false" | "unknown" | null;
  source: string;
  is_external_support?: boolean;
  home_ward_id?: string | null;
}

export interface Lock {
  staff: string;
  date: string;
  slot?: AssignmentSlot;
  assignment_id?: string;
}

export interface RosterVersion extends VersionSummary {
  dates: string[];
  cells: Cells;
  assignments?: Assignment[];
  has_multi_assignments?: boolean;
  cell_sources: Record<string, Record<string, string>>;
  locks: Lock[];
}

export interface Violation {
  rule_id: string;
  staff: string | null;
  dates: string[];
  shift_codes: string[];
  message: string;
  label: string;
}

export interface Validation {
  hard_violations: number;
  violations: Violation[];
  cell_marks: Record<string, Record<string, string[]>>;
  day_marks: Record<string, string[]>;
  soft_measures: Record<string, number>;
  /** Head count of every work shift per day (S24 AC-01). */
  day_counts: Record<string, Record<string, number>>;
  /** Same figures as the quality report's per-person stats (S24 AC-02). */
  staff_totals: Record<string, { nights: number; paid_minutes: number }>;
}

export interface Diff {
  changed_cells: number;
  changed_people: number;
  changes: { staff: string; date: string; before: string | null; after: string | null }[];
}

export interface CoverCandidate {
  staff: string;
  current: string | null;
  remaining_minutes: number | null;
  nights: number;
}

export interface CoverCandidatesResponse {
  version: number;
  date: string;
  shift_code: string;
  absent: string;
  candidates: CoverCandidate[];
  unsuitable: number;
  unsuitable_examples: { staff: string; reasons: string[] }[];
}

export interface StaffStats {
  paid_minutes: number;
  target_minutes: number | null;
  deviation_minutes: number | null;
  work_days: number;
  rest_days: number;
  shift_counts: Record<string, number>;
  nights: number;
  weekends: number;
  holidays: number;
  full_period: boolean;
}

export interface Spread {
  min: number;
  max: number;
  spread: number;
  mean: number;
  at_min: string[];
  at_max: string[];
}

export interface Quality {
  hard_violations: number;
  coverage: { rate: number; met: number; total: number };
  staff: Record<string, StaffStats>;
  distribution: {
    group: string[];
    nights: Spread | null;
    weekends: Spread | null;
    holidays: Spread | null;
    paid_minutes: Spread | null;
  };
  wishes: { rate: number | null; items: { rule_id: string; cells: number; satisfied: number }[] };
  rules: {
    rule_id: string;
    label: string;
    template: string;
    priority: string;
    measure: number;
    satisfied: boolean;
  }[];
  stages: Stage[];
}

export interface Explanation {
  staff: string;
  date: string;
  shift_code: string | null;
  source: "auto" | "manual" | "locked";
  reasons: { kind: "rule" | "preference" | "fairness" | "none"; rule_id: string | null; text: string }[];
}

export interface ImportPreview {
  rows: number;
  create: number;
  update: number;
  unchanged: number;
  errors: { row: number; column: string; message: string }[];
  changes: { row: number; employee_no: string; action: string; fields: string[] }[];
  config_version: number;
}

// -- AI assistant (S05) --------------------------------------------------------

export interface AiSession {
  id: string;
  title: string | null;
  created_at: string;
  last_user_message_at: string | null;
}

export interface AiMessagePreview {
  id: string;
  model_text: string;
  expires_at: string;
}

export interface Proposal {
  id: string;
  ai_session_id: string;
  kind: "rule.create" | "rule.update" | "rule.disable";
  kind_text: string;
  target_rule_id: string;
  origin: string;
  quote: string;
  draft: RuleEntry | null;
  preview: { readback: string; description: string; before: string | null; warnings: RuleIssue[] };
  resolved_entry?: RuleEntry | null;
  resolved_preview?: Proposal["preview"] | null;
  base_version: number;
  status: "pending" | "accepted" | "accepted_modified" | "rejected" | "stale" | "expired";
  status_text: string;
  decision_reason: string | null;
  decided_by: string | null;
  decided_at: string | null;
  result_version: number | null;
  created_at: string;
  expires_at: string;
}

export interface AiConversation {
  busy: boolean;
  messages: { role: "user" | "assistant" | "event"; text: string }[];
  proposals: Proposal[];
}

// -- S32: Department joint solve & preflight -----------------------------------

export type PreflightRiskLevel = "green" | "yellow" | "red";

export interface PreflightSoftObjective {
  rank: number;
  tier: string;
  label: string;
  enabled: boolean;
}

export interface PreflightWardSummary {
  ward_id: string;
  ward_code: string;
  ward_name: string;
  period_id: string;
  week1_period_id?: string;
  week2_period_id?: string;
  days: number;
  total_staff: number;
  eligible_staff: number;
  intern_count: number;
  leave_person_days: number;
  pregnancy_restricted_staff: number;
  support_in_staff: number;
  support_out_staff: number;
  supply_person_shifts: number;
  demand_person_shifts: number;
  night_supply_person_shifts: number;
  night_demand_person_shifts: number;
  deficit_person_shifts: number;
  risk_level: PreflightRiskLevel;
}

export interface PreflightRiskItem {
  level: PreflightRiskLevel;
  code: string;
  ward_id: string;
  ward_name: string;
  message: string;
}

export interface SolvePreflightResponse {
  scope: "single" | "joint" | "joint_fortnight";
  risk_level: PreflightRiskLevel;
  elapsed_ms: number;
  soft_objective_order: PreflightSoftObjective[];
  wards: PreflightWardSummary[];
  risks: PreflightRiskItem[];
}

export type RotationGroupMode = "together" | "stagger" | "none";

export interface RotationMatrixConfig {
  pattern: string[];
  group_mode: RotationGroupMode;
}

export type JointSplitMode = "single_period" | "fortnight_split";

export interface JointSolveWardResult {
  ward_id: string;
  period_id: string;
  week_index?: 1 | 2;
  period_start_date?: string;
  period_end_date?: string;
  base_roster_version: number;
  result_roster_version: number | null;
  adopted: boolean;
  stale_rejected: boolean;
}

export interface JointSolveJob {
  id: string;
  department_id: string;
  start_date: string;
  end_date: string;
  split_mode?: JointSplitMode;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  attempts: number;
  cancel_requested: boolean;
  time_limit_s: number | null;
  elapsed_s: number | null;
  error: string | null;
  result_status: SolveResult["status"] | null;
  publishable: boolean | null;
  result_message: string | null;
  stages: Stage[];
  measures: Record<string, number>;
  diagnosis: Diagnosis | null;
  stats: Record<string, unknown>;
  summary: { ward_summaries?: Record<string, Record<string, unknown>> };
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  wards: JointSolveWardResult[];
}

export interface SupportWardGrant {
  id: string;
  department_id: string;
  staff_id: string;
  staff_code: string | null;
  staff_name: string | null;
  home_ward_id: string;
  support_ward_id: string;
  created_at: string;
  revoked_at: string | null;
}

// -- S34 (4A): Batch edit, cross-week copy, monthly view & department dashboard --

export type ConflictStrategy = "override" | "skip_filled" | "empty_only";

export interface BatchEditResponse {
  dry_run: boolean;
  no_op: boolean;
  version: number | null;
  applied_count: number;
  skipped_locked_count: number;
  skipped_filled_count: number;
  unchanged_count: number;
  skipped_locked: { staff: string; date: string }[];
  hard_violations?: number;
  publishable?: boolean;
}

export interface CopyFromWeekResponse {
  dry_run: boolean;
  no_op: boolean;
  version: number | null;
  previous_version: number;
  source_period_id: string;
  source_ward_id: string;
  source_version: number;
  cross_month: boolean;
  source_months: string[];
  target_months: string[];
  affected_count: number;
  applied_count: number;
  skipped_locked_count: number;
  skipped_filled_count: number;
  skipped_unmatched_staff_count: number;
  skipped_unknown_shift_count: number;
  skipped_forbidden_scope_count: number;
  unchanged_count: number;
  skipped_locked: { staff: string; date: string }[];
  hard_violations?: number;
  publishable?: boolean;
}

export interface MonthlyPeriodSummary {
  id: string;
  start_date: string;
  end_date: string;
  origin?: string;
  version: number;
  published_version?: number | null;
  published: boolean;
  is_draft?: boolean;
  hard_violations?: number;
  note?: string | null;
  workflow_status?: WorkflowStatus;
  active_approval?: { id: string; status: string; roster_version: number } | null;
  week1_dependency_stale?: boolean;
}

export interface MonthlyStaffSummaryEntry {
  work_days: number;
  rest_days: number;
  nights: number;
  weekends: number;
  holidays: number;
  paid_minutes?: number;
  scheduled_minutes?: number;
  shift_counts: Record<string, number>;
}

export interface MonthlyRosterResponse {
  ward_id: string;
  ward_name: string;
  month: string;
  dates: string[];
  holidays: string[];
  has_draft_weeks: boolean;
  periods: MonthlyPeriodSummary[];
  day_sources: Record<string, { period_id: string; version: number; published: boolean; is_draft: boolean }>;
  staff: { code: string; name: string; labels: string[]; pools: string[] }[];
  cells: Cells;
  display_cells?: Cells;
  assignments: Assignment[];
  staff_summary: Record<string, MonthlyStaffSummaryEntry>;
  day_counts: Record<string, Record<string, number>>;
}

export type ProgressStatus = "draft" | "pending_approval" | "published";
export type CompletionRule = "published_only" | "approved_or_published";

export interface ProgressSummary {
  total_wards: number;
  draft_count: number;
  pending_approval_count: number;
  published_count: number;
  approved_pending_publish_count: number;
  completed_count: number;
  completion_rate: number;
}

export interface DepartmentProgressPeriod {
  id: string;
  start_date: string;
  end_date: string;
  roster_version: number;
  published_version: number | null;
  workflow_status: WorkflowStatus;
  status: ProgressStatus;
  hard_violations: number;
  week1_dependency_stale: boolean;
}

export interface DepartmentProgressWard {
  ward_id: string;
  ward_code: string;
  ward_name: string;
  department_id: string | null;
  department_name: string | null;
  campus_id: string | null;
  campus_name: string | null;
  status: ProgressStatus;
  workflow_status: WorkflowStatus;
  approved_pending_publish: boolean;
  period_id: string | null;
  roster_version: number;
  published_version: number | null;
  hard_violations: number;
  week1_dependency_stale: boolean;
  periods: DepartmentProgressPeriod[];
}

export interface DepartmentProgressDept {
  department_id: string;
  department_code: string;
  department_name: string;
  campus_id: string | null;
  summary: ProgressSummary;
  wards: DepartmentProgressWard[];
}

export interface DepartmentProgressCampus {
  campus_id: string;
  campus_code: string;
  campus_name: string;
  summary: ProgressSummary;
  departments: DepartmentProgressDept[];
}

export interface DepartmentProgressResponse {
  granularity: "week" | "month";
  range_start: string;
  range_end: string;
  month: string | null;
  completion_rule: CompletionRule;
  summary: ProgressSummary;
  campuses: DepartmentProgressCampus[];
  departments: DepartmentProgressDept[];
  unassigned_wards: DepartmentProgressWard[];
}

export interface TodayOverviewWard {
  ward_id: string;
  ward_code: string;
  ward_name: string;
  department_id: string | null;
  department_name: string | null;
  campus_id: string | null;
  campus_name: string | null;
  period_id: string | null;
  has_roster: boolean;
  published: boolean;
  is_draft: boolean;
  workflow_status: WorkflowStatus;
  on_duty_count: number;
  night_count: number;
  oncall_count: number;
  rest_count: number;
  leave_count: number;
  shortage_count: number;
  pending_approvals_count: number;
  action_needed_count: number;
}

export interface TodayOverviewResponse {
  date: string;
  summary: {
    total_wards: number;
    on_duty_count: number;
    night_count: number;
    oncall_count: number;
    rest_count: number;
    leave_count: number;
    shortage_count: number;
    pending_approvals_count: number;
    action_needed_count: number;
  };
  wards: TodayOverviewWard[];
}

// -- S35 (4B): Leave coverage, 5-type change requests, open shifts, BCC notifications, Mobile H5 --

export type LeaveCoverageRuleKind = "embargo" | "min_on_duty";

export interface LeaveCoverageRule {
  id: string;
  ward_id: string;
  rule_kind: LeaveCoverageRuleKind;
  name: string;
  start_date: string;
  end_date: string;
  min_total_on_duty: number | null;
  min_senior_n3: number | null;
  min_mentor_count: number | null;
  active: boolean;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface LeaveConflictStaff {
  staff_id: string;
  staff_code: string;
  staff_name: string;
}

export interface LeaveConflictEmbargoHit {
  id: string;
  name: string;
  start_date: string;
  end_date: string;
}

export interface LeaveConflictMinRule {
  id: string;
  name: string;
  min_total_on_duty: number | null;
  min_senior_n3: number | null;
  min_mentor_count: number | null;
}

export interface LeaveConflictDay {
  date: string;
  total_active_staff: number;
  existing_leave_count: number;
  existing_leaves: LeaveConflictStaff[];
  scheduled_work_count: number;
  embargo_hits: LeaveConflictEmbargoHit[];
  min_on_duty_rules: LeaveConflictMinRule[];
  projected_remaining_on_duty: number;
  projected_remaining_n3: number;
  projected_remaining_mentors: number;
  would_breach_baseline: boolean;
}

export interface LeaveConflictsResponse {
  period_id: string;
  start_date: string;
  end_date: string;
  candidate: LeaveConflictStaff | null;
  days: LeaveConflictDay[];
}

export type ChangeRequestType =
  | "roster_change"
  | "overtime_comp"
  | "shift_swap"
  | "oncall_swap"
  | "standalone_oncall";

export type ChangeRequestStatus = "pending" | "approved" | "rejected" | "withdrawn";

export type OvertimeCompMode = "overtime" | "undertime" | "comp_off";

export type OpenShiftSlot = "primary" | "standby" | "oncall_tier2" | "oncall_tier3";

export interface ScheduleChangeRequest {
  id: string;
  ward_id: string;
  period_id: string;
  request_type: ChangeRequestType;
  requester_staff_id: string;
  requester_staff_code: string;
  requester_staff_name: string;
  target_staff_id: string | null;
  target_staff_code: string | null;
  target_staff_name: string | null;
  target_date: string;
  end_date: string | null;
  base_roster_version: number;
  payload: Record<string, unknown>;
  note: string | null;
  status: ChangeRequestStatus;
  submitted_by: string;
  submitted_at: string;
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string | null;
  applied_roster_version: number | null;
  version: number;
}

export type OpenShiftStatus = "open" | "claimed" | "approved" | "closed";

export interface OpenShift {
  id: string;
  ward_id: string;
  period_id: string;
  work_date: string;
  shift_code: string;
  slot: OpenShiftSlot;
  source_staff_id: string | null;
  source_staff_code: string | null;
  source_staff_name: string | null;
  base_roster_version: number;
  note: string | null;
  status: OpenShiftStatus;
  created_by: string;
  created_at: string;
  claimed_by_staff_id: string | null;
  claimed_by_staff_code: string | null;
  claimed_by_staff_name: string | null;
  claimed_at: string | null;
  approved_by: string | null;
  approved_at: string | null;
  applied_roster_version: number | null;
  closed_by: string | null;
  closed_at: string | null;
  close_reason: string | null;
  version: number;
  transition_history: OpenShiftStatus[];
}

export type BccNotificationEventType =
  | "roster_published"
  | "change_request_approved"
  | "change_request_rejected"
  | "open_shift_approved"
  | "open_shift_closed"
  | "manual_bcc"
  | "oncall_published"
  | "oncall_called"
  | "oncall_arrived"
  | "oncall_handed_over"
  | "night_claim_approved"
  | "night_claim_rejected"
  | "night_claim_settled";

export interface BccNotification {
  id: string;
  ward_id: string;
  recipient_staff_id: string | null;
  event_type: BccNotificationEventType;
  ref_type: string;
  ref_id: string;
  title: string;
  body: string;
  payload: Record<string, unknown>;
  read_at: string | null;
  created_at: string;
}

export interface BccNotificationsResponse {
  unread_count: number;
  items: BccNotification[];
}

export interface MobileRosterEntry {
  staff_code: string;
  staff_name: string;
  date: string;
  shift_code: string;
  shift_name: string;
  slot: OpenShiftSlot;
  scheduled_minutes: number;
}

export interface MobileRosterResponse {
  published: boolean;
  version?: number;
  published_version?: number | null;
  can_publish_on_mobile?: boolean;
  period: {
    id: string;
    start_date: string;
    end_date: string;
    effective_preference_deadline_at: string;
    preference_locked: boolean;
  };
  my_shifts?: MobileRosterEntry[];
  ward_roster: MobileRosterEntry[];
}

// -- S36 (4C): Tiered on-call definitions, rotation, schedules & event ledger --

export type OncallTier = "standby" | "oncall_tier2" | "oncall_tier3";
export type OncallScopeLevel = "ward" | "department" | "campus";
export type OncallScheduleStatus = "draft" | "published" | "superseded";
export type OncallEventStatus = "called" | "arrived" | "handed_over" | "cancelled";
export type OncallEventSourceKind = "ward_roster_assignment" | "tiered_oncall_schedule";

export interface OncallRotationMember {
  id: string;
  staff_id: string;
  staff_ward_id: string;
  staff_code: string;
  staff_name: string;
  ward_name: string;
  group_name: string;
  sort_order: number;
  qualified: boolean;
  active: boolean;
}

export interface OncallDefinition {
  id: string;
  tier: OncallTier;
  scope_level: OncallScopeLevel;
  scope_id: string;
  scope_name: string;
  name: string;
  description: string;
  group_name: string;
  shift_code: string;
  default_segments: ShiftSegment[];
  rotation_enabled: boolean;
  active: boolean;
  version: number;
  created_at: string;
  updated_at: string;
  rotation_members: OncallRotationMember[];
}

export interface OncallScheduleEntry {
  id: string;
  source_kind: OncallEventSourceKind;
  source_schedule_entry_id?: string;
  source_ward_id?: string;
  source_period_id?: string;
  source_roster_version?: number;
  source_assignment_id?: string;
  definition_id?: string;
  definition_name?: string;
  tier: OncallTier;
  scope_level: OncallScopeLevel;
  scope_id: string;
  scope_name: string;
  duty_date: string;
  staff_id: string;
  staff_ward_id: string;
  staff_code: string;
  staff_name: string;
  shift_code: string;
  segments: ShiftSegment[];
  shift_start_at: string;
  shift_end_at: string;
  status: OncallScheduleStatus;
  published_version: number | null;
  published_at?: string | null;
  note?: string | null;
  version?: number;
}

export interface OncallGenerateSchedulesResponse {
  generated_count: number;
  entries: OncallScheduleEntry[];
}

export interface OncallPublishSchedulesResponse {
  published_count: number;
  published_version: number;
  notification_summary?: Record<string, unknown>;
  entries: OncallScheduleEntry[];
}

export interface OncallEvent {
  id: string;
  tier: OncallTier;
  scope_level: OncallScopeLevel;
  scope_id: string;
  scope_name: string;
  staff_id: string;
  staff_ward_id: string;
  staff_code: string;
  staff_name: string;
  duty_date: string;
  source_kind: OncallEventSourceKind;
  shift_code: string;
  shift_start_at: string;
  shift_end_at: string;
  status: OncallEventStatus;
  call_reason: string;
  called_at: string;
  arrived_at: string | null;
  arrival_note: string | null;
  handed_over_at: string | null;
  handover_note: string | null;
  actual_on_duty_minutes: number | null;
  cancelled_at: string | null;
  cancel_reason: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  source_ward_id?: string | null;
  source_period_id?: string | null;
  source_roster_version?: number | null;
  source_assignment_id?: string | null;
  source_schedule_entry_id?: string | null;
  called_by?: string;
  arrived_by?: string | null;
  handed_over_by?: string | null;
  cancelled_by?: string | null;
}

// -- S37 (4D): Work hours, three comp-leave modes, night allowance claims, freeze & deltas --

export type HoursRuleScopeLevel = "tenant" | "campus" | "department" | "ward";
export type NightStandardScopeLevel = "tenant" | "campus" | "department";
export type CompLeaveMode = "tiered_custom" | "standard_hours" | "monthly_fixed";
export type CompRoundingMode = "floor" | "half_up" | "ceil";
export type CrossMidnightAttribution = "shift_start_date" | "shift_end_date";
export type NightClaimWorkflowMode = "ward_submit_nursing_approve" | "dept_review_nursing_approve";
export type WorkHourCaliber = "plan" | "adjusted" | "actual";
export type WorkHourSourceKind =
  | "published_plan"
  | "approved_adjustment"
  | "actual_attendance"
  | "oncall_actual"
  | "manual_supplement";
export type CompLeaveEntryType = "accrual" | "redeem" | "expire" | "reversal" | "manual_adjust";
export type NightClaimStatus = "draft" | "submitted" | "approved" | "rejected" | "settled";
export type DeltaOriginalRecordKind =
  | "work_hour_entry"
  | "night_allowance_item"
  | "oncall_event"
  | "change_request"
  | "attendance_punch";
export type SettlementDeltaKind =
  | "hours_and_allowance"
  | "night_allowance"
  | "work_hours"
  | "comp_leave";
export type SettlementDeltaStatus = "pending" | "included_in_claim" | "settled";

export interface CompTierItem {
  min_minutes: number;
  max_minutes: number | null;
  grant_minutes: number;
}

export interface HoursRuleValues {
  auto_generate_shift_hours: boolean;
  winter_summer_enabled: boolean;
  overtime_to_comp_enabled: boolean;
  roster_modify_lock_after_publish: boolean;
  roster_modify_requires_approval: boolean;
  night_claim_workflow_mode: NightClaimWorkflowMode;
  standard_day_minutes: number;
  comp_mode: CompLeaveMode;
  comp_mode_params: Record<string, unknown>;
  comp_rounding_unit_minutes: number;
  comp_rounding_mode: CompRoundingMode;
  comp_expiry_days: number | null;
  cross_midnight_attribution: CrossMidnightAttribution;
}

export interface HoursCompRuleConfig extends HoursRuleValues {
  id: string;
  scope_level: HoursRuleScopeLevel;
  scope_id: string;
  ward_overridable_keys: string[];
  version: number;
  updated_at: string;
}

export interface HoursRulesWardResponse {
  ward_id: string;
  effective: HoursRuleValues;
  ward_overridable_keys: string[];
  ward_config: HoursCompRuleConfig | null;
  layers: HoursCompRuleConfig[];
}

export interface WorkHourEntry {
  id: string;
  ward_id: string;
  staff_id: string;
  staff_code: string | null;
  staff_name: string | null;
  work_date: string;
  settlement_month: string;
  caliber: WorkHourCaliber;
  source_kind: WorkHourSourceKind;
  source_entity_id: string;
  source_version: number;
  idempotency_key: string;
  shift_code: string | null;
  shift_template_id: string | null;
  shift_template_version: number | null;
  workload_minutes: number;
  performance_minutes: number;
  is_night: boolean;
  night_allowance_eligible: boolean;
  overtime_eligible: boolean;
  perf_eligible: boolean;
  is_cross_midnight: boolean;
  is_superseded: boolean;
  note: string;
  created_at: string;
  deduplicated?: boolean;
}

export interface WorkHourCaliberBucket {
  workload_minutes: number;
  performance_minutes: number;
}

export interface WorkHourReconcileDiffs {
  adjusted_minus_plan_workload: number;
  adjusted_minus_plan_performance: number;
  actual_minus_adjusted_workload: number;
  actual_minus_adjusted_performance: number;
  workload_minus_performance_plan: number;
  workload_minus_performance_adjusted: number;
  workload_minus_performance_actual: number;
}

export interface WorkHourReconcileStaff {
  staff_id: string;
  staff_code: string;
  staff_name: string;
  plan: WorkHourCaliberBucket;
  adjusted: WorkHourCaliberBucket;
  actual: WorkHourCaliberBucket;
  night_count: number;
  entry_count: number;
  diffs: WorkHourReconcileDiffs;
}

export interface WorkHourReconcileResponse {
  ward_id: string;
  month: string;
  settled: boolean;
  totals: {
    plan: WorkHourCaliberBucket;
    adjusted: WorkHourCaliberBucket;
    actual: WorkHourCaliberBucket;
    night_count: number;
    diffs: WorkHourReconcileDiffs;
  };
  staff: WorkHourReconcileStaff[];
}

export interface CompPreviewResponse {
  granted_minutes: number;
  granted_days: number;
  calc_trace: Record<string, unknown>;
}

export interface CompLeaveLedgerEntry {
  id: string;
  ward_id: string;
  staff_id: string;
  staff_code: string | null;
  staff_name: string | null;
  settlement_month: string;
  entry_type: CompLeaveEntryType;
  comp_mode: CompLeaveMode;
  delta_minutes: number;
  delta_days: number;
  standard_day_minutes_snapshot: number;
  source_work_hour_entry_id: string | null;
  source_change_request_id: string | null;
  expires_at: string | null;
  calc_trace: Record<string, unknown>;
  note: string;
  created_at: string;
}

export interface CompLeaveStaffBalance {
  staff_id: string;
  staff_code: string;
  staff_name: string;
  balance_minutes: number;
  balance_days: number;
  accrued_minutes: number;
  redeemed_minutes: number;
  expired_minutes: number;
  entries: CompLeaveLedgerEntry[];
}

export interface CompLeaveBalancesResponse {
  ward_id: string;
  standard_day_minutes: number;
  comp_mode: CompLeaveMode;
  balances: CompLeaveStaffBalance[];
}

export interface CompAccrueResponse {
  accrued: boolean;
  deduplicated?: boolean;
  granted_minutes: number;
  granted_days: number;
  calc_trace: Record<string, unknown>;
  entry: CompLeaveLedgerEntry | null;
  balance_minutes: number;
  balance_days?: number;
}

export interface CompRedeemResponse {
  deduplicated: boolean;
  entry: CompLeaveLedgerEntry;
  balance_minutes: number;
  balance_days: number;
}

export interface CompExpireResponse {
  ward_id: string;
  as_of_date: string;
  expired_count: number;
  total_expired_minutes: number;
  entries: CompLeaveLedgerEntry[];
}

export interface NightAllowanceStandard {
  id: string;
  scope_level: NightStandardScopeLevel;
  scope_id: string;
  shift_code: string;
  staff_level: string;
  unit_amount_cents: number;
  summer_multiplier: number;
  holiday_multiplier: number;
  effective_from: string;
  effective_to: string | null;
  active: boolean;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface NightAllowanceClaimItem {
  id: string;
  claim_id: string;
  settlement_month: string;
  staff_id: string;
  staff_code: string | null;
  staff_name: string | null;
  duty_date: string;
  shift_code: string;
  work_hour_entry_id: string;
  standard_id: string;
  standard_version: number;
  unit_amount_cents: number;
  applied_multiplier: number;
  amount_cents: number;
  is_cross_midnight: boolean;
  created_at: string;
}

export interface SettlementDeltaRecord {
  id: string;
  ward_id: string;
  ward_name: string | null;
  staff_id: string;
  staff_code: string | null;
  staff_name: string | null;
  original_month: string;
  target_month: string;
  target_claim_id: string | null;
  original_record_id: string;
  original_record_kind: DeltaOriginalRecordKind;
  correction_key: string;
  delta_kind: SettlementDeltaKind;
  delta_workload_minutes: number;
  delta_performance_minutes: number;
  delta_night_count: number;
  delta_amount_cents: number;
  reason: string;
  status: SettlementDeltaStatus;
  created_at: string;
}

export interface NightAllowanceClaim {
  id: string;
  ward_id: string;
  ward_name: string | null;
  settlement_month: string;
  status: NightClaimStatus;
  total_night_count: number;
  total_base_amount_cents: number;
  total_delta_amount_cents: number;
  total_payable_amount_cents: number;
  standard_snapshot: Record<string, unknown>;
  submitted_by: string | null;
  submitted_at: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_note: string | null;
  settled_by: string | null;
  settled_at: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  items?: NightAllowanceClaimItem[];
  deltas?: SettlementDeltaRecord[];
}

export interface DeltaCorrectionResponse {
  delta: SettlementDeltaRecord;
  deduplicated: boolean;
}

export interface MyHoursCompSummaryEntry {
  id: string;
  work_date: string;
  settlement_month: string;
  caliber: WorkHourCaliber;
  source_kind: WorkHourSourceKind;
  shift_code: string | null;
  workload_minutes: number;
  is_cross_midnight: boolean;
  note: string;
}

export interface MyHoursCompSummaryLedger {
  id: string;
  settlement_month: string;
  entry_type: CompLeaveEntryType;
  comp_mode: CompLeaveMode;
  delta_minutes: number;
  delta_days: number;
  source_work_hour_entry_id: string | null;
  expires_at: string | null;
  note: string;
  created_at: string;
}

export interface MyHoursCompSummaryResponse {
  staff_id: string;
  month: string;
  by_caliber: Record<WorkHourCaliber, number>;
  total_workload_minutes: number;
  entries: MyHoursCompSummaryEntry[];
  comp_balance_minutes: number;
  comp_balance_days: number;
  comp_ledger: MyHoursCompSummaryLedger[];
}

// -- S38 (4E): Five-dimensional org reports & HR/attendance/performance hospital interfaces --

export type OrgReportGroupBy = "campus" | "department" | "ward" | "staff_level" | "staff";
export type OrgReportCaliber = "published_plan" | "approved_adjusted" | "actual_attendance";

export interface OrgReportCaliberMap {
  duty: OrgReportCaliber;
  night_shifts: OrgReportCaliber;
  leave: OrgReportCaliber;
  hours: OrgReportCaliber;
  night_allowance: OrgReportCaliber;
}

export interface OrgReportSourceCounts {
  work_hour_entries: number;
  oncall_records: number;
  attendance_punches: number;
  leave_records: number;
  claim_items: number;
  delta_records: number;
}

export interface OrgReportBucket {
  group_key: string;
  group_code: string;
  group_label: string;
  duty_count: number;
  oncall_scheduled_count: number;
  oncall_actual_count: number;
  oncall_actual_minutes: number;
  night_shifts: number;
  leave_days: number;
  workload_minutes: number;
  performance_minutes: number;
  base_amount_cents: number;
  delta_amount_cents: number;
  total_payable_amount_cents: number;
}

export interface OrgReportRow extends OrgReportBucket {
  trace: {
    calibers: OrgReportCaliberMap;
    source_record_counts: OrgReportSourceCounts;
  };
}

export interface OrgReportSummaryResponse {
  group_by: OrgReportGroupBy;
  month: string;
  caliber: OrgReportCaliber;
  calibers: OrgReportCaliberMap;
  rows: OrgReportRow[];
  totals: OrgReportBucket;
}

export interface NurseMyReportResponse {
  month: string;
  caliber: OrgReportCaliber;
  duty_count: number;
  oncall_actual_count: number;
  oncall_actual_minutes: number;
  night_shifts: number;
  leave_days: number;
  workload_minutes: number;
  trace: {
    caliber: OrgReportCaliber;
    source_record_counts: {
      work_hour_entries: number;
      oncall_records: number;
      leave_records: number;
    };
  };
}

export type IntegrationInterfaceKind =
  | "hr_master_sync"
  | "attendance_punch_sync"
  | "performance_push"
  | "excel_temp_supplement";
export type IntegrationDirection = "inbound" | "outbound" | "manual_excel";
export type IntegrationContractMode = "synthetic_contract" | "hospital_live";
export type IntegrationBatchStatus =
  | "dry_run"
  | "completed"
  | "partial_rejected"
  | "rejected"
  | "replayed";
export type HrSyncAction = "create" | "update" | "transfer" | "unchanged" | "rejected";
export type AttendancePunchType = "work" | "leave" | "overtime";
export type AttendanceRoutingMode =
  | "work_hour_entry"
  | "settled_month_delta"
  | "leave_only"
  | "rejected";
export type PerformancePushMode = "incremental_delta" | "full_snapshot";
export type PerformanceBatchStatus = "pushed" | "replayed" | "empty_no_delta";
export type ExcelSupplementKind = "staff_change" | "attendance_supplement";

export interface IntegrationDeliveryBatch {
  batch_id: string | null;
  interface_kind: IntegrationInterfaceKind;
  direction: IntegrationDirection;
  contract_mode: IntegrationContractMode;
  delivery_id: string;
  payload_sha256?: string;
  scope_level?: string;
  scope_id?: string;
  status: IntegrationBatchStatus;
  total_records: number;
  accepted_records: number;
  deduplicated_records: number;
  delta_routed_records: number;
  rejected_records: number;
  replayed_from_batch_id?: string | null;
  summary?: Record<string, unknown>;
  created_at?: string;
  deduplicated?: boolean;
  records?: Record<string, unknown>[];
  errors?: { row: number; path?: string; code?: string; message: string }[];
}

export interface PerformancePushBatch {
  id: string;
  delivery_batch_id: string;
  batch_key: string;
  contract_mode: IntegrationContractMode;
  scope_level: string;
  scope_id: string;
  settlement_month: string;
  caliber: OrgReportCaliber;
  push_mode: PerformancePushMode;
  status: PerformanceBatchStatus;
  item_count: number;
  skipped_already_pushed_count: number;
  total_workload_minutes: number;
  total_performance_minutes: number;
  total_allowance_cents: number;
  total_delta_cents: number;
  payload_sha256: string;
  payload?: Record<string, unknown>;
  replay_count: number;
  last_replayed_at: string | null;
  created_at: string;
  deduplicated?: boolean;
}

export interface ExcelSupplementPreviewRow {
  row: number;
  external_emp_no?: string;
  action?: HrSyncAction;
  external_punch_id?: string;
  attributed_work_date?: string | null;
  settlement_month?: string | null;
  worked_minutes?: number;
  will_route_to_delta: boolean;
  deduplicated?: boolean;
  reject_reason: string | null;
}

export interface ExcelSupplementPreviewResponse {
  kind: ExcelSupplementKind;
  ward_id: string;
  total_rows: number;
  valid_rows: number;
  error_rows: number;
  delta_routed_rows: number;
  can_commit: boolean;
  errors: { row: number; column: string; message: string }[];
  preview_rows: ExcelSupplementPreviewRow[];
}
