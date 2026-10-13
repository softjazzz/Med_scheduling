// AI assistant: conversations and rule-change proposals (S05 AC-20). The server
// pseudonymizes what goes to the model and restores names in what comes back; this
// page only shows it. S19 requires a server preview before sending any model text.
// Nothing here writes rules except confirming a proposal.

import { PlusOutlined, SendOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Empty, Input, List, Modal, Select, Space, Spin, Tag, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError } from "../api/client";
import type {
  AiConversation,
  AiMessagePreview,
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
  const accepted = p.status === "accepted" || p.status === "accepted_modified";
  const preview = accepted && p.resolved_preview ? p.resolved_preview : p.preview;
  const entry = accepted && p.resolved_preview ? p.resolved_entry : p.draft;
  const historical = p.status === "accepted_modified" && !p.resolved_preview;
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
      {historical && <Alert type="warning" title="历史原提议；实际采用版本请查看规则历史" />}
      <div className="proposal-readback">{preview.readback}</div>
      <div className="muted">{preview.description}</div>
      {preview.before && <div className="muted">原来：{preview.before}</div>}
      <div className="muted">
        原话：“{p.quote}”（{ORIGIN_TEXT[p.origin] ?? p.origin}）
      </div>
      {entry?.meta.valid_from || entry?.meta.valid_until ? (
        <div className="muted">
          有效期：{entry.meta.valid_from ?? "现在"} 至 {entry.meta.valid_until ?? "长期"}
        </div>
      ) : null}
      {preview.warnings.length > 0 && (
        <Alert
          className="mt"
          type="warning"
          showIcon
          title={preview.warnings.map((w) => w.message).join("；")}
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
  const [privateNote, setPrivateNote] = useState("");
  const [sending, setSending] = useState(false);
  const [preview, setPreview] = useState<(AiMessagePreview & { sessionId: string }) | null>(null);
  const [deciding, setDeciding] = useState<string | null>(null);
  const [modifying, setModifying] = useState<Proposal | null>(null);
  const [rejecting, setRejecting] = useState<Proposal | null>(null);
  const [reason, setReason] = useState("");
  const [disabled, setDisabled] = useState(false);
  const requestGeneration = useRef(0);
  const bottom = useRef<HTMLDivElement>(null);
  const sessions = sessionsQ.data ?? [];
  const active = current ?? sessions[0]?.id ?? null;

  // The app keys this page by ward. Unmount/context changes invalidate responses
  // still in flight; an automatically created session within a preview does not.
  useEffect(() => () => { requestGeneration.current += 1; }, [base]);

  const selectSession = (id: string) => {
    if (sending || id === active) return;
    requestGeneration.current += 1;
    setPreview(null);
    setText("");
    setPrivateNote("");
    setCurrent(id);
  };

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
    if (sending) return;
    const generation = ++requestGeneration.current;
    setPreview(null);
    setSending(true);
    try {
      const created = await api.post<AiSession>(`${base}/ai/sessions`);
      if (generation !== requestGeneration.current) return;
      await sessionsQ.reload();
      if (generation !== requestGeneration.current) return;
      setText("");
      setPrivateNote("");
      setCurrent(created.id);
    } catch (err) {
      if (generation !== requestGeneration.current) return;
      if (err instanceof ApiError && err.status === 503) setDisabled(true);
      message.error(errorText(err));
    } finally {
      if (generation === requestGeneration.current) setSending(false);
    }
  };

  const preparePreview = async () => {
    const value = text.trim();
    if (!value || sending) return;
    const generation = ++requestGeneration.current;
    setSending(true);
    try {
      let target = active;
      if (!target) {
        const created = await api.post<AiSession>(`${base}/ai/sessions`);
        if (generation !== requestGeneration.current) return;
        target = created.id;
        setCurrent(target);
      }
      const created = await api.post<AiMessagePreview>(`${base}/ai/sessions/${target}/message-previews`, {
        text: value,
        private_note: privateNote.trim() || null,
      });
      if (generation !== requestGeneration.current) return;
      setPreview({ ...created, sessionId: target });
      await sessionsQ.reload();
    } catch (err) {
      if (generation !== requestGeneration.current) return;
      message.error(errorText(err));
    } finally {
      if (generation === requestGeneration.current) setSending(false);
    }
  };

  const confirmPreview = async () => {
    if (!preview || sending) return;
    const generation = ++requestGeneration.current;
    setSending(true);
    try {
      await api.post(`${base}/ai/sessions/${preview.sessionId}/messages`, { preview_id: preview.id });
      if (generation !== requestGeneration.current) return;
      setText("");
      setPrivateNote("");
      setPreview(null);
      await Promise.all([sessionsQ.reload(), loadConvo(preview.sessionId), proposalsQ.reload()]);
      window.dispatchEvent(new Event("nsched:proposals-changed"));
    } catch (err) {
      if (generation !== requestGeneration.current) return;
      if (err instanceof ApiError && (err.code === "AI_PREVIEW_EXPIRED" || err.code === "AI_SESSION_PRIVACY_UPGRADE_REQUIRED")) {
        setPreview(null);
      }
      message.error(errorText(err));
    } finally {
      if (generation === requestGeneration.current) setSending(false);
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
            <Button block icon={<PlusOutlined />} disabled={sending} onClick={() => void newSession()} className="mb">
              新对话
            </Button>
            <Select
              className="assistant-session-select"
              value={active ?? undefined}
              placeholder="还没有对话"
              disabled={sending}
              onChange={selectSession}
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
                  aria-disabled={sending}
                  onClick={() => selectSession(s.id)}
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
            <Typography.Text type="secondary">排班指令（将发送给 AI，请勿填写敏感原因）</Typography.Text>
            <div className="assistant-input">
              <Input.TextArea
                value={text}
                onChange={(e) => {
                  setText(e.target.value);
                  setPreview(null);
                }}
                onPressEnter={(e) => {
                  if (!e.shiftKey) {
                    e.preventDefault();
                    void preparePreview();
                  }
                }}
                maxLength={2000}
                autoSize={{ minRows: 1, maxRows: 5 }}
                placeholder="仅写排班指令，Enter 预览，Shift+Enter 换行"
                aria-label="消息"
                disabled={sending}
              />
              <Button type="primary" icon={<SendOutlined />} aria-label="预览发送内容" disabled={!text.trim()} loading={sending} onClick={() => void preparePreview()}>
                预览发送内容
              </Button>
            </div>
            <div className="mt">
              <Typography.Text type="secondary">私密备注（仅在业务侧加密留存，不发送给 AI）</Typography.Text>
              <Input.TextArea
                value={privateNote}
                onChange={(e) => {
                  setPrivateNote(e.target.value);
                  setPreview(null);
                }}
                disabled={sending}
                maxLength={2000}
                autoSize={{ minRows: 1, maxRows: 4 }}
                aria-label="私密备注（不发送给 AI）"
                placeholder="可选；健康、家庭等私密原因请只填写在此处"
              />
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
        open={preview !== null}
        title="确认发送给 AI 的内容"
        onCancel={() => { if (!sending) setPreview(null); }}
        closable={!sending}
        keyboard={!sending}
        maskClosable={!sending}
        footer={[
          <Button key="cancel" disabled={sending} onClick={() => setPreview(null)}>取消</Button>,
          <Button key="edit" disabled={sending} onClick={() => setPreview(null)}>返回修改</Button>,
          <Button key="confirm" type="primary" loading={sending} onClick={() => void confirmPreview()}>确认发送</Button>,
        ]}
        destroyOnHidden
      >
        <Alert
          type="warning"
          showIcon
          title="请逐字检查以下实际发送内容"
          description="本科室人员已代号化。请移除患者、外科室人员的姓名，以及疾病、孕期、家庭等敏感原因；系统不能自动识别所有敏感信息。"
        />
        <Typography.Paragraph className="mt" aria-label="实际发送内容" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
          {preview?.model_text}
        </Typography.Paragraph>
        <Typography.Text type="secondary">预览有效至 {preview ? new Date(preview.expires_at).toLocaleTimeString("zh-CN") : ""}；修改内容后须重新预览。</Typography.Text>
      </Modal>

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
          placeholder="私密拒绝理由（可选，仅业务侧留存）"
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
