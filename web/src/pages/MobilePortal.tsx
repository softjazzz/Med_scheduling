// 390px Mobile H5 portal (#/mobile): masked roster view, nurse self-service
// (leave + attachment, shift swap + peer consent, wishes, open shifts, oncall),
// and H5 manager approvals (leave, draft/overtime changes, weekly approvals)
// with publish strictly PC-only (S35 AC-07, S40 AC-07, S43 AC-01/02/03).

import {
  ArrowLeftOutlined,
  BellOutlined,
  CalendarOutlined,
  CheckOutlined,
  DownloadOutlined,
  FormOutlined,
  PaperClipOutlined,
  SearchOutlined,
  SwapOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Badge,
  Button,
  type ButtonProps,
  Card,
  ConfigProvider,
  DatePicker,
  Empty,
  Form,
  Input,
  List,
  Modal,
  Radio,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api, download } from "../api/client";
import type {
  LeaveRequest,
  LeaveRequestType,
  S43ScheduleChangeRequest,
  SwapCandidate,
  SwapCandidatesResponse,
} from "../api/s43aTypes";
import type {
  ApprovalRecord,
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
import {
  ALLOWED_ATTACHMENT_ACCEPT,
  canApproveChangeRequestOnH5,
  canDecideWeeklyApproval,
  canPeerRespondChangeRequest,
  canWithdrawChangeRequest,
  formatBccEventLabel,
  formatFileSize,
  isManagerRole,
  LEAVE_STATUS_COLOR,
  LEAVE_STATUS_TEXT,
  LEAVE_TYPE_TEXT,
  S43_CHANGE_REQUEST_STATUS_COLOR,
  S43_CHANGE_REQUEST_STATUS_TEXT,
  validateLeaveAttachmentFile,
} from "../components/s43aHelpers";
import { useSession, wardPath } from "../context";
import {
  BCC_EVENT_TYPE_TEXT,
  CHANGE_REQUEST_TYPE_TEXT,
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

interface MobileLeaveValues {
  leave_type: LeaveRequestType;
  range: [Dayjs, Dayjs];
  note?: string;
}

type RejectModalState =
  | { kind: "leave"; item: LeaveRequest }
  | { kind: "change"; item: S43ScheduleChangeRequest }
  | { kind: "weekly"; item: ApprovalRecord }
  | { kind: "peer_decline"; item: S43ScheduleChangeRequest }
  | null;

// S40 AC-07: 44px touch targets, scoped to the H5 portal (desktop keeps its own control heights).
const TOUCH = { controlHeight: 44, controlHeightSM: 44 };
const TOUCH_THEME = {
  components: {
    Button: TOUCH,
    Input: TOUCH,
    Select: { ...TOUCH, optionHeight: 44 },
    DatePicker: { controlHeight: 44 },
  },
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
  const isManager = isManagerRole(session.me.role);
  const canDecideWeekly = canDecideWeeklyApproval(session.me.role);
  const myStaffId = session.me.staff_id ?? null;

  const [tab, setTab] = useState<MobileTab>("roster");
  const [rosterData, setRosterData] = useState<MobileRosterResponse | null>(null);
  const [rosterLoading, setRosterLoading] = useState(false);
  const [selectedDate, setSelectedDate] = useState<string | undefined>(undefined);

  const [openShifts, setOpenShifts] = useState<OpenShift[]>([]);
  const [requests, setRequests] = useState<PeriodRequest[]>([]);
  const [leaveRequests, setLeaveRequests] = useState<LeaveRequest[]>([]);
  const [changeRequests, setChangeRequests] = useState<S43ScheduleChangeRequest[]>([]);
  const [weeklyApprovals, setWeeklyApprovals] = useState<ApprovalRecord[]>([]);
  const [fallbackReasons, setFallbackReasons] = useState<Record<string, string>>({});

  const [myOncallEvents, setMyOncallEvents] = useState<OncallEvent[]>([]);
  const [myHoursSummary, setMyHoursSummary] = useState<MyHoursCompSummaryResponse | null>(null);
  const [inbox, setInbox] = useState<BccNotificationsResponse>({ unread_count: 0, items: [] });

  const [busy, setBusy] = useState(false);
  const [draftStaff, setDraftStaff] = useState<string | undefined>(undefined);
  const [draftDate, setDraftDate] = useState<string | undefined>(undefined);
  const [draftShift, setDraftShift] = useState<string | undefined>(undefined);

  // S43 nurse leave attachment state
  const leaveFileRef = useRef<HTMLInputElement | null>(null);
  const [leaveFile, setLeaveFile] = useState<File | null>(null);
  const [leaveForm] = Form.useForm<MobileLeaveValues>();

  // S43 nurse shift-swap initiation state
  const [swapDate, setSwapDate] = useState<string | undefined>(undefined);
  const [swapCandidates, setSwapCandidates] = useState<SwapCandidate[]>([]);
  const [swapCandidatesLoaded, setSwapCandidatesLoaded] = useState(false);
  const [swapCandidatesLoading, setSwapCandidatesLoading] = useState(false);
  const [swapTargetStaffId, setSwapTargetStaffId] = useState<string | undefined>(undefined);
  const [swapNote, setSwapNote] = useState("");

  // Shared reject / peer-decline modal
  const [rejectModal, setRejectModal] = useState<RejectModalState>(null);
  const [rejectNote, setRejectNote] = useState("");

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
    setLeaveRequests([]);
    setChangeRequests([]);
    setWeeklyApprovals([]);
    setSelectedDate(undefined);
    setDraftStaff(undefined);
    setDraftDate(undefined);
    setDraftShift(undefined);
    setSwapDate(undefined);
    setSwapCandidates([]);
    setSwapCandidatesLoaded(false);
    setSwapTargetStaffId(undefined);
    setSwapNote("");
    setLeaveFile(null);
    if (leaveFileRef.current) leaveFileRef.current.value = "";
    wishForm.resetFields(["range", "shift_codes"]);
    leaveForm.resetFields(["range", "note"]);
  }, [session.ward.id, periodId, wishForm, leaveForm]);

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
      setLeaveRequests([]);
      setChangeRequests([]);
      setWeeklyApprovals([]);
      return;
    }
    try {
      const [os, reqs, leaves, changes, approvals] = await Promise.all([
        api.get<OpenShift[]>(`${base}/periods/${periodId}/open-shifts`),
        api.get<PeriodRequest[]>(`${base}/periods/${periodId}/requests`),
        api
          .get<LeaveRequest[]>(`${base}/periods/${periodId}/leave-requests`)
          .catch(() => [] as LeaveRequest[]),
        api
          .get<S43ScheduleChangeRequest[]>(`${base}/periods/${periodId}/change-requests`)
          .catch(() => [] as S43ScheduleChangeRequest[]),
        isManager
          ? api
              .get<ApprovalRecord[]>(
                `/approvals?status=pending_approval&ward_id=${encodeURIComponent(session.ward.id)}`,
              )
              .catch(() => [] as ApprovalRecord[])
          : Promise.resolve([] as ApprovalRecord[]),
      ]);
      if (seq !== actionsSeqRef.current) return;
      setOpenShifts(os);
      setRequests(reqs);
      setLeaveRequests(leaves);
      setChangeRequests(changes);
      setWeeklyApprovals(approvals);
    } catch {
      if (seq !== actionsSeqRef.current) return;
      // Ignore transient errors
    }
  }, [base, periodId, isManager, session.ward.id]);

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

  const incomingPeerSwaps = useMemo(() => {
    if (!isNurse || !myStaffId) return [];
    return changeRequests.filter((r) => canPeerRespondChangeRequest(r, true, myStaffId));
  }, [changeRequests, isNurse, myStaffId]);

  const mySwapRequests = useMemo(() => {
    if (!isNurse || !myStaffId) return [];
    return changeRequests.filter(
      (r) => r.request_type === "shift_swap" && r.requester_staff_id === myStaffId,
    );
  }, [changeRequests, isNurse, myStaffId]);

  const pendingLeaveApprovals = useMemo(
    () => leaveRequests.filter((r) => r.status === "pending_approval"),
    [leaveRequests],
  );

  const pendingChangeApprovals = useMemo(
    () => changeRequests.filter((r) => r.status === "pending"),
    [changeRequests],
  );

  const managerPendingCount =
    pendingLeaveApprovals.length +
    pendingChangeApprovals.length +
    (canDecideWeekly ? weeklyApprovals.length : 0);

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

  // -- S43 Cap 1: Mobile nurse leave request + attachment --

  const handleLeaveFileSelect = (file: File | null) => {
    if (!file) {
      setLeaveFile(null);
      return;
    }
    const verdict = validateLeaveAttachmentFile(file);
    if (!verdict.valid) {
      setLeaveFile(null);
      if (leaveFileRef.current) leaveFileRef.current.value = "";
      message.error(verdict.message);
      return;
    }
    setLeaveFile(file);
  };

  const handleSubmitLeave = async (v: MobileLeaveValues) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      const startDate = v.range[0].format("YYYY-MM-DD");
      const endDate = v.range[1].format("YYYY-MM-DD");
      const cleanNote = v.note?.trim() || "";
      if (leaveFile) {
        const fd = new FormData();
        fd.append("leave_type", v.leave_type);
        fd.append("start_date", startDate);
        fd.append("end_date", endDate);
        if (cleanNote) fd.append("note", cleanNote);
        fd.append("attachment", leaveFile);
        await api.upload<LeaveRequest>(`${base}/periods/${period.id}/leave-requests`, fd, true);
      } else {
        await api.post<LeaveRequest>(`${base}/periods/${period.id}/leave-requests`, {
          leave_type: v.leave_type,
          start_date: startDate,
          end_date: endDate,
          note: cleanNote || null,
        });
      }
      message.success("请假申请已提交，等待审批");
      if (isSamePeriodScope(originPeriodKey)) {
        leaveForm.resetFields(["range", "note"]);
        setLeaveFile(null);
        if (leaveFileRef.current) leaveFileRef.current.value = "";
        await loadActionsData();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleWithdrawLeave = async (item: LeaveRequest) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/leave-requests/${item.id}/withdraw`, {
        expected_version: item.version,
      });
      message.success("请假申请已撤回");
      if (isSamePeriodScope(originPeriodKey)) {
        await loadActionsData();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleDownloadLeaveAttachment = async (item: LeaveRequest) => {
    if (!period) return;
    setBusy(true);
    try {
      await download(
        `${base}/periods/${period.id}/leave-requests/${item.id}/attachment`,
        item.attachment_filename || "attachment",
        { preferServerFilename: true },
      );
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  // -- S43 Cap 2: Mobile nurse shift swap & peer consent --

  const handleFetchMobileSwapCandidates = async () => {
    if (!period || !swapDate) {
      message.warning("请先选择换班日期");
      return;
    }
    const originPeriodKey = periodScopeKeyRef.current;
    setSwapCandidatesLoading(true);
    try {
      const res = await api.get<SwapCandidatesResponse>(
        `${base}/periods/${period.id}/swap-candidates?date=${encodeURIComponent(swapDate)}`,
      );
      if (!isSamePeriodScope(originPeriodKey)) return;
      setSwapCandidates(res.candidates ?? []);
      setSwapCandidatesLoaded(true);
      setSwapTargetStaffId(undefined);
    } catch (err) {
      if (isSamePeriodScope(originPeriodKey)) {
        setSwapCandidates([]);
        setSwapCandidatesLoaded(false);
      }
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setSwapCandidatesLoading(false);
    }
  };

  const handleSubmitMobileSwap = async () => {
    if (!period || !swapDate || !swapTargetStaffId) {
      message.warning("请选择换班日期与合规同事");
      return;
    }
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post<S43ScheduleChangeRequest>(`${base}/periods/${period.id}/change-requests`, {
        request_type: "shift_swap",
        target_staff_id: swapTargetStaffId,
        target_date: swapDate,
        payload: {},
        note: swapNote.trim() || null,
        require_peer_consent: true,
      });
      message.success("换班申请已发送，等待对方同事确认");
      if (isSamePeriodScope(originPeriodKey)) {
        setSwapTargetStaffId(undefined);
        setSwapNote("");
        await loadActionsData();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handlePeerAcceptSwap = async (item: S43ScheduleChangeRequest) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      const updated = await api.post<S43ScheduleChangeRequest>(
        `${base}/periods/${period.id}/change-requests/${item.id}/peer-accept`,
        { expected_version: item.version, note: null },
      );
      if (updated.auto_approved) {
        message.success("已同意换班，系统校验合规并已自动生效");
      } else if (updated.auto_approve_fallback_reason) {
        setFallbackReasons((prev) => ({
          ...prev,
          [item.id]: updated.auto_approve_fallback_reason ?? "",
        }));
        message.warning(`已同意换班，转护士长审批：${updated.auto_approve_fallback_reason}`);
      } else {
        message.success("已同意换班，等待护士长审批");
      }
      if (isSamePeriodScope(originPeriodKey)) {
        await Promise.all([loadActionsData(), loadMobileRoster(), loadInbox()]);
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleWithdrawSwap = async (item: S43ScheduleChangeRequest) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/change-requests/${item.id}/withdraw`, {
        expected_version: item.version,
      });
      message.success("换班申请已撤回");
      if (isSamePeriodScope(originPeriodKey)) {
        await loadActionsData();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  // -- S43 Cap 3: H5 Manager Approvals (leave, change requests, weekly approvals) --

  const handleManagerApproveLeave = async (item: LeaveRequest) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/leave-requests/${item.id}/approve`, {
        expected_version: item.version,
        note: "移动端审批通过",
      });
      message.success("请假已批准并同步写入排班请假");
      if (isSamePeriodScope(originPeriodKey)) {
        await Promise.all([loadActionsData(), loadInbox()]);
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleManagerApproveChange = async (item: S43ScheduleChangeRequest) => {
    if (!period) return;
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/change-requests/${item.id}/approve`, {
        expected_version: item.version,
        note: "移动端审批通过",
      });
      message.success("变更申请已审批通过");
      if (isSamePeriodScope(originPeriodKey)) {
        await Promise.all([loadActionsData(), loadMobileRoster(), loadInbox()]);
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleManagerApproveWeekly = async (item: ApprovalRecord) => {
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      await api.post(
        `/wards/${item.ward_id}/periods/${item.period_id}/approvals/${item.id}/approve`,
        {
          expected_version: item.roster_version,
          note: "移动端审批通过",
        },
      );
      message.success("周班表审批已通过，请在 PC 端执行最终发布");
      if (isSamePeriodScope(originPeriodKey)) {
        await Promise.all([periodsQ.reload(), loadActionsData(), loadInbox()]);
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handleConfirmRejectModal = async () => {
    if (!rejectModal) return;
    const cleanNote = rejectNote.trim();
    if (rejectModal.kind !== "peer_decline" && !cleanNote) {
      message.warning("请填写驳回原因");
      return;
    }
    const originPeriodKey = periodScopeKeyRef.current;
    setBusy(true);
    try {
      if (rejectModal.kind === "leave" && period) {
        await api.post(
          `${base}/periods/${period.id}/leave-requests/${rejectModal.item.id}/reject`,
          { expected_version: rejectModal.item.version, note: cleanNote },
        );
        message.success("已驳回请假申请");
      } else if (rejectModal.kind === "change" && period) {
        await api.post(
          `${base}/periods/${period.id}/change-requests/${rejectModal.item.id}/reject`,
          { expected_version: rejectModal.item.version, note: cleanNote },
        );
        message.success("已驳回变更申请");
      } else if (rejectModal.kind === "weekly") {
        await api.post(
          `/wards/${rejectModal.item.ward_id}/periods/${rejectModal.item.period_id}/approvals/${rejectModal.item.id}/reject`,
          { expected_version: rejectModal.item.roster_version, note: cleanNote },
        );
        message.success("已驳回周班表送审");
        await periodsQ.reload();
      } else if (rejectModal.kind === "peer_decline" && period) {
        await api.post(
          `${base}/periods/${period.id}/change-requests/${rejectModal.item.id}/peer-decline`,
          { expected_version: rejectModal.item.version, note: cleanNote || null },
        );
        message.success("已拒绝换班请求");
      }
      setRejectModal(null);
      setRejectNote("");
      if (isSamePeriodScope(originPeriodKey)) {
        await Promise.all([loadActionsData(), loadInbox()]);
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
  const periodPublished = Boolean(period?.published_version);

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
            description="移动端支持查看脱敏班表、调整草稿、送审与审批请假/草稿变更/周班表，最终发布请在 PC 工作台执行。"
          />
        )}

        {session.me.wards.length > 1 && (
          <div className="mobile-ward-bar">
            <Select
              className="full"
              value={session.ward.id}
              onChange={(wid: string) => {
                session.selectWard(wid, null);
                setSelectedDate(undefined);
              }}
              options={session.me.wards.map((w) => ({ value: w.id, label: w.name }))}
              aria-label="移动门户科室"
              data-testid="mobile-ward-select"
            />
          </div>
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
            {/* -- S43 Cap 3: H5 Manager Approval Center -- */}
            {isManager && (
              <>
                <Card
                  size="small"
                  title={
                    <Space size={6}>
                      <span>待审批请假申请</span>
                      <Tag color={pendingLeaveApprovals.length > 0 ? "gold" : "default"}>
                        {pendingLeaveApprovals.length} 条
                      </Tag>
                    </Space>
                  }
                  className="mb"
                  data-testid="mobile-manager-leave-approvals"
                >
                  {pendingLeaveApprovals.length === 0 ? (
                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前周期暂无待审批请假" />
                  ) : (
                    <List
                      size="small"
                      dataSource={pendingLeaveApprovals}
                      renderItem={(item: LeaveRequest) => (
                        <List.Item
                          style={{ display: "block", padding: "10px 0" }}
                          data-testid="mobile-leave-approval-item"
                        >
                          <div className="mobile-approval-head">
                            <strong>
                              {item.staff_name}（{item.staff_code}）
                            </strong>
                            <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                              {LEAVE_TYPE_TEXT[item.leave_type] ?? item.leave_type}
                            </Tag>
                          </div>
                          <div className="mobile-approval-meta">
                            日期：
                            {item.start_date === item.end_date
                              ? item.start_date
                              : `${item.start_date} 至 ${item.end_date}`}
                            {item.note ? ` · ${item.note}` : ""}
                          </div>
                          {item.has_attachment && (
                            <div className="mobile-approval-attach">
                              <Button
                                size="small"
                                icon={<DownloadOutlined />}
                                loading={busy}
                                onClick={() => void handleDownloadLeaveAttachment(item)}
                                data-testid="mobile-manager-leave-attachment-btn"
                              >
                                下载附件（{formatFileSize(item.attachment_size_bytes)}）
                              </Button>
                            </div>
                          )}
                          <div className="mobile-approval-actions">
                            <Button
                              type="primary"
                              loading={busy}
                              onClick={() => void handleManagerApproveLeave(item)}
                              data-testid="mobile-leave-approve-btn"
                            >
                              批准请假
                            </Button>
                            <Button
                              danger
                              loading={busy}
                              onClick={() => {
                                setRejectModal({ kind: "leave", item });
                                setRejectNote("");
                              }}
                              data-testid="mobile-leave-reject-btn"
                            >
                              驳回
                            </Button>
                          </div>
                        </List.Item>
                      )}
                    />
                  )}
                </Card>

                <Card
                  size="small"
                  title={
                    <Space size={6}>
                      <span>待审批变更与换班</span>
                      <Tag color={pendingChangeApprovals.length > 0 ? "gold" : "default"}>
                        {pendingChangeApprovals.length} 条
                      </Tag>
                    </Space>
                  }
                  className="mb"
                  data-testid="mobile-manager-change-approvals"
                >
                  {pendingChangeApprovals.length === 0 ? (
                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前周期暂无待审批变更" />
                  ) : (
                    <List
                      size="small"
                      dataSource={pendingChangeApprovals}
                      renderItem={(item: S43ScheduleChangeRequest) => {
                        const verdict = canApproveChangeRequestOnH5(item, periodPublished);
                        return (
                          <List.Item
                            style={{ display: "block", padding: "10px 0" }}
                            data-testid="mobile-change-approval-item"
                          >
                            <div className="mobile-approval-head">
                              <strong>
                                {item.requester_staff_name}
                                {item.target_staff_name ? ` ↔ ${item.target_staff_name}` : ""}
                              </strong>
                              <Tag color="geekblue" style={{ marginInlineEnd: 0 }}>
                                {CHANGE_REQUEST_TYPE_TEXT[item.request_type] ?? item.request_type}
                              </Tag>
                            </div>
                            <div className="mobile-approval-meta">
                              目标日期：{item.target_date}
                              {item.note ? ` · ${item.note}` : ""}
                            </div>
                            {verdict.pcOnlyReason && (
                              <div
                                className="mobile-pc-only-hint"
                                data-testid="mobile-change-pc-only-hint"
                              >
                                {verdict.pcOnlyReason}
                              </div>
                            )}
                            <div className="mobile-approval-actions">
                              {verdict.allowed && (
                                <Button
                                  type="primary"
                                  loading={busy}
                                  onClick={() => void handleManagerApproveChange(item)}
                                  data-testid="mobile-change-approve-btn"
                                >
                                  通过
                                </Button>
                              )}
                              <Button
                                danger
                                loading={busy}
                                onClick={() => {
                                  setRejectModal({ kind: "change", item });
                                  setRejectNote("");
                                }}
                                data-testid="mobile-change-reject-btn"
                              >
                                驳回
                              </Button>
                            </div>
                          </List.Item>
                        );
                      }}
                    />
                  )}
                </Card>

                <Card
                  size="small"
                  title={
                    <Space size={6}>
                      <span>待审批周班表</span>
                      <Tag color={weeklyApprovals.length > 0 ? "gold" : "default"}>
                        {weeklyApprovals.length} 条
                      </Tag>
                    </Space>
                  }
                  className="mb"
                  data-testid="mobile-manager-weekly-approvals"
                >
                  {weeklyApprovals.length === 0 ? (
                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前病区暂无待审周班表" />
                  ) : (
                    <List
                      size="small"
                      dataSource={weeklyApprovals}
                      renderItem={(item: ApprovalRecord) => (
                        <List.Item
                          style={{ display: "block", padding: "10px 0" }}
                          data-testid="mobile-weekly-approval-item"
                        >
                          <div className="mobile-approval-head">
                            <strong>
                              {item.period_start_date} 至 {item.period_end_date}
                            </strong>
                            <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                              v{item.roster_version}
                            </Tag>
                          </div>
                          <div className="mobile-approval-meta">
                            送审人：{item.submitted_by_name ?? "—"}
                            {item.submit_note ? ` · ${item.submit_note}` : ""}
                          </div>
                          {canDecideWeekly ? (
                            <div className="mobile-approval-actions">
                              <Button
                                type="primary"
                                loading={busy}
                                onClick={() => void handleManagerApproveWeekly(item)}
                                data-testid="mobile-weekly-approve-btn"
                              >
                                批准周班表
                              </Button>
                              <Button
                                danger
                                loading={busy}
                                onClick={() => {
                                  setRejectModal({ kind: "weekly", item });
                                  setRejectNote("");
                                }}
                                data-testid="mobile-weekly-reject-btn"
                              >
                                驳回
                              </Button>
                            </div>
                          ) : (
                            <div className="mobile-approval-meta">
                              周班表审批由科护士长或护理部执行；审批后请在 PC 端发布。
                            </div>
                          )}
                        </List.Item>
                      )}
                    />
                  )}
                </Card>
              </>
            )}

            {/* -- Nurse Self-Service Cards -- */}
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

            {/* -- S43 Cap 1: Mobile Nurse Leave Request + Attachment -- */}
            {isNurse && myStaffId && (
              <Card
                size="small"
                title="请假申请与证明附件"
                className="mb"
                data-testid="mobile-leave-card"
              >
                <Form
                  form={leaveForm}
                  layout="vertical"
                  initialValues={{ leave_type: "annual" }}
                  onFinish={(v) => void handleSubmitLeave(v)}
                >
                  <Form.Item name="leave_type" label="请假类型" rules={[{ required: true }]}>
                    <Select
                      options={Object.entries(LEAVE_TYPE_TEXT).map(([value, label]) => ({
                        value,
                        label,
                      }))}
                      data-testid="mobile-leave-type"
                    />
                  </Form.Item>
                  <Form.Item name="range" label="请假日期" rules={[{ required: true }]}>
                    <DatePicker.RangePicker
                      className="full"
                      classNames={{ popup: { root: "mobile-range-popup" } }}
                    />
                  </Form.Item>
                  <Form.Item name="note" label="备注说明（可选）">
                    <Input maxLength={300} placeholder="简要说明请假安排" data-testid="mobile-leave-note" />
                  </Form.Item>
                  <div className="mobile-file-box mb">
                    <input
                      ref={leaveFileRef}
                      type="file"
                      accept={ALLOWED_ATTACHMENT_ACCEPT}
                      style={{ display: "none" }}
                      onChange={(e) => handleLeaveFileSelect(e.target.files?.[0] ?? null)}
                      data-testid="mobile-leave-attachment-input"
                    />
                    <Button
                      icon={<UploadOutlined />}
                      block
                      onClick={() => leaveFileRef.current?.click()}
                      data-testid="mobile-leave-attachment-btn"
                    >
                      {leaveFile ? `已选：${leaveFile.name}` : "上传证明附件（PNG/JPEG/PDF ≤2MiB）"}
                    </Button>
                    {leaveFile && (
                      <Button
                        block
                        onClick={() => {
                          setLeaveFile(null);
                          if (leaveFileRef.current) leaveFileRef.current.value = "";
                        }}
                      >
                        移除附件（{formatFileSize(leaveFile.size)}）
                      </Button>
                    )}
                  </div>
                  <Button
                    type="primary"
                    htmlType="submit"
                    block
                    loading={busy}
                    data-testid="mobile-leave-submit"
                  >
                    提交请假申请
                  </Button>
                </Form>

                <div style={{ marginTop: 12 }} data-testid="mobile-my-leaves">
                  <Typography.Text strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>
                    我的请假记录（{leaveRequests.length}）
                  </Typography.Text>
                  {leaveRequests.length === 0 ? (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      本周期暂未提交请假申请
                    </Typography.Text>
                  ) : (
                    <List
                      size="small"
                      dataSource={leaveRequests}
                      renderItem={(item: LeaveRequest) => (
                        <List.Item
                          style={{ display: "block", padding: "8px 0" }}
                          data-testid="mobile-leave-item"
                        >
                          <div className="mobile-approval-head">
                            <span>
                              {item.start_date === item.end_date
                                ? item.start_date
                                : `${item.start_date} 至 ${item.end_date}`}
                            </span>
                            <Space size={4}>
                              <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                                {LEAVE_TYPE_TEXT[item.leave_type] ?? item.leave_type}
                              </Tag>
                              <Tag color={LEAVE_STATUS_COLOR[item.status]} style={{ marginInlineEnd: 0 }}>
                                {LEAVE_STATUS_TEXT[item.status] ?? item.status}
                              </Tag>
                            </Space>
                          </div>
                          {item.decision_note && (
                            <div className="mobile-approval-meta">审批意见：{item.decision_note}</div>
                          )}
                          {(item.has_attachment || item.status === "pending_approval") && (
                            <div className="mobile-approval-actions">
                              {item.has_attachment && (
                                <Button
                                  icon={<PaperClipOutlined />}
                                  loading={busy}
                                  onClick={() => void handleDownloadLeaveAttachment(item)}
                                  data-testid="mobile-leave-attachment-download"
                                >
                                  下载附件
                                </Button>
                              )}
                              {item.status === "pending_approval" && (
                                <Button
                                  danger
                                  loading={busy}
                                  onClick={() => void handleWithdrawLeave(item)}
                                  data-testid="mobile-leave-withdraw-btn"
                                >
                                  撤回
                                </Button>
                              )}
                            </div>
                          )}
                        </List.Item>
                      )}
                    />
                  )}
                </div>
              </Card>
            )}

            {/* -- S43 Cap 2: Mobile Nurse Shift Swap & Peer Consent -- */}
            {isNurse && myStaffId && (
              <Card
                size="small"
                title={
                  <Space size={6}>
                    <SwapOutlined />
                    <span>自助换班与同事确认</span>
                  </Space>
                }
                className="mb"
                data-testid="mobile-swap-card"
              >
                {incomingPeerSwaps.length > 0 && (
                  <div className="mb" data-testid="mobile-peer-swap-list">
                    <Typography.Text strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>
                      待我确认的换班请求（{incomingPeerSwaps.length}）
                    </Typography.Text>
                    <List
                      size="small"
                      dataSource={incomingPeerSwaps}
                      renderItem={(item: S43ScheduleChangeRequest) => (
                        <List.Item
                          style={{ display: "block", padding: "8px 0" }}
                          data-testid="mobile-peer-swap-item"
                        >
                          <div className="mobile-approval-head">
                            <strong>{item.requester_staff_name} 请求与您换班</strong>
                            <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                              {item.target_date}
                            </Tag>
                          </div>
                          {item.note && <div className="mobile-approval-meta">说明：{item.note}</div>}
                          <div className="mobile-approval-actions">
                            <Button
                              type="primary"
                              loading={busy}
                              onClick={() => void handlePeerAcceptSwap(item)}
                              data-testid="mobile-peer-accept-btn"
                            >
                              同意换班
                            </Button>
                            <Button
                              danger
                              loading={busy}
                              onClick={() => {
                                setRejectModal({ kind: "peer_decline", item });
                                setRejectNote("");
                              }}
                              data-testid="mobile-peer-decline-btn"
                            >
                              拒绝
                            </Button>
                          </div>
                        </List.Item>
                      )}
                    />
                  </div>
                )}

                {periodPublished ? (
                  <div className="mobile-swap-form">
                    <Typography.Text strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>
                      发起同日换班（需对方同意）
                    </Typography.Text>
                    <Space direction="vertical" className="full" size={8}>
                      <Select
                        className="full"
                        placeholder="选择换班日期"
                        value={swapDate}
                        onChange={(d) => {
                          setSwapDate(d);
                          setSwapCandidates([]);
                          setSwapCandidatesLoaded(false);
                          setSwapTargetStaffId(undefined);
                        }}
                        options={availableDates.map((d) => ({ value: d, label: d }))}
                        aria-label="换班日期"
                        data-testid="mobile-swap-date-select"
                      />
                      <Button
                        icon={<SearchOutlined />}
                        block
                        loading={swapCandidatesLoading}
                        disabled={!swapDate}
                        onClick={() => void handleFetchMobileSwapCandidates()}
                        data-testid="mobile-fetch-swap-candidates"
                      >
                        查询合规换班同事
                      </Button>

                      {swapCandidatesLoaded && (
                        <div data-testid="mobile-swap-candidates">
                          {swapCandidates.length === 0 ? (
                            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                              该日期暂无无硬违规的合规换班同事
                            </Typography.Text>
                          ) : (
                            <Space direction="vertical" className="full" size={6}>
                              {swapCandidates.map((c) => {
                                const picked = Boolean(c.staff_id && swapTargetStaffId === c.staff_id);
                                return (
                                  <Button
                                    key={c.staff}
                                    type={picked ? "primary" : "default"}
                                    block
                                    onClick={() => {
                                      if (c.staff_id) setSwapTargetStaffId(c.staff_id);
                                    }}
                                    data-testid={`mobile-swap-candidate-${c.staff}`}
                                  >
                                    {c.staff_name ?? c.staff}（对方 {c.their_shift} ↔ 我的{" "}
                                    {c.my_shift ?? "—"}）
                                  </Button>
                                );
                              })}
                            </Space>
                          )}
                        </div>
                      )}

                      <Input
                        maxLength={300}
                        placeholder="换班说明（可选）"
                        value={swapNote}
                        onChange={(e) => setSwapNote(e.target.value)}
                        data-testid="mobile-swap-note"
                      />
                      <Button
                        type="primary"
                        block
                        loading={busy}
                        disabled={!swapDate || !swapTargetStaffId}
                        onClick={() => void handleSubmitMobileSwap()}
                        data-testid="mobile-swap-submit"
                      >
                        发起换班申请
                      </Button>
                    </Space>
                  </div>
                ) : (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    当前周期尚未发布正式班表，发布后可查询合规同事并发起换班。
                  </Typography.Text>
                )}

                {mySwapRequests.length > 0 && (
                  <div style={{ marginTop: 12 }} data-testid="mobile-my-swaps">
                    <Typography.Text strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>
                      我发起的换班（{mySwapRequests.length}）
                    </Typography.Text>
                    <List
                      size="small"
                      dataSource={mySwapRequests}
                      renderItem={(item: S43ScheduleChangeRequest) => {
                        const fallback = item.auto_approve_fallback_reason || fallbackReasons[item.id];
                        return (
                          <List.Item
                            style={{ display: "block", padding: "8px 0" }}
                            data-testid="mobile-my-swap-item"
                          >
                            <div className="mobile-approval-head">
                              <span>
                                {item.target_date} · {item.target_staff_name ?? "同事"}
                              </span>
                              <Tag
                                color={S43_CHANGE_REQUEST_STATUS_COLOR[item.status]}
                                style={{ marginInlineEnd: 0 }}
                              >
                                {S43_CHANGE_REQUEST_STATUS_TEXT[item.status] ?? item.status}
                              </Tag>
                            </div>
                            {item.auto_approved && (
                              <div className="mobile-approval-meta">已通过合规校验并免审批自动生效</div>
                            )}
                            {fallback && (
                              <div className="mobile-pc-only-hint">降级人工审批：{fallback}</div>
                            )}
                            {canWithdrawChangeRequest(item, false, true, myStaffId) && (
                              <div className="mobile-approval-actions">
                                <Button
                                  danger
                                  loading={busy}
                                  onClick={() => void handleWithdrawSwap(item)}
                                  data-testid="mobile-swap-withdraw-btn"
                                >
                                  撤回换班
                                </Button>
                              </div>
                            )}
                          </List.Item>
                        );
                      }}
                    />
                  </div>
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
                          {formatBccEventLabel(item.event_type, BCC_EVENT_TYPE_TEXT)}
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

      <Modal
        open={Boolean(rejectModal)}
        title={rejectModal?.kind === "peer_decline" ? "拒绝换班请求" : "填写驳回原因"}
        onCancel={() => {
          setRejectModal(null);
          setRejectNote("");
        }}
        onOk={() => void handleConfirmRejectModal()}
        okText={rejectModal?.kind === "peer_decline" ? "确认拒绝" : "确认驳回"}
        okButtonProps={
          { danger: true, "data-testid": "mobile-reject-confirm-btn" } as ButtonProps
        }
        confirmLoading={busy}
        destroyOnHidden
      >
        <div data-testid="mobile-reject-modal">
          <Input.TextArea
            rows={3}
            maxLength={300}
            placeholder={
              rejectModal?.kind === "peer_decline"
                ? "拒绝说明（选填）"
                : "请填写驳回原因（必填）"
            }
            value={rejectNote}
            onChange={(e) => setRejectNote(e.target.value)}
            data-testid="mobile-reject-note-input"
          />
        </div>
      </Modal>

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
          <Badge
            count={isManager ? managerPendingCount : incomingPeerSwaps.length}
            size="small"
            offset={[8, 2]}
          >
            <FormOutlined />
          </Badge>
          <span>{isManager ? "待办审批" : "意愿与开放班"}</span>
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
