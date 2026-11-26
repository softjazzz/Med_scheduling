// S34 T4: Floating batch action bar shown above the grid when >= 2 cells are selected.

import { ClearOutlined, CloseOutlined, LockOutlined, RedoOutlined, UndoOutlined } from "@ant-design/icons";
import { Button, Select, Space, Tag, Tooltip } from "antd";

import type { ConflictStrategy, ShiftType } from "../api/types";

export const CONFLICT_STRATEGY_OPTIONS: { value: ConflictStrategy; label: string }[] = [
  { value: "override", label: "覆盖未锁定" },
  { value: "skip_filled", label: "跳过已有工作班" },
  { value: "empty_only", label: "仅填纯空白" },
];

export interface BatchActionBarProps {
  selectedCount: number;
  shifts: ShiftType[];
  shiftCode: string;
  onShiftCodeChange: (code: string) => void;
  strategy: ConflictStrategy;
  onStrategyChange: (strategy: ConflictStrategy) => void;
  published: boolean;
  editable: boolean;
  canUndo: boolean;
  canRedo: boolean;
  lastSkippedLocked: number;
  onFill: () => void;
  onClear: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onCancelSelection: () => void;
}

export function BatchActionBar({
  selectedCount,
  shifts,
  shiftCode,
  onShiftCodeChange,
  strategy,
  onStrategyChange,
  published,
  editable,
  canUndo,
  canRedo,
  lastSkippedLocked,
  onFill,
  onClear,
  onUndo,
  onRedo,
  onCancelSelection,
}: BatchActionBarProps) {
  if (selectedCount < 2) return null;
  const writeDisabled = !editable || published;
  const disabledReason = published
    ? "已发布周期受强保护，禁止批量覆写；请单击格子填写解锁理由修改"
    : !editable
      ? "当前为只读状态或历史版本"
      : undefined;

  return (
    <div className="batch-action-bar" role="region" aria-label="批量填班操作条" data-testid="batch-action-bar">
      <Space wrap size="small" align="center">
        <Tag color="blue" data-testid="batch-selected-count">
          已框选 {selectedCount} 格
        </Tag>
        {published && (
          <Tag color="orange" icon={<LockOutlined />} data-testid="batch-published-guard">
            已发布周期受强保护，禁止批量修改
          </Tag>
        )}
        <Select
          size="small"
          style={{ width: 136 }}
          aria-label="批量班次"
          data-testid="batch-shift-select"
          value={shiftCode || undefined}
          onChange={onShiftCodeChange}
          disabled={writeDisabled}
          options={shifts
            .filter((s) => !s.archived)
            .map((s) => ({ value: s.code, label: `${s.code} ${s.display_name}` }))}
        />
        <Select
          size="small"
          style={{ width: 146 }}
          aria-label="冲突策略"
          data-testid="batch-strategy-select"
          value={strategy}
          onChange={onStrategyChange}
          disabled={writeDisabled}
          options={CONFLICT_STRATEGY_OPTIONS}
        />
        <Tooltip title={disabledReason}>
          <Button
            size="small"
            type="primary"
            disabled={writeDisabled || !shiftCode}
            data-testid="batch-fill-btn"
            onClick={onFill}
          >
            批量填班
          </Button>
        </Tooltip>
        <Tooltip title={disabledReason}>
          <Button
            size="small"
            icon={<ClearOutlined />}
            disabled={writeDisabled}
            data-testid="batch-clear-btn"
            onClick={onClear}
          >
            批量清除
          </Button>
        </Tooltip>
        <Button size="small" icon={<UndoOutlined />} disabled={!canUndo} onClick={onUndo} data-testid="batch-undo-btn">
          撤销
        </Button>
        <Button size="small" icon={<RedoOutlined />} disabled={!canRedo} onClick={onRedo} data-testid="batch-redo-btn">
          重做
        </Button>
        {lastSkippedLocked > 0 && (
          <Tag color="gold" icon={<LockOutlined />} data-testid="batch-skipped-locked">
            已跳过 {lastSkippedLocked} 个锁定格
          </Tag>
        )}
        <Button size="small" type="text" icon={<CloseOutlined />} onClick={onCancelSelection} data-testid="batch-cancel-btn">
          取消选区
        </Button>
      </Space>
    </div>
  );
}
