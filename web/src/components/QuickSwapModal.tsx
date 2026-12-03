// S43 Cap 4A (AC-04): Workbench direct Quick-Swap modal.
// Performs a single atomic undoable swapCells update on local draft, triggering server /validate.
// Blocks identical cells, locked cells, and cross-ward float-out / external-support slots.

import { SearchOutlined, SwapOutlined } from "@ant-design/icons";
import { Alert, Button, Modal, Select, Space, Tag, Typography } from "antd";
import { useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type { SwapCandidateItem, SwapCandidatesResponse } from "../api/s43bTypes";
import type { RosterVersion, ShiftType } from "../api/types";
import { dayLabel } from "../labels";
import type { Draft, SwapCellTarget } from "../state/draft";
import { errorText } from "../useLoad";
import type { GridRow } from "./RosterGrid";
import "./s43b.css";
import { validateQuickSwap } from "./s43bHelpers";

interface Props {
  open: boolean;
  onClose: () => void;
  wardId: string;
  pbase: string;
  draft: Draft;
  roster: RosterVersion;
  rows: readonly GridRow[];
  shifts: ReadonlyMap<string, ShiftType>;
  initialCell: { code: string; index: number } | null;
  published: boolean;
  onConfirmSwap: (a: SwapCellTarget, b: SwapCellTarget) => void;
}

export function QuickSwapModal({
  open,
  onClose,
  wardId,
  pbase,
  draft,
  roster,
  rows,
  shifts,
  initialCell,
  published,
  onConfirmSwap,
}: Props) {
  const [staffA, setStaffA] = useState<string>("");
  const [indexA, setIndexA] = useState<number>(0);
  const [staffB, setStaffB] = useState<string>("");
  const [indexB, setIndexB] = useState<number>(0);

  const [candidatesLoading, setCandidatesLoading] = useState(false);
  const [candidatesError, setCandidatesError] = useState<string | null>(null);
  const [candidates, setCandidates] = useState<SwapCandidateItem[] | null>(null);
  const [unsuitableCount, setUnsuitableCount] = useState<number>(0);

  useEffect(() => {
    if (!open) return;
    const firstCode = initialCell?.code && draft.cells[initialCell.code] ? initialCell.code : (rows[0]?.code ?? "");
    const firstIndex =
      initialCell && initialCell.index >= 0 && initialCell.index < draft.dates.length
        ? initialCell.index
        : 0;
    const secondRow = rows.find((r) => r.code !== firstCode) ?? rows[0];
    const secondCode = secondRow?.code ?? firstCode;
    const secondIndex =
      secondCode === firstCode && draft.dates.length > 1
        ? (firstIndex + 1) % draft.dates.length
        : firstIndex;

    setStaffA(firstCode);
    setIndexA(firstIndex);
    setStaffB(secondCode);
    setIndexB(secondIndex);
    setCandidates(null);
    setCandidatesError(null);
    setUnsuitableCount(0);
  }, [open, initialCell, rows, draft.cells, draft.dates.length]);

  const rowMap = useMemo(() => new Map(rows.map((r) => [r.code, r])), [rows]);

  const staffOptions = useMemo(
    () =>
      rows.map((r) => ({
        value: r.code,
        label: `${r.name}（${r.code}）`,
      })),
    [rows],
  );

  const dateOptions = useMemo(
    () =>
      draft.dates.map((iso, idx) => {
        const d = dayLabel(iso);
        return {
          value: idx,
          label: `${iso}（周${d.weekday}）`,
        };
      }),
    [draft.dates],
  );

  const validation = useMemo(
    () =>
      validateQuickSwap({
        draft,
        assignments: roster.assignments,
        wardId,
        a: { staff: staffA, index: indexA },
        b: { staff: staffB, index: indexB },
      }),
    [draft, roster.assignments, wardId, staffA, indexA, staffB, indexB],
  );

  const shiftLabel = (code: string) => {
    if (!code) return "未排班";
    const s = shifts.get(code);
    return s ? `${s.code}（${s.display_name}）` : code;
  };

  const currentShiftA = draft.cells[staffA]?.[indexA] ?? "";
  const currentShiftB = draft.cells[staffB]?.[indexB] ?? "";
  const dateA = draft.dates[indexA] ?? "";
  const dateB = draft.dates[indexB] ?? "";

  const loadCandidates = async () => {
    if (!staffA || !dateA) return;
    setCandidatesLoading(true);
    setCandidatesError(null);
    try {
      const resp = await api.get<SwapCandidatesResponse>(
        `${pbase}/swap-candidates?date=${encodeURIComponent(dateA)}&staff=${encodeURIComponent(staffA)}`,
      );
      setCandidates(resp.candidates);
      setUnsuitableCount(resp.unsuitable);
    } catch (err) {
      setCandidatesError(errorText(err));
      setCandidates(null);
    } finally {
      setCandidatesLoading(false);
    }
  };

  const handleConfirm = () => {
    if (!validation.valid) return;
    onConfirmSwap({ staff: staffA, index: indexA }, { staff: staffB, index: indexB });
    onClose();
  };

  return (
    <Modal
      open={open}
      title={
        <Space size={6}>
          <SwapOutlined />
          <span>工作台快捷对调</span>
        </Space>
      }
      width={620}
      onCancel={onClose}
      onOk={handleConfirm}
      okText="确认对调（写入草稿）"
      cancelText="取消"
      okButtonProps={{
        disabled: !validation.valid,
        ...({ "data-testid": "quick-swap-confirm-btn" } as Record<string, string>),
      }}
      destroyOnHidden
    >
      <div data-testid="quick-swap-modal">
        {published && (
          <Alert
            type="info"
            showIcon
            className="mb"
            title="当前周期已发布：对调将先写入本地草稿并实时校验，保存时须填写解锁理由并重新发布。"
          />
        )}

        <div className="s43b-quick-swap-grid">
          <div className="s43b-swap-side-card">
            <div className="s43b-swap-side-title">
              <span>格 A</span>
              <Tag color="blue" data-testid="quick-swap-shift-a">
                {shiftLabel(currentShiftA)}
              </Tag>
            </div>
            <div className="s43b-stack">
              <Select
                className="full quick-swap-staff-a"
                value={staffA || undefined}
                onChange={(v: string) => {
                  setStaffA(v);
                  setCandidates(null);
                }}
                options={staffOptions}
                placeholder="选择人员 A"
                aria-label="格 A 人员"
                data-testid="quick-swap-staff-a"
              />
              <Select
                className="full quick-swap-date-a"
                value={indexA}
                onChange={(v: number) => {
                  setIndexA(v);
                  setCandidates(null);
                }}
                options={dateOptions}
                placeholder="选择日期 A"
                aria-label="格 A 日期"
                data-testid="quick-swap-date-a"
              />
            </div>
          </div>

          <div className="s43b-swap-side-card">
            <div className="s43b-swap-side-title">
              <span>格 B</span>
              <Tag color="cyan" data-testid="quick-swap-shift-b">
                {shiftLabel(currentShiftB)}
              </Tag>
            </div>
            <div className="s43b-stack">
              <Select
                className="full quick-swap-staff-b"
                value={staffB || undefined}
                onChange={(v: string) => setStaffB(v)}
                options={staffOptions}
                placeholder="选择人员 B"
                aria-label="格 B 人员"
                data-testid="quick-swap-staff-b"
              />
              <Select
                className="full quick-swap-date-b"
                value={indexB}
                onChange={(v: number) => setIndexB(v)}
                options={dateOptions}
                placeholder="选择日期 B"
                aria-label="格 B 日期"
                data-testid="quick-swap-date-b"
              />
            </div>
          </div>
        </div>

        <div className="s43b-candidates-box">
          <Space wrap size={8} align="center">
            <Button
              size="small"
              icon={<SearchOutlined />}
              loading={candidatesLoading}
              disabled={!staffA || !dateA}
              onClick={() => void loadCandidates()}
              data-testid="quick-swap-candidates-btn"
            >
              查询同日合规换班同事（{dateA || "—"}）
            </Button>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              由服务端按当前规则实时筛选，自动排除跨区外派/入援槽位
            </Typography.Text>
          </Space>

          {candidatesError && (
            <Alert type="error" showIcon className="mt" title={candidatesError} />
          )}

          {candidates !== null && (
            <div className="s43b-candidates-list" data-testid="quick-swap-candidates-list">
              {candidates.length === 0 ? (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  当日暂无零违规同日互换同事{unsuitableCount > 0 ? `（已排除 ${unsuitableCount} 人）` : ""}
                </Typography.Text>
              ) : (
                candidates.map((c) => (
                  <Button
                    key={c.staff}
                    size="small"
                    type={staffB === c.staff && indexB === indexA ? "primary" : "default"}
                    onClick={() => {
                      setStaffB(c.staff);
                      setIndexB(indexA);
                    }}
                    data-testid={`quick-swap-candidate-${c.staff}`}
                  >
                    {(c.staff_name ?? rowMap.get(c.staff)?.name ?? c.staff)}（{c.staff} · {c.their_shift}）
                  </Button>
                ))
              )}
            </div>
          )}
        </div>

        {!validation.valid ? (
          <Alert
            type="warning"
            showIcon
            data-testid="quick-swap-validation-error"
            title={validation.reason}
          />
        ) : (
          <div className="s43b-swap-preview" data-testid="quick-swap-preview">
            <div className="s43b-swap-preview-pair">
              <Typography.Text strong>
                {rowMap.get(staffA)?.name ?? staffA}（{dateA}）
              </Typography.Text>
              <Tag>{currentShiftA || "空"}</Tag>
              <span>→</span>
              <Tag color="blue">{currentShiftB || "空"}</Tag>
            </div>
            <div className="s43b-swap-preview-pair">
              <Typography.Text strong>
                {rowMap.get(staffB)?.name ?? staffB}（{dateB}）
              </Typography.Text>
              <Tag>{currentShiftB || "空"}</Tag>
              <span>→</span>
              <Tag color="cyan">{currentShiftA || "空"}</Tag>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}
