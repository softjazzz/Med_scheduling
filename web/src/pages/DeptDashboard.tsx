// S34 T6 / AC-07: Nursing department 3-state progress dashboard (#/dept-dashboard).

import { ArrowRightOutlined, ReloadOutlined } from "@ant-design/icons";
import {
  Button,
  Card,
  Col,
  DatePicker,
  Empty,
  Progress,
  Result,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Statistic,
  Table,
  Tag,
  Typography,
} from "antd";
import dayjs from "dayjs";
import { useCallback, useMemo, useState } from "react";

import { api } from "../api/client";
import type {
  CompletionRule,
  DepartmentProgressResponse,
  DepartmentProgressWard,
  ProgressStatus,
} from "../api/types";
import { useSession } from "../context";
import { useLoad } from "../useLoad";

const STATUS_META: Record<ProgressStatus, { color: string; label: string }> = {
  draft: { color: "default", label: "草稿 / 未排" },
  pending_approval: { color: "processing", label: "待审批" },
  published: { color: "green", label: "已发布" },
};

export function DeptDashboard() {
  const session = useSession();
  const isNurse = session.me.role === "nurse";

  const [granularity, setGranularity] = useState<"week" | "month">("week");
  const [targetDate, setTargetDate] = useState<string>(() => dayjs().format("YYYY-MM-DD"));
  const [month, setMonth] = useState<string>(() => dayjs().format("YYYY-MM"));
  const [campusId, setCampusId] = useState<string | undefined>(undefined);
  const [departmentId, setDepartmentId] = useState<string | undefined>(undefined);
  const [statusFilter, setStatusFilter] = useState<ProgressStatus | undefined>(undefined);
  const [completionRule, setCompletionRule] = useState<CompletionRule>("published_only");

  const queryPath = useMemo(() => {
    const params = new URLSearchParams();
    params.set("granularity", granularity);
    if (granularity === "week") params.set("date", targetDate);
    else params.set("month", month);
    if (campusId) params.set("campus_id", campusId);
    if (departmentId) params.set("department_id", departmentId);
    if (statusFilter) params.set("status", statusFilter);
    params.set("completion_rule", completionRule);
    return `/dashboard/department-progress?${params.toString()}`;
  }, [granularity, targetDate, month, campusId, departmentId, statusFilter, completionRule]);

  const progressQ = useLoad(
    () => (isNurse ? Promise.resolve(null) : api.get<DepartmentProgressResponse>(queryPath)),
    [isNurse, queryPath],
  );

  // Derive filter options from session wards so clearing/changing filters always retains options
  const { campusOptions, deptOptions } = useMemo(() => {
    const cMap = new Map<string, string>();
    const dMap = new Map<string, string>();
    for (const w of session.me.wards) {
      if (w.campus_id && !cMap.has(w.campus_id)) cMap.set(w.campus_id, w.sites[0]?.name ?? "院区");
      if (w.department_id && !dMap.has(w.department_id)) {
        dMap.set(w.department_id, w.department_name ?? w.department_code ?? w.department_id);
      }
    }
    if (progressQ.data) {
      for (const c of progressQ.data.campuses) cMap.set(c.campus_id, c.campus_name);
      for (const d of progressQ.data.departments) dMap.set(d.department_id, d.department_name);
    }
    return {
      campusOptions: [...cMap.entries()].map(([value, label]) => ({ value, label })),
      deptOptions: [...dMap.entries()].map(([value, label]) => ({ value, label })),
    };
  }, [session.me.wards, progressQ.data]);

  const jumpToWard = useCallback(
    (ward: DepartmentProgressWard) => {
      session.selectWard(ward.ward_id, ward.period_id);
      window.location.hash = "#/workbench";
    },
    [session],
  );

  const data = progressQ.data;
  const allWards: DepartmentProgressWard[] = useMemo(() => {
    if (!data) return [];
    const list: DepartmentProgressWard[] = [];
    for (const d of data.departments) list.push(...d.wards);
    list.push(...data.unassigned_wards);
    return list;
  }, [data]);

  if (isNurse) {
    return (
      <Result
        status="403"
        title="无权访问护理部进度看板"
        subTitle="该页面仅对护理部、科护士长及排班管理角色开放。"
        data-testid="dept-dashboard-forbidden"
      />
    );
  }

  return (
    <div className="page s34-dashboard" data-testid="dept-dashboard-page">
      <Card size="small" className="mb">
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <Space wrap size="small" align="center">
            <Segmented
              aria-label="统计粒度"
              data-testid="dept-granularity"
              value={granularity}
              onChange={(v) => setGranularity(v as "week" | "month")}
              options={[
                { value: "week", label: "按周" },
                { value: "month", label: "按月" },
              ]}
            />
            {granularity === "week" ? (
              <DatePicker
                allowClear={false}
                aria-label="选择周日期"
                data-testid="dept-date-picker"
                value={dayjs(targetDate)}
                onChange={(d) => d && setTargetDate(d.format("YYYY-MM-DD"))}
              />
            ) : (
              <DatePicker
                picker="month"
                allowClear={false}
                aria-label="选择月份"
                data-testid="dept-month-picker"
                value={dayjs(`${month}-01`)}
                onChange={(d) => d && setMonth(d.format("YYYY-MM"))}
              />
            )}
            {campusOptions.length > 0 && (
              <Select
                allowClear
                placeholder="全部院区"
                style={{ width: 140 }}
                aria-label="筛选院区"
                data-testid="dept-campus-filter"
                value={campusId}
                onChange={setCampusId}
                options={campusOptions}
              />
            )}
            {deptOptions.length > 0 && (
              <Select
                allowClear
                placeholder="全部大科"
                style={{ width: 160 }}
                aria-label="筛选大科"
                data-testid="dept-department-filter"
                value={departmentId}
                onChange={setDepartmentId}
                options={deptOptions}
              />
            )}
            <Select
              allowClear
              placeholder="全部状态"
              style={{ width: 132 }}
              aria-label="筛选三态进度"
              data-testid="dept-status-filter"
              value={statusFilter}
              onChange={setStatusFilter}
              options={[
                { value: "draft", label: "草稿 / 未排" },
                { value: "pending_approval", label: "待审批" },
                { value: "published", label: "已发布" },
              ]}
            />
            <Select
              style={{ width: 196 }}
              aria-label="完成口径"
              data-testid="dept-completion-rule"
              value={completionRule}
              onChange={setCompletionRule}
              options={[
                { value: "published_only", label: "完成口径：仅已发布" },
                { value: "approved_or_published", label: "完成口径：已审批+已发布" },
              ]}
            />
            <Button icon={<ReloadOutlined />} onClick={() => void progressQ.reload()}>
              刷新
            </Button>
          </Space>
        </div>
      </Card>

      {progressQ.loading && !data && <Spin />}

      {data && (
        <>
          <Row gutter={[12, 12]} className="mb" data-testid="dept-summary-cards">
            <Col xs={12} sm={8} md={4}>
              <Card size="small">
                <Statistic title="统计范围病区" value={data.summary.total_wards} suffix="个" />
              </Card>
            </Col>
            <Col xs={12} sm={8} md={5}>
              <Card size="small">
                <Statistic
                  title="已发布"
                  value={data.summary.published_count}
                  valueStyle={{ color: "#259a4f" }}
                />
              </Card>
            </Col>
            <Col xs={12} sm={8} md={5}>
              <Card size="small">
                <Statistic
                  title="待审批"
                  value={data.summary.pending_approval_count}
                  valueStyle={{ color: "#1677ff" }}
                  suffix={
                    data.summary.approved_pending_publish_count > 0
                      ? `（含待发布 ${data.summary.approved_pending_publish_count}）`
                      : undefined
                  }
                />
              </Card>
            </Col>
            <Col xs={12} sm={8} md={5}>
              <Card size="small">
                <Statistic
                  title="草稿 / 未排"
                  value={data.summary.draft_count}
                  valueStyle={{ color: "#8c8c8c" }}
                />
              </Card>
            </Col>
            <Col xs={24} sm={16} md={5}>
              <Card size="small">
                <Statistic
                  title="完成率"
                  value={Math.round(data.summary.completion_rate * 100)}
                  suffix="%"
                />
                <Progress
                  percent={Math.round(data.summary.completion_rate * 100)}
                  size="small"
                  showInfo={false}
                />
              </Card>
            </Col>
          </Row>

          <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 12 }}>
            统计区间：{data.range_start} 至 {data.range_end} · 口径：
            {data.completion_rule === "published_only"
              ? "默认仅已发布计为完成（已审批待发布归入待审批栏单独披露）"
              : "已审批通过与已发布均计为完成"}
          </Typography.Paragraph>

          {data.departments.length > 0 && (
            <Row gutter={[12, 12]} className="mb">
              {data.departments.map((dept) => (
                <Col xs={24} md={12} key={dept.department_id}>
                  <Card
                    size="small"
                    title={
                      <Space>
                        <span>{dept.department_name}</span>
                        <Tag>{dept.summary.total_wards} 病区</Tag>
                      </Space>
                    }
                    extra={
                      <Typography.Text strong>
                        完成 {Math.round(dept.summary.completion_rate * 100)}%
                      </Typography.Text>
                    }
                  >
                    <Progress
                      percent={Math.round(dept.summary.completion_rate * 100)}
                      size="small"
                      className="mb"
                    />
                    <Space wrap size="small">
                      <Tag color="green">已发布 {dept.summary.published_count}</Tag>
                      <Tag color="processing">待审批 {dept.summary.pending_approval_count}</Tag>
                      <Tag>草稿 {dept.summary.draft_count}</Tag>
                    </Space>
                  </Card>
                </Col>
              ))}
            </Row>
          )}

          <Card size="small" title="病区排班进度明细">
            {allWards.length === 0 ? (
              <Empty description="当前筛选条件下暂无病区" />
            ) : (
              <Table
                size="small"
                rowKey="ward_id"
                pagination={false}
                scroll={{ x: "max-content" }}
                dataSource={allWards}
                data-testid="dept-ward-table"
                columns={[
                  {
                    title: "病区",
                    key: "ward",
                    render: (_: unknown, w: DepartmentProgressWard) => (
                      <Button type="link" style={{ padding: 0 }} onClick={() => jumpToWard(w)}>
                        {w.ward_name}
                      </Button>
                    ),
                  },
                  {
                    title: "所属大科",
                    dataIndex: "department_name",
                    key: "department_name",
                    render: (v: string | null) => v ?? "—",
                  },
                  {
                    title: "三态进度",
                    key: "status",
                    render: (_: unknown, w: DepartmentProgressWard) => {
                      const meta = STATUS_META[w.status];
                      return (
                        <Space size={4}>
                          <Tag color={meta.color}>{meta.label}</Tag>
                          {w.approved_pending_publish && <Tag color="cyan">已审批待发布</Tag>}
                        </Space>
                      );
                    },
                  },
                  {
                    title: "版本",
                    key: "version",
                    render: (_: unknown, w: DepartmentProgressWard) =>
                      w.published_version !== null
                        ? `发布 v${w.published_version}`
                        : w.roster_version > 0
                          ? `草案 v${w.roster_version}`
                          : "未排班",
                  },
                  {
                    title: "硬违规",
                    dataIndex: "hard_violations",
                    key: "hard_violations",
                    render: (n: number) =>
                      n > 0 ? <Tag color="red">{n} 处</Tag> : <Tag color="green">0</Tag>,
                  },
                  {
                    title: "操作",
                    key: "action",
                    render: (_: unknown, w: DepartmentProgressWard) => (
                      <Button
                        size="small"
                        type="link"
                        icon={<ArrowRightOutlined />}
                        data-testid={`dept-ward-jump-${w.ward_code}`}
                        onClick={() => jumpToWard(w)}
                      >
                        进入工作台
                      </Button>
                    ),
                  },
                ]}
              />
            )}
          </Card>
        </>
      )}
    </div>
  );
}
