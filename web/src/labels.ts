// Nursing-language labels for server values (PRD section 9: no mathematical terms).

import type {
  ApprovalStatus,
  AttendancePunchType,
  AttendanceRoutingMode,
  BccNotificationEventType,
  ChangeRequestStatus,
  ChangeRequestType,
  CompLeaveEntryType,
  CompLeaveMode,
  CompRoundingMode,
  CrossMidnightAttribution,
  DeltaOriginalRecordKind,
  ExcelSupplementKind,
  GovernanceSourceLevel,
  HoursRuleScopeLevel,
  HrSyncAction,
  IntegrationBatchStatus,
  IntegrationContractMode,
  IntegrationDirection,
  IntegrationInterfaceKind,
  Job,
  LeaveCoverageRuleKind,
  NightClaimStatus,
  NightClaimWorkflowMode,
  OncallEventStatus,
  OncallScheduleStatus,
  OncallScopeLevel,
  OncallSlot,
  OncallTier,
  OpenShiftSlot,
  OpenShiftStatus,
  OrgReportCaliber,
  OrgReportGroupBy,
  OvertimeCompMode,
  PerformanceBatchStatus,
  PerformancePushMode,
  PreflightRiskLevel,
  RuleEntry,
  SettlementDeltaKind,
  SettlementDeltaStatus,
  SolveResult,
  Stage,
  UserRole,
  WorkHourCaliber,
  WorkHourSourceKind,
  WorkflowStatus,
} from "./api/types";

export const WORKFLOW_STATUS_TEXT: Record<WorkflowStatus, string> = {
  draft: "草稿",
  pending_approval: "待审批",
  approved: "已审批",
  published: "已发布",
};

export const APPROVAL_STATUS_TEXT: Record<ApprovalStatus, string> = {
  pending_approval: "待审批",
  approved: "已审批",
  rejected: "已驳回",
  withdrawn: "已撤回",
  invalidated: "已失效",
};

export const APPROVAL_INVALIDATED_REASON_TEXT: Record<string, string> = {
  week1_dependency_changed: "第 1 周已发布版本已变更，需重新校验第 2 周",
  roster_version_changed: "班表版本已变更，原审批已失效",
  joint_solve_adopted: "联合求解已采纳新版本，原审批已失效",
  rules_or_config_changed: "规则、人员或请假配置已变更，原审批已失效",
};

export const ONCALL_SLOT_TEXT: Record<OncallSlot, string> = {
  standby: "备班",
  oncall_tier2: "二值",
  oncall_tier3: "三值",
};

export const ROLE_TEXT: Record<UserRole, string> = {
  nursing_dept: "护理部",
  dept_head_nurse: "科护士长",
  head_nurse: "护士长",
  scheduler_specialist: "排班专员",
  nurse: "护士",
};

export const GOVERNANCE_SOURCE_TEXT: Record<GovernanceSourceLevel, string> = {
  default: "院级默认",
  tenant: "全院",
  campus: "院区",
  department: "大科",
  ward: "本病区",
};

export const RESULT_TEXT: Record<SolveResult["status"], { text: string; type: "success" | "info" | "warning" | "error" }> = {
  optimal: { text: "已生成合规班表，并已证明在各项目标上最优", type: "success" },
  feasible: { text: "已生成合规班表", type: "success" },
  time_limit: {
    text: "已生成合规班表（在时间预算内找到，尚未证明是最优）",
    type: "success",
  },
  infeasible: { text: "排不出：现有人员无法同时满足全部必须遵守的规则", type: "error" },
  unknown: { text: "在时间预算内既没有找到合规班表，也没能证明排不出，请延长时间或放宽规则后重试", type: "warning" },
  error: { text: "生成出错，没有产生班表", type: "error" },
};

export const JOB_TEXT: Record<Job["status"], string> = {
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

export const PRIORITY_TEXT: Record<string, string> = {
  hard: "必须遵守",
  dept_balance: "大科负荷均衡",
  high: "尽量满足（高）",
  normal: "尽量满足（中）",
  low: "尽量满足（低）",
};

/** One solving stage for the quality tab; a tier that found nothing in time has no bound. */
export function stageText(s: Stage): string {
  const bound = s.bound === null ? "理论下限未求出" : `理论下限 ${s.bound}`;
  return `${PRIORITY_TEXT[s.tier] ?? s.tier}：偏离 ${s.objective}，${bound}${s.optimal ? "（已证明最优）" : ""}`;
}

export const SOURCE_LEVEL_TEXT: Record<string, string> = {
  national: "国家",
  hospital: "医院",
  ward: "科室",
  personal: "个人",
};

export const ORIGIN_TEXT: Record<string, string> = {
  manual: "手工录入",
  interview: "访谈",
  history_pattern: "历史规律",
  change_followup: "修改追问",
  nurse_request: "护士申请",
  template: "模板",
};

export const ATTENTION_TEXT: Record<string, string> = {
  expired: "已过期",
  expiring: "即将到期",
  review_due: "需要复核",
};

export const CELL_SOURCE_TEXT: Record<string, string> = {
  auto: "自动生成",
  manual: "手工修改",
  locked: "锁定",
  repair: "缺岗修复",
  swap: "换班",
  joint_float_out: "跨区支援",
};

export const VERSION_SOURCE_TEXT: Record<string, string> = {
  solve: "自动生成",
  manual: "手工修改",
  repair: "缺岗修复",
  swap: "换班",
  import: "历史导入",
  joint_solve: "大科联合生成",
};

export const PREFLIGHT_RISK_TEXT: Record<PreflightRiskLevel, string> = {
  green: "绿灯 · 供需充足",
  yellow: "黄灯 · 余量偏紧或需跨区支援",
  red: "红灯 · 存在覆盖缺口",
};

export const POOL_TEXT: Record<string, string> = {
  rotating: "轮转",
  fixed_admin: "固定行政班",
  fixed_night: "专职夜班",
};

// PRD F2 groups.
export type RuleGroup = "安全覆盖" | "休息与工时" | "公平与意愿" | "变更稳定";

export function ruleGroup(entry: RuleEntry): RuleGroup {
  switch (entry.rule.template) {
    case "T02":
    case "T03":
    case "T08":
      return "安全覆盖";
    case "T10":
    case "T11":
      return "公平与意愿";
    case "T12":
      return "变更稳定";
    default:
      return "休息与工时";
  }
}

export const WEEKDAY = ["日", "一", "二", "三", "四", "五", "六"];

export function dayLabel(iso: string): { day: string; weekday: string; weekend: boolean } {
  const d = new Date(`${iso}T00:00:00`);
  const w = d.getDay();
  return { day: `${d.getMonth() + 1}/${d.getDate()}`, weekday: WEEKDAY[w] ?? "", weekend: w === 0 || w === 6 };
}

export function hours(minutes: number | null | undefined): string {
  if (minutes === null || minutes === undefined) return "—";
  return (minutes / 60).toFixed(minutes % 60 === 0 ? 0 : 1);
}

// -- S35 (4B) labels --

export const CHANGE_REQUEST_TYPE_TEXT: Record<ChangeRequestType, string> = {
  roster_change: "班表修改",
  overtime_comp: "加减班时长",
  shift_swap: "换班",
  oncall_swap: "值班调换",
  standalone_oncall: "独立值班",
};

export const CHANGE_REQUEST_STATUS_TEXT: Record<ChangeRequestStatus, string> = {
  pending: "待审批",
  approved: "已通过",
  rejected: "已驳回",
  withdrawn: "已撤回",
};

export const OVERTIME_COMP_MODE_TEXT: Record<OvertimeCompMode, string> = {
  overtime: "加班",
  undertime: "欠班/减时",
  comp_off: "调休",
};

export const OPEN_SHIFT_STATUS_TEXT: Record<OpenShiftStatus, string> = {
  open: "开放中",
  claimed: "待审批",
  approved: "已审批",
  closed: "已关闭",
};

export const OPEN_SHIFT_SLOT_TEXT: Record<OpenShiftSlot, string> = {
  primary: "主班",
  standby: "备班",
  oncall_tier2: "二值",
  oncall_tier3: "三值",
};

export const LEAVE_COVERAGE_RULE_KIND_TEXT: Record<LeaveCoverageRuleKind, string> = {
  embargo: "禁休期",
  min_on_duty: "最小在岗底线",
};

export const BCC_EVENT_TYPE_TEXT: Record<BccNotificationEventType, string> = {
  roster_published: "班表发布通知",
  change_request_approved: "变更申请已通过",
  change_request_rejected: "变更申请已驳回",
  open_shift_approved: "开放班认领生效",
  open_shift_closed: "开放班已关闭",
  manual_bcc: "病区私发通知",
  oncall_published: "听班排班发布",
  oncall_called: "听班呼叫通知",
  oncall_arrived: "听班到岗确认",
  oncall_handed_over: "听班交接完成",
  night_claim_approved: "夜班费审核通过",
  night_claim_rejected: "夜班费申报退回",
  night_claim_settled: "夜班费月结冻结",
};

// -- S36 (4C) labels --

export const ONCALL_TIER_TEXT: Record<OncallTier, string> = {
  standby: "病区备班",
  oncall_tier2: "大科二值",
  oncall_tier3: "院区三值",
};

export const ONCALL_SCOPE_LEVEL_TEXT: Record<OncallScopeLevel, string> = {
  ward: "病区",
  department: "大科",
  campus: "院区",
};

export const ONCALL_SCHEDULE_STATUS_TEXT: Record<OncallScheduleStatus, string> = {
  draft: "草稿",
  published: "已发布",
  superseded: "已替代",
};

export const ONCALL_EVENT_STATUS_TEXT: Record<OncallEventStatus, string> = {
  called: "已呼叫",
  arrived: "已到岗",
  handed_over: "已交接",
  cancelled: "已取消",
};

export const ONCALL_CONFLICT_KIND_TEXT: Record<string, string> = {
  active_oncall_event: "已有进行中的听班到岗事件",
  published_primary_shift: "处于已发布主班在岗时段",
};

// -- S37 (4D) labels --

export const WORK_HOUR_CALIBER_TEXT: Record<WorkHourCaliber, string> = {
  plan: "计划口径",
  adjusted: "调整口径",
  actual: "实绩口径",
};

export const WORK_HOUR_SOURCE_KIND_TEXT: Record<WorkHourSourceKind, string> = {
  published_plan: "周发布计划",
  approved_adjustment: "加减班审批",
  actual_attendance: "考勤实绩",
  oncall_actual: "听班实到",
  manual_supplement: "受控补录",
};

export const COMP_LEAVE_MODE_TEXT: Record<CompLeaveMode, string> = {
  tiered_custom: "阶梯式自定义",
  standard_hours: "按标准工时折算",
  monthly_fixed: "按月固定天数",
};

export const COMP_ROUNDING_MODE_TEXT: Record<CompRoundingMode, string> = {
  floor: "向下取整",
  half_up: "四舍五入",
  ceil: "向上取整",
};

export const COMP_LEAVE_ENTRY_TYPE_TEXT: Record<CompLeaveEntryType, string> = {
  accrual: "计提入账",
  redeem: "调休核销",
  expire: "超期扣减",
  reversal: "冲销调整",
  manual_adjust: "人工调整",
};

export const NIGHT_CLAIM_STATUS_TEXT: Record<NightClaimStatus, string> = {
  draft: "草稿",
  submitted: "已提交待审",
  approved: "已审核待冻结",
  rejected: "已退回修改",
  settled: "已月结冻结",
};

export const NIGHT_CLAIM_WORKFLOW_MODE_TEXT: Record<NightClaimWorkflowMode, string> = {
  ward_submit_nursing_approve: "病区提交 → 护理部审核冻结",
  dept_review_nursing_approve: "病区提交 → 大科复核 → 护理部冻结",
};

export const CROSS_MIDNIGHT_ATTR_TEXT: Record<CrossMidnightAttribution, string> = {
  shift_start_date: "按班次开始日归属",
  shift_end_date: "按班次结束日归属",
};

export const HOURS_RULE_SCOPE_LEVEL_TEXT: Record<HoursRuleScopeLevel, string> = {
  tenant: "全院",
  campus: "院区",
  department: "大科",
  ward: "病区",
};

export const DELTA_ORIGINAL_RECORD_KIND_TEXT: Record<DeltaOriginalRecordKind, string> = {
  work_hour_entry: "工时台账记录",
  night_allowance_item: "夜班费明细",
  oncall_event: "听班实到事件",
  change_request: "加减班申请",
  attendance_punch: "门禁/补录考勤",
};

export const SETTLEMENT_DELTA_KIND_TEXT: Record<SettlementDeltaKind, string> = {
  hours_and_allowance: "工时与夜班费差额",
  night_allowance: "夜班费差额",
  work_hours: "工时差额",
  comp_leave: "调休差额",
};

export const SETTLEMENT_DELTA_STATUS_TEXT: Record<SettlementDeltaStatus, string> = {
  pending: "待入账下月",
  included_in_claim: "已挂接下月申报",
  settled: "已随下月结算",
};

export function formatYuan(cents: number | null | undefined): string {
  if (cents === null || cents === undefined) return "—";
  const sign = cents < 0 ? "-" : "";
  const abs = Math.abs(cents);
  return `${sign}¥${(abs / 100).toFixed(2)}`;
}

// -- S38 (4E) labels --

export const ORG_REPORT_GROUP_BY_TEXT: Record<OrgReportGroupBy, string> = {
  campus: "院区",
  department: "大科",
  ward: "病区",
  staff_level: "职级（N0–N4）",
  staff: "个人",
};

export const ORG_REPORT_CALIBER_TEXT: Record<OrgReportCaliber, string> = {
  published_plan: "已发布排班计划",
  approved_adjusted: "审批调整后班次",
  actual_attendance: "实际考勤口径",
};

export const INTEGRATION_INTERFACE_KIND_TEXT: Record<IntegrationInterfaceKind, string> = {
  hr_master_sync: "HR 主数据同步",
  attendance_punch_sync: "门禁实际考勤接入",
  performance_push: "绩效系统推送",
  excel_temp_supplement: "Excel 临时异动补录",
};

export const INTEGRATION_DIRECTION_TEXT: Record<IntegrationDirection, string> = {
  inbound: "院内接入",
  outbound: "对外推送",
  manual_excel: "Excel 补录",
};

export const INTEGRATION_CONTRACT_MODE_TEXT: Record<IntegrationContractMode, string> = {
  synthetic_contract: "合成契约模式（院方实网联调见 §17.9）",
  hospital_live: "院方生产联调",
};

export const INTEGRATION_BATCH_STATUS_TEXT: Record<IntegrationBatchStatus, string> = {
  dry_run: "预检演练",
  completed: "已完成",
  partial_rejected: "部分拒绝",
  rejected: "已拒绝",
  replayed: "已重放",
};

export const HR_SYNC_ACTION_TEXT: Record<HrSyncAction, string> = {
  create: "新建档案",
  update: "增量更新",
  transfer: "跨区调动建档",
  unchanged: "无变更",
  rejected: "已拒绝",
};

export const ATTENDANCE_PUNCH_TYPE_TEXT: Record<AttendancePunchType, string> = {
  work: "正常出勤",
  leave: "休假",
  overtime: "加班打卡",
};

export const ATTENDANCE_ROUTING_MODE_TEXT: Record<AttendanceRoutingMode, string> = {
  work_hour_entry: "直接落账工时台账",
  settled_month_delta: "冻结月顺延差额",
  leave_only: "仅记休假",
  rejected: "已拒绝",
};

export const PERFORMANCE_PUSH_MODE_TEXT: Record<PerformancePushMode, string> = {
  incremental_delta: "增量差额推送",
  full_snapshot: "全量快照推送",
};

export const PERFORMANCE_BATCH_STATUS_TEXT: Record<PerformanceBatchStatus, string> = {
  pushed: "已推送",
  replayed: "已重放",
  empty_no_delta: "无新增差额",
};

export const EXCEL_SUPPLEMENT_KIND_TEXT: Record<ExcelSupplementKind, string> = {
  staff_change: "临时人员异动",
  attendance_supplement: "临时考勤补录",
};
