// Rules in nursing language, grouped as in PRD F2 (S08 AC-17; editing is a later slice, S08-Q6).

import { Alert, App, Button, Card, Collapse, Empty, Space, Table, Tag, Typography } from "antd";
import { useState } from "react";

import { api } from "../api/client";
import type { RuleEntry, RuleSet, ShiftType, WardTemplate } from "../api/types";
import { useSession, wardPath } from "../context";
import { PRIORITY_TEXT, type RuleGroup, ruleGroup, SOURCE_LEVEL_TEXT } from "../labels";
import { errorText, useLoad } from "../useLoad";

const GROUPS: RuleGroup[] = ["安全覆盖", "休息与工时", "公平与意愿", "变更稳定"];

export function Rules() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const ruleSetQ = useLoad(() => api.get<RuleSet>(`${base}/rule-set`), [base]);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  const templatesQ = useLoad(() => api.get<WardTemplate[]>("/ward-templates"), []);
  const [busy, setBusy] = useState<string | null>(null);
  const rules = ruleSetQ.data?.rules ?? [];
  const emptyWard = shiftsQ.data !== undefined && shiftsQ.data.length === 0;

  const apply = async (template: string) => {
    setBusy(template);
    try {
      await api.post(`${base}/apply-template`, { template, expected_version: ruleSetQ.data?.version ?? 0 });
      message.success("已套用模板，班种和规则可以按科室情况调整");
      await Promise.all([ruleSetQ.reload(), shiftsQ.reload(), session.refreshMe()]);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="page">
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
      {ruleSetQ.data && ruleSetQ.data.version > 0 && (
        <Typography.Paragraph type="secondary">
          规则集第 {ruleSetQ.data.version} 版{ruleSetQ.data.note ? `：${ruleSetQ.data.note}` : ""}
          {ruleSetQ.data.created_by ? `（${ruleSetQ.data.created_by}）` : ""}
        </Typography.Paragraph>
      )}
      <Alert
        type="info"
        showIcon
        className="mb"
        title="规则编辑界面将在后续版本提供"
        description="目前可以通过科室模板设置规则；“必须遵守”的规则在任何情况下都不会被违反，“尽量满足”的规则按高、中、低依次优化。"
      />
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
                    { title: "规则", render: (_, r) => r.rule.business_label },
                    {
                      title: "要求",
                      render: (_, r) => {
                        const p = r.rule.priority ?? "hard";
                        return <Tag color={p === "hard" ? "red" : "blue"}>{PRIORITY_TEXT[p]}</Tag>;
                      },
                    },
                    { title: "来源", render: (_, r) => SOURCE_LEVEL_TEXT[r.meta.source_level] },
                    { title: "理由", render: (_, r) => r.meta.reason ?? "—" },
                  ]}
                />
              ) : (
                <Typography.Text type="secondary">无</Typography.Text>
              ),
            };
          })}
        />
      )}
    </div>
  );
}
