// Self-service password change modal (S43 AC-06).

import { Alert, App, type ButtonProps, Form, Input, Modal, Typography } from "antd";
import { useState } from "react";

import { getToken } from "../api/client";
import { validatePasswordStrengthClient } from "./s43aHelpers";

interface Props {
  open: boolean;
  username?: string | null;
  onClose: () => void;
}

interface FormValues {
  current_password: string;
  new_password: string;
  confirm_password: string;
}

export function ChangePasswordModal({ open, username, onClose }: Props) {
  const { message } = App.useApp();
  const [form] = Form.useForm<FormValues>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleCancel = () => {
    setError(null);
    form.resetFields();
    onClose();
  };

  const handleFinish = async (values: FormValues) => {
    const strengthErr = validatePasswordStrengthClient(values.new_password);
    if (strengthErr) {
      setError(strengthErr);
      return;
    }
    if (values.new_password !== values.confirm_password) {
      setError("两次输入的新密码不一致");
      return;
    }

    setBusy(true);
    setError(null);
    try {
      const token = getToken();
      // Use fetch directly so wrong current_password (401 INVALID_CREDENTIALS) does not log out the session.
      const resp = await fetch("/api/v1/auth/change-password", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": crypto.randomUUID(),
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          current_password: values.current_password,
          new_password: values.new_password,
        }),
      });
      const body = (await resp.json().catch(() => null)) as Record<string, unknown> | null;
      if (!resp.ok) {
        const title = typeof body?.title === "string" ? body.title : `修改密码失败（${resp.status}）`;
        const detail = typeof body?.detail === "string" ? body.detail : "";
        setError(detail ? `${title}：${detail}` : title);
        return;
      }
      message.success("密码已更新，下次登录请使用新密码");
      form.resetFields();
      onClose();
    } catch {
      setError("修改密码失败，请稍后重试");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      title="修改本人登录密码"
      onCancel={handleCancel}
      onOk={() => form.submit()}
      okText="确认修改"
      confirmLoading={busy}
      destroyOnHidden
      okButtonProps={{ "data-testid": "change-password-submit" } as ButtonProps}
    >
      <div data-testid="change-password-modal">
        {username && (
          <Typography.Paragraph type="secondary" style={{ marginBottom: 12 }}>
            当前账号：<strong>{username}</strong>
          </Typography.Paragraph>
        )}
        {error && (
          <Alert
            type="error"
            showIcon
            title={error}
            className="mb"
            data-testid="change-password-error"
          />
        )}
        <Form form={form} layout="vertical" onFinish={(v) => void handleFinish(v)}>
          <Form.Item
            name="current_password"
            label="当前密码"
            rules={[{ required: true, message: "请输入当前密码" }]}
          >
            <Input.Password
              autoComplete="current-password"
              placeholder="请输入当前密码"
              data-testid="change-password-current"
            />
          </Form.Item>
          <Form.Item
            name="new_password"
            label="新密码（至少 8 位，需同时包含字母和数字）"
            rules={[
              { required: true, message: "请输入新密码" },
              {
                validator: (_, val: string | undefined) => {
                  if (!val) return Promise.resolve();
                  const err = validatePasswordStrengthClient(val);
                  return err ? Promise.reject(new Error(err)) : Promise.resolve();
                },
              },
            ]}
          >
            <Input.Password
              autoComplete="new-password"
              placeholder="请输入新密码"
              data-testid="change-password-new"
            />
          </Form.Item>
          <Form.Item
            name="confirm_password"
            label="确认新密码"
            rules={[{ required: true, message: "请再次输入新密码" }]}
          >
            <Input.Password
              autoComplete="new-password"
              placeholder="请再次输入新密码"
              data-testid="change-password-confirm"
            />
          </Form.Item>
        </Form>
      </div>
    </Modal>
  );
}
