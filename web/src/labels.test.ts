import { describe, expect, it } from "vitest";

import {
  APPROVAL_INVALIDATED_REASON_TEXT,
  ATTENDANCE_PUNCH_TYPE_TEXT,
  ATTENDANCE_ROUTING_MODE_TEXT,
  BCC_EVENT_TYPE_TEXT,
  CELL_SOURCE_TEXT,
  CHANGE_REQUEST_STATUS_TEXT,
  CHANGE_REQUEST_TYPE_TEXT,
  COMP_LEAVE_ENTRY_TYPE_TEXT,
  COMP_LEAVE_MODE_TEXT,
  COMP_ROUNDING_MODE_TEXT,
  CROSS_MIDNIGHT_ATTR_TEXT,
  DELTA_ORIGINAL_RECORD_KIND_TEXT,
  EXCEL_SUPPLEMENT_KIND_TEXT,
  formatYuan,
  HOURS_RULE_SCOPE_LEVEL_TEXT,
  HR_SYNC_ACTION_TEXT,
  INTEGRATION_BATCH_STATUS_TEXT,
  INTEGRATION_CONTRACT_MODE_TEXT,
  INTEGRATION_DIRECTION_TEXT,
  INTEGRATION_INTERFACE_KIND_TEXT,
  LEAVE_COVERAGE_RULE_KIND_TEXT,
  NIGHT_CLAIM_STATUS_TEXT,
  NIGHT_CLAIM_WORKFLOW_MODE_TEXT,
  ONCALL_CONFLICT_KIND_TEXT,
  ONCALL_EVENT_STATUS_TEXT,
  ONCALL_SCHEDULE_STATUS_TEXT,
  ONCALL_SCOPE_LEVEL_TEXT,
  ONCALL_TIER_TEXT,
  OPEN_SHIFT_SLOT_TEXT,
  OPEN_SHIFT_STATUS_TEXT,
  ORG_REPORT_CALIBER_TEXT,
  ORG_REPORT_GROUP_BY_TEXT,
  OVERTIME_COMP_MODE_TEXT,
  PERFORMANCE_BATCH_STATUS_TEXT,
  PERFORMANCE_PUSH_MODE_TEXT,
  PREFLIGHT_RISK_TEXT,
  PRIORITY_TEXT,
  SETTLEMENT_DELTA_KIND_TEXT,
  SETTLEMENT_DELTA_STATUS_TEXT,
  stageText,
  VERSION_SOURCE_TEXT,
  WORK_HOUR_CALIBER_TEXT,
  WORK_HOUR_SOURCE_KIND_TEXT,
} from "./labels";

describe("stageText", () => {
  it("shows a proven bound", () => {
    expect(stageText({ tier: "high", objective: 0, bound: 0, optimal: true, seconds: 1 })).toBe(
      "尽量满足（高）：偏离 0，理论下限 0（已证明最优）",
    );
  });

  it("never prints null when the solver found no bound in time", () => {
    const text = stageText({ tier: "high", objective: 60, bound: null, optimal: false, seconds: 142 });
    expect(text).not.toContain("null");
    expect(text).toBe("尽量满足（高）：偏离 60，理论下限未求出");
  });

  it("renders dept_balance tier in Chinese", () => {
    expect(stageText({ tier: "dept_balance", objective: 0, bound: 0, optimal: true, seconds: 0.4 })).toBe(
      "大科负荷均衡：偏离 0，理论下限 0（已证明最优）",
    );
  });
});

describe("S32 Chinese labels", () => {
  it("maps dept_balance and joint_solve to Chinese without leaking raw enums", () => {
    expect(PRIORITY_TEXT.dept_balance).toBe("大科负荷均衡");
    expect(VERSION_SOURCE_TEXT.joint_solve).toBe("大科联合生成");
    expect(CELL_SOURCE_TEXT.joint_float_out).toBe("跨区支援");
    expect(PREFLIGHT_RISK_TEXT.green).toContain("绿灯");
    expect(PREFLIGHT_RISK_TEXT.yellow).toContain("黄灯");
    expect(PREFLIGHT_RISK_TEXT.red).toContain("红灯");
  });
});

describe("S33 Chinese labels", () => {
  it("maps approval invalidated reasons to Chinese without leaking raw enum", () => {
    expect(APPROVAL_INVALIDATED_REASON_TEXT.week1_dependency_changed).toBe(
      "第 1 周已发布版本已变更，需重新校验第 2 周",
    );
  });
});

describe("S35 Chinese labels", () => {
  it("maps all S35 enums to Chinese without raw English leakage", () => {
    for (const dict of [
      CHANGE_REQUEST_TYPE_TEXT,
      CHANGE_REQUEST_STATUS_TEXT,
      OVERTIME_COMP_MODE_TEXT,
      OPEN_SHIFT_STATUS_TEXT,
      OPEN_SHIFT_SLOT_TEXT,
      LEAVE_COVERAGE_RULE_KIND_TEXT,
      BCC_EVENT_TYPE_TEXT,
    ]) {
      for (const [k, v] of Object.entries(dict)) {
        expect(v).not.toBe(k);
        expect(/[\u4e00-\u9fa5]/.test(v)).toBe(true);
      }
    }
  });
});

describe("S36 Chinese labels", () => {
  it("maps all S36 tiered on-call enums to Chinese without raw English leakage", () => {
    expect(ONCALL_TIER_TEXT.standby).toBe("病区备班");
    expect(ONCALL_TIER_TEXT.oncall_tier2).toBe("大科二值");
    expect(ONCALL_TIER_TEXT.oncall_tier3).toBe("院区三值");
    expect(ONCALL_EVENT_STATUS_TEXT.called).toBe("已呼叫");
    expect(ONCALL_EVENT_STATUS_TEXT.arrived).toBe("已到岗");
    expect(ONCALL_EVENT_STATUS_TEXT.handed_over).toBe("已交接");
    expect(ONCALL_EVENT_STATUS_TEXT.cancelled).toBe("已取消");
    expect(BCC_EVENT_TYPE_TEXT.oncall_published).toBe("听班排班发布");
    expect(BCC_EVENT_TYPE_TEXT.oncall_called).toBe("听班呼叫通知");
    expect(BCC_EVENT_TYPE_TEXT.oncall_arrived).toBe("听班到岗确认");
    expect(BCC_EVENT_TYPE_TEXT.oncall_handed_over).toBe("听班交接完成");

    for (const dict of [
      ONCALL_TIER_TEXT,
      ONCALL_SCOPE_LEVEL_TEXT,
      ONCALL_SCHEDULE_STATUS_TEXT,
      ONCALL_EVENT_STATUS_TEXT,
      ONCALL_CONFLICT_KIND_TEXT,
    ]) {
      for (const [k, v] of Object.entries(dict)) {
        expect(v).not.toBe(k);
        expect(/[\u4e00-\u9fa5]/.test(v)).toBe(true);
      }
    }
  });
});

describe("S37 Chinese labels", () => {
  it("maps all S37 hours/comp-leave/night-allowance enums to Chinese and formats yuan", () => {
    expect(WORK_HOUR_CALIBER_TEXT.plan).toBe("计划口径");
    expect(WORK_HOUR_CALIBER_TEXT.adjusted).toBe("调整口径");
    expect(WORK_HOUR_CALIBER_TEXT.actual).toBe("实绩口径");
    expect(COMP_LEAVE_MODE_TEXT.tiered_custom).toBe("阶梯式自定义");
    expect(COMP_LEAVE_MODE_TEXT.standard_hours).toBe("按标准工时折算");
    expect(COMP_LEAVE_MODE_TEXT.monthly_fixed).toBe("按月固定天数");
    expect(NIGHT_CLAIM_STATUS_TEXT.settled).toBe("已月结冻结");
    expect(BCC_EVENT_TYPE_TEXT.night_claim_settled).toBe("夜班费月结冻结");
    expect(formatYuan(12500)).toBe("¥125.00");
    expect(formatYuan(-8050)).toBe("-¥80.50");
    expect(formatYuan(null)).toBe("—");

    for (const dict of [
      WORK_HOUR_CALIBER_TEXT,
      WORK_HOUR_SOURCE_KIND_TEXT,
      COMP_LEAVE_MODE_TEXT,
      COMP_ROUNDING_MODE_TEXT,
      COMP_LEAVE_ENTRY_TYPE_TEXT,
      NIGHT_CLAIM_STATUS_TEXT,
      NIGHT_CLAIM_WORKFLOW_MODE_TEXT,
      CROSS_MIDNIGHT_ATTR_TEXT,
      HOURS_RULE_SCOPE_LEVEL_TEXT,
      DELTA_ORIGINAL_RECORD_KIND_TEXT,
      SETTLEMENT_DELTA_KIND_TEXT,
      SETTLEMENT_DELTA_STATUS_TEXT,
    ]) {
      for (const [k, v] of Object.entries(dict)) {
        expect(v).not.toBe(k);
        expect(/[\u4e00-\u9fa5]/.test(v)).toBe(true);
      }
    }
  });
});

describe("S38 Chinese labels", () => {
  it("maps all S38 org-report and hospital-interface enums to Chinese without raw English leakage", () => {
    expect(ORG_REPORT_GROUP_BY_TEXT.campus).toBe("院区");
    expect(ORG_REPORT_GROUP_BY_TEXT.staff_level).toContain("职级");
    expect(ORG_REPORT_CALIBER_TEXT.published_plan).toBe("已发布排班计划");
    expect(ORG_REPORT_CALIBER_TEXT.approved_adjusted).toBe("审批调整后班次");
    expect(ORG_REPORT_CALIBER_TEXT.actual_attendance).toBe("实际考勤口径");
    expect(INTEGRATION_CONTRACT_MODE_TEXT.synthetic_contract).toContain("合成契约模式");
    expect(ATTENDANCE_ROUTING_MODE_TEXT.settled_month_delta).toContain("冻结月");
    expect(DELTA_ORIGINAL_RECORD_KIND_TEXT.attendance_punch).toContain("考勤");

    for (const dict of [
      ORG_REPORT_GROUP_BY_TEXT,
      ORG_REPORT_CALIBER_TEXT,
      INTEGRATION_INTERFACE_KIND_TEXT,
      INTEGRATION_DIRECTION_TEXT,
      INTEGRATION_CONTRACT_MODE_TEXT,
      INTEGRATION_BATCH_STATUS_TEXT,
      HR_SYNC_ACTION_TEXT,
      ATTENDANCE_PUNCH_TYPE_TEXT,
      ATTENDANCE_ROUTING_MODE_TEXT,
      PERFORMANCE_PUSH_MODE_TEXT,
      PERFORMANCE_BATCH_STATUS_TEXT,
      EXCEL_SUPPLEMENT_KIND_TEXT,
    ]) {
      for (const [k, v] of Object.entries(dict)) {
        expect(v).not.toBe(k);
        expect(/[\u4e00-\u9fa5]/.test(v)).toBe(true);
      }
    }
  });
});
