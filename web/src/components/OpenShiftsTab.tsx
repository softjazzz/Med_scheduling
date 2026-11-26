// 4-state open shift claiming tab (open -> claimed -> approved -> closed) (S35 AC-04, AC-07).

import { PlusOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  DatePicker,
  Form,
  Input,
  Modal,
  Radio,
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
import type { OpenShift, OpenShiftSlot, OpenShiftStatus, Period, ShiftType } from "../api/types";
import { OPEN_SHIFT_SLOT_TEXT, OPEN_SHIFT_STATUS_TEXT } from "../labels";
import { errorText } from "../useLoad";
import { notifyInboxChanged } from "./NotificationBell";

interface Props {
  wardId: string;
  period: Period;
  shifts: ShiftType[];
  canWrite: boolean;
  isNurse: boolean;
  myStaffId: string | null;
}

interface CreateFormValues {
  work_date: Dayjs;
  shift_code: string;
  slot: OpenShiftSlot;
  note?: string;
}

const STATUS_COLOR: Record<OpenShiftStatus, string> = {
  open: "blue",
  claimed: "gold",
  approved: "cyan",
  closed: "default",
};

export function OpenShiftsTab({
  wardId,
  period,
  shifts,
  canWrite,
  isNurse,
  myStaffId,
}: Props) {
  const { message } = App.useApp();
  const [items, setItems] = useState<OpenShift[]>([]);
  const [loading, setLoading] = useState(false);
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [actionError, setActionError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm<CreateFormValues>();

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const qs = statusFilter !== "all" ? `?status=${statusFilter}` : "";
      const data = await api.get<OpenShift[]>(
        `/wards/${wardId}/periods/${period.id}/open-shifts${qs}`,
      );
      setItems(data);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [wardId, period.id, statusFilter, message]);

  useEffect(() => {
    void load();
  }, [load]);

  const openCreate = () => {
    setActionError(null);
    form.resetFields();
    const firstWork = shifts.find((s) => !s.archived && s.state === "work");
    form.setFieldsValue({
      work_date: dayjs(period.start_date),
      shift_code: firstWork?.code,
      slot: "primary",
    });
    setCreateOpen(true);
  };

  const handleCreate = async (v: CreateFormValues) => {
    setSubmitting(true);
    setActionError(null);
    try {
      await api.post(`/wards/${wardId}/periods/${period.id}/open-shifts`, {
        work_date: v.work_date.format("YYYY-MM-DD"),
        shift_code: v.shift_code,
        slot: v.slot,
        note: v.note?.trim() || null,
      });
      message.success("已发布开放班");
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

  const runAction = async (
    item: OpenShift,
    action: "claim" | "withdraw-claim" | "approve" | "close",
    successMsg: string,
    extra: Record<string, unknown> = {},
  ) => {
    setBusyId(item.id);
    setActionError(null);
    try {
      await api.post(`/wards/${wardId}/periods/${period.id}/open-shifts/${item.id}/${action}`, {
        expected_version: item.version,
        ...extra,
      });
      message.success(successMsg);
      if (action === "approve" || action === "close") notifyInboxChanged();
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const activeWorkShifts = shifts.filter((s) => !s.archived && s.state === "work");

  return (
    <div data-testid="open-shifts-tab">
      <div className="toolbar">
        <Radio.Group
          optionType="button"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          options={[
            { value: "all", label: "全部" },
            { value: "open", label: OPEN_SHIFT_STATUS_TEXT.open },
            { value: "claimed", label: OPEN_SHIFT_STATUS_TEXT.claimed },
            { value: "approved", label: OPEN_SHIFT_STATUS_TEXT.approved },
            { value: "closed", label: OPEN_SHIFT_STATUS_TEXT.closed },
          ]}
        />
        <Button onClick={() => void load()}>刷新</Button>
        {canWrite && (
          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={openCreate}
            disabled={period.roster_version < 1}
            data-testid="new-open-shift-btn"
          >
            发布开放班
          </Button>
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
          data-testid="open-shift-error"
        />
      )}

      <Table
        size="small"
        rowKey="id"
        loading={loading}
        scroll={{ x: true }}
        dataSource={items}
        columns={[
          { title: "日期", dataIndex: "work_date" },
          {
            title: "班次与槽位",
            render: (_, r) => (
              <Space size={4}>
                <Tag color="blue">{r.shift_code}</Tag>
                <Tag>{OPEN_SHIFT_SLOT_TEXT[r.slot] ?? r.slot}</Tag>
              </Space>
            ),
          },
          {
            title: "认领人",
            render: (_, r) =>
              r.claimed_by_staff_name
                ? `${r.claimed_by_staff_name}（${r.claimed_by_staff_code}）`
                : "待认领",
          },
          {
            title: "状态",
            dataIndex: "status",
            render: (s: OpenShiftStatus, r) => (
              <Space direction="vertical" size={2}>
                <Tag color={STATUS_COLOR[s]}>{OPEN_SHIFT_STATUS_TEXT[s] ?? s}</Tag>
                {r.applied_roster_version && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    已落盘 v{r.applied_roster_version}
                  </Typography.Text>
                )}
              </Space>
            ),
          },
          {
            title: "说明",
            render: (_, r) => r.note || "—",
          },
          {
            title: "操作",
            render: (_, r) => (
              <Space size={4}>
                {isNurse && r.status === "open" && myStaffId && (
                  <Button
                    size="small"
                    type="primary"
                    loading={busyId === r.id}
                    onClick={() => void runAction(r, "claim", "已认领，等待护士长审批")}
                    data-testid="open-shift-claim"
                  >
                    一键认领
                  </Button>
                )}
                {r.status === "claimed" &&
                  (canWrite || (isNurse && r.claimed_by_staff_id === myStaffId)) && (
                    <Button
                      size="small"
                      loading={busyId === r.id}
                      onClick={() => void runAction(r, "withdraw-claim", "已撤回认领")}
                      data-testid="open-shift-withdraw"
                    >
                      撤回认领
                    </Button>
                  )}
                {canWrite && r.status === "claimed" && (
                  <Button
                    size="small"
                    type="primary"
                    loading={busyId === r.id}
                    onClick={() =>
                      void runAction(r, "approve", "开放班已审批通过并自动关闭", {
                        auto_close: true,
                      })
                    }
                    data-testid="open-shift-approve"
                  >
                    审批生效
                  </Button>
                )}
                {canWrite && (r.status === "open" || r.status === "approved") && (
                  <Button
                    size="small"
                    loading={busyId === r.id}
                    onClick={() =>
                      void runAction(r, "close", "开放班已关闭", { close_reason: "manual_close" })
                    }
                    data-testid="open-shift-close"
                  >
                    关闭
                  </Button>
                )}
              </Space>
            ),
          },
        ]}
      />

      <Modal
        open={createOpen}
        title="发布开放班"
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        okText="发布"
        confirmLoading={submitting}
      >
        <Form form={form} layout="vertical" onFinish={handleCreate}>
          <Form.Item
            name="work_date"
            label="班次日期"
            rules={[{ required: true, message: "请选择日期" }]}
          >
            <DatePicker style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item
            name="shift_code"
            label="空缺班次"
            rules={[{ required: true, message: "请选择班次" }]}
          >
            <Select
              options={activeWorkShifts.map((s) => ({
                value: s.code,
                label: `${s.display_name}（${s.code}）`,
              }))}
            />
          </Form.Item>
          <Form.Item name="slot" label="槽位" rules={[{ required: true }]}>
            <Select
              options={Object.entries(OPEN_SHIFT_SLOT_TEXT).map(([value, label]) => ({
                value,
                label,
              }))}
            />
          </Form.Item>
          <Form.Item name="note" label="备注（可选）">
            <Input.TextArea rows={2} maxLength={300} placeholder="例如：临时缺岗急需补班" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
