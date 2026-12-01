// Staff x dates grid (S08 AC-09; S34 T4/T5 batch selection, modifiers, appearance, group sync):
// sticky header and name column, virtualised rows.
// Marks (violations), sources, diffs and totals come from the server; nothing is computed here.

import { LockFilled } from "@ant-design/icons";
import { useVirtualizer } from "@tanstack/react-virtual";
import { memo, useEffect, useRef } from "react";

import type { Cells, OncallEntry, ShiftType, Validation } from "../api/types";
import { dayLabel } from "../labels";
import type { GridDensity, GroupSyncState } from "./appearance";
import { dayCountRows, staffTotalText } from "./gridTotals";

export interface GridRow {
  code: string;
  name: string;
  level: string;
  group?: string;
}

export interface BatchRange {
  r0: number;
  r1: number;
  c0: number;
  c1: number;
}

export interface GridProps {
  rows: GridRow[];
  dates: string[];
  holidays: ReadonlySet<string>;
  cells: Cells;
  oncallByCell?: Record<string, OncallEntry[]>;
  shifts: ReadonlyMap<string, ShiftType>;
  cellMarks: Record<string, Record<string, string[]>>;
  dayMarks: Record<string, string[]>;
  isLocked: (code: string, index: number) => boolean;
  changed: ReadonlySet<string>; // `${code}|${index}` edited but unsaved
  diff: ReadonlySet<string>; // `${code}|${date}` different from the compared version
  manual: ReadonlySet<string>; // `${code}|${date}` manually edited in the saved version
  selected: { code: string; index: number } | null;
  validation: Validation | null; // latest server check: totals (S24 AC-03)
  pending: boolean; // a newer check is on its way; totals are not current
  onCellClick: (code: string, index: number, anchor: HTMLElement) => void;
  // S34 T4/T5 optional extensions (defaults keep 100% S25/S08 compatibility)
  batchRange?: BatchRange | null;
  onBatchRangeChange?: (range: BatchRange | null) => void;
  onShiftDragCopy?: (origin: { rowIndex: number; colIndex: number }, range: BatchRange) => void;
  onAltClearCell?: (code: string, index: number) => void;
  density?: GridDensity;
  showHours?: boolean;
  showGroupBadge?: boolean;
  groupSyncMap?: ReadonlyMap<string, GroupSyncState>;
}

const ROW_HEIGHT_COMFORTABLE = 41;
const ROW_HEIGHT_COMPACT = 34;
const NAME_WIDTH = "var(--roster-name-width, 132px)";
const CELL_WIDTH = 46;
const TOTAL_WIDTH = 48;

interface VirtualRowProps {
  row: GridRow;
  rowIndex: number;
  rowHeight: number;
  start: number;
  template: string;
  width: string;
  showHours: boolean;
  showGroupBadge: boolean;
  rowBatchCols: readonly [number, number] | null;
  grid: GridProps;
  onCellMouseDown: (e: React.MouseEvent, rowIndex: number, colIndex: number) => void;
  onCellMouseEnter: (rowIndex: number, colIndex: number) => void;
  onCellClickInternal: (e: React.MouseEvent<HTMLButtonElement>, rowIndex: number, colIndex: number, code: string) => void;
}

// Scrolling changes the visible range, not the data of rows that remain visible.
// Full grid props invalidate a row on edits/marks/selection; no partial comparator.
const VirtualRow = memo(function VirtualRow({
  row,
  rowIndex,
  rowHeight,
  start,
  template,
  width,
  showHours,
  showGroupBadge,
  rowBatchCols,
  grid: props,
  onCellMouseDown,
  onCellMouseEnter,
  onCellClickInternal,
}: VirtualRowProps) {
  const { dates, cells, shifts, cellMarks, groupSyncMap } = props;
  const codes = cells[row.code] ?? [];
  return (
    <div
      className="grid-row"
      role="row"
      style={{ gridTemplateColumns: template, transform: `translateY(${start}px)`, height: rowHeight, width }}
    >
      <div className="grid-name" role="rowheader" title={`${row.name}（${row.code}）`}>
        <span className="staff-emblem" data-tone={row.code.charCodeAt(row.code.length - 1) % 3} aria-hidden="true">护</span>
        <span className="name">{row.name}</span>
        <span className="meta">{row.level}</span>
        {showGroupBadge && row.group && <span className="staff-group-tag">{row.group}</span>}
      </div>
      {dates.map((iso, index) => {
        const value = codes[index] ?? "";
        const shift = shifts.get(value);
        const oncallList = props.oncallByCell?.[`${row.code}|${iso}`];
        const hasOncall = !!oncallList && oncallList.length > 0;
        const marks = cellMarks[row.code]?.[iso];
        const locked = props.isLocked(row.code, index);
        const isSelected = props.selected?.code === row.code && props.selected.index === index;
        const inBatch = rowBatchCols !== null && index >= rowBatchCols[0] && index <= rowBatchCols[1];
        const groupSync = groupSyncMap?.get(`${row.code}|${iso}`);
        const day = dayLabel(iso);
        const cls = [
          "grid-cell",
          // S40 AC-04: column tint only; no extra layers per cell.
          props.holidays.has(iso) ? "holiday" : day.weekend ? "weekend" : "",
          marks?.length ? "violated" : "",
          props.changed.has(`${row.code}|${index}`) ? "changed" : "",
          props.diff.has(`${row.code}|${iso}`) ? "diffed" : "",
          props.manual.has(`${row.code}|${iso}`) ? "manual" : "",
          isSelected ? "selected" : "",
          inBatch ? "batch-selected" : "",
        ].join(" ");
        const ocText = hasOncall ? oncallList.map((o) => o.shift_code).join("+") : "";
        const baseName = shift?.display_name ?? (value || "未排");
        const label = `${row.name} ${day.day} ${hasOncall ? `${baseName} + ${ocText}` : baseName}`;
        return (
          <button
            key={iso}
            type="button"
            role="gridcell"
            className={cls}
            data-cell={`${row.code}|${iso}`}
            data-batch-selected={inBatch ? "true" : undefined}
            data-group-sync={groupSync}
            aria-label={label}
            title={marks?.length ? `违反：${marks.join("；")}` : label}
            onMouseDown={(e) => onCellMouseDown(e, rowIndex, index)}
            onMouseEnter={() => onCellMouseEnter(rowIndex, index)}
            onClick={(e) => onCellClickInternal(e, rowIndex, index, row.code)}
          >
            {!hasOncall ? (
              <span
                className="shift-pill"
                data-caption={dates.length <= 7 && shift?.state === "work" ? shift.display_name.replace(/班$/, "") : undefined}
                style={{ background: `color-mix(in srgb, ${shift?.color ?? "#e4ebfb"} 18%, white)` }}
              >
                {value || "·"}
              </span>
            ) : value ? (
              <span
                className="shift-pill dual-pill"
                data-primary-code={value}
                data-oncall-code={ocText}
                data-oncall-slot={oncallList[0]!.slot}
                style={{ background: `color-mix(in srgb, ${shift?.color ?? "#e4ebfb"} 18%, white)` }}
              >
                <span className="pill-primary">{value}</span>
                <span className="pill-divider">|</span>
                <span className="pill-oncall">{ocText}</span>
              </span>
            ) : (
              <span
                className="shift-pill oncall-only-pill"
                data-oncall-code={ocText}
                data-oncall-slot={oncallList[0]!.slot}
                style={{ background: `color-mix(in srgb, ${shifts.get(oncallList[0]!.shift_code)?.color ?? "#e4ebfb"} 22%, white)` }}
              >
                {ocText}
              </span>
            )}
            {locked && <LockFilled className="lock-icon" aria-label="已锁定" />}
          </button>
        );
      })}
      <StaffTotals code={row.code} name={row.name} validation={props.validation} pending={props.pending} showHours={showHours} />
    </div>
  );
});

function StaffTotals(p: { code: string; name: string; validation: Validation | null; pending: boolean; showHours: boolean }) {
  const t = staffTotalText(p.validation, p.code, p.pending);
  const cls = `grid-total ${p.pending ? "pending" : ""}`;
  return (
    <>
      <div
        className={`${cls} total-nights`}
        style={p.showHours ? undefined : { right: 0 }}
        role="gridcell"
        data-total={`${p.code}|nights`}
        aria-label={`${p.name} 夜班 ${t.nights}`}
      >
        {t.nights}
      </div>
      {p.showHours && (
        <div className={`${cls} total-hours`} role="gridcell" data-total={`${p.code}|hours`} aria-label={`${p.name} 工时 ${t.hours}`}>
          {t.hours}
        </div>
      )}
    </>
  );
}

export const RosterGrid = memo(function RosterGrid(props: GridProps) {
  const {
    rows,
    dates,
    holidays,
    dayMarks,
    shifts,
    validation,
    pending,
    batchRange = null,
    onBatchRangeChange,
    onShiftDragCopy,
    onAltClearCell,
    density = "comfortable",
    showHours = true,
    showGroupBadge = false,
  } = props;
  const rowHeight = density === "compact" ? ROW_HEIGHT_COMPACT : ROW_HEIGHT_COMFORTABLE;
  const scrollRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => rowHeight,
    overscan: 8,
  });

  useEffect(() => {
    virtualizer.measure();
  }, [rowHeight, virtualizer]);

  // Zero-jitter drag refs: non-drag mouse moves cause zero state updates or re-renders.
  const dragOriginRef = useRef<{ rowIndex: number; colIndex: number; shiftKey: boolean; moved: boolean } | null>(null);
  const lastHoverKeyRef = useRef<string | null>(null);
  const lastRangeRef = useRef<BatchRange | null>(null);
  const suppressClickRef = useRef(false);
  const callbacksRef = useRef({ onBatchRangeChange, onShiftDragCopy, onAltClearCell, selected: props.selected, rows });
  callbacksRef.current = { onBatchRangeChange, onShiftDragCopy, onAltClearCell, selected: props.selected, rows };

  useEffect(() => {
    const onMouseUp = () => {
      const origin = dragOriginRef.current;
      if (!origin) return;
      dragOriginRef.current = null;
      lastHoverKeyRef.current = null;
      const range = lastRangeRef.current;
      lastRangeRef.current = null;
      if (origin.moved && range) {
        suppressClickRef.current = true;
        if (origin.shiftKey && callbacksRef.current.onShiftDragCopy) {
          callbacksRef.current.onShiftDragCopy({ rowIndex: origin.rowIndex, colIndex: origin.colIndex }, range);
          callbacksRef.current.onBatchRangeChange?.(null);
        }
      }
    };
    window.addEventListener("mouseup", onMouseUp);
    return () => window.removeEventListener("mouseup", onMouseUp);
  }, []);

  const handleCellMouseDown = (e: React.MouseEvent, rowIndex: number, colIndex: number) => {
    if (e.button !== 0 || e.altKey || !callbacksRef.current.onBatchRangeChange) return;
    dragOriginRef.current = { rowIndex, colIndex, shiftKey: e.shiftKey, moved: false };
    lastHoverKeyRef.current = `${rowIndex}|${colIndex}`;
    lastRangeRef.current = { r0: rowIndex, r1: rowIndex, c0: colIndex, c1: colIndex };
  };

  const handleCellMouseEnter = (rowIndex: number, colIndex: number) => {
    const origin = dragOriginRef.current;
    if (!origin) return;
    const hoverKey = `${rowIndex}|${colIndex}`;
    if (hoverKey === lastHoverKeyRef.current) return;
    lastHoverKeyRef.current = hoverKey;
    origin.moved = true;
    const nextRange: BatchRange = {
      r0: Math.min(origin.rowIndex, rowIndex),
      r1: Math.max(origin.rowIndex, rowIndex),
      c0: Math.min(origin.colIndex, colIndex),
      c1: Math.max(origin.colIndex, colIndex),
    };
    lastRangeRef.current = nextRange;
    callbacksRef.current.onBatchRangeChange?.(nextRange);
  };

  const handleCellClickInternal = (
    e: React.MouseEvent<HTMLButtonElement>,
    rowIndex: number,
    colIndex: number,
    code: string,
  ) => {
    if (suppressClickRef.current) {
      suppressClickRef.current = false;
      return;
    }
    if (e.altKey && callbacksRef.current.onAltClearCell) {
      e.preventDefault();
      callbacksRef.current.onAltClearCell(code, colIndex);
      return;
    }
    if (e.shiftKey && callbacksRef.current.onBatchRangeChange) {
      e.preventDefault();
      const sel = callbacksRef.current.selected;
      const anchorRow = sel ? callbacksRef.current.rows.findIndex((r) => r.code === sel.code) : -1;
      const rA = anchorRow >= 0 ? anchorRow : rowIndex;
      const cA = sel && anchorRow >= 0 ? sel.index : colIndex;
      callbacksRef.current.onBatchRangeChange({
        r0: Math.min(rA, rowIndex),
        r1: Math.max(rA, rowIndex),
        c0: Math.min(cA, colIndex),
        c1: Math.max(cA, colIndex),
      });
      return;
    }
    if (batchRange && callbacksRef.current.onBatchRangeChange) {
      callbacksRef.current.onBatchRangeChange(null);
    }
    props.onCellClick(code, colIndex, e.currentTarget);
  };

  const totalCols = showHours ? 2 : 1;
  const template = `${NAME_WIDTH} repeat(${dates.length}, minmax(${CELL_WIDTH}px, 1fr)) repeat(${totalCols}, ${TOTAL_WIDTH}px)`;
  const width = `max(100%, calc(${NAME_WIDTH} + ${dates.length * CELL_WIDTH + totalCols * TOTAL_WIDTH}px))`;
  const countRows = dayCountRows(shifts, dates, validation, pending);

  return (
    <div
      className={`grid-scroll ${density === "compact" ? "grid-compact" : ""}`}
      ref={scrollRef}
      role="grid"
      aria-rowcount={rows.length + 1 + countRows.length}
      data-staff-rows={rows.length}
      data-density={density}
    >
      <div className="grid-header" style={{ gridTemplateColumns: template, width }} role="row">
        <div className="grid-corner" role="columnheader">
          护士（职级）
        </div>
        {dates.map((iso) => {
          const label = dayLabel(iso);
          const marks = dayMarks[iso];
          const cls = [
            "grid-day",
            label.weekend ? "weekend" : "",
            holidays.has(iso) ? "holiday" : "",
            marks?.length ? "violated" : "",
          ].join(" ");
          return (
            <div
              key={iso}
              className={cls}
              role="columnheader"
              title={marks?.length ? `当天违反：${marks.join("；")}` : undefined}
            >
              <span title={iso}>{dates.length <= 7 ? Number(iso.slice(-2)) : label.day}</span>
              <span className="weekday">{holidays.has(iso) ? "节" : `周${label.weekday}`}</span>
            </div>
          );
        })}
        <div className="grid-total-head total-nights" style={showHours ? undefined : { right: 0 }} role="columnheader">夜班</div>
        {showHours && (
          <div className="grid-total-head total-hours" role="columnheader" title="计入工时（小时）">工时</div>
        )}
      </div>
      <div style={{ height: virtualizer.getTotalSize(), width, position: "relative" }}>
        {virtualizer.getVirtualItems().map((item) => {
          const row = rows[item.index];
          if (!row) return null;
          const rowBatchCols: readonly [number, number] | null =
            batchRange && item.index >= batchRange.r0 && item.index <= batchRange.r1
              ? [batchRange.c0, batchRange.c1]
              : null;
          return (
            <VirtualRow
              key={row.code}
              row={row}
              rowIndex={item.index}
              rowHeight={rowHeight}
              start={item.start}
              template={template}
              width={width}
              showHours={showHours}
              showGroupBadge={showGroupBadge}
              rowBatchCols={rowBatchCols}
              grid={props}
              onCellMouseDown={handleCellMouseDown}
              onCellMouseEnter={handleCellMouseEnter}
              onCellClickInternal={handleCellClickInternal}
            />
          );
        })}
      </div>
      <div className="grid-footer" style={{ width }} role="rowgroup" aria-label="每日人数">
        {countRows.map((r) => (
          <div key={r.code} className="grid-count-row" style={{ gridTemplateColumns: template }} role="row">
            <div className="grid-count-name" role="rowheader">
              {r.name} 人数
            </div>
            {r.cells.map((c) => (
              <div
                key={c.iso}
                className={`grid-count ${c.violated ? "violated" : ""} ${pending ? "pending" : ""}`}
                role="gridcell"
                data-count={`${c.iso}|${r.code}`}
                aria-label={`${dayLabel(c.iso).day} ${r.name} ${c.text} 人`}
              >
                {c.text}
              </div>
            ))}
            <div className="grid-total-blank total-nights" style={showHours ? undefined : { right: 0 }} />
            {showHours && <div className="grid-total-blank total-hours" />}
          </div>
        ))}
      </div>
    </div>
  );
});
