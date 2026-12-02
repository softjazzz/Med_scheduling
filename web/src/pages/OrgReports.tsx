// S38 T5 (AC-08): Organization reports & hospital interfaces workbench (#/org-reports).
// Nurse role ONLY calls GET /api/v1/org-reports/my-report and NEVER renders night allowance,
// performance hours, staff levels, hospital interfaces, or other staff data.

import { Alert, Card, Descriptions, Empty, Input, Select, Space, Spin, Tabs, Typography } from "antd";
import dayjs from "dayjs";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type { NurseMyReportResponse, OrgReportCaliber } from "../api/types";
import { AuditEventsTab } from "../components/AuditEventsTab";
import { ExcelSupplementTab } from "../components/ExcelSupplementTab";
import { HospitalInterfacesTab } from "../components/HospitalInterfacesTab";
import { OrgReportsSummaryTab } from "../components/OrgReportsSummaryTab";
import { useSession } from "../context";
import { hours, ORG_REPORT_CALIBER_TEXT } from "../labels";

export function OrgReports() {
  const session = useSession();
  const role = session.me.role;
  const isNurse = role === "nurse";
  const isNursingDept = role === "nursing_dept";
  const isSpecialist = role === "scheduler_specialist";

  const [monthInput, setMonthInput] = useState<string>(() => dayjs().format("YYYY-MM"));
  const [month, setMonth] = useState<string>(() => dayjs().format("YYYY-MM"));
  const [activeTab, setActiveTab] = useState<string>("summary");

  // Nurse self-service state (ONLY used when role === "nurse")
  const [nurseCaliber, setNurseCaliber] = useState<OrgReportCaliber>("actual_attendance");
  const [nurseReport, setNurseReport] = useState<NurseMyReportResponse | null>(null);
  const [nurseLoading, setNurseLoading] = useState(false);

  const handleMonthChange = (raw: string) => {
    setMonthInput(raw);
    const trimmed = raw.trim();
    if (/^\d{4}-(0[1-9]|1[0-2])$/.test(trimmed)) {
      setMonth(trimmed);
    }
  };

  const loadNurseReport = useCallback(async () => {
    if (!isNurse) return;
    setNurseLoading(true);
    try {
      const res = await api.get<NurseMyReportResponse>(
        `/org-reports/my-report?month=${encodeURIComponent(month)}&caliber=${encodeURIComponent(nurseCaliber)}`,
      );
      setNurseReport(res);
    } catch {
      setNurseReport(null);
    } finally {
      setNurseLoading(false);
    }
  }, [isNurse, month, nurseCaliber]);

  useEffect(() => {
    void loadNurseReport();
  }, [loadNurseReport]);

  const canWriteExcel = useMemo(() => {
    if (isNurse || isSpecialist) return false;
    return session.canWrite;
  }, [isNurse, isSpecialist, session.canWrite]);

  const canViewBatches = role === "nursing_dept" || role === "dept_head_nurse" || role === "head_nurse";

  if (isNurse) {
    return (
      <div className="page" data-testid="org-reports-nurse-view">
        <Alert
          type="info"
          showIcon
          className="mb"
          title="我的多口径报表（脱敏只读视图）"
          description="仅展示您本人的值班、听班实到、夜班、休假与人力负荷工时，不包含他人信息或院内财务数据。"
        />
        <Card size="small" className="mb">
          <Space wrap size={10} align="center">
            <Space size={6}>
              <Typography.Text strong>查询月份：</Typography.Text>
              <Input
                size="small"
                style={{ width: 120 }}
                value={monthInput}
                onChange={(e) => handleMonthChange(e.target.value)}
                placeholder="YYYY-MM"
                aria-label="查询月份"
                data-testid="nurse-report-month-input"
              />
            </Space>
            <Space size={6}>
              <Typography.Text strong>取数口径：</Typography.Text>
              <Select<OrgReportCaliber>
                size="small"
                style={{ width: 165 }}
                value={nurseCaliber}
                onChange={setNurseCaliber}
                aria-label="取数口径"
                data-testid="nurse-report-caliber-select"
                options={[
                  { value: "actual_attendance", label: ORG_REPORT_CALIBER_TEXT.actual_attendance },
                  { value: "approved_adjusted", label: ORG_REPORT_CALIBER_TEXT.approved_adjusted },
                  { value: "published_plan", label: ORG_REPORT_CALIBER_TEXT.published_plan },
                ]}
              />
            </Space>
          </Space>
        </Card>

        {nurseLoading ? (
          <Spin />
        ) : !nurseReport ? (
          <Empty description="暂无个人多口径报表数据（请确认已完成档案绑定）" />
        ) : (
          <Card
            size="small"
            title={`${nurseReport.month} 个人统计（${ORG_REPORT_CALIBER_TEXT[nurseReport.caliber]}）`}
            data-testid="nurse-report-card"
          >
            <Descriptions size="small" column={{ xs: 1, sm: 2, md: 3 }} bordered>
              <Descriptions.Item label="值班次数">{nurseReport.duty_count} 次</Descriptions.Item>
              <Descriptions.Item label="听班实到">
                {nurseReport.oncall_actual_count} 次 / {nurseReport.oncall_actual_minutes} 分钟
              </Descriptions.Item>
              <Descriptions.Item label="夜班人次">{nurseReport.night_shifts} 人次</Descriptions.Item>
              <Descriptions.Item label="休假天数">{nurseReport.leave_days} 天</Descriptions.Item>
              <Descriptions.Item label="人力负荷工时">
                {nurseReport.workload_minutes} 分钟（{hours(nurseReport.workload_minutes)}h）
              </Descriptions.Item>
              <Descriptions.Item label="来源记录追溯">
                工时 {nurseReport.trace.source_record_counts.work_hour_entries} 条 · 听班{" "}
                {nurseReport.trace.source_record_counts.oncall_records} 条 · 休假{" "}
                {nurseReport.trace.source_record_counts.leave_records} 条
              </Descriptions.Item>
            </Descriptions>
          </Card>
        )}
      </div>
    );
  }

  const tabItems = [
    {
      key: "summary",
      label: "五维三口径组织报表",
      children: <OrgReportsSummaryTab month={month} />,
    },
    ...(!isSpecialist
      ? [
          {
            key: "interfaces",
            label: "院内接口契约与投递台账",
            children: (
              <HospitalInterfacesTab
                month={month}
                isNursingDept={isNursingDept}
                canViewBatches={canViewBatches}
                defaultWardCode={session.ward.code}
              />
            ),
          },
          {
            key: "excel",
            label: "Excel 临时异动补录",
            children: (
              <ExcelSupplementTab
                wardId={session.ward.id}
                wardName={session.ward.name}
                canWrite={canWriteExcel}
              />
            ),
          },
        ]
      : []),
    ...(canViewBatches
      ? [
          {
            key: "audit",
            label: "病区审计日志",
            children: (
              <AuditEventsTab
                active={activeTab === "audit"}
                wardId={session.ward.id}
                wardName={session.ward.name}
              />
            ),
          },
        ]
      : []),
  ];

  return (
    <div className="page" data-testid="org-reports-page">
      <Card size="small" className="mb">
        <Space wrap size={12} align="center">
          <Typography.Text strong>统计自然月：</Typography.Text>
          <Input
            size="small"
            style={{ width: 130 }}
            value={monthInput}
            onChange={(e) => handleMonthChange(e.target.value)}
            placeholder="YYYY-MM"
            aria-label="统计自然月"
            data-testid="org-reports-month-input"
          />
          <Typography.Text type="secondary">
            当前病区：{session.ward.name}（五维三口径实时聚合，院内接口运行于合成契约模式）
          </Typography.Text>
        </Space>
      </Card>

      <Card size="small">
        <Tabs activeKey={activeTab} onChange={setActiveTab} items={tabItems} />
      </Card>
    </div>
  );
}
