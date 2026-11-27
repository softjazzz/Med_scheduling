// S38 T5 (AC-08): Tab 1 — Five-dimensional x three-caliber organization reports & .xlsx export.

import { DownloadOutlined, ReloadOutlined } from "@ant-design/icons";
import {
  App,
  Button,
  Card,
  Descriptions,
  Empty,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import { useCallback, useEffect, useState } from "react";

import { api, download } from "../api/client";
import type {
  OrgReportCaliber,
  OrgReportGroupBy,
  OrgReportRow,
  OrgReportSummaryResponse,
} from "../api/types";
import { useSession } from "../context";
import {
  formatYuan,
  hours,
  ORG_REPORT_CALIBER_TEXT,
  ORG_REPORT_GROUP_BY_TEXT,
} from "../labels";
import { errorText } from "../useLoad";

const GROUP_OPTIONS: { value: OrgReportGroupBy; label: string }[] = [
  { value: "campus", label: ORG_REPORT_GROUP_BY_TEXT.campus },
  { value: "department", label: ORG_REPORT_GROUP_BY_TEXT.department },
  { value: "ward", label: ORG_REPORT_GROUP_BY_TEXT.ward },
  { value: "staff_level", label: ORG_REPORT_GROUP_BY_TEXT.staff_level },
  { value: "staff", label: ORG_REPORT_GROUP_BY_TEXT.staff },
];

const CALIBER_OPTIONS: { value: OrgReportCaliber; label: string }[] = [
  { value: "actual_attendance", label: ORG_REPORT_CALIBER_TEXT.actual_attendance },
  { value: "approved_adjusted", label: ORG_REPORT_CALIBER_TEXT.approved_adjusted },
  { value: "published_plan", label: ORG_REPORT_CALIBER_TEXT.published_plan },
];

const OVERRIDE_OPTIONS: { value: OrgReportCaliber | ""; label: string }[] = [
  { value: "", label: "跟随主口径" },
  ...CALIBER_OPTIONS,
];

const LEVEL_OPTIONS: { value: string; label: string }[] = [
  { value: "", label: "全部职级" },
  { value: "N0", label: "N0" },
  { value: "N1", label: "N1" },
  { value: "N2", label: "N2" },
  { value: "N3", label: "N3" },
  { value: "N4", label: "N4" },
  { value: "UNSPECIFIED", label: "未标注职级" },
];

interface Props {
  month: string;
}

export function OrgReportsSummaryTab({ month }: Props) {
  const session = useSession();
  const { message } = App.useApp();
  const [groupBy, setGroupBy] = useState<OrgReportGroupBy>("ward");
  const [caliber, setCaliber] = useState<OrgReportCaliber>("actual_attendance");
  const [dutyCaliber, setDutyCaliber] = useState<OrgReportCaliber | "">("");
  const [nightCaliber, setNightCaliber] = useState<OrgReportCaliber | "">("");
  const [leaveCaliber, setLeaveCaliber] = useState<OrgReportCaliber | "">("");
  const [hoursCaliber, setHoursCaliber] = useState<OrgReportCaliber | "">("");
  const [allowanceCaliber, setAllowanceCaliber] = useState<OrgReportCaliber | "">("");
  const [staffLevel, setStaffLevel] = useState<string>("");
  const [wardFilter, setWardFilter] = useState<string>("");
  const [report, setReport] = useState<OrgReportSummaryResponse | null>(null);
  const [loading, setLoading] = useState(false);

  const buildQuery = useCallback(() => {
    const qs = new URLSearchParams({
      month,
      group_by: groupBy,
      caliber,
    });
    if (dutyCaliber) qs.set("duty_caliber", dutyCaliber);
    if (nightCaliber) qs.set("night_caliber", nightCaliber);
    if (leaveCaliber) qs.set("leave_caliber", leaveCaliber);
    if (hoursCaliber) qs.set("hours_caliber", hoursCaliber);
    if (allowanceCaliber) qs.set("allowance_caliber", allowanceCaliber);
    if (staffLevel) qs.set("staff_level", staffLevel);
    if (wardFilter) qs.set("ward_id", wardFilter);
    return qs.toString();
  }, [
    month,
    groupBy,
    caliber,
    dutyCaliber,
    nightCaliber,
    leaveCaliber,
    hoursCaliber,
    allowanceCaliber,
    staffLevel,
    wardFilter,
  ]);

  const loadReport = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.get<OrgReportSummaryResponse>(`/org-reports/summary?${buildQuery()}`);
      setReport(data);
    } catch (err) {
      message.error(errorText(err));
      setReport(null);
    } finally {
      setLoading(false);
    }
  }, [buildQuery, message]);

  useEffect(() => {
    void loadReport();
  }, [loadReport]);

  const resetOverrides = () => {
    setDutyCaliber("");
    setNightCaliber("");
    setLeaveCaliber("");
    setHoursCaliber("");
    setAllowanceCaliber("");
  };

  const handleExport = () => {
    void download(
      `/org-reports/export.xlsx?${buildQuery()}`,
      `org-report-${groupBy}-${month}.xlsx`,
    ).catch((err: unknown) => message.error(errorText(err)));
  };

  const totals = report?.totals;

  return (
    <div data-testid="org-reports-summary-tab">
      <Card size="small" className="mb">
        <Space wrap size={10} align="center">
          <Space size={6}>
            <Typography.Text strong>分组维度：</Typography.Text>
            <Select<OrgReportGroupBy>
              size="small"
              style={{ width: 150 }}
              value={groupBy}
              onChange={setGroupBy}
              options={GROUP_OPTIONS}
              aria-label="分组维度"
              data-testid="org-report-group-by"
            />
          </Space>
          <Space size={6}>
            <Typography.Text strong>主取数口径：</Typography.Text>
            <Select<OrgReportCaliber>
              size="small"
              style={{ width: 170 }}
              value={caliber}
              onChange={setCaliber}
              options={CALIBER_OPTIONS}
              aria-label="主取数口径"
              data-testid="org-report-caliber"
            />
          </Space>
          <Space size={6}>
            <Typography.Text strong>病区筛选：</Typography.Text>
            <Select<string>
              size="small"
              style={{ width: 170 }}
              value={wardFilter}
              onChange={setWardFilter}
              options={[
                { value: "", label: "全部授权病区" },
                ...session.me.wards.map((w) => ({ value: w.id, label: w.name })),
              ]}
              aria-label="病区筛选"
              data-testid="org-report-ward-filter"
            />
          </Space>
          <Space size={6}>
            <Typography.Text strong>职级筛选：</Typography.Text>
            <Select<string>
              size="small"
              style={{ width: 120 }}
              value={staffLevel}
              onChange={setStaffLevel}
              options={LEVEL_OPTIONS}
              aria-label="职级筛选"
              data-testid="org-report-staff-level"
            />
          </Space>
          <Button
            size="small"
            icon={<ReloadOutlined />}
            onClick={() => void loadReport()}
            data-testid="org-report-refresh-btn"
          >
            刷新
          </Button>
          <Button
            size="small"
            type="primary"
            icon={<DownloadOutlined />}
            onClick={handleExport}
            data-testid="org-report-export-btn"
          >
            导出 .xlsx
          </Button>
        </Space>

        <div className="mt">
          <Space wrap size={8} align="center">
            <Typography.Text type="secondary">指标独立口径覆盖：</Typography.Text>
            <Select<OrgReportCaliber | "">
              size="small"
              style={{ width: 150 }}
              value={dutyCaliber}
              onChange={setDutyCaliber}
              options={OVERRIDE_OPTIONS}
              aria-label="值班口径"
              data-testid="org-report-duty-caliber"
              prefix="值班:"
            />
            <Select<OrgReportCaliber | "">
              size="small"
              style={{ width: 150 }}
              value={nightCaliber}
              onChange={setNightCaliber}
              options={OVERRIDE_OPTIONS}
              aria-label="夜班口径"
              data-testid="org-report-night-caliber"
              prefix="夜班:"
            />
            <Select<OrgReportCaliber | "">
              size="small"
              style={{ width: 150 }}
              value={leaveCaliber}
              onChange={setLeaveCaliber}
              options={OVERRIDE_OPTIONS}
              aria-label="休假口径"
              data-testid="org-report-leave-caliber"
              prefix="休假:"
            />
            <Select<OrgReportCaliber | "">
              size="small"
              style={{ width: 150 }}
              value={hoursCaliber}
              onChange={setHoursCaliber}
              options={OVERRIDE_OPTIONS}
              aria-label="工时口径"
              data-testid="org-report-hours-caliber"
              prefix="工时:"
            />
            <Select<OrgReportCaliber | "">
              size="small"
              style={{ width: 165 }}
              value={allowanceCaliber}
              onChange={setAllowanceCaliber}
              options={OVERRIDE_OPTIONS}
              aria-label="夜班费口径"
              data-testid="org-report-allowance-caliber"
              prefix="夜班费:"
            />
            <Button
              size="small"
              onClick={resetOverrides}
              data-testid="org-report-reset-overrides"
            >
              重置覆盖
            </Button>
          </Space>
        </div>
      </Card>

      {totals && (
        <Card size="small" className="mb" data-testid="org-report-totals">
          <Descriptions size="small" column={{ xs: 1, sm: 2, md: 3, lg: 6 }} bordered>
            <Descriptions.Item label="值班合计">{totals.duty_count} 次</Descriptions.Item>
            <Descriptions.Item label="夜班人次">{totals.night_shifts} 人次</Descriptions.Item>
            <Descriptions.Item label="休假天数">{totals.leave_days} 天</Descriptions.Item>
            <Descriptions.Item label="人力负荷工时">
              {totals.workload_minutes} 分（{hours(totals.workload_minutes)}h）
            </Descriptions.Item>
            <Descriptions.Item label="绩效口径工时">
              {totals.performance_minutes} 分（{hours(totals.performance_minutes)}h）
            </Descriptions.Item>
            <Descriptions.Item label="应发夜班费合计">
              <strong>{formatYuan(totals.total_payable_amount_cents)}</strong>
            </Descriptions.Item>
          </Descriptions>
        </Card>
      )}

      <Table<OrgReportRow>
        size="small"
        rowKey="group_key"
        loading={loading}
        scroll={{ x: "max-content" }}
        pagination={{ pageSize: 20, hideOnSinglePage: true }}
        dataSource={report?.rows ?? []}
        locale={{ emptyText: <Empty description="当前筛选条件下暂无组织报表数据" /> }}
        data-testid="org-report-table"
        columns={[
          {
            title: ORG_REPORT_GROUP_BY_TEXT[groupBy],
            dataIndex: "group_label",
            fixed: "left",
            render: (_, r) => (
              <Space orientation="vertical" size={0}>
                <Typography.Text strong>{r.group_label}</Typography.Text>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {r.group_code}
                </Typography.Text>
              </Space>
            ),
          },
          {
            title: "值班(含听班实到)",
            render: (_, r) => (
              <span>
                <strong>{r.duty_count}</strong> 次（听班实到 {r.oncall_actual_count} 次/
                {r.oncall_actual_minutes} 分）
              </span>
            ),
          },
          { title: "夜班人次", dataIndex: "night_shifts" },
          { title: "休假天数", dataIndex: "leave_days" },
          {
            title: "人力负荷工时",
            render: (_, r) => `${r.workload_minutes} 分 (${hours(r.workload_minutes)}h)`,
          },
          {
            title: "绩效口径工时",
            render: (_, r) => `${r.performance_minutes} 分 (${hours(r.performance_minutes)}h)`,
          },
          {
            title: "夜班费（基础 / 差额 / 应发）",
            render: (_, r) => (
              <span>
                {formatYuan(r.base_amount_cents)} / {formatYuan(r.delta_amount_cents)} /{" "}
                <strong>{formatYuan(r.total_payable_amount_cents)}</strong>
              </span>
            ),
          },
          {
            title: "来源口径追溯",
            render: (_, r) => {
              const c = r.trace.calibers;
              const cnt = r.trace.source_record_counts;
              return (
                <Space orientation="vertical" size={2}>
                  <Space wrap size={4}>
                    <Tag color="blue">值班:{ORG_REPORT_CALIBER_TEXT[c.duty]}</Tag>
                    <Tag color="geekblue">工时:{ORG_REPORT_CALIBER_TEXT[c.hours]}</Tag>
                    <Tag color="purple">夜班费:{ORG_REPORT_CALIBER_TEXT[c.night_allowance]}</Tag>
                  </Space>
                  <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                    工时{cnt.work_hour_entries} · 听班{cnt.oncall_records} · 打卡
                    {cnt.attendance_punches} · 休假{cnt.leave_records} · 申报{cnt.claim_items} ·
                    差额{cnt.delta_records}
                  </Typography.Text>
                </Space>
              );
            },
          },
        ]}
      />
    </div>
  );
}
