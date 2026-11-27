// S38 T5 (AC-08): Tab 2 — Hospital interface contracts (HR sync, gate attendance, performance
// push/replay/export) and unified delivery batch ledger.

import { DownloadOutlined, ReloadOutlined, RetweetOutlined, SendOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Empty,
  Input,
  Row,
  Select,
  Space,
  Table,
  Tag,
} from "antd";
import { useCallback, useEffect, useState } from "react";

import { api, download } from "../api/client";
import type {
  IntegrationBatchStatus,
  IntegrationContractMode,
  IntegrationDeliveryBatch,
  IntegrationDirection,
  IntegrationInterfaceKind,
  OrgReportCaliber,
  PerformanceBatchStatus,
  PerformancePushBatch,
  PerformancePushMode,
} from "../api/types";
import {
  formatYuan,
  INTEGRATION_BATCH_STATUS_TEXT,
  INTEGRATION_CONTRACT_MODE_TEXT,
  INTEGRATION_DIRECTION_TEXT,
  INTEGRATION_INTERFACE_KIND_TEXT,
  ORG_REPORT_CALIBER_TEXT,
  PERFORMANCE_BATCH_STATUS_TEXT,
  PERFORMANCE_PUSH_MODE_TEXT,
} from "../labels";
import { errorText } from "../useLoad";

interface Props {
  month: string;
  isNursingDept: boolean;
  canViewBatches: boolean;
  defaultWardCode: string;
}

export function HospitalInterfacesTab({
  month,
  isNursingDept,
  canViewBatches,
  defaultWardCode,
}: Props) {
  const { message } = App.useApp();

  // Delivery batches ledger
  const [batches, setBatches] = useState<IntegrationDeliveryBatch[]>([]);
  const [batchesLoading, setBatchesLoading] = useState(false);
  const [kindFilter, setKindFilter] = useState<string>("");

  // Performance push batches
  const [perfBatches, setPerfBatches] = useState<PerformancePushBatch[]>([]);
  const [perfLoading, setPerfLoading] = useState(false);

  // HR Sync form
  const [hrDeliveryId, setHrDeliveryId] = useState("hr-sync-demo-001");
  const [hrEmpNo, setHrEmpNo] = useState("S38HR901");
  const [hrName, setHrName] = useState("合成同步护士");
  const [hrWardCode, setHrWardCode] = useState(defaultWardCode);
  const [hrLevel, setHrLevel] = useState("N2");
  const [hrTitle, setHrTitle] = useState("护师");
  const [hrSubmitting, setHrSubmitting] = useState(false);
  const [hrResult, setHrResult] = useState<IntegrationDeliveryBatch | null>(null);

  // Gate attendance punch form
  const [attDeliveryId, setAttDeliveryId] = useState("att-sync-demo-001");
  const [attPunchId, setAttPunchId] = useState("PUNCH-S38-001");
  const [attEmpNo, setAttEmpNo] = useState("S38001");
  const [attWardCode, setAttWardCode] = useState(defaultWardCode);
  const [attShiftCode, setAttShiftCode] = useState("N");
  const [attClockIn, setAttClockIn] = useState(`${month}-15T22:00:00+08:00`);
  const [attClockOut, setAttClockOut] = useState(`${month}-16T08:00:00+08:00`);
  const [attSubmitting, setAttSubmitting] = useState(false);
  const [attResult, setAttResult] = useState<IntegrationDeliveryBatch | null>(null);

  // Performance push form
  const [perfBatchKey, setPerfBatchKey] = useState(`perf-${month}-001`);
  const [perfMonth, setPerfMonth] = useState(month);
  const [perfCaliber, setPerfCaliber] = useState<OrgReportCaliber>("actual_attendance");
  const [perfMode, setPerfMode] = useState<PerformancePushMode>("incremental_delta");
  const [perfSubmitting, setPerfSubmitting] = useState(false);
  const [perfResult, setPerfResult] = useState<PerformancePushBatch | null>(null);

  useEffect(() => {
    setHrWardCode(defaultWardCode);
    setAttWardCode(defaultWardCode);
  }, [defaultWardCode]);

  useEffect(() => {
    setPerfMonth(month);
    setPerfBatchKey(`perf-${month}-001`);
  }, [month]);

  const loadBatches = useCallback(async () => {
    if (!canViewBatches) return;
    setBatchesLoading(true);
    try {
      const qs = kindFilter ? `?interface_kind=${encodeURIComponent(kindFilter)}` : "";
      const res = await api.get<{ items: IntegrationDeliveryBatch[] }>(`/integrations/batches${qs}`);
      setBatches(res.items ?? []);
    } catch (err) {
      message.error(errorText(err));
      setBatches([]);
    } finally {
      setBatchesLoading(false);
    }
  }, [canViewBatches, kindFilter, message]);

  const loadPerfBatches = useCallback(async () => {
    if (!isNursingDept) return;
    setPerfLoading(true);
    try {
      const res = await api.get<{ items: PerformancePushBatch[] }>(
        "/integrations/performance/batches?limit=50",
      );
      setPerfBatches(res.items ?? []);
    } catch (err) {
      message.error(errorText(err));
      setPerfBatches([]);
    } finally {
      setPerfLoading(false);
    }
  }, [isNursingDept, message]);

  useEffect(() => {
    void loadBatches();
    void loadPerfBatches();
  }, [loadBatches, loadPerfBatches]);

  const submitHrSync = async () => {
    setHrSubmitting(true);
    try {
      const res = await api.post<IntegrationDeliveryBatch>("/integrations/hr/sync", {
        delivery_id: hrDeliveryId.trim(),
        contract_mode: "synthetic_contract",
        dry_run: false,
        atomic: true,
        allow_cross_ward_transfer: false,
        records: [
          {
            external_emp_no: hrEmpNo.trim(),
            name: hrName.trim(),
            ward_code: hrWardCode.trim(),
            staff_level: hrLevel || null,
            job_title: hrTitle.trim() || null,
          },
        ],
      });
      setHrResult(res);
      message.success(
        res.deduplicated
          ? `HR 同步命中幂等防重（${res.delivery_id}），未重复写入`
          : `HR 主数据同步完成：入账 ${res.accepted_records} 条`,
      );
      await loadBatches();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setHrSubmitting(false);
    }
  };

  const submitAttendance = async () => {
    setAttSubmitting(true);
    try {
      const res = await api.post<IntegrationDeliveryBatch>("/integrations/attendance/punches", {
        delivery_id: attDeliveryId.trim(),
        contract_mode: "synthetic_contract",
        dry_run: false,
        atomic: true,
        punches: [
          {
            external_punch_id: attPunchId.trim(),
            external_emp_no: attEmpNo.trim() || null,
            ward_code: attWardCode.trim() || null,
            gate_device_id: "GATE-SYNTH-01",
            punch_type: "work",
            shift_code: attShiftCode.trim() || null,
            clock_in_at: attClockIn.trim(),
            clock_out_at: attClockOut.trim(),
          },
        ],
      });
      setAttResult(res);
      if (res.delta_routed_records > 0) {
        message.warning(
          `门禁考勤命中已冻结月：${res.delta_routed_records} 条已安全顺延写入差额表，原月保持锁定`,
        );
      } else if (res.deduplicated || res.deduplicated_records > 0) {
        message.info(`门禁考勤命中幂等防重（${res.delivery_id}）`);
      } else {
        message.success(`门禁实际考勤接入完成：落账 ${res.accepted_records} 条`);
      }
      await loadBatches();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setAttSubmitting(false);
    }
  };

  const submitPerformancePush = async () => {
    setPerfSubmitting(true);
    try {
      const res = await api.post<PerformancePushBatch>("/integrations/performance/push", {
        batch_key: perfBatchKey.trim(),
        settlement_month: perfMonth.trim(),
        scope_level: "tenant",
        caliber: perfCaliber,
        push_mode: perfMode,
        contract_mode: "synthetic_contract",
      });
      setPerfResult(res);
      message.success(
        res.deduplicated
          ? `绩效批次 ${res.batch_key} 命中幂等防重`
          : `绩效推送完成：本次推送 ${res.item_count} 条，跳过已推 ${res.skipped_already_pushed_count} 条`,
      );
      await Promise.all([loadPerfBatches(), loadBatches()]);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setPerfSubmitting(false);
    }
  };

  const replayBatch = async (batch: PerformancePushBatch) => {
    try {
      const res = await api.post<PerformancePushBatch>(
        `/integrations/performance/batches/${batch.id}/replay`,
        {},
      );
      message.success(`批次 ${res.batch_key} 已显式重放（累计重放 ${res.replay_count} 次）`);
      await Promise.all([loadPerfBatches(), loadBatches()]);
    } catch (err) {
      message.error(errorText(err));
    }
  };

  return (
    <div data-testid="hospital-interfaces-tab">
      <Alert
        type="warning"
        showIcon
        className="mb"
        data-testid="hospital-interfaces-contract-alert"
        title={INTEGRATION_CONTRACT_MODE_TEXT.synthetic_contract}
        description="当前 HR 主数据同步、门禁实际考勤接入与绩效推送接口均在隔离合成契约测试环境运行，不连接任何真实医院生产或测试系统；PRD §17.9 院方真实环境联调待外部对接。"
      />

      {!isNursingDept ? (
        <Alert
          type="info"
          showIcon
          className="mb"
          title="只读提示"
          description="HR 主数据同步、门禁实际考勤接入与绩效推送/重放为护理部（nursing_dept）专属 PC 操作；当前角色仅可查看授权范围内的投递批次台账。"
        />
      ) : (
        <>
          <Row gutter={[12, 12]} className="mb">
            <Col xs={24} lg={12}>
              <Card size="small" title="1. HR 主数据同步契约" data-testid="hr-sync-card">
                <Space orientation="vertical" size={8} className="full">
                  <Space wrap size={8}>
                    <Input
                      size="small"
                      style={{ width: 170 }}
                      value={hrDeliveryId}
                      onChange={(e) => setHrDeliveryId(e.target.value)}
                      prefix="批次键:"
                      data-testid="hr-sync-delivery-id"
                    />
                    <Input
                      size="small"
                      style={{ width: 150 }}
                      value={hrEmpNo}
                      onChange={(e) => setHrEmpNo(e.target.value)}
                      prefix="工号:"
                      data-testid="hr-sync-emp-no"
                    />
                    <Input
                      size="small"
                      style={{ width: 150 }}
                      value={hrName}
                      onChange={(e) => setHrName(e.target.value)}
                      prefix="姓名:"
                      data-testid="hr-sync-name"
                    />
                  </Space>
                  <Space wrap size={8}>
                    <Input
                      size="small"
                      style={{ width: 150 }}
                      value={hrWardCode}
                      onChange={(e) => setHrWardCode(e.target.value)}
                      prefix="病区码:"
                      data-testid="hr-sync-ward-code"
                    />
                    <Select
                      size="small"
                      style={{ width: 100 }}
                      value={hrLevel}
                      onChange={setHrLevel}
                      data-testid="hr-sync-level"
                      options={["N0", "N1", "N2", "N3", "N4"].map((l) => ({ value: l, label: l }))}
                    />
                    <Input
                      size="small"
                      style={{ width: 140 }}
                      value={hrTitle}
                      onChange={(e) => setHrTitle(e.target.value)}
                      prefix="职称:"
                      data-testid="hr-sync-title"
                    />
                    <Button
                      size="small"
                      type="primary"
                      icon={<SendOutlined />}
                      loading={hrSubmitting}
                      onClick={() => void submitHrSync()}
                      data-testid="hr-sync-submit-btn"
                    >
                      执行 HR 同步
                    </Button>
                  </Space>
                  {hrResult && (
                    <Alert
                      type={hrResult.deduplicated ? "info" : "success"}
                      showIcon
                      data-testid="hr-sync-result"
                      title={
                        hrResult.deduplicated
                          ? `命中幂等防重（${hrResult.delivery_id}）`
                          : `同步完成（${hrResult.delivery_id}）`
                      }
                      description={`总计 ${hrResult.total_records} 条 · 接收 ${hrResult.accepted_records} · 拒绝 ${hrResult.rejected_records}`}
                    />
                  )}
                </Space>
              </Card>
            </Col>

            <Col xs={24} lg={12}>
              <Card size="small" title="2. 门禁实际考勤接入契约（含冻结月差额护栏）" data-testid="attendance-sync-card">
                <Space orientation="vertical" size={8} className="full">
                  <Space wrap size={8}>
                    <Input
                      size="small"
                      style={{ width: 165 }}
                      value={attDeliveryId}
                      onChange={(e) => setAttDeliveryId(e.target.value)}
                      prefix="批次键:"
                      data-testid="att-delivery-id"
                    />
                    <Input
                      size="small"
                      style={{ width: 165 }}
                      value={attPunchId}
                      onChange={(e) => setAttPunchId(e.target.value)}
                      prefix="打卡号:"
                      data-testid="att-punch-id"
                    />
                    <Input
                      size="small"
                      style={{ width: 140 }}
                      value={attEmpNo}
                      onChange={(e) => setAttEmpNo(e.target.value)}
                      prefix="工号:"
                      data-testid="att-emp-no"
                    />
                  </Space>
                  <Space wrap size={8}>
                    <Input
                      size="small"
                      style={{ width: 135 }}
                      value={attWardCode}
                      onChange={(e) => setAttWardCode(e.target.value)}
                      prefix="病区码:"
                      data-testid="att-ward-code"
                    />
                    <Input
                      size="small"
                      style={{ width: 100 }}
                      value={attShiftCode}
                      onChange={(e) => setAttShiftCode(e.target.value)}
                      prefix="班次:"
                      data-testid="att-shift-code"
                    />
                  </Space>
                  <Space wrap size={8}>
                    <Input
                      size="small"
                      style={{ width: 230 }}
                      value={attClockIn}
                      onChange={(e) => setAttClockIn(e.target.value)}
                      prefix="上班:"
                      data-testid="att-clock-in"
                    />
                    <Input
                      size="small"
                      style={{ width: 230 }}
                      value={attClockOut}
                      onChange={(e) => setAttClockOut(e.target.value)}
                      prefix="下班:"
                      data-testid="att-clock-out"
                    />
                    <Button
                      size="small"
                      type="primary"
                      icon={<SendOutlined />}
                      loading={attSubmitting}
                      onClick={() => void submitAttendance()}
                      data-testid="att-submit-btn"
                    >
                      接入打卡
                    </Button>
                  </Space>
                  {attResult && (
                    <Alert
                      type={attResult.delta_routed_records > 0 ? "warning" : "success"}
                      showIcon
                      data-testid="att-result"
                      title={
                        attResult.delta_routed_records > 0
                          ? `命中已冻结月：已顺延写入差额表（${attResult.delta_routed_records} 条）`
                          : attResult.deduplicated
                            ? `命中幂等防重（${attResult.delivery_id}）`
                            : `门禁考勤落账完成（${attResult.delivery_id}）`
                      }
                      description={`直接落账 ${attResult.accepted_records} · 顺延差额 ${attResult.delta_routed_records} · 防重跳过 ${attResult.deduplicated_records} · 拒绝 ${attResult.rejected_records}`}
                    />
                  )}
                </Space>
              </Card>
            </Col>
          </Row>

          <Card size="small" title="3. 绩效系统增量推送、显式重放与 .xlsx 拉取导出" className="mb" data-testid="perf-push-card">
            <Space wrap size={8} className="mb">
              <Input
                size="small"
                style={{ width: 190 }}
                value={perfBatchKey}
                onChange={(e) => setPerfBatchKey(e.target.value)}
                prefix="批次键:"
                data-testid="perf-batch-key"
              />
              <Input
                size="small"
                style={{ width: 130 }}
                value={perfMonth}
                onChange={(e) => setPerfMonth(e.target.value)}
                prefix="月份:"
                data-testid="perf-month"
              />
              <Select<OrgReportCaliber>
                size="small"
                style={{ width: 160 }}
                value={perfCaliber}
                onChange={setPerfCaliber}
                data-testid="perf-caliber"
                options={[
                  { value: "actual_attendance", label: ORG_REPORT_CALIBER_TEXT.actual_attendance },
                  { value: "approved_adjusted", label: ORG_REPORT_CALIBER_TEXT.approved_adjusted },
                  { value: "published_plan", label: ORG_REPORT_CALIBER_TEXT.published_plan },
                ]}
              />
              <Select<PerformancePushMode>
                size="small"
                style={{ width: 145 }}
                value={perfMode}
                onChange={setPerfMode}
                data-testid="perf-push-mode"
                options={[
                  { value: "incremental_delta", label: PERFORMANCE_PUSH_MODE_TEXT.incremental_delta },
                  { value: "full_snapshot", label: PERFORMANCE_PUSH_MODE_TEXT.full_snapshot },
                ]}
              />
              <Button
                size="small"
                type="primary"
                icon={<SendOutlined />}
                loading={perfSubmitting}
                onClick={() => void submitPerformancePush()}
                data-testid="perf-push-btn"
              >
                执行绩效推送
              </Button>
            </Space>

            {perfResult && (
              <Alert
                type="info"
                showIcon
                className="mb"
                data-testid="perf-push-result"
                title={`批次 ${perfResult.batch_key}：${PERFORMANCE_BATCH_STATUS_TEXT[perfResult.status] ?? perfResult.status}`}
                description={`本次推送 ${perfResult.item_count} 条 · 已跳过旧记录 ${perfResult.skipped_already_pushed_count} 条 · 夜班费 ${formatYuan(perfResult.total_allowance_cents)} · 差额 ${formatYuan(perfResult.total_delta_cents)}`}
              />
            )}

            <Table<PerformancePushBatch>
              size="small"
              rowKey="id"
              loading={perfLoading}
              scroll={{ x: "max-content" }}
              pagination={{ pageSize: 10, hideOnSinglePage: true }}
              dataSource={perfBatches}
              locale={{ emptyText: <Empty description="暂无绩效推送批次" /> }}
              data-testid="perf-batches-table"
              columns={[
                { title: "批次键", dataIndex: "batch_key" },
                { title: "结算月", dataIndex: "settlement_month" },
                {
                  title: "推送模式",
                  dataIndex: "push_mode",
                  render: (v: PerformancePushMode) => PERFORMANCE_PUSH_MODE_TEXT[v] ?? v,
                },
                {
                  title: "状态",
                  dataIndex: "status",
                  render: (v: PerformanceBatchStatus) => (
                    <Tag color={v === "replayed" ? "purple" : v === "empty_no_delta" ? "default" : "green"}>
                      {PERFORMANCE_BATCH_STATUS_TEXT[v] ?? v}
                    </Tag>
                  ),
                },
                {
                  title: "本次/跳过",
                  render: (_, r) => `${r.item_count} / ${r.skipped_already_pushed_count}`,
                },
                {
                  title: "夜班费/差额",
                  render: (_, r) =>
                    `${formatYuan(r.total_allowance_cents)} / ${formatYuan(r.total_delta_cents)}`,
                },
                { title: "重放次数", dataIndex: "replay_count" },
                {
                  title: "操作",
                  render: (_, r) => (
                    <Space size={6}>
                      <Button
                        size="small"
                        icon={<RetweetOutlined />}
                        onClick={() => void replayBatch(r)}
                        data-testid={`perf-replay-btn-${r.batch_key}`}
                      >
                        显式重放
                      </Button>
                      <Button
                        size="small"
                        icon={<DownloadOutlined />}
                        onClick={() =>
                          void download(
                            `/integrations/performance/batches/${r.id}/export.xlsx`,
                            `performance-${r.settlement_month}-${r.batch_key}.xlsx`,
                          ).catch((err: unknown) => message.error(errorText(err)))
                        }
                        data-testid={`perf-export-btn-${r.batch_key}`}
                      >
                        下载 .xlsx
                      </Button>
                    </Space>
                  ),
                },
              ]}
            />
          </Card>
        </>
      )}

      <Card
        size="small"
        title="4. 统一院内接口投递批次台账"
        extra={
          <Space size={8}>
            <Select<string>
              size="small"
              style={{ width: 170 }}
              value={kindFilter}
              onChange={setKindFilter}
              options={[
                { value: "", label: "全部接口类型" },
                { value: "hr_master_sync", label: INTEGRATION_INTERFACE_KIND_TEXT.hr_master_sync },
                {
                  value: "attendance_punch_sync",
                  label: INTEGRATION_INTERFACE_KIND_TEXT.attendance_punch_sync,
                },
                { value: "performance_push", label: INTEGRATION_INTERFACE_KIND_TEXT.performance_push },
                {
                  value: "excel_temp_supplement",
                  label: INTEGRATION_INTERFACE_KIND_TEXT.excel_temp_supplement,
                },
              ]}
              aria-label="接口类型筛选"
            />
            <Button size="small" icon={<ReloadOutlined />} onClick={() => void loadBatches()}>
              刷新台账
            </Button>
          </Space>
        }
      >
        <Table<IntegrationDeliveryBatch>
          size="small"
          rowKey={(r) => r.batch_id ?? r.delivery_id}
          loading={batchesLoading}
          scroll={{ x: "max-content" }}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          dataSource={batches}
          locale={{ emptyText: <Empty description="暂无投递批次记录" /> }}
          data-testid="delivery-batches-table"
          columns={[
            {
              title: "接口类型",
              dataIndex: "interface_kind",
              render: (v: IntegrationInterfaceKind) => INTEGRATION_INTERFACE_KIND_TEXT[v] ?? v,
            },
            {
              title: "方向",
              dataIndex: "direction",
              render: (v: IntegrationDirection) => INTEGRATION_DIRECTION_TEXT[v] ?? v,
            },
            { title: "批次键", dataIndex: "delivery_id" },
            {
              title: "状态",
              dataIndex: "status",
              render: (v: IntegrationBatchStatus) => (
                <Tag
                  color={
                    v === "completed"
                      ? "green"
                      : v === "replayed"
                        ? "purple"
                        : v === "rejected"
                          ? "red"
                          : "orange"
                  }
                >
                  {INTEGRATION_BATCH_STATUS_TEXT[v] ?? v}
                </Tag>
              ),
            },
            {
              title: "合约模式",
              dataIndex: "contract_mode",
              render: (v: IntegrationContractMode) => (
                <Tag color={v === "synthetic_contract" ? "gold" : "blue"}>
                  {v === "synthetic_contract" ? "合成契约" : "院方联调"}
                </Tag>
              ),
            },
            {
              title: "记录统计（总/入账/防重/差额/拒）",
              render: (_, r) =>
                `${r.total_records} / ${r.accepted_records} / ${r.deduplicated_records} / ${r.delta_routed_records} / ${r.rejected_records}`,
            },
            {
              title: "时间",
              dataIndex: "created_at",
              render: (v?: string) => (v ? v.slice(0, 19).replace("T", " ") : "—"),
            },
          ]}
        />
      </Card>
    </div>
  );
}
