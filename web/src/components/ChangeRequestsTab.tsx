// 5-type schedule change requests tab (S35 AC-02, AC-07).

import { PlusOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  DatePicker,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import dayjs from "dayjs";
import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type {
  ChangeRequestStatus,
  ChangeRequestType,
  OpenShiftSlot,
  OvertimeCompMode,
  Period,
  ScheduleChangeRequest,
  ShiftType,
  Staff,
} from "../api/types";
import {
  CHANGE_REQUEST_STATUS_TEXT,
  CHANGE_REQUEST_TYPE_TEXT,
  ONCALL_SLOT_TEXT,
  OPEN_SHIFT_SLOT_TEXT,
  OVERTIME_COMP_MODE_TEXT,
} from "../labels";
import { errorText } from "../useLoad";
import { notifyInboxChanged } from "./NotificationBell";

interface Props {
  wardId: string;
  period: Period;
  staff: Staff[];
  shifts: ShiftType[];
  canWrite: boolean;
  isNurse: boolean;
  myStaffId: string | null;
}

interface CreateFormValues {
  request_type: ChangeRequestType;
  requester_staff_id?: string;
  target_staff_id?: string;
  target_date: Dayjs;
  target_date_b?: Dayjs;
  shift_code?: string;
  slot?: OpenShiftSlot;
  delta_minutes?: number;
  comp_mode?: OvertimeCompMode;
  note?: string;
}

const STATUS_COLOR: Record<ChangeRequestStatus, string> = {
  pending: "gold",
  approved: "green",
  rejected: "red",
  withdrawn: "default",
};

function payloadSummary(r: ScheduleChangeRequest): string {
  const p = r.payload ?? {};
  switch (r.request_type) {
    case "roster_change":
      return `调整为 ${String(p.shift_code ?? "—")}`;
    case "overtime_comp": {
      const mode = OVERTIME_COMP_MODE_TEXT[p.comp_mode as OvertimeCompMode] ?? String(p.comp_mode ?? "");
      const mins = Number(p.delta_minutes ?? 0);
      return `${mode} ${mins > 0 ? `+${mins}` : mins} 分钟`;
    }
    case "shift_swap": {
      const peer = r.target_staff_name ? `与 ${r.target_staff_name} 换班` : "换班";
      const dateB = p.target_date_b ? `（对方日期 ${String(p.target_date_b)}）` : "";
      return `${peer}${dateB}`;
    }
    case "oncall_swap": {
      const slot = OPEN_SHIFT_SLOT_TEXT[p.slot as OpenShiftSlot] ?? String(p.slot ?? "");
      const peer = r.target_staff_name ? `与 ${r.target_staff_name}` : "";
      return `${slot}调换 ${peer}`.trim();
    }
    case "standalone_oncall": {
      const slot = OPEN_SHIFT_SLOT_TEXT[p.slot as OpenShiftSlot] ?? String(p.slot ?? "");
      return `独立值班 ${String(p.shift_code ?? "")}（${slot}）`;
    }
    default:
      return "—";
  }
}

export function ChangeRequestsTab({
  wardId,
  period,
  staff,
  shifts,
  canWrite,
  isNurse,
  myStaffId,
}: Props) {
  const { message } = App.useApp();
  const [items, setItems] = useState<ScheduleChangeRequest[]>([]);
  const [loading, setLoading] = useState(false);
  const [filterType, setFilterType] = useState<string | undefined>(undefined);
  const [filterStatus, setFilterStatus] = useState<string | undefined>(undefined);
  const [actionError, setActionError] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm<CreateFormValues>();
  const reqType = Form.useWatch("request_type", form) ?? "roster_change";

  const [rejectTarget, setRejectTarget] = useState<ScheduleChangeRequest | null>(null);
  const [rejectNote, setRejectNote] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams();
      if (filterType) qs.set("request_type", filterType);
      if (filterStatus) qs.set("status", filterStatus);
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      const data = await api.get<ScheduleChangeRequest[]>(
        `/wards/${wardId}/periods/${period.id}/change-requests${suffix}`,
      );
      setItems(data);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [wardId, period.id, filterType, filterStatus, message]);

  useEffect(() => {
    void load();
  }, [load]);

  const openCreate = () => {
    setActionError(null);
    form.resetFields();
    form.setFieldsValue({
      request_type: "roster_change",
      requester_staff_id: isNurse ? (myStaffId ?? undefined) : undefined,
      target_date: dayjs(period.start_date),
      slot: "standby",
      comp_mode: "overtime",
      delta_minutes: 60,
    });
    setCreateOpen(true);
  };

  const handleCreate = async (v: CreateFormValues) => {
    setSubmitting(true);
    setActionError(null);
    try {
      const payload: Record<string, unknown> = {};
      if (v.request_type === "roster_change") {
        payload.shift_code = v.shift_code;
      } else if (v.request_type === "overtime_comp") {
        payload.delta_minutes = v.delta_minutes;
        payload.comp_mode = v.comp_mode ?? "overtime";
      } else if (v.request_type === "shift_swap") {
        if (v.target_date_b) payload.target_date_b = v.target_date_b.format("YYYY-MM-DD");
      } else if (v.request_type === "oncall_swap") {
        payload.slot = v.slot ?? "standby";
      } else if (v.request_type === "standalone_oncall") {
        payload.shift_code = v.shift_code;
        payload.slot = v.slot ?? "standby";
      }

      await api.post(`/wards/${wardId}/periods/${period.id}/change-requests`, {
        request_type: v.request_type,
        ...(isNurse ? {} : { requester_staff_id: v.requester_staff_id }),
        ...(v.request_type === "shift_swap" || v.request_type === "oncall_swap"
          ? { target_staff_id: v.target_staff_id }
          : {}),
        target_date: v.target_date.format("YYYY-MM-DD"),
        payload,
        note: v.note?.trim() || null,
      });
      message.success("已提交班表变更申请");
      setCreateOpen(false);
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const handleWithdraw = async (r: ScheduleChangeRequest) => {
    setBusyId(r.id);
    setActionError(null);
    try {
      await api.post(`/wards/${wardId}/periods/${period.id}/change-requests/${r.id}/withdraw`, {
        expected_version: r.version,
      });
      message.success("已撤回申请");
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const handleApprove = async (r: ScheduleChangeRequest) => {
    setBusyId(r.id);
    setActionError(null);
    try {
      await api.post(`/wards/${wardId}/periods/${period.id}/change-requests/${r.id}/approve`, {
        expected_version: r.version,
      });
      message.success("审批已通过并生效");
      notifyInboxChanged();
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const handleReject = async () => {
    if (!rejectTarget) return;
    if (!rejectNote.trim()) {
      message.warning("请填写驳回原因");
      return;
    }
    setBusyId(rejectTarget.id);
    setActionError(null);
    try {
      await api.post(
        `/wards/${wardId}/periods/${period.id}/change-requests/${rejectTarget.id}/reject`,
        {
          expected_version: rejectTarget.version,
          note: rejectNote.trim(),
        },
      );
      message.success("已驳回申请");
      setRejectTarget(null);
      setRejectNote("");
      notifyInboxChanged();
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const canCreate = canWrite || (isNurse && Boolean(myStaffId));
  const activeShifts = shifts.filter((s) => !s.archived);
  const activeStaff = staff.filter((s) => !s.archived);

  return (
    <div data-testid="change-requests-tab">
      <div className="toolbar">
        <Select
          allowClear
          placeholder="申请类型"
          style={{ width: 140 }}
          value={filterType}
          onChange={setFilterType}
          options={Object.entries(CHANGE_REQUEST_TYPE_TEXT).map(([value, label]) => ({
            value,
            label,
          }))}
          aria-label="筛选申请类型"
        />
        <Select
          allowClear
          placeholder="审批状态"
          style={{ width: 120 }}
          value={filterStatus}
          onChange={setFilterStatus}
          options={Object.entries(CHANGE_REQUEST_STATUS_TEXT).map(([value, label]) => ({
            value,
            label,
          }))}
          aria-label="筛选审批状态"
        />
        <Button onClick={() => void load()}>刷新</Button>
        {canCreate && (
          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={openCreate}
            disabled={period.roster_version < 1}
            data-testid="new-change-request-btn"
          >
            发起变更申请
          </Button>
        )}
        {period.roster_version < 1 && (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            当前周期尚未生成班表，生成后可发起变更申请
          </Typography.Text>
        )}
      </div>

      {actionError && (
        <Alert
          type="error"
          showIcon
          closable
          onClose={() => setActionError(null)}
          className="mb"
          title={actionError}
          data-testid="change-request-error"
        />
      )}

      <Table
        size="small"
        rowKey="id"
        loading={loading}
        scroll={{ x: true }}
        dataSource={items}
        columns={[
          {
            title: "申请类型",
            dataIndex: "request_type",
            render: (t: ChangeRequestType) => (
              <Tag color="geekblue">{CHANGE_REQUEST_TYPE_TEXT[t] ?? t}</Tag>
            ),
          },
          {
            title: "申请人",
            render: (_, r) => `${r.requester_staff_name}（${r.requester_staff_code}）`,
          },
          { title: "目标日期", dataIndex: "target_date" },
          {
            title: "变更内容",
            render: (_, r) => (
              <div>
                <div>{payloadSummary(r)}</div>
                {r.note && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    备注：{r.note}
                  </Typography.Text>
                )}
              </div>
            ),
          },
          {
            title: "基准版本",
            render: (_, r) =>
              r.applied_roster_version
                ? `v${r.base_roster_version} → v${r.applied_roster_version}`
                : `v${r.base_roster_version}`,
          },
          {
            title: "状态",
            dataIndex: "status",
            render: (s: ChangeRequestStatus, r) => (
              <Space direction="vertical" size={2}>
                <Tag color={STATUS_COLOR[s]}>{CHANGE_REQUEST_STATUS_TEXT[s] ?? s}</Tag>
                {r.decision_note && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {r.decision_note}
                  </Typography.Text>
                )}
              </Space>
            ),
          },
          {
            title: "操作",
            render: (_, r) => {
              if (r.status !== "pending") return "—";
              const canWithdraw = canWrite || (isNurse && r.requester_staff_id === myStaffId);
              return (
                <Space size={4}>
                  {canWrite && (
                    <>
                      <Button
                        size="small"
                        type="primary"
                        loading={busyId === r.id}
                        onClick={() => void handleApprove(r)}
                        data-testid="change-req-approve"
                      >
                        通过
                      </Button>
                      <Button
                        size="small"
                        danger
                        loading={busyId === r.id}
                        onClick={() => {
                          setRejectTarget(r);
                          setRejectNote("");
                        }}
                        data-testid="change-req-reject"
                      >
                        驳回
                      </Button>
                    </>
                  )}
                  {canWithdraw && (
                    <Button
                      size="small"
                      loading={busyId === r.id}
                      onClick={() => void handleWithdraw(r)}
                      data-testid="change-req-withdraw"
                    >
                      撤回
                    </Button>
                  )}
                </Space>
              );
            },
          },
        ]}
      />

      <Modal
        open={createOpen}
        title="发起班表变更申请"
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        okText="提交申请"
        confirmLoading={submitting}
      >
        <Form form={form} layout="vertical" onFinish={handleCreate}>
          <Form.Item name="request_type" label="申请类型" rules={[{ required: true }]}>
            <Select
              options={Object.entries(CHANGE_REQUEST_TYPE_TEXT).map(([value, label]) => ({
                value,
                label,
              }))}
            />
          </Form.Item>
          {!isNurse && (
            <Form.Item
              name="requester_staff_id"
              label="申请人"
              rules={[{ required: true, message: "请选择申请人" }]}
            >
              <Select
                showSearch
                optionFilterProp="label"
                options={activeStaff.map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))}
              />
            </Form.Item>
          )}
          <Form.Item
            name="target_date"
            label="目标日期"
            rules={[{ required: true, message: "请选择目标日期" }]}
          >
            <DatePicker style={{ width: "100%" }} />
          </Form.Item>

          {(reqType === "roster_change" || reqType === "standalone_oncall") && (
            <Form.Item
              name="shift_code"
              label="目标班次"
              rules={[{ required: true, message: "请选择班次" }]}
            >
              <Select
                options={activeShifts.map((s) => ({
                  value: s.code,
                  label: `${s.display_name}（${s.code}）`,
                }))}
              />
            </Form.Item>
          )}

          {reqType === "standalone_oncall" && (
            <Form.Item name="slot" label="值班槽位" rules={[{ required: true }]}>
              <Select
                options={Object.entries(OPEN_SHIFT_SLOT_TEXT).map(([value, label]) => ({
                  value,
                  label,
                }))}
              />
            </Form.Item>
          )}

          {(reqType === "shift_swap" || reqType === "oncall_swap") && (
            <Form.Item
              name="target_staff_id"
              label="换班对象"
              rules={[{ required: true, message: "请选择换班对象" }]}
            >
              <Select
                showSearch
                optionFilterProp="label"
                options={activeStaff.map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))}
              />
            </Form.Item>
          )}

          {reqType === "shift_swap" && (
            <Form.Item name="target_date_b" label="对方班次日期（可选，默认同日）">
              <DatePicker style={{ width: "100%" }} />
            </Form.Item>
          )}

          {reqType === "oncall_swap" && (
            <Form.Item name="slot" label="调换槽位" rules={[{ required: true }]}>
              <Select
                options={Object.entries(ONCALL_SLOT_TEXT).map(([value, label]) => ({
                  value,
                  label,
                }))}
              />
            </Form.Item>
          )}

          {reqType === "overtime_comp" && (
            <Space style={{ width: "100%" }} align="start">
              <Form.Item name="comp_mode" label="类型" rules={[{ required: true }]}>
                <Select
                  style={{ width: 140 }}
                  options={Object.entries(OVERTIME_COMP_MODE_TEXT).map(([value, label]) => ({
                    value,
                    label,
                  }))}
                />
              </Form.Item>
              <Form.Item
                name="delta_minutes"
                label="时长（分钟，非 0）"
                rules={[{ required: true, message: "请输入时长" }]}
              >
                <InputNumber min={-720} max={720} step={30} style={{ width: 180 }} />
              </Form.Item>
            </Space>
          )}

          <Form.Item name="note" label="申请说明（可选）">
            <Input.TextArea rows={2} maxLength={300} placeholder="简要说明变更需求" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={Boolean(rejectTarget)}
        title="驳回班表变更申请"
        onCancel={() => setRejectTarget(null)}
        onOk={() => void handleReject()}
        okText="确认驳回"
        okButtonProps={{ danger: true }}
        confirmLoading={Boolean(rejectTarget && busyId === rejectTarget.id)}
      >
        <Input.TextArea
          rows={3}
          maxLength={300}
          placeholder="请填写驳回原因（必填）"
          value={rejectNote}
          onChange={(e) => setRejectNote(e.target.value)}
          data-testid="change-req-reject-note"
        />
      </Modal>
    </div>
  );
}
