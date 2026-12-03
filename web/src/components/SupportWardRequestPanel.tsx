// S43 Cap 6A (AC-07): Two-level cross-ward support request list, creation, withdraw,
// and role-scoped approval/rejection.
// - Same-department (`approval_level='department'`): dept_head_nurse or nursing_dept.
// - Cross-department (`approval_level='nursing_dept'`): strictly nursing_dept
//   (dept_head_nurse receives 403 NURSING_DEPT_APPROVAL_REQUIRED).

import { CheckOutlined, CloseOutlined, PlusOutlined, ReloadOutlined, RollbackOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Form, Input, Modal, Popconfirm, Select, Space, Table, Tag, Tooltip, Typography } from "antd";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api, ApiError } from "../api/client";
import type { StaffDetail } from "../api/s42aTypes";
import type {
  SupportApprovalLevel,
  SupportRequestStatus,
  SupportWardRequest,
  SupportWardTarget,
} from "../api/s43bTypes";
import { useSession } from "../context";
import { errorText } from "../useLoad";
import "./s43b.css";
import {
  canDecideSupportRequest,
  canWithdrawSupportRequest,
  deriveSupportApprovalLevel,
  SUPPORT_APPROVAL_LEVEL_TEXT,
  SUPPORT_REQUEST_STATUS_META,
} from "./s43bHelpers";

interface Props {
  onApproved?: () => Promise<void>;
  compact?: boolean;
}

interface CreateFormValues {
  home_ward_id: string;
  staff_id: string;
  support_ward_id: string;
  note?: string;
}

export function SupportWardRequestPanel({ onApproved, compact = false }: Props) {
  const session = useSession();
  const { message } = App.useApp();
  const role = session.me.role;
  const userId = session.me.user.id;
  const [form] = Form.useForm<CreateFormValues>();

  const [requests, setRequests] = useState<SupportWardRequest[]>([]);
  const [loading, setLoading] = useState(false);
  const [targetWards, setTargetWards] = useState<SupportWardTarget[]>([]);
  const [targetsLoading, setTargetsLoading] = useState(false);

  const [statusFilter, setStatusFilter] = useState<SupportRequestStatus | "all">("all");
  const [levelFilter, setLevelFilter] = useState<SupportApprovalLevel | "all">("all");
  const [actionError, setActionError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  // Create modal state
  const [createOpen, setCreateOpen] = useState(false);
  const [homeWardId, setHomeWardId] = useState<string | undefined>(undefined);
  const [targetWardId, setTargetWardId] = useState<string | undefined>(undefined);
  const [homeStaff, setHomeStaff] = useState<StaffDetail[]>([]);
  const [homeStaffLoading, setHomeStaffLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Reject modal state
  const [rejectTarget, setRejectTarget] = useState<SupportWardRequest | null>(null);
  const [rejectNote, setRejectNote] = useState("");
  const [rejecting, setRejecting] = useState(false);

  const writableWards = useMemo(() => {
    const writeIds = session.me.scopes?.write_ward_ids;
    if (!writeIds || writeIds.length === 0) return session.me.wards;
    const set = new Set(writeIds);
    return session.me.wards.filter((w) => set.has(w.id));
  }, [session.me.wards, session.me.scopes?.write_ward_ids]);

  const loadRequests = useCallback(async () => {
    setLoading(true);
    setActionError(null);
    try {
      const qs = new URLSearchParams();
      if (statusFilter !== "all") qs.set("status", statusFilter);
      if (levelFilter !== "all") qs.set("approval_level", levelFilter);
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      const list = await api.get<SupportWardRequest[]>(`/support-ward-requests${suffix}`);
      setRequests(list);
    } catch (err) {
      setActionError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [statusFilter, levelFilter]);

  const loadTargetWards = useCallback(async () => {
    setTargetsLoading(true);
    try {
      const list = await api.get<SupportWardTarget[]>("/support-ward-requests/target-wards");
      setTargetWards(list);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setTargetsLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadRequests();
  }, [loadRequests]);

  useEffect(() => {
    void loadTargetWards();
  }, [loadTargetWards]);

  const loadHomeStaff = useCallback(
    async (wid: string) => {
      setHomeStaffLoading(true);
      try {
        const list = await api.get<StaffDetail[]>(`/wards/${wid}/staff?include_archived=false`);
        setHomeStaff(list.filter((s) => !s.archived));
      } catch (err) {
        message.error(errorText(err));
        setHomeStaff([]);
      } finally {
        setHomeStaffLoading(false);
      }
    },
    [message],
  );

  const openCreateModal = () => {
    setCreateError(null);
    form.resetFields();
    const defaultHome = writableWards.find((w) => w.id === session.ward.id)?.id ?? writableWards[0]?.id;
    setHomeWardId(defaultHome);
    setTargetWardId(undefined);
    setHomeStaff([]);
    if (defaultHome) {
      form.setFieldsValue({ home_ward_id: defaultHome });
      void loadHomeStaff(defaultHome);
    }
    setCreateOpen(true);
  };

  const handleHomeWardChange = (nextWardId: string) => {
    setHomeWardId(nextWardId);
    form.setFieldsValue({ staff_id: undefined });
    if (form.getFieldValue("support_ward_id") === nextWardId) {
      form.setFieldsValue({ support_ward_id: undefined });
      setTargetWardId(undefined);
    }
    void loadHomeStaff(nextWardId);
  };

  const targetById = useMemo(
    () => new Map(targetWards.map((w) => [w.ward_id, w])),
    [targetWards],
  );

  const previewApprovalLevel = useMemo<SupportApprovalLevel | null>(() => {
    if (!homeWardId || !targetWardId) return null;
    const homeDept =
      targetById.get(homeWardId)?.department_id ??
      session.me.wards.find((w) => w.id === homeWardId)?.department_id;
    const targetDept = targetById.get(targetWardId)?.department_id;
    return deriveSupportApprovalLevel(homeDept, targetDept);
  }, [homeWardId, targetWardId, targetById, session.me.wards]);

  const availableTargetWards = useMemo(
    () => targetWards.filter((w) => w.ward_id !== homeWardId && w.department_id !== null),
    [targetWards, homeWardId],
  );

  const handleCreateSubmit = async () => {
    setCreateError(null);
    let values: CreateFormValues;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }
    setSubmitting(true);
    try {
      const created = await api.post<SupportWardRequest>("/support-ward-requests", {
        staff_id: values.staff_id,
        home_ward_id: values.home_ward_id,
        support_ward_id: values.support_ward_id,
        note: values.note?.trim() || null,
      });
      message.success(
        created.approval_level === "nursing_dept"
          ? "已提交跨大科支援申请，等待护理部终审"
          : "已提交同大科支援申请，等待科护士长或护理部审批",
      );
      setCreateOpen(false);
      await loadRequests();
    } catch (err) {
      setCreateError(errorText(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleWithdraw = async (req: SupportWardRequest) => {
    setBusyId(req.id);
    setActionError(null);
    try {
      await api.post<SupportWardRequest>(`/support-ward-requests/${req.id}/withdraw`, {
        expected_version: req.version,
      });
      message.success("已撤回跨区支援申请");
      await loadRequests();
    } catch (err) {
      const text = errorText(err);
      setActionError(text);
      message.error(text);
    } finally {
      setBusyId(null);
    }
  };

  const handleApprove = async (req: SupportWardRequest) => {
    setBusyId(req.id);
    setActionError(null);
    try {
      await api.post<SupportWardRequest>(`/support-ward-requests/${req.id}/approve`, {
        expected_version: req.version,
      });
      message.success("跨区支援申请已审批通过，支援授权已自动生效");
      await loadRequests();
      if (onApproved) await onApproved();
      await session.refreshMe();
    } catch (err) {
      const text =
        err instanceof ApiError && err.code === "NURSING_DEPT_APPROVAL_REQUIRED"
          ? "跨大科支援申请仅允许护理部审批，请由护理部执行终审"
          : errorText(err);
      setActionError(text);
      message.error(text);
    } finally {
      setBusyId(null);
    }
  };

  const handleRejectConfirm = async () => {
    if (!rejectTarget) return;
    if (!rejectNote.trim()) {
      message.warning("请填写驳回原因");
      return;
    }
    setRejecting(true);
    setActionError(null);
    try {
      await api.post<SupportWardRequest>(`/support-ward-requests/${rejectTarget.id}/reject`, {
        expected_version: rejectTarget.version,
        note: rejectNote.trim(),
      });
      message.success("已驳回跨区支援申请");
      setRejectTarget(null);
      setRejectNote("");
      await loadRequests();
    } catch (err) {
      const text =
        err instanceof ApiError && err.code === "NURSING_DEPT_APPROVAL_REQUIRED"
          ? "跨大科支援申请仅允许护理部审批或驳回"
          : errorText(err);
      setActionError(text);
      message.error(text);
    } finally {
      setRejecting(false);
    }
  };

  const content = (
    <div data-testid="support-ward-request-panel">
      {actionError && (
        <Alert
          type="error"
          showIcon
          closable
          onClose={() => setActionError(null)}
          className="mb"
          data-testid="support-req-action-error"
          title={actionError}
        />
      )}

      <div className="s43b-filter-row">
        <div className="s43b-filter-group">
          <Select
            size="small"
            className="s43b-filter-select support-req-status-filter"
            value={statusFilter}
            onChange={(v) => setStatusFilter(v)}
            options={[
              { value: "all", label: "全部状态" },
              { value: "pending", label: "待审批" },
              { value: "approved", label: "已通过" },
              { value: "rejected", label: "已驳回" },
              { value: "withdrawn", label: "已撤回" },
            ]}
            aria-label="筛选申请状态"
            data-testid="support-req-status-filter"
          />
          <Select
            size="small"
            className="s43b-filter-select support-req-level-filter"
            value={levelFilter}
            onChange={(v) => setLevelFilter(v)}
            options={[
              { value: "all", label: "全部审批层级" },
              { value: "department", label: "大科审批（同大科）" },
              { value: "nursing_dept", label: "护理部终审（跨大科）" },
            ]}
            aria-label="筛选审批层级"
            data-testid="support-req-level-filter"
          />
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={loading}
            onClick={() => void loadRequests()}
            data-testid="support-req-refresh-btn"
          >
            刷新
          </Button>
        </div>

        {writableWards.length > 0 && (
          <Button
            type="primary"
            size={compact ? "middle" : "small"}
            icon={<PlusOutlined />}
            onClick={openCreateModal}
            data-testid="support-req-create-btn"
          >
            发起跨区支援申请
          </Button>
        )}
      </div>

      <Table<SupportWardRequest>
        size="small"
        rowKey="id"
        loading={loading}
        scroll={{ x: true }}
        pagination={{ pageSize: 15, hideOnSinglePage: true }}
        dataSource={requests}
        data-testid="support-requests-table"
        columns={[
          {
            title: "支援人员",
            width: 132,
            render: (_, r) => (
              <span>
                {r.staff_name || r.staff_id}
                {r.staff_code ? `（${r.staff_code}）` : ""}
              </span>
            ),
          },
          {
            title: "所属病区",
            render: (_, r) => (
              <div>
                <div>{r.home_ward_name || r.home_ward_id}</div>
                {r.home_department_name && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {r.home_department_name}
                  </Typography.Text>
                )}
              </div>
            ),
          },
          {
            title: "目标支援病区",
            render: (_, r) => (
              <div>
                <div>{r.support_ward_name || r.support_ward_id}</div>
                {r.support_department_name && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {r.support_department_name}
                  </Typography.Text>
                )}
              </div>
            ),
          },
          {
            title: "审批层级",
            width: 156,
            render: (_, r) => (
              <Tag
                color={r.approval_level === "nursing_dept" ? "purple" : "blue"}
                data-testid={`support-req-level-${r.id}`}
              >
                {SUPPORT_APPROVAL_LEVEL_TEXT[r.approval_level]}
              </Tag>
            ),
          },
          {
            title: "状态",
            width: 90,
            render: (_, r) => {
              const meta = SUPPORT_REQUEST_STATUS_META[r.status];
              return (
                <Tag color={meta.color} data-testid={`support-req-status-${r.id}`}>
                  {meta.label}
                </Tag>
              );
            },
          },
          {
            title: "备注与意见",
            render: (_, r) => (
              <div>
                <div>{r.note || "—"}</div>
                {r.decision_note && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    审批意见：{r.decision_note}
                  </Typography.Text>
                )}
              </div>
            ),
          },
          {
            title: "操作",
            width: 190,
            render: (_, r) => {
              if (r.status !== "pending") {
                return (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {r.decided_by_name ? `${r.decided_by_name}已处理` : "已结束"}
                  </Typography.Text>
                );
              }
              const canDecide = canDecideSupportRequest(role, r.approval_level);
              const canWithdraw = canWithdrawSupportRequest(userId, r);
              const isDeptHeadBlockedCrossDept =
                role === "dept_head_nurse" && r.approval_level === "nursing_dept";

              return (
                <Space size={4} wrap>
                  {canDecide && (
                    <>
                      <Button
                        size="small"
                        type="primary"
                        icon={<CheckOutlined />}
                        loading={busyId === r.id}
                        onClick={() => void handleApprove(r)}
                        data-testid={`support-req-approve-${r.id}`}
                      >
                        通过
                      </Button>
                      <Button
                        size="small"
                        danger
                        icon={<CloseOutlined />}
                        loading={busyId === r.id}
                        onClick={() => {
                          setRejectTarget(r);
                          setRejectNote("");
                        }}
                        data-testid={`support-req-reject-${r.id}`}
                      >
                        驳回
                      </Button>
                    </>
                  )}
                  {isDeptHeadBlockedCrossDept && (
                    <Tooltip title="跨大科支援申请仅允许护理部审批">
                      <Tag color="purple" data-testid={`support-req-nursing-only-${r.id}`}>
                        需护理部终审
                      </Tag>
                    </Tooltip>
                  )}
                  {canWithdraw && (
                    <Popconfirm
                      title="确认撤回这条跨区支援申请？"
                      okText="确认撤回"
                      cancelText="取消"
                      onConfirm={() => void handleWithdraw(r)}
                    >
                      <Button
                        size="small"
                        icon={<RollbackOutlined />}
                        loading={busyId === r.id}
                        data-testid={`support-req-withdraw-${r.id}`}
                      >
                        撤回
                      </Button>
                    </Popconfirm>
                  )}
                </Space>
              );
            },
          },
        ]}
      />

      <Modal
        open={createOpen}
        title="发起跨病区支援申请"
        onCancel={() => setCreateOpen(false)}
        onOk={() => void handleCreateSubmit()}
        okText="提交申请"
        cancelText="取消"
        confirmLoading={submitting}
        destroyOnHidden
        okButtonProps={{ "data-testid": "support-req-submit-btn" } as Record<string, string>}
      >
        <div data-testid="support-req-create-modal">
          {createError && (
            <Alert
              type="error"
              showIcon
              className="mb"
              data-testid="support-req-create-error"
              title={createError}
            />
          )}

          <Form form={form} layout="vertical" requiredMark="optional">
            <Form.Item
              label="所属病区"
              name="home_ward_id"
              rules={[{ required: true, message: "请选择人员所属病区" }]}
            >
              <Select
                className="support-req-home-ward-select"
                placeholder="选择所属病区"
                onChange={handleHomeWardChange}
                options={writableWards.map((w) => ({
                  value: w.id,
                  label: `${w.name}（${w.code}）`,
                }))}
                aria-label="申请所属病区"
              />
            </Form.Item>

            <Form.Item
              label="支援人员"
              name="staff_id"
              rules={[{ required: true, message: "请选择支援人员" }]}
            >
              <Select
                className="support-req-staff-select"
                placeholder={homeWardId ? "选择在册人员" : "请先选择所属病区"}
                disabled={!homeWardId}
                loading={homeStaffLoading}
                options={homeStaff.map((s) => ({
                  value: s.id,
                  label: `${s.name}（${s.code}）`,
                }))}
                aria-label="申请支援人员"
              />
            </Form.Item>

            <Form.Item
              label="目标支援病区"
              name="support_ward_id"
              rules={[{ required: true, message: "请选择目标支援病区" }]}
            >
              <Select
                className="support-req-target-ward-select"
                placeholder="选择同大科或跨大科目标病区"
                disabled={!homeWardId}
                loading={targetsLoading}
                onChange={(v: string) => setTargetWardId(v)}
                options={availableTargetWards.map((w) => ({
                  value: w.ward_id,
                  label: `${w.ward_name}（${w.ward_code}${w.department_name ? ` · ${w.department_name}` : ""}）`,
                }))}
                aria-label="申请目标支援病区"
              />
            </Form.Item>

            {previewApprovalLevel && (
              <Alert
                type={previewApprovalLevel === "nursing_dept" ? "warning" : "info"}
                showIcon
                className="mb"
                data-testid="support-req-level-preview"
                title={
                  previewApprovalLevel === "nursing_dept"
                    ? "审批层级：护理部终审（跨大科支援，仅护理部可审批通过）"
                    : "审批层级：大科审批（同大科支援，科护士长或护理部均可审批）"
                }
              />
            )}

            <Form.Item label="申请说明（选填）" name="note">
              <Input.TextArea
                rows={2}
                maxLength={300}
                placeholder="填写支援原因或周期说明"
                data-testid="support-req-note-input"
              />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Modal
        open={Boolean(rejectTarget)}
        title="驳回跨区支援申请"
        onCancel={() => {
          setRejectTarget(null);
          setRejectNote("");
        }}
        onOk={() => void handleRejectConfirm()}
        okText="确认驳回"
        okButtonProps={{
          danger: true,
          ...({ "data-testid": "support-req-reject-confirm" } as Record<string, string>),
        }}
        cancelText="取消"
        confirmLoading={rejecting}
        destroyOnHidden
      >
        <div data-testid="support-req-reject-modal">
          <Typography.Paragraph type="secondary">
            请填写驳回原因，系统将私发通知申请人。
          </Typography.Paragraph>
          <Input.TextArea
            rows={3}
            maxLength={300}
            value={rejectNote}
            onChange={(e) => setRejectNote(e.target.value)}
            placeholder="请输入驳回原因"
            data-testid="support-req-reject-note"
          />
        </div>
      </Modal>
    </div>
  );

  if (compact) return content;

  return (
    <Card size="small" title="跨病区支援二级申请与审批" className="s43b-support-panel">
      {content}
    </Card>
  );
}
