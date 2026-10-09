// Add or edit one rule (S13 AC-07, AC-08). The form follows the server's rule type
// catalog; validation errors and the plain-language description come from the server.

import { Alert, App, Card, Col, Form, Input, InputNumber, Modal, Radio, Row, Select, Typography } from "antd";
import { useEffect, useMemo, useRef, useState } from "react";

import { api, ApiError } from "../../api/client";
import type { FieldDef, RuleCheck, RuleEntry, RuleIssue, RuleType, ShiftType, Site, Staff } from "../../api/types";
import { PRIORITY_TEXT, SOURCE_LEVEL_TEXT } from "../../labels";
import { errorText } from "../../useLoad";
import {
  DateRangesEditor,
  DateSelectorEditor,
  type Selector,
  ShiftSelectorEditor,
  ShiftStepsEditor,
  StaffSelectorEditor,
} from "./SelectorEditors";

type Params = Record<string, unknown>;
type Priority = "hard" | "high" | "normal" | "low";

interface Draft {
  id: string;
  type: RuleType;
  label: string;
  priority: Priority;
  weight: number;
  sourceLevel: RuleEntry["meta"]["source_level"];
  reason: string;
  params: Params;
}

export interface EditorProps {
  open: boolean;
  /** Rule being edited; null to add a new one. */
  editing: RuleEntry | null;
  /** A new rule pre-filled from elsewhere (e.g. a history pattern, S04). */
  initial?: RuleEntry | null;
  rules: RuleEntry[];
  version: number;
  catalog: RuleType[];
  staff: Staff[];
  shifts: ShiftType[];
  sites: Site[];
  base: string;
  onClose: () => void;
  onSaved: () => void;
}

const GROUPS: RuleType["group"][] = ["安全覆盖", "休息与工时", "公平与意愿", "变更稳定"];

function typeOf(entry: RuleEntry, catalog: RuleType[]): RuleType | undefined {
  const kind = entry.rule.params.kind;
  const id = entry.rule.template === "T05" ? `T05.${String(kind)}` : entry.rule.template;
  return catalog.find((t) => t.id === id);
}

function newId(): string {
  return `r-${crypto.randomUUID().replace(/-/g, "").slice(0, 10)}`;
}

function toEntry(d: Draft): RuleEntry {
  const params = { ...d.params };
  const soft = d.priority !== "hard";
  return {
    rule: {
      id: d.id,
      template: d.type.template,
      priority: d.priority,
      ...(soft && d.weight !== 1 ? { weight: d.weight } : {}),
      business_label: d.label.trim() || "（未命名）",
      params,
    },
    meta: { source_level: d.sourceLevel, reason: d.reason.trim() || null },
  };
}

/** Which form field an issue belongs to: params field name, "label", "reason" or "". */
function issueField(issue: RuleIssue, index: number): string {
  const prefix = `rules[${index}].`;
  if (!issue.path.startsWith(prefix)) return "";
  const rest = issue.path.slice(prefix.length);
  if (rest.startsWith("meta.reason")) return "reason";
  if (rest.startsWith("rule.business_label")) return "label";
  const m = /^rule\.params\.([a-z_]+)/.exec(rest);
  return m?.[1] ?? "";
}

export function RuleEditor(props: EditorProps) {
  const { message } = App.useApp();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [check, setCheck] = useState<RuleCheck | null>(null);
  const [saving, setSaving] = useState(false);
  const seq = useRef(0);

  // initialise on open
  useEffect(() => {
    if (!props.open) return;
    setCheck(null);
    const source = props.editing ?? props.initial ?? null;
    if (source) {
      const type = typeOf(source, props.catalog);
      if (!type) return;
      setDraft({
        id: source.rule.id,
        type,
        label: source.rule.business_label,
        priority: source.rule.priority ?? "hard",
        weight: source.rule.weight ?? 1,
        sourceLevel: source.meta.source_level,
        reason: source.meta.reason ?? "",
        params: structuredClone(source.rule.params),
      });
    } else setDraft(null);
  }, [props.open, props.editing, props.initial, props.catalog]);

  const index = useMemo(() => {
    if (!draft) return -1;
    const at = props.rules.findIndex((r) => r.rule.id === draft.id);
    return at >= 0 ? at : props.rules.length;
  }, [draft, props.rules]);

  const entries = useMemo(() => {
    if (!draft) return props.rules;
    const list = props.rules.map((r) => ({ rule: r.rule, meta: r.meta }));
    const entry = toEntry(draft);
    if (index < list.length) list[index] = entry;
    else list.push(entry);
    return list;
  }, [draft, props.rules, index]);

  // live server validation
  useEffect(() => {
    if (!draft) return;
    const id = ++seq.current;
    const timer = setTimeout(() => {
      api
        .query<RuleCheck>(`${props.base}/rule-set/validate`, { rules: entries })
        .then((c) => id === seq.current && setCheck(c))
        .catch(() => undefined);
    }, 300);
    return () => clearTimeout(timer);
  }, [draft, entries, props.base]);

  const issues = (field: string, kind: "errors" | "warnings") =>
    (check?.[kind] ?? []).filter((i) => issueField(i, index) === field && i.path.startsWith(`rules[${index}]`));
  const general = (check?.errors ?? []).filter((i) => i.path.startsWith(`rules[${index}]`) && issueField(i, index) === "");
  const otherRules = (check?.errors ?? []).filter((i) => !i.path.startsWith(`rules[${index}]`));
  const description = check?.descriptions[index];

  const setParam = (name: string, value: unknown) =>
    setDraft((d) => {
      if (!d) return d;
      const params = { ...d.params };
      if (value === undefined || value === null) delete params[name];
      else params[name] = value;
      return { ...d, params };
    });

  const save = async () => {
    if (!draft) return;
    if (!draft.label.trim()) {
      message.warning("请填写规则名称");
      return;
    }
    setSaving(true);
    try {
      await api.put(`${props.base}/rule-set`, {
        expected_version: props.version,
        rules: entries,
        note: `${props.editing ? "修改" : "新增"}规则：${draft.label.trim()}`,
      });
      message.success("规则已保存为新版本");
      props.onSaved();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) message.error("规则已被他人修改，请关闭后刷新再试");
      else message.error(errorText(err));
    } finally {
      setSaving(false);
    }
  };

  const fieldEditor = (f: FieldDef) => {
    const value = draft?.params[f.name];
    switch (f.kind) {
      case "staff":
        return (
          <StaffSelectorEditor
            value={value as Selector | undefined}
            onChange={(v) => setParam(f.name, v)}
            staff={props.staff}
            allowAll={!f.required}
          />
        );
      case "shifts":
        return (
          <ShiftSelectorEditor
            value={value as Selector | undefined}
            onChange={(v) => setParam(f.name, v)}
            shifts={props.shifts}
            sites={props.sites}
            allowAny={!f.required}
          />
        );
      case "dates":
        return <DateSelectorEditor value={value as Selector | undefined} onChange={(v) => setParam(f.name, v)} />;
      case "int":
        return (
          <InputNumber
            min={f.min ?? undefined}
            max={f.max ?? undefined}
            value={value as number | undefined}
            onChange={(v) => setParam(f.name, v ?? undefined)}
            placeholder={f.required ? "必填" : "不限"}
            aria-label={f.label}
          />
        );
      case "hours":
        return (
          <InputNumber
            min={0}
            step={1}
            value={typeof value === "number" ? value / 60 : undefined}
            onChange={(v) => setParam(f.name, v === null || v === undefined ? undefined : Math.round(v * 60))}
            placeholder="不填"
            addonAfter="小时"
            aria-label={f.label}
          />
        );
      case "enum":
        return (
          <Radio.Group
            value={value}
            onChange={(e) => setParam(f.name, e.target.value)}
            options={f.options}
            aria-label={f.label}
          />
        );
      case "shift_steps":
        return (
          <ShiftStepsEditor
            value={(value as Selector[] | undefined) ?? []}
            onChange={(v) => setParam(f.name, v)}
            shifts={props.shifts}
            sites={props.sites}
            min={f.min ?? 2}
            max={f.max ?? 7}
          />
        );
      case "date_ranges":
        return (
          <DateRangesEditor
            value={(value as { start: string; end: string }[] | undefined) ?? []}
            onChange={(v) => setParam(f.name, v)}
          />
        );
      case "text":
        return (
          <Input
            value={(value as string | undefined) ?? ""}
            onChange={(e) => setParam(f.name, e.target.value.trim() ? e.target.value.trim() : undefined)}
            placeholder={f.help ?? ""}
            aria-label={f.label}
          />
        );
    }
  };

  const status = (field: string) => {
    const errs = issues(field, "errors");
    const warns = issues(field, "warnings");
    return {
      validateStatus: errs.length ? ("error" as const) : warns.length ? ("warning" as const) : undefined,
      help: errs.length || warns.length ? [...errs, ...warns].map((i) => i.message).join("；") : undefined,
    };
  };

  const chooseType = (type: RuleType) =>
    setDraft({
      id: newId(),
      type,
      label: "",
      priority: type.default_priority,
      weight: 1,
      sourceLevel: "ward",
      reason: "",
      params: structuredClone(type.defaults),
    });

  return (
    <Modal
      open={props.open}
      title={props.editing ? "修改规则" : draft ? `新增规则：${draft.type.name}` : "新增规则：选择规则类型"}
      width={760}
      onCancel={props.onClose}
      okText="保存为新版本"
      cancelText="取消"
      onOk={save}
      okButtonProps={{ disabled: !draft, loading: saving }}
      destroyOnHidden
      className="rule-editor"
    >
      {!draft ? (
        <div className="rule-types">
          {GROUPS.map((group) => (
            <div key={group}>
              <Typography.Title level={5}>{group}</Typography.Title>
              <Row gutter={[8, 8]}>
                {props.catalog
                  .filter((t) => t.group === group)
                  .map((t) => (
                    <Col key={t.id} xs={24} sm={12}>
                      <Card size="small" hoverable onClick={() => chooseType(t)} className="rule-type-card">
                        <b>{t.name}</b>
                        <div className="muted">{t.description}</div>
                      </Card>
                    </Col>
                  ))}
              </Row>
            </div>
          ))}
        </div>
      ) : (
        <Form layout="vertical">
          <Alert
            type={check && !check.valid ? "error" : "info"}
            className="mb"
            showIcon
            title={description ?? "正在生成规则说明…"}
            description={general.map((g) => g.message).join("；") || undefined}
          />
          <Form.Item label="规则名称（护士长看到的名称）" required {...status("label")}>
            <Input
              value={draft.label}
              onChange={(e) => setDraft({ ...draft, label: e.target.value })}
              maxLength={80}
              placeholder="如：周末白班至少 2 人"
              aria-label="规则名称"
              addonAfter={
                description ? (
                  <a onClick={() => setDraft({ ...draft, label: description.slice(0, 80) })}>用说明</a>
                ) : undefined
              }
            />
          </Form.Item>
          {draft.type.fields.map((f) => (
            <Form.Item key={f.name} label={f.label} required={f.required} extra={f.help ?? undefined} {...status(f.name)}>
              {fieldEditor(f)}
            </Form.Item>
          ))}
          <Row gutter={12}>
            <Col xs={24} md={12}>
              <Form.Item label="要求">
                <Select
                  value={draft.priority}
                  onChange={(v: Priority) => setDraft({ ...draft, priority: v })}
                  options={(draft.type.soft_only ? ["high", "normal", "low"] : ["hard", "high", "normal", "low"]).map(
                    (p) => ({ value: p, label: PRIORITY_TEXT[p] }),
                  )}
                  aria-label="要求"
                />
              </Form.Item>
            </Col>
            {draft.priority !== "hard" && (
              <Col xs={24} md={12}>
                <Form.Item label="同一层内的权重" extra="同一层的“尽量满足”规则之间，权重越大越优先">
                  <InputNumber min={1} max={1000} value={draft.weight} onChange={(v) => setDraft({ ...draft, weight: v ?? 1 })} />
                </Form.Item>
              </Col>
            )}
            <Col xs={24} md={12}>
              <Form.Item label="来源">
                <Select
                  value={draft.sourceLevel}
                  onChange={(v: Draft["sourceLevel"]) => setDraft({ ...draft, sourceLevel: v })}
                  options={Object.entries(SOURCE_LEVEL_TEXT).map(([value, label]) => ({ value, label }))}
                  aria-label="来源"
                />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item label="理由" extra="配对类规则和针对个别人员的规则必须注明理由" {...status("reason")}>
            <Input.TextArea
              value={draft.reason}
              onChange={(e) => setDraft({ ...draft, reason: e.target.value })}
              maxLength={200}
              autoSize={{ minRows: 1, maxRows: 3 }}
              aria-label="理由"
            />
          </Form.Item>
          {otherRules.length > 0 && (
            <Alert
              type="warning"
              showIcon
              title="其他规则有问题，需要一起修正后才能保存"
              description={otherRules.map((i) => i.message).join("；")}
            />
          )}
        </Form>
      )}
    </Modal>
  );
}
