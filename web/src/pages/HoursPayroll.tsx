// S37 T5 (AC-08): Hours, three comp-leave modes & night allowance freeze/delta workbench (#/hours-payroll).

import { Alert, Card, Descriptions, Empty, Input, Space, Spin, Table, Tabs, Tag, Typography } from "antd";
import dayjs from "dayjs";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type {
  CompLeaveEntryType,
  CompLeaveMode,
  MyHoursCompSummaryEntry,
  MyHoursCompSummaryLedger,
  MyHoursCompSummaryResponse,
  Period,
  Staff,
  WorkHourCaliber,
  WorkHourSourceKind,
} from "../api/types";
import { CompLeaveTab } from "../components/CompLeaveTab";
import { NightAllowanceTab } from "../components/NightAllowanceTab";
import { WorkHoursLedgerTab } from "../components/WorkHoursLedgerTab";
import { useSession } from "../context";
import {
  COMP_LEAVE_ENTRY_TYPE_TEXT,
  COMP_LEAVE_MODE_TEXT,
  hours,
  WORK_HOUR_CALIBER_TEXT,
  WORK_HOUR_SOURCE_KIND_TEXT,
} from "../labels";

export function HoursPayroll() {
  const session = useSession();
  const role = session.me.role;
  const isNurse = role === "nurse";
  const isNursingDept = role === "nursing_dept";
  const wardId = session.ward.id;

  const [monthInput, setMonthInput] = useState<string>(() => dayjs().format("YYYY-MM"));
  const [month, setMonth] = useState<string>(() => dayjs().format("YYYY-MM"));
  const [tenantId, setTenantId] = useState<string>("");
  const [activeTab, setActiveTab] = useState<string>("entries");
  const [staffList, setStaffList] = useState<Staff[]>([]);
  const [periods, setPeriods] = useState<Period[]>([]);
  const [nurseSummary, setNurseSummary] = useState<MyHoursCompSummaryResponse | null>(null);
  const [nurseLoading, setNurseLoading] = useState(false);

  const handleMonthChange = (raw: string) => {
    setMonthInput(raw);
    const trimmed = raw.trim();
    if (/^\d{4}-(0[1-9]|1[0-2])$/.test(trimmed)) {
      setMonth(trimmed);
    }
  };

  const canWriteWard = useMemo(() => {
    if (isNurse) return false;
    return session.canWrite;
  }, [isNurse, session.canWrite]);

  const canEditRules = useMemo(() => {
    if (isNurse || role === "scheduler_specialist") return false;
    return session.canWrite;
  }, [isNurse, role, session.canWrite]);

  const canWriteClaim = useMemo(() => {
    if (isNurse || role === "scheduler_specialist") return false;
    return session.canWrite;
  }, [isNurse, role, session.canWrite]);

  const loadWardContext = useCallback(async () => {
    if (isNurse) return;
    try {
      const [st, ps, tenantRule] = await Promise.all([
        api.get<Staff[]>(`/wards/${wardId}/staff`),
        api.get<Period[]>(`/wards/${wardId}/periods`),
        api.get<{ scope_id: string }>("/hours-payroll/rules?scope_level=tenant"),
      ]);
      setStaffList(st.filter((s) => !s.archived));
      setPeriods(ps);
      if (tenantRule?.scope_id) setTenantId(tenantRule.scope_id);
    } catch {
      setStaffList([]);
      setPeriods([]);
    }
  }, [isNurse, wardId]);

  const loadNurseSummary = useCallback(async () => {
    if (!isNurse) return;
    setNurseLoading(true);
    try {
      const res = await api.get<MyHoursCompSummaryResponse>(
        `/hours-payroll/my-summary?month=${encodeURIComponent(month)}`,
      );
      setNurseSummary(res);
    } catch {
      setNurseSummary(null);
    } finally {
      setNurseLoading(false);
    }
  }, [isNurse, month]);

  useEffect(() => {
    void loadWardContext();
    void loadNurseSummary();
  }, [loadWardContext, loadNurseSummary]);

  if (isNurse) {
    return (
      <div className="page" data-testid="hours-payroll-nurse-view">
        <Alert
          type="info"
          showIcon
          className="mb"
          title="个人工时与调休余额（脱敏视图）"
          description="仅展示您本人的排班与实到工时及调休余额流水，不包含他人数据、绩效口径或薪酬信息。"
        />
        <Card size="small" className="mb">
          <Space size={8} align="center">
            <Typography.Text strong>查询月份：</Typography.Text>
            <Input
              size="small"
              style={{ width: 130 }}
              value={monthInput}
              onChange={(e) => handleMonthChange(e.target.value)}
              placeholder="YYYY-MM"
              aria-label="查询月份"
              data-testid="nurse-summary-month-input"
            />
          </Space>
        </Card>

        {nurseLoading ? (
          <Spin />
        ) : !nurseSummary ? (
          <Empty description="暂无个人工时与调休记录（请先完成实名绑定）" />
        ) : (
          <>
            <Card size="small" title={`${nurseSummary.month} 我的工时与调休概览`} className="mb">
              <Descriptions size="small" column={{ xs: 1, sm: 2, md: 4 }} bordered>
                <Descriptions.Item label="计划工时">
                  {nurseSummary.by_caliber.plan ?? 0} 分钟 ({hours(nurseSummary.by_caliber.plan ?? 0)}h)
                </Descriptions.Item>
                <Descriptions.Item label="调整工时">
                  {nurseSummary.by_caliber.adjusted ?? 0} 分钟
                </Descriptions.Item>
                <Descriptions.Item label="实绩工时">
                  {nurseSummary.by_caliber.actual ?? 0} 分钟
                </Descriptions.Item>
                <Descriptions.Item label="当前调休余额">
                  <strong>
                    {nurseSummary.comp_balance_minutes} 分钟（{nurseSummary.comp_balance_days.toFixed(2)} 天）
                  </strong>
                </Descriptions.Item>
              </Descriptions>
            </Card>

            <Card size="small" title="本月个人工时明细" className="mb">
              <Table<MyHoursCompSummaryEntry>
                size="small"
                rowKey="id"
                pagination={{ pageSize: 20, hideOnSinglePage: true }}
                dataSource={nurseSummary.entries}
                locale={{ emptyText: <Empty description="本月暂无工时明细" /> }}
                columns={[
                  { title: "日期", dataIndex: "work_date" },
                  {
                    title: "口径",
                    dataIndex: "caliber",
                    render: (v: WorkHourCaliber) => WORK_HOUR_CALIBER_TEXT[v] ?? v,
                  },
                  {
                    title: "来源",
                    dataIndex: "source_kind",
                    render: (v: WorkHourSourceKind) => WORK_HOUR_SOURCE_KIND_TEXT[v] ?? v,
                  },
                  { title: "班种", dataIndex: "shift_code", render: (v: string | null) => v ?? "—" },
                  { title: "工时(分)", dataIndex: "workload_minutes" },
                  { title: "备注", dataIndex: "note" },
                ]}
              />
            </Card>

            <Card size="small" title="个人调休余额流水">
              <Table<MyHoursCompSummaryLedger>
                size="small"
                rowKey="id"
                pagination={{ pageSize: 20, hideOnSinglePage: true }}
                dataSource={nurseSummary.comp_ledger}
                locale={{ emptyText: <Empty description="暂无调休流水" /> }}
                columns={[
                  { title: "月份", dataIndex: "settlement_month" },
                  {
                    title: "类型",
                    dataIndex: "entry_type",
                    render: (v: CompLeaveEntryType) => (
                      <Tag color={v === "accrual" ? "green" : v === "redeem" ? "orange" : "default"}>
                        {COMP_LEAVE_ENTRY_TYPE_TEXT[v] ?? v}
                      </Tag>
                    ),
                  },
                  {
                    title: "模式",
                    dataIndex: "comp_mode",
                    render: (v: CompLeaveMode) => COMP_LEAVE_MODE_TEXT[v] ?? v,
                  },
                  {
                    title: "变动",
                    render: (_, r) => `${r.delta_minutes > 0 ? "+" : ""}${r.delta_minutes} 分 (${r.delta_days} 天)`,
                  },
                  { title: "到期日", dataIndex: "expires_at", render: (v: string | null) => v ?? "不限" },
                  { title: "备注", dataIndex: "note" },
                ]}
              />
            </Card>
          </>
        )}
      </div>
    );
  }

  return (
    <div className="page" data-testid="hours-payroll-page">
      <Card size="small" className="mb">
        <Space wrap size={12} align="center">
          <Typography.Text strong>核算自然月：</Typography.Text>
          <Input
            size="small"
            style={{ width: 130 }}
            value={monthInput}
            onChange={(e) => handleMonthChange(e.target.value)}
            placeholder="YYYY-MM"
            aria-label="核算自然月"
            data-testid="hours-payroll-month-input"
          />
          <Typography.Text type="secondary">
            当前病区：{session.ward.name}（三口径工时与双口径核对独立展示，月结冻结后原月不可篡改）
          </Typography.Text>
        </Space>
      </Card>

      <Card size="small">
        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={[
            {
              key: "entries",
              label: "三口径工时与双口径核对",
              children: (
                <WorkHoursLedgerTab
                  wardId={wardId}
                  month={month}
                  canWrite={canWriteWard}
                  staffList={staffList}
                  periods={periods}
                />
              ),
            },
            {
              key: "comp",
              label: "调休规则与余额",
              children: (
                <CompLeaveTab
                  wardId={wardId}
                  month={month}
                  canWrite={canWriteWard}
                  canEditRules={canEditRules}
                  staffList={staffList}
                />
              ),
            },
            {
              key: "night",
              label: "夜班费申报与冻结差额",
              children: (
                <NightAllowanceTab
                  wardId={wardId}
                  month={month}
                  canWriteClaim={canWriteClaim}
                  isNursingDept={isNursingDept}
                  tenantId={tenantId}
                  campusId={session.ward.campus_id ?? null}
                  departmentId={session.ward.department_id ?? null}
                  staffList={staffList}
                />
              ),
            },
          ]}
        />
      </Card>
    </div>
  );
}
