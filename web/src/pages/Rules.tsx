// Rules in nursing language, grouped as in PRD F2, with editing, version history,
// fixed soft objective order, rule governance switches, 12 preset chips & 4-tuple transition builder
// (S08 AC-17; S13 AC-06..11; S29 T7).

import {
  DeleteOutlined,
  EditOutlined,
  HistoryOutlined,
  LockOutlined,
  PlusOutlined,
  SafetyCertificateOutlined,
  UnlockOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Collapse,
  Drawer,
  Empty,
  InputNumber,
  List,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import { useEffect, useState } from "react";

import { api } from "../api/client";
import type {
  GovernanceEffectiveEntry,
  GovernanceKey,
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
import { useSession, wardPath } from "../context";
import {
  ATTENTION_TEXT,
  GOVERNANCE_SOURCE_TEXT,
  ORIGIN_TEXT,
  PRIORITY_TEXT,
  type RuleGroup,
  ruleGroup,
  SOURCE_LEVEL_TEXT,
} from "../labels";
import { errorText, useLoad } from "../useLoad";

const GROUPS: RuleGroup[] = ["安全覆盖", "休息与工时", "公平与意愿", "变更稳定"];

interface GovernanceItemDef {
  key: GovernanceKey;
  label: string;
  kind: "bool" | "int";
  unit?: string;
  min?: number;
  max?: number;
  neverDelegatable?: boolean;
}

const GOVERNANCE_ITEMS: readonly GovernanceItemDef[] = [
  { key: "pregnancy_prohibition_enabled", label: "孕哺禁排硬开关", kind: "bool", neverDelegatable: true },
  { key: "independent_duty_check_enabled", label: "独立值班资质校验开关", kind: "bool", neverDelegatable: true },
  { key: "department_load_balance_enabled", label: "大科负荷均衡开关", kind: "bool" },
  { key: "emergency_tier2_tier3_enabled", label: "应急二值+三值开关", kind: "bool", neverDelegatable: true },
  { key: "night_interval_hours", label: "夜班最小间隔", kind: "int", unit: "小时", min: 12, max: 96 },
  { key: "monthly_night_max", label: "自然月夜班上限", kind: "int", unit: "次", min: 1, max: 31 },
  { key: "daily_work_minutes_max", label: "单日工时上限", kind: "int", unit: "分钟", min: 240, max: 1440 },
  { key: "consecutive_night_max", label: "连续夜班上限", kind: "int", unit: "天", min: 1, max: 7 },
  { key: "mentor_capacity", label: "带教容量（1 师带实习生）", kind: "int", unit: "人", min: 1, max: 5 },
];

function isFullGovernanceEntry(v: unknown): v is GovernanceEffectiveEntry {
  return typeof v === "object" && v !== null && "value" in v;
}

function readGovValue(gov: RuleGovernanceResponse | undefined, key: GovernanceKey): boolean | number | undefined {
  const raw = gov?.effective?.[key];
  if (raw === undefined) return undefined;
  return isFullGovernanceEntry(raw) ? raw.value : raw;
}

function readGovEntry(gov: RuleGovernanceResponse | undefined, key: GovernanceKey): GovernanceEffectiveEntry | null {
  const raw = gov?.effective?.[key];
  return isFullGovernanceEntry(raw) ? raw : null;
}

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
  const [govDraft, setGovDraft] = useState<Partial<Record<GovernanceKey, boolean | number>>>({});
  const [govDirtyKeys, setGovDirtyKeys] = useState<Set<GovernanceKey>>(new Set());
  const [govWhitelist, setGovWhitelist] = useState<string[] | null>(null);
  const [govSaving, setGovSaving] = useState(false);

  const gov = govQ.data;
  const isNurse = session.me.role === "nurse";
  const isNursingDept = session.me.role === "nursing_dept";
  // Governance editability MUST come from server's `can_edit_ward_governance` (not session.canWrite).
  const canEditGovernance = Boolean(gov?.can_edit_ward_governance);

  useEffect(() => {
    if (!gov) return;
    const next: Partial<Record<GovernanceKey, boolean | number>> = {};
    for (const item of GOVERNANCE_ITEMS) {
      const val = readGovValue(gov, item.key);
      if (val !== undefined) next[item.key] = val;
    }
    setGovDraft(next);
    setGovDirtyKeys(new Set());
    setGovWhitelist(gov.ward_overridable_keys ?? null);
  }, [gov]);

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
          message.error(errorText(err));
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
      message.error(errorText(err));
    }
  };

  const updateGovField = (key: GovernanceKey, value: boolean | number) => {
    setGovDraft((prev) => ({ ...prev, [key]: value }));
    setGovDirtyKeys((prev) => {
      const next = new Set(prev);
      next.add(key);
      return next;
    });
  };

  const whitelistChanged =
    isNursingDept &&
    govWhitelist !== null &&
    JSON.stringify([...govWhitelist].sort()) !== JSON.stringify([...(gov?.ward_overridable_keys ?? [])].sort());

  const saveGovernance = async () => {
    if (!gov || !canEditGovernance) return;
    const payload: Record<string, unknown> = {
      expected_version: gov.ward_record_version ?? 0,
    };
    for (const key of govDirtyKeys) {
      const val = govDraft[key];
      if (val !== undefined) payload[key] = val;
    }
    if (whitelistChanged && govWhitelist !== null) {
      payload.ward_overridable_keys = govWhitelist;
    }
    if (Object.keys(payload).length <= 1) {
      message.info("没有需要保存的治理开关改动");
      return;
    }
    setGovSaving(true);
    try {
      await api.put(`/rule-governance/scopes/ward/${session.ward.id}`, payload);
      message.success("治理开关配置已保存");
      await govQ.reload();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setGovSaving(false);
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
        <Collapse
          size="small"
          className="governance-panel mb"
          items={[
            {
              key: "governance",
              label: (
                <Space wrap size={6}>
                  <SafetyCertificateOutlined />
                  <span>硬规则治理开关与核心参数</span>
                  {canEditGovernance ? (
                    <Tag color="green">可编辑</Tag>
                  ) : (
                    <Tag>只读</Tag>
                  )}
                  {!isNurse && gov.ward_overridable_keys && (
                    <Typography.Text type="secondary">
                      （病区可调项：{gov.ward_overridable_keys.length} 项）
                    </Typography.Text>
                  )}
                </Space>
              ),
              children: (
                <div>
                  <div className="governance-grid">
                    {GOVERNANCE_ITEMS.map((item) => {
                      const entry = readGovEntry(gov, item.key);
                      const val = govDraft[item.key] ?? readGovValue(gov, item.key);
                      const locked = entry ? entry.locked_for_ward : true;
                      const editable = canEditGovernance && (isNursingDept || !locked);
                      return (
                        <div key={item.key} className="governance-item" data-gov-key={item.key}>
                          <div className="governance-item-head">
                            <Typography.Text strong>{item.label}</Typography.Text>
                            {!isNurse && entry && (
                              <Space size={4} wrap>
                                <Tag>{GOVERNANCE_SOURCE_TEXT[entry.source_level] ?? entry.source_level}</Tag>
                                {entry.locked_for_ward ? (
                                  <Tag color="default" icon={<LockOutlined />}>
                                    已锁定
                                  </Tag>
                                ) : (
                                  <Tag color="green" icon={<UnlockOutlined />}>
                                    病区可调
                                  </Tag>
                                )}
                              </Space>
                            )}
                          </div>
                          <div className="governance-item-control">
                            {item.kind === "bool" ? (
                              <Switch
                                size="small"
                                checked={Boolean(val)}
                                disabled={!editable}
                                onChange={(checked) => updateGovField(item.key, checked)}
                                aria-label={item.label}
                              />
                            ) : (
                              <InputNumber
                                size="small"
                                min={item.min}
                                max={item.max}
                                value={typeof val === "number" ? val : undefined}
                                disabled={!editable}
                                addonAfter={item.unit}
                                onChange={(n) => typeof n === "number" && updateGovField(item.key, n)}
                                aria-label={item.label}
                              />
                            )}
                            {isNursingDept && !item.neverDelegatable && govWhitelist !== null && (
                              <Checkbox
                                checked={govWhitelist.includes(item.key)}
                                onChange={(e) => {
                                  const checked = e.target.checked;
                                  setGovWhitelist((prev) => {
                                    const set = new Set(prev ?? []);
                                    if (checked) set.add(item.key);
                                    else set.delete(item.key);
                                    return [...set].sort();
                                  });
                                }}
                              >
                                允许病区微调
                              </Checkbox>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  {canEditGovernance && (
                    <div className="governance-actions mt">
                      <Button
                        type="primary"
                        size="small"
                        loading={govSaving}
                        disabled={govDirtyKeys.size === 0 && !whitelistChanged}
                        onClick={() => void saveGovernance()}
                      >
                        保存治理配置
                      </Button>
                    </div>
                  )}
                </div>
              ),
            },
          ]}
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
                      render: (_, r) => (
                        <div>
                          <div>{SOURCE_LEVEL_TEXT[r.meta.source_level]}</div>
                          <div className="muted">{ORIGIN_TEXT[r.meta.origin ?? "manual"]}</div>
                        </div>
                      ),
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
                            render: (_: unknown, r: RuleEntry) => (
                              <Space>
                                <Button
                                  size="small"
                                  icon={<EditOutlined />}
                                  aria-label={`修改 ${r.rule.business_label}`}
                                  onClick={() => setEditor({ open: true, editing: r, initial: null })}
                                />
                                <Button
                                  size="small"
                                  danger
                                  icon={<DeleteOutlined />}
                                  aria-label={`删除 ${r.rule.business_label}`}
                                  onClick={() => remove(r)}
                                />
                              </Space>
                            ),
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
