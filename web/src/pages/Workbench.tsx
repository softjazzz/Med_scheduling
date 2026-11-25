// Head nurse workbench (S08 AC-08 .. AC-16, AC-19).

import {
  DownloadOutlined,
  PlusOutlined,
  PrinterOutlined,
  RedoOutlined,
  SaveOutlined,
  SendOutlined,
  ThunderboltOutlined,
  UndoOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Empty, Input, List, Segmented, Select, Space, Spin, Tag, Tooltip } from "antd";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api, ApiError, download } from "../api/client";
import type {
  Diff,
  Explanation,
  Job,
  Period,
  Quality,
  RosterVersion,
  ShiftType,
  Staff,
  Validation,
  VersionSummary,
} from "../api/types";
import { InsightTabs } from "../components/InsightTabs";
import { AbsenceWorkbench } from "../components/AbsenceWorkbench";
import { PeriodModal } from "../components/PeriodModal";
import { JobProgress, JobResult } from "../components/ResultPanel";
import { type GridRow, RosterGrid } from "../components/RosterGrid";
import { VERSION_SOURCE_TEXT } from "../labels";
import { useSession, wardPath } from "../context";
import {
  canLegacySave,
  canRedo,
  canUndo,
  changedCells,
  type Draft,
  isLocked,
  load,
  redo,
  setCell,
  toggleLock,
  undo,
} from "../state/draft";
import { errorText, useLoad } from "../useLoad";

type Mode = "edit" | "lock" | "inspect";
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
  const [saving, setSaving] = useState(false);
  const [absenceDirty, setAbsenceDirty] = useState(false);

  const shifts = useMemo(() => new Map((shiftsQ.data ?? []).map((s) => [s.code, s])), [shiftsQ.data]);
  // Active staff missing from a version (e.g. added after it was generated) get empty rows,
  // so the server's "no shift assigned" marks are visible and can be fixed.
  const activeCodes = useMemo(
    () => (staffQ.data ?? []).filter((s) => !s.archived).map((s) => s.code),
    [staffQ.data],
  );
  const names = useMemo(() => new Map((staffQ.data ?? []).map((s) => [s.code, s.name])), [staffQ.data]);
  const isHead = !!period && viewing !== null && viewing === period.roster_version;
  const rosterReady = !!roster && !!draft && rosterSource === pbase && roster.version === viewing;
  const multiReadOnly = !!roster?.has_multi_assignments;
  const editable = canWrite && isHead && rosterReady && !multiReadOnly;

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
    setDraft(load(cells, roster.locks ?? [], roster.dates));
  }, [roster, activeCodes]);

  // -- instant validation (server side, latest request wins) ------------------------------

  const seq = useRef(0);
  const draftCells = draft?.cells;
  useEffect(() => {
    if (!pbase || !draftCells || !roster || isNurse) return;
    const id = ++seq.current;
    setValidating(true);
    const timer = setTimeout(() => {
      api
        .query<Validation>(`${pbase}/rosters/validate`, { base_version: roster.version, cells: draftCells })
        .then((v) => id === seq.current && setValidation(v))
        .catch((err: unknown) => id === seq.current && message.error(errorText(err)))
        .finally(() => id === seq.current && setValidating(false));
    }, VALIDATE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [pbase, draftCells, roster, isNurse, message]);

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

  const createPeriod = async (body: { start_date: string; end_date: string; holidays: string[] }) => {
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
    if (!pbase || !draft || !period || !canLegacySave(roster)) return;
    setSaving(true);
    try {
      const saved = await api.post<{ version: number; hard_violations: number }>(`${pbase}/rosters`, {
        expected_version: period.roster_version,
        cells: draft.cells,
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
      } else message.error(errorText(err));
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
    return Object.keys(draft?.cells ?? roster.cells)
      .sort()
      .map((code) => {
        const s = byCode.get(code);
        return { code, name: s?.name ?? code, level: s?.labels?.find((l) => /^N\d$/.test(l)) ?? "" };
      });
  }, [roster, draft?.cells, staffQ.data]);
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

  // -- render ------------------------------------------------------------------------------

  if (periodsQ.loading && !periodsQ.data) return <Spin />;
  const head = versions.find((v) => v.is_head);
  const viewed = versions.find((v) => v.version === viewing);

  return (
    <div className="workbench">
      {rosterReady && roster && draft && viewed && (
        <div className="status-line">
          <strong className="version-stamp">{viewed.published ? "发布版" : "草案"} v{roster.version}</strong>
          <Tag color={viewed.source === "solve" ? "blue" : "cyan"}>
            {VERSION_SOURCE_TEXT[viewed.source] ?? viewed.source}
          </Tag>
          {viewed.publishable ? <Tag color="green">已保存版本无违规</Tag> : <Tag color="red">有违规，不可发布</Tag>}
          {viewed.published ? <Tag color="blue">已发布</Tag> : <Tag>草案（未发布）</Tag>}
          {multiReadOnly && <Tag color="purple">含多班/听班安排（暂为只读）</Tag>}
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
      <section className="roster-surface" aria-label="班表编辑区">
        <div className="toolbar period-toolbar">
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
          <span className="command-spacer" />
          {canWrite && period && (
            <Tooltip title={period.published_version ? "已发布的周期不能重新生成；请使用缺岗修复、换班或手动解锁" : undefined}>
              <Button
                type="primary"
                icon={<ThunderboltOutlined />}
                onClick={generate}
                disabled={!!active || period.published_version !== null}
              >
                {period.roster_version ? "重新生成" : "生成班表"}
              </Button>
            </Tooltip>
          )}
          {canWrite && period && period.published_version !== null && rosterReady && (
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
          {editable && draft && roster && viewed && (
            <Button
              icon={<SendOutlined />}
              disabled={draft.dirty || viewed.published || !viewed.publishable}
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
          )}
          {rosterReady && roster && viewed && (
            <Space wrap>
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
                icon={<PrinterOutlined />}
                onClick={() => window.open(`#/print/${session.ward.id}/${period?.id}/${roster.version}`, "_blank")}
              >
                打印
              </Button>
            </Space>
          )}
        </div>

        <PeriodModal open={periodModal} onCancel={() => setPeriodModal(false)} onCreate={createPeriod} />

        {!period && (
          <Empty description={canWrite ? "还没有排班周期，请先新建周期" : "还没有排班周期"} />
        )}
        {job && active && (
          <JobProgress
            job={job}
            onCancel={canWrite ? () => void api.post<Job>(`${base}/solve-jobs/${job.id}/cancel`, {}).then(setJob) : undefined}
          />
        )}
        {job && !active && (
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
        {period && viewing === null && !active && (
          <Empty description={canWrite ? "这个周期还没有班表，点击“生成班表”" : "这个周期还没有班表"} />
        )}

        {period && viewing !== null && !rosterReady && (
          <div role="status" className="mb"><Spin size="small" /> 正在加载第 {viewing} 版班表…</div>
        )}
        {rosterReady && roster && draft && viewed && (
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
            <RosterGrid
              rows={rows}
              dates={roster.dates}
              holidays={holidays}
              cells={draft.cells}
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
            />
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
                  <Button disabled={!draft.dirty} onClick={() => setDraft(load(draft.saved.cells, roster.locks ?? [], roster.dates))}>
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

      {rosterReady && editor && draft && (
        <>
          <div className="editor-mask" onClick={() => setEditor(null)} />
          <div className="cell-editor" style={{ top: editor.top, left: editor.left }} role="dialog" aria-label="选择班次">
            <div className="cell-editor-title">
              {names.get(editor.code) ?? editor.code} · {roster?.dates[editor.index]}
            </div>
            <div className="cell-editor-options">
              {[...shifts.values()].map((s) => (
                <button
                  key={s.code}
                  type="button"
                  className="shift-option"
                  style={{ borderColor: s.color }}
                  onClick={() => {
                    setDraft(setCell(draft, editor.code, editor.index, s.code));
                    setEditor(null);
                  }}
                >
                  <i style={{ background: s.color }} />
                  {s.code} {s.display_name}
                </button>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
