// S37 T5 (AC-04, AC-05, AC-08): Night allowance standards, ward monthly claims, nursing_dept review/freeze,
// settled-month deduplicated correction deltas & standalone Excel export tab.

import {
  CheckOutlined,
  CloseOutlined,
  DownloadOutlined,
  EditOutlined,
  EyeOutlined,
  LockOutlined,
  PlusOutlined,
  SendOutlined,
  SyncOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import { useCallback, useEffect, useState } from "react";

import { api, download } from "../api/client";
import type {
  DeltaCorrectionResponse,
  DeltaOriginalRecordKind,
  NightAllowanceClaim,
  NightAllowanceClaimItem,
  NightAllowanceStandard,
  NightClaimStatus,
  NightStandardScopeLevel,
  SettlementDeltaKind,
  SettlementDeltaRecord,
  SettlementDeltaStatus,
  Staff,
} from "../api/types";
import {
  DELTA_ORIGINAL_RECORD_KIND_TEXT,
  formatYuan,
  HOURS_RULE_SCOPE_LEVEL_TEXT,
  NIGHT_CLAIM_STATUS_TEXT,
  SETTLEMENT_DELTA_KIND_TEXT,
  SETTLEMENT_DELTA_STATUS_TEXT,
} from "../labels";
import { errorText } from "../useLoad";

interface Props {
  wardId: string;
  month: string;
  canWriteClaim: boolean;
  isNursingDept: boolean;
  tenantId: string;
  campusId: string | null;
  departmentId: string | null;
  staffList: Staff[];
}

interface StandardFormValues {
  scope_level: NightStandardScopeLevel;
  shift_code: string;
  staff_level: string;
  unit_amount_cents: number;
  summer_multiplier: number;
  holiday_multiplier: number;
  effective_from: string;
}

interface CorrectionFormValues {
  staff_id: string;
  original_record_kind: DeltaOriginalRecordKind;
  original_record_id: string;
  delta_kind: SettlementDeltaKind;
  delta_workload_minutes: number;
  delta_performance_minutes: number;
  delta_night_count: number;
  delta_amount_cents: number;
  correction_key: string;
  reason: string;
}

const CLAIM_STATUS_COLOR: Record<NightClaimStatus, string> = {
  draft: "default",
  submitted: "processing",
  approved: "blue",
  rejected: "warning",
  settled: "red",
};

const DELTA_STATUS_COLOR: Record<SettlementDeltaStatus, string> = {
  pending: "orange",
  included_in_claim: "blue",
  settled: "green",
};

export function NightAllowanceTab({
  wardId,
  month,
  canWriteClaim,
  isNursingDept,
  tenantId,
  campusId,
  departmentId,
  staffList,
}: Props) {
  const { message } = App.useApp();
  const [standards, setStandards] = useState<NightAllowanceStandard[]>([]);
  const [claims, setClaims] = useState<NightAllowanceClaim[]>([]);
  const [deltas, setDeltas] = useState<SettlementDeltaRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);

  // Delta filters
  const [deltaOrigMonth, setDeltaOrigMonth] = useState("");
  const [deltaTargetMonth, setDeltaTargetMonth] = useState("");
  const [deltaKindFilter, setDeltaKindFilter] = useState<SettlementDeltaKind | undefined>(undefined);
  const [dedupBanner, setDedupBanner] = useState<string | null>(null);

  // Modals & Drawer
  const [stdModalOpen, setStdModalOpen] = useState(false);
  const [stdForm] = Form.useForm<StandardFormValues>();
  const [detailClaim, setDetailClaim] = useState<NightAllowanceClaim | null>(null);
  const [rejectTarget, setRejectTarget] = useState<NightAllowanceClaim | null>(null);
  const [rejectNote, setRejectNote] = useState("");
  const [corrClaim, setCorrClaim] = useState<NightAllowanceClaim | null>(null);
  const [corrForm] = Form.useForm<CorrectionFormValues>();

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const deltaParams = new URLSearchParams({ ward_id: wardId });
      if (deltaOrigMonth.trim()) deltaParams.set("original_month", deltaOrigMonth.trim());
      if (deltaTargetMonth.trim()) deltaParams.set("target_month", deltaTargetMonth.trim());
      if (deltaKindFilter) deltaParams.set("delta_kind", deltaKindFilter);

      const [stdRes, claimRes, deltaRes] = await Promise.all([
        api.get<{ standards: NightAllowanceStandard[] }>("/hours-payroll/night-standards"),
        api.get<{ claims: NightAllowanceClaim[] }>(
          `/hours-payroll/night-claims?ward_id=${encodeURIComponent(wardId)}`,
        ),
        api.get<{ deltas: SettlementDeltaRecord[] }>(`/hours-payroll/deltas?${deltaParams.toString()}`),
      ]);
      setStandards(stdRes.standards);
      setClaims(claimRes.claims);
      setDeltas(deltaRes.deltas);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [wardId, deltaOrigMonth, deltaTargetMonth, deltaKindFilter, message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreateStandard = async (values: StandardFormValues) => {
    const scopeId =
      values.scope_level === "department" && departmentId
        ? departmentId
        : values.scope_level === "campus" && campusId
          ? campusId
          : tenantId;
    setBusy(true);
    try {
      await api.post<NightAllowanceStandard>("/hours-payroll/night-standards", {
        scope_level: values.scope_level,
        scope_id: scopeId,
        shift_code: values.shift_code.trim(),
        staff_level: values.staff_level.trim() || "*",
        unit_amount_cents: values.unit_amount_cents,
        summer_multiplier: values.summer_multiplier,
        holiday_multiplier: values.holiday_multiplier,
        effective_from: values.effective_from.trim(),
      });
      message.success("夜班费标准已创建");
      setStdModalOpen(false);
      stdForm.resetFields();
      await loadAll();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleGenerateClaim = async () => {
    setBusy(true);
    try {
      const claim = await api.post<NightAllowanceClaim>("/hours-payroll/night-claims/generate", {
        ward_id: wardId,
        settlement_month: month,
      });
      message.success(
        `${month} 夜班费申报草案已生成：${claim.total_night_count} 班次，应付 ${formatYuan(claim.total_payable_amount_cents)}`,
      );
      await loadAll();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSubmitClaim = async (claim: NightAllowanceClaim) => {
    setBusy(true);
    try {
      await api.post<NightAllowanceClaim>(`/hours-payroll/night-claims/${claim.id}/submit`, {
        expected_version: claim.version,
      });
      message.success(`${claim.settlement_month} 夜班费申报已提交护理部审核`);
      await loadAll();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleApproveClaim = async (claim: NightAllowanceClaim) => {
    setBusy(true);
    try {
      await api.post<NightAllowanceClaim>(`/hours-payroll/night-claims/${claim.id}/approve`, {
        expected_version: claim.version,
        review_note: "护理部审核通过",
      });
      message.success(`${claim.settlement_month} 夜班费申报审核通过`);
      await loadAll();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleRejectClaim = async () => {
    if (!rejectTarget || !rejectNote.trim()) {
      message.warning("请填写退回原因");
      return;
    }
    setBusy(true);
    try {
      await api.post<NightAllowanceClaim>(`/hours-payroll/night-claims/${rejectTarget.id}/reject`, {
        expected_version: rejectTarget.version,
        review_note: rejectNote.trim(),
      });
      message.success(`${rejectTarget.settlement_month} 夜班费申报已退回病区修改`);
      setRejectTarget(null);
      setRejectNote("");
      await loadAll();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSettleClaim = async (claim: NightAllowanceClaim) => {
    setBusy(true);
    try {
      await api.post<NightAllowanceClaim>(`/hours-payroll/night-claims/${claim.id}/settle`, {
        expected_version: claim.version,
      });
      message.success(`${claim.settlement_month} 已月结冻结，原月快照与工时已锁定`);
      await loadAll();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleOpenDetail = async (claim: NightAllowanceClaim) => {
    setBusy(true);
    try {
      const full = await api.get<NightAllowanceClaim>(`/hours-payroll/night-claims/${claim.id}`);
      setDetailClaim(full);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleOpenCorrection = async (claim: NightAllowanceClaim) => {
    let firstStaffId = staffList[0]?.id ?? "";
    let firstRecordId = claim.id;
    try {
      const full = await api.get<NightAllowanceClaim>(`/hours-payroll/night-claims/${claim.id}`);
      if (full.items && full.items[0]) {
        firstStaffId = full.items[0].staff_id;
        firstRecordId = full.items[0].work_hour_entry_id;
      }
    } catch {
      // Fallback to default values
    }
    corrForm.setFieldsValue({
      staff_id: firstStaffId,
      original_record_kind: "work_hour_entry",
      original_record_id: firstRecordId,
      delta_kind: "hours_and_allowance",
      delta_workload_minutes: 60,
      delta_performance_minutes: 60,
      delta_night_count: 1,
      delta_amount_cents: 12000,
      correction_key: `corr:${claim.settlement_month}:${firstRecordId}`,
      reason: "已结算月补登夜班差额",
    });
    setCorrClaim(claim);
  };

  const handleSubmitCorrection = async (values: CorrectionFormValues) => {
    if (!corrClaim) return;
    setBusy(true);
    try {
      const res = await api.post<DeltaCorrectionResponse>("/hours-payroll/deltas/correction", {
        ward_id: wardId,
        staff_id: values.staff_id,
        original_month: corrClaim.settlement_month,
        original_record_id: values.original_record_id.trim(),
        original_record_kind: values.original_record_kind,
        delta_kind: values.delta_kind,
        delta_workload_minutes: values.delta_workload_minutes,
        delta_performance_minutes: values.delta_performance_minutes,
        delta_night_count: values.delta_night_count,
        delta_amount_cents: values.delta_amount_cents,
        correction_key: values.correction_key.trim(),
        reason: values.reason.trim(),
      });
      if (res.deduplicated) {
        const notice = `防重提示：幂等键 ${res.delta.correction_key} 已入账至 ${res.delta.target_month}，本次重试未重复记账`;
        setDedupBanner(notice);
        message.info(notice);
      } else {
        setDedupBanner(null);
        message.success(
          `已结算更正成功：原月 ${res.delta.original_month} 保持不变，差额顺延入账至 ${res.delta.target_month}`,
        );
      }
      setCorrClaim(null);
      await loadAll();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleExportDeltas = async () => {
    const params = new URLSearchParams({ ward_id: wardId });
    if (deltaOrigMonth.trim()) params.set("original_month", deltaOrigMonth.trim());
    if (deltaTargetMonth.trim()) params.set("target_month", deltaTargetMonth.trim());
    if (deltaKindFilter) params.set("delta_kind", deltaKindFilter);
    try {
      await download(
        `/hours-payroll/deltas/export.xlsx?${params.toString()}`,
        `settlement-deltas-${deltaTargetMonth.trim() || deltaOrigMonth.trim() || "all"}.xlsx`,
      );
      message.success("差额台账 Excel 已导出");
    } catch (err) {
      message.error(errorText(err));
    }
  };

  return (
    <div data-testid="night-allowance-tab">
      <Card
        size="small"
        title="夜班费标准配置（护理部版本化维护）"
        className="mb"
        data-testid="night-standards-card"
        extra={
          isNursingDept && (
            <Button
              size="small"
              type="primary"
              icon={<PlusOutlined />}
              onClick={() => {
                stdForm.setFieldsValue({
                  scope_level: campusId ? "campus" : "tenant",
                  shift_code: "N",
                  staff_level: "*",
                  unit_amount_cents: 12000,
                  summer_multiplier: 1.0,
                  holiday_multiplier: 1.5,
                  effective_from: `${month}-01`,
                });
                setStdModalOpen(true);
              }}
              data-testid="night-std-add-btn"
            >
              新增夜班费标准
            </Button>
          )
        }
      >
        <Table<NightAllowanceStandard>
          size="small"
          rowKey="id"
          loading={loading}
          scroll={{ x: true }}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          dataSource={standards}
          locale={{ emptyText: <Empty description="暂无夜班费标准" /> }}
          data-testid="night-standards-table"
          columns={[
            {
              title: "适用层级",
              dataIndex: "scope_level",
              render: (v: NightStandardScopeLevel) => HOURS_RULE_SCOPE_LEVEL_TEXT[v] ?? v,
            },
            { title: "班种", dataIndex: "shift_code" },
            { title: "职级", dataIndex: "staff_level" },
            {
              title: "单价",
              dataIndex: "unit_amount_cents",
              render: (v: number) => <strong>{formatYuan(v)}</strong>,
            },
            { title: "夏季系数", dataIndex: "summer_multiplier" },
            { title: "节假日系数", dataIndex: "holiday_multiplier" },
            { title: "生效日期", dataIndex: "effective_from" },
            { title: "版本", dataIndex: "version", render: (v: number) => `v${v}` },
          ]}
        />
      </Card>

      <Card
        size="small"
        title="病区月度夜班费申报与护理部审核冻结"
        className="mb"
        data-testid="night-claims-card"
        extra={
          canWriteClaim && (
            <Button
              size="small"
              type="primary"
              icon={<SyncOutlined />}
              loading={busy}
              onClick={() => void handleGenerateClaim()}
              data-testid="night-claim-generate-btn"
            >
              生成/刷新 {month} 申报单
            </Button>
          )
        }
      >
        <Table<NightAllowanceClaim>
          size="small"
          rowKey="id"
          loading={loading}
          scroll={{ x: true }}
          pagination={{ pageSize: 12, hideOnSinglePage: true }}
          dataSource={claims}
          locale={{ emptyText: <Empty description="暂无月度夜班费申报单" /> }}
          data-testid="night-claims-table"
          columns={[
            { title: "结算月", dataIndex: "settlement_month", width: 100 },
            { title: "病区", dataIndex: "ward_name" },
            {
              title: "状态",
              dataIndex: "status",
              render: (v: NightClaimStatus) => (
                <Tag color={CLAIM_STATUS_COLOR[v]} icon={v === "settled" ? <LockOutlined /> : undefined}>
                  {NIGHT_CLAIM_STATUS_TEXT[v] ?? v}
                </Tag>
              ),
            },
            { title: "夜班数", dataIndex: "total_night_count" },
            {
              title: "当月基准金额",
              dataIndex: "total_base_amount_cents",
              render: (v: number) => formatYuan(v),
            },
            {
              title: "顺延差额",
              dataIndex: "total_delta_amount_cents",
              render: (v: number) => formatYuan(v),
            },
            {
              title: "应付总额",
              dataIndex: "total_payable_amount_cents",
              render: (v: number) => <strong>{formatYuan(v)}</strong>,
            },
            {
              title: "操作",
              render: (_, r) => (
                <Space size={4} wrap>
                  <Button
                    size="small"
                    icon={<EyeOutlined />}
                    onClick={() => void handleOpenDetail(r)}
                    data-testid={`night-claim-detail-btn-${r.settlement_month}`}
                  >
                    明细
                  </Button>
                  {canWriteClaim && (r.status === "draft" || r.status === "rejected") && (
                    <Button
                      size="small"
                      type="primary"
                      icon={<SendOutlined />}
                      loading={busy}
                      onClick={() => void handleSubmitClaim(r)}
                      data-testid={`night-claim-submit-btn-${r.settlement_month}`}
                    >
                      提交审核
                    </Button>
                  )}
                  {isNursingDept && r.status === "submitted" && (
                    <>
                      <Button
                        size="small"
                        type="primary"
                        icon={<CheckOutlined />}
                        loading={busy}
                        onClick={() => void handleApproveClaim(r)}
                        data-testid={`night-claim-approve-btn-${r.settlement_month}`}
                      >
                        审核通过
                      </Button>
                      <Button
                        size="small"
                        danger
                        icon={<CloseOutlined />}
                        loading={busy}
                        onClick={() => {
                          setRejectTarget(r);
                          setRejectNote("");
                        }}
                        data-testid={`night-claim-reject-btn-${r.settlement_month}`}
                      >
                        退回
                      </Button>
                    </>
                  )}
                  {isNursingDept && r.status === "approved" && (
                    <>
                      <Button
                        size="small"
                        type="primary"
                        danger
                        icon={<LockOutlined />}
                        loading={busy}
                        onClick={() => void handleSettleClaim(r)}
                        data-testid={`night-claim-settle-btn-${r.settlement_month}`}
                      >
                        月结冻结
                      </Button>
                      <Button
                        size="small"
                        danger
                        icon={<CloseOutlined />}
                        loading={busy}
                        onClick={() => {
                          setRejectTarget(r);
                          setRejectNote("");
                        }}
                        data-testid={`night-claim-reject-btn-${r.settlement_month}`}
                      >
                        退回重算
                      </Button>
                    </>
                  )}
                  {canWriteClaim && r.status === "settled" && (
                    <Button
                      size="small"
                      icon={<EditOutlined />}
                      onClick={() => void handleOpenCorrection(r)}
                      data-testid={`night-claim-correct-btn-${r.settlement_month}`}
                    >
                      发起已结算更正
                    </Button>
                  )}
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Card
        size="small"
        title={`已结算更正差额台账（${deltas.length} 条）`}
        data-testid="night-deltas-card"
        extra={
          <Button
            size="small"
            icon={<DownloadOutlined />}
            onClick={() => void handleExportDeltas()}
            data-testid="delta-export-btn"
          >
            导出差额 Excel
          </Button>
        }
      >
        {dedupBanner && (
          <Alert
            type="warning"
            showIcon
            closable
            className="mb"
            title={dedupBanner}
            onClose={() => setDedupBanner(null)}
            data-testid="delta-deduplicated-alert"
          />
        )}

        <Space wrap size={8} className="mb">
          <Input
            size="small"
            style={{ width: 140 }}
            placeholder="原结算月 YYYY-MM"
            value={deltaOrigMonth}
            onChange={(e) => setDeltaOrigMonth(e.target.value)}
            data-testid="delta-filter-original-month"
            aria-label="筛选原结算月"
          />
          <Input
            size="small"
            style={{ width: 140 }}
            placeholder="目标月 YYYY-MM"
            value={deltaTargetMonth}
            onChange={(e) => setDeltaTargetMonth(e.target.value)}
            data-testid="delta-filter-target-month"
            aria-label="筛选入账目标月"
          />
          <Select
            size="small"
            allowClear
            style={{ width: 160 }}
            placeholder="全部差额类型"
            value={deltaKindFilter}
            onChange={setDeltaKindFilter}
            data-testid="delta-filter-kind"
            aria-label="筛选差额类型"
            options={(Object.keys(SETTLEMENT_DELTA_KIND_TEXT) as SettlementDeltaKind[]).map((k) => ({
              value: k,
              label: SETTLEMENT_DELTA_KIND_TEXT[k],
            }))}
          />
          <Button size="small" onClick={() => void loadAll()} data-testid="delta-filter-apply-btn">
            筛选
          </Button>
        </Space>

        <Table<SettlementDeltaRecord>
          size="small"
          rowKey="id"
          loading={loading}
          scroll={{ x: true }}
          pagination={{ pageSize: 20, hideOnSinglePage: true }}
          dataSource={deltas}
          locale={{ emptyText: <Empty description="暂无已结算更正差额记录" /> }}
          data-testid="night-deltas-table"
          columns={[
            { title: "原结算月", dataIndex: "original_month", width: 95 },
            {
              title: "顺延目标月",
              dataIndex: "target_month",
              width: 100,
              render: (v: string) => <Tag color="purple">{v}</Tag>,
            },
            {
              title: "姓名",
              render: (_, r) => `${r.staff_name ?? "—"}（${r.staff_code ?? "—"}）`,
            },
            {
              title: "差额类型",
              dataIndex: "delta_kind",
              render: (v: SettlementDeltaKind) => SETTLEMENT_DELTA_KIND_TEXT[v] ?? v,
            },
            {
              title: "工时差额(人力/绩效)",
              render: (_, r) => `${r.delta_workload_minutes} / ${r.delta_performance_minutes} 分`,
            },
            { title: "夜班差额", dataIndex: "delta_night_count" },
            {
              title: "金额差额",
              dataIndex: "delta_amount_cents",
              render: (v: number) => <strong>{formatYuan(v)}</strong>,
            },
            {
              title: "状态",
              dataIndex: "status",
              render: (v: SettlementDeltaStatus) => (
                <Tag color={DELTA_STATUS_COLOR[v]}>{SETTLEMENT_DELTA_STATUS_TEXT[v] ?? v}</Tag>
              ),
            },
            { title: "更正原因", dataIndex: "reason" },
          ]}
        />
      </Card>

      <Modal
        open={stdModalOpen}
        title="新增夜班费标准"
        okText="保存标准"
        cancelText="取消"
        confirmLoading={busy}
        onOk={() => void stdForm.submit()}
        onCancel={() => setStdModalOpen(false)}
        destroyOnHidden
      >
        <div data-testid="night-std-modal">
          <Form form={stdForm} layout="vertical" onFinish={(v) => void handleCreateStandard(v)}>
            <Form.Item name="scope_level" label="适用层级" rules={[{ required: true }]}>
              <Select
                options={[
                  { value: "tenant", label: HOURS_RULE_SCOPE_LEVEL_TEXT.tenant },
                  ...(campusId ? [{ value: "campus", label: HOURS_RULE_SCOPE_LEVEL_TEXT.campus }] : []),
                  ...(departmentId ? [{ value: "department", label: HOURS_RULE_SCOPE_LEVEL_TEXT.department }] : []),
                ]}
              />
            </Form.Item>
            <Space size={12}>
              <Form.Item name="shift_code" label="班种代码" rules={[{ required: true }]}>
                <Input placeholder="N" data-testid="std-shift-code-input" />
              </Form.Item>
              <Form.Item name="staff_level" label="职级（* 表示通用）" rules={[{ required: true }]}>
                <Input placeholder="*" data-testid="std-staff-level-input" />
              </Form.Item>
            </Space>
            <Space size={12}>
              <Form.Item name="unit_amount_cents" label="单价（分，如 12000=¥120）" rules={[{ required: true }]}>
                <InputNumber min={0} step={1000} style={{ width: 200 }} data-testid="std-amount-cents-input" />
              </Form.Item>
              <Form.Item name="effective_from" label="生效日期" rules={[{ required: true }]}>
                <Input placeholder="2026-01-01" data-testid="std-effective-from-input" />
              </Form.Item>
            </Space>
            <Space size={12}>
              <Form.Item name="summer_multiplier" label="夏季系数" rules={[{ required: true }]}>
                <InputNumber min={0.1} step={0.1} />
              </Form.Item>
              <Form.Item name="holiday_multiplier" label="节假日系数" rules={[{ required: true }]}>
                <InputNumber min={0.1} step={0.1} />
              </Form.Item>
            </Space>
          </Form>
        </div>
      </Modal>

      <Modal
        open={Boolean(rejectTarget)}
        title={`退回 ${rejectTarget?.settlement_month ?? ""} 夜班费申报`}
        okText="确认退回"
        cancelText="取消"
        confirmLoading={busy}
        onOk={() => void handleRejectClaim()}
        onCancel={() => setRejectTarget(null)}
        destroyOnHidden
      >
        <Input.TextArea
          rows={3}
          placeholder="请输入退回原因"
          value={rejectNote}
          onChange={(e) => setRejectNote(e.target.value)}
          data-testid="claim-reject-note-input"
        />
      </Modal>

      <Modal
        open={Boolean(corrClaim)}
        title={`发起已结算更正（原结算月 ${corrClaim?.settlement_month ?? ""}）`}
        okText="提交更正差额"
        cancelText="取消"
        confirmLoading={busy}
        onOk={() => void corrForm.submit()}
        onCancel={() => setCorrClaim(null)}
        destroyOnHidden
      >
        <div data-testid="delta-correction-modal">
          <Alert
            type="info"
            showIcon
            className="mb"
            title="原月数据冻结不可篡改，差额将自动顺延至后续首个未结算自然月"
            description="使用相同的幂等更正键与差额载荷重试时，系统将严格防重，绝不重复入账。"
          />
          <Form form={corrForm} layout="vertical" onFinish={(v) => void handleSubmitCorrection(v)}>
            <Form.Item name="staff_id" label="人员" rules={[{ required: true }]}>
              <Select
                showSearch
                optionFilterProp="label"
                data-testid="corr-staff-select"
                options={staffList.map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))}
              />
            </Form.Item>
            <Space size={12}>
              <Form.Item name="original_record_kind" label="原记录类型" rules={[{ required: true }]}>
                <Select
                  style={{ width: 170 }}
                  options={(Object.keys(DELTA_ORIGINAL_RECORD_KIND_TEXT) as DeltaOriginalRecordKind[]).map((k) => ({
                    value: k,
                    label: DELTA_ORIGINAL_RECORD_KIND_TEXT[k],
                  }))}
                />
              </Form.Item>
              <Form.Item name="delta_kind" label="差额类型" rules={[{ required: true }]}>
                <Select
                  style={{ width: 170 }}
                  options={(Object.keys(SETTLEMENT_DELTA_KIND_TEXT) as SettlementDeltaKind[]).map((k) => ({
                    value: k,
                    label: SETTLEMENT_DELTA_KIND_TEXT[k],
                  }))}
                />
              </Form.Item>
            </Space>
            <Form.Item name="original_record_id" label="原记录 ID（UUID）" rules={[{ required: true }]}>
              <Input data-testid="corr-orig-record-id-input" />
            </Form.Item>
            <Space size={12} wrap>
              <Form.Item name="delta_workload_minutes" label="人力工时差(分)" rules={[{ required: true }]}>
                <InputNumber style={{ width: 110 }} data-testid="corr-delta-workload-input" />
              </Form.Item>
              <Form.Item name="delta_performance_minutes" label="绩效工时差(分)" rules={[{ required: true }]}>
                <InputNumber style={{ width: 110 }} data-testid="corr-delta-perf-input" />
              </Form.Item>
              <Form.Item name="delta_night_count" label="夜班差" rules={[{ required: true }]}>
                <InputNumber style={{ width: 90 }} data-testid="corr-delta-night-input" />
              </Form.Item>
              <Form.Item name="delta_amount_cents" label="金额差(分)" rules={[{ required: true }]}>
                <InputNumber style={{ width: 120 }} data-testid="corr-delta-amount-input" />
              </Form.Item>
            </Space>
            <Form.Item name="correction_key" label="幂等更正键（correction_key）" rules={[{ required: true }]}>
              <Input data-testid="corr-key-input" />
            </Form.Item>
            <Form.Item name="reason" label="更正原因" rules={[{ required: true }]}>
              <Input data-testid="corr-reason-input" />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Drawer
        open={Boolean(detailClaim)}
        onClose={() => setDetailClaim(null)}
        title={detailClaim ? `${detailClaim.settlement_month} 夜班费申报明细` : "申报明细"}
        size={720}
      >
        {detailClaim && (
          <>
            <Descriptions size="small" column={2} bordered className="mb">
              <Descriptions.Item label="状态">
                <Tag color={CLAIM_STATUS_COLOR[detailClaim.status]}>
                  {NIGHT_CLAIM_STATUS_TEXT[detailClaim.status]}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="夜班次数">{detailClaim.total_night_count}</Descriptions.Item>
              <Descriptions.Item label="当月基准">{formatYuan(detailClaim.total_base_amount_cents)}</Descriptions.Item>
              <Descriptions.Item label="顺延差额">{formatYuan(detailClaim.total_delta_amount_cents)}</Descriptions.Item>
              <Descriptions.Item label="应付总额">
                <strong>{formatYuan(detailClaim.total_payable_amount_cents)}</strong>
              </Descriptions.Item>
              <Descriptions.Item label="审核备注">{detailClaim.review_note || "—"}</Descriptions.Item>
            </Descriptions>

            <Typography.Title level={5}>当月夜班费明细（{detailClaim.items?.length ?? 0} 条）</Typography.Title>
            <Table<NightAllowanceClaimItem>
              size="small"
              rowKey="id"
              pagination={false}
              className="mb"
              dataSource={detailClaim.items ?? []}
              columns={[
                { title: "日期", dataIndex: "duty_date", width: 105 },
                { title: "姓名", render: (_, r) => `${r.staff_name ?? "—"}（${r.staff_code ?? "—"}）` },
                { title: "班种", dataIndex: "shift_code", width: 70 },
                { title: "单价", dataIndex: "unit_amount_cents", render: (v: number) => formatYuan(v) },
                { title: "系数", dataIndex: "applied_multiplier" },
                { title: "金额", dataIndex: "amount_cents", render: (v: number) => <strong>{formatYuan(v)}</strong> },
              ]}
            />
          </>
        )}
      </Drawer>
    </div>
  );
}
