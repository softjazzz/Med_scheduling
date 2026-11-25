// 12 fill-in-the-blank nursing rule preset chips (S29 T7).

import { ThunderboltOutlined } from "@ant-design/icons";
import { Button, Form, Input, InputNumber, Modal, Select, Typography } from "antd";
import { useState } from "react";

import type { RuleEntry, ShiftType } from "../../api/types";
import {
  buildPresetEntry,
  defaultPresetValues,
  type PresetValues,
  RULE_PRESETS,
  type RulePreset,
} from "./rulePresets";

export interface RulePresetChipsProps {
  shifts: ShiftType[];
  onPick: (entry: RuleEntry) => void;
}

export function RulePresetChips({ shifts, onPick }: RulePresetChipsProps) {
  const [active, setActive] = useState<RulePreset | null>(null);
  const [values, setValues] = useState<PresetValues>({});

  const shiftOptions = shifts
    .filter((s) => !s.archived)
    .map((s) => ({ value: s.code, label: `${s.code} ${s.display_name}` }));

  const openPreset = (preset: RulePreset) => {
    setValues(defaultPresetValues(preset.id, shifts));
    setActive(preset);
  };

  const confirm = () => {
    if (!active) return;
    const entry = buildPresetEntry(active.id, values, shifts);
    setActive(null);
    onPick(entry);
  };

  return (
    <div className="rule-preset-chips mb">
      <div className="rule-preset-header">
        <Typography.Text strong>
          <ThunderboltOutlined /> 常用护理规则快捷芯片（12 项）
        </Typography.Text>
        <Typography.Text type="secondary">点选后填写参数，自动带入规则编辑器并由服务端校验</Typography.Text>
      </div>
      <div className="rule-preset-flow">
        {RULE_PRESETS.map((preset) => (
          <Button
            key={preset.id}
            size="small"
            className="rule-preset-chip"
            data-preset-id={preset.id}
            onClick={() => openPreset(preset)}
          >
            {preset.name}
          </Button>
        ))}
      </div>

      <Modal
        open={!!active}
        title={active ? `快捷配置：${active.name}` : ""}
        okText="带入规则编辑器"
        cancelText="取消"
        onOk={confirm}
        onCancel={() => setActive(null)}
        destroyOnHidden
        className="rule-preset-modal"
      >
        {active && (
          <Form layout="vertical">
            <Typography.Paragraph type="secondary">{active.summary}</Typography.Paragraph>
            {active.fields.map((f) => {
              const val = values[f.key];
              if (f.kind === "shift") {
                return (
                  <Form.Item key={f.key} label={f.label} required={f.required}>
                    <Select
                      allowClear={!f.required}
                      placeholder={f.required ? "请选择班次" : "不选表示全部上班班次"}
                      value={typeof val === "string" && val ? val : undefined}
                      options={shiftOptions}
                      onChange={(next: string | undefined) => setValues((prev) => ({ ...prev, [f.key]: next ?? "" }))}
                      aria-label={f.label}
                    />
                  </Form.Item>
                );
              }
              if (f.kind === "int") {
                return (
                  <Form.Item key={f.key} label={f.label} required={f.required}>
                    <InputNumber
                      min={f.min}
                      max={f.max}
                      value={typeof val === "number" ? val : undefined}
                      onChange={(next) => setValues((prev) => ({ ...prev, [f.key]: next ?? undefined }))}
                      aria-label={f.label}
                    />
                  </Form.Item>
                );
              }
              return (
                <Form.Item key={f.key} label={f.label} required={f.required}>
                  <Input
                    value={typeof val === "string" ? val : ""}
                    placeholder={f.placeholder}
                    onChange={(e) => setValues((prev) => ({ ...prev, [f.key]: e.target.value }))}
                    aria-label={f.label}
                  />
                </Form.Item>
              );
            })}
          </Form>
        )}
      </Modal>
    </div>
  );
}
