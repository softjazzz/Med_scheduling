// Header BCC private notification bell and drawer (S35 AC-05, AC-07; S42 AC-09 manual BCC).

import { BellOutlined, CheckOutlined, SendOutlined } from "@ant-design/icons";
import { Alert, App, Badge, Button, Drawer, Empty, List, Space, Spin, Tag, Typography } from "antd";
import { useCallback, useContext, useEffect, useState } from "react";

import { api } from "../api/client";
import type { ManualBccSendResponse } from "../api/s42bTypes";
import type { BccNotification, BccNotificationsResponse } from "../api/types";
import { SessionContext } from "../context";
import { BCC_EVENT_TYPE_TEXT } from "../labels";
import { errorText } from "../useLoad";
import { BccSendModal } from "./BccSendModal";
import { formatBccSendSummary } from "./govOpsHelpers";

export function notifyInboxChanged(): void {
  window.dispatchEvent(new CustomEvent("nsched:notifications-changed"));
}

function formatTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function NotificationBell() {
  const session = useContext(SessionContext);
  const { message } = App.useApp();
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [data, setData] = useState<BccNotificationsResponse>({ unread_count: 0, items: [] });
  const [bccModalOpen, setBccModalOpen] = useState(false);
  const [lastBccResult, setLastBccResult] = useState<ManualBccSendResponse | null>(null);

  const canSendBcc = Boolean(session?.canWrite && session.ward?.id);

  const load = useCallback(async (showSpin = false) => {
    if (showSpin) setLoading(true);
    try {
      const resp = await api.get<BccNotificationsResponse>("/notifications?limit=50");
      setData(resp);
    } catch {
      // Keep last known badge count on transient errors
    } finally {
      if (showSpin) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(false);
    const timer = setInterval(() => void load(false), 30_000);
    const onChanged = () => void load(false);
    window.addEventListener("nsched:notifications-changed", onChanged);
    return () => {
      clearInterval(timer);
      window.removeEventListener("nsched:notifications-changed", onChanged);
    };
  }, [load]);

  const handleOpen = () => {
    setOpen(true);
    void load(true);
  };

  const markRead = async (item: BccNotification) => {
    if (item.read_at) return;
    setBusyId(item.id);
    try {
      await api.post(`/notifications/${item.id}/read`);
      await load(false);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusyId(null);
    }
  };

  const markAllRead = async () => {
    setBusyId("ALL");
    try {
      await api.post("/notifications/read-all");
      message.success("已全部标为已读");
      await load(false);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <>
      <Badge count={data.unread_count} size="small" offset={[-2, 4]}>
        <Button
          type="text"
          className="header-icon"
          icon={<BellOutlined />}
          onClick={handleOpen}
          aria-label={`私发通知${data.unread_count > 0 ? `（${data.unread_count} 条未读）` : ""}`}
          data-testid="notification-bell"
        />
      </Badge>
      <Drawer
        open={open}
        onClose={() => setOpen(false)}
        title={
          <Space>
            <span>我的私发通知</span>
            {data.unread_count > 0 && <Tag color="red">{data.unread_count} 条未读</Tag>}
          </Space>
        }
        size={400}
        extra={
          canSendBcc || data.unread_count > 0 ? (
            <Space size={6}>
              {canSendBcc && (
                <Button
                  size="small"
                  type="primary"
                  icon={<SendOutlined />}
                  className="bcc-trigger-btn"
                  onClick={() => setBccModalOpen(true)}
                  aria-label="发送私发通知"
                  data-testid="bcc-send-open-btn"
                >
                  发送私发通知
                </Button>
              )}
              {data.unread_count > 0 && (
                <Button
                  size="small"
                  icon={<CheckOutlined />}
                  loading={busyId === "ALL"}
                  onClick={() => void markAllRead()}
                  data-testid="notification-read-all"
                >
                  全部已读
                </Button>
              )}
            </Space>
          ) : null
        }
      >
        <div data-testid="notification-drawer">
          <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 12 }}>
            每条通知均为逐人私发，仅包含与您本人相关的班次或审批结果，不展示他人信息。
          </Typography.Paragraph>
          {lastBccResult && (
            <Alert
              type="success"
              showIcon
              closable
              className="mb"
              data-testid="bcc-send-result-alert"
              title={formatBccSendSummary(lastBccResult)}
              onClose={() => setLastBccResult(null)}
            />
          )}
          {loading ? (
            <div style={{ textAlign: "center", padding: 32 }}>
              <Spin />
            </div>
          ) : data.items.length === 0 ? (
            <Empty description="暂无私发通知" />
          ) : (
            <List
              dataSource={data.items}
              renderItem={(item) => {
                const unread = !item.read_at;
                return (
                  <List.Item
                    data-testid="notification-item"
                    data-unread={unread ? "true" : "false"}
                    style={{
                      background: unread ? "#f0f5ff" : undefined,
                      borderRadius: 6,
                      padding: "10px 12px",
                      marginBottom: 8,
                      border: "1px solid #e5e7eb",
                      display: "block",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: 8,
                        marginBottom: 4,
                      }}
                    >
                      <Space size={4} wrap>
                        <Tag color={unread ? "blue" : "default"}>
                          {BCC_EVENT_TYPE_TEXT[item.event_type] ?? item.event_type}
                        </Tag>
                        {unread && <Badge status="processing" text="未读" />}
                      </Space>
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        {formatTime(item.created_at)}
                      </Typography.Text>
                    </div>
                    <Typography.Text strong style={{ display: "block", marginBottom: 4 }}>
                      {item.title}
                    </Typography.Text>
                    <Typography.Paragraph style={{ marginBottom: 6, fontSize: 13 }}>
                      {item.body}
                    </Typography.Paragraph>
                    {unread && (
                      <Button
                        size="small"
                        type="link"
                        style={{ padding: 0 }}
                        loading={busyId === item.id}
                        onClick={() => void markRead(item)}
                        data-testid="notification-mark-read"
                      >
                        标为已读
                      </Button>
                    )}
                  </List.Item>
                );
              }}
            />
          )}
        </div>
      </Drawer>
      {canSendBcc && session && (
        <BccSendModal
          open={bccModalOpen}
          wardId={session.ward.id}
          wardName={session.ward.name}
          onClose={() => setBccModalOpen(false)}
          onSent={(result) => {
            setBccModalOpen(false);
            setLastBccResult(result);
            notifyInboxChanged();
            void load(false);
          }}
        />
      )}
    </>
  );
}
