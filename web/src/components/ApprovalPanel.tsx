// Approval records drawer with multi-dimensional filters (S31 AC-04, AC-07).

import { ReloadOutlined } from "@ant-design/icons";
import { Button, Drawer, Select, Space, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type { ApprovalRecord, ApprovalStatus, Period, WardSummary } from "../api/types";
import { APPROVAL_INVALIDATED_REASON_TEXT, APPROVAL_STATUS_TEXT } from "../labels";
import { errorText } from "../useLoad";

const STATUS_COLOR: Record<ApprovalStatus, string> = {
  pending_approval: "processing",
  approved: "green",
  rejected: "red",
  withdrawn: "default",
  invalidated: "warning",
};

function fmtTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function ApprovalPanel({
  open,
  onClose,
  wards,
  currentWardId,
  periods,
  currentPeriodId,
}: {
  open: boolean;
  onClose: () => void;
  wards: WardSummary[];
  currentWardId: string;
  periods: Period[];
  currentPeriodId: string | null;
}) {
  const [status, setStatus] = useState<ApprovalStatus | "">("");
  const [wardId, setWardId] = useState<string>(currentWardId);
  const [periodId, setPeriodId] = useState<string>(currentPeriodId ?? "");
  const [decidedBy, setDecidedBy] = useState<string>("");
  const [records, setRecords] = useState<ApprovalRecord[]>([]);
  const [allApprovers, setAllApprovers] = useState<{ id: string; name: string }[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setWardId(currentWardId);
      setPeriodId(currentPeriodId ?? "");
    }
  }, [open, currentWardId, currentPeriodId]);

  const fetchRecords = useCallback(async () => {
    if (!open) return;
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams();
      if (status) qs.set("status", status);
      if (wardId) qs.set("ward_id", wardId);
      if (periodId && wardId === currentWardId) qs.set("period_id", periodId);
      if (decidedBy) qs.set("decided_by", decidedBy);
      qs.set("limit", "100");
      const list = await api.get<ApprovalRecord[]>(`/approvals?${qs.toString()}`);
      setRecords(list);
      setAllApprovers((prev) => {
        const byId = new Map(prev.map((a) => [a.id, a.name]));
        for (const r of list) {
          if (r.decided_by && r.decided_by_name) byId.set(r.decided_by, r.decided_by_name);
        }
        return [...byId.entries()].map(([id, name]) => ({ id, name }));
      });
    } catch (err) {
      setError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [open, status, wardId, periodId, currentWardId, decidedBy]);

  useEffect(() => {
    void fetchRecords();
  }, [fetchRecords]);

  const columns: ColumnsType<ApprovalRecord> = useMemo(
    () => [
      {
        title: "病区",
        dataIndex: "ward_name",
        key: "ward_name",
        render: (v: string | null) => v ?? "—",
      },
      {
        title: "周期",
        key: "period",
        render: (_, r) =>
          r.period_start_date && r.period_end_date
            ? `${r.period_start_date} ~ ${r.period_end_date}`
            : r.period_id.slice(0, 8),
      },
      {
        title: "版本",
        dataIndex: "roster_version",
        key: "roster_version",
        render: (v: number) => `v${v}`,
      },
      {
        title: "状态",
        dataIndex: "status",
        key: "status",
        render: (s: ApprovalStatus) => (
          <Tag color={STATUS_COLOR[s]}>{APPROVAL_STATUS_TEXT[s] ?? s}</Tag>
        ),
      },
      {
        title: "送审人",
        key: "submitted",
        render: (_, r) => (
          <span>
            {r.submitted_by_name ?? "—"}
            <br />
            <small className="muted">{fmtTime(r.submitted_at)}</small>
          </span>
        ),
      },
      {
        title: "审批人",
        key: "decided",
        render: (_, r) =>
          r.decided_by_name ? (
            <span>
              {r.decided_by_name}
              <br />
              <small className="muted">{fmtTime(r.decided_at)}</small>
            </span>
          ) : (
            "—"
          ),
      },
      {
        title: "说明 / 原因",
        key: "note",
        className: "wrap-cell",
        render: (_, r) => {
          const reasonText = r.invalidated_reason
            ? (APPROVAL_INVALIDATED_REASON_TEXT[r.invalidated_reason] ?? r.invalidated_reason)
            : null;
          return r.decision_note || reasonText || r.submit_note || "—";
        },
      },
    ],
    [],
  );

  return (
    <Drawer
      title="审批记录"
      open={open}
      onClose={onClose}
      size="large"
      styles={{ wrapper: { maxWidth: "100vw" } }}
      extra={
        <Button icon={<ReloadOutlined />} onClick={() => void fetchRecords()} loading={loading}>
          刷新
        </Button>
      }
    >
      <div className="approval-filters mb">
        <Space wrap>
          <Select
            aria-label="筛选审批状态"
            style={{ width: 132 }}
            value={status}
            onChange={(v) => setStatus(v)}
            options={[
              { value: "", label: "全部状态" },
              { value: "pending_approval", label: "待审批" },
              { value: "approved", label: "已审批" },
              { value: "rejected", label: "已驳回" },
              { value: "withdrawn", label: "已撤回" },
              { value: "invalidated", label: "已失效" },
            ]}
          />
          <Select
            aria-label="筛选病区"
            style={{ width: 156 }}
            value={wardId}
            onChange={(v) => {
              setWardId(v);
              if (v !== currentWardId) setPeriodId("");
            }}
            options={[
              { value: "", label: "全部病区" },
              ...wards.map((w) => ({ value: w.id, label: w.name })),
            ]}
          />
          {wardId === currentWardId && (
            <Select
              aria-label="筛选周期"
              style={{ width: 210 }}
              value={periodId}
              onChange={(v) => setPeriodId(v)}
              options={[
                { value: "", label: "全部周期" },
                ...periods.map((p) => ({ value: p.id, label: `${p.start_date} 至 ${p.end_date}` })),
              ]}
            />
          )}
          <Select
            aria-label="筛选审批人"
            style={{ width: 148 }}
            value={decidedBy}
            onChange={(v) => setDecidedBy(v)}
            options={[
              { value: "", label: "全部审批人" },
              ...allApprovers.map((a) => ({ value: a.id, label: a.name })),
            ]}
          />
        </Space>
      </div>
      {error && <div className="mb muted">{error}</div>}
      <Table
        rowKey="id"
        size="small"
        loading={loading}
        columns={columns}
        dataSource={records}
        pagination={{ pageSize: 10, hideOnSinglePage: true }}
        scroll={{ x: "max-content" }}
        locale={{ emptyText: "暂无匹配的审批记录" }}
      />
    </Drawer>
  );
}
