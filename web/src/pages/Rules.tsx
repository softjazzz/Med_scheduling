// Rules in nursing language, grouped as in PRD F2, with editing, version history,
// fixed soft objective order, rule governance switches, 12 preset chips & 4-tuple transition builder
// (S08 AC-17; S13 AC-06..11; S29 T7).

import {
  DeleteOutlined,
  EditOutlined,
  HistoryOutlined,
  LockOutlined,
  PlusOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Collapse,
  Drawer,
  Empty,
  List,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import { useState } from "react";

import { api, ApiError } from "../api/client";
import type { S43RuleGovernanceResponse } from "../api/s43bTypes";
import type {
  RuleAttention,
  RuleEntry,
  RuleGovernanceResponse,
  RuleSet,
  RuleSetVersionSummary,
  RuleType,
  ShiftType,
  Staff,
  WardTemplate,
} from "../api/types";
import { RuleEditor } from "../components/rule-editor/RuleEditor";
import { RulePresetChips } from "../components/rule-editor/RulePresetChips";
import { ShiftTransitionBuilder } from "../components/rule-editor/ShiftTransitionBuilder";
import { RuleGovernancePanel } from "../components/RuleGovernancePanel";
import { isUpperRuleLocked } from "../components/s43bHelpers";
import { useSession, wardPath } from "../context";
import {
  ATTENTION_TEXT,
  ORIGIN_TEXT,
  PRIORITY_TEXT,
  type RuleGroup,
  ruleGroup,
  SOURCE_LEVEL_TEXT,
} from "../labels";
import { errorText, useLoad } from "../useLoad";

const GROUPS: RuleGroup[] = ["安全覆盖", "休息与工时", "公平与意愿", "变更稳定"];

function validity(r: RuleEntry): string {
  const { valid_from: from, valid_until: until } = r.meta;
  if (!from && !until) return "长期";
  return `${from ?? "现在"} 至 ${until ?? "长期"}`;
}

export function Rules() {
  const session = useSession();
  const { message, modal } = App.useApp();
  const base = wardPath(session);
  const ruleSetQ = useLoad(() => api.get<RuleSet>(`${base}/rule-set`), [base]);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff`), [base]);
  const templatesQ = useLoad(() => api.get<WardTemplate[]>("/ward-templates"), []);
  const catalogQ = useLoad(() => api.get<RuleType[]>("/rule-types"), []);
  const govQ = useLoad(() => api.get<RuleGovernanceResponse>(`${base}/rule-governance`), [base]);
  const attentionQ = useLoad(
    () => api.get<{ on: string; items: RuleAttention[] }>(`${base}/rule-set/attention`),
    [base, ruleSetQ.data?.version],
  );
  const attention = attentionQ.data?.items ?? [];
  const flags = (id: string) => attention.filter((a) => a.rule_id === id);
  const [busy, setBusy] = useState<string | null>(null);
  const [editor, setEditor] = useState<{ open: boolean; editing: RuleEntry | null; initial: RuleEntry | null }>({
    open: false,
    editing: null,
    initial: null,
  });
  const [historyOpen, setHistoryOpen] = useState(false);
  const [versions, setVersions] = useState<RuleSetVersionSummary[]>([]);
  const [viewing, setViewing] = useState<RuleSet | null>(null);

  const gov = govQ.data as S43RuleGovernanceResponse | undefined;
  const strictMonotonicEnforced = Boolean(gov?.strict_monotonic_enforced);
  const rules = ruleSetQ.data?.rules ?? [];
  const version = ruleSetQ.data?.version ?? 0;
  const emptyWard = shiftsQ.data !== undefined && shiftsQ.data.length === 0;
  const canEdit = session.canWrite && !emptyWard;

  const afterChange = async () => {
    await Promise.all([ruleSetQ.reload(), session.refreshMe()]);
  };

  const saveRules = async (next: RuleEntry[], note: string) => {
    await api.put(`${base}/rule-set`, {
      expected_version: version,
      rules: next.map((r) => ({ rule: r.rule, meta: r.meta })),
      note,
    });
    await afterChange();
  };

  const apply = async (template: string) => {
    setBusy(template);
    try {
      await api.post(`${base}/apply-template`, { template, expected_version: version });
      message.success("已套用模板，班种和规则可以按科室情况调整");
      await Promise.all([ruleSetQ.reload(), shiftsQ.reload(), session.refreshMe()]);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const remove = (entry: RuleEntry) =>
    modal.confirm({
      title: `删除规则“${entry.rule.business_label}”？`,
      content: "删除会保存为规则集的新版本，可以在版本历史中恢复。",
      okText: "删除",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        try {
          await saveRules(rules.filter((r) => r.rule.id !== entry.rule.id), `删除规则：${entry.rule.business_label}`);
          message.success("已删除");
        } catch (err) {
          if (err instanceof ApiError && err.code === "UPPER_RULE_LOCKED") {
            message.error("已启用「上层规则只能加严」，仅护理部可修改或删除国家/院级规则");
          } else {
            message.error(errorText(err));
          }
        }
      },
    });

  const openHistory = async () => {
    setHistoryOpen(true);
    setViewing(null);
    try {
      setVersions(await api.get<RuleSetVersionSummary[]>(`${base}/rule-set/versions`));
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const restore = async (v: number) => {
    try {
      const old = await api.get<RuleSet>(`${base}/rule-set/versions/${v}`);
      await saveRules(old.rules, `恢复到第 ${v} 版`);
      message.success(`已把第 ${v} 版恢复为新版本`);
      setHistoryOpen(false);
    } catch (err) {
      if (err instanceof ApiError && err.code === "UPPER_RULE_LOCKED") {
        message.error("已启用「上层规则只能加严」，恢复该历史版本会修改已锁定的国家/院级规则，仅护理部可操作");
      } else {
        message.error(errorText(err));
      }
    }
  };

  return (
    <div className="page">
      {gov?.soft_objective_order && gov.soft_objective_order.length > 0 && (
        <div className="soft-objective-bar mb" role="region" aria-label="固定软目标优先顺序">
          <div className="soft-objective-title">
            <Typography.Text strong>固定软目标优先顺序</Typography.Text>
            <Tag color="geekblue">院方固定顺序，不可调序</Tag>
          </div>
          <div className="soft-objective-flow">
            {gov.soft_objective_order.map((item, idx) => (
              <span key={item.key} className="soft-objective-step">
                <Tag color="blue">
                  {item.rank}. {item.label}
                </Tag>
                {idx < gov.soft_objective_order.length - 1 && <span className="soft-objective-arrow">→</span>}
              </span>
            ))}
          </div>
        </div>
      )}

      {gov && (
        <RuleGovernancePanel
          wardGov={gov}
          onWardGovReload={async () => {
            await govQ.reload();
          }}
        />
      )}

      {strictMonotonicEnforced && session.me.role !== "nursing_dept" && session.me.role !== "nurse" && (
        <Alert
          type="info"
          showIcon
          className="mb"
          data-testid="rules-upper-locked-banner"
          title="已启用「上层规则只能加严」：国家与院级规则已锁定，仅护理部可修改或删除；本病区仍可新增更严格的科室或个人规则。"
        />
      )}

      {emptyWard && session.canWrite && (
        <Card size="small" title="科室还没有班种：选择一个模板开始" className="mb">
          <Space wrap>
            {(templatesQ.data ?? []).map((t) => (
              <Button key={t.id} loading={busy === t.id} onClick={() => void apply(t.id)} title={t.description}>
                {t.name}
              </Button>
            ))}
          </Space>
        </Card>
      )}
      {attention.length > 0 && (
        <Alert
          type="warning"
          showIcon
          className="mb"
          title={`有 ${attention.length} 项规则需要关注`}
          description={
            <ul className="attention-list">
              {attention.map((a) => (
                <li key={`${a.rule_id}-${a.kind}`}>
                  <Tag color={a.kind === "review_due" ? "gold" : "red"}>{ATTENTION_TEXT[a.kind]}</Tag>
                  {a.business_label}（{a.kind === "review_due" ? "复核日" : "到期日"} {a.date}）
                </li>
              ))}
            </ul>
          }
        />
      )}

      {canEdit && (shiftsQ.data?.length ?? 0) > 0 && (
        <>
          <RulePresetChips
            shifts={shiftsQ.data ?? []}
            onPick={(entry) => setEditor({ open: true, editing: null, initial: entry })}
          />
          <ShiftTransitionBuilder
            shifts={shiftsQ.data ?? []}
            onBuild={(entry) => setEditor({ open: true, editing: null, initial: entry })}
          />
        </>
      )}

      <div className="toolbar">
        {canEdit && (
          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => setEditor({ open: true, editing: null, initial: null })}
          >
            新增规则
          </Button>
        )}
        <Button icon={<HistoryOutlined />} onClick={() => void openHistory()} disabled={version === 0}>
          版本历史
        </Button>
        {version > 0 && (
          <Typography.Text type="secondary">
            第 {version} 版{ruleSetQ.data?.note ? `：${ruleSetQ.data.note}` : ""}
            {ruleSetQ.data?.created_by ? `（${ruleSetQ.data.created_by}）` : ""}
          </Typography.Text>
        )}
      </div>
      <Typography.Paragraph type="secondary">
        “必须遵守”的规则在任何情况下都不会被违反；“尽量满足”的规则按高、中、低依次优化。修改规则后，已生成的班表会提示需要重新生成。
      </Typography.Paragraph>
      {rules.length === 0 ? (
        <Empty description="还没有规则" />
      ) : (
        <Collapse
          defaultActiveKey={GROUPS}
          items={GROUPS.map((group) => {
            const items = rules.filter((r) => ruleGroup(r) === group);
            return {
              key: group,
              label: `${group}（${items.length}）`,
              children: items.length ? (
                <Table<RuleEntry>
                  size="small"
                  rowKey={(r) => r.rule.id}
                  pagination={false}
                  scroll={{ x: true }}
                  dataSource={items}
                  columns={[
                    {
                      title: "规则",
                      className: "wrap-cell",
                      render: (_, r) => (
                        <div>
                          <div>{r.rule.business_label}</div>
                          <div className="muted rule-description">{r.description}</div>
                        </div>
                      ),
                    },
                    {
                      title: "要求",
                      render: (_, r) => {
                        const p = r.rule.priority ?? "hard";
                        return <Tag color={p === "hard" ? "red" : "blue"}>{PRIORITY_TEXT[p]}</Tag>;
                      },
                    },
                    {
                      title: "来源",
                      render: (_, r) => {
                        const lockedUpper = isUpperRuleLocked(
                          r.meta.source_level,
                          strictMonotonicEnforced,
                          session.me.role,
                        );
                        return (
                          <div>
                            <Space size={4} wrap>
                              <span>{SOURCE_LEVEL_TEXT[r.meta.source_level]}</span>
                              {lockedUpper && (
                                <Tag
                                  color="orange"
                                  icon={<LockOutlined />}
                                  data-testid={`rule-upper-lock-tag-${r.rule.id}`}
                                >
                                  上层锁定
                                </Tag>
                              )}
                            </Space>
                            <div className="muted">{ORIGIN_TEXT[r.meta.origin ?? "manual"]}</div>
                          </div>
                        );
                      },
                    },
                    {
                      title: "理由",
                      render: (_, r) => (
                        <span>
                          {r.meta.reason ?? "—"}
                          {r.meta.reason_sensitive && session.canWrite && <Tag className="ml">隐私</Tag>}
                          {r.meta.quote && (
                            <Tooltip title={`原话：${r.meta.quote}`}>
                              <Tag className="ml">原话</Tag>
                            </Tooltip>
                          )}
                        </span>
                      ),
                    },
                    {
                      title: "有效期",
                      render: (_, r) => (
                        <div>
                          <div>{validity(r)}</div>
                          {r.meta.review_on && <div className="muted">复核日 {r.meta.review_on}</div>}
                          {flags(r.rule.id).map((a) => (
                            <Tag key={a.kind} color={a.kind === "review_due" ? "gold" : "red"}>
                              {ATTENTION_TEXT[a.kind]}
                            </Tag>
                          ))}
                        </div>
                      ),
                    },
                    {
                      title: "确认",
                      render: (_, r) =>
                        r.meta.confirmed_at ? (
                          <div>
                            <div>{r.confirmed_by_name ?? "—"}</div>
                            <div className="muted">{new Date(r.meta.confirmed_at).toLocaleDateString("zh-CN")}</div>
                          </div>
                        ) : (
                          "—"
                        ),
                    },
                    ...(canEdit
                      ? [
                          {
                            title: "操作",
                            render: (_: unknown, r: RuleEntry) => {
                              const lockedUpper = isUpperRuleLocked(
                                r.meta.source_level,
                                strictMonotonicEnforced,
                                session.me.role,
                              );
                              const lockTip = lockedUpper
                                ? "已启用「上层规则只能加严」，仅护理部可修改或删除国家/院级规则"
                                : undefined;
                              return (
                                <Space>
                                  <Tooltip title={lockTip}>
                                    <Button
                                      size="small"
                                      icon={<EditOutlined />}
                                      disabled={lockedUpper}
                                      aria-label={`修改 ${r.rule.business_label}`}
                                      data-testid={`rule-edit-btn-${r.rule.id}`}
                                      onClick={() => setEditor({ open: true, editing: r, initial: null })}
                                    />
                                  </Tooltip>
                                  <Tooltip title={lockTip}>
                                    <Button
                                      size="small"
                                      danger
                                      icon={<DeleteOutlined />}
                                      disabled={lockedUpper}
                                      aria-label={`删除 ${r.rule.business_label}`}
                                      data-testid={`rule-delete-btn-${r.rule.id}`}
                                      onClick={() => remove(r)}
                                    />
                                  </Tooltip>
                                </Space>
                              );
                            },
                          },
                        ]
                      : []),
                  ]}
                />
              ) : (
                <Typography.Text type="secondary">无</Typography.Text>
              ),
            };
          })}
        />
      )}

      {catalogQ.data && (
        <RuleEditor
          open={editor.open}
          editing={editor.editing}
          initial={editor.initial}
          rules={rules}
          version={version}
          catalog={catalogQ.data}
          staff={staffQ.data ?? []}
          shifts={shiftsQ.data ?? []}
          sites={session.ward.sites}
          base={base}
          onClose={() => setEditor({ open: false, editing: null, initial: null })}
          onSaved={() => {
            setEditor({ open: false, editing: null, initial: null });
            void afterChange();
          }}
        />
      )}

      <Drawer title="规则集版本历史" open={historyOpen} onClose={() => setHistoryOpen(false)} size={520}>
        {viewing ? (
          <div>
            <Button className="mb" onClick={() => setViewing(null)}>
              返回列表
            </Button>
            <Typography.Title level={5}>第 {viewing.version} 版</Typography.Title>
            <List
              size="small"
              dataSource={viewing.rules}
              renderItem={(r) => (
                <List.Item>
                  <div>
                    <div>
                      {r.rule.business_label} <Tag>{PRIORITY_TEXT[r.rule.priority ?? "hard"]}</Tag>
                    </div>
                    <div className="muted">{r.description}</div>
                  </div>
                </List.Item>
              )}
            />
          </div>
        ) : (
          <List
            dataSource={versions}
            renderItem={(v) => (
              <List.Item
                actions={[
                  <a key="view" onClick={() => void api.get<RuleSet>(`${base}/rule-set/versions/${v.version}`).then(setViewing)}>
                    查看
                  </a>,
                  ...(session.canWrite && v.version !== version
                    ? [
                        <a key="restore" onClick={() => void restore(v.version)}>
                          恢复为新版本
                        </a>,
                      ]
                    : []),
                ]}
              >
                <List.Item.Meta
                  title={`第 ${v.version} 版${v.version === version ? "（当前）" : ""}`}
                  description={`${v.note ?? ""} · ${v.rule_count} 条 · ${v.created_by} · ${new Date(v.created_at).toLocaleString("zh-CN")}`}
                />
              </List.Item>
            )}
          />
        )}
      </Drawer>
    </div>
  );
}
