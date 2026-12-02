// S42-B Capability 7a (AC-08): Ward-scoped audit log viewer for management roles only
// (nursing_dept, dept_head_nurse, head_nurse). Never queries /audit-events for
// scheduler_specialist or nurse.

import { EyeOutlined, ReloadOutlined } from "@ant-design/icons";
import {
  Alert,
  Button,
  Descriptions,
  Drawer,
  Input,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type { AuditEvent } from "../api/s42bTypes";
import { useSession } from "../context";
import { errorText } from "../useLoad";
import "./gov-ops.css";
import {
  canViewAuditEvents,
  filterAuditEvents,
  formatAuditAction,
  formatAuditTargetType,
} from "./govOpsHelpers";

interface Props {
  active: boolean;
  wardId: string;
  wardName: string;
}

const LIMIT_OPTIONS = [
  { value: 50, label: "最近 50 条" },
  { value: 100, label: "最近 100 条" },
  { value: 200, label: "最近 200 条" },
];

function formatAuditTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function AuditEventsTab({ active, wardId, wardName }: Props) {
  const session = useSession();
  const canView = canViewAuditEvents(session.me.role);

  const [limit, setLimit] = useState<number>(50);
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [actionFilter, setActionFilter] = useState<string>("");
  const [targetFilter, setTargetFilter] = useState<string>("");
  const [keyword, setKeyword] = useState<string>("");
  const [detailEvent, setDetailEvent] = useState<AuditEvent | null>(null);

  const loadEvents = useCallback(async () => {
    if (!active || !canView) return;
    setLoading(true);
    setLoadError(null);
    try {
      const data = await api.get<AuditEvent[]>(
        `/wards/${wardId}/audit-events?limit=${limit}`,
      );
      setEvents(data);
    } catch (err) {
      setLoadError(errorText(err));
      setEvents([]);
    } finally {
      setLoading(false);
    }
  }, [active, canView, wardId, limit]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  const actionOptions = useMemo(() => {
    const unique = [...new Set(events.map((e) => e.action))].sort();
    return [
      { value: "", label: "全部操作类型" },
      ...unique.map((code) => ({
        value: code,
        label: `${formatAuditAction(code)}（${code}）`,
      })),
    ];
  }, [events]);

  const targetOptions = useMemo(() => {
    const unique = [...new Set(events.map((e) => e.target_type))].sort();
    return [
      { value: "", label: "全部目标类型" },
      ...unique.map((t) => ({
        value: t,
        label: `${formatAuditTargetType(t)}（${t}）`,
      })),
    ];
  }, [events]);

  const filteredEvents = useMemo(
    () =>
      filterAuditEvents(events, {
        action: actionFilter,
        targetType: targetFilter,
        keyword,
      }),
    [events, actionFilter, targetFilter, keyword],
  );

  if (!canView) return null;

  const hasFilters = Boolean(actionFilter || targetFilter || keyword.trim());

  return (
    <div data-testid="audit-events-tab">
      <Alert
        type="info"
        showIcon
        className="mb"
        data-testid="audit-window-alert"
        title={`当前病区（${wardName}）操作审计日志：支持查看最近最多 200 条记录与本地筛选`}
        description="审计记录不可篡改且自动脱敏；全院跨病区审计与服务端检索规划在 S43 提供。"
      />

      {loadError && (
        <Alert type="error" showIcon className="mb" title={loadError} />
      )}

      <div className="audit-filter-bar">
        <Select<number>
          size="small"
          style={{ width: 130 }}
          value={limit}
          onChange={setLimit}
          options={LIMIT_OPTIONS}
          aria-label="查询条数"
          data-testid="audit-limit-select"
        />
        <Select<string>
          size="small"
          className="audit-filter-select"
          value={actionFilter}
          onChange={setActionFilter}
          options={actionOptions}
          aria-label="按操作类型筛选"
          data-testid="audit-action-select"
        />
        <Select<string>
          size="small"
          className="audit-filter-select"
          value={targetFilter}
          onChange={setTargetFilter}
          options={targetOptions}
          aria-label="按目标类型筛选"
          data-testid="audit-target-select"
        />
        <Input
          size="small"
          allowClear
          className="audit-filter-input"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          placeholder="搜索操作人 / 动作 / 目标 / trace_id"
          aria-label="关键字筛选"
          data-testid="audit-keyword-input"
        />
        <Button
          size="small"
          icon={<ReloadOutlined />}
          loading={loading}
          onClick={() => void loadEvents()}
          data-testid="audit-refresh-btn"
        >
          刷新
        </Button>
        {hasFilters && (
          <Button
            size="small"
            onClick={() => {
              setActionFilter("");
              setTargetFilter("");
              setKeyword("");
            }}
            data-testid="audit-reset-btn"
          >
            重置筛选
          </Button>
        )}
        <Typography.Text className="gov-ops-hint" data-testid="audit-count-label">
          显示 {filteredEvents.length} / {events.length} 条
        </Typography.Text>
      </div>

      <Table<AuditEvent>
        size="small"
        rowKey="id"
        loading={loading}
        scroll={{ x: true }}
        pagination={{ pageSize: 20, showSizeChanger: false }}
        dataSource={filteredEvents}
        data-testid="audit-events-table"
        columns={[
          {
            title: "时间",
            dataIndex: "at",
            render: (at: string) => (
              <Typography.Text style={{ fontVariantNumeric: "tabular-nums" }}>
                {formatAuditTime(at)}
              </Typography.Text>
            ),
          },
          {
            title: "操作人",
            dataIndex: "actor",
            render: (actor: string | null) => actor || "系统",
          },
          {
            title: "操作动作",
            render: (_, row) => (
              <div>
                <Tag color="blue">{formatAuditAction(row.action)}</Tag>
                <div className="muted" style={{ fontSize: 12 }}>
                  {row.action}
                </div>
              </div>
            ),
          },
          {
            title: "目标对象",
            render: (_, row) => (
              <div>
                <div>{formatAuditTargetType(row.target_type)}</div>
                <div className="muted" style={{ fontSize: 12 }}>
                  {row.target_id ?? "—"}
                </div>
              </div>
            ),
          },
          {
            title: "追踪号 (trace_id)",
            dataIndex: "trace_id",
            render: (traceId: string | null) =>
              traceId ? (
                <Typography.Text code style={{ fontSize: 12 }}>
                  {traceId}
                </Typography.Text>
              ) : (
                "—"
              ),
          },
          {
            title: "详情",
            render: (_, row) => (
              <Button
                size="small"
                type="link"
                icon={<EyeOutlined />}
                style={{ padding: 0 }}
                onClick={() => setDetailEvent(row)}
                aria-label={`查看审计详情 ${row.action}`}
                data-testid="audit-detail-btn"
              >
                详情
              </Button>
            ),
          },
        ]}
      />

      <Drawer
        open={Boolean(detailEvent)}
        onClose={() => setDetailEvent(null)}
        title="审计记录详情"
        size={480}
        destroyOnHidden
      >
        {detailEvent && (
          <div data-testid="audit-detail-drawer">
            <Descriptions size="small" column={1} bordered className="mb">
              <Descriptions.Item label="时间">{formatAuditTime(detailEvent.at)}</Descriptions.Item>
              <Descriptions.Item label="操作人">{detailEvent.actor || "系统"}</Descriptions.Item>
              <Descriptions.Item label="操作动作">
                <Space wrap size={6}>
                  <Tag color="blue">{formatAuditAction(detailEvent.action)}</Tag>
                  <Typography.Text code>{detailEvent.action}</Typography.Text>
                </Space>
              </Descriptions.Item>
              <Descriptions.Item label="目标类型">
                {formatAuditTargetType(detailEvent.target_type)}（{detailEvent.target_type}）
              </Descriptions.Item>
              <Descriptions.Item label="目标 ID">{detailEvent.target_id ?? "—"}</Descriptions.Item>
              <Descriptions.Item label="追踪号">{detailEvent.trace_id ?? "—"}</Descriptions.Item>
            </Descriptions>
            <Typography.Text strong style={{ display: "block", marginBottom: 8 }}>
              脱敏详情内容（JSON）
            </Typography.Text>
            <pre className="audit-detail-pre" data-testid="audit-detail-json">
              {detailEvent.detail ? JSON.stringify(detailEvent.detail, null, 2) : "{}"}
            </pre>
          </div>
        )}
      </Drawer>
    </div>
  );
}
