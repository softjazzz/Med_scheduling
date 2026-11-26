// S34 T6 / AC-07: Today operational overview (#/today).

import { ArrowRightOutlined, ReloadOutlined } from "@ant-design/icons";
import {
  Button,
  Card,
  Col,
  DatePicker,
  Empty,
  Result,
  Row,
  Select,
  Space,
  Spin,
  Statistic,
  Table,
  Tag,
} from "antd";
import dayjs from "dayjs";
import { useCallback, useMemo, useState } from "react";

import { api } from "../api/client";
import type { TodayOverviewResponse, TodayOverviewWard } from "../api/types";
import { useSession } from "../context";
import { useLoad } from "../useLoad";

export function TodayOverview() {
  const session = useSession();
  const isNurse = session.me.role === "nurse";

  const [targetDate, setTargetDate] = useState<string>(() => dayjs().format("YYYY-MM-DD"));
  const [campusId, setCampusId] = useState<string | undefined>(undefined);
  const [departmentId, setDepartmentId] = useState<string | undefined>(undefined);

  const queryPath = useMemo(() => {
    const params = new URLSearchParams();
    params.set("date", targetDate);
    if (campusId) params.set("campus_id", campusId);
    if (departmentId) params.set("department_id", departmentId);
    return `/dashboard/today-overview?${params.toString()}`;
  }, [targetDate, campusId, departmentId]);

  const overviewQ = useLoad(
    () => (isNurse ? Promise.resolve(null) : api.get<TodayOverviewResponse>(queryPath)),
    [isNurse, queryPath],
  );

  const { campusOptions, deptOptions } = useMemo(() => {
    const cMap = new Map<string, string>();
    const dMap = new Map<string, string>();
    for (const w of session.me.wards) {
      if (w.campus_id && !cMap.has(w.campus_id)) cMap.set(w.campus_id, w.sites[0]?.name ?? "院区");
      if (w.department_id && !dMap.has(w.department_id)) {
        dMap.set(w.department_id, w.department_name ?? w.department_code ?? w.department_id);
      }
    }
    return {
      campusOptions: [...cMap.entries()].map(([value, label]) => ({ value, label })),
      deptOptions: [...dMap.entries()].map(([value, label]) => ({ value, label })),
    };
  }, [session.me.wards]);

  const jumpToWard = useCallback(
    (ward: TodayOverviewWard) => {
      session.selectWard(ward.ward_id, ward.period_id);
      window.location.hash = "#/workbench";
    },
    [session],
  );

  if (isNurse) {
    return (
      <Result
        status="403"
        title="无权访问今日概览"
        subTitle="该页面仅对护理部及排班管理角色开放。"
        data-testid="today-overview-forbidden"
      />
    );
  }

  const data = overviewQ.data;

  return (
    <div className="page s34-dashboard" data-testid="today-overview-page">
      <Card size="small" className="mb">
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <Space wrap size="small" align="center">
            <span>日期：</span>
            <DatePicker
              allowClear={false}
              aria-label="今日概览日期"
              data-testid="today-date-picker"
              value={dayjs(targetDate)}
              onChange={(d) => d && setTargetDate(d.format("YYYY-MM-DD"))}
            />
            {campusOptions.length > 0 && (
              <Select
                allowClear
                placeholder="全部院区"
                style={{ width: 140 }}
                aria-label="筛选院区"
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
                value={departmentId}
                onChange={setDepartmentId}
                options={deptOptions}
              />
            )}
            <Button icon={<ReloadOutlined />} onClick={() => void overviewQ.reload()}>
              刷新
            </Button>
          </Space>
        </div>
      </Card>

      {overviewQ.loading && !data && <Spin />}

      {data && (
        <>
          <Row gutter={[12, 12]} className="mb" data-testid="today-summary-cards">
            <Col xs={12} sm={8} md={4}>
              <Card size="small">
                <Statistic title="在岗人数" value={data.summary.on_duty_count} valueStyle={{ color: "#2f6bff" }} />
              </Card>
            </Col>
            <Col xs={12} sm={8} md={4}>
              <Card size="small">
                <Statistic title="夜班" value={data.summary.night_count} />
              </Card>
            </Col>
            <Col xs={12} sm={8} md={4}>
              <Card size="small">
                <Statistic title="听班 / 备班" value={data.summary.oncall_count} />
              </Card>
            </Col>
            <Col xs={12} sm={8} md={4}>
              <Card size="small">
                <Statistic title="请假" value={data.summary.leave_count} />
              </Card>
            </Col>
            <Col xs={12} sm={8} md={4}>
              <Card size="small">
                <Statistic
                  title="缺口 / 违规"
                  value={data.summary.shortage_count}
                  valueStyle={{ color: data.summary.shortage_count > 0 ? "#cf1322" : "#259a4f" }}
                />
              </Card>
            </Col>
            <Col xs={12} sm={8} md={4}>
              <Card size="small">
                <Statistic
                  title="待审批 / 待处理"
                  value={data.summary.action_needed_count}
                  suffix={`（审 ${data.summary.pending_approvals_count}）`}
                />
              </Card>
            </Col>
          </Row>

          <Card size="small" title={`${data.date} 各病区值守概览（共 ${data.summary.total_wards} 个病区）`}>
            {data.wards.length === 0 ? (
              <Empty description="暂无病区数据" />
            ) : (
              <Table
                size="small"
                rowKey="ward_id"
                pagination={false}
                scroll={{ x: "max-content" }}
                dataSource={data.wards}
                data-testid="today-ward-table"
                columns={[
                  {
                    title: "病区",
                    key: "ward",
                    render: (_: unknown, w: TodayOverviewWard) => (
                      <Button type="link" style={{ padding: 0 }} onClick={() => jumpToWard(w)}>
                        {w.ward_name}
                      </Button>
                    ),
                  },
                  {
                    title: "大科",
                    dataIndex: "department_name",
                    key: "department_name",
                    render: (v: string | null) => v ?? "—",
                  },
                  {
                    title: "班表状态",
                    key: "status",
                    render: (_: unknown, w: TodayOverviewWard) =>
                      w.published ? (
                        <Tag color="green">已发布</Tag>
                      ) : w.has_roster ? (
                        <Tag color="gold">草案</Tag>
                      ) : (
                        <Tag>未排班</Tag>
                      ),
                  },
                  { title: "在岗", dataIndex: "on_duty_count", key: "on_duty_count", width: 68 },
                  { title: "夜班", dataIndex: "night_count", key: "night_count", width: 68 },
                  { title: "听班", dataIndex: "oncall_count", key: "oncall_count", width: 68 },
                  { title: "休息", dataIndex: "rest_count", key: "rest_count", width: 68 },
                  { title: "请假", dataIndex: "leave_count", key: "leave_count", width: 68 },
                  {
                    title: "缺口",
                    dataIndex: "shortage_count",
                    key: "shortage_count",
                    width: 72,
                    render: (n: number) => (n > 0 ? <Tag color="red">{n}</Tag> : 0),
                  },
                  {
                    title: "待审批",
                    dataIndex: "pending_approvals_count",
                    key: "pending_approvals_count",
                    width: 76,
                  },
                  {
                    title: "操作",
                    key: "action",
                    render: (_: unknown, w: TodayOverviewWard) => (
                      <Button
                        size="small"
                        type="link"
                        icon={<ArrowRightOutlined />}
                        data-testid={`today-ward-jump-${w.ward_code}`}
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
