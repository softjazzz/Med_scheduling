// 5-type schedule change requests tab with S43 peer-consent swap loop,
// eligible swap-candidates picker, and ward auto-approve toggle (S35 AC-02, S43 AC-02).

import { PlusOutlined, SearchOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  type ButtonProps,
  Checkbox,
  DatePicker,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import dayjs from "dayjs";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type {
  S43ChangeRequestStatus,
  S43ScheduleChangeRequest,
  S43WardSummary,
  SwapCandidate,
  SwapCandidatesResponse,
} from "../api/s43aTypes";
import type {
  ChangeRequestType,
  OpenShiftSlot,
  OvertimeCompMode,
  Period,
  ShiftType,
  Staff,
} from "../api/types";
import {
  CHANGE_REQUEST_TYPE_TEXT,
  ONCALL_SLOT_TEXT,
  OPEN_SHIFT_SLOT_TEXT,
  OVERTIME_COMP_MODE_TEXT,
} from "../labels";
import { errorText } from "../useLoad";
import { notifyInboxChanged } from "./NotificationBell";
import "./s43a.css";
import {
  canPeerRespondChangeRequest,
  canWithdrawChangeRequest,
  S43_CHANGE_REQUEST_STATUS_COLOR,
  S43_CHANGE_REQUEST_STATUS_TEXT,
} from "./s43aHelpers";

interface Props {
  wardId: string;
  period: Period;
  staff: Staff[];
  shifts: ShiftType[];
  canWrite: boolean;
  isManager?: boolean;
  isNurse: boolean;
  myStaffId: string | null;
  ward?: S43WardSummary;
  onRefreshWard?: () => Promise<void>;
}

interface CreateFormValues {
  request_type: ChangeRequestType;
  requester_staff_id?: string;
  target_staff_id?: string;
  target_date: Dayjs;
  target_date_b?: Dayjs;
  shift_code?: string;
  slot?: OpenShiftSlot;
  delta_minutes?: number;
  comp_mode?: OvertimeCompMode;
  require_peer_consent?: boolean;
  note?: string;
}

function payloadSummary(r: S43ScheduleChangeRequest): string {
  const p = r.payload ?? {};
  switch (r.request_type) {
    case "roster_change":
      return `调整为 ${String(p.shift_code ?? "—")}`;
    case "overtime_comp": {
      const mode = OVERTIME_COMP_MODE_TEXT[p.comp_mode as OvertimeCompMode] ?? String(p.comp_mode ?? "");
      const mins = Number(p.delta_minutes ?? 0);
      return `${mode} ${mins > 0 ? `+${mins}` : mins} 分钟`;
    }
    case "shift_swap": {
      const peer = r.target_staff_name ? `与 ${r.target_staff_name} 换班` : "换班";
      const dateB = p.target_date_b ? `（对方日期 ${String(p.target_date_b)}）` : "";
      return `${peer}${dateB}`;
    }
    case "oncall_swap": {
      const slot = OPEN_SHIFT_SLOT_TEXT[p.slot as OpenShiftSlot] ?? String(p.slot ?? "");
      const peer = r.target_staff_name ? `与 ${r.target_staff_name}` : "";
      return `${slot}调换 ${peer}`.trim();
    }
    case "standalone_oncall": {
      const slot = OPEN_SHIFT_SLOT_TEXT[p.slot as OpenShiftSlot] ?? String(p.slot ?? "");
      return `独立值班 ${String(p.shift_code ?? "")}（${slot}）`;
    }
    default:
      return "—";
  }
}

export function ChangeRequestsTab({
  wardId,
  period,
  staff,
  shifts,
  canWrite,
  isManager = false,
  isNurse,
  myStaffId,
  ward,
  onRefreshWard,
}: Props) {
  const { message } = App.useApp();
  const [items, setItems] = useState<S43ScheduleChangeRequest[]>([]);
  const [loading, setLoading] = useState(false);
  const [filterType, setFilterType] = useState<string | undefined>(undefined);
  const [filterStatus, setFilterStatus] = useState<string | undefined>(undefined);
  const [actionError, setActionError] = useState<string | null>(null);
  const [fallbackReasons, setFallbackReasons] = useState<Record<string, string>>({});

  const [autoApproveEnabled, setAutoApproveEnabled] = useState<boolean>(
    Boolean(ward?.swap_auto_approve_enabled),
  );
  const [wardConfigVer, setWardConfigVer] = useState<number>(ward?.config_version ?? 0);
  const [swapSettingsBusy, setSwapSettingsBusy] = useState(false);

  useEffect(() => {
    if (ward) {
      setAutoApproveEnabled(Boolean(ward.swap_auto_approve_enabled));
      setWardConfigVer(ward.config_version);
    }
  }, [ward]);

  const [createOpen, setCreateOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm<CreateFormValues>();
  const reqType = Form.useWatch("request_type", form) ?? "roster_change";
  const watchTargetDate = Form.useWatch("target_date", form);
  const watchRequesterId = Form.useWatch("requester_staff_id", form);
  const watchTargetStaffId = Form.useWatch("target_staff_id", form);

  const [swapCandidates, setSwapCandidates] = useState<SwapCandidate[]>([]);
  const [swapCandidatesMeta, setSwapCandidatesMeta] = useState<{
    myShift: string | null;
    unsuitable: number;
    loaded: boolean;
  }>({ myShift: null, unsuitable: 0, loaded: false });
  const [candidatesLoading, setCandidatesLoading] = useState(false);

  const [rejectTarget, setRejectTarget] = useState<S43ScheduleChangeRequest | null>(null);
  const [rejectNote, setRejectNote] = useState("");
  const [declineTarget, setDeclineTarget] = useState<S43ScheduleChangeRequest | null>(null);
  const [declineNote, setDeclineNote] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams();
      if (filterType) qs.set("request_type", filterType);
      if (filterStatus) qs.set("status", filterStatus);
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      const data = await api.get<S43ScheduleChangeRequest[]>(
        `/wards/${wardId}/periods/${period.id}/change-requests${suffix}`,
      );
      setItems(data);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [wardId, period.id, filterType, filterStatus, message]);

  useEffect(() => {
    void load();
  }, [load]);

  const activeShifts = useMemo(() => shifts.filter((s) => !s.archived), [shifts]);
  const activeStaff = useMemo(() => staff.filter((s) => !s.archived), [staff]);

  const targetStaffOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const c of swapCandidates) {
      if (c.staff_id) {
        map.set(
          c.staff_id,
          `${c.staff_name ?? c.staff}（${c.staff} · 对方 ${c.their_shift}）`,
        );
      }
    }
    for (const s of activeStaff) {
      if (!map.has(s.id)) {
        map.set(s.id, `${s.name}（${s.code}）`);
      }
    }
    return Array.from(map.entries()).map(([value, label]) => ({ value, label }));
  }, [swapCandidates, activeStaff]);

  const fetchSwapCandidates = async () => {
    if (!watchTargetDate) {
      message.warning("请先选择目标日期");
      return;
    }
    const dayStr = watchTargetDate.format("YYYY-MM-DD");
    const qs = new URLSearchParams({ date: dayStr });
    if (!isNurse) {
      const reqStaff = activeStaff.find((s) => s.id === watchRequesterId);
      if (!reqStaff) {
        message.warning("请先选择申请人");
        return;
      }
      qs.set("staff", reqStaff.code);
    }
    setCandidatesLoading(true);
    try {
      const res = await api.get<SwapCandidatesResponse>(
        `/wards/${wardId}/periods/${period.id}/swap-candidates?${qs.toString()}`,
      );
      setSwapCandidates(res.candidates ?? []);
      setSwapCandidatesMeta({
        myShift: res.my_shift ?? null,
        unsuitable: res.unsuitable ?? 0,
        loaded: true,
      });
    } catch (err) {
      setSwapCandidates([]);
      setSwapCandidatesMeta({ myShift: null, unsuitable: 0, loaded: false });
      message.error(errorText(err));
    } finally {
      setCandidatesLoading(false);
    }
  };

  const handleToggleAutoApprove = async (checked: boolean) => {
    setSwapSettingsBusy(true);
    setActionError(null);
    try {
      const updated = await api.patch<S43WardSummary>(`/wards/${wardId}/swap-settings`, {
        swap_auto_approve_enabled: checked,
        expected_version: wardConfigVer,
      });
      setAutoApproveEnabled(Boolean(updated.swap_auto_approve_enabled));
      setWardConfigVer(updated.config_version);
      message.success(checked ? "已开启合规换班免审批" : "已关闭合规换班免审批");
      if (onRefreshWard) await onRefreshWard();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setSwapSettingsBusy(false);
    }
  };

  const openCreate = () => {
    setActionError(null);
    setSwapCandidates([]);
    setSwapCandidatesMeta({ myShift: null, unsuitable: 0, loaded: false });
    form.resetFields();
    form.setFieldsValue({
      request_type: "roster_change",
      requester_staff_id: isNurse ? (myStaffId ?? undefined) : undefined,
      target_date: dayjs(period.start_date),
      slot: "standby",
      comp_mode: "overtime",
      delta_minutes: 60,
      require_peer_consent: isNurse,
    });
    setCreateOpen(true);
  };

  const handleCreate = async (v: CreateFormValues) => {
    setSubmitting(true);
    setActionError(null);
    try {
      const payload: Record<string, unknown> = {};
      if (v.request_type === "roster_change") {
        payload.shift_code = v.shift_code;
      } else if (v.request_type === "overtime_comp") {
        payload.delta_minutes = v.delta_minutes;
        payload.comp_mode = v.comp_mode ?? "overtime";
      } else if (v.request_type === "shift_swap") {
        if (v.target_date_b) payload.target_date_b = v.target_date_b.format("YYYY-MM-DD");
      } else if (v.request_type === "oncall_swap") {
        payload.slot = v.slot ?? "standby";
      } else if (v.request_type === "standalone_oncall") {
        payload.shift_code = v.shift_code;
        payload.slot = v.slot ?? "standby";
      }

      const created = await api.post<S43ScheduleChangeRequest>(
        `/wards/${wardId}/periods/${period.id}/change-requests`,
        {
          request_type: v.request_type,
          ...(isNurse ? {} : { requester_staff_id: v.requester_staff_id }),
          ...(v.request_type === "shift_swap" || v.request_type === "oncall_swap"
            ? { target_staff_id: v.target_staff_id }
            : {}),
          target_date: v.target_date.format("YYYY-MM-DD"),
          payload,
          note: v.note?.trim() || null,
          ...(v.request_type === "shift_swap"
            ? { require_peer_consent: Boolean(v.require_peer_consent) }
            : {}),
        },
      );
      message.success(
        created.status === "pending_peer"
          ? "换班申请已发起，等待对方同事确认"
          : "已提交班表变更申请",
      );
      setCreateOpen(false);
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const handleWithdraw = async (r: S43ScheduleChangeRequest) => {
    setBusyId(r.id);
    setActionError(null);
    try {
      await api.post(`/wards/${wardId}/periods/${period.id}/change-requests/${r.id}/withdraw`, {
        expected_version: r.version,
      });
      message.success("已撤回申请");
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const handlePeerAccept = async (r: S43ScheduleChangeRequest) => {
    setBusyId(r.id);
    setActionError(null);
    try {
      const updated = await api.post<S43ScheduleChangeRequest>(
        `/wards/${wardId}/periods/${period.id}/change-requests/${r.id}/peer-accept`,
        { expected_version: r.version, note: null },
      );
      if (updated.auto_approved) {
        message.success("已同意换班，系统校验合规并已免审批自动生效");
      } else if (updated.auto_approve_fallback_reason) {
        setFallbackReasons((prev) => ({
          ...prev,
          [r.id]: updated.auto_approve_fallback_reason ?? "",
        }));
        message.warning(`已同意换班，转人工审批：${updated.auto_approve_fallback_reason}`);
      } else {
        message.success("已同意换班，等待护士长审批");
      }
      notifyInboxChanged();
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const handlePeerDecline = async () => {
    if (!declineTarget) return;
    setBusyId(declineTarget.id);
    setActionError(null);
    try {
      await api.post(
        `/wards/${wardId}/periods/${period.id}/change-requests/${declineTarget.id}/peer-decline`,
        {
          expected_version: declineTarget.version,
          note: declineNote.trim() || null,
        },
      );
      message.success("已拒绝换班请求");
      setDeclineTarget(null);
      setDeclineNote("");
      notifyInboxChanged();
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const handleApprove = async (r: S43ScheduleChangeRequest) => {
    setBusyId(r.id);
    setActionError(null);
    try {
      await api.post(`/wards/${wardId}/periods/${period.id}/change-requests/${r.id}/approve`, {
        expected_version: r.version,
      });
      message.success("审批已通过并生效");
      notifyInboxChanged();
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const handleReject = async () => {
    if (!rejectTarget) return;
    if (!rejectNote.trim()) {
      message.warning("请填写驳回原因");
      return;
    }
    setBusyId(rejectTarget.id);
    setActionError(null);
    try {
      await api.post(
        `/wards/${wardId}/periods/${period.id}/change-requests/${rejectTarget.id}/reject`,
        {
          expected_version: rejectTarget.version,
          note: rejectNote.trim(),
        },
      );
      message.success("已驳回申请");
      setRejectTarget(null);
      setRejectNote("");
      notifyInboxChanged();
      await load();
    } catch (err) {
      const msg = errorText(err);
      setActionError(msg);
      message.error(msg);
    } finally {
      setBusyId(null);
    }
  };

  const canCreate = canWrite || (isNurse && Boolean(myStaffId));

  return (
    <div data-testid="change-requests-tab">
      <div className="toolbar">
        <Select
          allowClear
          placeholder="申请类型"
          style={{ width: 140 }}
          value={filterType}
          onChange={setFilterType}
          options={Object.entries(CHANGE_REQUEST_TYPE_TEXT).map(([value, label]) => ({
            value,
            label,
          }))}
          aria-label="筛选申请类型"
        />
        <Select
          allowClear
          placeholder="审批状态"
          style={{ width: 130 }}
          value={filterStatus}
          onChange={setFilterStatus}
          options={Object.entries(S43_CHANGE_REQUEST_STATUS_TEXT).map(([value, label]) => ({
            value,
            label,
          }))}
          aria-label="筛选审批状态"
        />
        <Button onClick={() => void load()}>刷新</Button>
        {canCreate && (
          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={openCreate}
            disabled={period.roster_version < 1}
            data-testid="new-change-request-btn"
          >
            发起变更申请
          </Button>
        )}
        {canWrite && isManager && ward && (
          <div className="s43a-swap-settings-bar" data-testid="swap-auto-approve-bar">
            <span>合规换班免审批</span>
            <Switch
              size="small"
              checked={autoApproveEnabled}
              loading={swapSettingsBusy}
              onChange={(checked) => void handleToggleAutoApprove(checked)}
              data-testid="swap-auto-approve-switch"
            />
          </div>
        )}
        {period.roster_version < 1 && (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            当前周期尚未生成班表，生成后可发起变更申请
          </Typography.Text>
        )}
      </div>

      {actionError && (
        <Alert
          type="error"
          showIcon
          closable
          onClose={() => setActionError(null)}
          className="mb"
          title={actionError}
          data-testid="change-request-error"
        />
      )}

      <Table
        size="small"
        rowKey="id"
        loading={loading}
        scroll={{ x: true }}
        dataSource={items}
        columns={[
          {
            title: "申请类型",
            dataIndex: "request_type",
            render: (t: ChangeRequestType) => (
              <Tag color="geekblue">{CHANGE_REQUEST_TYPE_TEXT[t] ?? t}</Tag>
            ),
          },
          {
            title: "申请人",
            render: (_, r) => `${r.requester_staff_name}（${r.requester_staff_code}）`,
          },
          { title: "目标日期", dataIndex: "target_date" },
          {
            title: "变更内容",
            render: (_, r) => (
              <div>
                <div>{payloadSummary(r)}</div>
                {r.note && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    备注：{r.note}
                  </Typography.Text>
                )}
              </div>
            ),
          },
          {
            title: "基准版本",
            render: (_, r) =>
              r.applied_roster_version
                ? `v${r.base_roster_version} → v${r.applied_roster_version}`
                : `v${r.base_roster_version}`,
          },
          {
            title: "状态",
            dataIndex: "status",
            render: (s: S43ChangeRequestStatus, r) => {
              const fallback = r.auto_approve_fallback_reason || fallbackReasons[r.id];
              return (
                <div className="s43a-stack">
                  <Space size={4} wrap>
                    <Tag color={S43_CHANGE_REQUEST_STATUS_COLOR[s]}>
                      {S43_CHANGE_REQUEST_STATUS_TEXT[s] ?? s}
                    </Tag>
                    {r.auto_approved && (
                      <Tag color="cyan" data-testid="swap-auto-approved-tag">
                        免审批自动生效
                      </Tag>
                    )}
                  </Space>
                  {r.peer_note && (
                    <span className="s43a-meta-text">同事说明：{r.peer_note}</span>
                  )}
                  {fallback && (
                    <span className="s43a-fallback-text" data-testid="swap-fallback-reason">
                      降级人工审批：{fallback}
                    </span>
                  )}
                  {r.decision_note && (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {r.decision_note}
                    </Typography.Text>
                  )}
                </div>
              );
            },
          },
          {
            title: "操作",
            render: (_, r) => {
              const peerCanRespond = canPeerRespondChangeRequest(r, isNurse, myStaffId);
              const withdrawAllowed = canWithdrawChangeRequest(r, canWrite, isNurse, myStaffId);
              const managerCanDecide = canWrite && r.status === "pending";

              if (!peerCanRespond && !withdrawAllowed && !managerCanDecide) {
                if (r.status === "pending_peer") {
                  return <span className="s43a-meta-text">待对方确认</span>;
                }
                return "—";
              }
              return (
                <Space size={4} wrap>
                  {peerCanRespond && (
                    <>
                      <Button
                        size="small"
                        type="primary"
                        loading={busyId === r.id}
                        onClick={() => void handlePeerAccept(r)}
                        data-testid="change-req-peer-accept"
                      >
                        同意换班
                      </Button>
                      <Button
                        size="small"
                        danger
                        loading={busyId === r.id}
                        onClick={() => {
                          setDeclineTarget(r);
                          setDeclineNote("");
                        }}
                        data-testid="change-req-peer-decline"
                      >
                        拒绝换班
                      </Button>
                    </>
                  )}
                  {managerCanDecide && (
                    <>
                      <Button
                        size="small"
                        type="primary"
                        loading={busyId === r.id}
                        onClick={() => void handleApprove(r)}
                        data-testid="change-req-approve"
                      >
                        通过
                      </Button>
                      <Button
                        size="small"
                        danger
                        loading={busyId === r.id}
                        onClick={() => {
                          setRejectTarget(r);
                          setRejectNote("");
                        }}
                        data-testid="change-req-reject"
                      >
                        驳回
                      </Button>
                    </>
                  )}
                  {withdrawAllowed && (
                    <Button
                      size="small"
                      loading={busyId === r.id}
                      onClick={() => void handleWithdraw(r)}
                      data-testid="change-req-withdraw"
                    >
                      撤回
                    </Button>
                  )}
                </Space>
              );
            },
          },
        ]}
      />

      <Modal
        open={createOpen}
        title="发起班表变更申请"
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        okText="提交申请"
        confirmLoading={submitting}
      >
        <Form form={form} layout="vertical" onFinish={(v) => void handleCreate(v)}>
          <Form.Item name="request_type" label="申请类型" rules={[{ required: true }]}>
            <Select
              options={Object.entries(CHANGE_REQUEST_TYPE_TEXT).map(([value, label]) => ({
                value,
                label,
              }))}
              data-testid="change-req-type-select"
            />
          </Form.Item>
          {!isNurse && (
            <Form.Item
              name="requester_staff_id"
              label="申请人"
              rules={[{ required: true, message: "请选择申请人" }]}
            >
              <Select
                showSearch
                optionFilterProp="label"
                options={activeStaff.map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))}
              />
            </Form.Item>
          )}
          <Form.Item
            name="target_date"
            label="目标日期"
            rules={[{ required: true, message: "请选择目标日期" }]}
          >
            <DatePicker style={{ width: "100%" }} />
          </Form.Item>

          {(reqType === "roster_change" || reqType === "standalone_oncall") && (
            <Form.Item
              name="shift_code"
              label="目标班次"
              rules={[{ required: true, message: "请选择班次" }]}
            >
              <Select
                options={activeShifts.map((s) => ({
                  value: s.code,
                  label: `${s.display_name}（${s.code}）`,
                }))}
              />
            </Form.Item>
          )}

          {reqType === "standalone_oncall" && (
            <Form.Item name="slot" label="值班槽位" rules={[{ required: true }]}>
              <Select
                options={Object.entries(OPEN_SHIFT_SLOT_TEXT).map(([value, label]) => ({
                  value,
                  label,
                }))}
              />
            </Form.Item>
          )}

          {reqType === "shift_swap" && (
            <div className="mb">
              <Space wrap>
                <Button
                  size="small"
                  icon={<SearchOutlined />}
                  loading={candidatesLoading}
                  onClick={() => void fetchSwapCandidates()}
                  data-testid="fetch-swap-candidates-btn"
                >
                  查询合规换班同事
                </Button>
                {swapCandidatesMeta.loaded && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    当前班次：{swapCandidatesMeta.myShift ?? "—"} · 合规同事 {swapCandidates.length}{" "}
                    人（已过滤不合规 {swapCandidatesMeta.unsuitable} 人）
                  </Typography.Text>
                )}
              </Space>
              {swapCandidatesMeta.loaded && (
                <div className="s43a-candidate-list" data-testid="swap-candidates-list">
                  {swapCandidates.length === 0 ? (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      该日期暂无无硬违规的同日换班同事
                    </Typography.Text>
                  ) : (
                    swapCandidates.map((c) => {
                      const selected = Boolean(c.staff_id && watchTargetStaffId === c.staff_id);
                      return (
                        <button
                          key={c.staff}
                          type="button"
                          className={`s43a-candidate-item${selected ? " is-selected" : ""}`}
                          onClick={() => {
                            if (c.staff_id) {
                              form.setFieldValue("target_staff_id", c.staff_id);
                            }
                          }}
                          data-testid={`swap-candidate-${c.staff}`}
                        >
                          <span>
                            <strong>{c.staff_name ?? c.staff}</strong>（{c.staff}）
                          </span>
                          <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                            对方 {c.their_shift} ↔ 我的 {c.my_shift ?? "—"}
                          </Tag>
                        </button>
                      );
                    })
                  )}
                </div>
              )}
            </div>
          )}

          {(reqType === "shift_swap" || reqType === "oncall_swap") && (
            <Form.Item
              name="target_staff_id"
              label="换班对象"
              rules={[{ required: true, message: "请选择换班对象" }]}
            >
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="请选择或从上方合规同事列表中点选"
                options={targetStaffOptions}
                data-testid="change-req-target-staff"
              />
            </Form.Item>
          )}

          {reqType === "shift_swap" && (
            <>
              <Form.Item name="target_date_b" label="对方班次日期（可选，默认同日）">
                <DatePicker style={{ width: "100%" }} />
              </Form.Item>
              <Form.Item name="require_peer_consent" valuePropName="checked">
                <Checkbox data-testid="require-peer-consent-checkbox">
                  需对方同事先确认同意（推荐；开启病区免审批且校验合规时可自动生效）
                </Checkbox>
              </Form.Item>
            </>
          )}

          {reqType === "oncall_swap" && (
            <Form.Item name="slot" label="调换槽位" rules={[{ required: true }]}>
              <Select
                options={Object.entries(ONCALL_SLOT_TEXT).map(([value, label]) => ({
                  value,
                  label,
                }))}
              />
            </Form.Item>
          )}

          {reqType === "overtime_comp" && (
            <Space style={{ width: "100%" }} align="start">
              <Form.Item name="comp_mode" label="类型" rules={[{ required: true }]}>
                <Select
                  style={{ width: 140 }}
                  options={Object.entries(OVERTIME_COMP_MODE_TEXT).map(([value, label]) => ({
                    value,
                    label,
                  }))}
                />
              </Form.Item>
              <Form.Item
                name="delta_minutes"
                label="时长（分钟，非 0）"
                rules={[{ required: true, message: "请输入时长" }]}
              >
                <InputNumber min={-720} max={720} step={30} style={{ width: 180 }} />
              </Form.Item>
            </Space>
          )}

          <Form.Item name="note" label="申请说明（可选）">
            <Input.TextArea rows={2} maxLength={300} placeholder="简要说明变更需求" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={Boolean(rejectTarget)}
        title="驳回班表变更申请"
        onCancel={() => setRejectTarget(null)}
        onOk={() => void handleReject()}
        okText="确认驳回"
        okButtonProps={{ danger: true }}
        confirmLoading={Boolean(rejectTarget && busyId === rejectTarget.id)}
      >
        <Input.TextArea
          rows={3}
          maxLength={300}
          placeholder="请填写驳回原因（必填）"
          value={rejectNote}
          onChange={(e) => setRejectNote(e.target.value)}
          data-testid="change-req-reject-note"
        />
      </Modal>

      <Modal
        open={Boolean(declineTarget)}
        title="拒绝换班请求"
        onCancel={() => setDeclineTarget(null)}
        onOk={() => void handlePeerDecline()}
        okText="确认拒绝"
        okButtonProps={
          { danger: true, "data-testid": "change-req-peer-decline-confirm" } as ButtonProps
        }
        confirmLoading={Boolean(declineTarget && busyId === declineTarget.id)}
        destroyOnHidden
      >
        <Input.TextArea
          rows={3}
          maxLength={300}
          placeholder="拒绝说明（选填）"
          value={declineNote}
          onChange={(e) => setDeclineNote(e.target.value)}
          data-testid="change-req-peer-decline-note"
        />
      </Modal>
    </div>
  );
}
