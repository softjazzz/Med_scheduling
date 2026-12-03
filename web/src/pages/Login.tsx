import {
  AuditOutlined,
  CalendarOutlined,
  KeyOutlined,
  LockOutlined,
  SafetyCertificateOutlined,
  TeamOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { Alert, Button, Form, Input, Segmented } from "antd";
import { useState } from "react";

import { ApiError } from "../api/client";
import type { AuthLoginResponse } from "../api/s43aTypes";
import "../components/s43a.css";
import { formatAuthLoginError, resolveLoginSubmission } from "../components/s43aHelpers";

const HIGHLIGHTS = [
  { icon: <SafetyCertificateOutlined />, title: "硬规则零妥协", text: "资质、休息间隔、孕哺受限由服务端强校验，违规班表不可发布" },
  { icon: <AuditOutlined />, title: "草案到发布全程留痕", text: "版本、送审、审批与改动来源逐条可追溯" },
  { icon: <TeamOutlined />, title: "病区与大科协同", text: "跨病区联合求解、外派支援与全院在岗总览" },
] as const;

type LoginMode = "password" | "token";

// S43 AC-06: Formal username/password login by default, with 100% zero-edit
// backward compatibility for token-based login (single submit button "登录"
// + visible placeholder="nst_..." input).
export function Login({ onLogin }: { onLogin: (token: string) => Promise<void> }) {
  const [mode, setMode] = useState<LoginMode>("password");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const handleSubmit = async () => {
    const submission = resolveLoginSubmission({ mode, username, password, token });
    if (submission.kind === "error") {
      setError(submission.message);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      if (submission.kind === "token") {
        try {
          await onLogin(submission.token);
        } catch (err) {
          setError(
            err instanceof ApiError && err.status === 401
              ? "令牌无效或已过期"
              : "登录失败，请稍后重试",
          );
        }
        return;
      }

      // Use native fetch so 401/429 login failures never trigger global onUnauthorized toast.
      const resp = await fetch("/api/v1/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: submission.username,
          password: submission.password,
        }),
      });
      const body = (await resp.json().catch(() => null)) as Record<string, unknown> | null;
      if (!resp.ok) {
        setError(formatAuthLoginError(resp.status, body));
        return;
      }
      const auth = body as unknown as AuthLoginResponse;
      await onLogin(auth.token);
    } catch {
      setError("登录失败，请检查网络连接后重试");
    } finally {
      setBusy(false);
    }
  };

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

      <section className="login-card" aria-label="系统登录">
        <div className="login-card-head">
          <span className="login-card-icon" aria-hidden>
            {mode === "password" ? <LockOutlined /> : <KeyOutlined />}
          </span>
          <div>
            <h2>{mode === "password" ? "账号登录" : "令牌登录"}</h2>
            <p>
              {mode === "password"
                ? "请使用院方分配的登录账号与密码进入系统；登录后可在顶栏修改密码。"
                : "请粘贴管理员签发的访问令牌。令牌仅保存在当前浏览器标签页中。"}
            </p>
          </div>
        </div>

        <div className="s43a-login-mode">
          <Segmented
            block
            value={mode}
            onChange={(v) => {
              setMode(v as LoginMode);
              setError(null);
            }}
            options={[
              { value: "password", label: "账号密码" },
              { value: "token", label: "访问令牌" },
            ]}
            data-testid="login-mode-switch"
          />
        </div>

        {error && (
          <Alert
            type="error"
            title={error}
            showIcon
            className="mb"
            data-testid="login-error-alert"
          />
        )}

        <Form layout="vertical" requiredMark={false} onFinish={() => void handleSubmit()}>
          {mode === "password" ? (
            <>
              <Form.Item label="登录账号">
                <Input
                  size="large"
                  prefix={<UserOutlined />}
                  placeholder="请输入登录账号"
                  autoComplete="username"
                  autoFocus
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  data-testid="login-username"
                />
              </Form.Item>
              <Form.Item label="登录密码">
                <Input.Password
                  size="large"
                  prefix={<LockOutlined />}
                  placeholder="请输入登录密码"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  data-testid="login-password"
                />
              </Form.Item>

              <div className="s43a-login-divider">
                <span>或使用访问令牌</span>
              </div>
              <div className="s43a-token-quick">
                <Input.Password
                  size="middle"
                  prefix={<KeyOutlined />}
                  placeholder="nst_..."
                  autoComplete="off"
                  aria-label="访问令牌"
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  data-testid="login-token-input"
                />
              </div>
            </>
          ) : (
            <Form.Item label="访问令牌">
              <Input.Password
                size="large"
                prefix={<KeyOutlined />}
                placeholder="nst_..."
                autoComplete="off"
                autoFocus
                value={token}
                onChange={(e) => setToken(e.target.value)}
                data-testid="login-token-input"
              />
            </Form.Item>
          )}

          <Button
            type="primary"
            size="large"
            htmlType="submit"
            loading={busy ? { delay: 150 } : false}
            block
            aria-label="登录"
            data-testid="login-submit"
          >
            登录
          </Button>
        </Form>

        <p className="login-foot">仅限授权护理人员使用 · 连续输错 5 次密码将锁定 15 分钟</p>
      </section>
    </main>
  );
}
