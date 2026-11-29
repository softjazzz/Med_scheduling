// S36 T5 (AC-07): Tiered on-call configuration, scheduling & event ledger page (#/oncall).

import { Alert, Card, Segmented, Select, Space, Tabs, Typography } from "antd";
import dayjs, { type Dayjs } from "dayjs";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api/client";
import type {
  OncallDefinition,
  OncallEvent,
  OncallEventStatus,
  OncallScheduleEntry,
  OncallScopeLevel,
  OncallTier,
  Staff,
} from "../api/types";
import { OncallDefinitionsTab, type ScopeStaffOption } from "../components/OncallDefinitionsTab";
import { OncallEventsTab } from "../components/OncallEventsTab";
import { OncallSchedulesTab } from "../components/OncallSchedulesTab";
import { useSession } from "../context";
import { ONCALL_TIER_TEXT } from "../labels";

const TIER_TO_LEVEL: Record<OncallTier, OncallScopeLevel> = {
  standby: "ward",
  oncall_tier2: "department",
  oncall_tier3: "campus",
};

interface ScopeOption {
  value: string;
  label: string;
}

export function OncallLedger() {
  const session = useSession();
  const role = session.me.role;
  const isNurse = role === "nurse";
  const scopes = session.me.scopes;

  const { wardOptions, deptOptions, campusOptions } = useMemo(() => {
    const wList: ScopeOption[] = [];
    const dMap = new Map<string, string>();
    const cMap = new Map<string, string>();
    for (const w of session.me.wards) {
      wList.push({ value: w.id, label: w.name });
      if (w.department_id && !dMap.has(w.department_id)) {
        dMap.set(w.department_id, w.department_name ?? w.department_code ?? w.department_id);
      }
      if (w.campus_id && !cMap.has(w.campus_id)) {
        cMap.set(w.campus_id, w.sites[0]?.name ?? `院区 ${w.campus_id.slice(0, 6)}`);
      }
    }
    return {
      wardOptions: wList,
      deptOptions: [...dMap.entries()].map(([value, label]) => ({ value, label })),
      campusOptions: [...cMap.entries()].map(([value, label]) => ({ value, label })),
    };
  }, [session.me.wards]);

  const availableTiers = useMemo<OncallTier[]>(() => {
    if (role === "nursing_dept") {
      const tiers: OncallTier[] = ["standby"];
      if (deptOptions.length > 0) tiers.push("oncall_tier2");
      if (campusOptions.length > 0) tiers.push("oncall_tier3");
      return tiers;
    }
    if (role === "dept_head_nurse") {
      return deptOptions.length > 0 ? ["standby", "oncall_tier2"] : ["standby"];
    }
    return ["standby"];
  }, [role, deptOptions.length, campusOptions.length]);

  const defaultTier: OncallTier = useMemo(() => {
    if (role === "nursing_dept" && campusOptions.length > 0) return "oncall_tier3";
    if (role === "dept_head_nurse" && deptOptions.length > 0) return "oncall_tier2";
    return "standby";
  }, [role, campusOptions.length, deptOptions.length]);

  const [tier, setTier] = useState<OncallTier>(defaultTier);
  const [activeTab, setActiveTab] = useState<string>(isNurse ? "events" : "definitions");
  const [includeInactive, setIncludeInactive] = useState(false);
  const [statusFilter, setStatusFilter] = useState<OncallEventStatus | undefined>(undefined);
  const [dateRange, setDateRange] = useState<[Dayjs, Dayjs]>(() => [
    dayjs(),
    dayjs().add(6, "day"),
  ]);

  useEffect(() => {
    if (!availableTiers.includes(tier)) {
      setTier(defaultTier);
    }
  }, [availableTiers, defaultTier, tier]);

  const scopeLevel = TIER_TO_LEVEL[tier];
  const scopeOptions =
    scopeLevel === "ward" ? wardOptions : scopeLevel === "department" ? deptOptions : campusOptions;

  const [selectedScopeId, setSelectedScopeId] = useState<string | null>(null);
  const effectiveScopeId = useMemo(() => {
    if (selectedScopeId && scopeOptions.some((o) => o.value === selectedScopeId)) {
      return selectedScopeId;
    }
    if (scopeLevel === "ward") return session.ward.id;
    return scopeOptions[0]?.value ?? null;
  }, [selectedScopeId, scopeOptions, scopeLevel, session.ward.id]);

  const effectiveScopeName =
    scopeOptions.find((o) => o.value === effectiveScopeId)?.label ?? effectiveScopeId ?? "未选择";

  const canManage = useMemo(() => {
    if (isNurse || !effectiveScopeId) return false;
    if (!scopes) return role === "head_nurse" && scopeLevel === "ward";
    if (scopeLevel === "ward") {
      return (
        ["head_nurse", "scheduler_specialist", "dept_head_nurse", "nursing_dept"].includes(role) &&
        scopes.write_ward_ids.includes(effectiveScopeId)
      );
    }
    if (scopeLevel === "department") {
      return (
        ["dept_head_nurse", "nursing_dept"].includes(role) &&
        scopes.write_department_ids.includes(effectiveScopeId)
      );
    }
    return role === "nursing_dept" && scopes.write_campus_ids.includes(effectiveScopeId);
  }, [isNurse, effectiveScopeId, scopes, role, scopeLevel]);

  const [definitions, setDefinitions] = useState<OncallDefinition[]>([]);
  const [schedules, setSchedules] = useState<OncallScheduleEntry[]>([]);
  const [events, setEvents] = useState<OncallEvent[]>([]);
  const [candidateStaff, setCandidateStaff] = useState<ScopeStaffOption[]>([]);
  const [loadingDefs, setLoadingDefs] = useState(false);
  const [loadingScheds, setLoadingScheds] = useState(false);
  const [loadingEvents, setLoadingEvents] = useState(false);

  // P2-03: Per-loader request sequence guards + active scope key ref prevent slow stale
  // scope/tier responses or unmounted-tab post-write callbacks from overwriting newer selections.
  const defsSeqRef = useRef(0);
  const schedsSeqRef = useRef(0);
  const eventsSeqRef = useRef(0);
  const staffSeqRef = useRef(0);
  const scopeResetKey = `${tier}:${scopeLevel}:${effectiveScopeId ?? ""}`;
  const activeScopeKeyRef = useRef(scopeResetKey);
  activeScopeKeyRef.current = scopeResetKey;

  // Immediately clear stale lists and invalidate in-flight requests when scope/tier changes
  useEffect(() => {
    defsSeqRef.current += 1;
    schedsSeqRef.current += 1;
    eventsSeqRef.current += 1;
    staffSeqRef.current += 1;
    setDefinitions([]);
    setSchedules([]);
    setEvents([]);
    setCandidateStaff([]);
  }, [scopeResetKey]);

  const loadDefinitions = useCallback(async () => {
    const originScopeKey = scopeResetKey;
    if (originScopeKey !== activeScopeKeyRef.current) return;
    const seq = ++defsSeqRef.current;
    if (isNurse || !effectiveScopeId) {
      setDefinitions([]);
      setLoadingDefs(false);
      return;
    }
    setLoadingDefs(true);
    try {
      const params = new URLSearchParams({
        tier,
        scope_level: scopeLevel,
        scope_id: effectiveScopeId,
        include_inactive: String(includeInactive),
      });
      const rows = await api.get<OncallDefinition[]>(`/oncall/definitions?${params.toString()}`);
      if (seq !== defsSeqRef.current || originScopeKey !== activeScopeKeyRef.current) return;
      setDefinitions(rows);
    } catch {
      if (seq !== defsSeqRef.current || originScopeKey !== activeScopeKeyRef.current) return;
      setDefinitions([]);
    } finally {
      if (seq === defsSeqRef.current && originScopeKey === activeScopeKeyRef.current) {
        setLoadingDefs(false);
      }
    }
  }, [isNurse, effectiveScopeId, tier, scopeLevel, includeInactive, scopeResetKey]);

  const loadSchedules = useCallback(async () => {
    const originScopeKey = scopeResetKey;
    if (originScopeKey !== activeScopeKeyRef.current) return;
    const seq = ++schedsSeqRef.current;
    if (isNurse || !effectiveScopeId) {
      setSchedules([]);
      setLoadingScheds(false);
      return;
    }
    setLoadingScheds(true);
    try {
      const params = new URLSearchParams({
        tier,
        scope_level: scopeLevel,
        scope_id: effectiveScopeId,
        date_from: dateRange[0].format("YYYY-MM-DD"),
        date_to: dateRange[1].format("YYYY-MM-DD"),
      });
      const rows = await api.get<OncallScheduleEntry[]>(`/oncall/schedules?${params.toString()}`);
      if (seq !== schedsSeqRef.current || originScopeKey !== activeScopeKeyRef.current) return;
      setSchedules(rows);
    } catch {
      if (seq !== schedsSeqRef.current || originScopeKey !== activeScopeKeyRef.current) return;
      setSchedules([]);
    } finally {
      if (seq === schedsSeqRef.current && originScopeKey === activeScopeKeyRef.current) {
        setLoadingScheds(false);
      }
    }
  }, [isNurse, effectiveScopeId, tier, scopeLevel, dateRange, scopeResetKey]);

  const loadEvents = useCallback(async () => {
    const originScopeKey = scopeResetKey;
    if (originScopeKey !== activeScopeKeyRef.current) return;
    const seq = ++eventsSeqRef.current;
    setLoadingEvents(true);
    try {
      const params = new URLSearchParams();
      if (isNurse) {
        params.set("mine_only", "true");
      } else if (effectiveScopeId) {
        params.set("tier", tier);
        params.set("scope_level", scopeLevel);
        params.set("scope_id", effectiveScopeId);
      }
      if (statusFilter) params.set("status", statusFilter);
      const rows = await api.get<OncallEvent[]>(`/oncall/events?${params.toString()}`);
      if (seq !== eventsSeqRef.current || originScopeKey !== activeScopeKeyRef.current) return;
      setEvents(rows);
    } catch {
      if (seq !== eventsSeqRef.current || originScopeKey !== activeScopeKeyRef.current) return;
      setEvents([]);
    } finally {
      if (seq === eventsSeqRef.current && originScopeKey === activeScopeKeyRef.current) {
        setLoadingEvents(false);
      }
    }
  }, [isNurse, effectiveScopeId, tier, scopeLevel, statusFilter, scopeResetKey]);

  const loadCandidateStaff = useCallback(async () => {
    const originScopeKey = scopeResetKey;
    if (originScopeKey !== activeScopeKeyRef.current) return;
    const seq = ++staffSeqRef.current;
    if (isNurse || !effectiveScopeId) {
      setCandidateStaff([]);
      return;
    }
    const matchingWards = session.me.wards.filter((w) => {
      if (scopeLevel === "ward") return w.id === effectiveScopeId;
      if (scopeLevel === "department") return w.department_id === effectiveScopeId;
      return w.campus_id === effectiveScopeId;
    });
    const results: ScopeStaffOption[] = [];
    await Promise.all(
      matchingWards.map(async (w) => {
        try {
          const list = await api.get<Staff[]>(`/wards/${w.id}/staff`);
          for (const st of list) {
            if (!st.archived) {
              results.push({ staff: st, wardId: w.id, wardName: w.name });
            }
          }
        } catch {
          // Skip wards where staff cannot be loaded
        }
      }),
    );
    if (seq !== staffSeqRef.current || originScopeKey !== activeScopeKeyRef.current) return;
    results.sort((a, b) => a.staff.code.localeCompare(b.staff.code));
    setCandidateStaff(results);
  }, [isNurse, effectiveScopeId, scopeLevel, session.me.wards, scopeResetKey]);

  useEffect(() => {
    void loadDefinitions();
    void loadSchedules();
    void loadEvents();
    void loadCandidateStaff();
  }, [loadDefinitions, loadSchedules, loadEvents, loadCandidateStaff]);

  const publishedSchedules = useMemo(
    () => schedules.filter((s) => s.status === "published"),
    [schedules],
  );

  return (
    <div className="page" data-testid="oncall-ledger-page">
      <Alert
        type="info"
        showIcon
        className="mb"
        data-testid="oncall-policy-banner"
        title="仅记录实到分钟，整段听班不计出勤"
        description="路线 A 业务口径：备班、二值、三值听班时段本身不计入出勤工时；仅在发生呼叫、签到到岗并完成交接后，按“到岗→交接”精确记录实到分钟数，跨午夜事件仍归属原听班归属日。"
      />

      {!isNurse && (
        <Card size="small" className="mb">
          <Space wrap size={12} align="center">
            <Typography.Text strong>听班级别：</Typography.Text>
            <Segmented
              value={tier}
              onChange={(val) => {
                setTier(val as OncallTier);
                setSelectedScopeId(null);
              }}
              options={availableTiers.map((t) => ({
                value: t,
                label: ONCALL_TIER_TEXT[t],
              }))}
              data-testid="oncall-tier-select"
            />
            <Typography.Text strong>组织范围：</Typography.Text>
            <Select
              style={{ minWidth: 200 }}
              value={effectiveScopeId ?? undefined}
              onChange={(id) => setSelectedScopeId(id)}
              options={scopeOptions}
              placeholder="选择组织范围"
              aria-label="听班组织范围"
              data-testid="oncall-scope-select"
            />
          </Space>
        </Card>
      )}

      <Card size="small">
        {isNurse ? (
          <OncallEventsTab
            tier={tier}
            scopeLevel={scopeLevel}
            scopeId={effectiveScopeId}
            canManage={false}
            isNurse={true}
            myStaffId={session.me.staff_id ?? null}
            publishedSchedules={[]}
            events={events}
            loading={loadingEvents}
            statusFilter={statusFilter}
            onStatusFilterChange={setStatusFilter}
            onReload={loadEvents}
          />
        ) : (
          <Tabs
            activeKey={activeTab}
            onChange={setActiveTab}
            items={[
              {
                key: "definitions",
                label: "配置与轮转",
                children: (
                  <OncallDefinitionsTab
                    key={`defs:${scopeResetKey}`}
                    tier={tier}
                    scopeLevel={scopeLevel}
                    scopeId={effectiveScopeId}
                    scopeName={effectiveScopeName}
                    canManage={canManage}
                    definitions={definitions}
                    loading={loadingDefs}
                    includeInactive={includeInactive}
                    onIncludeInactiveChange={setIncludeInactive}
                    candidateStaff={candidateStaff}
                    onReload={loadDefinitions}
                  />
                ),
              },
              {
                key: "schedules",
                label: "分级排班与发布",
                children: (
                  <OncallSchedulesTab
                    key={`scheds:${scopeResetKey}`}
                    tier={tier}
                    scopeLevel={scopeLevel}
                    scopeId={effectiveScopeId}
                    canManage={canManage}
                    definitions={definitions}
                    schedules={schedules}
                    loading={loadingScheds}
                    dateRange={dateRange}
                    onDateRangeChange={setDateRange}
                    candidateStaff={candidateStaff}
                    onReload={loadSchedules}
                  />
                ),
              },
              {
                key: "events",
                label: "呼叫与事件台账",
                children: (
                  <OncallEventsTab
                    key={`events:${scopeResetKey}`}
                    tier={tier}
                    scopeLevel={scopeLevel}
                    scopeId={effectiveScopeId}
                    canManage={canManage}
                    isNurse={false}
                    myStaffId={session.me.staff_id ?? null}
                    publishedSchedules={publishedSchedules}
                    events={events}
                    loading={loadingEvents}
                    statusFilter={statusFilter}
                    onStatusFilterChange={setStatusFilter}
                    onReload={async () => {
                      await Promise.all([loadSchedules(), loadEvents()]);
                    }}
                  />
                ),
              },
            ]}
          />
        )}
      </Card>
    </div>
  );
}
