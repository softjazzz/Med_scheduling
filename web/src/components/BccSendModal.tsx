// S42-B Capability 7b (AC-09): Manual BCC private notification dispatch modal.
// Uses POST /wards/{ward_id}/notifications/bcc (WriteScope + Idempotency-Key),
// reporting exact sent_count and skipped_unbound_count returned by the server.

import { Alert, App, Button, Form, Input, Modal, Select, Space, Typography } from "antd";
import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type { ManualBccSendResponse } from "../api/s42bTypes";
import type { Staff } from "../api/types";
import { errorText } from "../useLoad";
import "./gov-ops.css";
import { formatBccSendSummary, validateBccForm } from "./govOpsHelpers";

interface Props {
  open: boolean;
  wardId: string;
  wardName: string;
  onClose: () => void;
  onSent: (result: ManualBccSendResponse) => void;
}

export function BccSendModal({ open, wardId, wardName, onClose, onSent }: Props) {
  const { message } = App.useApp();
  const [staffList, setStaffList] = useState<Staff[]>([]);
  const [loadingStaff, setLoadingStaff] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [recipientIds, setRecipientIds] = useState<string[]>([]);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [fieldErrors, setFieldErrors] = useState<{
    recipients?: string;
    title?: string;
    body?: string;
  }>({});
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  const loadStaff = useCallback(async () => {
    if (!open || !wardId) return;
    setLoadingStaff(true);
    setLoadError(null);
    try {
      const list = await api.get<Staff[]>(`/wards/${wardId}/staff`);
      setStaffList(list.filter((s) => !s.archived));
    } catch (err) {
      setLoadError(errorText(err));
      setStaffList([]);
    } finally {
      setLoadingStaff(false);
    }
  }, [open, wardId]);

  useEffect(() => {
    if (open) {
      setRecipientIds([]);
      setTitle("");
      setBody("");
      setFieldErrors({});
      setSubmitError(null);
      void loadStaff();
    }
  }, [open, loadStaff]);

  const handleSubmit = async () => {
    const check = validateBccForm({
      wardId,
      recipientStaffIds: recipientIds,
      title,
      body,
    });
    if (!check.valid || !check.payload) {
      setFieldErrors(check.errors);
      return;
    }
    setFieldErrors({});
    setSubmitError(null);
    setSending(true);
    try {
      const result = await api.post<ManualBccSendResponse>(
        `/wards/${wardId}/notifications/bcc`,
        check.payload,
      );
      message.success(formatBccSendSummary(result));
      onSent(result);
    } catch (err) {
      setSubmitError(errorText(err));
    } finally {
      setSending(false);
    }
  };

  return (
    <Modal
      open={open}
      title={`发送病区私发通知（${wardName}）`}
      okText="发送通知"
      cancelText="取消"
      confirmLoading={sending}
      onOk={() => void handleSubmit()}
      onCancel={onClose}
      destroyOnHidden
      data-testid="bcc-send-modal"
    >
      <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 12 }}>
        系统将按所选在册人员逐人投递独立私发通知（BCC），收件人互不可见；未绑定登录账号的人员会自动跳过并在发送结果中反馈数量。
      </Typography.Paragraph>

      {loadError && <Alert type="error" showIcon className="mb" title={loadError} />}
      {submitError && (
        <Alert
          type="error"
          showIcon
          className="mb"
          data-testid="bcc-send-error"
          title={submitError}
        />
      )}

      <Form layout="vertical">
        <Form.Item
          label="收件人（本病区未归档在册人员）"
          required
          validateStatus={fieldErrors.recipients ? "error" : undefined}
          help={fieldErrors.recipients}
        >
          <div className="bcc-recipient-actions">
            <Space size={6} wrap>
              <Button
                size="small"
                disabled={staffList.length === 0}
                onClick={() => {
                  setRecipientIds(staffList.map((s) => s.id));
                  setFieldErrors((prev) => ({ ...prev, recipients: undefined }));
                }}
                data-testid="bcc-select-all-btn"
              >
                全选在册（{staffList.length} 人）
              </Button>
              <Button
                size="small"
                disabled={recipientIds.length === 0}
                onClick={() => setRecipientIds([])}
                data-testid="bcc-clear-recipients-btn"
              >
                清空
              </Button>
            </Space>
            <Typography.Text className="gov-ops-hint">
              已选 {recipientIds.length} 人
            </Typography.Text>
          </div>
          <Select
            mode="multiple"
            allowClear
            showSearch
            optionFilterProp="label"
            loading={loadingStaff}
            value={recipientIds}
            onChange={(vals: string[]) => {
              setRecipientIds(vals);
              setFieldErrors((prev) => ({ ...prev, recipients: undefined }));
            }}
            placeholder="请选择一位或多位收件人"
            aria-label="选择收件人"
            data-testid="bcc-recipients-select"
            options={staffList.map((s) => ({
              value: s.id,
              label: `${s.code} ${s.name}${s.employee_no ? `（${s.employee_no}）` : ""}`,
            }))}
          />
        </Form.Item>

        <Form.Item
          label="通知标题"
          required
          validateStatus={fieldErrors.title ? "error" : undefined}
          help={fieldErrors.title}
        >
          <Input
            value={title}
            maxLength={120}
            showCount
            placeholder="如：下周排班核对提醒"
            onChange={(e) => {
              setTitle(e.target.value);
              setFieldErrors((prev) => ({ ...prev, title: undefined }));
            }}
            aria-label="通知标题"
            data-testid="bcc-title-input"
          />
        </Form.Item>

        <Form.Item
          label="通知正文"
          required
          validateStatus={fieldErrors.body ? "error" : undefined}
          help={fieldErrors.body}
        >
          <Input.TextArea
            value={body}
            maxLength={1000}
            showCount
            rows={4}
            placeholder="请输入需要私发给收件人的具体内容"
            onChange={(e) => {
              setBody(e.target.value);
              setFieldErrors((prev) => ({ ...prev, body: undefined }));
            }}
            aria-label="通知正文"
            data-testid="bcc-body-input"
          />
        </Form.Item>
      </Form>
    </Modal>
  );
}
