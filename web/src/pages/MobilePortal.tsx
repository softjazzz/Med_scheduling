// 390px Mobile H5 portal (#/mobile): masked roster view, nurse self-service,
// head-nurse draft edit & approval submit (publish button strictly hidden) (S35 AC-07).

import {
  ArrowLeftOutlined,
  BellOutlined,
  CalendarOutlined,
  CheckOutlined,
  FormOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Badge,
  Button,
  Card,
  ConfigProvider,
  DatePicker,
  Empty,
  Form,
  Input,
  List,
  Radio,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api/client";
import type {
  BccNotification,
  BccNotificationsResponse,
  MobileRosterEntry,
  MobileRosterResponse,
  MyHoursCompSummaryResponse,
  OncallEvent,
  OpenShift,
  Period,
  PeriodRequest,
  RosterVersion,
  ShiftType,
  Staff,
} from "../api/types";
import { useSession, wardPath } from "../context";
import {
  BCC_EVENT_TYPE_TEXT,
  dayLabel,
  hours,
  ONCALL_EVENT_STATUS_TEXT,
  ONCALL_TIER_TEXT,
  OPEN_SHIFT_SLOT_TEXT,
  OPEN_SHIFT_STATUS_TEXT,
  ROLE_TEXT,
  WORKFLOW_STATUS_TEXT,
} from "../labels";
import { errorText, useLoad } from "../useLoad";

type MobileTab = "roster" | "actions" | "inbox";

interface BindValues {
  employee_no: string;
  name: string;
  binding_code?: string;
}

interface WishValues {
  range: [Dayjs, Dayjs];
  wish_mode: "prefer" | "avoid";
  wish_target: "work" | "rest" | "shifts";
  shift_codes?: string[];
}

// S40 AC-07: 44px touch targets, scoped to the H5 portal (desktop keeps its own control heights).
const TOUCH = { controlHeight: 44, controlHeightSM: 44 };
const TOUCH_THEME = {
  components: { Button: TOUCH, Input: TOUCH, Select: { ...TOUCH, optionHeight: 44 }, DatePicker: { controlHeight: 44 } },
};

export function MobilePortal() {
  return (
    <ConfigProvider theme={TOUCH_THEME}>
      <PortalContent />
    </ConfigProvider>
  );
}

function PortalContent() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const isNurse = session.me.role === "nurse";
  const myStaffId = session.me.staff_id ?? null;

  const [tab, setTab] = useState<MobileTab>("roster");
  const [rosterData, setRosterData] = useState<MobileRosterResponse | null>(null);
  const [rosterLoading, setRosterLoading] = useState(false);
  const [selectedDate, setSelectedDate] = useState<string | undefined>(undefined);

  const [openShifts, setOpenShifts] = useState<OpenShift[]>([]);
  const [requests, setRequests] = useState<PeriodRequest[]>([]);
  const [myOncallEvents, setMyOncallEvents] = useState<OncallEvent[]>([]);
  const [myHoursSummary, setMyHoursSummary] = useState<MyHoursCompSummaryResponse | null>(null);
  const [inbox, setInbox] = useState<BccNotificationsResponse>({ unread_count: 0, items: [] });

  const [busy, setBusy] = useState(false);
  const [draftStaff, setDraftStaff] = useState<string | undefined>(undefined);
  const [draftDate, setDraftDate] = useState<string | undefined>(undefined);
  const [draftShift, setDraftShift] = useState<string | undefined>(undefined);

  const [bindForm] = Form.useForm<BindValues>();
  const [wishForm] = Form.useForm<WishValues>();
  const wishTarget = Form.useWatch("wish_target", wishForm);

  const periodsQ = useLoad(() => api.get<Period[]>(`${base}/periods`), [base]);
  const staffQ = useLoad(
    () => (session.canWrite ? api.get<Staff[]>(`${base}/staff`) : Promise.resolve([])),
    [base, session.canWrite],
  );
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);

  const period = periodsQ.stale
    ? null
    : (periodsQ.data?.find((p) => p.id === session.periodId) ?? periodsQ.data?.[0] ?? null);
  const periodId = period?.id ?? null;

  // P2-03: Per-loader request sequence guards + active scope keys prevent stale slow
  // responses or post-write callbacks from overwriting newer period/ward/scope selections.
  const rosterSeqRef = useRef(0);
  const actionsSeqRef = useRef(0);
  const inboxSeqRef = useRef(0);
  const oncallSeqRef = useRef(0);
  const hoursSeqRef = useRef(0);

  const periodScopeKey = `${session.ward.id}:${periodId ?? ""}`;
  const periodScopeKeyRef = useRef(periodScopeKey);
  periodScopeKeyRef.current = periodScopeKey;
  const wardUserKey = `${session.ward.id}:${session.me.user.id}:${myStaffId ?? ""}`;
  const wardUserKeyRef = useRef(wardUserKey);
  wardUserKeyRef.current = wardUserKey;
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const isSamePeriodScope = (originKey: string) =>
    mountedRef.current && periodScopeKeyRef.current === originKey;
  const isSameWardUserScope = (originKey: string) =>
    mountedRef.current && wardUserKeyRef.current === originKey;

  // Immediately clear stale period-scoped data & edit controls on ward/period switch
  useEffect(() => {
    rosterSeqRef.current += 1;
    actionsSeqRef.current += 1;
    setRosterData(null);
    setOpenShifts([]);
    setRequests([]);
    setSelectedDate(undefined);
    setDraftStaff(undefined);
    setDraftDate(undefined);
    setDraftShift(undefined);
    wishForm.resetFields(["range", "shift_codes"]);
  }, [session.ward.id, periodId, wishForm]);

  const loadMobileRoster = useCallback(async () => {
    const seq = ++rosterSeqRef.current;
    if (!periodId) {
      setRosterData(null);
      setRosterLoading(false);
      return;
    }
    setRosterLoading(true);
    try {
      const data = await api.get<MobileRosterResponse>(
        `/mobile/wards/${session.ward.id}/periods/${periodId}/roster`,
      );
      if (seq !== rosterSeqRef.current) return;
      setRosterData(data);
    } catch (err) {
      if (seq !== rosterSeqRef.current) return;
      message.error(errorText(err));
    } finally {
      if (seq === rosterSeqRef.current) setRosterLoading(false);
    }
  }, [session.ward.id, periodId, message]);

  const loadActionsData = useCallback(async () => {
    const seq = ++actionsSeqRef.current;
    if (!periodId) {
      setOpenShifts([]);
      setRequests([]);
      return;
    }
    try {
      const [os, reqs] = await Promise.all([
        api.get<OpenShift[]>(`${base}/periods/${periodId}/open-shifts`),
        api.get<PeriodRequest[]>(`${base}/periods/${periodId}/requests`),
      ]);
      if (seq !== actionsSeqRef.current) return;
      setOpenShifts(os);
      setRequests(reqs);
    } catch {
      if (seq !== actionsSeqRef.current) return;
      // Ignore transient errors
    }
  }, [base, periodId]);

  const loadInbox = useCallback(async () => {
    const seq = ++inboxSeqRef.current;
    try {
      const data = await api.get<BccNotificationsResponse>("/notifications?limit=50");
      if (seq !== inboxSeqRef.current) return;
      setInbox(data);
    } catch {
      // Ignore transient errors
    }
  }, []);

  const loadMyOncallEvents = useCallback(async () => {
    const seq = ++oncallSeqRef.current;
    if (!isNurse || !myStaffId) {
      setMyOncallEvents([]);
      return;
    }
    try {
      const rows = await api.get<OncallEvent[]>("/oncall/events?mine_only=true");
      if (seq !== oncallSeqRef.current) return;
      setMyOncallEvents(rows);
    } catch {
      // Ignore transient errors
    }
  }, [isNurse, myStaffId]);

  const loadMyHoursSummary = useCallback(async () => {
    const seq = ++hoursSeqRef.current;
    if (!isNurse || !myStaffId) {
      setMyHoursSummary(null);
      return;
    }
    try {
      const m = period?.start_date?.slice(0, 7);
      const q = m ? `?month=${encodeURIComponent(m)}` : "";
      const data = await api.get<MyHoursCompSummaryResponse>(`/hours-payroll/my-summary${q}`);
      if (seq !== hoursSeqRef.current) return;
      setMyHoursSummary(data);
    } catch {
      // Ignore transient errors
    }
  }, [isNurse, myStaffId, period?.start_date]);

  useEffect(() => {
    void loadMobileRoster();
    void loadActionsData();
    void loadInbox();
    void loadMyOncallEvents();
    void loadMyHoursSummary();
  }, [loadMobileRoster, loadActionsData, loadInbox, loadMyOncallEvents, loadMyHoursSummary]);

  const availableDates = useMemo(() => {
    const set = new Set<string>();
    for (const item of rosterData?.ward_roster ?? []) set.add(item.date);
    return Array.from(set).sort();
  }, [rosterData]);

  const filteredWardRoster = useMemo(() => {
    const list = rosterData?.ward_roster ?? [];
    if (!selectedDate) return list.slice(0, 60);
    return list.filter((x) => x.date === selectedDate);
  }, [rosterData, selectedDate]);

  const myActiveWishes = useMemo(() => {
    if (!isNurse || !myStaffId) return [];
    return requests.filter((r) => r.kind === "wish" && !r.withdrawn && r.staff_id === myStaffId);
  }, [isNurse, myStaffId, requests]);

  const myActiveWishCount = myActiveWishes.length;

  const handleBind = async (v: BindValues) => {
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      const bindingCode = v.binding_code?.trim();
      await api.post("/me/bind-staff", {
        ward_id: session.ward.id,
        employee_no: v.employee_no.trim(),
        name: v.name.trim(),
        ...(bindingCode ? { binding_code: bindingCode } : {}),
      });
      message.success("实名绑定成功");
      await session.refreshMe();
      if (isSamePeriodScope(originPeriodKey)) {
        await loadMobileRoster();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleSubmitWish = async (v: WishValues) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/requests`, {
        kind: "wish",
        start_date: v.range[0].format("YYYY-MM-DD"),
        end_date: v.range[1].format("YYYY-MM-DD"),
        wish_mode: v.wish_mode,
        wish_target: v.wish_target,
        shift_codes: v.wish_target === "shifts" ? (v.shift_codes ?? []) : [],
      });
      message.success("意愿已提交");
      if (isSamePeriodScope(originPeriodKey)) {
        wishForm.resetFields(["range", "shift_codes"]);
        await loadActionsData();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleWithdrawWish = async (item: PeriodRequest) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/requests/${item.id}/withdraw`, {
        expected_version: item.version,
      });
      message.success("意愿已撤回");
      if (isSamePeriodScope(originPeriodKey)) {
        await loadActionsData();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleClaimOpenShift = async (item: OpenShift) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/open-shifts/${item.id}/claim`, {
        expected_version: item.version,
      });
      message.success("已认领，等待审批");
      if (isSamePeriodScope(originPeriodKey)) {
        await loadActionsData();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleSaveMobileDraft = async () => {
    if (!period || !draftStaff || !draftDate || !draftShift) {
      message.warning("请选择人员、日期与目标班次");
      return;
    }
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      const currentVer = period.roster_version;
      if (currentVer < 1) {
        message.warning("当前周期尚未生成班表");
        return;
      }
      const fullRoster = await api.get<RosterVersion>(
        `${base}/periods/${period.id}/rosters/${currentVer}`,
      );
      if (!isSamePeriodScope(originPeriodKey)) return;
      const dateIdx = fullRoster.dates.indexOf(draftDate);
      if (dateIdx < 0 || !fullRoster.cells[draftStaff]) {
        message.error("未找到目标班次格");
        return;
      }
      const nextCells: Record<string, string[]> = {};
      for (const [k, row] of Object.entries(fullRoster.cells)) {
        nextCells[k] = [...row];
      }
      const targetRow = nextCells[draftStaff];
      if (!targetRow) {
        message.error("未找到目标人员班次行");
        return;
      }
      targetRow[dateIdx] = draftShift;
      const saved = await api.post<{ version: number; hard_violations: number }>(
        `${base}/periods/${period.id}/rosters`,
        {
          expected_version: currentVer,
          cells: nextCells,
          locks: fullRoster.locks,
        },
      );
      message.success(`移动端草稿已保存为第 ${saved.version} 版`);
      if (isSamePeriodScope(originPeriodKey)) {
        await periodsQ.reload();
        if (isSamePeriodScope(originPeriodKey)) {
          await loadMobileRoster();
        }
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleMobileSubmitApproval = async () => {
    if (!period || period.roster_version < 1) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/approvals/submit`, {
        expected_version: period.roster_version,
        note: "移动端送审",
      });
      message.success("已从移动端送审，请在 PC 端完成最终发布");
      if (isSamePeriodScope(originPeriodKey)) {
        await periodsQ.reload();
        if (isSamePeriodScope(originPeriodKey)) {
          await loadMobileRoster();
        }
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const markRead = async (item: BccNotification) => {
    if (item.read_at) return;
    const originUserKey = wardUserKeyRef.current;
    try {
      await api.post(`/notifications/${item.id}/read`);
      if (isSameWardUserScope(originUserKey)) {
        await loadInbox();
      }
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const handleMobileOncallArrive = async (ev: OncallEvent) => {
    const originUserKey = wardUserKeyRef.current;
    setBusy(true);
    try {
      await api.post<OncallEvent>(`/oncall/events/${ev.id}/arrive`, {
        arrived_at: null,
        arrival_note: "移动端签到到岗",
        expected_version: ev.version,
      });
      message.success("听班签到到岗成功");
      if (isSameWardUserScope(originUserKey)) {
        await Promise.all([loadMyOncallEvents(), loadInbox()]);
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleMobileOncallHandover = async (ev: OncallEvent) => {
    const originUserKey = wardUserKeyRef.current;
    setBusy(true);
    try {
      const updated = await api.post<OncallEvent>(`/oncall/events/${ev.id}/handover`, {
        handed_over_at: null,
        handover_note: "移动端完成交接",
        expected_version: ev.version,
      });
      message.success(`交接完成，实到 ${updated.actual_on_duty_minutes ?? 0} 分钟`);
      if (isSameWardUserScope(originUserKey)) {
        await Promise.all([loadMyOncallEvents(), loadInbox()]);
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const activeStaff = (staffQ.data ?? []).filter((s) => !s.archived);
  const activeShifts = (shiftsQ.data ?? []).filter((s) => !s.archived);

  return (
    <div className="mobile-portal" data-testid="mobile-portal">
      <header className="mobile-header">
        <Button
          type="text"
          size="small"
          icon={<ArrowLeftOutlined />}
          className="mobile-header-btn"
          onClick={() => {
            window.location.hash = "#/workbench";
          }}
          data-testid="mobile-back-desktop"
        >
          桌面版
        </Button>
        <div className="mobile-header-title">
          <strong>{session.ward.name}</strong>
          <span>{ROLE_TEXT[session.me.role] ?? session.me.role} · 移动门户</span>
        </div>
        <Tag color="blue" style={{ marginInlineEnd: 0 }}>
          H5
        </Tag>
      </header>

      <main className="mobile-body">
        {!isNurse && session.canWrite && (
          <Alert
            type="info"
            showIcon
            className="mb"
            data-testid="mobile-pc-publish-banner"
            title="排班发布仅支持 PC 端操作"
            description="移动端支持查看脱敏班表、调整草稿并提交审批，最终发布请在 PC 工作台执行。"
          />
        )}

        <div className="mobile-period-bar">
          <Select
            className="full"
            value={period?.id}
            onChange={(id: string) => {
              session.setPeriodId(id);
              setSelectedDate(undefined);
            }}
            options={(periodsQ.data ?? []).map((p) => ({
              value: p.id,
              label: `${p.start_date} 至 ${p.end_date}`,
            }))}
            placeholder="选择排班周期"
            aria-label="移动门户排班周期"
          />
        </div>

        {!period ? (
          <Empty description="暂无排班周期" />
        ) : tab === "roster" ? (
          <div data-testid="mobile-tab-roster">
            {!isNurse && session.canWrite && (
              <Card
                size="small"
                title={
                  <Space size={6}>
                    <span>草稿快调与送审</span>
                    {period.workflow_status && (
                      <Tag color="geekblue">
                        {WORKFLOW_STATUS_TEXT[period.workflow_status] ?? period.workflow_status}
                      </Tag>
                    )}
                  </Space>
                }
                className="mb"
                data-testid="mobile-manager-draft-card"
              >
                <Space direction="vertical" className="full" size={8}>
                  <Select
                    className="full"
                    showSearch
                    optionFilterProp="label"
                    placeholder="选择人员"
                    value={draftStaff}
                    onChange={setDraftStaff}
                    options={activeStaff.map((s) => ({
                      value: s.code,
                      label: `${s.name}（${s.code}）`,
                    }))}
                    aria-label="草稿人员"
                  />
                  <Select
                    className="full"
                    placeholder="选择日期"
                    value={draftDate}
                    onChange={setDraftDate}
                    options={availableDates.map((d) => ({ value: d, label: d }))}
                    aria-label="草稿日期"
                  />
                  <Select
                    className="full"
                    placeholder="目标班次"
                    value={draftShift}
                    onChange={setDraftShift}
                    options={activeShifts.map((s) => ({
                      value: s.code,
                      label: `${s.display_name}（${s.code}）`,
                    }))}
                    aria-label="目标班次"
                  />
                  <Space wrap>
                    <Button
                      type="primary"
                      size="small"
                      loading={busy}
                      disabled={period.roster_version < 1}
                      onClick={() => void handleSaveMobileDraft()}
                      data-testid="mobile-save-draft"
                    >
                      保存草稿
                    </Button>
                    <Button
                      size="small"
                      loading={busy}
                      disabled={period.roster_version < 1}
                      onClick={() => void handleMobileSubmitApproval()}
                      data-testid="mobile-submit-approval"
                    >
                      提交审批
                    </Button>
                  </Space>
                </Space>
              </Card>
            )}

            {rosterLoading ? (
              <div style={{ textAlign: "center", padding: 24 }}>
                <Spin />
              </div>
            ) : !rosterData || (isNurse && !rosterData.published) ? (
              <Empty description="当前周期尚未发布正式班表" />
            ) : (
              <>
                {isNurse && (
                  <Card size="small" title="我的已发布班次" className="mb" data-testid="mobile-my-shifts">
                    {(rosterData.my_shifts ?? []).length === 0 ? (
                      <Typography.Text type="secondary">
                        {myStaffId ? "本周期暂无您的排班记录" : "完成实名绑定后可高亮查看本人班次"}
                      </Typography.Text>
                    ) : (
                      <List
                        size="small"
                        dataSource={rosterData.my_shifts}
                        renderItem={(item: MobileRosterEntry) => {
                          const dl = dayLabel(item.date);
                          return (
                            <List.Item style={{ padding: "6px 0" }}>
                              <Space size={6}>
                                <strong>
                                  {dl.day} 周{dl.weekday}
                                </strong>
                                <Tag color="blue">{item.shift_name}</Tag>
                                {item.slot !== "primary" && (
                                  <Tag>{OPEN_SHIFT_SLOT_TEXT[item.slot] ?? item.slot}</Tag>
                                )}
                              </Space>
                              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                                {hours(item.scheduled_minutes)}h
                              </Typography.Text>
                            </List.Item>
                          );
                        }}
                      />
                    )}
                  </Card>
                )}

                <Card
                  size="small"
                  title="病区班表（脱敏视图）"
                  data-testid="mobile-ward-roster"
                  extra={
                    <Select
                      size="small"
                      allowClear
                      placeholder="按日筛选"
                      style={{ width: 122 }}
                      value={selectedDate}
                      onChange={setSelectedDate}
                      options={availableDates.map((d) => ({ value: d, label: d }))}
                    />
                  }
                >
                  <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>
                    仅展示姓名、日期、班次与排班时长，不展示能级、工号、薪酬与管理备注。
                  </Typography.Paragraph>
                  <List
                    size="small"
                    dataSource={filteredWardRoster}
                    renderItem={(item: MobileRosterEntry) => (
                      <List.Item style={{ padding: "6px 0" }} data-testid="mobile-roster-row">
                        <div style={{ minWidth: 0 }}>
                          <strong>{item.staff_name}</strong>
                          <Typography.Text type="secondary" style={{ marginLeft: 6, fontSize: 12 }}>
                            {item.date}
                          </Typography.Text>
                        </div>
                        <Space size={4}>
                          <Tag color="geekblue">{item.shift_name}</Tag>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {hours(item.scheduled_minutes)}h
                          </Typography.Text>
                        </Space>
                      </List.Item>
                    )}
                  />
                </Card>
              </>
            )}
          </div>
        ) : tab === "actions" ? (
          <div data-testid="mobile-tab-actions">
            {isNurse && myStaffId && (
              <Card
                size="small"
                title={`本月工时与调休余额（${myHoursSummary?.month ?? "当月"}）`}
                className="mb"
                data-testid="mobile-hours-comp-card"
              >
                {!myHoursSummary ? (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    暂无本月个人工时与调休记录
                  </Typography.Text>
                ) : (
                  <Space direction="vertical" size={6} className="full">
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13 }}>
                      <span>计划 / 调整 / 实绩工时</span>
                      <strong>
                        {myHoursSummary.by_caliber.plan ?? 0} / {myHoursSummary.by_caliber.adjusted ?? 0} /{" "}
                        {myHoursSummary.by_caliber.actual ?? 0} 分
                      </strong>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13 }}>
                      <span>当前调休余额</span>
                      <strong>
                        {myHoursSummary.comp_balance_minutes} 分钟（{myHoursSummary.comp_balance_days.toFixed(2)} 天）
                      </strong>
                    </div>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      仅展示本人排班与实到工时及调休余额（脱敏视图）。
                    </Typography.Text>
                  </Space>
                )}
              </Card>
            )}

            {isNurse && myStaffId && (
              <Card
                size="small"
                title="我的听班与签到"
                className="mb"
                data-testid="mobile-oncall-card"
              >
                {myOncallEvents.length === 0 ? (
                  <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待处理的听班呼叫" />
                ) : (
                  <List
                    size="small"
                    dataSource={myOncallEvents}
                    renderItem={(ev) => (
                      <List.Item
                        style={{ display: "block", padding: "8px 0" }}
                        data-testid={`mobile-oncall-item-${ev.id}`}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 4 }}>
                          <Space size={4} wrap>
                            <Tag color="blue">{ONCALL_TIER_TEXT[ev.tier] ?? ev.tier}</Tag>
                            <strong>{ev.duty_date}</strong>
                            <Tag>{ev.shift_code}</Tag>
                          </Space>
                          <Tag
                            color={
                              ev.status === "handed_over"
                                ? "green"
                                : ev.status === "arrived"
                                  ? "processing"
                                  : ev.status === "called"
                                    ? "orange"
                                    : "default"
                            }
                          >
                            {ONCALL_EVENT_STATUS_TEXT[ev.status] ?? ev.status}
                          </Tag>
                        </div>
                        <Typography.Text type="secondary" style={{ display: "block", fontSize: 12, marginBottom: 6 }}>
                          呼叫：{ev.called_at.slice(0, 16).replace("T", " ")}
                          {ev.actual_on_duty_minutes !== null ? ` · 实到 ${ev.actual_on_duty_minutes} 分钟` : ""}
                        </Typography.Text>
                        {ev.status === "called" && (
                          <Button
                            size="small"
                            type="primary"
                            block
                            loading={busy}
                            onClick={() => void handleMobileOncallArrive(ev)}
                            data-testid="mobile-oncall-arrive-btn"
                          >
                            签到到岗
                          </Button>
                        )}
                        {ev.status === "arrived" && (
                          <Button
                            size="small"
                            type="primary"
                            block
                            loading={busy}
                            onClick={() => void handleMobileOncallHandover(ev)}
                            data-testid="mobile-oncall-handover-btn"
                          >
                            完成交接
                          </Button>
                        )}
                      </List.Item>
                    )}
                  />
                )}
              </Card>
            )}

            {isNurse && !myStaffId && (
              <Card size="small" title="实名绑定" className="mb" data-testid="mobile-bind-card">
                <Form form={bindForm} layout="vertical" onFinish={handleBind}>
                  <Form.Item name="employee_no" label="工号" rules={[{ required: true }]}>
                    <Input placeholder="请输入本病区工号" />
                  </Form.Item>
                  <Form.Item name="name" label="姓名" rules={[{ required: true }]}>
                    <Input placeholder="请输入姓名" />
                  </Form.Item>
                  <Form.Item name="binding_code" label="一次性绑定码（院方发放，选填）">
                    <Input
                      placeholder="如院方已发放一次性绑定码请输入"
                      data-testid="mobile-bind-code-input"
                    />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" block loading={busy}>
                    确认绑定
                  </Button>
                </Form>
              </Card>
            )}

            {isNurse && myStaffId && (
              <Card
                size="small"
                title={
                  <Space size={6} wrap>
                    <span>提交意愿</span>
                    <Tag
                      color={myActiveWishCount >= 5 ? "red" : "blue"}
                      data-testid="mobile-wish-quota"
                    >
                      已用 {myActiveWishCount}/5 条
                    </Tag>
                    {period.preference_locked && <Tag color="orange">已过截止时间</Tag>}
                  </Space>
                }
                className="mb"
                data-testid="mobile-wish-card"
              >
                <Form
                  form={wishForm}
                  layout="vertical"
                  initialValues={{ wish_mode: "avoid", wish_target: "work" }}
                  onFinish={handleSubmitWish}
                >
                  <Form.Item name="range" label="日期范围" rules={[{ required: true }]}>
                    <DatePicker.RangePicker className="full" classNames={{ popup: { root: "mobile-range-popup" } }} />
                  </Form.Item>
                  <Form.Item name="wish_mode" label="偏好">
                    <Radio.Group
                      options={[
                        { value: "avoid", label: "不希望" },
                        { value: "prefer", label: "希望" },
                      ]}
                    />
                  </Form.Item>
                  <Form.Item name="wish_target" label="对象">
                    <Select
                      options={[
                        { value: "work", label: "上班" },
                        { value: "rest", label: "休息" },
                        { value: "shifts", label: "指定班次" },
                      ]}
                    />
                  </Form.Item>
                  {wishTarget === "shifts" && (
                    <Form.Item name="shift_codes" label="班次" rules={[{ required: true }]}>
                      <Select
                        mode="multiple"
                        options={activeShifts.map((s) => ({
                          value: s.code,
                          label: s.display_name,
                        }))}
                      />
                    </Form.Item>
                  )}
                  <Button
                    type="primary"
                    htmlType="submit"
                    block
                    loading={busy}
                    disabled={Boolean(period.preference_locked)}
                    data-testid="mobile-wish-submit"
                  >
                    提交意愿
                  </Button>
                </Form>

                <div style={{ marginTop: 12 }} data-testid="mobile-my-wishes">
                  <Typography.Text strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>
                    我已提交的意愿（{myActiveWishes.length}）
                  </Typography.Text>
                  {myActiveWishes.length === 0 ? (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      本周期暂未提交意愿
                    </Typography.Text>
                  ) : (
                    <List
                      size="small"
                      dataSource={myActiveWishes}
                      renderItem={(item: PeriodRequest) => {
                        const targetText =
                          item.wish_target === "shifts"
                            ? item.shift_codes.join("、")
                            : item.wish_target === "rest"
                              ? "休息"
                              : "上班";
                        const dateText =
                          item.start_date === item.end_date
                            ? item.start_date
                            : `${item.start_date} 至 ${item.end_date}`;
                        return (
                          <List.Item
                            style={{ padding: "6px 0", gap: 8 }}
                            data-testid="mobile-wish-item"
                            actions={[
                              <Button
                                key="withdraw"
                                size="small"
                                danger
                                loading={busy}
                                disabled={Boolean(period.preference_locked)}
                                onClick={() => void handleWithdrawWish(item)}
                                data-testid="mobile-wish-withdraw-btn"
                              >
                                撤回
                              </Button>,
                            ]}
                          >
                            <div style={{ minWidth: 0 }}>
                              <div style={{ fontSize: 13, fontWeight: 500 }}>{dateText}</div>
                              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                                {item.wish_mode === "avoid" ? "不希望" : "希望"}
                                {targetText}
                              </Typography.Text>
                            </div>
                          </List.Item>
                        );
                      }}
                    />
                  )}
                </div>
              </Card>
            )}

            <Card size="small" title="开放班认领" data-testid="mobile-open-shifts">
              {openShifts.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前周期暂无开放班" />
              ) : (
                <List
                  size="small"
                  dataSource={openShifts}
                  renderItem={(item) => (
                    <List.Item
                      style={{ padding: "8px 0" }}
                      actions={
                        isNurse && item.status === "open" && myStaffId
                          ? [
                              <Button
                                key="claim"
                                size="small"
                                type="primary"
                                loading={busy}
                                onClick={() => void handleClaimOpenShift(item)}
                              >
                                认领
                              </Button>,
                            ]
                          : []
                      }
                    >
                      <List.Item.Meta
                        title={
                          <Space size={4} wrap>
                            <span>{item.work_date}</span>
                            <Tag color="blue">{item.shift_code}</Tag>
                            <Tag>{OPEN_SHIFT_STATUS_TEXT[item.status] ?? item.status}</Tag>
                          </Space>
                        }
                        description={item.note || OPEN_SHIFT_SLOT_TEXT[item.slot]}
                      />
                    </List.Item>
                  )}
                />
              )}
            </Card>
          </div>
        ) : (
          <div data-testid="mobile-tab-inbox">
            <Card
              size="small"
              title={`我的私发通知（未读 ${inbox.unread_count}）`}
              extra={
                inbox.unread_count > 0 ? (
                  <Button
                    size="small"
                    icon={<CheckOutlined />}
                    onClick={async () => {
                      await api.post("/notifications/read-all");
                      await loadInbox();
                    }}
                  >
                    全部已读
                  </Button>
                ) : null
              }
            >
              {inbox.items.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无私发通知" />
              ) : (
                <List
                  size="small"
                  dataSource={inbox.items}
                  renderItem={(item) => (
                    <List.Item
                      style={{ display: "block", padding: "8px 0" }}
                      data-testid="mobile-notification-item"
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                        <Tag color={item.read_at ? "default" : "blue"}>
                          {BCC_EVENT_TYPE_TEXT[item.event_type] ?? item.event_type}
                        </Tag>
                        {!item.read_at && (
                          <Button size="small" type="link" onClick={() => void markRead(item)}>
                            标已读
                          </Button>
                        )}
                      </div>
                      <Typography.Text strong style={{ display: "block" }}>
                        {item.title}
                      </Typography.Text>
                      <Typography.Paragraph style={{ marginBottom: 0, fontSize: 13 }}>
                        {item.body}
                      </Typography.Paragraph>
                    </List.Item>
                  )}
                />
              )}
            </Card>
          </div>
        )}
      </main>

      <nav className="mobile-bottom-nav" aria-label="移动门户导航">
        <button
          type="button"
          className={`mobile-nav-item${tab === "roster" ? " active" : ""}`}
          aria-current={tab === "roster" ? "page" : undefined}
          onClick={() => setTab("roster")}
          data-testid="mobile-nav-roster"
        >
          <CalendarOutlined />
          <span>班表</span>
        </button>
        <button
          type="button"
          className={`mobile-nav-item${tab === "actions" ? " active" : ""}`}
          aria-current={tab === "actions" ? "page" : undefined}
          onClick={() => setTab("actions")}
          data-testid="mobile-nav-actions"
        >
          <FormOutlined />
          <span>意愿与开放班</span>
        </button>
        <button
          type="button"
          className={`mobile-nav-item${tab === "inbox" ? " active" : ""}`}
          aria-current={tab === "inbox" ? "page" : undefined}
          onClick={() => setTab("inbox")}
          data-testid="mobile-nav-inbox"
        >
          <Badge count={inbox.unread_count} size="small" offset={[8, 2]}>
            <BellOutlined />
          </Badge>
          <span>通知</span>
        </button>
      </nav>
    </div>
  );
}
