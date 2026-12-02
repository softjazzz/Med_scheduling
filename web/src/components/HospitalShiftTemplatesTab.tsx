// S42-B Capability 5 (AC-06): Hospital-level locked shift templates tab.
// nursing_dept: create, edit (with expected_version & sync_wards), sync to wards, archive.
// Other non-nurse roles: read-only list view. Never mounted or queried for nurse.

import {
  LockOutlined,
  MinusCircleOutlined,
  PlusOutlined,
  ReloadOutlined,
  SyncOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Checkbox,
  ColorPicker,
  Form,
  Input,
  InputNumber,
  Modal,
  Radio,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  TimePicker,
  Typography,
} from "antd";
import dayjs from "dayjs";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api, ApiError } from "../api/client";
import type {
  HospitalShiftTemplate,
  OrgTreeResponse,
  ShiftTemplateSyncResponse,
} from "../api/s42bTypes";
import { useSession } from "../context";
import { hours } from "../labels";
import { errorText } from "../useLoad";
import "./gov-ops.css";
import {
  buildTemplateCreatePayload,
  buildTemplatePatchPayload,
  buildTemplateSyncPayload,
  calculateSegmentMinutes,
  canManageTemplates,
  canViewTemplates,
  createEmptyTemplateDraft,
  formatShiftSegments,
  getWritableWardsFromTree,
  isTemplatePerfForbidden,
  TEMPLATE_STATE_TEXT,
  TEMPLATE_TAG_OPTIONS,
  type TemplateDraft,
  templateToDraft,
  TRI_OPTIONS,
} from "./govOpsHelpers";

interface Props {
  active: boolean;
  onSynced?: () => void;
}

export function HospitalShiftTemplatesTab({ active, onSynced }: Props) {
  const session = useSession();
  const { message, modal } = App.useApp();
  const role = session.me.role;
  const canView = canViewTemplates(role);
  const canManage = canManageTemplates(role);

  const [showArchived, setShowArchived] = useState(false);
  const [templates, setTemplates] = useState<HospitalShiftTemplate[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [draft, setDraft] = useState<TemplateDraft | null>(null);
  const [formErrors, setFormErrors] = useState<Record<string, string>>({});
  const [editorAlert, setEditorAlert] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Controlled sync modal state
  const [syncTarget, setSyncTarget] = useState<HospitalShiftTemplate | null>(null);
  const [syncMode, setSyncMode] = useState<"all" | "selected">("all");
  const [syncWardIds, setSyncWardIds] = useState<string[]>([]);
  const [syncing, setSyncing] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [lastSyncBanner, setLastSyncBanner] = useState<string | null>(null);
  const [orgTree, setOrgTree] = useState<OrgTreeResponse | null>(null);
  const [treeLoading, setTreeLoading] = useState(false);

  const loadTemplates = useCallback(async () => {
    if (!active || !canView) return;
    setLoading(true);
    setLoadError(null);
    try {
      const data = await api.get<HospitalShiftTemplate[]>(
        `/hospital-shift-templates${showArchived ? "?include_archived=true" : ""}`,
      );
      setTemplates(data);
    } catch (err) {
      setLoadError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [active, canView, showArchived]);

  useEffect(() => {
    void loadTemplates();
  }, [loadTemplates]);

  const loadOrgTree = useCallback(async () => {
    if (!canManage || orgTree) return;
    setTreeLoading(true);
    try {
      const tree = await api.get<OrgTreeResponse>("/org/tree");
      setOrgTree(tree);
    } catch {
      // Fall back to session wards if /org/tree is temporarily unavailable
    } finally {
      setTreeLoading(false);
    }
  }, [canManage, orgTree]);

  const writableWards = useMemo(() => {
    const fromTree = getWritableWardsFromTree(orgTree);
    if (fromTree.length > 0) return fromTree;
    const writeSet = new Set(session.me.scopes?.write_ward_ids ?? []);
    return session.me.wards
      .filter((w) => writeSet.size === 0 || writeSet.has(w.id))
      .map((w) => ({
        id: w.id,
        code: w.code,
        name: w.name,
        label: `${w.name}（${w.code}）`,
        canWrite: true,
      }));
  }, [orgTree, session.me.scopes?.write_ward_ids, session.me.wards]);

  if (!canView) return null;

  const patchDraft = (patch: Partial<TemplateDraft>) =>
    setDraft((prev) => {
      if (!prev) return prev;
      const next: TemplateDraft = { ...prev, ...patch };
      if (!next.paidTouched && (patch.segments || patch.state)) {
        next.paid_minutes = next.state === "work" ? calculateSegmentMinutes(next.segments) : 0;
      }
      if (patch.state && patch.state !== "work") {
        next.segments = [];
        next.summer_segments = [];
        next.summer_enabled = false;
      }
      if (isTemplatePerfForbidden(next.state, next.tags)) {
        next.perf_eligible = false;
      }
      return next;
    });

  const openCreate = () => {
    setFormErrors({});
    setEditorAlert(null);
    setDraft(createEmptyTemplateDraft());
  };

  const openEdit = (tmpl: HospitalShiftTemplate) => {
    setFormErrors({});
    setEditorAlert(null);
    setDraft(templateToDraft(tmpl));
  };

  const saveDraft = async () => {
    if (!draft || !canManage) return;
    setSaving(true);
    setFormErrors({});
    setEditorAlert(null);
    try {
      if (draft.id) {
        const body = buildTemplatePatchPayload(draft, draft.version, draft.sync_wards);
        await api.patch<HospitalShiftTemplate>(`/hospital-shift-templates/${draft.id}`, body);
        message.success(
          draft.sync_wards ? "全院班种模板已更新并同步至病区" : "全院班种模板已更新（未立即同步病区）",
        );
      } else {
        const body = buildTemplateCreatePayload(draft);
        await api.post<HospitalShiftTemplate>("/hospital-shift-templates", body);
        message.success("全院班种模板已创建");
      }
      setDraft(null);
      await loadTemplates();
      onSynced?.();
    } catch (err) {
      if (err instanceof ApiError && err.errors.length > 0) {
        const byField: Record<string, string> = {};
        for (const e of err.errors) {
          const field = (e.path ?? "template").split(/[.[]/)[0] || "template";
          byField[field] = byField[field] ? `${byField[field]}；${e.message}` : e.message;
        }
        setFormErrors(byField);
      } else if (err instanceof ApiError && err.code === "VERSION_CONFLICT") {
        setEditorAlert("该班种模板已被他人修改（版本冲突），请关闭弹窗刷新列表后重试。");
      } else if (err instanceof ApiError && err.code === "SHIFT_CODE_CONFLICT") {
        setEditorAlert(
          "同步冲突（SHIFT_CODE_CONFLICT）：目标病区已存在同代码私有班种。请先在对应病区调整或停用同代码私有班种，或取消勾选“保存后立即同步”。",
        );
      } else {
        setEditorAlert(errorText(err));
      }
    } finally {
      setSaving(false);
    }
  };

  const openSyncModal = (tmpl: HospitalShiftTemplate) => {
    setSyncTarget(tmpl);
    setSyncMode("all");
    setSyncWardIds([]);
    setSyncError(null);
    void loadOrgTree();
  };

  const submitSync = async () => {
    if (!syncTarget || !canManage) return;
    const built = buildTemplateSyncPayload(syncMode, syncWardIds);
    if (!built.valid) {
      setSyncError(built.error);
      return;
    }
    setSyncing(true);
    setSyncError(null);
    try {
      const resp = await api.post<ShiftTemplateSyncResponse>(
        `/hospital-shift-templates/${syncTarget.id}/sync`,
        built.payload,
      );
      const summary = resp.count_reconciliation_unavailable
        ? `模板 ${syncTarget.code} 已同步至 ${resp.synced_ward_ids.length} 个病区。`
        : `模板 ${syncTarget.code} 同步完成：新建 ${resp.created_count ?? 0} 个病区班种，更新 ${resp.updated_count ?? 0} 个病区班种（共覆盖 ${resp.synced_ward_ids.length} 个病区）。`;
      setLastSyncBanner(summary);
      message.success(summary);
      setSyncTarget(null);
      onSynced?.();
      await session.refreshMe();
    } catch (err) {
      if (err instanceof ApiError && err.code === "SHIFT_CODE_CONFLICT") {
        setSyncError(
          "同步被拦截（SHIFT_CODE_CONFLICT）：目标病区已存在同代码私有班种，无法直接覆盖。请先在对应病区修改或停用该同代码私有班种后再重新同步。",
        );
      } else {
        setSyncError(errorText(err));
      }
    } finally {
      setSyncing(false);
    }
  };

  const archiveTemplate = (tmpl: HospitalShiftTemplate) => {
    modal.confirm({
      title: `停用全院班种模板“${tmpl.code} ${tmpl.display_name}”？`,
      content: "停用后将不能再向下同步该模板；已同步至各病区的历史班种不受影响。",
      okText: "停用",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        try {
          await api.post(`/hospital-shift-templates/${tmpl.id}/archive`, {
            expected_version: tmpl.version,
          });
          message.success(`模板 ${tmpl.code} 已停用`);
          await loadTemplates();
        } catch (err) {
          if (err instanceof ApiError && err.code === "VERSION_CONFLICT") {
            message.error("模板已被他人修改，请刷新列表后再试");
          } else {
            message.error(errorText(err));
          }
        }
      },
    });
  };

  const fieldStatus = (name: string) =>
    formErrors[name] ? { validateStatus: "error" as const, help: formErrors[name] } : {};

  const perfForbidden = draft ? isTemplatePerfForbidden(draft.state, draft.tags) : false;

  return (
    <div data-testid="hospital-shift-templates-tab">
      {!canManage && (
        <Alert
          type="info"
          showIcon
          className="mb"
          data-testid="tmpl-readonly-banner"
          title="只读查阅：全院锁定班种模板仅由护理部维护与受控同步"
        />
      )}
      {lastSyncBanner && (
        <Alert
          type="success"
          showIcon
          closable
          className="mb"
          data-testid="tmpl-sync-result-alert"
          title={lastSyncBanner}
          onClose={() => setLastSyncBanner(null)}
        />
      )}
      {loadError && (
        <Alert type="error" showIcon className="mb" title={loadError} />
      )}

      <div className="gov-ops-toolbar">
        <div className="gov-ops-toolbar-group">
          {canManage && (
            <Button
              type="primary"
              icon={<PlusOutlined />}
              onClick={openCreate}
              data-testid="tmpl-create-btn"
            >
              新增全院模板
            </Button>
          )}
          <Button
            icon={<ReloadOutlined />}
            onClick={() => void loadTemplates()}
            loading={loading}
            data-testid="tmpl-refresh-btn"
          >
            刷新
          </Button>
          <span>
            <Switch
              size="small"
              checked={showArchived}
              onChange={setShowArchived}
              aria-label="显示已停用模板"
              data-testid="tmpl-show-archived-switch"
            />{" "}
            显示已停用
          </span>
        </div>
        <Typography.Text className="gov-ops-hint">
          共 {templates.length} 个全院班种模板
        </Typography.Text>
      </div>

      <Table<HospitalShiftTemplate>
        size="small"
        rowKey="id"
        loading={loading}
        scroll={{ x: true }}
        pagination={false}
        dataSource={templates}
        data-testid="hospital-shift-templates-table"
        columns={[
          {
            title: "模板班种",
            render: (_, t) => (
              <div>
                <span>
                  <i className="swatch" style={{ background: t.color }} /> {t.code} {t.display_name}
                  <Tag color="blue" icon={<LockOutlined />} className="ml">
                    v{t.version}
                  </Tag>
                  {t.archived && <Tag className="ml">已停用</Tag>}
                </span>
                {t.note && <div className="muted">{t.note}</div>}
              </div>
            ),
          },
          { title: "类型", render: (_, t) => TEMPLATE_STATE_TEXT[t.state] },
          {
            title: "冬夏时段",
            render: (_, t) => (
              <div>
                <div>{formatShiftSegments(t.segments)}</div>
                {t.summer_segments && t.summer_segments.length > 0 && (
                  <div className="muted">
                    夏
                    {t.winter_summer_schedule?.enabled &&
                    t.winter_summer_schedule.summer_start_mmdd &&
                    t.winter_summer_schedule.summer_end_mmdd
                      ? `（${t.winter_summer_schedule.summer_start_mmdd}~${t.winter_summer_schedule.summer_end_mmdd}）`
                      : ""}
                    ：{formatShiftSegments(t.summer_segments)}
                  </div>
                )}
              </div>
            ),
          },
          { title: "计入工时(时)", render: (_, t) => hours(t.paid_minutes) },
          {
            title: "属性",
            render: (_, t) =>
              t.tags.map((tag) => (
                <Tag key={tag}>
                  {TEMPLATE_TAG_OPTIONS.find((o) => o.value === tag)?.label ?? tag}
                </Tag>
              )),
          },
          {
            title: "绩效与标记",
            render: (_, t) => (
              <Space size={[4, 4]} wrap>
                <Tag color={t.perf_eligible ? "green" : "default"}>
                  绩效：{t.perf_eligible ? "参与" : "不参与"}
                </Tag>
                {t.perf_group && <Tag color="geekblue">{t.perf_group}</Tag>}
                {t.is_night && <Tag color="purple">夜班</Tag>}
                {t.night_allowance_eligible && <Tag color="gold">夜班费</Tag>}
                {t.overtime_eligible && <Tag color="volcano">加班</Tag>}
              </Space>
            ),
          },
          ...(canManage
            ? [
                {
                  title: "操作",
                  render: (_: unknown, t: HospitalShiftTemplate) =>
                    t.archived ? null : (
                      <Space size={6} wrap>
                        <Button
                          size="small"
                          aria-label={`修改模板 ${t.code}`}
                          data-testid={`tmpl-edit-${t.code}`}
                          onClick={() => openEdit(t)}
                        >
                          修改
                        </Button>
                        <Button
                          size="small"
                          type="primary"
                          ghost
                          icon={<SyncOutlined />}
                          aria-label={`同步模板 ${t.code}`}
                          data-testid={`tmpl-sync-${t.code}`}
                          onClick={() => openSyncModal(t)}
                        >
                          同步到病区
                        </Button>
                        <Button
                          size="small"
                          danger
                          aria-label={`停用模板 ${t.code}`}
                          data-testid={`tmpl-archive-${t.code}`}
                          onClick={() => archiveTemplate(t)}
                        >
                          停用
                        </Button>
                      </Space>
                    ),
                },
              ]
            : []),
        ]}
      />

      {/* Create / Edit Hospital Shift Template Modal */}
      <Modal
        open={Boolean(draft)}
        title={draft?.id ? `修改全院班种模板 ${draft.code}` : "新增全院班种模板"}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        onOk={() => void saveDraft()}
        onCancel={() => {
          setDraft(null);
          setFormErrors({});
          setEditorAlert(null);
        }}
        destroyOnHidden
        className="shift-template-editor"
        data-testid="tmpl-editor-modal"
      >
        {draft && (
          <Form layout="vertical">
            {editorAlert && (
              <Alert
                type="error"
                showIcon
                className="mb"
                data-testid="tmpl-editor-error"
                title={editorAlert}
              />
            )}
            {formErrors.template && (
              <Alert type="error" showIcon className="mb" title={formErrors.template} />
            )}
            <Space wrap align="start">
              <Form.Item
                label="代码"
                required
                {...fieldStatus("code")}
                extra={draft.id ? "代码不可修改" : "如 T白、TN"}
              >
                <Input
                  value={draft.code}
                  disabled={Boolean(draft.id)}
                  maxLength={16}
                  onChange={(e) => patchDraft({ code: e.target.value })}
                  aria-label="模板代码"
                  data-testid="tmpl-code-input"
                  className="code-input"
                />
              </Form.Item>
              <Form.Item label="名称" required {...fieldStatus("display_name")}>
                <Input
                  value={draft.display_name}
                  maxLength={32}
                  onChange={(e) => patchDraft({ display_name: e.target.value })}
                  aria-label="模板名称"
                  data-testid="tmpl-name-input"
                />
              </Form.Item>
              <Form.Item label="颜色" {...fieldStatus("color")}>
                <ColorPicker
                  value={draft.color}
                  disabledAlpha
                  onChange={(c) => patchDraft({ color: c.toHexString().slice(0, 7) })}
                  aria-label="模板颜色"
                />
              </Form.Item>
            </Space>

            <Form.Item label="备注" {...fieldStatus("note")}>
              <Input
                value={draft.note}
                maxLength={200}
                placeholder="可选，如全院统一班次说明"
                onChange={(e) => patchDraft({ note: e.target.value })}
                aria-label="模板备注"
                data-testid="tmpl-note-input"
              />
            </Form.Item>

            <Form.Item label="类型" {...fieldStatus("state")}>
              <Radio.Group
                value={draft.state}
                onChange={(e) =>
                  patchDraft({ state: e.target.value as TemplateDraft["state"] })
                }
                options={Object.entries(TEMPLATE_STATE_TEXT).map(([value, label]) => ({
                  value,
                  label,
                }))}
              />
            </Form.Item>

            {draft.state === "work" && (
              <Form.Item label="时段" {...fieldStatus("segments")}>
                <Space direction="vertical">
                  {draft.segments.map((seg, i) => (
                    <Space key={i} wrap>
                      <Radio.Group
                        value={seg.day_offset}
                        options={[
                          { value: 0, label: "当天" },
                          { value: 1, label: "次日" },
                        ]}
                        onChange={(event) =>
                          patchDraft({
                            segments: draft.segments.map((x, j) =>
                              j === i ? { ...x, day_offset: event.target.value as number } : x,
                            ),
                          })
                        }
                        aria-label={`模板时段${i + 1}开始日期`}
                        optionType="button"
                        buttonStyle="solid"
                        size="small"
                      />
                      <TimePicker
                        format="HH:mm"
                        minuteStep={5}
                        allowClear={false}
                        value={dayjs(seg.start, "HH:mm")}
                        onChange={(t) =>
                          t &&
                          patchDraft({
                            segments: draft.segments.map((x, j) =>
                              j === i ? { ...x, start: t.format("HH:mm") } : x,
                            ),
                          })
                        }
                        aria-label={`模板时段${i + 1}开始`}
                      />
                      至
                      <TimePicker
                        format="HH:mm"
                        minuteStep={5}
                        allowClear={false}
                        value={dayjs(seg.end, "HH:mm")}
                        onChange={(t) =>
                          t &&
                          patchDraft({
                            segments: draft.segments.map((x, j) =>
                              j === i ? { ...x, end: t.format("HH:mm") } : x,
                            ),
                          })
                        }
                        aria-label={`模板时段${i + 1}结束`}
                      />
                      {draft.segments.length > 1 && (
                        <Button
                          type="text"
                          aria-label="删除模板时段"
                          icon={<MinusCircleOutlined />}
                          onClick={() =>
                            patchDraft({
                              segments: draft.segments.filter((_, j) => j !== i),
                            })
                          }
                        />
                      )}
                    </Space>
                  ))}
                  <Button
                    size="small"
                    icon={<PlusOutlined />}
                    onClick={() =>
                      patchDraft({
                        segments: [
                          ...draft.segments,
                          { start: "16:00", end: "20:00", day_offset: 0 },
                        ],
                      })
                    }
                  >
                    再加一个时段
                  </Button>
                </Space>
              </Form.Item>
            )}

            {draft.state === "work" && (
              <Form.Item
                label="冬夏时段基准（可选）"
                {...fieldStatus("winter_summer_schedule")}
                extra={formErrors.summer_segments || "启用后夏季区间自动切换夏季时段"}
                validateStatus={
                  formErrors.winter_summer_schedule || formErrors.summer_segments
                    ? "error"
                    : undefined
                }
              >
                <Space direction="vertical" className="full">
                  <Space wrap align="center">
                    <Switch
                      size="small"
                      checked={draft.summer_enabled}
                      onChange={(checked) =>
                        patchDraft({
                          summer_enabled: checked,
                          summer_segments:
                            checked && draft.summer_segments.length === 0
                              ? draft.segments.map((g) => ({ ...g }))
                              : draft.summer_segments,
                        })
                      }
                      aria-label="模板启用冬夏时段切换"
                      data-testid="tmpl-summer-switch"
                    />
                    <span>启用冬夏时段切换</span>
                    {draft.summer_enabled && (
                      <>
                        <Input
                          size="small"
                          style={{ width: 92 }}
                          value={draft.summer_start_mmdd}
                          placeholder="05-01"
                          onChange={(e) => patchDraft({ summer_start_mmdd: e.target.value })}
                          aria-label="模板夏季开始日期"
                        />
                        <span>至</span>
                        <Input
                          size="small"
                          style={{ width: 92 }}
                          value={draft.summer_end_mmdd}
                          placeholder="09-30"
                          onChange={(e) => patchDraft({ summer_end_mmdd: e.target.value })}
                          aria-label="模板夏季结束日期"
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
                            options={[
                              { value: 0, label: "当天" },
                              { value: 1, label: "次日" },
                            ]}
                            onChange={(event) =>
                              patchDraft({
                                summer_segments: draft.summer_segments.map((x, j) =>
                                  j === i ? { ...x, day_offset: event.target.value as number } : x,
                                ),
                              })
                            }
                            aria-label={`模板夏季时段${i + 1}开始日期`}
                            optionType="button"
                            buttonStyle="solid"
                            size="small"
                          />
                          <TimePicker
                            format="HH:mm"
                            minuteStep={5}
                            allowClear={false}
                            value={dayjs(seg.start, "HH:mm")}
                            onChange={(t) =>
                              t &&
                              patchDraft({
                                summer_segments: draft.summer_segments.map((x, j) =>
                                  j === i ? { ...x, start: t.format("HH:mm") } : x,
                                ),
                              })
                            }
                            aria-label={`模板夏季时段${i + 1}开始`}
                          />
                          至
                          <TimePicker
                            format="HH:mm"
                            minuteStep={5}
                            allowClear={false}
                            value={dayjs(seg.end, "HH:mm")}
                            onChange={(t) =>
                              t &&
                              patchDraft({
                                summer_segments: draft.summer_segments.map((x, j) =>
                                  j === i ? { ...x, end: t.format("HH:mm") } : x,
                                ),
                              })
                            }
                            aria-label={`模板夏季时段${i + 1}结束`}
                          />
                          {draft.summer_segments.length > 1 && (
                            <Button
                              type="text"
                              aria-label="删除模板夏季时段"
                              icon={<MinusCircleOutlined />}
                              onClick={() =>
                                patchDraft({
                                  summer_segments: draft.summer_segments.filter((_, j) => j !== i),
                                })
                              }
                            />
                          )}
                        </Space>
                      ))}
                      <Button
                        size="small"
                        icon={<PlusOutlined />}
                        onClick={() =>
                          patchDraft({
                            summer_segments: [
                              ...draft.summer_segments,
                              { start: "16:30", end: "20:00", day_offset: 0 },
                            ],
                          })
                        }
                      >
                        再加一个夏季时段
                      </Button>
                    </Space>
                  )}
                </Space>
              </Form.Item>
            )}

            <Space wrap align="start">
              <Form.Item label="计入工时" {...fieldStatus("paid_minutes")}>
                <InputNumber
                  min={0}
                  max={24}
                  step={0.5}
                  value={draft.paid_minutes / 60}
                  addonAfter="小时"
                  onChange={(v) =>
                    patchDraft({ paid_minutes: Math.round((v ?? 0) * 60), paidTouched: true })
                  }
                  aria-label="模板计入工时"
                  data-testid="tmpl-paid-hours-input"
                />
              </Form.Item>
              <Form.Item label="排序" {...fieldStatus("sort_order")}>
                <InputNumber
                  value={draft.sort_order}
                  onChange={(v) => patchDraft({ sort_order: v ?? 0 })}
                  aria-label="模板排序"
                />
              </Form.Item>
            </Space>

            <Form.Item label="属性" {...fieldStatus("tags")}>
              <Select
                mode="tags"
                value={draft.tags}
                options={[...TEMPLATE_TAG_OPTIONS]}
                onChange={(v: string[]) => patchDraft({ tags: v })}
                aria-label="模板属性"
              />
            </Form.Item>

            <Space wrap align="start">
              <Form.Item label="夜班" {...fieldStatus("is_night")}>
                <Switch
                  checked={draft.is_night}
                  onChange={(v) => patchDraft({ is_night: v })}
                  aria-label="模板夜班"
                />
              </Form.Item>
              <Form.Item label="夜班费" {...fieldStatus("night_allowance_eligible")}>
                <Switch
                  checked={draft.night_allowance_eligible}
                  onChange={(v) => patchDraft({ night_allowance_eligible: v })}
                  aria-label="模板夜班费"
                />
              </Form.Item>
              <Form.Item label="加班" {...fieldStatus("overtime_eligible")}>
                <Switch
                  checked={draft.overtime_eligible}
                  onChange={(v) => patchDraft({ overtime_eligible: v })}
                  aria-label="模板加班"
                />
              </Form.Item>
              <Form.Item
                label="参与绩效"
                {...fieldStatus("perf_eligible")}
                extra={perfForbidden ? "休假/公休/外出培训不参与绩效" : undefined}
              >
                <Switch
                  checked={perfForbidden ? false : draft.perf_eligible}
                  disabled={perfForbidden}
                  onChange={(v) => patchDraft({ perf_eligible: v })}
                  aria-label="模板参与绩效"
                />
              </Form.Item>
              <Form.Item label="绩效分组" {...fieldStatus("perf_group")}>
                <Input
                  value={draft.perf_group}
                  maxLength={64}
                  placeholder="如：临床常规"
                  onChange={(e) => patchDraft({ perf_group: e.target.value })}
                  aria-label="模板绩效分组"
                  data-testid="tmpl-perf-group-input"
                />
              </Form.Item>
            </Space>

            <Space wrap>
              <Form.Item label="计入休息天数" {...fieldStatus("counts_as_rest_day")}>
                <Select
                  className="tri-select"
                  value={draft.rest}
                  options={[...TRI_OPTIONS]}
                  onChange={(v: TemplateDraft["rest"]) => patchDraft({ rest: v })}
                  aria-label="模板计入休息天数"
                />
              </Form.Item>
              <Form.Item label="计入连续工作天数" {...fieldStatus("counts_as_work_day")}>
                <Select
                  className="tri-select"
                  value={draft.work}
                  options={[...TRI_OPTIONS]}
                  onChange={(v: TemplateDraft["work"]) => patchDraft({ work: v })}
                  aria-label="模板计入连续工作天数"
                />
              </Form.Item>
            </Space>

            {draft.id && (
              <Form.Item>
                <Checkbox
                  checked={draft.sync_wards}
                  onChange={(e) => patchDraft({ sync_wards: e.target.checked })}
                  data-testid="tmpl-sync-wards-checkbox"
                >
                  保存后立即同步到全部可写病区（若遇病区同代码私有班种冲突将阻断提示）
                </Checkbox>
              </Form.Item>
            )}
          </Form>
        )}
      </Modal>

      {/* Controlled Sync Modal */}
      <Modal
        open={Boolean(syncTarget)}
        title={syncTarget ? `同步模板“${syncTarget.code} ${syncTarget.display_name}”到病区` : "同步到病区"}
        okText="立即同步"
        cancelText="取消"
        confirmLoading={syncing}
        onOk={() => void submitSync()}
        onCancel={() => {
          setSyncTarget(null);
          setSyncError(null);
        }}
        destroyOnHidden
        data-testid="tmpl-sync-modal"
      >
        {syncError && (
          <Alert
            type="error"
            showIcon
            className="mb"
            data-testid="tmpl-sync-error"
            title={syncError}
          />
        )}
        <Form layout="vertical">
          <Form.Item label="同步范围">
            <Radio.Group
              value={syncMode}
              onChange={(e) => {
                setSyncMode(e.target.value as "all" | "selected");
                setSyncError(null);
              }}
              data-testid="tmpl-sync-mode-radio"
              options={[
                { value: "all", label: "同步到全部可写病区" },
                { value: "selected", label: "仅同步到指定病区" },
              ]}
            />
          </Form.Item>
          {syncMode === "selected" && (
            <Form.Item label="选择目标病区（仅展示当前账号具有写权的病区）" required>
              <Select
                mode="multiple"
                allowClear
                showSearch
                optionFilterProp="label"
                loading={treeLoading}
                value={syncWardIds}
                onChange={(vals: string[]) => {
                  setSyncWardIds(vals);
                  setSyncError(null);
                }}
                placeholder="请选择一个或多个目标病区"
                aria-label="目标同步病区"
                data-testid="tmpl-sync-wards-select"
                options={writableWards.map((w) => ({
                  value: w.id,
                  label: w.label,
                }))}
              />
            </Form.Item>
          )}
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0, fontSize: 12 }}>
            同步后目标病区将生成或更新受护理部锁定的班种；若目标病区已有同代码私有班种，服务端将返回冲突提示而不覆盖。
          </Typography.Paragraph>
        </Form>
      </Modal>
    </div>
  );
}
