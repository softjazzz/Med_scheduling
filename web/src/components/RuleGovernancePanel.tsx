// S42-B Capability 6 (AC-07): Multi-level rule governance panel (campus / department / ward).
// Default view stays on the current ward and preserves 100% of S29 DOM/API contracts.
// Strictly honors RBAC: dept_head_nurse & scheduler_specialist are read-only on PUT;
// head_nurse edits only delegated ward keys; nursing_dept edits writable scopes & whitelist.

import {
  LockOutlined,
  RollbackOutlined,
  SafetyCertificateOutlined,
  UnlockOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Checkbox,
  Collapse,
  InputNumber,
  Radio,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api, ApiError } from "../api/client";
import type {
  GovernanceEffectiveEntry,
  GovernanceKey,
  GovernanceScopeLevel,
  OrgTreeResponse,
} from "../api/s42bTypes";
import type {
  S43RuleGovernanceResponse,
  S43ScopeRuleGovernanceResponse,
  StrictBoundEntry,
} from "../api/s43bTypes";
import type { RuleGovernanceResponse } from "../api/types";
import { useSession } from "../context";
import { GOVERNANCE_SOURCE_TEXT } from "../labels";
import { errorText } from "../useLoad";
import "./gov-ops.css";
import "./s43b.css";
import {
  buildGovernancePutPayload,
  canEditGovernanceScope,
  getReadableGovernanceNodes,
  GOVERNANCE_ITEMS,
  hasMultiLevelGovernanceRead,
  isWhitelistChanged,
} from "./govOpsHelpers";
import { checkLocalStrictBoundViolation, formatStrictBoundHint } from "./s43bHelpers";

interface Props {
  wardGov: RuleGovernanceResponse;
  onWardGovReload: () => Promise<void>;
}

function isFullGovernanceEntry(v: unknown): v is GovernanceEffectiveEntry {
  return typeof v === "object" && v !== null && "value" in v;
}

function readEffectiveValue(
  effective: Record<string, GovernanceEffectiveEntry | boolean | number> | undefined,
  key: GovernanceKey,
): boolean | number | undefined {
  const raw = effective?.[key];
  if (raw === undefined) return undefined;
  return isFullGovernanceEntry(raw) ? raw.value : raw;
}

function readEffectiveEntry(
  effective: Record<string, GovernanceEffectiveEntry | boolean | number> | undefined,
  key: GovernanceKey,
): GovernanceEffectiveEntry | null {
  const raw = effective?.[key];
  return isFullGovernanceEntry(raw) ? raw : null;
}

export function RuleGovernancePanel({ wardGov, onWardGovReload }: Props) {
  const session = useSession();
  const { message } = App.useApp();
  const role = session.me.role;
  const scopes = session.me.scopes;
  const isNurse = role === "nurse";
  const isNursingDept = role === "nursing_dept";
  const isDeptHead = role === "dept_head_nurse";

  const showScopeSwitcher = hasMultiLevelGovernanceRead(role, scopes);
  const [expanded, setExpanded] = useState(false);
  const [scopeLevel, setScopeLevel] = useState<GovernanceScopeLevel>("ward");
  const [selectedScopeId, setSelectedScopeId] = useState<string>(session.ward.id);

  const [orgTree, setOrgTree] = useState<OrgTreeResponse | null>(null);
  const [treeLoading, setTreeLoading] = useState(false);
  const [scopeGov, setScopeGov] = useState<S43ScopeRuleGovernanceResponse | null>(null);
  const [scopeLoading, setScopeLoading] = useState(false);
  const [scopeError, setScopeError] = useState<string | null>(null);

  const [govDraft, setGovDraft] = useState<Partial<Record<GovernanceKey, boolean | number>>>({});
  const [govDirtyKeys, setGovDirtyKeys] = useState<Set<GovernanceKey>>(new Set());
  const [govResetKeys, setGovResetKeys] = useState<Set<GovernanceKey>>(new Set());
  const [govWhitelist, setGovWhitelist] = useState<string[] | null>(null);
  const [strictDraft, setStrictDraft] = useState<boolean | null>(null);
  const [strictDirty, setStrictDirty] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [govSaving, setGovSaving] = useState(false);

  // Reset back to current ward whenever active ward changes
  useEffect(() => {
    setScopeLevel("ward");
    setSelectedScopeId(session.ward.id);
    setScopeGov(null);
    setScopeError(null);
  }, [session.ward.id]);

  // Lazy-load /org/tree once expanded for multi-level readers
  useEffect(() => {
    if (!expanded || !showScopeSwitcher || orgTree) return;
    let cancelled = false;
    setTreeLoading(true);
    void api
      .get<OrgTreeResponse>("/org/tree")
      .then((tree) => {
        if (!cancelled) setOrgTree(tree);
      })
      .catch(() => {
        // Non-fatal: ward governance still works
      })
      .finally(() => {
        if (!cancelled) setTreeLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [expanded, showScopeSwitcher, orgTree]);

  const campusNodes = useMemo(
    () => getReadableGovernanceNodes(orgTree, scopes, "campus"),
    [orgTree, scopes],
  );
  const deptNodes = useMemo(
    () => getReadableGovernanceNodes(orgTree, scopes, "department"),
    [orgTree, scopes],
  );

  const loadScopeGov = useCallback(
    async (level: "campus" | "department", sid: string) => {
      setScopeLoading(true);
      setScopeError(null);
      try {
        const resp = await api.get<S43ScopeRuleGovernanceResponse>(
          `/rule-governance/scopes/${level}/${sid}`,
        );
        setScopeGov(resp);
      } catch (err) {
        setScopeError(errorText(err));
        setScopeGov(null);
      } finally {
        setScopeLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    if (scopeLevel === "ward") {
      setScopeGov(null);
      setScopeError(null);
      return;
    }
    if (!selectedScopeId) return;
    void loadScopeGov(scopeLevel, selectedScopeId);
  }, [scopeLevel, selectedScopeId, loadScopeGov]);

  // Active effective data, version, and baseline whitelist
  const activeEffective =
    scopeLevel === "ward" ? wardGov.effective : scopeGov?.effective;
  const activeBaselineWhitelist =
    scopeLevel === "ward"
      ? wardGov.ward_overridable_keys
      : scopeGov?.ward_overridable_keys;
  const activeEffectiveWhitelist =
    scopeLevel === "ward"
      ? wardGov.ward_overridable_keys
      : scopeGov?.effective_ward_overridable_keys;
  const activeVersion =
    scopeLevel === "ward"
      ? (wardGov.ward_record_version ?? 0)
      : (scopeGov?.version ?? 0);
  const activeScopeId = scopeLevel === "ward" ? session.ward.id : selectedScopeId;

  const wardGovS43 = wardGov as S43RuleGovernanceResponse;
  const activeStrictEnforced = Boolean(
    scopeLevel === "ward"
      ? wardGovS43.strict_monotonic_enforced
      : scopeGov?.strict_monotonic_enforced,
  );
  const activeStrictBounds: Record<string, StrictBoundEntry> =
    (scopeLevel === "ward" ? wardGovS43.strict_bounds : scopeGov?.strict_bounds) ?? {};

  // Sync draft state whenever active governance source updates
  useEffect(() => {
    if (scopeLevel !== "ward" && !scopeGov) return;
    const next: Partial<Record<GovernanceKey, boolean | number>> = {};
    for (const item of GOVERNANCE_ITEMS) {
      const val = readEffectiveValue(activeEffective, item.key);
      if (val !== undefined) next[item.key] = val;
    }
    setGovDraft(next);
    setGovDirtyKeys(new Set());
    setGovResetKeys(new Set());
    setGovWhitelist(activeBaselineWhitelist ? [...activeBaselineWhitelist] : null);
    setStrictDraft(scopeLevel === "ward" ? null : (scopeGov?.enforce_strict_monotonic ?? null));
    setStrictDirty(false);
    setSaveError(null);
  }, [scopeLevel, wardGov, scopeGov, activeEffective, activeBaselineWhitelist]);

  const canEditCurrent = useMemo(
    () =>
      canEditGovernanceScope(
        role,
        scopes,
        scopeLevel,
        activeScopeId,
        scopeLevel === "ward" ? Boolean(wardGov.can_edit_ward_governance) : undefined,
      ),
    [role, scopes, scopeLevel, activeScopeId, wardGov.can_edit_ward_governance],
  );

  const handleLevelChange = (nextLevel: GovernanceScopeLevel) => {
    setScopeLevel(nextLevel);
    if (nextLevel === "ward") {
      setSelectedScopeId(session.ward.id);
      return;
    }
    if (nextLevel === "department") {
      const preferred =
        deptNodes.find((d) => d.id === session.ward.department_id)?.id ??
        deptNodes[0]?.id ??
        scopes?.read_department_ids[0] ??
        "";
      setSelectedScopeId(preferred);
      return;
    }
    const preferred =
      campusNodes.find((c) => c.id === session.ward.campus_id)?.id ??
      campusNodes[0]?.id ??
      scopes?.read_campus_ids[0] ??
      "";
    setSelectedScopeId(preferred);
  };

  // Ensure a valid node ID is selected once orgTree finishes loading
  useEffect(() => {
    if (scopeLevel === "department" && deptNodes.length > 0) {
      if (!deptNodes.some((d) => d.id === selectedScopeId)) {
        const preferred =
          deptNodes.find((d) => d.id === session.ward.department_id)?.id ??
          deptNodes[0]?.id ??
          "";
        if (preferred) setSelectedScopeId(preferred);
      }
    } else if (scopeLevel === "campus" && campusNodes.length > 0) {
      if (!campusNodes.some((c) => c.id === selectedScopeId)) {
        const preferred =
          campusNodes.find((c) => c.id === session.ward.campus_id)?.id ??
          campusNodes[0]?.id ??
          "";
        if (preferred) setSelectedScopeId(preferred);
      }
    }
  }, [scopeLevel, deptNodes, campusNodes, selectedScopeId, session.ward.department_id, session.ward.campus_id]);

  const updateGovField = (key: GovernanceKey, value: boolean | number) => {
    setGovDraft((prev) => ({ ...prev, [key]: value }));
    setGovDirtyKeys((prev) => {
      const next = new Set(prev);
      next.add(key);
      return next;
    });
    setGovResetKeys((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
  };

  const toggleResetInherit = (key: GovernanceKey) => {
    setGovResetKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
    setGovDirtyKeys((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
  };

  const whitelistChanged =
    isNursingDept && canEditCurrent && isWhitelistChanged(govWhitelist, activeBaselineWhitelist);

  const builtPayload = useMemo(
    () =>
      buildGovernancePutPayload({
        expectedVersion: activeVersion,
        role,
        scopeLevel,
        draftValues: govDraft,
        dirtyKeys: govDirtyKeys,
        resetKeys: govResetKeys,
        whitelist: govWhitelist,
        baselineWhitelist: activeBaselineWhitelist,
        allowedWardKeys: wardGov.ward_overridable_keys,
        strictMonotonic: {
          value: strictDraft,
          dirty: strictDirty,
        },
      }),
    [
      activeVersion,
      role,
      scopeLevel,
      govDraft,
      govDirtyKeys,
      govResetKeys,
      govWhitelist,
      activeBaselineWhitelist,
      wardGov.ward_overridable_keys,
      strictDraft,
      strictDirty,
    ],
  );

  const saveGovernance = async () => {
    if (!canEditCurrent || !activeScopeId) return;
    if (!builtPayload.hasChanges) {
      message.info("没有需要保存的治理开关改动");
      return;
    }
    setGovSaving(true);
    setSaveError(null);
    try {
      const saved = await api.put<S43ScopeRuleGovernanceResponse>(
        `/rule-governance/scopes/${scopeLevel}/${activeScopeId}`,
        builtPayload.payload,
      );
      message.success("治理开关配置已保存");
      if (scopeLevel !== "ward") {
        setScopeGov(saved);
      }
      await onWardGovReload();
    } catch (err) {
      if (err instanceof ApiError && err.code === "VERSION_CONFLICT") {
        const msg = "规则治理配置已被他人修改，已刷新最新配置，请重试";
        setSaveError(msg);
        message.error(msg);
        if (scopeLevel !== "ward") {
          await loadScopeGov(scopeLevel, activeScopeId);
        }
        await onWardGovReload();
      } else if (err instanceof ApiError && err.code === "GOVERNANCE_CANNOT_LOOSEN") {
        const details = err.errors.map((e) => e.message).filter(Boolean).join("；");
        const msg = details ? `${err.display}（${details}）` : err.display;
        setSaveError(msg);
        message.error(msg);
      } else {
        const msg = errorText(err);
        setSaveError(msg);
        message.error(msg);
      }
    } finally {
      setGovSaving(false);
    }
  };

  const levelOptions = useMemo(() => {
    const opts: { value: GovernanceScopeLevel; label: string }[] = [
      { value: "ward", label: "当前病区" },
    ];
    if ((scopes?.read_department_ids.length ?? 0) > 0) {
      opts.push({ value: "department", label: "大科" });
    }
    if ((scopes?.read_campus_ids.length ?? 0) > 0) {
      opts.push({ value: "campus", label: "院区" });
    }
    return opts;
  }, [scopes]);

  const currentNodeOptions = scopeLevel === "campus" ? campusNodes : deptNodes;
  const headerCanEdit =
    scopeLevel === "ward" ? Boolean(wardGov.can_edit_ward_governance) : canEditCurrent;

  const hasLocalOverride = (key: GovernanceKey, entry: GovernanceEffectiveEntry | null): boolean => {
    if (scopeLevel === "ward") {
      return entry?.source_level === "ward";
    }
    if (!scopeGov) return false;
    return scopeGov.values[key] !== null && scopeGov.values[key] !== undefined;
  };

  return (
    <Collapse
      size="small"
      className="governance-panel mb"
      activeKey={expanded ? ["governance"] : []}
      onChange={(keys) => setExpanded(Array.isArray(keys) ? keys.includes("governance") : keys === "governance")}
      items={[
        {
          key: "governance",
          label: (
            <Space wrap size={6}>
              <SafetyCertificateOutlined />
              <span>硬规则治理开关与核心参数</span>
              {headerCanEdit ? (
                <Tag color="green">可编辑</Tag>
              ) : (
                <Tag>只读</Tag>
              )}
              {!isNurse && activeStrictEnforced && (
                <Tag color="orange" icon={<LockOutlined />} data-testid="gov-strict-active-badge">
                  上层只能加严
                </Tag>
              )}
              {!isNurse && activeEffectiveWhitelist && (
                <Typography.Text type="secondary">
                  （病区可调项：{activeEffectiveWhitelist.length} 项）
                </Typography.Text>
              )}
            </Space>
          ),
          children: (
            <div data-testid="governance-panel-body">
              {showScopeSwitcher && (
                <div className="gov-scope-bar" data-testid="gov-scope-bar">
                  <div className="gov-scope-controls">
                    <Typography.Text strong>治理层级：</Typography.Text>
                    <Radio.Group
                      size="small"
                      optionType="button"
                      buttonStyle="solid"
                      value={scopeLevel}
                      onChange={(e) => handleLevelChange(e.target.value as GovernanceScopeLevel)}
                      options={levelOptions}
                      aria-label="治理层级"
                      data-testid="gov-scope-level-radio"
                    />
                    {scopeLevel !== "ward" && (
                      <Select
                        size="small"
                        className="gov-scope-select"
                        loading={treeLoading}
                        value={selectedScopeId || undefined}
                        onChange={(val: string) => setSelectedScopeId(val)}
                        options={currentNodeOptions.map((n) => ({
                          value: n.id,
                          label: n.label,
                        }))}
                        placeholder={scopeLevel === "campus" ? "选择院区" : "选择大科"}
                        aria-label={scopeLevel === "campus" ? "选择院区" : "选择大科"}
                        data-testid="gov-scope-node-select"
                      />
                    )}
                    {scopeLevel === "ward" && (
                      <Tag color="blue">{session.ward.name}</Tag>
                    )}
                  </div>
                  <Space size={6} wrap>
                    {scopeLevel !== "ward" && scopeGov && (
                      <Tag>版本 v{scopeGov.version}</Tag>
                    )}
                    {canEditCurrent ? (
                      <Tag color="green" data-testid="gov-scope-mode-tag">当前层级可编辑</Tag>
                    ) : (
                      <Tag data-testid="gov-scope-mode-tag">当前层级只读</Tag>
                    )}
                  </Space>
                </div>
              )}

              {isDeptHead && (
                <Alert
                  type="info"
                  showIcon
                  className="mb"
                  data-testid="gov-dept-head-readonly-alert"
                  title="科护士长可查阅可读院区、大科与病区的规则治理配置（只读）；修改与下放白名单由护理部维护。"
                />
              )}

              {scopeError && (
                <Alert type="error" showIcon className="mb" title={scopeError} />
              )}

              {saveError && (
                <Alert
                  type="error"
                  showIcon
                  closable
                  onClose={() => setSaveError(null)}
                  className="mb"
                  data-testid="gov-save-error-alert"
                  title={saveError}
                />
              )}

              {!isNurse && (
                <div
                  className={`s43b-strict-banner${activeStrictEnforced ? " is-enforced" : ""}`}
                  data-testid="gov-strict-monotonic-bar"
                >
                  <Space size={8} wrap align="center">
                    <LockOutlined />
                    <Typography.Text strong>上层规则只能加严</Typography.Text>
                    <Tag
                      color={activeStrictEnforced ? "orange" : "default"}
                      data-testid="gov-strict-status-tag"
                    >
                      {activeStrictEnforced ? "已启用严格模式" : "未启用"}
                    </Tag>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      开启后下级节点不可放宽治理参数，且非护理部不可删改国家/院级规则
                    </Typography.Text>
                  </Space>
                  <Space size={8} wrap align="center">
                    {isNursingDept && canEditCurrent && scopeLevel !== "ward" ? (
                      <>
                        <Switch
                          size="small"
                          checked={
                            strictDirty
                              ? Boolean(strictDraft)
                              : scopeGov?.enforce_strict_monotonic !== null &&
                                  scopeGov?.enforce_strict_monotonic !== undefined
                                ? Boolean(scopeGov.enforce_strict_monotonic)
                                : activeStrictEnforced
                          }
                          onChange={(checked) => {
                            setStrictDraft(checked);
                            setStrictDirty(true);
                          }}
                          aria-label="上层规则只能加严"
                          data-testid="gov-strict-monotonic-switch"
                        />
                        {scopeGov?.enforce_strict_monotonic !== null &&
                          scopeGov?.enforce_strict_monotonic !== undefined && (
                            <Button
                              size="small"
                              type="link"
                              style={{ padding: 0 }}
                              onClick={() => {
                                setStrictDraft(null);
                                setStrictDirty(true);
                              }}
                              data-testid="gov-reset-enforce_strict_monotonic"
                            >
                              恢复继承
                            </Button>
                          )}
                      </>
                    ) : (
                      <Tag>不可下放</Tag>
                    )}
                  </Space>
                </div>
              )}

              {scopeLevel !== "ward" && scopeLoading ? (
                <div style={{ textAlign: "center", padding: 24 }}>
                  <Spin />
                </div>
              ) : (
                <>
                  <div className="governance-grid">
                    {GOVERNANCE_ITEMS.map((item) => {
                      const entry = readEffectiveEntry(activeEffective, item.key);
                      const val = govDraft[item.key] ?? readEffectiveValue(activeEffective, item.key);
                      const locked = entry ? entry.locked_for_ward : true;
                      const editable =
                        canEditCurrent &&
                        (isNursingDept || (scopeLevel === "ward" && !locked));
                      const localOverridden = hasLocalOverride(item.key, entry);
                      const pendingReset = govResetKeys.has(item.key);
                      const strictBound = activeStrictBounds[item.key];
                      const strictViolated = checkLocalStrictBoundViolation(val, strictBound);
                      return (
                        <div key={item.key} className="governance-item" data-gov-key={item.key}>
                          <div className="governance-item-head">
                            <Typography.Text strong>{item.label}</Typography.Text>
                            {!isNurse && entry && (
                              <Space size={4} wrap>
                                <Tag data-testid={`gov-source-${item.key}`}>
                                  {GOVERNANCE_SOURCE_TEXT[entry.source_level] ?? entry.source_level}
                                </Tag>
                                {scopeLevel !== "ward" && (
                                  localOverridden ? (
                                    <Tag color="processing">本级覆盖</Tag>
                                  ) : (
                                    <Tag>继承上级</Tag>
                                  )
                                )}
                                {entry.locked_for_ward ? (
                                  <Tag color="default" icon={<LockOutlined />}>
                                    已锁定
                                  </Tag>
                                ) : (
                                  <Tag color="green" icon={<UnlockOutlined />}>
                                    病区可调
                                  </Tag>
                                )}
                              </Space>
                            )}
                          </div>
                          <div className="governance-item-control">
                            {item.kind === "bool" ? (
                              <Switch
                                size="small"
                                checked={Boolean(val)}
                                disabled={!editable}
                                onChange={(checked) => updateGovField(item.key, checked)}
                                aria-label={item.label}
                              />
                            ) : (
                              <InputNumber
                                size="small"
                                min={item.min}
                                max={item.max}
                                value={typeof val === "number" ? val : undefined}
                                disabled={!editable}
                                addonAfter={item.unit}
                                onChange={(n) => typeof n === "number" && updateGovField(item.key, n)}
                                aria-label={item.label}
                              />
                            )}
                            {isNursingDept &&
                              canEditCurrent &&
                              !item.neverDelegatable &&
                              govWhitelist !== null && (
                                <Checkbox
                                  checked={govWhitelist.includes(item.key)}
                                  onChange={(e) => {
                                    const checked = e.target.checked;
                                    setGovWhitelist((prev) => {
                                      const set = new Set(prev ?? []);
                                      if (checked) set.add(item.key);
                                      else set.delete(item.key);
                                      return [...set].sort();
                                    });
                                  }}
                                >
                                  允许病区微调
                                </Checkbox>
                              )}
                            {isNursingDept &&
                              scopeLevel !== "ward" &&
                              item.neverDelegatable && (
                                <Tooltip title="三大硬安全开关恒不可下放给病区修改">
                                  <Tag color="default">不可下放</Tag>
                                </Tooltip>
                              )}
                          </div>
                          {!isNurse && strictBound && (
                            <div
                              className={`s43b-strict-bound-hint${strictViolated ? " is-violated" : ""}`}
                              data-testid={`gov-strict-bound-${item.key}`}
                            >
                              {formatStrictBoundHint(strictBound, item.unit)}
                              {strictViolated ? "（已宽松于上级，保存将被拦截）" : ""}
                            </div>
                          )}
                          {editable && localOverridden && (
                            <div className="gov-item-footer">
                              {pendingReset ? (
                                <>
                                  <Tag color="warning">将恢复上级继承</Tag>
                                  <Button
                                    size="small"
                                    type="link"
                                    style={{ padding: 0 }}
                                    onClick={() => toggleResetInherit(item.key)}
                                    data-testid={`gov-cancel-reset-${item.key}`}
                                  >
                                    取消恢复
                                  </Button>
                                </>
                              ) : (
                                <Button
                                  size="small"
                                  type="link"
                                  icon={<RollbackOutlined />}
                                  style={{ padding: 0 }}
                                  onClick={() => toggleResetInherit(item.key)}
                                  aria-label={`恢复继承 ${item.label}`}
                                  data-testid={`gov-reset-${item.key}`}
                                >
                                  恢复继承
                                </Button>
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  {canEditCurrent && (
                    <div className="governance-actions mt">
                      <Space wrap>
                        <Button
                          type="primary"
                          size="small"
                          loading={govSaving}
                          disabled={
                            govDirtyKeys.size === 0 &&
                            govResetKeys.size === 0 &&
                            !whitelistChanged &&
                            !strictDirty
                          }
                          onClick={() => void saveGovernance()}
                          data-testid="gov-save-btn"
                        >
                          保存治理配置
                        </Button>
                        {(govDirtyKeys.size > 0 || govResetKeys.size > 0 || whitelistChanged || strictDirty) && (
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {govResetKeys.size > 0
                              ? `含 ${govResetKeys.size} 项将恢复上级继承（传 null）`
                              : "有未保存的改动"}
                          </Typography.Text>
                        )}
                      </Space>
                    </div>
                  )}
                </>
              )}
            </div>
          ),
        },
      ]}
    />
  );
}
