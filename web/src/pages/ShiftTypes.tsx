// Shift types: list, add, edit, archive (S15). Validation is the server's.

import { MinusCircleOutlined, PlusOutlined } from "@ant-design/icons";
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
  Tag,
  TimePicker,
} from "antd";
import dayjs from "dayjs";
import { useState } from "react";

import { api, ApiError } from "../api/client";
import type { RuleSet, ShiftType } from "../api/types";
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
];
const TRI = [
  { value: "default", label: "按类型默认" },
  { value: "yes", label: "计入" },
  { value: "no", label: "不计入" },
];

type Segment = ShiftType["segments"][number];

interface Draft {
  id: string | null;
  version: number;
  code: string;
  display_name: string;
  color: string;
  state: ShiftType["state"];
  segments: Segment[];
  paid_minutes: number;
  paidTouched: boolean;
  tags: string[];
  site: string | null;
  rest: "default" | "yes" | "no";
  work: "default" | "yes" | "no";
  sort_order: number;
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

const tri = (v: boolean | null | undefined): Draft["rest"] => (v === true ? "yes" : v === false ? "no" : "default");
const fromTri = (v: Draft["rest"]) => (v === "yes" ? true : v === "no" ? false : null);

function draftOf(s: ShiftType | null): Draft {
  if (!s) {
    return {
      id: null,
      version: 0,
      code: "",
      display_name: "",
      color: "#4096ff",
      state: "work",
      segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
      paid_minutes: 480,
      paidTouched: false,
      tags: [],
      site: null,
      rest: "default",
      work: "default",
      sort_order: 100,
    };
  }
  return {
    id: s.id,
    version: s.version,
    code: s.code,
    display_name: s.display_name,
    color: s.color,
    state: s.state,
    segments: s.segments.map((g) => ({ ...g })),
    paid_minutes: s.paid_minutes,
    paidTouched: true,
    tags: s.tags,
    site: s.site,
    rest: tri(s.counts_as_rest_day),
    work: tri(s.counts_as_work_day),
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
  const canWrite = session.canWrite;

  const set = (patch: Partial<Draft>) =>
    setDraft((d) => {
      if (!d) return d;
      const next = { ...d, ...patch };
      if (!next.paidTouched && (patch.segments || patch.state)) {
        next.paid_minutes = next.state === "work" ? segmentMinutes(next.segments) : 0;
      }
      if (patch.state && patch.state !== "work") next.segments = [];
      return next;
    });

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    setErrors({});
    const body = {
      display_name: draft.display_name,
      color: draft.color,
      state: draft.state,
      segments: draft.segments,
      paid_minutes: draft.paid_minutes,
      tags: draft.tags,
      site: draft.site,
      counts_as_rest_day: fromTri(draft.rest),
      counts_as_work_day: fromTri(draft.work),
      sort_order: draft.sort_order,
    };
    try {
      if (draft.id) await api.patch(`${base}/shift-types/${draft.id}`, { expected_version: draft.version, ...body });
      else await api.post(`${base}/shift-types`, { code: draft.code.trim(), ...body });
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

  return (
    <div className="page">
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
              <span>
                <i className="swatch" style={{ background: s.color }} /> {s.code} {s.display_name}
                {s.archived && <Tag className="ml">已停用</Tag>}
              </span>
            ),
          },
          { title: "类型", render: (_, s) => STATE_TEXT[s.state] },
          {
            title: "时段",
            render: (_, s) => s.segments.map((g) => `${g.day_offset === 1 ? "次日" : ""}${g.start}–${g.end}`).join("，") || "—",
          },
          { title: "计入工时(时)", render: (_, s) => hours(s.paid_minutes) },
          { title: "属性", render: (_, s) => s.tags.map((t) => <Tag key={t}>{TAG_OPTIONS.find((o) => o.value === t)?.label ?? t}</Tag>) },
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
                        <Button size="small" danger aria-label={`停用 ${s.code}`} onClick={() => archive(s)}>
                          停用
                        </Button>
                      </Space>
                    ),
                },
              ]
            : []),
        ]}
      />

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
            <Form.Item label="类型" {...field("state")}>
              <Radio.Group
                value={draft.state}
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
                        value={dayjs(seg.start, "HH:mm")}
                        onChange={(t) => t && set({ segments: draft.segments.map((x, j) => (j === i ? { ...x, start: t.format("HH:mm") } : x)) })}
                        aria-label={`时段${i + 1}开始`}
                      />
                      至
                      <TimePicker
                        format="HH:mm"
                        minuteStep={5}
                        allowClear={false}
                        value={dayjs(seg.end, "HH:mm")}
                        onChange={(t) => t && set({ segments: draft.segments.map((x, j) => (j === i ? { ...x, end: t.format("HH:mm") } : x)) })}
                        aria-label={`时段${i + 1}结束`}
                      />
                      {draft.segments.length > 1 && (
                        <Button
                          type="text"
                          aria-label="删除时段"
                          icon={<MinusCircleOutlined />}
                          onClick={() => set({ segments: draft.segments.filter((_, j) => j !== i) })}
                        />
                      )}
                    </Space>
                  ))}
                  <Button size="small" icon={<PlusOutlined />} onClick={() => set({ segments: [...draft.segments, { start: "16:00", end: "20:00", day_offset: 0 }] })}>
                    再加一个时段
                  </Button>
                </Space>
              </Form.Item>
            )}
            <Space wrap align="start">
              <Form.Item label="计入工时" {...field("paid_minutes")} extra={draft.paidTouched ? undefined : "按时段总长自动计算，可以修改"}>
                <InputNumber
                  min={0}
                  max={24}
                  step={0.5}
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
              <Select mode="tags" value={draft.tags} options={TAG_OPTIONS} onChange={(v: string[]) => set({ tags: v })} aria-label="属性" />
            </Form.Item>
            {session.ward.sites.length > 1 && (
              <Form.Item label="所属院区" {...field("site")}>
                <Select
                  allowClear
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
                <Select className="tri-select" value={draft.rest} options={TRI} onChange={(v: Draft["rest"]) => set({ rest: v })} aria-label="计入休息天数" />
              </Form.Item>
              <Form.Item label="计入连续工作天数" {...field("counts_as_work_day")} extra="如备班可设为不计入">
                <Select className="tri-select" value={draft.work} options={TRI} onChange={(v: Draft["work"]) => set({ work: v })} aria-label="计入连续工作天数" />
              </Form.Item>
            </Space>
          </Form>
        )}
      </Modal>
    </div>
  );
}
