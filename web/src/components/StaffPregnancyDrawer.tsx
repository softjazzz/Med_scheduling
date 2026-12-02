// Pregnancy / lactation restriction drawer (S42 AC-03).
// Write operations (register & early terminate) are strictly head_nurse only;
// dept_head_nurse, nursing_dept, and self nurse are strictly read-only.

import { ReloadOutlined } from "@ant-design/icons";
import { Alert, App, Button, DatePicker, Drawer, Empty, Form, Input, Radio, Space, Spin, Tag } from "antd";
import type { Dayjs } from "dayjs";
import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type { PregnancyRecord, PregnancyStatusType, StaffDetail } from "../api/s42aTypes";
import {
  formatConflictMessage,
  PREGNANCY_RESTRICTION_LABELS,
  PREGNANCY_STATE_META,
  PREGNANCY_STATUS_TEXT,
} from "./staffAdminHelpers";

interface RegisterFormValues {
  status_type: PregnancyStatusType;
  start_date: Dayjs;
  end_date: Dayjs;
}

export interface StaffPregnancyDrawerProps {
  open: boolean;
  wardId: string;
  staff: StaffDetail | null;
  canManage: boolean;
  onClose: () => void;
  onChanged: () => Promise<void> | void;
}

export function StaffPregnancyDrawer({
  open,
  wardId,
  staff,
  canManage,
  onClose,
  onChanged,
}: StaffPregnancyDrawerProps) {
  const { message } = App.useApp();
  const [form] = Form.useForm<RegisterFormValues>();
  const [records, setRecords] = useState<PregnancyRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const [terminatingId, setTerminatingId] = useState<string | null>(null);
  const [terminateNote, setTerminateNote] = useState("");
  const [terminatingBusy, setTerminatingBusy] = useState(false);

  const loadRecords = useCallback(async () => {
    if (!open || !staff) return;
    setLoading(true);
    setLoadError(null);
    try {
      const list = await api.get<PregnancyRecord[]>(
        `/wards/${wardId}/staff/${staff.id}/pregnancy-lactation`,
      );
      setRecords(list);
    } catch (err) {
      setLoadError(formatConflictMessage(err));
    } finally {
      setLoading(false);
    }
  }, [open, staff, wardId]);

  useEffect(() => {
    if (!open) {
      setActionError(null);
      setTerminatingId(null);
      setTerminateNote("");
      return;
    }
    form.setFieldsValue({ status_type: "pregnancy" });
    void loadRecords();
  }, [open, loadRecords, form]);

  const activeRecord = records.find((r) => r.effective_state === "active") ?? null;

  const handleRegister = async (values: RegisterFormValues) => {
    if (!staff || !canManage) return;
    setActionError(null);
    setCreating(true);
    try {
      await api.post<PregnancyRecord>(
        `/wards/${wardId}/staff/${staff.id}/pregnancy-lactation`,
        {
          status_type: values.status_type,
          start_date: values.start_date.format("YYYY-MM-DD"),
          end_date: values.end_date.format("YYYY-MM-DD"),
        },
      );
      message.success("已登记孕哺限制记录");
      form.resetFields(["start_date", "end_date"]);
      await loadRecords();
      await onChanged();
    } catch (err) {
      const text = formatConflictMessage(err);
      setActionError(text);
      message.error(text);
    } finally {
      setCreating(false);
    }
  };

  const handleTerminate = async (record: PregnancyRecord) => {
    if (!staff || !canManage) return;
    setActionError(null);
    setTerminatingBusy(true);
    try {
      await api.post<PregnancyRecord>(
        `/wards/${wardId}/staff/${staff.id}/pregnancy-lactation/${record.id}/terminate`,
        {
          expected_version: record.version,
          note: terminateNote.trim() || null,
        },
      );
      message.success("已提前终止孕哺限制");
      setTerminatingId(null);
      setTerminateNote("");
      await loadRecords();
      await onChanged();
    } catch (err) {
      const text = formatConflictMessage(err);
      setActionError(text);
      message.error(text);
    } finally {
      setTerminatingBusy(false);
    }
  };

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={staff ? `孕哺限制：${staff.name}（${staff.code}）` : "孕哺限制"}
      size={560}
      styles={{ wrapper: { maxWidth: "100vw" } }}
      extra={
        <Button
          size="small"
          icon={<ReloadOutlined />}
          onClick={() => void loadRecords()}
          loading={loading}
          aria-label="刷新孕哺记录"
        >
          刷新
        </Button>
      }
    >
      <div data-testid="staff-pregnancy-drawer">
        {!canManage && (
          <Alert
            type="info"
            showIcon
            className="mb"
            data-testid="pregnancy-readonly-banner"
            title="当前为只读视图：仅本病区护士长可登记或提前终止孕哺限制。"
          />
        )}

        {loadError && (
          <Alert type="error" showIcon className="mb" title={loadError} />
        )}

        {actionError && (
          <Alert
            type="error"
            showIcon
            className="mb"
            data-testid="pregnancy-action-error"
            title={actionError}
          />
        )}

        {activeRecord && (
          <div className="staff-pregnancy-active-box" data-testid="pregnancy-active-summary">
            <div className="staff-pregnancy-record-head">
              <Space>
                <Tag color="magenta">{PREGNANCY_STATUS_TEXT[activeRecord.status_type]}</Tag>
                <Tag color={PREGNANCY_STATE_META.active.color}>{PREGNANCY_STATE_META.active.label}</Tag>
              </Space>
              <span className="staff-count-caption">
                {activeRecord.start_date} 至 {activeRecord.end_date}
              </span>
            </div>
            <div className="staff-pregnancy-meta">当前生效的 5 项保护限制：</div>
            <div className="staff-pregnancy-tags">
              {PREGNANCY_RESTRICTION_LABELS.map((item) => (
                <Tag key={item.key} color={activeRecord.restrictions[item.key] ? "blue" : "default"}>
                  {item.label}
                </Tag>
              ))}
            </div>
          </div>
        )}

        {canManage && staff && !staff.archived && (
          <div className="staff-pregnancy-record-card mb" data-testid="pregnancy-create-form">
            <div className="staff-pregnancy-record-head">
              <strong>登记孕期 / 哺乳期限制</strong>
            </div>
            <Form
              form={form}
              layout="vertical"
              initialValues={{ status_type: "pregnancy" }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.target as HTMLElement).closest(".ant-picker")) {
                  e.preventDefault();
                }
              }}
              onFinish={(vals) => void handleRegister(vals)}
            >
              <Form.Item
                label="限制类型"
                name="status_type"
                rules={[{ required: true, message: "请选择类型" }]}
              >
                <Radio.Group
                  data-testid="pregnancy-status-type"
                  options={[
                    { value: "pregnancy", label: "孕期" },
                    { value: "lactation", label: "哺乳期" },
                  ]}
                />
              </Form.Item>
              <div className="staff-form-grid">
                <Form.Item
                  label="开始日期"
                  name="start_date"
                  rules={[{ required: true, message: "请选择开始日期" }]}
                >
                  <DatePicker
                    className="full"
                    format="YYYY-MM-DD"
                    placeholder="YYYY-MM-DD"
                    aria-label="孕哺开始日期"
                    data-testid="pregnancy-start-date"
                  />
                </Form.Item>
                <Form.Item
                  label="结束日期"
                  name="end_date"
                  rules={[{ required: true, message: "请选择结束日期" }]}
                >
                  <DatePicker
                    className="full"
                    format="YYYY-MM-DD"
                    placeholder="YYYY-MM-DD"
                    aria-label="孕哺结束日期"
                    data-testid="pregnancy-end-date"
                  />
                </Form.Item>
              </div>
              <Button
                type="primary"
                htmlType="submit"
                loading={creating}
                data-testid="pregnancy-create-submit"
              >
                登记孕哺限制
              </Button>
            </Form>
          </div>
        )}

        <div data-testid="pregnancy-records-list">
          <div className="staff-pregnancy-record-head">
            <strong>历史与当前记录（{records.length}）</strong>
          </div>
          {loading ? (
            <Spin />
          ) : records.length === 0 ? (
            <Empty description="暂无孕哺限制记录" />
          ) : (
            records.map((rec) => {
              const stateMeta = PREGNANCY_STATE_META[rec.effective_state];
              const isTerminatingThis = terminatingId === rec.id;
              return (
                <div
                  key={rec.id}
                  className="staff-pregnancy-record-card"
                  data-testid={`pregnancy-record-${rec.id}`}
                >
                  <div className="staff-pregnancy-record-head">
                    <Space wrap>
                      <Tag>{PREGNANCY_STATUS_TEXT[rec.status_type]}</Tag>
                      <Tag color={stateMeta.color}>{stateMeta.label}</Tag>
                      <span>
                        {rec.start_date} 至 {rec.end_date}
                      </span>
                    </Space>
                    {canManage && rec.effective_state !== "terminated" && !isTerminatingThis && (
                      <Button
                        size="small"
                        danger
                        data-testid={`pregnancy-terminate-btn-${rec.id}`}
                        onClick={() => {
                          setTerminatingId(rec.id);
                          setTerminateNote("");
                          setActionError(null);
                        }}
                      >
                        提前终止
                      </Button>
                    )}
                  </div>
                  <div className="staff-pregnancy-tags">
                    {PREGNANCY_RESTRICTION_LABELS.map((item) => (
                      <Tag key={item.key}>{item.label}</Tag>
                    ))}
                  </div>
                  <div className="staff-pregnancy-meta">
                    版本 v{rec.version} · 登记于 {rec.created_at.slice(0, 19).replace("T", " ")}
                  </div>
                  {rec.terminated_at && (
                    <div className="staff-pregnancy-meta">
                      已于 {rec.terminated_at.slice(0, 19).replace("T", " ")} 提前终止
                      {rec.termination_note ? `（备注：${rec.termination_note}）` : ""}
                    </div>
                  )}
                  {canManage && isTerminatingThis && (
                    <div className="mt" data-testid="pregnancy-terminate-panel">
                      <Input
                        placeholder="终止备注（可选，最多 200 字）"
                        maxLength={200}
                        value={terminateNote}
                        onChange={(e) => setTerminateNote(e.target.value)}
                        aria-label="终止备注"
                        data-testid="pregnancy-terminate-note"
                        className="mb"
                      />
                      <Space>
                        <Button
                          size="small"
                          type="primary"
                          danger
                          loading={terminatingBusy}
                          data-testid="pregnancy-terminate-confirm"
                          onClick={() => void handleTerminate(rec)}
                        >
                          确认提前终止
                        </Button>
                        <Button
                          size="small"
                          onClick={() => {
                            setTerminatingId(null);
                            setTerminateNote("");
                          }}
                        >
                          取消
                        </Button>
                      </Space>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </div>
    </Drawer>
  );
}
