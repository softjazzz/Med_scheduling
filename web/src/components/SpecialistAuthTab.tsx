// Scheduler specialist candidate search, multi-scope grant, and revocation tab (S42 AC-04).
// Strictly visible and mounted for `nursing_dept` only.

import { MinusCircleOutlined, PlusOutlined, ReloadOutlined, SearchOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
} from "antd";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type {
  AccessMode,
  GrantableScopeLevel,
  OrgTree,
  SpecialistCandidate,
  SpecialistGrant,
  SpecialistGrantCreateResponse,
  SpecialistRevokeResponse,
  SpecialistScopeItem,
} from "../api/s42aTypes";
import { useSession } from "../context";
import { ROLE_TEXT } from "../labels";
import { errorText } from "../useLoad";
import {
  ACCESS_MODE_TEXT,
  filterGrantableScopes,
  flattenOrgTree,
  formatScopeLabel,
  hasDuplicateScope,
  SCOPE_LEVEL_TEXT,
} from "./staffAdminHelpers";

interface ScopeDraftRow {
  key: string;
  scope_level: GrantableScopeLevel;
  scope_id: string | undefined;
  access_mode: AccessMode;
  allow_cross_ward_copy: boolean;
}

const SCOPE_LEVEL_OPTIONS: Array<{ value: GrantableScopeLevel; label: string }> = [
  { value: "ward", label: SCOPE_LEVEL_TEXT.ward },
  { value: "department", label: SCOPE_LEVEL_TEXT.department },
  { value: "campus", label: SCOPE_LEVEL_TEXT.campus },
];

const ACCESS_MODE_OPTIONS: Array<{ value: AccessMode; label: string }> = [
  { value: "write", label: ACCESS_MODE_TEXT.write },
  { value: "read", label: ACCESS_MODE_TEXT.read },
];

export function SpecialistAuthTab() {
  const session = useSession();
  const { message } = App.useApp();

  const [orgTree, setOrgTree] = useState<OrgTree | null>(null);
  const [candidates, setCandidates] = useState<SpecialistCandidate[]>([]);
  const [candidatesLoading, setCandidatesLoading] = useState(false);

  const [grants, setGrants] = useState<SpecialistGrant[]>([]);
  const [grantsLoading, setGrantsLoading] = useState(false);
  const [includeRevoked, setIncludeRevoked] = useState(false);

  // Filter inputs
  const [jobTitle, setJobTitle] = useState("");
  const [employeeNo, setEmployeeNo] = useState("");
  const [campusId, setCampusId] = useState<string | undefined>(undefined);
  const [departmentId, setDepartmentId] = useState<string | undefined>(undefined);
  const [wardId, setWardId] = useState<string | undefined>(undefined);

  // Grant modal state
  const [grantTarget, setGrantTarget] = useState<SpecialistCandidate | null>(null);
  const [scopeRows, setScopeRows] = useState<ScopeDraftRow[]>([]);
  const [grantSubmitting, setGrantSubmitting] = useState(false);
  const [grantError, setGrantError] = useState<string | null>(null);
  const [lastActionBanner, setLastActionBanner] = useState<string | null>(null);
  const [revokingId, setRevokingId] = useState<string | null>(null);

  const flatOrg = useMemo(() => flattenOrgTree(orgTree), [orgTree]);
  const grantable = useMemo(
    () => filterGrantableScopes(orgTree, session.me.scopes),
    [orgTree, session.me.scopes],
  );

  const loadOrgTree = useCallback(async () => {
    try {
      const tree = await api.get<OrgTree>("/org/tree");
      setOrgTree(tree);
    } catch (err) {
      message.error(errorText(err));
    }
  }, [message]);

  const loadCandidates = useCallback(
    async (overrides?: {
      jobTitle?: string;
      employeeNo?: string;
      campusId?: string;
      departmentId?: string;
      wardId?: string;
    }) => {
      const jt = overrides ? overrides.jobTitle : jobTitle;
      const emp = overrides ? overrides.employeeNo : employeeNo;
      const cid = overrides ? overrides.campusId : campusId;
      const did = overrides ? overrides.departmentId : departmentId;
      const wid = overrides ? overrides.wardId : wardId;

      const params = new URLSearchParams();
      if (jt && jt.trim()) params.set("job_title", jt.trim());
      if (emp && emp.trim()) params.set("employee_no", emp.trim());
      if (cid) params.set("campus_id", cid);
      if (did) params.set("department_id", did);
      if (wid) params.set("ward_id", wid);

      setCandidatesLoading(true);
      try {
        const qs = params.toString();
        const list = await api.get<SpecialistCandidate[]>(
          `/admin/specialist-candidates${qs ? `?${qs}` : ""}`,
        );
        setCandidates(list);
      } catch (err) {
        message.error(errorText(err));
      } finally {
        setCandidatesLoading(false);
      }
    },
    [campusId, departmentId, employeeNo, jobTitle, message, wardId],
  );

  const loadGrants = useCallback(async () => {
    setGrantsLoading(true);
    try {
      const list = await api.get<SpecialistGrant[]>(
        `/admin/specialist-grants?include_revoked=${includeRevoked}`,
      );
      setGrants(list);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setGrantsLoading(false);
    }
  }, [includeRevoked, message]);

  useEffect(() => {
    void loadOrgTree();
    void loadCandidates();
  }, [loadOrgTree]); // initial load only; explicit search reloads candidates

  useEffect(() => {
    void loadGrants();
  }, [loadGrants]);

  const defaultScopeRow = useCallback((): ScopeDraftRow => {
    const defaultWard = grantable.wards[0]?.id;
    const defaultDept = grantable.departments[0]?.id;
    const defaultCampus = grantable.campuses[0]?.id;
    if (defaultWard) {
      return {
        key: crypto.randomUUID(),
        scope_level: "ward",
        scope_id: defaultWard,
        access_mode: "write",
        allow_cross_ward_copy: false,
      };
    }
    if (defaultDept) {
      return {
        key: crypto.randomUUID(),
        scope_level: "department",
        scope_id: defaultDept,
        access_mode: "write",
        allow_cross_ward_copy: false,
      };
    }
    return {
      key: crypto.randomUUID(),
      scope_level: "campus",
      scope_id: defaultCampus,
      access_mode: "write",
      allow_cross_ward_copy: false,
    };
  }, [grantable]);

  const openGrantModal = (candidate: SpecialistCandidate) => {
    setGrantTarget(candidate);
    setGrantError(null);
    setScopeRows([defaultScopeRow()]);
  };

  const optionsForLevel = (level: GrantableScopeLevel) => {
    if (level === "campus") {
      return grantable.campuses.map((c) => ({ value: c.id, label: `${c.name}（${c.code}）` }));
    }
    if (level === "department") {
      return grantable.departments.map((d) => ({ value: d.id, label: `${d.name}（${d.code}）` }));
    }
    return grantable.wards.map((w) => ({ value: w.id, label: `${w.name}（${w.code}）` }));
  };

  const updateScopeRow = (key: string, patch: Partial<ScopeDraftRow>) => {
    setScopeRows((prev) =>
      prev.map((row) => {
        if (row.key !== key) return row;
        const next = { ...row, ...patch };
        if (patch.scope_level && patch.scope_level !== row.scope_level) {
          const nextOptions = optionsForLevel(patch.scope_level);
          next.scope_id = nextOptions[0]?.value;
        }
        return next;
      }),
    );
  };

  const handleGrantSubmit = async () => {
    if (!grantTarget) return;
    setGrantError(null);

    if (scopeRows.length === 0) {
      setGrantError("请至少配置一条组织授权范围");
      return;
    }

    const items: SpecialistScopeItem[] = [];
    for (const row of scopeRows) {
      if (!row.scope_id) {
        setGrantError("请为每条授权选择具体的组织范围");
        return;
      }
      items.push({
        scope_level: row.scope_level,
        scope_id: row.scope_id,
        access_mode: row.access_mode,
        allow_cross_ward_copy: row.allow_cross_ward_copy,
      });
    }

    if (hasDuplicateScope(items)) {
      setGrantError("授权范围存在重复项，请去重后再提交");
      return;
    }

    setGrantSubmitting(true);
    try {
      const res = await api.post<SpecialistGrantCreateResponse>("/admin/specialist-grants", {
        user_id: grantTarget.user_id,
        scopes: items,
      });
      const roleLabel = ROLE_TEXT[res.role] ?? res.role;
      const summary = `已为 ${grantTarget.name} 授予 ${res.grants.length} 项排班专员范围，当前角色：${roleLabel}`;
      message.success(summary);
      setLastActionBanner(summary);
      setGrantTarget(null);
      await Promise.all([loadGrants(), loadCandidates()]);
    } catch (err) {
      const text = errorText(err);
      setGrantError(text);
    } finally {
      setGrantSubmitting(false);
    }
  };

  const handleRevoke = async (grant: SpecialistGrant) => {
    setRevokingId(grant.id);
    try {
      const res = await api.post<SpecialistRevokeResponse>(
        `/admin/specialist-grants/${grant.id}/revoke`,
        {},
      );
      const roleLabel = ROLE_TEXT[res.role] ?? res.role;
      const summary = res.demoted
        ? `已撤销授权，该用户已无剩余专员范围并自动降级为「${roleLabel}」`
        : `已撤销授权，该用户当前角色仍为「${roleLabel}」`;
      message.success(summary);
      setLastActionBanner(summary);
      await Promise.all([loadGrants(), loadCandidates()]);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setRevokingId(null);
    }
  };

  const resetFilters = () => {
    setJobTitle("");
    setEmployeeNo("");
    setCampusId(undefined);
    setDepartmentId(undefined);
    setWardId(undefined);
    void loadCandidates({
      jobTitle: "",
      employeeNo: "",
      campusId: undefined,
      departmentId: undefined,
      wardId: undefined,
    });
  };

  return (
    <div data-testid="specialist-auth-tab">
      {lastActionBanner && (
        <Alert
          type="success"
          showIcon
          closable
          onClose={() => setLastActionBanner(null)}
          className="mb"
          data-testid="specialist-last-action-alert"
          title={lastActionBanner}
        />
      )}

      <Card size="small" title="排班专员候选人遴选" className="mb">
        <div className="staff-filter-bar">
          <Input
            className="staff-filter-control"
            placeholder="职称关键字"
            value={jobTitle}
            onChange={(e) => setJobTitle(e.target.value)}
            allowClear
            aria-label="按职称筛选"
            data-testid="specialist-filter-job-title"
          />
          <Input
            className="staff-filter-control"
            placeholder="工号（精确匹配）"
            value={employeeNo}
            onChange={(e) => setEmployeeNo(e.target.value)}
            allowClear
            aria-label="按工号筛选"
            data-testid="specialist-filter-employee-no"
          />
          <Select
            className="staff-filter-control specialist-filter-campus"
            placeholder="全部院区"
            allowClear
            value={campusId}
            onChange={setCampusId}
            options={flatOrg.campuses.map((c) => ({ value: c.id, label: `${c.name}（${c.code}）` }))}
            aria-label="按院区筛选"
          />
          <Select
            className="staff-filter-control specialist-filter-department"
            placeholder="全部大科"
            allowClear
            value={departmentId}
            onChange={setDepartmentId}
            options={flatOrg.departments.map((d) => ({ value: d.id, label: `${d.name}（${d.code}）` }))}
            aria-label="按大科筛选"
          />
          <Select
            className="staff-filter-control specialist-filter-ward"
            placeholder="全部病区"
            allowClear
            value={wardId}
            onChange={setWardId}
            options={flatOrg.wards.map((w) => ({ value: w.id, label: `${w.name}（${w.code}）` }))}
            aria-label="按病区筛选"
          />
          <Space>
            <Button
              type="primary"
              icon={<SearchOutlined />}
              loading={candidatesLoading}
              onClick={() => void loadCandidates()}
              data-testid="specialist-filter-search"
            >
              筛选
            </Button>
            <Button onClick={resetFilters} data-testid="specialist-filter-reset">
              重置
            </Button>
          </Space>
        </div>

        <Table<SpecialistCandidate>
          size="small"
          rowKey="user_id"
          loading={candidatesLoading}
          scroll={{ x: true }}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          dataSource={candidates}
          data-testid="specialist-candidates-table"
          columns={[
            { title: "姓名", dataIndex: "name", width: 120 },
            { title: "工号", render: (_, c) => c.employee_no || "—", width: 110 },
            { title: "职称", render: (_, c) => c.job_title || "—", width: 110 },
            {
              title: "当前角色",
              width: 110,
              render: (_, c) => (
                <Tag color={c.role === "scheduler_specialist" ? "blue" : "default"}>
                  {ROLE_TEXT[c.role] ?? c.role}
                </Tag>
              ),
            },
            {
              title: "所属病区",
              render: (_, c) =>
                c.ward_id ? formatScopeLabel("ward", c.ward_id, flatOrg.scopeLabelMap) : "—",
            },
            {
              title: "当前有效范围",
              width: 120,
              render: (_, c) => `${c.current_scopes.length} 项`,
            },
            {
              title: "操作",
              width: 130,
              render: (_, c) => (
                <Button
                  size="small"
                  type="primary"
                  onClick={() => openGrantModal(c)}
                  data-testid={`specialist-grant-open-${c.user_id}`}
                >
                  授予专员权限
                </Button>
              ),
            },
          ]}
        />
      </Card>

      <Card
        size="small"
        title="排班专员授权台账"
        extra={
          <Space wrap>
            <span className="staff-count-caption">显示已撤销</span>
            <Switch
              size="small"
              checked={includeRevoked}
              onChange={setIncludeRevoked}
              aria-label="显示已撤销授权"
              data-testid="specialist-include-revoked"
            />
            <Button
              size="small"
              icon={<ReloadOutlined />}
              loading={grantsLoading}
              onClick={() => void loadGrants()}
            >
              刷新
            </Button>
          </Space>
        }
      >
        <Table<SpecialistGrant>
          size="small"
          rowKey="id"
          loading={grantsLoading}
          scroll={{ x: true }}
          pagination={{ pageSize: 20, hideOnSinglePage: true }}
          dataSource={grants}
          data-testid="specialist-grants-table"
          columns={[
            {
              title: "被授权人",
              render: (_, g) => (
                <span>
                  {g.user_display_name ?? g.user_id}
                  {g.employee_no ? `（${g.employee_no}）` : ""}
                </span>
              ),
            },
            {
              title: "当前角色",
              width: 110,
              render: (_, g) =>
                g.user_role ? (
                  <Tag color={g.user_role === "scheduler_specialist" ? "blue" : "default"}>
                    {ROLE_TEXT[g.user_role] ?? g.user_role}
                  </Tag>
                ) : (
                  "—"
                ),
            },
            {
              title: "组织层级",
              width: 90,
              render: (_, g) => <Tag>{SCOPE_LEVEL_TEXT[g.scope_level] ?? g.scope_level}</Tag>,
            },
            {
              title: "组织范围",
              render: (_, g) => formatScopeLabel(g.scope_level, g.scope_id, flatOrg.scopeLabelMap),
            },
            {
              title: "访问模式",
              width: 85,
              render: (_, g) => (
                <Tag color={g.access_mode === "write" ? "geekblue" : "default"}>
                  {ACCESS_MODE_TEXT[g.access_mode] ?? g.access_mode}
                </Tag>
              ),
            },
            {
              title: "跨区复制",
              width: 90,
              render: (_, g) => (g.allow_cross_ward_copy ? <Tag color="green">允许</Tag> : "不允许"),
            },
            {
              title: "状态",
              width: 90,
              render: (_, g) =>
                g.revoked_at ? <Tag color="default">已撤销</Tag> : <Tag color="success">有效</Tag>,
            },
            {
              title: "授权时间",
              width: 155,
              render: (_, g) => g.granted_at.slice(0, 19).replace("T", " "),
            },
            {
              title: "操作",
              width: 100,
              render: (_, g) =>
                g.revoked_at ? (
                  <span className="staff-count-caption">已撤销</span>
                ) : (
                  <Popconfirm
                    title="确认撤销该排班专员授权？"
                    description="若被授权人不再拥有任何有效专员范围且原为护士，将自动降级为护士。"
                    okText="确认撤销"
                    cancelText="取消"
                    onConfirm={() => void handleRevoke(g)}
                  >
                    <Button
                      size="small"
                      danger
                      loading={revokingId === g.id}
                      data-testid={`specialist-revoke-btn-${g.id}`}
                    >
                      撤销授权
                    </Button>
                  </Popconfirm>
                ),
            },
          ]}
        />
      </Card>

      <Modal
        open={Boolean(grantTarget)}
        title={grantTarget ? `授予排班专员权限：${grantTarget.name}` : "授予排班专员权限"}
        onCancel={() => setGrantTarget(null)}
        onOk={() => void handleGrantSubmit()}
        okText="确认授权"
        cancelText="取消"
        confirmLoading={grantSubmitting}
        width={740}
        destroyOnHidden
        okButtonProps={{ "data-testid": "specialist-grant-submit" } as Record<string, string>}
      >
        <div data-testid="specialist-grant-modal">
          {grantTarget && (
            <Alert
              type="info"
              showIcon
              className="mb"
              title={`候选人：${grantTarget.name}${grantTarget.employee_no ? `（工号 ${grantTarget.employee_no}）` : ""} · 当前角色：${ROLE_TEXT[grantTarget.role] ?? grantTarget.role}`}
              description="当前支持配置院区、大科、病区级范围（全院 tenant 级新增授权将在 S43 补齐）。护士获授范围后将自动升级为排班专员。"
            />
          )}

          {grantError && (
            <Alert
              type="error"
              showIcon
              className="mb"
              data-testid="specialist-grant-error"
              title={grantError}
            />
          )}

          <div className="staff-pregnancy-record-head">
            <strong>授权范围列表（{scopeRows.length} / 50）</strong>
            <Button
              type="dashed"
              size="small"
              icon={<PlusOutlined />}
              disabled={scopeRows.length >= 50}
              onClick={() => setScopeRows((prev) => [...prev, defaultScopeRow()])}
              data-testid="specialist-add-scope-btn"
            >
              添加范围
            </Button>
          </div>

          {scopeRows.map((row, idx) => (
            <div key={row.key} className="staff-scope-row" data-testid={`specialist-scope-row-${idx}`}>
              <Select
                className={`specialist-scope-level-${idx}`}
                value={row.scope_level}
                options={SCOPE_LEVEL_OPTIONS}
                onChange={(val: GrantableScopeLevel) => updateScopeRow(row.key, { scope_level: val })}
                aria-label={`第${idx + 1}条组织层级`}
              />
              <Select
                className={`specialist-scope-target-${idx}`}
                placeholder="选择组织范围"
                value={row.scope_id}
                options={optionsForLevel(row.scope_level)}
                onChange={(val: string) => updateScopeRow(row.key, { scope_id: val })}
                aria-label={`第${idx + 1}条组织范围`}
              />
              <Select
                className={`specialist-scope-mode-${idx}`}
                value={row.access_mode}
                options={ACCESS_MODE_OPTIONS}
                onChange={(val: AccessMode) => updateScopeRow(row.key, { access_mode: val })}
                aria-label={`第${idx + 1}条访问模式`}
              />
              <Checkbox
                checked={row.allow_cross_ward_copy}
                onChange={(e) =>
                  updateScopeRow(row.key, { allow_cross_ward_copy: e.target.checked })
                }
                data-testid={`specialist-scope-copy-${idx}`}
              >
                跨区复制
              </Checkbox>
              <Button
                type="text"
                danger
                icon={<MinusCircleOutlined />}
                disabled={scopeRows.length <= 1}
                aria-label={`删除第${idx + 1}条范围`}
                onClick={() => setScopeRows((prev) => prev.filter((item) => item.key !== row.key))}
              />
            </div>
          ))}
        </div>
      </Modal>
    </div>
  );
}
