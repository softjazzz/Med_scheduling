// Editors for the engine's selectors (S13). They only shape the parameters;
// whether a rule is valid is decided by the server.

import { MinusCircleOutlined, PlusOutlined } from "@ant-design/icons";
import { Alert, Button, Checkbox, DatePicker, Radio, Select, Space, Switch } from "antd";
import dayjs from "dayjs";

import type { ShiftType, Site, Staff } from "../../api/types";
import { POOL_TEXT } from "../../labels";

export type Selector = Record<string, unknown>;

const TAGS: { value: string; label: string }[] = [
  { value: "day", label: "白班类" },
  { value: "evening", label: "小夜（晚班）类" },
  { value: "night", label: "夜班类" },
  { value: "admin", label: "行政班" },
  { value: "standby", label: "备班" },
  { value: "post_night", label: "夜下" },
  { value: "off", label: "休息类" },
];
const STATES = [
  { value: "work", label: "所有上班班次" },
  { value: "rest", label: "休息" },
  { value: "leave", label: "假" },
];
const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"].map((label, value) => ({ value, label: `周${label}` }));
const MONTH_ORDINALS = ["第一个", "第二个", "第三个", "第四个", "第五个"];
const MONTHLY_NTH_WEEKDAYS = MONTH_ORDINALS.flatMap((ordinalLabel, ordinalIndex) =>
  WEEKDAYS.map((weekday) => ({
    value: `${ordinalIndex + 1}:${weekday.value}`,
    label: `${ordinalLabel}${weekday.label}`,
  })),
);

const arr = (v: unknown): string[] => (Array.isArray(v) ? (v as string[]) : []);

function valuesText(values: unknown, options: { value: string; label: string }[]): string {
  return arr(values).map((v) => options.find((option) => option.value === v)?.label ?? v).join("、");
}

// -- staff ----------------------------------------------------------------------------

type StaffMode = "all" | "labels" | "pools" | "ids";

function staffMode(v: Selector | undefined): StaffMode {
  if (!v) return "all";
  if ("ids" in v) return "ids";
  if ("labels_any" in v || "labels_all" in v) return "labels";
  if ("pools_any" in v) return "pools";
  return "all";
}

export function StaffSelectorEditor({
  value,
  onChange,
  staff,
  allowAll = true,
}: {
  value: Selector | undefined;
  onChange: (v: Selector | undefined) => void;
  staff: Staff[];
  allowAll?: boolean;
}) {
  const mode = staffMode(value);
  const labels = [...new Set(staff.flatMap((s) => s.labels ?? []))].sort();
  const people = staff.map((s) => ({ value: s.code, label: `${s.name}（${s.code}）` }));
  const exclude = arr(value?.exclude_ids);
  const withExclude = (base: Selector): Selector => (exclude.length ? { ...base, exclude_ids: exclude } : base);
  const allLabels = value && "labels_all" in value;
  const hidden: string[] = [];
  if (mode !== "ids" && arr(value?.ids).length) hidden.push(`指定人员：${valuesText(value?.ids, people)}`);
  if ((mode !== "labels" || allLabels) && arr(value?.labels_any).length) {
    hidden.push(`任一层级或技能：${arr(value?.labels_any).join("、")}`);
  }
  if ((mode !== "labels" || !allLabels) && arr(value?.labels_all).length) {
    hidden.push(`同时具备层级或技能：${arr(value?.labels_all).join("、")}`);
  }
  if (mode !== "pools" && arr(value?.pools_any).length) {
    hidden.push(`人员池：${valuesText(value?.pools_any, Object.entries(POOL_TEXT).map(([v, label]) => ({ value: v, label })))}`);
  }
  if (mode === "ids" && exclude.length) hidden.push(`排除人员：${valuesText(exclude, people)}`);
  return (
    <Space direction="vertical" className="full">
      <Radio.Group
        value={mode}
        onChange={(e) => {
          const next = e.target.value as StaffMode;
          if (next === "all") onChange(exclude.length ? { exclude_ids: exclude } : undefined);
          else if (next === "labels") onChange(withExclude({ labels_any: [] }));
          else if (next === "pools") onChange(withExclude({ pools_any: [] }));
          else onChange(withExclude({ ids: [] }));
        }}
        options={[
          ...(allowAll ? [{ value: "all", label: "所有人" }] : []),
          { value: "labels", label: "按层级或技能" },
          { value: "pools", label: "按人员池" },
          { value: "ids", label: "指定人员" },
        ]}
      />
      {mode === "labels" && (
        <Space wrap>
          <Select
            mode="tags"
            className="selector-input"
            placeholder="如 N3、N4、ICU"
            value={arr(allLabels ? value?.labels_all : value?.labels_any)}
            options={labels.map((l) => ({ value: l, label: l }))}
            onChange={(v: string[]) => onChange({ ...(value ?? {}), ...(allLabels ? { labels_all: v } : { labels_any: v }) })}
            aria-label="层级或技能"
          />
          <span>
            <Switch
              size="small"
              checked={!!allLabels}
              onChange={(on) => {
                const list = arr(allLabels ? value?.labels_all : value?.labels_any);
                const base = { ...(value ?? {}) };
                delete base.labels_any;
                delete base.labels_all;
                onChange({ ...base, ...(on ? { labels_all: list } : { labels_any: list }) });
              }}
            />{" "}
            须同时具备
          </span>
        </Space>
      )}
      {mode === "pools" && (
        <Select
          mode="multiple"
          className="selector-input"
          value={arr(value?.pools_any)}
          options={Object.entries(POOL_TEXT).map(([v, l]) => ({ value: v, label: l }))}
          onChange={(v: string[]) => onChange(withExclude({ pools_any: v }))}
          aria-label="人员池"
        />
      )}
      {mode === "ids" && (
        <Select
          mode="multiple"
          showSearch
          optionFilterProp="label"
          className="selector-input"
          placeholder="选择人员"
          value={arr(value?.ids)}
          options={people}
          onChange={(v: string[]) => onChange({ ...(value ?? {}), ids: v })}
          aria-label="指定人员"
        />
      )}
      {mode !== "ids" && (
        <Select
          mode="multiple"
          showSearch
          optionFilterProp="label"
          allowClear
          className="selector-input"
          placeholder="排除人员（可选）"
          value={exclude}
          options={people}
          onChange={(v: string[]) => {
            const base: Selector = { ...(value ?? {}) };
            delete base.exclude_ids;
            if (v.length) base.exclude_ids = v;
            onChange(Object.keys(base).length ? base : undefined);
          }}
          aria-label="排除人员"
        />
      )}
      {hidden.length > 0 && (
        <div role="note" aria-label="人员附加筛选条件">
          <Alert type="info" showIcon title="同时还限定以下条件（编辑时保留）" description={hidden.join("；")} />
        </div>
      )}
    </Space>
  );
}

// -- shifts ---------------------------------------------------------------------------

type ShiftMode = "any" | "codes" | "tags" | "states";

function shiftMode(v: Selector | undefined): ShiftMode {
  if (!v) return "any";
  if ("codes" in v) return "codes";
  if ("tags_any" in v) return "tags";
  if ("states" in v) return "states";
  return "any";
}

export function ShiftSelectorEditor({
  value,
  onChange,
  shifts,
  sites,
  allowAny = false,
}: {
  value: Selector | undefined;
  onChange: (v: Selector | undefined) => void;
  shifts: ShiftType[];
  sites: Site[];
  allowAny?: boolean;
}) {
  const mode = shiftMode(value);
  const siteList = arr(value?.sites);
  const withSites = (base: Selector): Selector => (siteList.length ? { ...base, sites: siteList } : base);
  const hidden: string[] = [];
  if (mode !== "codes" && arr(value?.codes).length) {
    hidden.push(`指定班种：${valuesText(value?.codes, shifts.map((s) => ({ value: s.code, label: `${s.code} ${s.display_name}` })))}`);
  }
  if (mode !== "tags" && arr(value?.tags_any).length) hidden.push(`班次属性：${valuesText(value?.tags_any, TAGS)}`);
  if (mode !== "states" && arr(value?.states).length) hidden.push(`班次状态：${valuesText(value?.states, STATES)}`);
  if (sites.length <= 1 && siteList.length) {
    hidden.push(`院区：${valuesText(siteList, sites.map((s) => ({ value: s.code, label: s.name })))}`);
  }
  return (
    <Space direction="vertical" className="full">
      <Radio.Group
        value={mode}
        onChange={(e) => {
          const next = e.target.value as ShiftMode;
          if (next === "any") onChange(siteList.length ? { sites: siteList } : undefined);
          else if (next === "codes") onChange(withSites({ codes: [] }));
          else if (next === "tags") onChange(withSites({ tags_any: [] }));
          else onChange(withSites({ states: ["work"] }));
        }}
        options={[
          ...(allowAny ? [{ value: "any", label: "不限" }] : []),
          { value: "codes", label: "指定班种" },
          { value: "tags", label: "按班次属性" },
          { value: "states", label: "上班 / 休息" },
        ]}
      />
      {mode === "codes" && (
        <Select
          mode="multiple"
          className="selector-input"
          placeholder="选择班种"
          value={arr(value?.codes)}
          options={shifts.map((s) => ({ value: s.code, label: `${s.code} ${s.display_name}` }))}
          onChange={(v: string[]) => onChange({ ...(value ?? {}), codes: v })}
          aria-label="班种"
        />
      )}
      {mode === "tags" && (
        <Select
          mode="multiple"
          className="selector-input"
          value={arr(value?.tags_any)}
          options={TAGS}
          onChange={(v: string[]) => onChange({ ...(value ?? {}), tags_any: v })}
          aria-label="班次属性"
        />
      )}
      {mode === "states" && (
        <Select
          mode="multiple"
          className="selector-input"
          value={arr(value?.states)}
          options={STATES}
          onChange={(v: string[]) => onChange(withSites({ states: v }))}
          aria-label="上班或休息"
        />
      )}
      {sites.length > 1 && (
        <Select
          mode="multiple"
          allowClear
          className="selector-input"
          placeholder="只限某些院区的班次（可选）"
          value={siteList}
          options={sites.map((s) => ({ value: s.code, label: s.name }))}
          onChange={(v: string[]) => {
            const base: Selector = { ...(value ?? {}) };
            delete base.sites;
            if (v.length) base.sites = v;
            onChange(Object.keys(base).length ? base : undefined);
          }}
          aria-label="院区"
        />
      )}
      {hidden.length > 0 && (
        <div role="note" aria-label="班次附加筛选条件">
          <Alert type="info" showIcon title="同时还限定以下条件（编辑时保留）" description={hidden.join("；")} />
        </div>
      )}
    </Space>
  );
}

// -- dates ----------------------------------------------------------------------------

type DateMode = "all" | "weekdays" | "monthly_nth_weekdays" | "range" | "dates";

type MonthlyNthWeekday = { ordinal: number; weekday: number };

function dateMode(v: Selector | undefined): DateMode {
  if (!v) return "all";
  if ("monthly_nth_weekdays" in v) return "monthly_nth_weekdays";
  if ("weekdays" in v) return "weekdays";
  if ("range" in v) return "range";
  if ("dates" in v) return "dates";
  return "all";
}

export function DateSelectorEditor({
  value,
  onChange,
}: {
  value: Selector | undefined;
  onChange: (v: Selector | undefined) => void;
}) {
  const mode = dateMode(value);
  const holidays = value?.holidays as boolean | undefined;
  const withHolidays = (base: Selector): Selector | undefined => {
    const out = holidays === undefined ? base : { ...base, holidays };
    return Object.keys(out).length ? out : undefined;
  };
  const range = value?.range as { start: string; end: string } | undefined;
  return (
    <Space direction="vertical" className="full">
      <Radio.Group
        value={mode}
        onChange={(e) => {
          const next = e.target.value as DateMode;
          if (next === "all") onChange(withHolidays({}));
          else if (next === "weekdays") onChange(withHolidays({ weekdays: [] }));
          else if (next === "monthly_nth_weekdays") onChange(withHolidays({ monthly_nth_weekdays: [] }));
          else if (next === "range") onChange(withHolidays({ range: undefined }));
          else onChange(withHolidays({ dates: [] }));
        }}
        options={[
          { value: "all", label: "每天" },
          { value: "weekdays", label: "每周几" },
          { value: "monthly_nth_weekdays", label: "每月第 N 个星期几" },
          { value: "range", label: "日期区间" },
          { value: "dates", label: "指定日期" },
        ]}
      />
      {mode === "weekdays" && (
        <Checkbox.Group
          value={(value?.weekdays as number[] | undefined) ?? []}
          options={WEEKDAYS}
          onChange={(v) => onChange({ ...(value ?? {}), weekdays: (v as number[]).sort() })}
        />
      )}
      {mode === "monthly_nth_weekdays" && (
        <Select
          mode="multiple"
          className="selector-input"
          placeholder="选择一个或多个固定日期"
          value={((value?.monthly_nth_weekdays as MonthlyNthWeekday[] | undefined) ?? []).map(
            (item) => `${item.ordinal}:${item.weekday}`,
          )}
          options={MONTHLY_NTH_WEEKDAYS}
          onChange={(selected: string[]) => {
            const monthly_nth_weekdays = selected
              .map((item) => {
                const [ordinal, weekday] = item.split(":");
                return { ordinal: Number(ordinal), weekday: Number(weekday) };
              })
              .sort((a, b) => a.ordinal - b.ordinal || a.weekday - b.weekday);
            onChange({ ...(value ?? {}), monthly_nth_weekdays });
          }}
          aria-label="每月第 N 个星期几"
        />
      )}
      {mode === "range" && (
        <DatePicker.RangePicker
          value={range ? [dayjs(range.start), dayjs(range.end)] : null}
          onChange={(v) =>
            onChange({
              ...(value ?? {}),
              range:
                v && v[0] && v[1]
                  ? { start: v[0].format("YYYY-MM-DD"), end: v[1].format("YYYY-MM-DD") }
                  : undefined,
            })
          }
          aria-label="日期区间"
        />
      )}
      {mode === "dates" && (
        <DatePicker
          multiple
          className="selector-input"
          value={arr(value?.dates).map((d) => dayjs(d))}
          onChange={(v) =>
            onChange({
              ...(value ?? {}),
              dates: (v ?? []).map((d) => d.format("YYYY-MM-DD")).sort(),
            })
          }
          aria-label="指定日期"
        />
      )}
      <Radio.Group
        size="small"
        value={holidays === undefined ? "any" : holidays ? "only" : "exclude"}
        onChange={(e) => {
          const base: Selector = { ...(value ?? {}) };
          delete base.holidays;
          if (e.target.value === "only") base.holidays = true;
          if (e.target.value === "exclude") base.holidays = false;
          onChange(Object.keys(base).length ? base : undefined);
        }}
        options={[
          { value: "any", label: "节假日不限" },
          { value: "only", label: "只看节假日" },
          { value: "exclude", label: "不含节假日" },
        ]}
      />
    </Space>
  );
}

// -- lists ----------------------------------------------------------------------------

export function ShiftStepsEditor({
  value,
  onChange,
  shifts,
  sites,
  min,
  max,
  firstLabel = "上",
}: {
  value: Selector[];
  onChange: (v: Selector[]) => void;
  shifts: ShiftType[];
  sites: Site[];
  min: number;
  max: number;
  firstLabel?: string;
}) {
  return (
    <Space direction="vertical" className="full">
      {value.map((step, i) => (
        <div key={i} className="step-row">
          <span className="step-index">{i === 0 ? firstLabel : `第 ${i + 1} 天`}</span>
          <ShiftSelectorEditor
            value={step}
            shifts={shifts}
            sites={sites}
            onChange={(v) => onChange(value.map((s, j) => (j === i ? (v ?? {}) : s)))}
          />
          {value.length > min && (
            <Button
              type="text"
              aria-label="删除这一步"
              icon={<MinusCircleOutlined />}
              onClick={() => onChange(value.filter((_, j) => j !== i))}
            />
          )}
        </div>
      ))}
      {value.length < max && (
        <Button icon={<PlusOutlined />} onClick={() => onChange([...value, { codes: [] }])}>
          再加一天
        </Button>
      )}
    </Space>
  );
}

export function DateRangesEditor({
  value,
  onChange,
}: {
  value: { start: string; end: string }[];
  onChange: (v: { start: string; end: string }[]) => void;
}) {
  return (
    <Space direction="vertical" className="full">
      {value.map((r, i) => (
        <Space key={i}>
          <DatePicker.RangePicker
            value={[dayjs(r.start), dayjs(r.end)]}
            onChange={(v) =>
              v &&
              v[0] &&
              v[1] &&
              onChange(
                value.map((x, j) =>
                  j === i ? { start: v[0]!.format("YYYY-MM-DD"), end: v[1]!.format("YYYY-MM-DD") } : x,
                ),
              )
            }
          />
          <Button type="text" aria-label="删除区间" icon={<MinusCircleOutlined />} onClick={() => onChange(value.filter((_, j) => j !== i))} />
        </Space>
      ))}
      <DatePicker.RangePicker
        value={null}
        placeholder={["新增区间开始", "结束"]}
        onChange={(v) =>
          v && v[0] && v[1] && onChange([...value, { start: v[0].format("YYYY-MM-DD"), end: v[1].format("YYYY-MM-DD") }])
        }
        aria-label="新增日期区间"
      />
    </Space>
  );
}
