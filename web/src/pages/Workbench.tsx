// Head nurse workbench (S08 AC-08 .. AC-16, AC-19).

import {
  AuditOutlined,
  CheckOutlined,
  CloseOutlined,
  CopyOutlined,
  DownloadOutlined,
  PictureOutlined,
  PlusOutlined,
  PrinterOutlined,
  RedoOutlined,
  RocketOutlined,
  RollbackOutlined,
  SaveOutlined,
  SendOutlined,
  SwapOutlined,
  ThunderboltOutlined,
  UndoOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Empty, Input, List, Segmented, Select, Space, Spin, Tag, Tooltip } from "antd";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api, ApiError, download } from "../api/client";
import type {
  ApprovalRecord,
  ConflictStrategy,
  CopyFromWeekResponse,
  Diff,
  Explanation,
  Job,
  OncallSlot,
  Period,
  Quality,
  RevalidateDependencyResponse,
  RosterVersion,
  ShiftType,
  Staff,
  Validation,
  VersionSummary,
  WorkflowStatus,
} from "../api/types";
import { AbsenceWorkbench } from "../components/AbsenceWorkbench";
import {
  type CardAppearance,
  computeGroupSyncMap,
  extractNursingGroup,
  loadAppearance,
  saveAppearance,
  sortRowsByGroup,
} from "../components/appearance";
import { ApprovalPanel } from "../components/ApprovalPanel";
import { BatchActionBar } from "../components/BatchActionBar";
import { CardAppearancePopover } from "../components/CardAppearancePopover";
import { CellPopover } from "../components/CellPopover";
import { CrossWeekCopyModal } from "../components/CrossWeekCopyModal";
import { InsightTabs } from "../components/InsightTabs";
import { MonthlyRosterView } from "../components/MonthlyRosterView";
import { type NewPeriod, PeriodModal } from "../components/PeriodModal";
import { QuickSwapModal } from "../components/QuickSwapModal";
import { JobProgress, JobResult } from "../components/ResultPanel";
import { type BatchRange, type GridRow, RosterGrid } from "../components/RosterGrid";
import { exportRosterPng } from "../components/rosterPngExport";
import { SmartSolveDrawer } from "../components/SmartSolveDrawer";
import { SwimlaneGrid } from "../components/SwimlaneGrid";
import { useSession, wardPath } from "../context";
import { VERSION_SOURCE_TEXT, WORKFLOW_STATUS_TEXT } from "../labels";
import {
  applyBatchCells,
  buildRosterPayload,
  canRedo,
  canUndo,
  changedCells,
  type Draft,
  isLocked,
  load,
  redo,
  setCell,
  setCellOncall,
  swapCells,
  type SwapCellTarget,
  toggleLock,
  undo,
} from "../state/draft";
import { errorText, useLoad } from "../useLoad";
import { primaryCommand } from "./workbenchCommands";

type Mode = "edit" | "lock" | "inspect";
type ViewMode = "staff" | "swimlane" | "monthly";
type SortMode = "code" | "group";
const VALIDATE_DELAY_MS = 150;
const POLL_MS = 1000;

export function Workbench() {
  const session = useSession();
  const { message, modal } = App.useApp();
  const base = wardPath(session);
  const canWrite = session.canWrite;
  const isNurse = session.me.role === "nurse";

  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff?include_archived=true`), [base]);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  const periodsQ = useLoad(() => api.get<Period[]>(`${base}/periods`), [base]);
  const periods = periodsQ.data ?? [];
  const reloadPeriods = periodsQ.reload;
  const period =
    periods.find((p) => p.id === session.periodId) ??
    (isNurse ? periods.find((p) => p.published_version !== null) : undefined) ??
    periods[0] ??
    null;
  const pbase = period ? `${base}/periods/${period.id}` : null;
  const { setPeriodId } = session;
  useEffect(() => {
    if (period && session.periodId !== period.id) setPeriodId(period.id);
  }, [period, session.periodId, setPeriodId]);

  const [versions, setVersions] = useState<VersionSummary[]>([]);
  // The viewed version belongs to a period: keyed by period so a switch never asks one
  // period for another period's version number. Default: the period's current version
  // (or published version for nurses, who cannot read unpublished drafts after S27).
  const [viewingBy, setViewingBy] = useState<Record<string, number>>({});
  const viewing = period
    ? (viewingBy[period.id] ??
      (isNurse ? period.published_version : period.roster_version > 0 ? period.roster_version : null))
    : null;
  const currentPeriodId = period?.id;
  const setViewing = useCallback(
    (version: number, periodId: string | undefined = currentPeriodId) => {
      if (periodId) setViewingBy((m) => ({ ...m, [periodId]: version }));
    },
    [currentPeriodId],
  );
  const [roster, setRoster] = useState<RosterVersion | null>(null);
  const [rosterSource, setRosterSource] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [validating, setValidating] = useState(false);
  const [quality, setQuality] = useState<Quality | null>(null);
  const [explanation, setExplanation] = useState<Explanation | null>(null);
  const [explainNote, setExplainNote] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("edit");
  const [selected, setSelected] = useState<{ code: string; index: number } | null>(null);
  const [editor, setEditor] = useState<{ code: string; index: number; top: number; left: number } | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [compareWith, setCompareWith] = useState<number | null>(null);
  const [diff, setDiff] = useState<Diff | null>(null);
  const [tab, setTab] = useState("violations");
  const [periodModal, setPeriodModal] = useState(false);
  const [approvalPanelOpen, setApprovalPanelOpen] = useState(false);
  const [smartSolveOpen, setSmartSolveOpen] = useState(false);
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [revalidatingDependency, setRevalidatingDependency] = useState(false);
  const [saving, setSaving] = useState(false);
  const [absenceDirty, setAbsenceDirty] = useState(false);

  // S34 T4/T5 states: batch selection, cross-week copy, view/sort mode, card appearance
  const [batchRange, setBatchRange] = useState<BatchRange | null>(null);
  const [batchShiftCode, setBatchShiftCode] = useState<string>("");
  const [batchStrategy, setBatchStrategy] = useState<ConflictStrategy>("override");
  const [lastBatchSkippedLocked, setLastBatchSkippedLocked] = useState(0);
  const [copyModalOpen, setCopyModalOpen] = useState(false);
  const [lastCopyUndo, setLastCopyUndo] = useState<{
    periodId: string;
    version: number;
    previousVersion: number;
    appliedCount: number;
  } | null>(null);
  const [undoingCopy, setUndoingCopy] = useState(false);
  const [viewMode, setViewMode] = useState<ViewMode>("staff");
  const [sortMode, setSortMode] = useState<SortMode>("code");
  const [appearance, setAppearance] = useState<CardAppearance>(() => loadAppearance());
  const [quickSwapOpen, setQuickSwapOpen] = useState(false);
  const [exportingPng, setExportingPng] = useState(false);

  const updateAppearance = useCallback((next: CardAppearance) => {
    setAppearance(next);
    saveAppearance(next);
  }, []);

  const shifts = useMemo(() => new Map((shiftsQ.data ?? []).map((s) => [s.code, s])), [shiftsQ.data]);
  useEffect(() => {
    if (!batchShiftCode && shiftsQ.data && shiftsQ.data.length > 0) {
      const firstActive = shiftsQ.data.find((s) => !s.archived && s.state === "work") ?? shiftsQ.data.find((s) => !s.archived);
      if (firstActive) setBatchShiftCode(firstActive.code);
    }
  }, [batchShiftCode, shiftsQ.data]);
  // Active staff missing from a version (e.g. added after it was generated) get empty rows,
  // so the server's "no shift assigned" marks are visible and can be fixed.
  const activeCodes = useMemo(
    () => (staffQ.data ?? []).filter((s) => !s.archived).map((s) => s.code),
    [staffQ.data],
  );
  const names = useMemo(() => new Map((staffQ.data ?? []).map((s) => [s.code, s.name])), [staffQ.data]);
  const role = session.me.role;
  const canSubmitApproval = canWrite && ["head_nurse", "scheduler_specialist", "dept_head_nurse", "nursing_dept"].includes(role);
  const canDecideApproval = canWrite && ["dept_head_nurse", "nursing_dept"].includes(role);
  const canPublishWard = canWrite && ["head_nurse", "dept_head_nurse", "nursing_dept"].includes(role);
  const isHead = !!period && viewing !== null && viewing === period.roster_version;
  const rosterReady = !!roster && !!draft && rosterSource === pbase && roster.version === viewing;
  const editable = canWrite && isHead && rosterReady;

  // -- loading ----------------------------------------------------------------------------

  const loadVersions = useCallback(async () => {
    if (!pbase) return [];
    const list = await api.get<VersionSummary[]>(`${pbase}/rosters`);
    setVersions(list);
    return list;
  }, [pbase]);

  useEffect(() => {
    setRoster(null);
    setDraft(null);
    setValidation(null);
    setQuality(null);
    setJob(null);
    setVersions([]);
    if (!pbase) return;
    void loadVersions();
    if (!isNurse) {
      api
        .get<Job[]>(`${pbase}/solve-jobs`)
        .then((jobs) => {
          const latest = jobs.find(
            (item) => item.kind === "generate" && (item.status === "queued" || item.status === "running"),
          );
          if (latest) setJob(latest);
        })
        .catch(() => undefined);
    }
    // reset only when the period itself changes
  }, [pbase, isNurse]);

  useEffect(() => {
    if (!pbase || viewing === null) return;
    let cancelled = false;
    setRoster(null);
    setRosterSource(null);
    setDraft(null);
    setValidation(null);
    setEditor(null);
    setCompareWith(null);
    setDiff(null);
    setExplanation(null);
    setSelected(null);
    setBatchRange(null);
    setLastBatchSkippedLocked(0);
    setQuality(null);
    api
      .get<RosterVersion>(`${pbase}/rosters/${viewing}`)
      .then((r) => {
        if (cancelled) return;
        setRoster(r);
        setRosterSource(pbase);
      })
      .catch((err: unknown) => message.error(errorText(err)));
    if (!isNurse) {
      api
        .get<Quality>(`${pbase}/rosters/${viewing}/quality`)
        .then((q) => !cancelled && setQuality(q))
        .catch(() => undefined);
    }
    return () => {
      cancelled = true;
    };
  }, [pbase, viewing, isNurse, message]);

  useEffect(() => {
    if (!roster) return;
    const cells = { ...roster.cells };
    for (const code of activeCodes) {
      if (!cells[code]) cells[code] = roster.dates.map(() => "");
    }
    setDraft(load(cells, roster.locks ?? [], roster.dates, roster.assignments));
  }, [roster, activeCodes]);

  // -- instant validation (server side, latest request wins) ------------------------------

  const seq = useRef(0);
  const draftRef = useRef<Draft | null>(null);
  draftRef.current = draft;
  const draftCells = draft?.cells;
  const draftOncall = draft?.oncall;
  useEffect(() => {
    if (!pbase || !draftCells || !roster || isNurse) return;
    const id = ++seq.current;
    setValidating(true);
    const timer = setTimeout(() => {
      const currentDraft = draftRef.current;
      if (!currentDraft) return;
      const payload = buildRosterPayload(currentDraft, roster, session.ward.id);
      api
        .query<Validation>(`${pbase}/rosters/validate`, { base_version: roster.version, ...payload })
        .then((v) => id === seq.current && setValidation(v))
        .catch((err: unknown) => id === seq.current && message.error(errorText(err)))
        .finally(() => id === seq.current && setValidating(false));
    }, VALIDATE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [pbase, draftCells, draftOncall, roster, isNurse, session.ward.id, message]);

  // -- job polling -------------------------------------------------------------------------

  const active = job && (job.status === "queued" || job.status === "running");
  useEffect(() => {
    if (!active || !job) return;
    const timer = setInterval(() => {
      api
        .get<Job>(`${base}/solve-jobs/${job.id}`)
        .then(async (fresh) => {
          setJob(fresh);
          if (fresh.status !== "queued" && fresh.status !== "running") {
            await reloadPeriods();
            await loadVersions();
            if (fresh.result?.adopted && fresh.result.roster_version !== null) {
              setViewing(fresh.result.roster_version, fresh.period_id);
            }
          }
        })
        .catch(() => undefined);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [active, job, base, reloadPeriods, loadVersions]);

  const dirty = !!draft?.dirty || absenceDirty;
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  // Menu, hash, history and ward changes ask through the session before discarding (S21B).
  const { setUnsaved, confirmLeave } = session;
  useEffect(() => {
    setUnsaved(dirty);
    return () => setUnsaved(false);
  }, [dirty, setUnsaved]);

  // -- actions -----------------------------------------------------------------------------

  const createPeriod = async (body: NewPeriod) => {
    try {
      const created = await api.post<Period>(`${base}/periods`, body);
      await periodsQ.reload();
      setPeriodId(created.id);
      setPeriodModal(false);
      message.success("已创建排班周期");
    } catch (err) {
      message.error(errorText(err));
      throw err;
    }
  };

  const generate = async () => {
    if (!pbase) return;
    if (draft?.dirty) {
      message.warning("有未保存的修改（包括锁定），请先保存或放弃后再生成");
      return;
    }
    try {
      setJob(await api.post<Job>(`${pbase}/solve-jobs`, {}));
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const save = async (unlockReason?: string) => {
    if (!pbase || !draft || !period || !roster) return;
    setSaving(true);
    try {
      const payload = buildRosterPayload(draft, roster, session.ward.id);
      const saved = await api.post<{ version: number; hard_violations: number }>(`${pbase}/rosters`, {
        expected_version: period.roster_version,
        ...payload,
        locks: draft.locks,
        ...(unlockReason ? { unlock_reason: unlockReason } : {}),
      });
      if (saved.hard_violations) {
        message.warning(`已保存为第 ${saved.version} 版：有 ${saved.hard_violations} 处违规，不可发布`);
      } else {
        message.success(`已保存为第 ${saved.version} 版`);
      }
      await periodsQ.reload();
      await loadVersions();
      setViewing(saved.version);
    } catch (err) {
      if (err instanceof ApiError && err.code === "UNLOCK_REASON_REQUIRED") askUnlockReason(err);
      else message.error(errorText(err));
    } finally {
      setSaving(false);
    }
  };

  const submitApproval = async () => {
    if (!pbase || !period) return;
    setApprovalBusy(true);
    try {
      await api.post<ApprovalRecord>(`${pbase}/approvals/submit`, {
        expected_version: period.roster_version,
      });
      message.success("已送审，等待审批");
      await periodsQ.reload();
      await loadVersions();
    } catch (err) {
      message.error(errorText(err));
      if (err instanceof ApiError && err.code === "WEEK1_DEPENDENCY_STALE") {
        await periodsQ.reload();
        await loadVersions();
      }
    } finally {
      setApprovalBusy(false);
    }
  };

  const withdrawApproval = async (approvalId: string) => {
    if (!pbase || !period) return;
    setApprovalBusy(true);
    try {
      await api.post<ApprovalRecord>(`${pbase}/approvals/${approvalId}/withdraw`, {
        expected_version: period.roster_version,
      });
      message.success("已撤回送审");
      await periodsQ.reload();
      await loadVersions();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setApprovalBusy(false);
    }
  };

  const approveApproval = async (approvalId: string) => {
    if (!pbase || !period) return;
    setApprovalBusy(true);
    try {
      await api.post<ApprovalRecord>(`${pbase}/approvals/${approvalId}/approve`, {
        expected_version: period.roster_version,
      });
      message.success("审批已通过");
      await periodsQ.reload();
      await loadVersions();
    } catch (err) {
      message.error(errorText(err));
      if (err instanceof ApiError && err.code === "WEEK1_DEPENDENCY_STALE") {
        await periodsQ.reload();
        await loadVersions();
      }
    } finally {
      setApprovalBusy(false);
    }
  };

  const revalidateWeek1Dependency = async () => {
    if (!pbase || !period || period.roster_version <= 0) return;
    setRevalidatingDependency(true);
    try {
      const res = await api.post<RevalidateDependencyResponse>(`${pbase}/rosters/revalidate-dependency`, {
        expected_version: period.roster_version,
      });
      if (res.hard_violations > 0) {
        message.warning(`已基于第 1 周重验并生成第 ${res.version} 版：存在 ${res.hard_violations} 处硬违规，请修正后再送审`);
      } else {
        message.success(`已基于第 1 周最新已发布版本完成重验（第 ${res.version} 版），可重新送审发布`);
      }
      await periodsQ.reload();
      await loadVersions();
      setViewing(res.version);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setRevalidatingDependency(false);
    }
  };

  const rejectApproval = (approvalId: string) => {
    if (!pbase || !period) return;
    let note = "";
    modal.confirm({
      title: "驳回排班审批",
      content: (
        <div>
          <p>请填写驳回原因，驳回后班表将退回草稿状态。</p>
          <Input.TextArea
            autoFocus
            maxLength={200}
            aria-label="驳回原因"
            placeholder="请输入驳回原因"
            onChange={(e) => {
              note = e.target.value;
            }}
          />
        </div>
      ),
      okText: "确认驳回",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        if (!note.trim()) {
          message.warning("请填写驳回原因");
          return Promise.reject(new Error("reject note required"));
        }
        setApprovalBusy(true);
        try {
          await api.post<ApprovalRecord>(`${pbase}/approvals/${approvalId}/reject`, {
            expected_version: period.roster_version,
            note: note.trim(),
          });
          message.success("已驳回送审");
          await periodsQ.reload();
          await loadVersions();
        } catch (err) {
          message.error(errorText(err));
          throw err;
        } finally {
          setApprovalBusy(false);
        }
      },
    });
  };

  // S10 AC-04: changing published shifts needs an explicit, audited reason
  const askUnlockReason = (err: ApiError) => {
    let reason = "";
    modal.confirm({
      title: "修改了已发布的班次",
      content: (
        <div>
          <p>
            共 {err.errors.length} 个已发布的班次被修改。请填写解锁理由（会记入审计），保存后需要重新发布才生效。
          </p>
          <Input.TextArea
            autoFocus
            maxLength={200}
            aria-label="解锁理由"
            onChange={(e) => {
              reason = e.target.value;
            }}
          />
        </div>
      ),
      okText: "保存",
      cancelText: "取消",
      onOk: () => {
        if (!reason.trim()) {
          message.warning("请填写解锁理由");
          return Promise.reject(new Error("reason required"));
        }
        return save(reason.trim());
      },
    });
  };

  const publish = async () => {
    if (!pbase || !period) return;
    try {
      const done = await api.post<{ published_version: number; notify: string[] }>(`${pbase}/publish`, {
        expected_version: period.roster_version,
      });
      message.success(`已发布第 ${done.published_version} 版，需要通知 ${done.notify.length} 人`);
      await periodsQ.reload();
      await loadVersions();
    } catch (err) {
      if (err instanceof ApiError && err.code === "PUBLISH_BLOCKED") {
        modal.error({
          title: "不能发布",
          content: (
            <List
              size="small"
              header={err.detail}
              dataSource={err.errors.slice(0, 10).map((e) => e.message)}
              renderItem={(m) => <List.Item>{m}</List.Item>}
            />
          ),
        });
      } else {
        message.error(errorText(err));
        if (err instanceof ApiError && err.code === "WEEK1_DEPENDENCY_STALE") {
          await periodsQ.reload();
          await loadVersions();
        }
      }
    }
  };

  const refreshAfterRepair = useCallback(async () => {
    await reloadPeriods();
    await loadVersions();
  }, [reloadPeriods, loadVersions]);

  const finishRepairPublication = useCallback(
    async (version: number) => {
      await reloadPeriods();
      await loadVersions();
      setViewing(version);
    },
    [reloadPeriods, loadVersions, setViewing],
  );

  const adopt = async (version: number) => {
    if (!pbase || !period) return;
    try {
      await api.post(`${pbase}/rosters/${version}/adopt`, { expected_version: period.roster_version });
      message.success(`第 ${version} 版已成为当前班表`);
      await periodsQ.reload();
      await loadVersions();
      setViewing(version);
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const compare = async (other: number | null) => {
    setCompareWith(other);
    setDiff(null);
    if (other === null || !pbase || viewing === null) return;
    try {
      setDiff(await api.get<Diff>(`${pbase}/rosters/${other}/diff/${viewing}`));
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const switchVersion = (version: number) => {
    if (draft?.dirty) {
      modal.confirm({
        title: "放弃未保存的修改？",
        okText: "放弃并切换",
        cancelText: "留在当前版本",
        onOk: () => setViewing(version),
      });
    } else setViewing(version);
  };

  const onCellClick = useCallback(
    (code: string, index: number, anchor: HTMLElement) => {
      if (!draft || !roster || !pbase) return;
      setSelected({ code, index });
      if (mode === "inspect") {
        setTab("explain");
        const date = roster.dates[index] ?? "";
        if (changedCells(draft).some((c) => c.staff === code && c.index === index)) {
          setExplanation(null);
          setExplainNote("这个格子有未保存的修改，保存后可以查看依据");
          return;
        }
        setExplainNote(null);
        api
          .get<Explanation>(`${pbase}/rosters/${roster.version}/explain?staff=${encodeURIComponent(code)}&date=${date}`)
          .then(setExplanation)
          .catch((err: unknown) => message.error(errorText(err)));
        return;
      }
      if (!editable) {
        message.info(canWrite ? "只有当前版本可以修改；可以先把这个版本设为当前版本" : "当前账号只能查看");
        return;
      }
      if (mode === "lock") {
        setDraft((d) => (d ? toggleLock(d, code, index) : d));
        return;
      }
      if (isLocked(draft, code, index)) {
        message.info("这个格子已锁定，先解除锁定才能修改");
        return;
      }
      const rect = anchor.getBoundingClientRect();
      setEditor({
        code,
        index,
        top: Math.min(rect.bottom + 4, window.innerHeight - 220),
        left: Math.min(rect.left, window.innerWidth - 240),
      });
    },
    [draft, roster, pbase, mode, editable, canWrite, message],
  );

  useEffect(() => {
    if (!editor) return;
    const close = (e: KeyboardEvent) => e.key === "Escape" && setEditor(null);
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [editor]);

  // -- derived view data -------------------------------------------------------------------

  const rows: GridRow[] = useMemo(() => {
    if (!roster) return [];
    const byCode = new Map((staffQ.data ?? []).map((s) => [s.code, s]));
    const baseRows: GridRow[] = Object.keys(draft?.cells ?? roster.cells)
      .sort()
      .map((code) => {
        const s = byCode.get(code);
        return {
          code,
          name: s?.name ?? code,
          level: s?.labels?.find((l) => /^N\d$/.test(l)) ?? "",
          group: extractNursingGroup(s?.labels),
        };
      });
    return sortMode === "group" ? sortRowsByGroup(baseRows) : baseRows;
  }, [roster, draft?.cells, staffQ.data, sortMode]);

  const groupSyncMap = useMemo(
    () => (sortMode === "group" && roster && draft ? computeGroupSyncMap(rows, roster.dates, draft.cells) : undefined),
    [sortMode, roster, draft, rows],
  );

  const isPublished = period?.published_version !== null && period?.published_version !== undefined;

  const batchTargets = useMemo(() => {
    if (!batchRange) return [];
    const out: { staff: string; index: number }[] = [];
    for (let r = batchRange.r0; r <= batchRange.r1; r += 1) {
      const row = rows[r];
      if (!row) continue;
      for (let c = batchRange.c0; c <= batchRange.c1; c += 1) {
        out.push({ staff: row.code, index: c });
      }
    }
    return out;
  }, [batchRange, rows]);

  const runBatchAction = useCallback(
    (action: "fill" | "clear") => {
      if (!draft || !editable || isPublished || batchTargets.length === 0) return;
      if (action === "fill" && !batchShiftCode) return;
      const outcome = applyBatchCells(draft, batchTargets, action, batchShiftCode, batchStrategy, shifts);
      setLastBatchSkippedLocked(outcome.skippedLocked);
      if (outcome.applied > 0) {
        setDraft(outcome.draft);
        const skippedNote = outcome.skippedLocked > 0 ? `（跳过 ${outcome.skippedLocked} 个锁定格）` : "";
        message.success(`已批量${action === "fill" ? "填班" : "清除"} ${outcome.applied} 格${skippedNote}`);
      } else if (outcome.skippedLocked > 0) {
        message.info(`所选格子均受锁定保护，已跳过 ${outcome.skippedLocked} 格`);
      } else {
        message.info("按当前策略无可变更的格子");
      }
    },
    [draft, editable, isPublished, batchTargets, batchShiftCode, batchStrategy, shifts, message],
  );

  const handleShiftDragCopy = useCallback(
    (origin: { rowIndex: number; colIndex: number }, range: BatchRange) => {
      if (!draft || !editable) return;
      if (isPublished) {
        message.warning("已发布周期禁止批量快捷修改，请单击格子填写解锁理由");
        return;
      }
      const originRow = rows[origin.rowIndex];
      if (!originRow) return;
      const srcCode = draft.cells[originRow.code]?.[origin.colIndex] ?? "";
      const targets: { staff: string; index: number }[] = [];
      for (let r = range.r0; r <= range.r1; r += 1) {
        const row = rows[r];
        if (!row) continue;
        for (let c = range.c0; c <= range.c1; c += 1) {
          targets.push({ staff: row.code, index: c });
        }
      }
      const outcome = applyBatchCells(
        draft,
        targets,
        srcCode ? "fill" : "clear",
        srcCode,
        "override",
        shifts,
      );
      setLastBatchSkippedLocked(outcome.skippedLocked);
      if (outcome.applied > 0) {
        setDraft(outcome.draft);
        message.success(`已快捷复制 ${outcome.applied} 格${outcome.skippedLocked ? `（跳过 ${outcome.skippedLocked} 个锁定格）` : ""}`);
      }
    },
    [draft, editable, isPublished, rows, shifts, message],
  );

  const handleAltClearCell = useCallback(
    (code: string, index: number) => {
      if (!draft || !editable) return;
      if (isPublished) {
        message.warning("已发布周期禁止批量快捷修改，请单击格子填写解锁理由");
        return;
      }
      if (isLocked(draft, code, index)) {
        message.info("这个格子已锁定，先解除锁定才能修改");
        return;
      }
      setDraft((d) => (d ? setCell(d, code, index, "") : d));
    },
    [draft, editable, isPublished, message],
  );

  const undoLastCrossWeekCopy = useCallback(async () => {
    if (!lastCopyUndo || !pbase || !period || lastCopyUndo.periodId !== period.id) return;
    setUndoingCopy(true);
    try {
      if (lastCopyUndo.previousVersion > 0) {
        await api.post(`${pbase}/rosters/${lastCopyUndo.previousVersion}/adopt`, {
          expected_version: period.roster_version,
        });
        message.success(`已撤销跨周复制，恢复为第 ${lastCopyUndo.previousVersion} 版`);
        await periodsQ.reload();
        await loadVersions();
        setViewing(lastCopyUndo.previousVersion);
      } else {
        // previous_version == 0: write a new empty version (never call adopt(0), constitution §3.3)
        const emptyCells: Record<string, string[]> = {};
        const dateLen = period.days;
        for (const code of activeCodes) {
          emptyCells[code] = Array.from({ length: dateLen }, () => "");
        }
        const cleared = await api.post<{ version: number }>(`${pbase}/rosters`, {
          expected_version: period.roster_version,
          cells: emptyCells,
          assignments: [],
          locks: [],
          note: "撤销首次跨周复制",
        });
        message.success(`已撤销跨周复制并清空为第 ${cleared.version} 版`);
        await periodsQ.reload();
        await loadVersions();
        setViewing(cleared.version);
      }
      setLastCopyUndo(null);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setUndoingCopy(false);
    }
  }, [lastCopyUndo, pbase, period, activeCodes, periodsQ, loadVersions, setViewing, message]);

  // S34 T4 keyboard shortcuts: Escape clears selection, L toggles lock, Ctrl/Cmd+Z/Y undo/redo
  useEffect(() => {
    if (!rosterReady || viewMode !== "staff") return;
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (e.key === "Escape") {
        setBatchRange(null);
        setEditor(null);
        return;
      }
      if ((e.ctrlKey || e.metaKey) && !e.altKey) {
        const k = e.key.toLowerCase();
        if (k === "z" && !e.shiftKey && editable) {
          e.preventDefault();
          setDraft((d) => (d && canUndo(d) ? undo(d) : d));
          return;
        }
        if ((k === "y" || (k === "z" && e.shiftKey)) && editable) {
          e.preventDefault();
          setDraft((d) => (d && canRedo(d) ? redo(d) : d));
          return;
        }
      }
      if (!e.ctrlKey && !e.metaKey && !e.altKey && e.key.toLowerCase() === "l" && editable) {
        if (batchTargets.length > 0) {
          e.preventDefault();
          setDraft((d) => {
            if (!d) return d;
            let next = d;
            for (const t of batchTargets) next = toggleLock(next, t.staff, t.index);
            return next;
          });
        } else if (selected) {
          e.preventDefault();
          setDraft((d) => (d ? toggleLock(d, selected.code, selected.index) : d));
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [rosterReady, viewMode, editable, batchTargets, selected]);
  const changed = useMemo(
    () => new Set(draft ? changedCells(draft).map((c) => `${c.staff}|${c.index}`) : []),
    [draft],
  );
  const diffKeys = useMemo(() => new Set((diff?.changes ?? []).map((c) => `${c.staff}|${c.date}`)), [diff]);
  const manual = useMemo(() => {
    const out = new Set<string>();
    for (const [code, days] of Object.entries(roster?.cell_sources ?? {})) {
      for (const [date, source] of Object.entries(days)) if (source === "manual") out.add(`${code}|${date}`);
    }
    return out;
  }, [roster]);
  const holidays = useMemo(() => new Set(period?.holidays ?? []), [period]);
  const lockedFn = useCallback((code: string, index: number) => (draft ? isLocked(draft, code, index) : false), [draft]);

  const handleQuickSwap = useCallback(
    (a: SwapCellTarget, b: SwapCellTarget) => {
      setDraft((d) => {
        if (!d) return d;
        const next = swapCells(d, a, b);
        return next === d ? d : next;
      });
      message.success("已快捷对调并写入草稿，正在由服务端校验规则；支持一键撤销");
    },
    [message],
  );

  const handleExportPng = useCallback(
    async (viewedPublished: boolean) => {
      if (!roster || !draft || !period) return;
      setExportingPng(true);
      try {
        const effectiveViolations = validation ? validation.hard_violations : roster.hard_violations;
        const result = await exportRosterPng({
          wardName: session.ward.name,
          startDate: period.start_date,
          endDate: period.end_date,
          version: roster.version,
          published: viewedPublished,
          hardViolations: effectiveViolations,
          dirty: draft.dirty,
          rows,
          dates: roster.dates,
          holidays,
          cells: draft.cells,
          oncallByCell: draft.oncall,
          shifts,
        });
        message.success(
          result.isDraft
            ? `已导出班表图片（含草案水印）：${result.filename}`
            : `已导出正式班表图片：${result.filename}`,
        );
      } catch (err) {
        message.error(errorText(err));
      } finally {
        setExportingPng(false);
      }
    },
    [roster, draft, period, validation, session.ward.name, rows, holidays, shifts, message],
  );

  // -- render ------------------------------------------------------------------------------

  if (periodsQ.loading && !periodsQ.data) return <Spin />;
  const head = versions.find((v) => v.is_head);
  const viewed = versions.find((v) => v.version === viewing);
  const workflowStatus: WorkflowStatus = period?.workflow_status ?? (viewed?.published ? "published" : "draft");
  const activeApproval = isNurse ? null : (period?.active_approval ?? null);
  const needsApprovalToPublish = Boolean(
    period?.approval_required ||
      draft?.hasMultiAssignments ||
      roster?.has_multi_assignments ||
      workflowStatus === "pending_approval",
  );
  const publishBlockedByApproval = needsApprovalToPublish && workflowStatus !== "approved";
  // S40 AC-03: one primary command at a time, by workflow stage. Permissions and disabled rules unchanged.
  const approveVisible = !!(editable && canDecideApproval && workflowStatus === "pending_approval" && activeApproval);
  const publishVisible = !!(editable && canPublishWard && draft && roster && viewed);
  const publishDisabled =
    !draft || !viewed || draft.dirty || viewed.published || !viewed.publishable || publishBlockedByApproval;
  const primary = primaryCommand({ approveVisible, publishEnabled: publishVisible && !publishDisabled });

  return (
    <div className="workbench">
      {rosterReady && roster && draft && viewed && (
        <div className="status-line">
          <strong className="version-stamp">{viewed.published ? "发布版" : "草案"} v{roster.version}</strong>
          <Tag color={viewed.source === "solve" || viewed.source === "joint_solve" ? "blue" : "cyan"}>
            {VERSION_SOURCE_TEXT[viewed.source] ?? viewed.source}
          </Tag>
          {viewed.publishable ? <Tag color="green">已保存版本无违规</Tag> : <Tag color="red">有违规，不可发布</Tag>}
          {workflowStatus === "published" ? (
            <Tag color="blue" data-workflow-badge="published">{WORKFLOW_STATUS_TEXT.published}</Tag>
          ) : workflowStatus === "approved" ? (
            <Tag color="cyan" data-workflow-badge="approved">{WORKFLOW_STATUS_TEXT.approved}</Tag>
          ) : workflowStatus === "pending_approval" ? (
            <Tag color="processing" data-workflow-badge="pending_approval">{WORKFLOW_STATUS_TEXT.pending_approval}</Tag>
          ) : (
            <Tag data-workflow-badge="draft">草案（未发布）</Tag>
          )}
          {workflowStatus === "pending_approval" && editable && (
            <Tag color="warning">编辑保存将使当前审批失效</Tag>
          )}
          {period && period.published_version !== null && !viewed.published && (
            <Tag color="orange">已发布的是第 {period.published_version} 版</Tag>
          )}
          {draft.dirty && <Tag color="gold">有 {changedCells(draft).length} 格未保存</Tag>}
          {validation ? (
            <Tag color={validation.hard_violations ? "red" : "green"}>
              {validating ? "校验中…" : `当前违规 ${validation.hard_violations} 处`}
            </Tag>
          ) : (
            isNurse &&
            roster && (
              <Tag color={roster.hard_violations ? "red" : "green"}>
                {`当前违规 ${roster.hard_violations} 处`}
              </Tag>
            )
          )}
          {!isHead && head && (
            <span>
              正在查看历史版本（当前为第 {head.version} 版）
              {canWrite && (
                <Button size="small" type="link" onClick={() => void adopt(roster.version)}>
                  设为当前版本
                </Button>
              )}
            </span>
          )}
        </div>
      )}
      {!isNurse && period?.week1_dependency_stale && (
        <Alert
          type="warning"
          showIcon
          className="mb"
          data-testid="week1-dependency-stale-banner"
          title="第 1 周依赖已变更，请重验"
          description={
            period.current_week1_version !== null && period.current_week1_version !== undefined
              ? `第 1 周已发布版本已更新为第 ${period.current_week1_version} 版，当前第 2 周班表仍基于旧版本。请先重新校验后再送审或发布。`
              : "第 1 周班表已发生变更，当前第 2 周班表仍基于旧版本。请先重新校验后再送审或发布。"
          }
          action={
            canWrite && period.roster_version > 0 ? (
              <Button
                size="small"
                type="primary"
                loading={revalidatingDependency}
                data-testid="revalidate-week1-dependency"
                onClick={() => void revalidateWeek1Dependency()}
              >
                基于第 1 周重新校验
              </Button>
            ) : undefined
          }
        />
      )}
      <section className="roster-surface" data-workflow-status={workflowStatus} aria-label="班表编辑区">
        <div className="toolbar period-toolbar">
          <div className="command-group" role="group" aria-label="周期与版本">
          <Select
            className="period-select"
            placeholder="选择排班周期"
            value={period?.id}
            onChange={(id: string) => void confirmLeave().then((leave) => leave && setPeriodId(id))}
            options={periods.map((p) => ({ value: p.id, label: `${p.start_date} 至 ${p.end_date}` }))}
            aria-label="排班周期"
          />
          {canWrite && (
            <Button
              icon={<PlusOutlined />}
              onClick={() => void confirmLeave().then((leave) => leave && setPeriodModal(true))}
            >
              新建周期
            </Button>
          )}
          {versions.length > 0 && (
            <Select
              className="version-select"
              value={viewing ?? undefined}
              onChange={switchVersion}
              options={versions.map((v) => ({
                value: v.version,
                label: `第 ${v.version} 版${v.is_head ? "（当前）" : ""}`,
              }))}
              aria-label="班表版本"
            />
          )}
          </div>
          <span className="command-spacer" />
          {canWrite && period && (
          <div className="command-group" role="group" aria-label="排班生成">
            <Tooltip title={period.published_version ? "已发布的周期不能重新生成；请使用缺岗修复、换班或手动解锁" : undefined}>
              <Button
                type={primary === "generate" ? "primary" : "default"}
                icon={<ThunderboltOutlined />}
                onClick={generate}
                disabled={!!active || period.published_version !== null}
              >
                {period.roster_version ? "重新生成" : "生成班表"}
              </Button>
            </Tooltip>
          {!isNurse && (
            <Tooltip title={period.published_version ? "已发布的周期不能发起智能排班" : undefined}>
              <Button
                icon={<RocketOutlined />}
                data-testid="smart-solve-trigger"
                onClick={() => setSmartSolveOpen(true)}
                disabled={!!active || period.published_version !== null}
              >
                智能排班
              </Button>
            </Tooltip>
          )}
          {!isNurse && (
            <Tooltip title={period.published_version ? "已发布的周期不能跨周复制；请使用缺岗修复、换班或单格解锁" : undefined}>
              <Button
                icon={<CopyOutlined />}
                data-testid="cross-week-copy-trigger"
                onClick={() => setCopyModalOpen(true)}
                disabled={!!active || period.published_version !== null}
              >
                跨周复制
              </Button>
            </Tooltip>
          )}
          {period.published_version !== null && rosterReady && (
            <AbsenceWorkbench
              key={period.id}
              period={period}
              base={base}
              pbase={pbase!}
              staff={staffQ.data ?? []}
              shifts={shiftsQ.data ?? []}
              onDirtyChange={setAbsenceDirty}
              onRepairFinished={refreshAfterRepair}
              onPublished={finishRepairPublication}
            />
          )}
          </div>
          )}
          {(!isNurse || publishVisible) && (
          <div className="command-group" role="group" aria-label="审批与发布">
          {!isNurse && (
            <Button icon={<AuditOutlined />} onClick={() => setApprovalPanelOpen(true)}>
              审批记录
            </Button>
          )}
          {editable && canSubmitApproval && draft && roster && viewed && workflowStatus === "draft" && (
            <Button
              loading={approvalBusy}
              disabled={draft.dirty || viewed.published || !viewed.publishable}
              onClick={() => void submitApproval()}
            >
              送审
            </Button>
          )}
          {editable && canSubmitApproval && workflowStatus === "pending_approval" && activeApproval && (
            <Button
              icon={<RollbackOutlined />}
              loading={approvalBusy}
              onClick={() => void withdrawApproval(activeApproval.id)}
            >
              撤回送审
            </Button>
          )}
          {editable && canDecideApproval && workflowStatus === "pending_approval" && activeApproval && (
            <>
              <Button
                type={primary === "approve" ? "primary" : "default"}
                icon={<CheckOutlined />}
                loading={approvalBusy}
                onClick={() => void approveApproval(activeApproval.id)}
              >
                审批通过
              </Button>
              <Button
                danger
                icon={<CloseOutlined />}
                loading={approvalBusy}
                onClick={() => rejectApproval(activeApproval.id)}
              >
                驳回
              </Button>
            </>
          )}
          {editable && canPublishWard && draft && roster && viewed && (
            <Tooltip title={publishBlockedByApproval ? "需审批通过后方可发布" : undefined}>
              <Button
                type={primary === "publish" ? "primary" : "default"}
                icon={<SendOutlined />}
                disabled={draft.dirty || viewed.published || !viewed.publishable || publishBlockedByApproval}
                onClick={() =>
                  modal.confirm({
                    title: `发布第 ${roster.version} 版？`,
                    content: "发布后班次视为确定；之后的改动需要通过缺岗修复、换班或解锁，并重新发布。",
                    okText: "发布",
                    cancelText: "取消",
                    onOk: publish,
                  })
                }
              >
                发布
              </Button>
            </Tooltip>
          )}
          </div>
          )}
          {rosterReady && roster && viewed && (
            <div className="command-group command-group-quiet" role="group" aria-label="输出">
              <Button
                icon={<DownloadOutlined />}
                onClick={() =>
                  void download(
                    `${pbase}/rosters/${roster.version}/export.xlsx`,
                    // Same rule as the server and the print view: published and clean (S21D).
                    `排班-${period?.start_date}-第${roster.version}版${viewed.published && roster.hard_violations === 0 ? "" : "-草案"}.xlsx`,
                  ).catch((err: unknown) => message.error(errorText(err)))
                }
              >
                导出 Excel
              </Button>
              <Button
                icon={<PictureOutlined />}
                loading={exportingPng}
                data-testid="export-png-btn"
                onClick={() => void handleExportPng(Boolean(viewed.published))}
              >
                导出图片
              </Button>
              <Button
                icon={<PrinterOutlined />}
                onClick={() => window.open(`#/print/${session.ward.id}/${period?.id}/${roster.version}`, "_blank")}
              >
                打印
              </Button>
            </div>
          )}
        </div>

        <PeriodModal open={periodModal} onCancel={() => setPeriodModal(false)} onCreate={createPeriod} />

        {period && (
          <div className="workbench-view-bar" data-testid="workbench-view-bar">
            <Space wrap size="small" align="center">
              <Segmented
                size="small"
                aria-label="班表视图"
                data-testid="view-mode-switch"
                value={viewMode}
                onChange={(v) => {
                  setViewMode(v as ViewMode);
                  setBatchRange(null);
                  setEditor(null);
                }}
                options={[
                  { value: "staff", label: "按人员" },
                  { value: "swimlane", label: "按岗位泳道" },
                  { value: "monthly", label: "月汇总" },
                ]}
              />
              {viewMode === "staff" && (
                <>
                  <Segmented
                    size="small"
                    aria-label="人员排序"
                    data-testid="sort-mode-switch"
                    value={sortMode}
                    onChange={(v) => setSortMode(v as SortMode)}
                    options={[
                      { value: "code", label: "按代号" },
                      { value: "group", label: "按护理分组" },
                    ]}
                  />
                  <CardAppearancePopover value={appearance} onChange={updateAppearance} />
                  {editable && rosterReady && (
                    <Button
                      size="small"
                      icon={<SwapOutlined />}
                      data-testid="workbench-quick-swap-btn"
                      onClick={() => {
                        setEditor(null);
                        setQuickSwapOpen(true);
                      }}
                    >
                      快捷对调
                    </Button>
                  )}
                </>
              )}
            </Space>
          </div>
        )}

        {lastCopyUndo && period && lastCopyUndo.periodId === period.id && (
          <Alert
            type="success"
            showIcon
            closable
            onClose={() => setLastCopyUndo(null)}
            className="mb"
            data-testid="cross-week-copy-undo-banner"
            title={`跨周复制已完成：写入 ${lastCopyUndo.appliedCount} 格，生成第 ${lastCopyUndo.version} 版`}
            action={
              <Button
                size="small"
                loading={undoingCopy}
                data-testid="undo-cross-week-copy"
                onClick={() => void undoLastCrossWeekCopy()}
              >
                撤销本次复制
              </Button>
            }
          />
        )}

        {viewMode === "monthly" && period && (
          <MonthlyRosterView
            wardId={session.ward.id}
            initialMonth={period.start_date.slice(0, 7)}
            isNurse={isNurse}
            shifts={shifts}
            onError={(text) => message.error(text)}
          />
        )}

        {viewMode !== "monthly" && !period && (
          <Empty description={canWrite ? "还没有排班周期，请先新建周期" : "还没有排班周期"} />
        )}
        {viewMode !== "monthly" && job && active && (
          <JobProgress
            job={job}
            onCancel={canWrite ? () => void api.post<Job>(`${base}/solve-jobs/${job.id}/cancel`, {}).then(setJob) : undefined}
          />
        )}
        {viewMode !== "monthly" && job && !active && (
          <JobResult
            job={job}
            names={names}
            onClose={() => setJob(null)}
            onAdopt={
              canWrite && job.result?.roster_version && !job.result.adopted
                ? () => void adopt(job.result!.roster_version!)
                : undefined
            }
          />
        )}
        {viewMode !== "monthly" && period && viewing === null && !active && (
          <Empty description={canWrite ? "这个周期还没有班表，点击“生成班表”" : "这个周期还没有班表"} />
        )}

        {viewMode !== "monthly" && period && viewing !== null && !rosterReady && (
          <div role="status" className="mb"><Spin size="small" /> 正在加载第 {viewing} 版班表…</div>
        )}
        {viewMode !== "monthly" && rosterReady && roster && draft && viewed && (
          <>
            {viewed.stale && (
              <Alert
                type="warning"
                showIcon
                className="mb"
                title="规则、人员、请假或节假日已变化，这个版本需要重新生成"
                description="违规标记已按最新规则计算。"
              />
            )}
            <div className="legend">
              {[...shifts.values()].map((s) => (
                <span key={s.code} className="legend-item">
                  <i style={{ background: s.color }} />
                  {s.code} {s.display_name}
                </span>
              ))}
              <span className="legend-item"><i className="legend-violated" />违规</span>
              <span className="legend-item"><i className="legend-changed" />未保存</span>
              <span className="legend-item"><i className="legend-manual" />手工修改</span>
            </div>
            {viewMode === "staff" && (
              <>
                <BatchActionBar
                  selectedCount={batchTargets.length}
                  shifts={shiftsQ.data ?? []}
                  shiftCode={batchShiftCode}
                  onShiftCodeChange={setBatchShiftCode}
                  strategy={batchStrategy}
                  onStrategyChange={setBatchStrategy}
                  published={isPublished}
                  editable={editable}
                  canUndo={canUndo(draft)}
                  canRedo={canRedo(draft)}
                  lastSkippedLocked={lastBatchSkippedLocked}
                  onFill={() => runBatchAction("fill")}
                  onClear={() => runBatchAction("clear")}
                  onUndo={() => setDraft((d) => (d ? undo(d) : d))}
                  onRedo={() => setDraft((d) => (d ? redo(d) : d))}
                  onCancelSelection={() => {
                    setBatchRange(null);
                    setLastBatchSkippedLocked(0);
                  }}
                />
                <RosterGrid
                  rows={rows}
                  dates={roster.dates}
                  holidays={holidays}
                  cells={draft.cells}
                  oncallByCell={draft.oncall}
                  shifts={shifts}
                  cellMarks={validation?.cell_marks ?? {}}
                  dayMarks={validation?.day_marks ?? {}}
                  isLocked={lockedFn}
                  changed={changed}
                  diff={diffKeys}
                  manual={manual}
                  selected={selected}
                  validation={validation}
                  pending={validating}
                  onCellClick={onCellClick}
                  batchRange={batchRange}
                  onBatchRangeChange={setBatchRange}
                  onShiftDragCopy={handleShiftDragCopy}
                  onAltClearCell={handleAltClearCell}
                  density={appearance.density}
                  showHours={appearance.showHours}
                  showGroupBadge={appearance.showGroupBadge}
                  groupSyncMap={groupSyncMap}
                />
              </>
            )}
            {viewMode === "swimlane" && (
              <SwimlaneGrid
                rows={rows}
                dates={roster.dates}
                holidays={holidays}
                cells={draft.cells}
                oncallByCell={draft.oncall}
                shifts={shifts}
                onMemberClick={onCellClick}
              />
            )}
            <div className="toolbar grid-tools">
              <span className="roster-count">{rows.length} 名护士</span>
              <Segmented
                value={mode}
                onChange={(v) => {
                  setMode(v as Mode);
                  setEditor(null);
                }}
                options={[
                  { value: "edit", label: "修改", disabled: !editable },
                  { value: "lock", label: "锁定", disabled: !editable },
                  { value: "inspect", label: "查看依据" },
                ]}
                aria-label="点击格子时"
              />
              {editable && (
                <Space wrap>
                  <Tooltip title="撤销">
                    <Button aria-label="撤销" icon={<UndoOutlined />} disabled={!canUndo(draft)} onClick={() => setDraft(undo(draft))} />
                  </Tooltip>
                  <Tooltip title="重做">
                    <Button aria-label="重做" icon={<RedoOutlined />} disabled={!canRedo(draft)} onClick={() => setDraft(redo(draft))} />
                  </Tooltip>
                  <Button type="primary" icon={<SaveOutlined />} disabled={!draft.dirty} loading={saving} onClick={() => void save()}>
                    保存
                  </Button>
                  <Button
                    disabled={!draft.dirty}
                    onClick={() => setDraft(load(draft.saved.cells, roster.locks ?? [], roster.dates, roster.assignments))}
                  >
                    放弃修改
                  </Button>
                </Space>
              )}
            </div>
          </>
        )}
      </section>
      {rosterReady && roster && draft && viewed && (
        <>
          <InsightTabs
            active={tab}
            onActive={setTab}
            validation={validation}
            validating={validating}
            quality={quality}
            qualityNote={draft.dirty ? "统计基于已保存的版本，保存后更新" : null}
            explanation={explanation}
            explainNote={explainNote}
            versions={versions}
            viewing={roster.version}
            compareWith={compareWith}
            diff={diff}
            onCompare={(v) => void compare(v)}
            names={names}
          />
        </>
      )}

      {!isNurse && (
        <ApprovalPanel
          open={approvalPanelOpen}
          onClose={() => setApprovalPanelOpen(false)}
          wards={session.me.wards}
          currentWardId={session.ward.id}
          periods={periods}
          currentPeriodId={period?.id ?? null}
        />
      )}

      {canWrite && !isNurse && (
        <SmartSolveDrawer
          open={smartSolveOpen}
          onClose={() => setSmartSolveOpen(false)}
          period={period}
          shifts={shiftsQ.data ?? []}
          draftDirty={!!draft?.dirty}
          onSingleCompleted={async (fresh) => {
            await reloadPeriods();
            await loadVersions();
            if (fresh.result?.adopted && fresh.result.roster_version !== null) {
              setViewing(fresh.result.roster_version, fresh.period_id);
            }
          }}
          onJointCompleted={async (fresh) => {
            await reloadPeriods();
            await loadVersions();
            const mine =
              fresh.wards.find((w) => w.ward_id === session.ward.id && w.period_id === period?.id) ??
              fresh.wards.find((w) => w.ward_id === session.ward.id);
            if (mine?.adopted && mine.result_roster_version !== null) {
              setViewing(mine.result_roster_version, mine.period_id);
            }
          }}
          onJumpToWard={(targetWardId, targetPeriodId) => {
            if (targetWardId === session.ward.id) {
              setPeriodId(targetPeriodId);
              void reloadPeriods();
              void loadVersions();
            } else {
              void confirmLeave().then((leave) => {
                if (leave) session.selectWard(targetWardId, targetPeriodId);
              });
            }
          }}
        />
      )}

      {canWrite && !isNurse && (
        <CrossWeekCopyModal
          open={copyModalOpen}
          onClose={() => setCopyModalOpen(false)}
          wardId={session.ward.id}
          wards={session.me.wards}
          role={role}
          crossWardCopyIds={session.me.scopes?.cross_ward_copy_ward_ids ?? []}
          targetPeriod={period}
          currentWardPeriods={periods}
          onCopied={(res: CopyFromWeekResponse) => {
            if (res.no_op || res.version === null) {
              message.info("按当前策略无可复制的变更格");
              return;
            }
            if (res.hard_violations && res.hard_violations > 0) {
              message.warning(`已跨周复制 ${res.applied_count} 格（第 ${res.version} 版），存在 ${res.hard_violations} 处硬违规`);
            } else {
              message.success(`已跨周复制 ${res.applied_count} 格，生成第 ${res.version} 版`);
            }
            if (period) {
              setLastCopyUndo({
                periodId: period.id,
                version: res.version,
                previousVersion: res.previous_version,
                appliedCount: res.applied_count,
              });
            }
            void (async () => {
              await reloadPeriods();
              await loadVersions();
              if (res.version !== null) setViewing(res.version);
            })();
          }}
        />
      )}

      {rosterReady && draft && roster && pbase && editable && (
        <QuickSwapModal
          open={quickSwapOpen}
          onClose={() => setQuickSwapOpen(false)}
          wardId={session.ward.id}
          pbase={pbase}
          draft={draft}
          roster={roster}
          rows={rows}
          shifts={shifts}
          initialCell={selected}
          published={isPublished}
          onConfirmSwap={handleQuickSwap}
        />
      )}

      {rosterReady && editor && draft && roster && pbase && (
        <CellPopover
          pbase={pbase}
          wardId={session.ward.id}
          roster={roster}
          draft={draft}
          staffCode={editor.code}
          staffName={names.get(editor.code) ?? editor.code}
          dateIndex={editor.index}
          top={editor.top}
          left={editor.left}
          shifts={shifts}
          onSelectPrimary={(code) => setDraft((d) => (d ? setCell(d, editor.code, editor.index, code) : d))}
          onSelectOncall={(slot: OncallSlot, shiftCode: string | null) => {
            const iso = roster.dates[editor.index];
            if (!iso) return;
            setDraft((d) =>
              d ? setCellOncall(d, editor.code, iso, slot, shiftCode, { level: "ward", id: session.ward.id }) : d,
            );
          }}
          onClearAllOncall={() => {
            const iso = roster.dates[editor.index];
            if (!iso) return;
            setDraft((d) => {
              if (!d) return d;
              let next = d;
              for (const oc of d.oncall[`${editor.code}|${iso}`] ?? []) {
                next = setCellOncall(next, editor.code, iso, oc.slot, null);
              }
              return next;
            });
          }}
          onClose={() => setEditor(null)}
        />
      )}
    </div>
  );
}
