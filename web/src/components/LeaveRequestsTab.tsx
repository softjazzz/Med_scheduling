// Nurse self-service leave requests with optional PNG/JPEG/PDF attachment & manager approval (S43 AC-01).

import { DownloadOutlined, PaperClipOutlined, UploadOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  type ButtonProps,
  Card,
  DatePicker,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, download } from "../api/client";
import type { LeaveRequest, LeaveRequestStatus, LeaveRequestType } from "../api/s43aTypes";
import type { Period } from "../api/types";
import { errorText } from "../useLoad";
import { notifyInboxChanged } from "./NotificationBell";
import "./s43a.css";
import {
  ALLOWED_ATTACHMENT_ACCEPT,
  formatFileSize,
  LEAVE_STATUS_COLOR,
  LEAVE_STATUS_TEXT,
  LEAVE_TYPE_TEXT,
  validateLeaveAttachmentFile,
} from "./s43aHelpers";

interface Props {
  wardId: string;
  period: Period;
  canWrite: boolean;
  isManager: boolean;
  isNurse: boolean;
  myStaffId: string | null;
  onApproved?: () => void;
}

interface LeaveFormValues {
  leave_type: LeaveRequestType;
  range: [Dayjs, Dayjs];
  note?: string;
}

export function LeaveRequestsTab({
  wardId,
  period,
  canWrite,
  isManager,
  isNurse,
  myStaffId,
  onApproved,
}: Props) {
  const { message } = App.useApp();
  const [form] = Form.useForm<LeaveFormValues>();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [items, setItems] = useState<LeaveRequest[]>([]);
  const [loading, setLoading] = useState(false);
  const [filterStatus, setFilterStatus] = useState<LeaveRequestStatus | undefined>(undefined);
  const [actionError, setActionError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [approveTarget, setApproveTarget] = useState<LeaveRequest | null>(null);
  const [approveNote, setApproveNote] = useState("");
  const [rejectTarget, setRejectTarget] = useState<LeaveRequest | null>(null);
  const [rejectNote, setRejectNote] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const qs = filterStatus ? `?status=${encodeURIComponent(filterStatus)}` : "";
      const data = await api.get<LeaveRequest[]>(
        `/wards/${wardId}/periods/${period.id}/leave-requests${qs}`,
      );
      setItems(data);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [wardId, period.id, filterStatus, message]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleFileChange = (file: File | null) => {
    setActionError(null);
    if (!file) {
      setSelectedFile(null);
      return;
    }
    const verdict = validateLeaveAttachmentFile(file);
    if (!verdict.valid) {
      setSelectedFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      setActionError(verdict.message);
      message.error(verdict.message);
      return;
    }
    setSelectedFile(file);
  };

  const handleCreate = async (v: LeaveFormValues) => {
    setSubmitting(true);
    setActionError(null);
    try {
      const startDate = v.range[0].format("YYYY-MM-DD");
      const endDate = v.range[1].format("YYYY-MM-DD");
      const cleanNote = v.note?.trim() || "";

      if (selectedFile) {
        const fd = new FormData();
        fd.append("leave_type", v.leave_type);
        fd.append("start_date", startDate);
        fd.append("end_date", endDate);
        if (cleanNote) fd.append("note", cleanNote);
        fd.append("attachment", selectedFile);
        await api.upload<LeaveRequest>(
          `/wards/${wardId}/periods/${period.id}/leave-requests`,
          fd,
          true,
        );
      } else {
        await api.post<LeaveRequest>(`/wards/${wardId}/periods/${period.id}/leave-requests`, {
          leave_type: v.leave_type,
          start_date: startDate,
          end_date: endDate,
          note: cleanNote || null,
        });
      }

      message.success("请假申请已提交，等待审批");
      form.resetFields(["range", "note"]);
      setSelectedFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const handleWithdraw = async (r: LeaveRequest) => {
    setBusyId(r.id);
    setActionError(null);
    try {
      await api.post(`/wards/${wardId}/periods/${period.id}/leave-requests/${r.id}/withdraw`, {
        expected_version: r.version,
      });
      message.success("请假申请已撤回");
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const handleApprove = async () => {
    if (!approveTarget) return;
    setBusyId(approveTarget.id);
    setActionError(null);
    try {
      await api.post(
        `/wards/${wardId}/periods/${period.id}/leave-requests/${approveTarget.id}/approve`,
        {
          expected_version: approveTarget.version,
          note: approveNote.trim() || null,
        },
      );
      message.success("请假已批准并写入排班请假记录");
      setApproveTarget(null);
      setApproveNote("");
      notifyInboxChanged();
      onApproved?.();
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
      setApproveTarget(null);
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
        `/wards/${wardId}/periods/${period.id}/leave-requests/${rejectTarget.id}/reject`,
        {
          expected_version: rejectTarget.version,
          note: rejectNote.trim(),
        },
      );
      message.success("已驳回请假申请");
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

  const handleDownloadAttachment = async (r: LeaveRequest) => {
    setBusyId(r.id);
    try {
      await download(
        `/wards/${wardId}/periods/${period.id}/leave-requests/${r.id}/attachment`,
        r.attachment_filename || "attachment",
        { preferServerFilename: true },
      );
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusyId(null);
    }
  };

  const canApprove = canWrite && isManager;
  const canDownloadAttachments = isManager || isNurse;

  return (
    <div data-testid="leave-requests-tab">
      {isNurse && !myStaffId && (
        <Alert
          type="info"
          showIcon
          className="mb"
          title="请先在「请假与意愿」页签完成本人实名绑定，绑定后即可自助提交请假申请与证明附件。"
        />
      )}

      {isNurse && myStaffId && (
        <Card
          size="small"
          title="自助提交请假申请"
          className="mb"
          data-testid="nurse-leave-request-card"
        >
          <Form
            form={form}
            layout="vertical"
            initialValues={{ leave_type: "annual" }}
            onFinish={(v) => void handleCreate(v)}
          >
            <div className="s43a-leave-form-grid">
              <Form.Item
                name="leave_type"
                label="请假类型"
                rules={[{ required: true, message: "请选择请假类型" }]}
                style={{ minWidth: 150, marginBottom: 8 }}
              >
                <Select
                  options={Object.entries(LEAVE_TYPE_TEXT).map(([value, label]) => ({
                    value,
                    label,
                  }))}
                  aria-label="请假类型"
                  data-testid="leave-type-select"
                />
              </Form.Item>
              <Form.Item
                name="range"
                label="请假日期"
                rules={[{ required: true, message: "请选择请假日期" }]}
                style={{ minWidth: 240, marginBottom: 8 }}
              >
                <DatePicker.RangePicker aria-label="请假日期" />
              </Form.Item>
              <Form.Item
                name="note"
                label="备注说明（可选）"
                style={{ flex: 1, minWidth: 200, marginBottom: 8 }}
              >
                <Input
                  maxLength={300}
                  placeholder="简要说明请假安排（不强制填写隐私细节）"
                  data-testid="leave-note-input"
                />
              </Form.Item>
            </div>

            <div className="s43a-file-picker" style={{ marginTop: 8 }}>
              <input
                ref={fileInputRef}
                type="file"
                accept={ALLOWED_ATTACHMENT_ACCEPT}
                style={{ display: "none" }}
                onChange={(e) => handleFileChange(e.target.files?.[0] ?? null)}
                data-testid="leave-attachment-input"
              />
              <Button
                icon={<UploadOutlined />}
                onClick={() => fileInputRef.current?.click()}
                data-testid="leave-attachment-btn"
              >
                上传证明附件（选填）
              </Button>
              {selectedFile ? (
                <Space size={6}>
                  <Tag icon={<PaperClipOutlined />} color="blue" data-testid="leave-attachment-tag">
                    <span className="s43a-file-name">
                      {selectedFile.name}（{formatFileSize(selectedFile.size)}）
                    </span>
                  </Tag>
                  <Button
                    size="small"
                    type="link"
                    onClick={() => {
                      setSelectedFile(null);
                      if (fileInputRef.current) fileInputRef.current.value = "";
                    }}
                  >
                    移除
                  </Button>
                </Space>
              ) : (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  支持 PNG、JPEG、PDF，单个文件不超过 2 MiB，仅本人与病区管理者可见
                </Typography.Text>
              )}
              <Button
                type="primary"
                htmlType="submit"
                loading={submitting}
                style={{ marginLeft: "auto" }}
                data-testid="nurse-leave-submit"
              >
                提交请假申请
              </Button>
            </div>
          </Form>
        </Card>
      )}

      <div className="toolbar">
        <Select
          allowClear
          placeholder="审批状态"
          style={{ width: 130 }}
          value={filterStatus}
          onChange={(v) => setFilterStatus(v as LeaveRequestStatus | undefined)}
          options={Object.entries(LEAVE_STATUS_TEXT).map(([value, label]) => ({
            value,
            label,
          }))}
          aria-label="筛选请假审批状态"
        />
        <Button onClick={() => void load()}>刷新</Button>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          请假申请经管理者批准后自动写入本周期排班请假记录，审批时实时校验禁休期与在岗底线。
        </Typography.Text>
      </div>

      {actionError && (
        <Alert
          type="error"
          showIcon
          closable
          onClose={() => setActionError(null)}
          className="mb"
          title={actionError}
          data-testid="leave-request-error"
        />
      )}

      <Table
        size="small"
        rowKey="id"
        loading={loading}
        scroll={{ x: true }}
        dataSource={items}
        data-testid="leave-requests-table"
        columns={[
          {
            title: "申请人",
            render: (_, r) => `${r.staff_name}（${r.staff_code}）`,
          },
          {
            title: "请假类型",
            dataIndex: "leave_type",
            render: (t: LeaveRequestType) => <Tag color="blue">{LEAVE_TYPE_TEXT[t] ?? t}</Tag>,
          },
          {
            title: "日期范围",
            render: (_, r) =>
              r.start_date === r.end_date ? r.start_date : `${r.start_date} 至 ${r.end_date}`,
          },
          {
            title: "说明",
            render: (_, r) => r.note || "—",
          },
          {
            title: "证明附件",
            render: (_, r) => {
              if (!r.has_attachment) return "—";
              return (
                <Space size={6} wrap>
                  <span className="s43a-meta-text">
                    <PaperClipOutlined /> {r.attachment_filename ?? "附件"}（
                    {formatFileSize(r.attachment_size_bytes)}）
                  </span>
                  {canDownloadAttachments && (
                    <Button
                      size="small"
                      icon={<DownloadOutlined />}
                      loading={busyId === r.id}
                      onClick={() => void handleDownloadAttachment(r)}
                      data-testid="leave-attachment-download"
                    >
                      下载
                    </Button>
                  )}
                </Space>
              );
            },
          },
          {
            title: "状态",
            dataIndex: "status",
            render: (s: LeaveRequestStatus, r) => (
              <div className="s43a-stack">
                <Tag color={LEAVE_STATUS_COLOR[s]} style={{ width: "fit-content" }}>
                  {LEAVE_STATUS_TEXT[s] ?? s}
                </Tag>
                {r.decision_note && <span className="s43a-meta-text">{r.decision_note}</span>}
                {r.period_request_id && (
                  <span className="s43a-meta-text">已同步写入排班请假</span>
                )}
              </div>
            ),
          },
          {
            title: "操作",
            render: (_, r) => {
              if (r.status !== "pending_approval") return "—";
              const canWithdraw = isNurse && r.staff_id === myStaffId;
              if (!canApprove && !canWithdraw) return "—";
              return (
                <Space size={4}>
                  {canApprove && (
                    <>
                      <Button
                        size="small"
                        type="primary"
                        loading={busyId === r.id}
                        onClick={() => {
                          setApproveTarget(r);
                          setApproveNote("");
                        }}
                        data-testid="leave-req-approve"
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
                        data-testid="leave-req-reject"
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
                      data-testid="leave-req-withdraw"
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
        open={Boolean(approveTarget)}
        title="批准请假申请"
        onCancel={() => setApproveTarget(null)}
        onOk={() => void handleApprove()}
        okText="确认批准"
        confirmLoading={Boolean(approveTarget && busyId === approveTarget.id)}
        destroyOnHidden
        okButtonProps={{ "data-testid": "leave-req-approve-confirm" } as ButtonProps}
      >
        <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
          批准后将校验禁休期与在岗底线，校验通过即自动写入本周期排班请假记录并私发通知申请人。
        </Typography.Paragraph>
        <Input.TextArea
          rows={2}
          maxLength={300}
          placeholder="审批备注（选填）"
          value={approveNote}
          onChange={(e) => setApproveNote(e.target.value)}
          data-testid="leave-req-approve-note"
        />
      </Modal>

      <Modal
        open={Boolean(rejectTarget)}
        title="驳回请假申请"
        onCancel={() => setRejectTarget(null)}
        onOk={() => void handleReject()}
        okText="确认驳回"
        okButtonProps={
          { danger: true, "data-testid": "leave-req-reject-confirm" } as ButtonProps
        }
        confirmLoading={Boolean(rejectTarget && busyId === rejectTarget.id)}
        destroyOnHidden
      >
        <Input.TextArea
          rows={3}
          maxLength={300}
          placeholder="请填写驳回原因（必填）"
          value={rejectNote}
          onChange={(e) => setRejectNote(e.target.value)}
          data-testid="leave-req-reject-note"
        />
      </Modal>
    </div>
  );
}
