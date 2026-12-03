// S43 Cap 5 (AC-06): Admin / Manager User Credentials modal.
// Calls GET /admin/users and POST /admin/users/{user_id}/credentials to set or reset
// login username and initial password for subordinate users within writable org scope.

import { KeyOutlined, ReloadOutlined, SearchOutlined } from "@ant-design/icons";
import { Alert, App, Button, Input, Modal, Space, Table, Tag, Typography } from "antd";
import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type { AdminUserItem } from "../api/s43bTypes";
import { ROLE_TEXT } from "../labels";
import { errorText } from "../useLoad";
import "./s43b.css";
import { validateCredentialsInput } from "./s43bHelpers";

interface Props {
  open: boolean;
  onClose: () => void;
}

export function UserCredentialsModal({ open, onClose }: Props) {
  const { message } = App.useApp();

  const [users, setUsers] = useState<AdminUserItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [query, setQuery] = useState("");

  const [editing, setEditing] = useState<AdminUserItem | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const loadUsers = useCallback(async (qText?: string) => {
    setLoading(true);
    setLoadError(null);
    try {
      const clean = (qText ?? "").trim();
      const suffix = clean ? `?q=${encodeURIComponent(clean)}` : "";
      const list = await api.get<AdminUserItem[]>(`/admin/users${suffix}`);
      setUsers(list);
    } catch (err) {
      setLoadError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) {
      setEditing(null);
      setFormError(null);
      setUsername("");
      setPassword("");
      return;
    }
    void loadUsers(query);
  }, [open, loadUsers]);

  const startEdit = (user: AdminUserItem) => {
    setEditing(user);
    setUsername(user.username ?? "");
    setPassword("");
    setFormError(null);
  };

  const handleSubmit = async () => {
    if (!editing) return;
    setFormError(null);
    const check = validateCredentialsInput({ username, password });
    if (!check.valid) {
      setFormError(check.error);
      return;
    }
    setSaving(true);
    try {
      const updated = await api.post<AdminUserItem>(
        `/admin/users/${editing.id}/credentials`,
        check.payload,
      );
      message.success(`已更新 ${updated.display_name} 的登录账号凭据`);
      setUsers((prev) => prev.map((u) => (u.id === updated.id ? updated : u)));
      setEditing(null);
      setUsername("");
      setPassword("");
    } catch (err) {
      setFormError(errorText(err));
    } finally {
      setSaving(false);
    }
  };

  const isLockedNow = (iso: string | null): boolean => {
    if (!iso) return false;
    return new Date(iso).getTime() > Date.now();
  };

  return (
    <Modal
      open={open}
      title={
        <Space size={6}>
          <KeyOutlined />
          <span>账号密码管理</span>
        </Space>
      }
      width={780}
      footer={null}
      onCancel={onClose}
      destroyOnHidden
    >
      <div data-testid="user-credentials-modal">
        <Typography.Paragraph type="secondary" style={{ marginBottom: 12 }}>
          按角色管辖范围设置或重置下属登录账号与初始密码（密码至少 8 位且同时包含字母与数字）；重设密码后自动解除锁定。
        </Typography.Paragraph>

        {loadError && (
          <Alert type="error" showIcon className="mb" title={loadError} />
        )}

        <div className="s43b-credentials-toolbar">
          <Input
            className="s43b-credentials-search"
            placeholder="按姓名、账号或工号搜索"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onPressEnter={() => void loadUsers(query)}
            allowClear
            data-testid="cred-search-input"
          />
          <Button
            icon={<SearchOutlined />}
            loading={loading}
            onClick={() => void loadUsers(query)}
            data-testid="cred-search-btn"
          >
            查询
          </Button>
          <Button
            icon={<ReloadOutlined />}
            loading={loading}
            onClick={() => void loadUsers(query)}
          >
            刷新
          </Button>
        </div>

        {editing && (
          <div className="s43b-swap-side-card mb" data-testid="admin-user-cred-form">
            <div className="s43b-swap-side-title">
              <span>
                设置凭据：{editing.display_name}（{ROLE_TEXT[editing.role] ?? editing.role}）
              </span>
              <Button size="small" type="link" onClick={() => setEditing(null)}>
                取消
              </Button>
            </div>

            {formError && (
              <Alert
                type="error"
                showIcon
                className="mb"
                data-testid="cred-form-error"
                title={formError}
              />
            )}

            <div className="s43b-quick-swap-grid">
              <div>
                <Typography.Text style={{ display: "block", marginBottom: 4, fontSize: 12 }}>
                  登录账号（3–64 位字母/数字/._@-）
                </Typography.Text>
                <Input
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="例如 nurse_03"
                  data-testid="cred-username-input"
                  aria-label="登录账号"
                />
              </div>
              <div>
                <Typography.Text style={{ display: "block", marginBottom: 4, fontSize: 12 }}>
                  新密码（≥8 位，须含字母与数字）
                </Typography.Text>
                <Input.Password
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="留空则仅修改账号名"
                  data-testid="cred-password-input"
                  aria-label="新密码"
                />
              </div>
            </div>

            <Space>
              <Button
                type="primary"
                loading={saving}
                onClick={() => void handleSubmit()}
                data-testid="cred-submit-btn"
              >
                保存账号凭据
              </Button>
              <Button onClick={() => setEditing(null)}>取消</Button>
            </Space>
          </div>
        )}

        <Table<AdminUserItem>
          size="small"
          rowKey="id"
          loading={loading}
          scroll={{ x: true }}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          dataSource={users}
          data-testid="admin-users-table"
          columns={[
            { title: "姓名", dataIndex: "display_name", width: 132 },
            {
              title: "角色",
              width: 96,
              render: (_, u) => <Tag>{ROLE_TEXT[u.role] ?? u.role}</Tag>,
            },
            { title: "工号", width: 96, render: (_, u) => u.employee_no || "—" },
            {
              title: "登录账号",
              width: 140,
              render: (_, u) =>
                u.username ? (
                  <Typography.Text code>{u.username}</Typography.Text>
                ) : (
                  <Typography.Text type="secondary">未设置</Typography.Text>
                ),
            },
            {
              title: "密码状态",
              width: 132,
              render: (_, u) => (
                <Space size={4} wrap>
                  {u.has_password ? <Tag color="green">已设密</Tag> : <Tag>未设密</Tag>}
                  {isLockedNow(u.locked_until) && <Tag color="red">已锁定</Tag>}
                </Space>
              ),
            },
            {
              title: "操作",
              width: 108,
              render: (_, u) => (
                <Button
                  size="small"
                  type="link"
                  onClick={() => startEdit(u)}
                  data-testid={`admin-user-cred-btn-${u.id}`}
                >
                  设密/重置
                </Button>
              ),
            },
          ]}
        />
      </div>
    </Modal>
  );
}
