// AI assistant: conversations and rule-change proposals (S05 AC-20). The server
// pseudonymizes what goes to the model and restores names in what comes back; this
// page only shows it. Nothing here writes rules except confirming a proposal.

import { PlusOutlined, SendOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Empty, Input, List, Modal, Select, Space, Spin, Tag, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError } from "../api/client";
import type {
  AiConversation,
  AiSession,
  Proposal,
  RuleEntry,
  RuleSet,
  RuleType,
  ShiftType,
  Staff,
} from "../api/types";
import { RuleEditor } from "../components/rule-editor/RuleEditor";
import { useSession, wardPath } from "../context";
import { ORIGIN_TEXT } from "../labels";
import { errorText, useLoad } from "../useLoad";

const STATUS_COLOR: Record<Proposal["status"], string> = {
  pending: "processing",
  accepted: "success",
  accepted_modified: "success",
  rejected: "default",
  stale: "warning",
  expired: "default",
};
const POLL_MS = 1500;

function ProposalCard(props: {
  proposal: Proposal;
  canDecide: boolean;
  busy: boolean;
  onAccept: () => void;
  onModify: () => void;
  onReject: () => void;
}) {
  const p = props.proposal;
  const pending = p.status === "pending";
  return (
    <Card
      size="small"
      className="proposal-card"
      title={
        <Space wrap>
          <span>{p.kind_text}</span>
          <Tag color={STATUS_COLOR[p.status]}>{p.status_text}</Tag>
        </Space>
      }
      actions={
        pending && props.canDecide
          ? [
              <Button key="ok" type="primary" size="small" loading={props.busy} onClick={props.onAccept}>
                确认
              </Button>,
              ...(p.kind !== "rule.disable"
                ? [
                    <Button key="edit" size="small" disabled={props.busy} onClick={props.onModify}>
                      修改后确认
                    </Button>,
                  ]
                : []),
              <Button key="no" size="small" danger disabled={props.busy} onClick={props.onReject}>
                拒绝
              </Button>,
            ]
          : undefined
      }
    >
      <div className="proposal-readback">{p.preview.readback}</div>
      <div className="muted">{p.preview.description}</div>
      {p.preview.before && <div className="muted">原来：{p.preview.before}</div>}
      <div className="muted">
        原话：“{p.quote}”（{ORIGIN_TEXT[p.origin] ?? p.origin}）
      </div>
      {p.draft?.meta.valid_from || p.draft?.meta.valid_until ? (
        <div className="muted">
          有效期：{p.draft.meta.valid_from ?? "现在"} 至 {p.draft.meta.valid_until ?? "长期"}
        </div>
      ) : null}
      {p.preview.warnings.length > 0 && (
        <Alert
          className="mt"
          type="warning"
          showIcon
          title={p.preview.warnings.map((w) => w.message).join("；")}
        />
      )}
      {p.decision_reason && <div className="mt">理由：{p.decision_reason}</div>}
      {p.decided_by && (
        <div className="muted">
          {p.decided_by} · {new Date(p.decided_at ?? "").toLocaleString("zh-CN")}
          {p.result_version ? ` · 规则集第 ${p.result_version} 版` : ""}
        </div>
      )}
    </Card>
  );
}

export function Assistant() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const canWrite = session.canWrite;
  const proposalsQ = useLoad(() => api.get<Proposal[]>(`${base}/ai/proposals`), [base]);
  const sessionsQ = useLoad(() => api.get<AiSession[]>(`${base}/ai/sessions`), [base]);
  const ruleSetQ = useLoad(() => api.get<RuleSet>(`${base}/rule-set`), [base]);
  const catalogQ = useLoad(() => api.get<RuleType[]>("/rule-types"), []);
  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff`), [base]);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  const [current, setCurrent] = useState<string | null>(null);
  const [convo, setConvo] = useState<AiConversation | null>(null);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [deciding, setDeciding] = useState<string | null>(null);
  const [modifying, setModifying] = useState<Proposal | null>(null);
  const [rejecting, setRejecting] = useState<Proposal | null>(null);
  const [reason, setReason] = useState("");
  const [disabled, setDisabled] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);
  const sessions = sessionsQ.data ?? [];
  const active = current ?? sessions[0]?.id ?? null;

  const loadConvo = useCallback(async (id: string | null = active) => {
    if (!id) return;
    try {
      setConvo(await api.get<AiConversation>(`${base}/ai/sessions/${id}/messages`));
    } catch (err) {
      if (err instanceof ApiError && err.status === 503) setDisabled(true);
    }
  }, [active, base]);

  useEffect(() => {
    setConvo(null);
    void loadConvo();
  }, [loadConvo]);

  // poll while the assistant is answering
  useEffect(() => {
    if (!convo?.busy) return;
    const timer = setTimeout(() => void loadConvo(), POLL_MS);
    return () => clearTimeout(timer);
  }, [convo, loadConvo]);

  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: "end" });
  }, [convo?.messages.length, convo?.proposals.length]);

  const refreshAll = async () => {
    await Promise.all([loadConvo(), proposalsQ.reload(), ruleSetQ.reload()]);
    window.dispatchEvent(new Event("nsched:proposals-changed"));
  };

  const newSession = async () => {
    try {
      const created = await api.post<AiSession>(`${base}/ai/sessions`);
      await sessionsQ.reload();
      setCurrent(created.id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 503) setDisabled(true);
      message.error(errorText(err));
    }
  };

  const send = async () => {
    const value = text.trim();
    if (!value) return;
    setSending(true);
    try {
      let target = active;
      if (!target) {
        const created = await api.post<AiSession>(`${base}/ai/sessions`);
        target = created.id;
        setCurrent(target);
      }
      await api.post(`${base}/ai/sessions/${target}/messages`, { text: value });
      setText("");
      // ``target`` may be a session created just now, newer than ``loadConvo``'s closure.
      await Promise.all([sessionsQ.reload(), loadConvo(target), proposalsQ.reload()]);
      window.dispatchEvent(new Event("nsched:proposals-changed"));
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setSending(false);
    }
  };

  /** ``rethrow``: the rule editor shows the error itself and stays open. */
  const decide = async (p: Proposal, path: "accept" | "reject", body: unknown, rethrow = false) => {
    setDeciding(p.id);
    try {
      const done = await api.post<Proposal>(`${base}/ai/proposals/${p.id}/${path}`, body);
      if (done.status === "stale") message.warning(`提议已失效：${done.decision_reason ?? ""}`);
      else if (done.status === "rejected") message.info("已拒绝提议");
      else message.success(`已确认，规则集更新到第 ${done.result_version} 版`);
      await refreshAll();
    } catch (err) {
      await refreshAll();
      if (rethrow) throw err;
      message.error(errorText(err));
    } finally {
      setDeciding(null);
    }
  };

  if (disabled) {
    return (
      <div className="page">
        <Empty description="AI 助手没有启用，请联系实施人员配置" />
      </div>
    );
  }

  const all = proposalsQ.data ?? [];
  const pending = all.filter((p) => p.status === "pending");
  const inConvo = new Set((convo?.proposals ?? []).map((p) => p.id));
  const elsewhere = pending.filter((p) => !inConvo.has(p.id));
  const card = (p: Proposal) => (
    <ProposalCard
      key={p.id}
      proposal={p}
      canDecide={canWrite}
      busy={deciding === p.id}
      onAccept={() => void decide(p, "accept", {})}
      onModify={() => setModifying(p)}
      onReject={() => {
        setReason("");
        setRejecting(p);
      }}
    />
  );
  const rules = ruleSetQ.data?.rules ?? [];
  const editing = modifying?.draft && rules.some((r) => r.rule.id === modifying.draft?.rule.id) ? modifying.draft : null;

  return (
    <div className="page assistant">
      {pending.length > 0 && (
        <Alert
          className="mb"
          type="info"
          showIcon
          title={`有 ${pending.length} 条规则提议等待护士长确认`}
          description="确认之前，规则不会生效。"
        />
      )}
      {!canWrite && (
        <Alert className="mb" type="info" showIcon title="只有护士长可以和 AI 助手对话、确认提议；这里可以查看提议。" />
      )}
      {!canWrite ? (
        all.length ? (
          <Space direction="vertical" className="full-width">
            {all.map(card)}
          </Space>
        ) : (
          <Empty description="还没有提议" />
        )
      ) : (
        <div className="assistant-layout">
          <div className="assistant-sessions">
            <Button block icon={<PlusOutlined />} onClick={() => void newSession()} className="mb">
              新对话
            </Button>
            <Select
              className="assistant-session-select"
              value={active ?? undefined}
              placeholder="还没有对话"
              onChange={(id: string) => setCurrent(id)}
              options={sessions.map((s) => ({ value: s.id, label: s.title ?? "新对话" }))}
              aria-label="选择对话"
            />
            <List
              className="assistant-session-list"
              size="small"
              dataSource={sessions}
              locale={{ emptyText: "还没有对话" }}
              renderItem={(s) => (
                <List.Item
                  className={s.id === active ? "active" : undefined}
                  onClick={() => setCurrent(s.id)}
                >
                  <Typography.Text ellipsis>{s.title ?? "新对话"}</Typography.Text>
                </List.Item>
              )}
            />
          </div>
          <div className="assistant-chat">
            <div className="assistant-messages" aria-live="polite">
              {!convo || convo.messages.length === 0 ? (
                <Empty
                  description={
                    <span>
                      用平常的话告诉 AI 助手科室的规则，例如：
                      <br />
                      “小刘下个月起不上夜班，到明年 3 月底”
                    </span>
                  }
                />
              ) : (
                convo.messages.map((m, i) =>
                  m.role === "event" ? (
                    <div key={i} className="msg msg-event">
                      {m.text}
                    </div>
                  ) : (
                    <div key={i} className={`msg msg-${m.role}`}>
                      {m.text}
                    </div>
                  ),
                )
              )}
              {(convo?.proposals ?? []).map((p) => card(all.find((x) => x.id === p.id) ?? p))}
              {convo?.busy && (
                <div className="msg msg-assistant muted">
                  <Spin size="small" /> AI 助手正在回答…
                </div>
              )}
              <div ref={bottom} />
            </div>
            <div className="assistant-input">
              <Input.TextArea
                value={text}
                onChange={(e) => setText(e.target.value)}
                onPressEnter={(e) => {
                  if (!e.shiftKey) {
                    e.preventDefault();
                    void send();
                  }
                }}
                maxLength={2000}
                autoSize={{ minRows: 1, maxRows: 5 }}
                placeholder="输入消息，Enter 发送，Shift+Enter 换行"
                aria-label="消息"
              />
              <Button type="primary" icon={<SendOutlined />} loading={sending} onClick={() => void send()}>
                发送
              </Button>
            </div>
            {elsewhere.length > 0 && (
              <div className="mt">
                <Typography.Title level={5}>其他对话中待确认的提议</Typography.Title>
                <Space direction="vertical" className="full-width">
                  {elsewhere.map(card)}
                </Space>
              </div>
            )}
          </div>
        </div>
      )}

      <Modal
        open={rejecting !== null}
        title="拒绝提议"
        okText="拒绝"
        okButtonProps={{ danger: true, loading: rejecting !== null && deciding === rejecting.id }}
        cancelText="取消"
        onCancel={() => setRejecting(null)}
        onOk={async () => {
          if (!rejecting) return;
          await decide(rejecting, "reject", { reason: reason.trim() || null });
          setRejecting(null);
        }}
        destroyOnHidden
      >
        <Typography.Paragraph>{rejecting?.preview.readback}</Typography.Paragraph>
        <Input.TextArea
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          maxLength={200}
          placeholder="理由（可选），AI 助手会据此调整"
          aria-label="拒绝理由"
        />
      </Modal>

      {catalogQ.data && modifying?.draft && (
        <RuleEditor
          open
          editing={editing}
          initial={editing ? null : modifying.draft}
          rules={rules}
          version={ruleSetQ.data?.version ?? 0}
          catalog={catalogQ.data}
          staff={staffQ.data ?? []}
          shifts={shiftsQ.data ?? []}
          sites={session.ward.sites}
          base={base}
          submitTitle="修改后确认提议"
          submitText="修改后确认"
          onSubmit={async (entry: RuleEntry) => {
            await decide(modifying, "accept", { entry: { rule: entry.rule, meta: entry.meta } }, true);
          }}
          onClose={() => setModifying(null)}
          onSaved={() => setModifying(null)}
        />
      )}
    </div>
  );
}
