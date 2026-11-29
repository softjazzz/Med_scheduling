// S36 T5 (AC-07): Tiered on-call event ledger — call, arrive, handover, cancel & Excel export.

import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  DownloadOutlined,
  LoginOutlined,
  PhoneOutlined,
  ReloadOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Checkbox,
  Empty,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import dayjs from "dayjs";
import { useEffect, useRef, useState } from "react";

import { api, ApiError, download } from "../api/client";
import type {
  OncallEvent,
  OncallEventStatus,
  OncallScheduleEntry,
  OncallScopeLevel,
  OncallTier,
} from "../api/types";
import {
  ONCALL_CONFLICT_KIND_TEXT,
  ONCALL_EVENT_STATUS_TEXT,
  ONCALL_TIER_TEXT,
} from "../labels";
import { errorText } from "../useLoad";
import { notifyInboxChanged } from "./NotificationBell";

interface Props {
  tier: OncallTier;
  scopeLevel: OncallScopeLevel;
  scopeId: string | null;
  canManage: boolean;
  isNurse: boolean;
  myStaffId: string | null;
  publishedSchedules: OncallScheduleEntry[];
  events: OncallEvent[];
  loading: boolean;
  statusFilter: OncallEventStatus | undefined;
  onStatusFilterChange: (v: OncallEventStatus | undefined) => void;
  onReload: () => Promise<void>;
}

interface CallFormValues {
  schedule_id: string;
  called_at: string;
  call_reason: string;
}

interface ArriveFormValues {
  backfill?: boolean;
  arrived_at?: string;
  arrival_note?: string;
}

interface HandoverFormValues {
  backfill?: boolean;
  handed_over_at?: string;
  handover_note?: string;
}

interface CancelFormValues {
  cancel_reason: string;
}

const EVENT_STATUS_COLOR: Record<OncallEventStatus, string> = {
  called: "orange",
  arrived: "processing",
  handed_over: "green",
  cancelled: "default",
};

function fmtIso(iso: string | null | undefined): string {
  if (!iso) return "—";
  return iso.slice(0, 16).replace("T", " ");
}

function toShanghaiIso(raw: string): string {
  const trimmed = raw.trim();
  if (trimmed.includes("T") && (trimmed.includes("+") || trimmed.endsWith("Z"))) {
    return trimmed;
  }
  const normalized = trimmed.replace(" ", "T");
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(normalized)) {
    return `${normalized}:00+08:00`;
  }
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/.test(normalized)) {
    return `${normalized}+08:00`;
  }
  return normalized;
}

function formatConflictNotice(err: unknown): { title: string; description: string } | null {
  if (!(err instanceof ApiError)) return null;
  if (
    err.code === "ONCALL_ALREADY_ARRIVED" ||
    err.code === "ONCALL_DUTY_CONFLICT" ||
    err.code === "ONCALL_TIME_OUT_OF_SHIFT_WINDOW" ||
    err.code === "ONCALL_SHIFT_NOT_PUBLISHED"
  ) {
    const parts: string[] = [];
    if (err.detail) parts.push(err.detail);
    if (err.conflict) {
      const kind = String(err.conflict.conflict_kind ?? "");
      const kindLabel = ONCALL_CONFLICT_KIND_TEXT[kind] ?? kind;
      if (kindLabel) parts.push(`冲突类型：${kindLabel}`);
      if (err.conflict.shift_code) parts.push(`冲突班次：${String(err.conflict.shift_code)}`);
      if (err.conflict.date) parts.push(`冲突日期：${String(err.conflict.date)}`);
      if (err.conflict.segment_start && err.conflict.segment_end) {
        parts.push(
          `在岗时段：${fmtIso(String(err.conflict.segment_start))} ~ ${fmtIso(String(err.conflict.segment_end))}`,
        );
      }
    }
    return {
      title: `${err.message}（${err.code}）`,
      description: parts.join("；") || "请核对时间轴与在岗状态后重试。",
    };
  }
  return null;
}

export function OncallEventsTab({
  tier,
  scopeLevel,
  scopeId,
  canManage,
  isNurse,
  myStaffId,
  publishedSchedules,
  events,
  loading,
  statusFilter,
  onStatusFilterChange,
  onReload,
}: Props) {
  const { message } = App.useApp();
  const [busy, setBusy] = useState(false);
  const [alertError, setAlertError] = useState<{ title: string; description: string } | null>(null);

  const [callOpen, setCallOpen] = useState(false);
  const [callForm] = Form.useForm<CallFormValues>();

  const [arriveTarget, setArriveTarget] = useState<OncallEvent | null>(null);
  const [arriveForm] = Form.useForm<ArriveFormValues>();
  const arriveBackfill = Boolean(Form.useWatch("backfill", arriveForm));

  const [handoverTarget, setHandoverTarget] = useState<OncallEvent | null>(null);
  const [handoverForm] = Form.useForm<HandoverFormValues>();
  const handoverBackfill = Boolean(Form.useWatch("backfill", handoverForm));

  const [cancelTarget, setCancelTarget] = useState<OncallEvent | null>(null);
  const [cancelForm] = Form.useForm<CancelFormValues>();

  const scopeKey = `${tier}:${scopeLevel}:${scopeId ?? ""}:${statusFilter ?? ""}`;
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const isSameActiveScope = (originKey: string) =>
    mountedRef.current && scopeKeyRef.current === originKey;

  const handleApiError = (err: unknown) => {
    const structured = formatConflictNotice(err);
    if (structured) setAlertError(structured);
    message.error(errorText(err));
  };

  const openCallModal = () => {
    setAlertError(null);
    const first = publishedSchedules[0];
    callForm.setFieldsValue({
      schedule_id: first?.id ?? "",
      called_at: first
        ? dayjs(first.shift_start_at).add(30, "minute").format("YYYY-MM-DD HH:mm")
        : dayjs().format("YYYY-MM-DD HH:mm"),
      call_reason: "",
    });
    setCallOpen(true);
  };

  const onScheduleSelectChange = (schedId: string) => {
    const found = publishedSchedules.find((s) => s.id === schedId);
    if (found) {
      callForm.setFieldValue(
        "called_at",
        dayjs(found.shift_start_at).add(30, "minute").format("YYYY-MM-DD HH:mm"),
      );
    }
  };

  const handleCreateCall = async (values: CallFormValues) => {
    const sched = publishedSchedules.find((s) => s.id === values.schedule_id);
    if (!sched) {
      message.warning("请选择已发布的听班班次");
      return;
    }
    const originScopeKey = scopeKeyRef.current;
    setBusy(true);
    setAlertError(null);
    try {
      const payload =
        sched.source_kind === "tiered_oncall_schedule"
          ? {
              source_kind: "tiered_oncall_schedule",
              source_schedule_entry_id: sched.source_schedule_entry_id ?? sched.id,
              called_at: toShanghaiIso(values.called_at),
              call_reason: values.call_reason.trim(),
            }
          : {
              source_kind: "ward_roster_assignment",
              source_ward_id: sched.source_ward_id,
              source_period_id: sched.source_period_id,
              source_roster_version: sched.source_roster_version,
              source_assignment_id: sched.source_assignment_id,
              called_at: toShanghaiIso(values.called_at),
              call_reason: values.call_reason.trim(),
            };
      await api.post<OncallEvent>("/oncall/events", payload);
      message.success("已发起听班呼叫并发送私发通知");
      notifyInboxChanged();
      if (isSameActiveScope(originScopeKey)) {
        setCallOpen(false);
        await onReload();
      }
    } catch (err) {
      handleApiError(err);
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const openArriveModal = (ev: OncallEvent) => {
    setAlertError(null);
    setArriveTarget(ev);
    arriveForm.setFieldsValue({
      backfill: false,
      arrived_at: "",
      arrival_note: "",
    });
  };

  const handleArrive = async (values: ArriveFormValues) => {
    if (!arriveTarget) return;
    const originScopeKey = scopeKeyRef.current;
    setBusy(true);
    setAlertError(null);
    try {
      const customTime =
        canManage && values.backfill && values.arrived_at?.trim()
          ? toShanghaiIso(values.arrived_at)
          : null;
      await api.post<OncallEvent>(`/oncall/events/${arriveTarget.id}/arrive`, {
        arrived_at: customTime,
        arrival_note: values.arrival_note?.trim() || null,
        expected_version: arriveTarget.version,
      });
      message.success("签到到岗已记录");
      notifyInboxChanged();
      if (isSameActiveScope(originScopeKey)) {
        setArriveTarget(null);
        await onReload();
      }
    } catch (err) {
      handleApiError(err);
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const openHandoverModal = (ev: OncallEvent) => {
    setAlertError(null);
    setHandoverTarget(ev);
    handoverForm.setFieldsValue({
      backfill: false,
      handed_over_at: "",
      handover_note: "",
    });
  };

  const handleHandover = async (values: HandoverFormValues) => {
    if (!handoverTarget) return;
    const originScopeKey = scopeKeyRef.current;
    setBusy(true);
    setAlertError(null);
    try {
      const customTime =
        canManage && values.backfill && values.handed_over_at?.trim()
          ? toShanghaiIso(values.handed_over_at)
          : null;
      const updated = await api.post<OncallEvent>(`/oncall/events/${handoverTarget.id}/handover`, {
        handed_over_at: customTime,
        handover_note: values.handover_note?.trim() || null,
        expected_version: handoverTarget.version,
      });
      message.success(`交接完成，实到 ${updated.actual_on_duty_minutes ?? 0} 分钟`);
      notifyInboxChanged();
      if (isSameActiveScope(originScopeKey)) {
        setHandoverTarget(null);
        await onReload();
      }
    } catch (err) {
      handleApiError(err);
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const openCancelModal = (ev: OncallEvent) => {
    setAlertError(null);
    setCancelTarget(ev);
    cancelForm.setFieldsValue({ cancel_reason: "" });
  };

  const handleCancel = async (values: CancelFormValues) => {
    if (!cancelTarget) return;
    const originScopeKey = scopeKeyRef.current;
    setBusy(true);
    setAlertError(null);
    try {
      await api.post<OncallEvent>(`/oncall/events/${cancelTarget.id}/cancel`, {
        cancel_reason: values.cancel_reason.trim(),
        expected_version: cancelTarget.version,
      });
      message.success("已取消该听班呼叫");
      if (isSameActiveScope(originScopeKey)) {
        setCancelTarget(null);
        await onReload();
      }
    } catch (err) {
      handleApiError(err);
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleExport = async () => {
    const params = new URLSearchParams();
    if (isNurse) {
      params.set("mine_only", "true");
    } else {
      params.set("tier", tier);
      params.set("scope_level", scopeLevel);
      if (scopeId) params.set("scope_id", scopeId);
    }
    if (statusFilter) params.set("status", statusFilter);
    setBusy(true);
    try {
      await download(`/oncall/events/export.xlsx?${params.toString()}`, "oncall-event-ledger.xlsx");
      message.success("事件台账 Excel 已导出");
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const canOperateEvent = (ev: OncallEvent): boolean =>
    canManage || (isNurse && myStaffId !== null && ev.staff_id === myStaffId);

  return (
    <div data-testid="oncall-events-tab">
      {alertError && (
        <Alert
          type="error"
          showIcon
          closable
          onClose={() => setAlertError(null)}
          className="mb"
          title={alertError.title}
          description={alertError.description}
          data-testid="oncall-error-alert"
        />
      )}

      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: 8,
          marginBottom: 12,
        }}
      >
        <Space wrap>
          <Select
            allowClear
            style={{ width: 150 }}
            placeholder="按状态筛选"
            value={statusFilter}
            onChange={(v) => onStatusFilterChange(v)}
            options={(["called", "arrived", "handed_over", "cancelled"] as OncallEventStatus[]).map(
              (st) => ({ value: st, label: ONCALL_EVENT_STATUS_TEXT[st] }),
            )}
            aria-label="事件状态筛选"
            data-testid="oncall-status-filter"
          />
          <Button icon={<ReloadOutlined />} onClick={() => void onReload()} loading={loading}>
            刷新
          </Button>
        </Space>

        <Space wrap>
          {canManage && (
            <Button
              type="primary"
              icon={<PhoneOutlined />}
              disabled={publishedSchedules.length === 0}
              onClick={openCallModal}
              data-testid="oncall-call-btn"
            >
              发起呼叫
            </Button>
          )}
          <Button
            icon={<DownloadOutlined />}
            loading={busy}
            onClick={() => void handleExport()}
            data-testid="oncall-export-btn"
          >
            导出 Excel
          </Button>
        </Space>
      </div>

      <Table<OncallEvent>
        rowKey="id"
        size="small"
        loading={loading}
        dataSource={events}
        pagination={{ pageSize: 20, hideOnSinglePage: true }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无听班呼叫事件" /> }}
        columns={[
          {
            title: "级别 / 范围",
            key: "tier",
            width: 150,
            render: (_, rec) => (
              <div>
                <Tag color="blue">{ONCALL_TIER_TEXT[rec.tier] ?? rec.tier}</Tag>
                <Typography.Text type="secondary" style={{ display: "block", fontSize: 12 }}>
                  {rec.scope_name}
                </Typography.Text>
              </div>
            ),
          },
          { title: "归属日", dataIndex: "duty_date", width: 105 },
          {
            title: "值班护士",
            key: "staff",
            width: 140,
            render: (_, rec) => (
              <span>
                <strong>{rec.staff_name}</strong>（{rec.staff_code}）
              </span>
            ),
          },
          {
            title: "状态",
            dataIndex: "status",
            width: 90,
            render: (st: OncallEventStatus) => (
              <Tag color={EVENT_STATUS_COLOR[st]}>{ONCALL_EVENT_STATUS_TEXT[st] ?? st}</Tag>
            ),
          },
          {
            title: "呼叫 / 到岗 / 交接时间轴",
            key: "timeline",
            render: (_, rec) => (
              <div style={{ fontSize: 12 }}>
                <div>
                  呼叫：{fmtIso(rec.called_at)}
                  {rec.call_reason ? `（${rec.call_reason}）` : ""}
                </div>
                {rec.arrived_at && (
                  <div>
                    到岗：{fmtIso(rec.arrived_at)}
                    {rec.arrival_note ? `（${rec.arrival_note}）` : ""}
                  </div>
                )}
                {rec.handed_over_at && (
                  <div>
                    交接：{fmtIso(rec.handed_over_at)}
                    {rec.handover_note ? `（${rec.handover_note}）` : ""}
                  </div>
                )}
                {rec.cancelled_at && (
                  <div>
                    取消：{fmtIso(rec.cancelled_at)}
                    {rec.cancel_reason ? `（${rec.cancel_reason}）` : ""}
                  </div>
                )}
              </div>
            ),
          },
          {
            title: "实到分钟",
            dataIndex: "actual_on_duty_minutes",
            width: 100,
            render: (mins: number | null) =>
              mins !== null ? <Tag color="green">{mins} 分钟</Tag> : "—",
          },
          {
            title: "操作",
            key: "actions",
            width: 190,
            render: (_, rec) => (
              <Space size={4} wrap>
                {rec.status === "called" && canOperateEvent(rec) && (
                  <Button
                    size="small"
                    type="primary"
                    icon={<LoginOutlined />}
                    onClick={() => openArriveModal(rec)}
                    data-testid={`event-arrive-btn-${rec.id}`}
                  >
                    签到到岗
                  </Button>
                )}
                {rec.status === "arrived" && canOperateEvent(rec) && (
                  <Button
                    size="small"
                    type="primary"
                    icon={<CheckCircleOutlined />}
                    onClick={() => openHandoverModal(rec)}
                    data-testid={`event-handover-btn-${rec.id}`}
                  >
                    完成交接
                  </Button>
                )}
                {rec.status === "called" && canManage && (
                  <Button
                    size="small"
                    danger
                    icon={<CloseCircleOutlined />}
                    onClick={() => openCancelModal(rec)}
                    data-testid={`event-cancel-btn-${rec.id}`}
                  >
                    取消
                  </Button>
                )}
              </Space>
            ),
          },
        ]}
      />

      <Modal
        open={callOpen}
        title="发起听班呼叫"
        onCancel={() => setCallOpen(false)}
        onOk={() => callForm.submit()}
        okText="确认呼叫"
        cancelText="取消"
        confirmLoading={busy}
        destroyOnHidden
      >
        <div data-testid="oncall-call-modal">
          <Form form={callForm} layout="vertical" onFinish={(v) => void handleCreateCall(v)}>
            <Form.Item
              name="schedule_id"
              label="已发布听班班次"
              rules={[{ required: true, message: "请选择已发布听班班次" }]}
            >
              <Select
                onChange={onScheduleSelectChange}
                options={publishedSchedules.map((s) => ({
                  value: s.id,
                  label: `${s.duty_date} · ${s.staff_name}（${s.shift_code} · ${fmtIso(s.shift_start_at)}~${fmtIso(s.shift_end_at)}）`,
                }))}
                data-testid="call-schedule-select"
              />
            </Form.Item>
            <Form.Item
              name="called_at"
              label="呼叫时刻（YYYY-MM-DD HH:mm）"
              rules={[{ required: true, message: "请输入呼叫时刻" }]}
            >
              <Input placeholder="2026-12-14 23:30" data-testid="call-at-input" />
            </Form.Item>
            <Form.Item
              name="call_reason"
              label="呼叫原因"
              rules={[{ required: true, message: "请填写呼叫原因" }]}
            >
              <Input placeholder="例如：夜间急诊手术增援" data-testid="call-reason-input" />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Modal
        open={arriveTarget !== null}
        title="听班签到到岗"
        onCancel={() => setArriveTarget(null)}
        onOk={() => arriveForm.submit()}
        okText="确认签到"
        cancelText="取消"
        confirmLoading={busy}
        destroyOnHidden
      >
        <div data-testid="oncall-arrive-modal">
          <Form form={arriveForm} layout="vertical" onFinish={(v) => void handleArrive(v)}>
            {!arriveBackfill && (
              <Alert
                type="info"
                showIcon
                className="mb"
                title="实时登记：默认按服务端当前时间记录到岗，不预填时间"
                data-testid="arrive-realtime-hint"
              />
            )}
            {canManage && (
              <Form.Item name="backfill" valuePropName="checked" style={{ marginBottom: 12 }}>
                <Checkbox data-testid="arrive-backfill-checkbox">
                  补录历史时间（Backfill）
                </Checkbox>
              </Form.Item>
            )}
            {canManage && arriveBackfill && (
              <Form.Item
                name="arrived_at"
                label="补录到岗时刻（YYYY-MM-DD HH:mm）"
                rules={[{ required: true, message: "请输入补录到岗时刻" }]}
              >
                <Input placeholder="YYYY-MM-DD HH:mm" data-testid="arrive-at-input" />
              </Form.Item>
            )}
            <Form.Item name="arrival_note" label="签到备注">
              <Input placeholder="可选备注" data-testid="arrive-note-input" />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Modal
        open={handoverTarget !== null}
        title="完成听班交接"
        onCancel={() => setHandoverTarget(null)}
        onOk={() => handoverForm.submit()}
        okText="确认交接"
        cancelText="取消"
        confirmLoading={busy}
        destroyOnHidden
      >
        <div data-testid="oncall-handover-modal">
          <Form form={handoverForm} layout="vertical" onFinish={(v) => void handleHandover(v)}>
            {!handoverBackfill && (
              <Alert
                type="info"
                showIcon
                className="mb"
                title="实时登记：默认按服务端当前时间记录交接，不预填时间"
                data-testid="handover-realtime-hint"
              />
            )}
            {canManage && (
              <Form.Item name="backfill" valuePropName="checked" style={{ marginBottom: 12 }}>
                <Checkbox data-testid="handover-backfill-checkbox">
                  补录历史时间（Backfill）
                </Checkbox>
              </Form.Item>
            )}
            {canManage && handoverBackfill && (
              <Form.Item
                name="handed_over_at"
                label="补录交接时刻（YYYY-MM-DD HH:mm）"
                rules={[{ required: true, message: "请输入补录交接时刻" }]}
              >
                <Input placeholder="YYYY-MM-DD HH:mm" data-testid="handover-at-input" />
              </Form.Item>
            )}
            <Form.Item name="handover_note" label="交接备注">
              <Input placeholder="可选交接说明" data-testid="handover-note-input" />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Modal
        open={cancelTarget !== null}
        title="取消听班呼叫"
        onCancel={() => setCancelTarget(null)}
        onOk={() => cancelForm.submit()}
        okText="确认取消"
        cancelText="返回"
        confirmLoading={busy}
        destroyOnHidden
      >
        <div data-testid="oncall-cancel-modal">
          <Form form={cancelForm} layout="vertical" onFinish={(v) => void handleCancel(v)}>
            <Form.Item
              name="cancel_reason"
              label="取消原因"
              rules={[{ required: true, message: "请填写取消原因" }]}
            >
              <Input placeholder="例如：病区人力已缓解，无需到岗" />
            </Form.Item>
          </Form>
        </div>
      </Modal>
    </div>
  );
}
