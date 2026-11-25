// 4-tuple shift transition builder compiling to strict T05.forbid / T05.sequence (S29 T7).

import { SwapRightOutlined } from "@ant-design/icons";
import { Button, Select, Typography } from "antd";
import { useEffect, useState } from "react";

import type { RuleEntry, ShiftType } from "../../api/types";

export type TransitionRelation = "forbid" | "sequence";

function newRuleId(): string {
  const raw =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().replace(/-/g, "")
      : Math.random().toString(36).slice(2, 12);
  return `r-${raw.slice(0, 10)}`;
}

function shiftLabel(shifts: ShiftType[], code: string): string {
  return shifts.find((s) => s.code === code)?.display_name ?? code;
}

export function buildTransitionRule(
  fromCode: string,
  relation: TransitionRelation,
  toCode: string,
  shifts: ShiftType[],
): RuleEntry {
  const fromName = shiftLabel(shifts, fromCode);
  const toName = shiftLabel(shifts, toCode);
  if (relation === "forbid") {
    return {
      rule: {
        id: newRuleId(),
        template: "T05",
        priority: "hard",
        business_label: `${fromName}次日禁止排${toName}`,
        params: {
          kind: "forbid",
          from_shifts: { codes: [fromCode] },
          to_shifts: { codes: [toCode] },
        },
      },
      meta: {
        source_level: "ward",
        reason: null,
        origin: "manual",
      },
    };
  }
  return {
    rule: {
      id: newRuleId(),
      template: "T05",
      priority: "hard",
      business_label: `${fromName}次日必须排${toName}`,
      params: {
        kind: "sequence",
        steps: [{ codes: [fromCode] }, { codes: [toCode] }],
      },
    },
    meta: {
      source_level: "ward",
      reason: null,
      origin: "manual",
    },
  };
}

export interface ShiftTransitionBuilderProps {
  shifts: ShiftType[];
  onBuild: (entry: RuleEntry) => void;
}

export function ShiftTransitionBuilder({ shifts, onBuild }: ShiftTransitionBuilderProps) {
  const active = shifts.filter((s) => !s.archived);
  const defaultFrom =
    active.find((s) => Boolean(s.is_night) || s.tags.includes("night"))?.code ?? active[0]?.code ?? "";
  const defaultTo =
    active.find((s) => s.tags.includes("day") && s.code !== defaultFrom)?.code ??
    active.find((s) => s.code !== defaultFrom)?.code ??
    defaultFrom;

  const [fromCode, setFromCode] = useState<string>(defaultFrom);
  const [relation, setRelation] = useState<TransitionRelation>("forbid");
  const [toCode, setToCode] = useState<string>(defaultTo);

  useEffect(() => {
    if (!active.some((s) => s.code === fromCode) && defaultFrom) setFromCode(defaultFrom);
    if (!active.some((s) => s.code === toCode) && defaultTo) setToCode(defaultTo);
  }, [active, fromCode, toCode, defaultFrom, defaultTo]);

  const options = active.map((s) => ({ value: s.code, label: `${s.code} ${s.display_name}` }));
  const ready = Boolean(fromCode && toCode);

  return (
    <div className="shift-transition-builder mb">
      <div className="transition-row">
        <Typography.Text strong>
          <SwapRightOutlined /> 班序衔接快捷构建：
        </Typography.Text>
        <span>当排了</span>
        <Select
          size="small"
          className="transition-select"
          value={fromCode || undefined}
          options={options}
          onChange={setFromCode}
          placeholder="班种A"
          aria-label="班序前一日班种"
        />
        <span>之后，次日</span>
        <Select
          size="small"
          className="transition-relation"
          value={relation}
          options={[
            { value: "forbid", label: "禁止排" },
            { value: "sequence", label: "必须排" },
          ]}
          onChange={(v: TransitionRelation) => setRelation(v)}
          aria-label="班序衔接关系"
        />
        <Select
          size="small"
          className="transition-select"
          value={toCode || undefined}
          options={options}
          onChange={setToCode}
          placeholder="班种B"
          aria-label="班序次日班种"
        />
        <Button
          size="small"
          type="primary"
          disabled={!ready}
          onClick={() => ready && onBuild(buildTransitionRule(fromCode, relation, toCode, shifts))}
        >
          生成规则
        </Button>
      </div>
    </div>
  );
}
