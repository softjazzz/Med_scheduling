import { Alert, Button, Card, Form, Input, Typography } from "antd";
import { useState } from "react";

import { ApiError } from "../api/client";

// S08-Q7: development sign-in by pasting a token issued by the admin command.
export function Login({ onLogin }: { onLogin: (token: string) => Promise<void> }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  return (
    <div className="centered">
      <Card className="login-card" title="护理排班 · 登录">
        <Typography.Paragraph type="secondary">
          开发阶段请粘贴管理员签发的访问令牌。令牌只保存在当前浏览器标签页中。
        </Typography.Paragraph>
        {error && <Alert type="error" title={error} showIcon className="mb" />}
        <Form
          layout="vertical"
          onFinish={async ({ token }: { token: string }) => {
            setBusy(true);
            setError(null);
            try {
              await onLogin(token.trim());
            } catch (err) {
              setError(err instanceof ApiError && err.status === 401 ? "令牌无效或已过期" : "登录失败，请稍后重试");
            } finally {
              setBusy(false);
            }
          }}
        >
          <Form.Item name="token" label="访问令牌" rules={[{ required: true, message: "请输入访问令牌" }]}>
            <Input.Password placeholder="nst_..." autoComplete="off" />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={busy} block>
            登录
          </Button>
        </Form>
      </Card>
    </div>
  );
}
