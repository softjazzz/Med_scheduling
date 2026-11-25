// 12 fill-in-the-blank nursing rule presets compiling strictly to engine RuleEntry (S29 T7).

import type { RuleEntry, ShiftType } from "../../api/types";

export type PresetId =
  | "min-coverage"
  | "night-senior"
  | "night-no-day"
  | "night-sequence"
  | "min-rest-hours"
  | "weekly-rest-days"
  | "monthly-night-cap"
  | "weekly-hours-cap"
  | "max-consecutive-nights"
  | "mentor-pairing"
  | "cross-period-fairness"
  | "monthly-full-weekend";

export interface PresetField {
  key: string;
  label: string;
  kind: "shift" | "int" | "text";
  min?: number;
  max?: number;
  required?: boolean;
  placeholder?: string;
}

export interface RulePreset {
  id: PresetId;
  order: number;
  name: string;
  template: string;
  defaultPriority: "hard" | "high" | "normal" | "low";
  summary: string;
  fields: PresetField[];
}

export const RULE_PRESETS: readonly RulePreset[] = [
  {
    id: "min-coverage",
    order: 1,
    name: "每班最低在岗人数",
    template: "T02",
    defaultPriority: "hard",
    summary: "保障每天指定班次至少在岗人数",
    fields: [
      { key: "shift", label: "班次", kind: "shift", required: true },
      { key: "min", label: "至少人数", kind: "int", min: 1, max: 100, required: true },
    ],
  },
  {
    id: "night-senior",
    order: 2,
    name: "夜班高年资（N3+）值守",
    template: "T02",
    defaultPriority: "hard",
    summary: "自动限定 N3/N4 高年资护士在岗下限",
    fields: [
      { key: "shift", label: "夜班班次", kind: "shift", required: true },
      { key: "min", label: "最少人数", kind: "int", min: 1, max: 50, required: true },
    ],
  },
  {
    id: "night-no-day",
    order: 3,
    name: "夜班次日不上白班",
    template: "T05",
    defaultPriority: "hard",
    summary: "防止夜班后次日紧接白班导致疲劳",
    fields: [
      { key: "fromShift", label: "前一日夜班", kind: "shift", required: true },
      { key: "toShift", label: "次日禁排白班", kind: "shift", required: true },
    ],
  },
  {
    id: "night-sequence",
    order: 4,
    name: "大夜后连排夜下与休息",
    template: "T05",
    defaultPriority: "hard",
    summary: "依次固定 3 步衔接：大夜 → 夜下 → 休",
    fields: [
      { key: "step1", label: "第 1 步（夜班）", kind: "shift", required: true },
      { key: "step2", label: "第 2 步（夜下）", kind: "shift", required: true },
      { key: "step3", label: "第 3 步（休息）", kind: "shift", required: true },
    ],
  },
  {
    id: "min-rest-hours",
    order: 5,
    name: "相邻两班最短间隔",
    template: "T05",
    defaultPriority: "hard",
    summary: "限制相邻两班按实际时段计算的最小休息小时数",
    fields: [{ key: "minRestHours", label: "至少间隔（小时）", kind: "int", min: 1, max: 48, required: true }],
  },
  {
    id: "weekly-rest-days",
    order: 6,
    name: "每周至少休息 N 天",
    template: "T06",
    defaultPriority: "hard",
    summary: "按自然周（周一至周日）保障最少休息天数",
    fields: [{ key: "min", label: "每周最少休息天数", kind: "int", min: 1, max: 7, required: true }],
  },
  {
    id: "monthly-night-cap",
    order: 7,
    name: "自然月夜班上限",
    template: "T06",
    defaultPriority: "hard",
    summary: "控制每人每个自然月的夜班总次数上限",
    fields: [
      { key: "shift", label: "夜班班次", kind: "shift", required: true },
      { key: "max", label: "自然月上限（次）", kind: "int", min: 1, max: 31, required: true },
    ],
  },
  {
    id: "weekly-hours-cap",
    order: 8,
    name: "每周工时上限",
    template: "T06",
    defaultPriority: "hard",
    summary: "按自然周限制工时上限（自动换算为分钟）",
    fields: [{ key: "maxHours", label: "周工时上限（小时）", kind: "int", min: 8, max: 84, required: true }],
  },
  {
    id: "max-consecutive-nights",
    order: 9,
    name: "最多连续夜班天数",
    template: "T07",
    defaultPriority: "hard",
    summary: "防止连续多日排夜班",
    fields: [
      { key: "shift", label: "夜班班次", kind: "shift", required: true },
      { key: "maxRun", label: "最多连续天数", kind: "int", min: 1, max: 14, required: true },
    ],
  },
  {
    id: "mentor-pairing",
    order: 10,
    name: "新人同班须有老师带教",
    template: "T08",
    defaultPriority: "hard",
    summary: "新人上班时同班必须有高年资老师带教（须注明理由）",
    fields: [
      { key: "menteeLabel", label: "新人标签", kind: "text", required: true, placeholder: "如 N0" },
      { key: "mentorLabel", label: "带教标签", kind: "text", required: true, placeholder: "如 N3" },
      { key: "shift", label: "适用班次", kind: "shift", required: false },
      { key: "reason", label: "规则理由", kind: "text", required: true, placeholder: "如 新人独立值班前需同班带教" },
    ],
  },
  {
    id: "cross-period-fairness",
    order: 11,
    name: "跨周期夜班/周末均衡",
    template: "T10",
    defaultPriority: "high",
    summary: "按跨周期台账累计均衡夜班或周末次数",
    fields: [
      { key: "shift", label: "均衡班次", kind: "shift", required: true },
      { key: "maxSpread", label: "允许最大差距", kind: "int", min: 0, max: 20, required: true },
      { key: "ledgerKey", label: "台账名称", kind: "text", required: false, placeholder: "如 夜班" },
    ],
  },
  {
    id: "monthly-full-weekend",
    order: 12,
    name: "每月至少一次完整双休日",
    template: "T13",
    defaultPriority: "hard",
    summary: "每人每个自然月至少获得一次完整周六+周日连休",
    fields: [
      { key: "shift", label: "休息班次", kind: "shift", required: false },
      { key: "minOccurrences", label: "每月至少次数", kind: "int", min: 1, max: 5, required: true },
    ],
  },
];

export type PresetValues = Record<string, string | number | undefined>;

function findShiftCode(shifts: ShiftType[], predicate: (s: ShiftType) => boolean, fallbackIndex = 0): string {
  return shifts.find(predicate)?.code ?? shifts[fallbackIndex]?.code ?? "";
}

function shiftName(shifts: ShiftType[], code: string): string {
  const found = shifts.find((s) => s.code === code);
  return found ? found.display_name : code;
}

function newRuleId(): string {
  const raw = typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID().replace(/-/g, "")
    : Math.random().toString(36).slice(2, 12);
  return `r-${raw.slice(0, 10)}`;
}

export function defaultPresetValues(presetId: PresetId, shifts: ShiftType[]): PresetValues {
  const active = shifts.filter((s) => !s.archived);
  const day = findShiftCode(active, (s) => s.tags.includes("day") || (s.state === "work" && !s.is_night && !s.tags.includes("night")));
  const night = findShiftCode(active, (s) => Boolean(s.is_night) || s.tags.includes("night"));
  const postNight = findShiftCode(active, (s) => s.tags.includes("post_night"), 1);
  const off =
    active.find((s) => s.tags.includes("off"))?.code ??
    findShiftCode(active, (s) => s.state === "rest" && !s.tags.includes("post_night"), Math.max(0, active.length - 1));

  switch (presetId) {
    case "min-coverage":
      return { shift: day, min: 2 };
    case "night-senior":
      return { shift: night, min: 1 };
    case "night-no-day":
      return { fromShift: night, toShift: day };
    case "night-sequence":
      return { step1: night, step2: postNight || off, step3: off };
    case "min-rest-hours":
      return { minRestHours: 11 };
    case "weekly-rest-days":
      return { min: 2 };
    case "monthly-night-cap":
      return { shift: night, max: 8 };
    case "weekly-hours-cap":
      return { maxHours: 40 };
    case "max-consecutive-nights":
      return { shift: night, maxRun: 3 };
    case "mentor-pairing":
      return {
        menteeLabel: "N0",
        mentorLabel: "N3",
        shift: day,
        reason: "新人独立值班前需高年资护士同班带教",
      };
    case "cross-period-fairness":
      return { shift: night, maxSpread: 1, ledgerKey: "夜班" };
    case "monthly-full-weekend":
      return { shift: off, minOccurrences: 1 };
  }
}

function asStr(v: string | number | undefined, fallback = ""): string {
  return typeof v === "string" ? v.trim() : v !== undefined ? String(v) : fallback;
}

function asInt(v: string | number | undefined, fallback: number): number {
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? Math.round(n) : fallback;
}

export function buildPresetEntry(presetId: PresetId, values: PresetValues, shifts: ShiftType[]): RuleEntry {
  const id = newRuleId();
  const baseMeta = {
    source_level: "ward" as const,
    reason: null as string | null,
    origin: "template" as const,
  };

  switch (presetId) {
    case "min-coverage": {
      const code = asStr(values.shift);
      const min = asInt(values.min, 2);
      return {
        rule: {
          id,
          template: "T02",
          priority: "hard",
          business_label: `${shiftName(shifts, code)}至少 ${min} 人在岗`,
          params: { shifts: { codes: code ? [code] : [] }, min },
        },
        meta: baseMeta,
      };
    }
    case "night-senior": {
      const code = asStr(values.shift);
      const min = asInt(values.min, 1);
      return {
        rule: {
          id,
          template: "T02",
          priority: "hard",
          business_label: `${shiftName(shifts, code)}至少 ${min} 名 N3+ 高年资值守`,
          params: {
            shifts: { codes: code ? [code] : [] },
            staff: { labels_any: ["N3", "N4"] },
            min,
          },
        },
        meta: baseMeta,
      };
    }
    case "night-no-day": {
      const fromCode = asStr(values.fromShift);
      const toCode = asStr(values.toShift);
      return {
        rule: {
          id,
          template: "T05",
          priority: "hard",
          business_label: `${shiftName(shifts, fromCode)}次日不上${shiftName(shifts, toCode)}`,
          params: {
            kind: "forbid",
            from_shifts: { codes: fromCode ? [fromCode] : [] },
            to_shifts: { codes: toCode ? [toCode] : [] },
          },
        },
        meta: baseMeta,
      };
    }
    case "night-sequence": {
      const s1 = asStr(values.step1);
      const s2 = asStr(values.step2);
      const s3 = asStr(values.step3);
      return {
        rule: {
          id,
          template: "T05",
          priority: "hard",
          business_label: `${shiftName(shifts, s1)}后连排${shiftName(shifts, s2)}与${shiftName(shifts, s3)}`,
          params: {
            kind: "sequence",
            steps: [
              { codes: s1 ? [s1] : [] },
              { codes: s2 ? [s2] : [] },
              { codes: s3 ? [s3] : [] },
            ],
          },
        },
        meta: baseMeta,
      };
    }
    case "min-rest-hours": {
      const minRestHours = asInt(values.minRestHours, 11);
      return {
        rule: {
          id,
          template: "T05",
          priority: "hard",
          business_label: `相邻两班至少间隔 ${minRestHours} 小时`,
          params: {
            kind: "min_rest",
            min_rest_hours: minRestHours,
          },
        },
        meta: baseMeta,
      };
    }
    case "weekly-rest-days": {
      const min = asInt(values.min, 2);
      // Spec S29-Q7: basis="rest_days" MUST NOT include the `shifts` key.
      return {
        rule: {
          id,
          template: "T06",
          priority: "hard",
          business_label: `每周至少休息 ${min} 天`,
          params: {
            basis: "rest_days",
            window: "week",
            min,
          },
        },
        meta: baseMeta,
      };
    }
    case "monthly-night-cap": {
      const code = asStr(values.shift);
      const max = asInt(values.max, 8);
      return {
        rule: {
          id,
          template: "T06",
          priority: "hard",
          business_label: `每月${shiftName(shifts, code)}不超过 ${max} 次`,
          params: {
            basis: "shifts",
            shifts: { codes: code ? [code] : [] },
            window: "month",
            max,
          },
        },
        meta: baseMeta,
      };
    }
    case "weekly-hours-cap": {
      const maxHours = asInt(values.maxHours, 40);
      return {
        rule: {
          id,
          template: "T06",
          priority: "hard",
          business_label: `每周工时不超过 ${maxHours} 小时`,
          params: {
            basis: "minutes",
            window: "week",
            max: maxHours * 60,
          },
        },
        meta: baseMeta,
      };
    }
    case "max-consecutive-nights": {
      const code = asStr(values.shift);
      const maxRun = asInt(values.maxRun, 3);
      return {
        rule: {
          id,
          template: "T07",
          priority: "hard",
          business_label: `最多连续 ${maxRun} 天${shiftName(shifts, code)}`,
          params: {
            shifts: { codes: code ? [code] : [] },
            max_run: maxRun,
          },
        },
        meta: baseMeta,
      };
    }
    case "mentor-pairing": {
      const mentee = asStr(values.menteeLabel, "N0") || "N0";
      const mentor = asStr(values.mentorLabel, "N3") || "N3";
      const shiftCode = asStr(values.shift);
      const reason = asStr(values.reason) || "新人独立值班前需高年资护士同班带教";
      return {
        rule: {
          id,
          template: "T08",
          priority: "hard",
          business_label: `${mentee} 上班须有 ${mentor} 同班带教`,
          params: {
            staff_a: { labels_any: [mentee] },
            staff_b: { labels_any: [mentor] },
            shifts: shiftCode ? { codes: [shiftCode] } : { states: ["work"] },
            mode: "mentor",
          },
        },
        meta: {
          ...baseMeta,
          reason,
        },
      };
    }
    case "cross-period-fairness": {
      const code = asStr(values.shift);
      const maxSpread = asInt(values.maxSpread, 1);
      const ledgerKey = asStr(values.ledgerKey);
      return {
        rule: {
          id,
          template: "T10",
          priority: "high",
          business_label: `${shiftName(shifts, code)}跨周期均衡（差 ≤ ${maxSpread}）`,
          params: {
            staff: { pools_any: ["rotating"] },
            shifts: { codes: code ? [code] : [] },
            max_spread: maxSpread,
            ...(ledgerKey ? { ledger_key: ledgerKey } : {}),
          },
        },
        meta: baseMeta,
      };
    }
    case "monthly-full-weekend": {
      const code = asStr(values.shift);
      const minOccurrences = asInt(values.minOccurrences, 1);
      const restStep = code ? { codes: [code] } : { tags_any: ["off"] };
      return {
        rule: {
          id,
          template: "T13",
          priority: "hard",
          business_label: `每月至少 ${minOccurrences} 次完整双休日`,
          params: {
            steps: [restStep, restStep],
            dates: { weekdays: [5] },
            window: "month",
            min_occurrences: minOccurrences,
          },
        },
        meta: baseMeta,
      };
    }
  }
}
