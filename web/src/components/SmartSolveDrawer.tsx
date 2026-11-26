// Three-step controllable smart solve drawer (S32 AC-07).
// Step 1: Mode & parameters (single auto / rotation matrix / department joint solve)
// Step 2: Pre-enqueue read-only supply-demand preflight (green / yellow / red)
// Step 3: Read-only fixed soft objective order + confirm launch & per-ward results

import {
  CheckCircleOutlined,
  ExclamationCircleOutlined,
  ReloadOutlined,
  RocketOutlined,
  SafetyCertificateOutlined,
  SwapRightOutlined,
  WarningOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Card, Checkbox, Drawer, Radio, Select, Space, Spin, Steps, Switch, Tag, Typography } from "antd";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type {
  Job,
  JointSolveJob,
  JointSolveWardResult,
  JointSplitMode,
  Period,
  PreflightRiskLevel,
  RotationGroupMode,
  ShiftType,
  SolvePreflightResponse,
} from "../api/types";
import { useSession, wardPath } from "../context";
import { JOB_TEXT, PREFLIGHT_RISK_TEXT, PRIORITY_TEXT, RESULT_TEXT, stageText, VERSION_SOURCE_TEXT } from "../labels";
import { errorText } from "../useLoad";
import {
  buildRotationMatrixPresets,
  canUseDeptJointMode,
  extractDeptBalanceScore,
  groupFortnightWardResults,
  matchFortnightWardPeriods,
  matchJointWardPeriods,
  sameDepartmentWards,
  type SmartSolveMode,
} from "./smartSolveHelpers";

const POLL_MS = 1000;

const RISK_TAG_COLOR: Record<PreflightRiskLevel, string> = {
  green: "success",
  yellow: "warning",
  red: "error",
};

const RISK_ALERT_TYPE: Record<PreflightRiskLevel, "success" | "warning" | "error"> = {
  green: "success",
  yellow: "warning",
  red: "error",
};

interface SmartSolveDrawerProps {
  open: boolean;
  onClose: () => void;
  period: Period | null;
  shifts: ShiftType[];
  draftDirty: boolean;
  onSingleCompleted: (job: Job) => Promise<void>;
  onJointCompleted: (job: JointSolveJob) => Promise<void>;
  onJumpToWard: (wardId: string, periodId: string) => void;
}

export function SmartSolveDrawer({
  open,
  onClose,
  period,
  shifts,
  draftDirty,
  onSingleCompleted,
  onJointCompleted,
  onJumpToWard,
}: SmartSolveDrawerProps) {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const pbase = period ? `${base}/periods/${period.id}` : null;

  const allowJoint = useMemo(
    () => canUseDeptJointMode(session.me, session.ward),
    [session.me, session.ward],
  );
  const deptId = session.ward.department_id ?? null;
  const deptWards = useMemo(
    () => sameDepartmentWards(session.me.wards, deptId),
    [session.me.wards, deptId],
  );
  const wardById = useMemo(
    () => new Map(session.me.wards.map((w) => [w.id, w])),
    [session.me.wards],
  );
  const rotationPresets = useMemo(() => buildRotationMatrixPresets(shifts), [shifts]);

  const [step, setStep] = useState(0);
  const [mode, setMode] = useState<SmartSolveMode>("single_auto");
  const [splitMode, setSplitMode] = useState<JointSplitMode>("single_period");
  const [presetId, setPresetId] = useState<string>("");
  const [groupMode, setGroupMode] = useState<RotationGroupMode>("none");
  const [deptBalanceEnabled, setDeptBalanceEnabled] = useState(true);

  const [periodsByWard, setPeriodsByWard] = useState<Record<string, Period[]>>({});
  const [loadingWardPeriods, setLoadingWardPeriods] = useState(false);
  const [selectedWardIds, setSelectedWardIds] = useState<string[]>([]);

  const [preflight, setPreflight] = useState<SolvePreflightResponse | null>(null);
  const [preflightLoading, setPreflightLoading] = useState(false);
  const [preflightError, setPreflightError] = useState<string | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [singleJob, setSingleJob] = useState<Job | null>(null);
  const [jointJob, setJointJob] = useState<JointSolveJob | null>(null);

  // Reset state cleanly whenever the drawer opens.
  useEffect(() => {
    if (!open) return;
    setStep(0);
    setMode("single_auto");
    setSplitMode("single_period");
    setPresetId(rotationPresets[0]?.id ?? "");
    setGroupMode("none");
    setDeptBalanceEnabled(true);
    setPreflight(null);
    setPreflightError(null);
    setSingleJob(null);
    setJointJob(null);
    setSelectedWardIds(deptWards.map((w) => w.id));
  }, [open, rotationPresets, deptWards]);

  // Load sibling wards' periods when department joint mode is active.
  useEffect(() => {
    if (!open || mode !== "dept_joint" || !allowJoint || deptWards.length < 2) return;
    let cancelled = false;
    setLoadingWardPeriods(true);
    Promise.all(
      deptWards.map(async (w) => {
        const list = await api.get<Period[]>(`/wards/${w.id}/periods`);
        return [w.id, list] as const;
      }),
    )
      .then((entries) => {
        if (cancelled) return;
        const map: Record<string, Period[]> = {};
        for (const [wid, list] of entries) map[wid] = list;
        setPeriodsByWard(map);
        if (period) {
          const validIds = deptWards
            .filter((w) =>
              (map[w.id] ?? []).some(
                (p) =>
                  p.start_date === period.start_date &&
                  p.end_date === period.end_date &&
                  p.published_version === null,
              ),
            )
            .map((w) => w.id);
          if (validIds.length >= 2) setSelectedWardIds(validIds);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) message.error(errorText(err));
      })
      .finally(() => {
        if (!cancelled) setLoadingWardPeriods(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, mode, allowJoint, deptWards, period, message]);

  const activePreset = useMemo(
    () => rotationPresets.find((p) => p.id === presetId) ?? rotationPresets[0] ?? null,
    [rotationPresets, presetId],
  );

  const jointMatch = useMemo(
    () => matchJointWardPeriods(selectedWardIds, periodsByWard, period),
    [selectedWardIds, periodsByWard, period],
  );

  const fortnightMatch = useMemo(
    () => matchFortnightWardPeriods(selectedWardIds, periodsByWard, period),
    [selectedWardIds, periodsByWard, period],
  );

  const canAdvanceFromStep1 = useMemo(() => {
    if (!period || period.published_version !== null) return false;
    if (mode === "rotation_matrix") return Boolean(activePreset && activePreset.pattern.length >= 2);
    if (mode === "dept_joint") {
      if (!allowJoint || !deptId || loadingWardPeriods) return false;
      if (splitMode === "fortnight_split") {
        return (
          fortnightMatch.entries.length >= 2 &&
          fortnightMatch.missingWeek1WardIds.length === 0 &&
          fortnightMatch.missingWeek2WardIds.length === 0 &&
          fortnightMatch.publishedWardIds.length === 0
        );
      }
      return (
        jointMatch.pairs.length >= 2 &&
        jointMatch.missingWardIds.length === 0 &&
        jointMatch.publishedWardIds.length === 0
      );
    }
    return true;
  }, [period, mode, splitMode, activePreset, allowJoint, deptId, loadingWardPeriods, jointMatch, fortnightMatch]);

  const runPreflight = useCallback(async () => {
    if (!pbase) return;
    setPreflightLoading(true);
    setPreflightError(null);
    try {
      const resp =
        mode === "dept_joint" && deptId
          ? await api.query<SolvePreflightResponse>(
              `/departments/${deptId}/joint-solve-preflight`,
              splitMode === "fortnight_split"
                ? {
                    split_mode: "fortnight_split",
                    fortnight_wards: fortnightMatch.entries,
                    department_load_balance_enabled: deptBalanceEnabled,
                  }
                : {
                    split_mode: "single_period",
                    ward_periods: jointMatch.pairs,
                    department_load_balance_enabled: deptBalanceEnabled,
                  },
            )
          : await api.query<SolvePreflightResponse>(`${pbase}/solve-preflight`, {});
      setPreflight(resp);
    } catch (err) {
      setPreflight(null);
      setPreflightError(errorText(err));
    } finally {
      setPreflightLoading(false);
    }
  }, [pbase, mode, splitMode, deptId, jointMatch.pairs, fortnightMatch.entries, deptBalanceEnabled]);

  const goToPreflight = () => {
    setStep(1);
    void runPreflight();
  };

  // Poll single-ward job while active
  const singleActive = Boolean(singleJob && (singleJob.status === "queued" || singleJob.status === "running"));
  useEffect(() => {
    if (!open || !singleActive || !singleJob) return;
    const timer = setInterval(() => {
      api
        .get<Job>(`${base}/solve-jobs/${singleJob.id}`)
        .then(async (fresh) => {
          setSingleJob(fresh);
          if (fresh.status !== "queued" && fresh.status !== "running") {
            await onSingleCompleted(fresh);
          }
        })
        .catch(() => undefined);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [open, singleActive, singleJob, base, onSingleCompleted]);

  // Poll joint job while active
  const jointActive = Boolean(jointJob && (jointJob.status === "queued" || jointJob.status === "running"));
  useEffect(() => {
    if (!open || !jointActive || !jointJob || !deptId) return;
    const timer = setInterval(() => {
      api
        .get<JointSolveJob>(`/departments/${deptId}/joint-solve-jobs/${jointJob.id}`)
        .then(async (fresh) => {
          setJointJob(fresh);
          if (fresh.status !== "queued" && fresh.status !== "running") {
            await onJointCompleted(fresh);
          }
        })
        .catch(() => undefined);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [open, jointActive, jointJob, deptId, onJointCompleted]);

  const launchSolve = async () => {
    if (!pbase || !period) return;
    if (draftDirty) {
      message.warning("有未保存的修改（包括锁定），请先保存或放弃后再发起");
      return;
    }
    setSubmitting(true);
    try {
      if (mode === "dept_joint" && deptId) {
        const body =
          splitMode === "fortnight_split"
            ? {
                split_mode: "fortnight_split",
                fortnight_wards: fortnightMatch.entries,
                department_load_balance_enabled: deptBalanceEnabled,
              }
            : {
                split_mode: "single_period",
                ward_periods: jointMatch.pairs,
                department_load_balance_enabled: deptBalanceEnabled,
              };
        const created = await api.post<JointSolveJob>(`/departments/${deptId}/joint-solve-jobs`, body);
        setJointJob(created);
      } else {
        const body =
          mode === "rotation_matrix" && activePreset
            ? {
                rotation_matrix: {
                  pattern: activePreset.pattern,
                  group_mode: groupMode,
                },
              }
            : {};
        const created = await api.post<Job>(`${pbase}/solve-jobs`, body);
        setSingleJob(created);
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setSubmitting(false);
    }
  };

  const cancelRunning = async () => {
    try {
      if (singleJob && singleActive) {
        const updated = await api.post<Job>(`${base}/solve-jobs/${singleJob.id}/cancel`, {});
        setSingleJob(updated);
      } else if (jointJob && jointActive && deptId) {
        const updated = await api.post<JointSolveJob>(
          `/departments/${deptId}/joint-solve-jobs/${jointJob.id}/cancel`,
          {},
        );
        setJointJob(updated);
      }
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const deptBalanceScore = jointJob ? extractDeptBalanceScore(jointJob) : null;
  const hasLaunched = Boolean(singleJob || jointJob);

  return (
    <Drawer
      title="智能排班"
      open={open}
      onClose={onClose}
      destroyOnHidden
      size={680}
      styles={{ wrapper: { maxWidth: "100vw" } }}
      className="smart-solve-drawer"
    >
      <div className="smart-solve-body" data-testid="smart-solve-drawer">
        <Steps
          size="small"
          current={step}
          className="smart-solve-steps"
          items={[
            { title: "模式与参数" },
            { title: "供需快检" },
            { title: "目标与发起" },
          ]}
        />

        {!period && (
          <Alert type="warning" showIcon title="请先在工作台选择或新建排班周期" />
        )}
        {period && period.published_version !== null && (
          <Alert
            type="warning"
            showIcon
            title="当前排班周期已发布，无法发起智能排班；请切换未发布周期或使用缺岗修复。"
          />
        )}

        {/* Step 1: Mode & Parameters */}
        {step === 0 && period && (
          <div className="smart-solve-section" data-testid="smart-solve-step-1">
            <Card size="small" title="选择底盘模式">
              <Radio.Group
                value={mode}
                onChange={(e) => setMode(e.target.value as SmartSolveMode)}
                className="smart-solve-mode-group"
                data-testid="smart-solve-mode"
              >
                <label className={`smart-mode-option${mode === "single_auto" ? " active" : ""}`}>
                  <Radio value="single_auto" data-testid="mode-single-auto">
                    <strong>单病区全自动</strong>
                  </Radio>
                  <span className="muted">按当前病区规则、请假与人员资质自动生成合规班表</span>
                </label>

                <label className={`smart-mode-option${mode === "rotation_matrix" ? " active" : ""}`}>
                  <Radio value="rotation_matrix" data-testid="mode-rotation-matrix">
                    <strong>单病区轮班矩阵铺底</strong>
                  </Radio>
                  <span className="muted">
                    先按护理轮班序列铺底再补齐硬约束（仅本次求解生效，不改动科室规则集）
                  </span>
                </label>

                {allowJoint && (
                  <label className={`smart-mode-option${mode === "dept_joint" ? " active" : ""}`}>
                    <Radio value="dept_joint" data-testid="mode-dept-joint">
                      <strong>大科跨病区联合求解</strong>
                    </Radio>
                    <span className="muted">
                      联合优化同大科多病区覆盖与跨区支援，优先保障大科负荷均衡
                    </span>
                  </label>
                )}
              </Radio.Group>
            </Card>

            {mode === "rotation_matrix" && (
              <Card size="small" title="轮班矩阵参数" data-testid="rotation-matrix-panel">
                {rotationPresets.length === 0 ? (
                  <Alert type="warning" showIcon title="当前病区可用班种不足，无法构建轮班序列" />
                ) : (
                  <div className="smart-solve-stack">
                    <div>
                      <div className="smart-field-label">轮班序列预设</div>
                      <Select
                        aria-label="轮班序列预设"
                        className="full"
                        value={activePreset?.id}
                        onChange={setPresetId}
                        options={rotationPresets.map((p) => ({ value: p.id, label: p.label }))}
                      />
                    </div>
                    {activePreset && (
                      <div className="smart-pattern-preview">
                        <span className="muted">序列预览：</span>
                        {activePreset.pattern.map((code, idx) => (
                          <span key={`${code}-${idx}`} className="smart-pattern-step">
                            <Tag color="blue">{code}</Tag>
                            {idx < activePreset.pattern.length - 1 && <SwapRightOutlined className="muted" />}
                          </span>
                        ))}
                      </div>
                    )}
                    <div>
                      <div className="smart-field-label">同组排班倾向</div>
                      <Radio.Group
                        aria-label="同组策略"
                        value={groupMode}
                        onChange={(e) => setGroupMode(e.target.value as RotationGroupMode)}
                        options={[
                          { value: "none", label: "不限" },
                          { value: "together", label: "同组尽量同班" },
                          { value: "stagger", label: "同组尽量错开" },
                        ]}
                      />
                    </div>
                  </div>
                )}
              </Card>
            )}

            {mode === "dept_joint" && allowJoint && (
              <Card
                size="small"
                title={`选择参与联合求解的病区（${session.ward.department_name ?? "当前大科"}）`}
                data-testid="joint-ward-panel"
              >
                <div className="smart-solve-stack">
                  <div>
                    <div className="smart-field-label">联合求解方式</div>
                    <Radio.Group
                      value={splitMode}
                      onChange={(e) => setSplitMode(e.target.value as JointSplitMode)}
                      className="smart-split-mode-group"
                      data-testid="joint-split-mode"
                    >
                      <Radio value="single_period" data-testid="joint-split-single">
                        单周期联合
                      </Radio>
                      <Radio value="fortnight_split" data-testid="joint-split-fortnight">
                        14 天联合 · 拆两周独立发布
                      </Radio>
                    </Radio.Group>
                  </div>
                  {splitMode === "fortnight_split" ? (
                    <div className="muted">
                      {fortnightMatch.week2Range ? (
                        <>
                          目标 14 天排班：第 1 周 <strong>{period.start_date} 至 {period.end_date}</strong>，
                          第 2 周 <strong>{fortnightMatch.week2Range.start_date} 至 {fortnightMatch.week2Range.end_date}</strong>
                          （求解后拆分为两周独立候选版本，逐周审批发布）
                        </>
                      ) : (
                        <>当前周期长度为 {period.days} 天；14 天拆两周模式需要选择 7 天未发布周期作为第 1 周。</>
                      )}
                    </div>
                  ) : (
                    <div className="muted">
                      目标排班周期：<strong>{period.start_date} 至 {period.end_date}</strong>（需各病区存在同起止日期的未发布周期，至少勾选 2 个病区）
                    </div>
                  )}
                  {loadingWardPeriods ? (
                    <div role="status"><Spin size="small" /> 正在核对各病区周期…</div>
                  ) : (
                    <Checkbox.Group
                      className="smart-ward-checkbox-list"
                      value={selectedWardIds}
                      onChange={(vals) => setSelectedWardIds(vals.map(String))}
                      data-testid="joint-ward-checkboxes"
                    >
                      {deptWards.map((w) => {
                        const list = periodsByWard[w.id] ?? [];
                        const w1 = list.find(
                          (p) => p.start_date === period.start_date && p.end_date === period.end_date,
                        );
                        let statusTag: ReactNode;
                        if (splitMode === "fortnight_split") {
                          const w2 = fortnightMatch.week2Range
                            ? list.find(
                                (p) =>
                                  p.start_date === fortnightMatch.week2Range?.start_date &&
                                  p.end_date === fortnightMatch.week2Range?.end_date,
                              )
                            : undefined;
                          if (!fortnightMatch.week2Range || !w1) {
                            statusTag = <Tag color="red">缺少第 1 周</Tag>;
                          } else if (!w2) {
                            statusTag = <Tag color="red">缺少连续第 2 周</Tag>;
                          } else if (w1.published_version !== null || w2.published_version !== null) {
                            statusTag = <Tag color="orange">含已发布周</Tag>;
                          } else {
                            statusTag = <Tag color="green">两周已匹配</Tag>;
                          }
                        } else {
                          statusTag = !w1 ? (
                            <Tag color="red">缺少同日期周期</Tag>
                          ) : w1.published_version !== null ? (
                            <Tag color="orange">该周期已发布</Tag>
                          ) : (
                            <Tag color="green">周期已匹配</Tag>
                          );
                        }
                        return (
                          <div key={w.id} className="smart-ward-checkbox-row">
                            <Checkbox value={w.id}>
                              <strong>{w.name}</strong> <span className="muted">({w.code})</span>
                            </Checkbox>
                            {statusTag}
                          </div>
                        );
                      })}
                    </Checkbox.Group>
                  )}
                  <div className="smart-switch-row">
                    <span>启用大科跨病区负荷均衡（{PRIORITY_TEXT.dept_balance}）</span>
                    <Switch
                      aria-label="启用大科负荷均衡"
                      checked={deptBalanceEnabled}
                      onChange={setDeptBalanceEnabled}
                    />
                  </div>
                  {splitMode === "single_period" && jointMatch.missingWardIds.length > 0 && (
                    <Alert
                      type="warning"
                      showIcon
                      title="所选病区中存在缺少同起止日期周期的病区，请先取消勾选或在对应病区新建同日期周期。"
                    />
                  )}
                  {splitMode === "single_period" && jointMatch.publishedWardIds.length > 0 && (
                    <Alert
                      type="warning"
                      showIcon
                      title="所选病区中存在已发布周期，无法参与联合求解。"
                    />
                  )}
                  {splitMode === "fortnight_split" && !fortnightMatch.week2Range && (
                    <Alert
                      type="warning"
                      showIcon
                      title="14 天拆两周联合求解要求当前第 1 周周期长度严格为 7 天。"
                    />
                  )}
                  {splitMode === "fortnight_split" &&
                    fortnightMatch.week2Range &&
                    fortnightMatch.missingWeek1WardIds.length > 0 && (
                      <Alert
                        type="warning"
                        showIcon
                        title="所选病区中存在缺少同起止日期第 1 周周期的病区，请先补齐或取消勾选。"
                      />
                    )}
                  {splitMode === "fortnight_split" &&
                    fortnightMatch.week2Range &&
                    fortnightMatch.missingWeek2WardIds.length > 0 && (
                      <Alert
                        type="warning"
                        showIcon
                        title="所选病区中存在缺少紧邻连续第 2 周（7 天）周期的病区，请先在对应病区创建第 2 周周期。"
                      />
                    )}
                  {splitMode === "fortnight_split" && fortnightMatch.publishedWardIds.length > 0 && (
                    <Alert
                      type="warning"
                      showIcon
                      title="所选病区中第 1 周或第 2 周已发布，无法参与 14 天联合求解。"
                    />
                  )}
                </div>
              </Card>
            )}

            <div className="smart-solve-footer">
              <Button onClick={onClose}>取消</Button>
              <Button
                type="primary"
                disabled={!canAdvanceFromStep1}
                onClick={goToPreflight}
                data-testid="smart-solve-next-preflight"
              >
                下一步：供需快检
              </Button>
            </div>
          </div>
        )}

        {/* Step 2: Pre-enqueue Supply-Demand Preflight */}
        {step === 1 && (
          <div className="smart-solve-section" data-testid="smart-solve-step-2">
            {preflightLoading && (
              <div className="smart-loading-box" role="status">
                <Spin /> <span>正在执行入队前供需快检…</span>
              </div>
            )}
            {preflightError && (
              <Alert
                type="error"
                showIcon
                title="供需快检失败"
                description={preflightError}
                action={
                  <Button size="small" icon={<ReloadOutlined />} onClick={() => void runPreflight()}>
                    重试
                  </Button>
                }
              />
            )}
            {!preflightLoading && preflight && (
              <>
                <Alert
                  type={RISK_ALERT_TYPE[preflight.risk_level]}
                  showIcon
                  icon={
                    preflight.risk_level === "green" ? (
                      <CheckCircleOutlined />
                    ) : preflight.risk_level === "yellow" ? (
                      <WarningOutlined />
                    ) : (
                      <ExclamationCircleOutlined />
                    )
                  }
                  data-preflight-risk={preflight.risk_level}
                  title={
                    <Space wrap>
                      <strong>{PREFLIGHT_RISK_TEXT[preflight.risk_level]}</strong>
                      <Tag color={RISK_TAG_COLOR[preflight.risk_level]}>
                        {preflight.scope === "joint_fortnight"
                          ? "14 天拆两周联合快检"
                          : preflight.scope === "joint"
                            ? "大科联合快检"
                            : "单病区快检"}
                      </Tag>
                      <span className="muted">耗时 {preflight.elapsed_ms} ms</span>
                    </Space>
                  }
                  description={
                    preflight.risks.length === 0
                      ? "可用合格人班供应覆盖当前硬性需求，可直接进入下一步发起求解。"
                      : `检出 ${preflight.risks.length} 条供需提醒，请结合下方病区明细确认后再发起。`
                  }
                />

                <div className="smart-preflight-wards" data-testid="preflight-ward-list">
                  {preflight.wards.map((w) => (
                    <Card
                      key={w.ward_id}
                      size="small"
                      title={
                        <Space wrap>
                          <span>{w.ward_name}</span>
                          <Tag color={RISK_TAG_COLOR[w.risk_level]}>
                            {PREFLIGHT_RISK_TEXT[w.risk_level]}
                          </Tag>
                        </Space>
                      }
                    >
                      <div className="smart-metric-grid">
                        <div className="smart-metric">
                          <span className="muted">可用人班 / 覆盖需求</span>
                          <strong>
                            {w.supply_person_shifts} / {w.demand_person_shifts}
                          </strong>
                        </div>
                        <div className="smart-metric">
                          <span className="muted">夜班可用 / 需求</span>
                          <strong>
                            {w.night_supply_person_shifts} / {w.night_demand_person_shifts}
                          </strong>
                        </div>
                        <div className="smart-metric">
                          <span className="muted">估算缺口</span>
                          <strong className={w.deficit_person_shifts > 0 ? "text-danger" : ""}>
                            {w.deficit_person_shifts} 人班
                          </strong>
                        </div>
                        <div className="smart-metric">
                          <span className="muted">在册 / 合格可计覆盖</span>
                          <strong>
                            {w.total_staff} / {w.eligible_staff} 人
                          </strong>
                        </div>
                      </div>
                      <div className="smart-deduction-tags">
                        <Tag>实习生扣减 {w.intern_count} 人</Tag>
                        <Tag>请假扣减 {w.leave_person_days} 人天</Tag>
                        <Tag>孕哺夜班禁忌 {w.pregnancy_restricted_staff} 人</Tag>
                        <Tag color="geekblue">
                          跨区支援余量：受援 {w.support_in_staff} 人 / 派出 {w.support_out_staff} 人
                        </Tag>
                      </div>
                    </Card>
                  ))}
                </div>

                {preflight.risks.length > 0 && (
                  <Card size="small" title="风险与支援提示" data-testid="preflight-risks">
                    <div className="smart-risk-list">
                      {preflight.risks.map((r, i) => (
                        <div key={`${r.code}-${r.ward_id}-${i}`} className="smart-risk-item">
                          <Tag color={RISK_TAG_COLOR[r.level]}>
                            {r.level === "red" ? "红灯" : r.level === "yellow" ? "黄灯" : "绿灯"}
                          </Tag>
                          <span>{r.message}</span>
                        </div>
                      ))}
                    </div>
                  </Card>
                )}
              </>
            )}

            <div className="smart-solve-footer">
              <Space wrap>
                <Button onClick={() => setStep(0)}>上一步</Button>
                <Button icon={<ReloadOutlined />} loading={preflightLoading} onClick={() => void runPreflight()}>
                  重新快检
                </Button>
              </Space>
              <Button
                type="primary"
                disabled={preflightLoading || !preflight}
                onClick={() => setStep(2)}
                data-testid="smart-solve-next-confirm"
              >
                下一步：目标与发起
              </Button>
            </div>
          </div>
        )}

        {/* Step 3: Read-only Fixed Soft Objective Order + Launch + Results */}
        {step === 2 && (
          <div className="smart-solve-section" data-testid="smart-solve-step-3">
            <Card
              size="small"
              title={
                <Space>
                  <SafetyCertificateOutlined />
                  <span>固定软目标优化顺序（只读）</span>
                </Space>
              }
              data-testid="soft-objective-readonly"
            >
              <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
                所有必须遵守的硬规则优先满足；软目标严格按以下固定词典序分层优化，不允许手工调序。
              </Typography.Paragraph>
              <ol className="smart-objective-list">
                {(preflight?.soft_objective_order ?? []).map((item) => (
                  <li key={item.rank} className="smart-objective-item">
                    <span>
                      <strong>{item.rank}. {item.label}</strong>{" "}
                      <span className="muted">（{PRIORITY_TEXT[item.tier] ?? item.tier}）</span>
                    </span>
                    <Tag color={item.enabled ? "blue" : "default"}>
                      {item.enabled ? "本次启用" : "单病区未启用"}
                    </Tag>
                  </li>
                ))}
              </ol>
            </Card>

            {!hasLaunched && (
              <>
                <Card size="small" title="发起确认">
                  <div className="smart-solve-stack">
                    <div>
                      <strong>排班模式：</strong>
                      {mode === "dept_joint"
                        ? splitMode === "fortnight_split"
                          ? "大科 14 天联合求解 · 拆两周独立发布"
                          : "大科跨病区联合求解"
                        : mode === "rotation_matrix"
                          ? "单病区轮班矩阵铺底"
                          : "单病区全自动"}
                    </div>
                    {period && (
                      <div>
                        <strong>排班周期：</strong>
                        {mode === "dept_joint" && splitMode === "fortnight_split" && fortnightMatch.week2Range
                          ? `第 1 周 ${period.start_date} 至 ${period.end_date}；第 2 周 ${fortnightMatch.week2Range.start_date} 至 ${fortnightMatch.week2Range.end_date}`
                          : `${period.start_date} 至 ${period.end_date}`}
                      </div>
                    )}
                    {mode === "rotation_matrix" && activePreset && (
                      <div>
                        <strong>轮班序列：</strong>
                        {activePreset.pattern.join(" → ")}
                      </div>
                    )}
                    {mode === "dept_joint" && (
                      <div>
                        <strong>
                          参与病区（
                          {splitMode === "fortnight_split" ? fortnightMatch.entries.length : jointMatch.pairs.length}{" "}
                          个）：
                        </strong>
                        {(splitMode === "fortnight_split" ? fortnightMatch.entries : jointMatch.pairs)
                          .map((p) => wardById.get(p.ward_id)?.name ?? p.ward_id)
                          .join("、")}
                      </div>
                    )}
                    {draftDirty && (
                      <Alert
                        type="warning"
                        showIcon
                        title="当前工作台存在未保存修改（含锁定），请先保存或放弃后再发起。"
                      />
                    )}
                  </div>
                </Card>

                <div className="smart-solve-footer">
                  <Button onClick={() => setStep(1)}>上一步</Button>
                  <Button
                    type="primary"
                    icon={<RocketOutlined />}
                    loading={submitting}
                    disabled={draftDirty}
                    onClick={() => void launchSolve()}
                    data-testid="smart-solve-submit"
                  >
                    {mode === "dept_joint"
                      ? splitMode === "fortnight_split"
                        ? "确认发起 14 天拆两周联合求解"
                        : "确认发起大科联合求解"
                      : "确认发起智能排班"}
                  </Button>
                </div>
              </>
            )}

            {/* Single-ward job progress & result */}
            {singleJob && (
              <Card size="small" title="单病区求解状态" data-testid="single-solve-status">
                <div className="smart-solve-stack">
                  <Space wrap>
                    <Tag color={singleActive ? "processing" : singleJob.status === "succeeded" ? "success" : "default"}>
                      {JOB_TEXT[singleJob.status] ?? singleJob.status}
                    </Tag>
                    {singleJob.elapsed_s !== null && <span className="muted">用时 {singleJob.elapsed_s} 秒</span>}
                    {singleActive && (
                      <Button size="small" danger onClick={() => void cancelRunning()}>
                        取消任务
                      </Button>
                    )}
                  </Space>
                  {singleActive && (
                    <div role="status"><Spin size="small" /> 求解器正在运行，完成后将自动更新工作台…</div>
                  )}
                  {!singleActive && singleJob.result && (
                    <>
                      <Alert
                        type={RESULT_TEXT[singleJob.result.status]?.type ?? "info"}
                        showIcon
                        title={RESULT_TEXT[singleJob.result.status]?.text ?? singleJob.result.message}
                        description={
                          singleJob.result.roster_version !== null
                            ? singleJob.result.adopted
                              ? `已生成第 ${singleJob.result.roster_version} 版并设为当前班表。`
                              : `已生成第 ${singleJob.result.roster_version} 版（因版本变化未自动覆盖当前班表）。`
                            : singleJob.result.message
                        }
                      />
                      {singleJob.result.stages.length > 0 && (
                        <ul className="smart-stage-list">
                          {singleJob.result.stages.map((s) => (
                            <li key={s.tier}>{stageText(s)}</li>
                          ))}
                        </ul>
                      )}
                    </>
                  )}
                  {!singleActive && singleJob.error && (
                    <Alert type="error" showIcon title="任务失败" description={singleJob.error} />
                  )}
                </div>
              </Card>
            )}

            {/* Department joint solve job progress & per-ward results */}
            {jointJob && (
              <Card size="small" title="大科联合求解进度与逐病区结果" data-testid="joint-solve-status">
                <div className="smart-solve-stack">
                  <Space wrap>
                    <Tag color={jointActive ? "processing" : jointJob.status === "succeeded" ? "success" : "default"}>
                      {JOB_TEXT[jointJob.status] ?? jointJob.status}
                    </Tag>
                    <Tag color="blue">{VERSION_SOURCE_TEXT.joint_solve}</Tag>
                    {jointJob.elapsed_s !== null && <span className="muted">用时 {jointJob.elapsed_s} 秒</span>}
                    {deptBalanceScore !== null && (
                      <Tag color="cyan">
                        {PRIORITY_TEXT.dept_balance}评分：{deptBalanceScore}
                      </Tag>
                    )}
                    {jointActive && (
                      <Button size="small" danger onClick={() => void cancelRunning()}>
                        取消联合任务
                      </Button>
                    )}
                  </Space>

                  {jointActive && (
                    <div role="status">
                      <Spin size="small" /> 正在执行大科跨病区联合求解，完成后将逐病区落候选版本…
                    </div>
                  )}

                  {!jointActive && jointJob.result_status && (
                    <Alert
                      type={RESULT_TEXT[jointJob.result_status]?.type ?? "info"}
                      showIcon
                      title={RESULT_TEXT[jointJob.result_status]?.text ?? jointJob.result_message ?? "联合求解已结束"}
                      description={
                        jointJob.publishable
                          ? "逐病区与大科汇总校验均为 0 处硬违规，已为各参与病区独立生成候选版本。"
                          : jointJob.result_message ?? "未能生成可发布方案，请检查各病区规则与人力覆盖。"
                      }
                    />
                  )}

                  {!jointActive && jointJob.error && (
                    <Alert type="error" showIcon title="联合求解失败" description={jointJob.error} />
                  )}

                  {!jointActive && jointJob.stages.length > 0 && (
                    <ul className="smart-stage-list">
                      {jointJob.stages.map((s) => (
                        <li key={s.tier}>{stageText(s)}</li>
                      ))}
                    </ul>
                  )}

                  {!jointActive && jointJob.wards.length > 0 && (
                    <div className="smart-ward-results" data-testid="joint-solve-ward-results">
                      {jointJob.split_mode === "fortnight_split"
                        ? groupFortnightWardResults(jointJob.wards).map((group) => {
                            const info = wardById.get(group.ward_id);
                            const weeks: { idx: 1 | 2; label: string; item?: JointSolveWardResult }[] = [
                              { idx: 1, label: "第 1 周", item: group.week1 },
                              { idx: 2, label: "第 2 周", item: group.week2 },
                            ];
                            return (
                              <div
                                key={group.ward_id}
                                className="smart-fortnight-ward-card"
                                data-testid={`joint-fortnight-ward-card-${group.ward_id}`}
                                data-joint-ward-id={group.ward_id}
                              >
                                <div className="smart-fortnight-ward-header">
                                  <strong>{info?.name ?? group.ward_id}</strong>
                                  {info?.code && <span className="muted">({info.code})</span>}
                                  <Tag color="geekblue">拆两周独立版本</Tag>
                                </div>
                                <div className="smart-fortnight-week-list">
                                  {weeks.map(({ idx, label, item }) =>
                                    item ? (
                                      <div key={`${group.ward_id}-w${idx}`} className="smart-fortnight-week-row">
                                        <div className="smart-ward-result-main">
                                          <Space wrap size={4}>
                                            <Tag color={idx === 1 ? "blue" : "purple"}>{label}</Tag>
                                            {item.period_start_date && item.period_end_date && (
                                              <span className="muted">
                                                {item.period_start_date} ~ {item.period_end_date}
                                              </span>
                                            )}
                                          </Space>
                                          <Space wrap size={4}>
                                            {item.result_roster_version !== null && (
                                              <Tag color="blue">
                                                第 {item.result_roster_version} 版 · {VERSION_SOURCE_TEXT.joint_solve}
                                              </Tag>
                                            )}
                                            {jointJob.publishable && <Tag color="green">0 处硬违规</Tag>}
                                            {item.adopted ? (
                                              <Tag color="success">已采纳为当前版本</Tag>
                                            ) : item.stale_rejected ? (
                                              <Tag color="warning">版本漂移·仅存候选</Tag>
                                            ) : (
                                              <Tag>未生成版本</Tag>
                                            )}
                                          </Space>
                                        </div>
                                        {item.result_roster_version !== null && (
                                          <Button
                                            size="small"
                                            type="link"
                                            data-testid={`joint-switch-ward-${group.ward_id}-w${idx}`}
                                            onClick={() => {
                                              onJumpToWard(item.ward_id, item.period_id);
                                              onClose();
                                            }}
                                          >
                                            查看{label}
                                          </Button>
                                        )}
                                      </div>
                                    ) : null,
                                  )}
                                </div>
                              </div>
                            );
                          })
                        : jointJob.wards.map((w) => {
                            const info = wardById.get(w.ward_id);
                            return (
                              <div key={w.ward_id} className="smart-ward-result-row" data-joint-ward-id={w.ward_id}>
                                <div className="smart-ward-result-main">
                                  <strong>{info?.name ?? w.ward_id}</strong>
                                  <Space wrap size={4}>
                                    {w.result_roster_version !== null && (
                                      <Tag color="blue">第 {w.result_roster_version} 版 · {VERSION_SOURCE_TEXT.joint_solve}</Tag>
                                    )}
                                    {jointJob.publishable && <Tag color="green">0 处硬违规</Tag>}
                                    {w.adopted ? (
                                      <Tag color="success">已采纳为当前版本</Tag>
                                    ) : w.stale_rejected ? (
                                      <Tag color="warning">版本漂移·仅存候选</Tag>
                                    ) : (
                                      <Tag>未生成版本</Tag>
                                    )}
                                  </Space>
                                </div>
                                {w.result_roster_version !== null && (
                                  <Button
                                    size="small"
                                    type="link"
                                    data-testid={`joint-switch-ward-${w.ward_id}`}
                                    onClick={() => {
                                      onJumpToWard(w.ward_id, w.period_id);
                                      onClose();
                                    }}
                                  >
                                    切换查看
                                  </Button>
                                )}
                              </div>
                            );
                          })}
                    </div>
                  )}
                </div>
              </Card>
            )}

            {hasLaunched && (
              <div className="smart-solve-footer">
                <Button onClick={onClose} type="primary">
                  完成并返回工作台
                </Button>
              </div>
            )}
          </div>
        )}
      </div>
    </Drawer>
  );
}
