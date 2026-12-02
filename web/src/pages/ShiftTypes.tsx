// Shift types: list, add, edit, archive (S15; S29 T6 template lock, winter/summer & perf).
// Validation is the server's.

import { LockOutlined, MinusCircleOutlined, PlusOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  ColorPicker,
  Form,
  Input,
  InputNumber,
  List,
  Modal,
  Radio,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  TimePicker,
  Tooltip,
} from "antd";
import dayjs from "dayjs";
import { useState } from "react";

import { api, ApiError } from "../api/client";
import type { RuleSet, ShiftSegment, ShiftType } from "../api/types";
import { HospitalShiftTemplatesTab } from "../components/HospitalShiftTemplatesTab";
import { useSession, wardPath } from "../context";
import { hours } from "../labels";
import { errorText, useLoad } from "../useLoad";

const STATE_TEXT = { work: "上班", rest: "休息", leave: "假" } as const;
const TAG_OPTIONS = [
  { value: "day", label: "白班类" },
  { value: "evening", label: "小夜（晚班）类" },
  { value: "night", label: "夜班类" },
  { value: "admin", label: "行政班" },
  { value: "standby", label: "备班" },
  { value: "post_night", label: "夜下" },
  { value: "off", label: "休息类" },
  { value: "leave", label: "休假" },
  { value: "public_holiday", label: "公休" },
  { value: "training", label: "外出培训" },
];
const PERF_FORBIDDEN_TAGS = new Set(["off", "leave", "training", "public_holiday"]);
const TRI = [
  { value: "default", label: "按类型默认" },
  { value: "yes", label: "计入" },
  { value: "no", label: "不计入" },
];

type Segment = ShiftSegment;

interface Draft {
  id: string | null;
  version: number;
  template_id: string | null;
  locked_fields: string[];
  code: string;
  display_name: string;
  color: string;
  state: ShiftType["state"];
  segments: Segment[];
  summer_enabled: boolean;
  summer_start_mmdd: string;
  summer_end_mmdd: string;
  summer_segments: Segment[];
  paid_minutes: number;
  paidTouched: boolean;
  tags: string[];
  site: string | null;
  rest: "default" | "yes" | "no";
  work: "default" | "yes" | "no";
  is_night: boolean;
  night_allowance_eligible: boolean;
  overtime_eligible: boolean;
  perf_eligible: boolean;
  perf_group: string;
  note: string;
  sort_order: number;
}

function isPerfForbidden(state: ShiftType["state"], tags: string[]): boolean {
  return state === "rest" || state === "leave" || tags.some((t) => PERF_FORBIDDEN_TAGS.has(t));
}

function segmentMinutes(segments: Segment[]): number {
  return segments.reduce((sum, s) => {
    const [sh = 0, sm = 0] = s.start.split(":").map(Number);
    const [eh = 0, em = 0] = s.end.split(":").map(Number);
    let d = eh * 60 + em - (sh * 60 + sm);
    if (d <= 0) d += 24 * 60; // crosses midnight
    return sum + (s.start === s.end ? 0 : d);
  }, 0);
}

function formatSegments(segments: Segment[] | null | undefined): string {
  if (!segments || segments.length === 0) return "—";
  return segments.map((g) => `${g.day_offset === 1 ? "次日" : ""}${g.start}–${g.end}`).join("，");
}

const tri = (v: boolean | null | undefined): Draft["rest"] => (v === true ? "yes" : v === false ? "no" : "default");
const fromTri = (v: Draft["rest"]) => (v === "yes" ? true : v === "no" ? false : null);

function draftOf(s: ShiftType | null): Draft {
  if (!s) {
    return {
      id: null,
      version: 0,
      template_id: null,
      locked_fields: [],
      code: "",
      display_name: "",
      color: "#4096ff",
      state: "work",
      segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
      summer_enabled: false,
      summer_start_mmdd: "05-01",
      summer_end_mmdd: "09-30",
      summer_segments: [],
      paid_minutes: 480,
      paidTouched: false,
      tags: [],
      site: null,
      rest: "default",
      work: "default",
      is_night: false,
      night_allowance_eligible: false,
      overtime_eligible: false,
      perf_eligible: true,
      perf_group: "",
      note: "",
      sort_order: 100,
    };
  }
  const forbidden = isPerfForbidden(s.state, s.tags);
  return {
    id: s.id,
    version: s.version,
    template_id: s.template_id ?? null,
    locked_fields: s.locked_fields ?? [],
    code: s.code,
    display_name: s.display_name,
    color: s.color,
    state: s.state,
    segments: s.segments.map((g) => ({ ...g })),
    summer_enabled: Boolean(s.winter_summer_schedule?.enabled),
    summer_start_mmdd: s.winter_summer_schedule?.summer_start_mmdd ?? "05-01",
    summer_end_mmdd: s.winter_summer_schedule?.summer_end_mmdd ?? "09-30",
    summer_segments: (s.summer_segments ?? []).map((g) => ({ ...g })),
    paid_minutes: s.paid_minutes,
    paidTouched: true,
    tags: s.tags,
    site: s.site,
    rest: tri(s.counts_as_rest_day),
    work: tri(s.counts_as_work_day),
    is_night: Boolean(s.is_night),
    night_allowance_eligible: Boolean(s.night_allowance_eligible),
    overtime_eligible: Boolean(s.overtime_eligible),
    perf_eligible: forbidden ? false : (s.perf_eligible ?? true),
    perf_group: s.perf_group ?? "",
    note: s.note ?? "",
    sort_order: s.sort_order,
  };
}

export function ShiftTypes() {
  const session = useSession();
  const { message, modal } = App.useApp();
  const base = wardPath(session);
  const [showArchived, setShowArchived] = useState(false);
  const shiftsQ = useLoad(
    () => api.get<ShiftType[]>(`${base}/shift-types${showArchived ? "?include_archived=true" : ""}`),
    [base, showArchived],
  );
  const [draft, setDraft] = useState<Draft | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [activeTab, setActiveTab] = useState<"ward" | "templates">("ward");
  const canWrite = session.canWrite;
  const isNurse = session.me.role === "nurse";

  const set = (patch: Partial<Draft>) =>
    setDraft((d) => {
      if (!d) return d;
      const next = { ...d, ...patch };
      if (!next.paidTouched && (patch.segments || patch.state)) {
        next.paid_minutes = next.state === "work" ? segmentMinutes(next.segments) : 0;
      }
      if (patch.state && patch.state !== "work") {
        next.segments = [];
        next.summer_segments = [];
        next.summer_enabled = false;
      }
      if (isPerfForbidden(next.state, next.tags)) {
        next.perf_eligible = false;
      }
      return next;
    });

  const isLocked = (fieldName: string): boolean => {
    if (!draft?.template_id) return false;
    return draft.locked_fields.length === 0 || draft.locked_fields.includes(fieldName);
  };

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    setErrors({});
    try {
      if (draft.id && draft.template_id) {
        // Template-derived shifts only allow editing 4 ward-level display fields (S29-Q5).
        await api.patch(`${base}/shift-types/${draft.id}`, {
          expected_version: draft.version,
          display_name: draft.display_name,
          color: draft.color,
          note: draft.note.trim() ? draft.note.trim() : null,
          sort_order: draft.sort_order,
        });
      } else {
        const hasSummer = draft.state === "work" && (draft.summer_enabled || draft.summer_segments.length > 0);
        const body = {
          display_name: draft.display_name,
          color: draft.color,
          state: draft.state,
          segments: draft.segments,
          summer_segments: hasSummer && draft.summer_segments.length > 0 ? draft.summer_segments : null,
          winter_summer_schedule:
            draft.state === "work" && draft.summer_enabled
              ? {
                  enabled: true,
                  summer_start_mmdd: draft.summer_start_mmdd.trim() || null,
                  summer_end_mmdd: draft.summer_end_mmdd.trim() || null,
                }
              : null,
          paid_minutes: draft.paid_minutes,
          tags: draft.tags,
          site: draft.site,
          counts_as_rest_day: fromTri(draft.rest),
          counts_as_work_day: fromTri(draft.work),
          is_night: draft.is_night,
          night_allowance_eligible: draft.night_allowance_eligible,
          overtime_eligible: draft.overtime_eligible,
          perf_eligible: isPerfForbidden(draft.state, draft.tags) ? false : draft.perf_eligible,
          perf_group: draft.perf_group.trim() ? draft.perf_group.trim() : null,
          note: draft.note.trim() ? draft.note.trim() : null,
          sort_order: draft.sort_order,
        };
        if (draft.id) await api.patch(`${base}/shift-types/${draft.id}`, { expected_version: draft.version, ...body });
        else await api.post(`${base}/shift-types`, { code: draft.code.trim(), ...body });
      }
      message.success("班种已保存");
      setDraft(null);
      await Promise.all([shiftsQ.reload(), session.refreshMe()]);
    } catch (err) {
      if (err instanceof ApiError && err.errors.length) {
        const byField: Record<string, string> = {};
        for (const e of err.errors) {
          const field = (e.path ?? "shift").split(/[.[]/)[0] || "shift";
          byField[field] = byField[field] ? `${byField[field]}；${e.message}` : e.message;
        }
        setErrors(byField);
      } else if (err instanceof ApiError && err.code === "VERSION_CONFLICT") {
        message.error("班种已被他人修改，请关闭后刷新再试");
      } else message.error(errorText(err));
    } finally {
      setSaving(false);
    }
  };

  const archive = (s: ShiftType) =>
    modal.confirm({
      title: `停用班种“${s.code} ${s.display_name}”？`,
      content: "停用后不能再排这个班种；历史班表仍然显示它。",
      okText: "停用",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        try {
          await api.post(`${base}/shift-types/${s.id}/archive`, { expected_version: s.version });
          message.success("已停用");
          await Promise.all([shiftsQ.reload(), session.refreshMe()]);
        } catch (err) {
          if (err instanceof ApiError && err.code === "RULES_WOULD_BREAK") {
            const rules = await api.get<RuleSet>(`${base}/rule-set`).catch(() => null);
            const labels = new Map((rules?.rules ?? []).map((r) => [r.rule.id, r.rule.business_label]));
            const ids = [...new Set(err.errors.map((e) => (e as { rule_id?: string }).rule_id ?? ""))];
            modal.error({
              title: "这个班种还被规则使用，不能停用",
              content: (
                <List
                  size="small"
                  header="请先修改或删除这些规则："
                  dataSource={ids.map((id) => labels.get(id) ?? id)}
                  renderItem={(label) => <List.Item>{label}</List.Item>}
                />
              ),
            });
          } else message.error(errorText(err));
        }
      },
    });

  const field = (name: string) =>
    errors[name] ? { validateStatus: "error" as const, help: errors[name] } : {};

  const templateLocked = Boolean(draft?.template_id);
  const perfForbidden = draft ? isPerfForbidden(draft.state, draft.tags) : false;

  const wardContent = (
    <>
      <div className="toolbar">
        {canWrite && (
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setDraft(draftOf(null))}>
            新增班种
          </Button>
        )}
        <span>
          <Switch size="small" checked={showArchived} onChange={setShowArchived} /> 显示已停用
        </span>
      </div>
      <Table
        size="small"
        rowKey="id"
        loading={shiftsQ.loading}
        scroll={{ x: true }}
        pagination={false}
        dataSource={shiftsQ.data ?? []}
        columns={[
          {
            title: "班种",
            render: (_, s) => (
              <div>
                <span>
                  <i className="swatch" style={{ background: s.color }} /> {s.code} {s.display_name}
                  {s.archived && <Tag className="ml">已停用</Tag>}
                </span>
                {s.note && <div className="muted">{s.note}</div>}
              </div>
            ),
          },
          {
            title: "来源",
            render: (_, s) =>
              s.template_id ? (
                <Tag color="blue" icon={<LockOutlined />}>
                  护理部锁定
                </Tag>
              ) : (
                <Tag>病区私有</Tag>
              ),
          },
          { title: "类型", render: (_, s) => STATE_TEXT[s.state] },
          {
            title: "时段",
            render: (_, s) => (
              <div>
                <div>{formatSegments(s.segments)}</div>
                {s.summer_segments && s.summer_segments.length > 0 && (
                  <div className="muted">
                    夏
                    {s.winter_summer_schedule?.enabled &&
                    s.winter_summer_schedule.summer_start_mmdd &&
                    s.winter_summer_schedule.summer_end_mmdd
                      ? `（${s.winter_summer_schedule.summer_start_mmdd}~${s.winter_summer_schedule.summer_end_mmdd}）`
                      : ""}
                    ：{formatSegments(s.summer_segments)}
                  </div>
                )}
              </div>
            ),
          },
          { title: "计入工时(时)", render: (_, s) => hours(s.paid_minutes) },
          { title: "属性", render: (_, s) => s.tags.map((t) => <Tag key={t}>{TAG_OPTIONS.find((o) => o.value === t)?.label ?? t}</Tag>) },
          ...(!isNurse
            ? [
                {
                  title: "绩效与标记",
                  render: (_: unknown, s: ShiftType) => {
                    const hasPerfInfo = s.perf_eligible !== undefined;
                    return (
                      <Space size={[4, 4]} wrap>
                        {hasPerfInfo && (
                          <Tag color={s.perf_eligible ? "green" : "default"}>
                            绩效：{s.perf_eligible ? "参与" : "不参与"}
                          </Tag>
                        )}
                        {s.perf_group && <Tag color="geekblue">{s.perf_group}</Tag>}
                        {s.is_night && <Tag color="purple">夜班</Tag>}
                        {s.night_allowance_eligible && <Tag color="gold">夜班费</Tag>}
                        {s.overtime_eligible && <Tag color="volcano">加班</Tag>}
                      </Space>
                    );
                  },
                },
              ]
            : []),
          { title: "院区", render: (_, s) => session.ward.sites.find((x) => x.code === s.site)?.name ?? "全部" },
          ...(canWrite
            ? [
                {
                  title: "操作",
                  render: (_: unknown, s: ShiftType) =>
                    s.archived ? null : (
                      <Space>
                        <Button size="small" aria-label={`修改 ${s.code}`} onClick={() => setDraft(draftOf(s))}>
                          修改
                        </Button>
                        {s.template_id ? (
                          <Tooltip title="护理部锁定模板班种不可在病区停用">
                            <Button size="small" danger disabled aria-label={`停用 ${s.code}`}>
                              停用
                            </Button>
                          </Tooltip>
                        ) : (
                          <Button size="small" danger aria-label={`停用 ${s.code}`} onClick={() => archive(s)}>
                            停用
                          </Button>
                        )}
                      </Space>
                    ),
                },
              ]
            : []),
        ]}
      />
    </>
  );

  return (
    <div className="page">
      {isNurse ? (
        wardContent
      ) : (
        <Tabs
          activeKey={activeTab}
          onChange={(k) => setActiveTab(k as "ward" | "templates")}
          data-testid="shifts-page-tabs"
          items={[
            {
              key: "ward",
              label: "病区班种",
              children: wardContent,
            },
            {
              key: "templates",
              label: "护理部班种模板",
              children: (
                <HospitalShiftTemplatesTab
                  active={activeTab === "templates"}
                  onSynced={() => void shiftsQ.reload()}
                />
              ),
            },
          ]}
        />
      )}

      <Modal
        open={!!draft}
        title={draft?.id ? `修改班种 ${draft.code}` : "新增班种"}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        onOk={save}
        onCancel={() => {
          setDraft(null);
          setErrors({});
        }}
        destroyOnHidden
        className="shift-editor"
      >
        {draft && (
          <Form layout="vertical">
            {templateLocked && (
              <Alert
                type="info"
                showIcon
                className="mb"
                title="护理部锁定模板：仅可修改显示名称、颜色、备注与排序"
              />
            )}
            {errors.shift && <Alert type="error" showIcon className="mb" title={errors.shift} />}
            <Space wrap align="start">
              <Form.Item label="代码" required {...field("code")} extra={draft.id ? "代码不能修改" : "如 A、N、长白"}>
                <Input
                  value={draft.code}
                  disabled={!!draft.id}
                  maxLength={16}
                  onChange={(e) => set({ code: e.target.value })}
                  aria-label="班种代码"
                  className="code-input"
                />
              </Form.Item>
              <Form.Item label="名称" required {...field("display_name")}>
                <Input value={draft.display_name} maxLength={32} onChange={(e) => set({ display_name: e.target.value })} aria-label="班种名称" />
              </Form.Item>
              <Form.Item label="颜色" {...field("color")}>
                <ColorPicker
                  value={draft.color}
                  disabledAlpha
                  onChange={(c) => set({ color: c.toHexString().slice(0, 7) })}
                  aria-label="颜色"
                />
              </Form.Item>
            </Space>
            <Form.Item label="备注" {...field("note")}>
              <Input
                value={draft.note}
                maxLength={200}
                placeholder="可选，如本科室班次说明"
                onChange={(e) => set({ note: e.target.value })}
                aria-label="备注"
              />
            </Form.Item>
            <Form.Item label="类型" {...field("state")}>
              <Radio.Group
                value={draft.state}
                disabled={isLocked("state")}
                onChange={(e) => set({ state: e.target.value as Draft["state"] })}
                options={Object.entries(STATE_TEXT).map(([value, label]) => ({ value, label }))}
              />
            </Form.Item>
            {draft.state === "work" && (
              <Form.Item label="时段（选择开始日；结束早于开始表示跨零点；两头班加两个时段）" {...field("segments")}>
                <Space direction="vertical">
                  {draft.segments.map((seg, i) => (
                    <Space key={i} wrap>
                      <Radio.Group
                        value={seg.day_offset}
                        disabled={isLocked("segments")}
                        options={[{ value: 0, label: "当天" }, { value: 1, label: "次日" }]}
                        onChange={(event) => set({ segments: draft.segments.map((x, j) => (j === i ? { ...x, day_offset: event.target.value as number } : x)) })}
                        aria-label={`时段${i + 1}开始日期`}
                        optionType="button"
                        buttonStyle="solid"
                        size="small"
                      />
                      <TimePicker
                        format="HH:mm"
                        minuteStep={5}
                        allowClear={false}
                        disabled={isLocked("segments")}
                        value={dayjs(seg.start, "HH:mm")}
                        onChange={(t) => t && set({ segments: draft.segments.map((x, j) => (j === i ? { ...x, start: t.format("HH:mm") } : x)) })}
                        aria-label={`时段${i + 1}开始`}
                      />
                      至
                      <TimePicker
                        format="HH:mm"
                        minuteStep={5}
                        allowClear={false}
                        disabled={isLocked("segments")}
                        value={dayjs(seg.end, "HH:mm")}
                        onChange={(t) => t && set({ segments: draft.segments.map((x, j) => (j === i ? { ...x, end: t.format("HH:mm") } : x)) })}
                        aria-label={`时段${i + 1}结束`}
                      />
                      {!isLocked("segments") && draft.segments.length > 1 && (
                        <Button
                          type="text"
                          aria-label="删除时段"
                          icon={<MinusCircleOutlined />}
                          onClick={() => set({ segments: draft.segments.filter((_, j) => j !== i) })}
                        />
                      )}
                    </Space>
                  ))}
                  {!isLocked("segments") && (
                    <Button size="small" icon={<PlusOutlined />} onClick={() => set({ segments: [...draft.segments, { start: "16:00", end: "20:00", day_offset: 0 }] })}>
                      再加一个时段
                    </Button>
                  )}
                </Space>
              </Form.Item>
            )}
            {draft.state === "work" && (
              <Form.Item
                label="冬夏时段基准（可选）"
                {...field("winter_summer_schedule")}
                extra={errors.summer_segments || "启用后，周期起始日落入夏季区间时自动采用夏季时段"}
                validateStatus={errors.winter_summer_schedule || errors.summer_segments ? "error" : undefined}
              >
                <Space direction="vertical" className="full">
                  <Space wrap align="center">
                    <Switch
                      size="small"
                      checked={draft.summer_enabled}
                      disabled={isLocked("winter_summer_schedule")}
                      onChange={(checked) =>
                        set({
                          summer_enabled: checked,
                          summer_segments:
                            checked && draft.summer_segments.length === 0
                              ? draft.segments.map((g) => ({ ...g }))
                              : draft.summer_segments,
                        })
                      }
                      aria-label="启用冬夏时段切换"
                    />
                    <span>启用冬夏时段切换</span>
                    {draft.summer_enabled && (
                      <>
                        <Input
                          size="small"
                          style={{ width: 92 }}
                          value={draft.summer_start_mmdd}
                          disabled={isLocked("winter_summer_schedule")}
                          placeholder="05-01"
                          onChange={(e) => set({ summer_start_mmdd: e.target.value })}
                          aria-label="夏季开始日期"
                        />
                        <span>至</span>
                        <Input
                          size="small"
                          style={{ width: 92 }}
                          value={draft.summer_end_mmdd}
                          disabled={isLocked("winter_summer_schedule")}
                          placeholder="09-30"
                          onChange={(e) => set({ summer_end_mmdd: e.target.value })}
                          aria-label="夏季结束日期"
                        />
                      </>
                    )}
                  </Space>
                  {(draft.summer_enabled || draft.summer_segments.length > 0) && (
                    <Space direction="vertical">
                      {draft.summer_segments.map((seg, i) => (
                        <Space key={i} wrap>
                          <Radio.Group
                            value={seg.day_offset}
                            disabled={isLocked("summer_segments")}
                            options={[{ value: 0, label: "当天" }, { value: 1, label: "次日" }]}
                            onChange={(event) =>
                              set({
                                summer_segments: draft.summer_segments.map((x, j) =>
                                  j === i ? { ...x, day_offset: event.target.value as number } : x,
                                ),
                              })
                            }
                            aria-label={`夏季时段${i + 1}开始日期`}
                            optionType="button"
                            buttonStyle="solid"
                            size="small"
                          />
                          <TimePicker
                            format="HH:mm"
                            minuteStep={5}
                            allowClear={false}
                            disabled={isLocked("summer_segments")}
                            value={dayjs(seg.start, "HH:mm")}
                            onChange={(t) =>
                              t &&
                              set({
                                summer_segments: draft.summer_segments.map((x, j) =>
                                  j === i ? { ...x, start: t.format("HH:mm") } : x,
                                ),
                              })
                            }
                            aria-label={`夏季时段${i + 1}开始`}
                          />
                          至
                          <TimePicker
                            format="HH:mm"
                            minuteStep={5}
                            allowClear={false}
                            disabled={isLocked("summer_segments")}
                            value={dayjs(seg.end, "HH:mm")}
                            onChange={(t) =>
                              t &&
                              set({
                                summer_segments: draft.summer_segments.map((x, j) =>
                                  j === i ? { ...x, end: t.format("HH:mm") } : x,
                                ),
                              })
                            }
                            aria-label={`夏季时段${i + 1}结束`}
                          />
                          {!isLocked("summer_segments") && draft.summer_segments.length > 1 && (
                            <Button
                              type="text"
                              aria-label="删除夏季时段"
                              icon={<MinusCircleOutlined />}
                              onClick={() =>
                                set({ summer_segments: draft.summer_segments.filter((_, j) => j !== i) })
                              }
                            />
                          )}
                        </Space>
                      ))}
                      {!isLocked("summer_segments") && (
                        <Button
                          size="small"
                          icon={<PlusOutlined />}
                          onClick={() =>
                            set({
                              summer_segments: [
                                ...draft.summer_segments,
                                { start: "16:30", end: "20:00", day_offset: 0 },
                              ],
                            })
                          }
                        >
                          再加一个夏季时段
                        </Button>
                      )}
                    </Space>
                  )}
                </Space>
              </Form.Item>
            )}
            <Space wrap align="start">
              <Form.Item label="计入工时" {...field("paid_minutes")} extra={draft.paidTouched ? undefined : "按时段总长自动计算，可以修改"}>
                <InputNumber
                  min={0}
                  max={24}
                  step={0.5}
                  disabled={isLocked("paid_minutes")}
                  value={draft.paid_minutes / 60}
                  addonAfter="小时"
                  onChange={(v) => set({ paid_minutes: Math.round((v ?? 0) * 60), paidTouched: true })}
                  aria-label="计入工时"
                />
              </Form.Item>
              <Form.Item label="排序" {...field("sort_order")}>
                <InputNumber value={draft.sort_order} onChange={(v) => set({ sort_order: v ?? 0 })} aria-label="排序" />
              </Form.Item>
            </Space>
            <Form.Item label="属性（规则可以按属性选择班次）" {...field("tags")}>
              <Select
                mode="tags"
                value={draft.tags}
                disabled={isLocked("tags")}
                options={TAG_OPTIONS}
                onChange={(v: string[]) => set({ tags: v })}
                aria-label="属性"
              />
            </Form.Item>
            <Space wrap align="start">
              <Form.Item label="夜班" {...field("is_night")}>
                <Switch
                  checked={draft.is_night}
                  disabled={isLocked("is_night")}
                  onChange={(v) => set({ is_night: v })}
                  aria-label="夜班"
                />
              </Form.Item>
              <Form.Item label="夜班费" {...field("night_allowance_eligible")}>
                <Switch
                  checked={draft.night_allowance_eligible}
                  disabled={isLocked("night_allowance_eligible")}
                  onChange={(v) => set({ night_allowance_eligible: v })}
                  aria-label="夜班费"
                />
              </Form.Item>
              <Form.Item label="加班" {...field("overtime_eligible")}>
                <Switch
                  checked={draft.overtime_eligible}
                  disabled={isLocked("overtime_eligible")}
                  onChange={(v) => set({ overtime_eligible: v })}
                  aria-label="加班"
                />
              </Form.Item>
              <Form.Item
                label="参与绩效"
                {...field("perf_eligible")}
                extra={perfForbidden ? "休假/公休/外出培训不参与绩效" : undefined}
              >
                <Switch
                  checked={perfForbidden ? false : draft.perf_eligible}
                  disabled={isLocked("perf_eligible") || perfForbidden}
                  onChange={(v) => set({ perf_eligible: v })}
                  aria-label="参与绩效"
                />
              </Form.Item>
              <Form.Item label="绩效分组" {...field("perf_group")}>
                <Input
                  value={draft.perf_group}
                  disabled={isLocked("perf_group")}
                  maxLength={64}
                  placeholder="如：临床常规"
                  onChange={(e) => set({ perf_group: e.target.value })}
                  aria-label="绩效分组"
                />
              </Form.Item>
            </Space>
            {session.ward.sites.length > 1 && (
              <Form.Item label="所属院区" {...field("site")}>
                <Select
                  allowClear
                  disabled={isLocked("site")}
                  placeholder="不限院区"
                  value={draft.site ?? undefined}
                  options={session.ward.sites.map((s) => ({ value: s.code, label: s.name }))}
                  onChange={(v: string | undefined) => set({ site: v ?? null })}
                  aria-label="所属院区"
                />
              </Form.Item>
            )}
            <Space wrap>
              <Form.Item label="计入休息天数" {...field("counts_as_rest_day")} extra="如夜下可设为不计入">
                <Select
                  className="tri-select"
                  value={draft.rest}
                  disabled={isLocked("counts_as_rest_day")}
                  options={TRI}
                  onChange={(v: Draft["rest"]) => set({ rest: v })}
                  aria-label="计入休息天数"
                />
              </Form.Item>
              <Form.Item label="计入连续工作天数" {...field("counts_as_work_day")} extra="如备班可设为不计入">
                <Select
                  className="tri-select"
                  value={draft.work}
                  disabled={isLocked("counts_as_work_day")}
                  options={TRI}
                  onChange={(v: Draft["work"]) => set({ work: v })}
                  aria-label="计入连续工作天数"
                />
              </Form.Item>
            </Space>
          </Form>
        )}
      </Modal>
    </div>
  );
}
