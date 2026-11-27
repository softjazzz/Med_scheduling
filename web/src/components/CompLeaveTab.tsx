// S37 T5 (AC-03, AC-08): Work-hours/comp-leave rules config, 3 comp-leave modes preview/accrual & balance ledger tab.

import { CalculatorOutlined, MinusCircleOutlined, PlusOutlined, SaveOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Drawer,
  Empty,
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
import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type {
  CompAccrueResponse,
  CompLeaveBalancesResponse,
  CompLeaveEntryType,
  CompLeaveLedgerEntry,
  CompLeaveMode,
  CompLeaveStaffBalance,
  CompPreviewResponse,
  CompRedeemResponse,
  CompRoundingMode,
  CompTierItem,
  CrossMidnightAttribution,
  HoursRulesWardResponse,
  NightClaimWorkflowMode,
  Staff,
} from "../api/types";
import {
  COMP_LEAVE_ENTRY_TYPE_TEXT,
  COMP_LEAVE_MODE_TEXT,
  COMP_ROUNDING_MODE_TEXT,
  CROSS_MIDNIGHT_ATTR_TEXT,
  NIGHT_CLAIM_WORKFLOW_MODE_TEXT,
} from "../labels";
import { errorText } from "../useLoad";

interface Props {
  wardId: string;
  month: string;
  canWrite: boolean;
  canEditRules: boolean;
  staffList: Staff[];
}

const DEFAULT_TIERS: CompTierItem[] = [
  { min_minutes: 60, max_minutes: 239, grant_minutes: 120 },
  { min_minutes: 240, max_minutes: 479, grant_minutes: 240 },
  { min_minutes: 480, max_minutes: null, grant_minutes: 480 },
];

interface AccrueFormValues {
  staff_id: string;
  excess_minutes: number;
  note?: string;
}

interface RedeemFormValues {
  staff_id: string;
  redeem_minutes: number;
  note?: string;
}

export function CompLeaveTab({ wardId, month, canWrite, canEditRules, staffList }: Props) {
  const { message } = App.useApp();
  const [rulesResp, setRulesResp] = useState<HoursRulesWardResponse | null>(null);
  const [balancesResp, setBalancesResp] = useState<CompLeaveBalancesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);

  // Rule form state
  const [autoGen, setAutoGen] = useState(true);
  const [winterSummer, setWinterSummer] = useState(true);
  const [overtimeToComp, setOvertimeToComp] = useState(true);
  const [lockAfterPublish, setLockAfterPublish] = useState(true);
  const [modifyRequiresApproval, setModifyRequiresApproval] = useState(true);
  const [workflowMode, setWorkflowMode] = useState<NightClaimWorkflowMode>("ward_submit_nursing_approve");
  const [standardDayMinutes, setStandardDayMinutes] = useState(480);
  const [compMode, setCompMode] = useState<CompLeaveMode>("standard_hours");
  const [roundingUnit, setRoundingUnit] = useState(240);
  const [roundingMode, setRoundingMode] = useState<CompRoundingMode>("floor");
  const [expiryDays, setExpiryDays] = useState<number | null>(null);
  const [crossMidnightAttr, setCrossMidnightAttr] = useState<CrossMidnightAttribution>("shift_start_date");
  const [tiers, setTiers] = useState<CompTierItem[]>(DEFAULT_TIERS);
  const [fixedDays, setFixedDays] = useState(2);
  const [includeOvertime, setIncludeOvertime] = useState(true);

  // Preview state
  const [previewExcess, setPreviewExcess] = useState(300);
  const [previewResult, setPreviewResult] = useState<CompPreviewResponse | null>(null);

  // Modals & Drawer
  const [accrueOpen, setAccrueOpen] = useState(false);
  const [redeemOpen, setRedeemOpen] = useState(false);
  const [drawerStaff, setDrawerStaff] = useState<CompLeaveStaffBalance | null>(null);
  const [accrueForm] = Form.useForm<AccrueFormValues>();
  const [redeemForm] = Form.useForm<RedeemFormValues>();

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [rRes, bRes] = await Promise.all([
        api.get<HoursRulesWardResponse>(`/hours-payroll/rules?ward_id=${encodeURIComponent(wardId)}`),
        api.get<CompLeaveBalancesResponse>(
          `/hours-payroll/comp-leave/balances?ward_id=${encodeURIComponent(wardId)}`,
        ),
      ]);
      setRulesResp(rRes);
      setBalancesResp(bRes);
      const eff = rRes.effective;
      setAutoGen(eff.auto_generate_shift_hours);
      setWinterSummer(eff.winter_summer_enabled);
      setOvertimeToComp(eff.overtime_to_comp_enabled);
      setLockAfterPublish(eff.roster_modify_lock_after_publish);
      setModifyRequiresApproval(eff.roster_modify_requires_approval);
      setWorkflowMode(eff.night_claim_workflow_mode);
      setStandardDayMinutes(eff.standard_day_minutes);
      setCompMode(eff.comp_mode);
      setRoundingUnit(eff.comp_rounding_unit_minutes);
      setRoundingMode(eff.comp_rounding_mode);
      setExpiryDays(eff.comp_expiry_days);
      setCrossMidnightAttr(eff.cross_midnight_attribution);
      const params = eff.comp_mode_params ?? {};
      if (Array.isArray(params.tiers) && params.tiers.length > 0) {
        setTiers(params.tiers as CompTierItem[]);
      }
      if (typeof params.fixed_days_per_month === "number") {
        setFixedDays(params.fixed_days_per_month);
      }
      if (typeof params.include_approved_overtime === "boolean") {
        setIncludeOvertime(params.include_approved_overtime);
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [wardId, message]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const buildModeParams = (): Record<string, unknown> => {
    if (compMode === "tiered_custom") {
      return { tiers };
    }
    if (compMode === "monthly_fixed") {
      return {
        fixed_days_per_month: fixedDays,
        include_approved_overtime: includeOvertime,
      };
    }
    return {};
  };

  const handleSaveRules = async () => {
    setBusy(true);
    try {
      await api.put("/hours-payroll/rules", {
        scope_level: "ward",
        scope_id: wardId,
        expected_version: rulesResp?.ward_config?.version ?? 0,
        auto_generate_shift_hours: autoGen,
        winter_summer_enabled: winterSummer,
        overtime_to_comp_enabled: overtimeToComp,
        roster_modify_lock_after_publish: lockAfterPublish,
        roster_modify_requires_approval: modifyRequiresApproval,
        night_claim_workflow_mode: workflowMode,
        standard_day_minutes: standardDayMinutes,
        comp_mode: compMode,
        comp_mode_params: buildModeParams(),
        comp_rounding_unit_minutes: roundingUnit,
        comp_rounding_mode: roundingMode,
        comp_expiry_days: expiryDays,
        cross_midnight_attribution: crossMidnightAttr,
      });
      message.success(`工时与调休规则已保存（${COMP_LEAVE_MODE_TEXT[compMode]}）`);
      await loadData();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handlePreview = async () => {
    setBusy(true);
    try {
      const res = await api.query<CompPreviewResponse>("/hours-payroll/comp-leave/preview", {
        comp_mode: compMode,
        comp_mode_params: buildModeParams(),
        excess_minutes: previewExcess,
        standard_day_minutes: standardDayMinutes,
        comp_rounding_unit_minutes: roundingUnit,
        comp_rounding_mode: roundingMode,
      });
      setPreviewResult(res);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleAccrue = async (values: AccrueFormValues) => {
    setBusy(true);
    try {
      const res = await api.post<CompAccrueResponse>("/hours-payroll/comp-leave/accrue", {
        ward_id: wardId,
        staff_id: values.staff_id,
        settlement_month: month,
        excess_minutes: values.excess_minutes,
        note: values.note?.trim() ?? "",
      });
      if (!res.accrued) {
        message.info("按当前调休模式折算为 0 分钟，未产生计提流水");
      } else {
        message.success(`调休计提成功：+${res.granted_minutes} 分钟（${res.granted_days} 天）`);
      }
      setAccrueOpen(false);
      accrueForm.resetFields();
      await loadData();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleRedeem = async (values: RedeemFormValues) => {
    setBusy(true);
    try {
      const res = await api.post<CompRedeemResponse>("/hours-payroll/comp-leave/redeem", {
        ward_id: wardId,
        staff_id: values.staff_id,
        settlement_month: month,
        redeem_minutes: values.redeem_minutes,
        note: values.note?.trim() ?? "",
      });
      message.success(`调休核销成功，当前剩余 ${res.balance_minutes} 分钟（${res.balance_days} 天）`);
      setRedeemOpen(false);
      redeemForm.resetFields();
      await loadData();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleExpire = async () => {
    setBusy(true);
    try {
      const res = await api.post<{ expired_count: number; total_expired_minutes: number }>(
        "/hours-payroll/comp-leave/expire",
        {
          ward_id: wardId,
          as_of_date: `${month}-28`,
        },
      );
      message.success(`超期批处理完成：扣减 ${res.expired_count} 笔，共 ${res.total_expired_minutes} 分钟`);
      await loadData();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div data-testid="comp-leave-tab">
      <Card
        size="small"
        title="工时与调休规则配置（支持三种调休模式）"
        className="mb"
        data-testid="comp-rules-card"
        extra={
          canEditRules && (
            <Button
              type="primary"
              size="small"
              icon={<SaveOutlined />}
              loading={busy}
              onClick={() => void handleSaveRules()}
              data-testid="comp-rules-save-btn"
            >
              保存规则配置
            </Button>
          )
        }
      >
        <Space wrap size={16} className="mb">
          <Space size={6}>
            <span>调休模式：</span>
            <Select<CompLeaveMode>
              style={{ width: 170 }}
              disabled={!canEditRules}
              value={compMode}
              onChange={setCompMode}
              data-testid="comp-mode-select"
              aria-label="调休模式"
              options={(Object.keys(COMP_LEAVE_MODE_TEXT) as CompLeaveMode[]).map((k) => ({
                value: k,
                label: COMP_LEAVE_MODE_TEXT[k],
              }))}
            />
          </Space>
          <Space size={6}>
            <span>标准日工时(分)：</span>
            <InputNumber
              min={240}
              max={720}
              step={30}
              disabled={!canEditRules}
              value={standardDayMinutes}
              onChange={(v) => setStandardDayMinutes(v ?? 480)}
              data-testid="comp-std-day-input"
            />
          </Space>
          <Space size={6}>
            <span>舍入粒度(分)：</span>
            <Select<number>
              style={{ width: 110 }}
              disabled={!canEditRules}
              value={roundingUnit}
              onChange={setRoundingUnit}
              options={[
                { value: 30, label: "30 分钟" },
                { value: 60, label: "60 分钟" },
                { value: 240, label: "240 分钟(0.5天)" },
                { value: 480, label: "480 分钟(1天)" },
              ]}
            />
          </Space>
          <Space size={6}>
            <span>舍入方向：</span>
            <Select<CompRoundingMode>
              style={{ width: 120 }}
              disabled={!canEditRules}
              value={roundingMode}
              onChange={setRoundingMode}
              options={(Object.keys(COMP_ROUNDING_MODE_TEXT) as CompRoundingMode[]).map((k) => ({
                value: k,
                label: COMP_ROUNDING_MODE_TEXT[k],
              }))}
            />
          </Space>
          <Space size={6}>
            <span>调休有效期(天)：</span>
            <InputNumber
              min={1}
              placeholder="不限"
              disabled={!canEditRules}
              value={expiryDays}
              onChange={(v) => setExpiryDays(v ?? null)}
            />
          </Space>
        </Space>

        <Space wrap size={16} className="mb">
          <Space size={6}>
            <span>自动生成班次工时：</span>
            <Switch size="small" disabled={!canEditRules} checked={autoGen} onChange={setAutoGen} />
          </Space>
          <Space size={6}>
            <span>冬夏时段：</span>
            <Switch size="small" disabled={!canEditRules} checked={winterSummer} onChange={setWinterSummer} />
          </Space>
          <Space size={6}>
            <span>加班进调休：</span>
            <Switch size="small" disabled={!canEditRules} checked={overtimeToComp} onChange={setOvertimeToComp} />
          </Space>
          <Space size={6}>
            <span>发布后锁定班表：</span>
            <Switch size="small" disabled={!canEditRules} checked={lockAfterPublish} onChange={setLockAfterPublish} />
          </Space>
          <Space size={6}>
            <span>改班需审批：</span>
            <Switch
              size="small"
              disabled={!canEditRules}
              checked={modifyRequiresApproval}
              onChange={setModifyRequiresApproval}
            />
          </Space>
          <Space size={6}>
            <span>跨午夜归属：</span>
            <Select<CrossMidnightAttribution>
              size="small"
              style={{ width: 150 }}
              disabled={!canEditRules}
              value={crossMidnightAttr}
              onChange={setCrossMidnightAttr}
              options={(Object.keys(CROSS_MIDNIGHT_ATTR_TEXT) as CrossMidnightAttribution[]).map((k) => ({
                value: k,
                label: CROSS_MIDNIGHT_ATTR_TEXT[k],
              }))}
            />
          </Space>
          <Space size={6}>
            <span>夜班费流程：</span>
            <Select<NightClaimWorkflowMode>
              size="small"
              style={{ width: 220 }}
              disabled={!canEditRules}
              value={workflowMode}
              onChange={setWorkflowMode}
              options={(Object.keys(NIGHT_CLAIM_WORKFLOW_MODE_TEXT) as NightClaimWorkflowMode[]).map((k) => ({
                value: k,
                label: NIGHT_CLAIM_WORKFLOW_MODE_TEXT[k],
              }))}
            />
          </Space>
        </Space>

        {compMode === "tiered_custom" && (
          <div className="mb" data-testid="comp-tiers-editor">
            <Typography.Text strong style={{ display: "block", marginBottom: 6 }}>
              阶梯档位配置（min_minutes ~ max_minutes → grant_minutes）
            </Typography.Text>
            <Space direction="vertical" size={6} style={{ width: "100%" }}>
              {tiers.map((tier, idx) => (
                <Space key={idx} wrap size={8}>
                  <span>第 {idx + 1} 档：</span>
                  <InputNumber
                    size="small"
                    min={0}
                    disabled={!canEditRules}
                    value={tier.min_minutes}
                    onChange={(v) =>
                      setTiers((prev) =>
                        prev.map((item, i) => (i === idx ? { ...item, min_minutes: v ?? 0 } : item)),
                      )
                    }
                    addonBefore="下限"
                  />
                  <InputNumber
                    size="small"
                    min={0}
                    placeholder="无上限"
                    disabled={!canEditRules}
                    value={tier.max_minutes}
                    onChange={(v) =>
                      setTiers((prev) =>
                        prev.map((item, i) => (i === idx ? { ...item, max_minutes: v ?? null } : item)),
                      )
                    }
                    addonBefore="上限"
                  />
                  <InputNumber
                    size="small"
                    min={0}
                    disabled={!canEditRules}
                    value={tier.grant_minutes}
                    onChange={(v) =>
                      setTiers((prev) =>
                        prev.map((item, i) => (i === idx ? { ...item, grant_minutes: v ?? 0 } : item)),
                      )
                    }
                    addonBefore="授予(分)"
                  />
                </Space>
              ))}
            </Space>
          </div>
        )}

        {compMode === "monthly_fixed" && (
          <Space wrap size={16} className="mb" data-testid="comp-monthly-fixed-editor">
            <Space size={6}>
              <span>每月固定调休天数：</span>
              <InputNumber
                min={0}
                max={31}
                step={0.5}
                disabled={!canEditRules}
                value={fixedDays}
                onChange={(v) => setFixedDays(v ?? 2)}
                data-testid="comp-fixed-days-input"
              />
            </Space>
            <Space size={6}>
              <span>叠加当月核定加班：</span>
              <Switch
                size="small"
                disabled={!canEditRules}
                checked={includeOvertime}
                onChange={setIncludeOvertime}
                data-testid="comp-include-ot-switch"
              />
            </Space>
          </Space>
        )}

        <div
          style={{ padding: "8px 12px", background: "#f8fafc", borderRadius: 6, border: "1px solid #e2e8f0" }}
          data-testid="comp-preview-box"
        >
          <Space wrap size={10} align="center">
            <Typography.Text strong>实时公式试算：</Typography.Text>
            <span>超额/加班分钟</span>
            <InputNumber
              size="small"
              min={0}
              step={30}
              value={previewExcess}
              onChange={(v) => setPreviewExcess(v ?? 0)}
              data-testid="comp-preview-excess-input"
            />
            <Button
              size="small"
              icon={<CalculatorOutlined />}
              loading={busy}
              onClick={() => void handlePreview()}
              data-testid="comp-preview-btn"
            >
              试算预览
            </Button>
            {previewResult && (
              <Tag color="blue" data-testid="comp-preview-result">
                折算结果：{previewResult.granted_minutes} 分钟（{previewResult.granted_days.toFixed(2)} 天）
              </Tag>
            )}
          </Space>
        </div>
      </Card>

      <Card
        size="small"
        title={
          <Space>
            <span>调休余额与流水台账</span>
            {balancesResp && (
              <Tag color="geekblue">
                当前生效模式：{COMP_LEAVE_MODE_TEXT[balancesResp.comp_mode] ?? balancesResp.comp_mode}
              </Tag>
            )}
          </Space>
        }
        data-testid="comp-balances-card"
        extra={
          canWrite && (
            <Space wrap size={8}>
              <Button
                size="small"
                type="primary"
                icon={<PlusOutlined />}
                onClick={() => {
                  accrueForm.setFieldsValue({
                    staff_id: staffList[0]?.id,
                    excess_minutes: 300,
                    note: "月度调休计提",
                  });
                  setAccrueOpen(true);
                }}
                data-testid="comp-accrue-btn"
              >
                执行调休计提
              </Button>
              <Button
                size="small"
                icon={<MinusCircleOutlined />}
                onClick={() => {
                  redeemForm.setFieldsValue({
                    staff_id: balancesResp?.balances[0]?.staff_id ?? staffList[0]?.id,
                    redeem_minutes: 120,
                    note: "调休核销",
                  });
                  setRedeemOpen(true);
                }}
                data-testid="comp-redeem-btn"
              >
                调休核销
              </Button>
              <Button size="small" loading={busy} onClick={() => void handleExpire()} data-testid="comp-expire-btn">
                超期扣减批处理
              </Button>
            </Space>
          )
        }
      >
        <Table<CompLeaveStaffBalance>
          size="small"
          rowKey="staff_id"
          loading={loading}
          scroll={{ x: true }}
          pagination={{ pageSize: 20, hideOnSinglePage: true }}
          dataSource={balancesResp?.balances ?? []}
          locale={{ emptyText: <Empty description="暂无调休余额记录" /> }}
          data-testid="comp-balances-table"
          columns={[
            {
              title: "姓名",
              render: (_, r) => `${r.staff_name}（${r.staff_code}）`,
            },
            {
              title: "当前余额",
              render: (_, r) => (
                <strong>
                  {r.balance_minutes} 分钟（{r.balance_days.toFixed(2)} 天）
                </strong>
              ),
            },
            { title: "累计计提(分)", dataIndex: "accrued_minutes" },
            { title: "累计核销(分)", dataIndex: "redeemed_minutes" },
            { title: "累计超期(分)", dataIndex: "expired_minutes" },
            {
              title: "操作",
              render: (_, r) => (
                <Button size="small" onClick={() => setDrawerStaff(r)} data-testid={`comp-ledger-btn-${r.staff_code}`}>
                  查看流水（{r.entries.length}）
                </Button>
              ),
            },
          ]}
        />
      </Card>

      <Modal
        open={accrueOpen}
        title="执行调休计提"
        okText="确认计提"
        cancelText="取消"
        confirmLoading={busy}
        onOk={() => void accrueForm.submit()}
        onCancel={() => setAccrueOpen(false)}
        destroyOnHidden
      >
        <div data-testid="comp-accrue-modal">
          <Alert
            type="info"
            showIcon
            className="mb"
            title={`当前生效模式：${COMP_LEAVE_MODE_TEXT[balancesResp?.comp_mode ?? compMode]}`}
            description="系统将严格按当前已保存的病区生效调休模式计算并写入 append-only 调休余额台账。"
          />
          <Form form={accrueForm} layout="vertical" onFinish={(v) => void handleAccrue(v)}>
            <Form.Item name="staff_id" label="人员" rules={[{ required: true }]}>
              <Select
                showSearch
                optionFilterProp="label"
                data-testid="accrue-staff-select"
                options={staffList.map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))}
              />
            </Form.Item>
            <Form.Item name="excess_minutes" label="超额/加班分钟" rules={[{ required: true }]}>
              <InputNumber min={0} style={{ width: "100%" }} data-testid="accrue-excess-input" />
            </Form.Item>
            <Form.Item name="note" label="备注">
              <Input data-testid="accrue-note-input" />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Modal
        open={redeemOpen}
        title="调休余额核销"
        okText="确认核销"
        cancelText="取消"
        confirmLoading={busy}
        onOk={() => void redeemForm.submit()}
        onCancel={() => setRedeemOpen(false)}
        destroyOnHidden
      >
        <div data-testid="comp-redeem-modal">
          <Form form={redeemForm} layout="vertical" onFinish={(v) => void handleRedeem(v)}>
            <Form.Item name="staff_id" label="人员" rules={[{ required: true }]}>
              <Select
                showSearch
                optionFilterProp="label"
                data-testid="redeem-staff-select"
                options={staffList.map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))}
              />
            </Form.Item>
            <Form.Item name="redeem_minutes" label="核销分钟数" rules={[{ required: true }]}>
              <InputNumber min={1} style={{ width: "100%" }} data-testid="redeem-minutes-input" />
            </Form.Item>
            <Form.Item name="note" label="核销说明">
              <Input data-testid="redeem-note-input" />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Drawer
        open={Boolean(drawerStaff)}
        onClose={() => setDrawerStaff(null)}
        title={drawerStaff ? `${drawerStaff.staff_name}（${drawerStaff.staff_code}）调休流水` : "调休流水"}
        size={640}
      >
        <Table<CompLeaveLedgerEntry>
          size="small"
          rowKey="id"
          pagination={false}
          dataSource={drawerStaff?.entries ?? []}
          columns={[
            { title: "结算月", dataIndex: "settlement_month", width: 90 },
            {
              title: "类型",
              dataIndex: "entry_type",
              render: (v: CompLeaveEntryType) => (
                <Tag color={v === "accrual" ? "green" : v === "redeem" ? "orange" : "default"}>
                  {COMP_LEAVE_ENTRY_TYPE_TEXT[v] ?? v}
                </Tag>
              ),
            },
            {
              title: "模式",
              dataIndex: "comp_mode",
              render: (v: CompLeaveMode) => COMP_LEAVE_MODE_TEXT[v] ?? v,
            },
            {
              title: "变动(分/天)",
              render: (_, r) => `${r.delta_minutes > 0 ? "+" : ""}${r.delta_minutes} 分 (${r.delta_days} 天)`,
            },
            {
              title: "到期日",
              dataIndex: "expires_at",
              render: (v: string | null) => v ?? "不限",
            },
            { title: "备注", dataIndex: "note" },
          ]}
        />
      </Drawer>
    </div>
  );
}
