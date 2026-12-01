import { CalendarOutlined, KeyOutlined, SafetyCertificateOutlined, TeamOutlined, AuditOutlined } from "@ant-design/icons";
import { Alert, Button, Form, Input } from "antd";
import { useState } from "react";

import { ApiError } from "../api/client";

const HIGHLIGHTS = [
  { icon: <SafetyCertificateOutlined />, title: "硬规则零妥协", text: "资质、休息间隔、孕哺受限由服务端强校验，违规班表不可发布" },
  { icon: <AuditOutlined />, title: "草案到发布全程留痕", text: "版本、送审、审批与改动来源逐条可追溯" },
  { icon: <TeamOutlined />, title: "病区与大科协同", text: "跨病区联合求解、外派支援与全院在岗总览" },
] as const;

// S08-Q7: development sign-in by pasting a token issued by the admin command.
export function Login({ onLogin }: { onLogin: (token: string) => Promise<void> }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  return (
    <main className="login-shell">
      <section className="login-brand" aria-label="系统简介">
        <div className="login-logo">
          <span className="brand-icon" aria-hidden><CalendarOutlined /></span>
          <div>
            <strong>护理排班</strong>
            <span>Nurse Scheduling</span>
          </div>
        </div>
        <h1 className="login-headline">让每一张班表<br />安全、公平、可追溯</h1>
        <p className="login-lede">面向护理管理团队的智能排班系统，覆盖周排班、审批发布、缺岗修复与工时台账。</p>
        <ul className="login-highlights">
          {HIGHLIGHTS.map((item) => (
            <li key={item.title}>
              <span className="login-highlight-icon" aria-hidden>{item.icon}</span>
              <div>
                <strong>{item.title}</strong>
                <span>{item.text}</span>
              </div>
            </li>
          ))}
        </ul>
      </section>

      <section className="login-card" aria-label="令牌登录">
        <div className="login-card-head">
          <span className="login-card-icon" aria-hidden><KeyOutlined /></span>
          <div>
            <h2>令牌登录</h2>
            <p>开发阶段请粘贴管理员签发的访问令牌。令牌只保存在当前浏览器标签页中。</p>
          </div>
        </div>
        {error && <Alert type="error" title={error} showIcon className="mb" />}
        <Form
          layout="vertical"
          requiredMark={false}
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
            <Input.Password size="large" placeholder="nst_..." autoComplete="off" autoFocus />
          </Form.Item>
          <Button type="primary" size="large" htmlType="submit" loading={busy} block>
            登录
          </Button>
        </Form>
        <p className="login-foot">仅限授权的护理管理人员使用</p>
      </section>
    </main>
  );
}
