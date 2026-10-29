// Staff x dates grid (S08 AC-09): sticky header and name column, virtualised rows.
// Marks (violations), sources and diffs come from the server; nothing is computed here.

import { LockFilled } from "@ant-design/icons";
import { useVirtualizer } from "@tanstack/react-virtual";
import { memo, useRef } from "react";

import type { Cells, ShiftType } from "../api/types";
import { dayLabel } from "../labels";

export interface GridRow {
  code: string;
  name: string;
  level: string;
}

export interface GridProps {
  rows: GridRow[];
  dates: string[];
  holidays: ReadonlySet<string>;
  cells: Cells;
  shifts: ReadonlyMap<string, ShiftType>;
  cellMarks: Record<string, Record<string, string[]>>;
  dayMarks: Record<string, string[]>;
  isLocked: (code: string, index: number) => boolean;
  changed: ReadonlySet<string>; // `${code}|${index}` edited but unsaved
  diff: ReadonlySet<string>; // `${code}|${date}` different from the compared version
  manual: ReadonlySet<string>; // `${code}|${date}` manually edited in the saved version
  selected: { code: string; index: number } | null;
  onCellClick: (code: string, index: number, anchor: HTMLElement) => void;
}

const ROW_HEIGHT = 34;
const NAME_WIDTH = 132;
const CELL_WIDTH = 46;

function textColor(hex: string | undefined): string {
  if (!hex || hex.length !== 7) return "#1f1f1f";
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return r * 0.299 + g * 0.587 + b * 0.114 > 150 ? "#1f1f1f" : "#ffffff";
}

interface VirtualRowProps {
  row: GridRow;
  start: number;
  template: string;
  width: number;
  grid: GridProps;
}

// Scrolling changes the visible range, not the data of rows that remain visible.
// Full grid props invalidate a row on edits/marks/selection; no partial comparator.
const VirtualRow = memo(function VirtualRow({ row, start, template, width, grid: props }: VirtualRowProps) {
  const { dates, cells, shifts, cellMarks } = props;
  const codes = cells[row.code] ?? [];
  return (
    <div
      className="grid-row"
      role="row"
      style={{ gridTemplateColumns: template, transform: `translateY(${start}px)`, height: ROW_HEIGHT, width }}
    >
      <div className="grid-name" role="rowheader" title={`${row.name}（${row.code}）`}>
        <span className="name">{row.name}</span>
        <span className="meta">{row.code} {row.level}</span>
      </div>
      {dates.map((iso, index) => {
        const value = codes[index] ?? "";
        const shift = shifts.get(value);
        const marks = cellMarks[row.code]?.[iso];
        const locked = props.isLocked(row.code, index);
        const isSelected = props.selected?.code === row.code && props.selected.index === index;
        const cls = [
          "grid-cell", marks?.length ? "violated" : "",
          props.changed.has(`${row.code}|${index}`) ? "changed" : "",
          props.diff.has(`${row.code}|${iso}`) ? "diffed" : "",
          props.manual.has(`${row.code}|${iso}`) ? "manual" : "",
          isSelected ? "selected" : "",
        ].join(" ");
        const label = `${row.name} ${dayLabel(iso).day} ${shift?.display_name ?? (value || "未排")}`;
        return (
          <button
            key={iso}
            type="button"
            role="gridcell"
            className={cls}
            data-cell={`${row.code}|${iso}`}
            aria-label={label}
            title={marks?.length ? `违反：${marks.join("；")}` : label}
            style={{ background: shift?.color, color: textColor(shift?.color) }}
            onClick={(e) => props.onCellClick(row.code, index, e.currentTarget)}
          >
            {value || "·"}
            {locked && <LockFilled className="lock-icon" aria-label="已锁定" />}
          </button>
        );
      })}
    </div>
  );
});

export const RosterGrid = memo(function RosterGrid(props: GridProps) {
  const { rows, dates, holidays, dayMarks } = props;
  const scrollRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 8,
  });
  const template = `${NAME_WIDTH}px repeat(${dates.length}, ${CELL_WIDTH}px)`;
  const width = NAME_WIDTH + dates.length * CELL_WIDTH;

  return (
    <div className="grid-scroll" ref={scrollRef} role="grid" aria-rowcount={rows.length + 1}>
      <div className="grid-header" style={{ gridTemplateColumns: template, width }} role="row">
        <div className="grid-corner" role="columnheader">
          人员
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
              <span>{label.day}</span>
              <span className="weekday">{holidays.has(iso) ? "节" : label.weekday}</span>
            </div>
          );
        })}
      </div>
      <div style={{ height: virtualizer.getTotalSize(), width, position: "relative" }}>
        {virtualizer.getVirtualItems().map((item) => {
          const row = rows[item.index];
          if (!row) return null;
          return (
            <VirtualRow
              key={row.code}
              row={row}
              start={item.start}
              template={template}
              width={width}
              grid={props}
            />
          );
        })}
      </div>
    </div>
  );
});
