// Staff x dates grid (S08 AC-09): sticky header and name column, virtualised rows.
// Marks (violations), sources, diffs and totals come from the server; nothing is computed here.

import { LockFilled } from "@ant-design/icons";
import { useVirtualizer } from "@tanstack/react-virtual";
import { memo, useRef } from "react";

import type { Cells, OncallEntry, ShiftType, Validation } from "../api/types";
import { dayLabel } from "../labels";
import { dayCountRows, staffTotalText } from "./gridTotals";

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
}

const ROW_HEIGHT = 41;
const NAME_WIDTH = "var(--roster-name-width, 132px)";
const CELL_WIDTH = 46;
const TOTAL_WIDTH = 48;

interface VirtualRowProps {
  row: GridRow;
  start: number;
  template: string;
  width: string;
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
        <span className="staff-emblem" data-tone={row.code.charCodeAt(row.code.length - 1) % 3} aria-hidden="true">护</span>
        <span className="name">{row.name}</span>
        <span className="meta">{row.level}</span>
      </div>
      {dates.map((iso, index) => {
        const value = codes[index] ?? "";
        const shift = shifts.get(value);
        const oncallList = props.oncallByCell?.[`${row.code}|${iso}`];
        const hasOncall = !!oncallList && oncallList.length > 0;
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
        const ocText = hasOncall ? oncallList.map((o) => o.shift_code).join("+") : "";
        const baseName = shift?.display_name ?? (value || "未排");
        const label = `${row.name} ${dayLabel(iso).day} ${hasOncall ? `${baseName} + ${ocText}` : baseName}`;
        return (
          <button
            key={iso}
            type="button"
            role="gridcell"
            className={cls}
            data-cell={`${row.code}|${iso}`}
            aria-label={label}
            title={marks?.length ? `违反：${marks.join("；")}` : label}
            onClick={(e) => props.onCellClick(row.code, index, e.currentTarget)}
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
      <StaffTotals code={row.code} name={row.name} validation={props.validation} pending={props.pending} />
    </div>
  );
});

function StaffTotals(p: { code: string; name: string; validation: Validation | null; pending: boolean }) {
  const t = staffTotalText(p.validation, p.code, p.pending);
  const cls = `grid-total ${p.pending ? "pending" : ""}`;
  return (
    <>
      <div className={`${cls} total-nights`} role="gridcell" data-total={`${p.code}|nights`} aria-label={`${p.name} 夜班 ${t.nights}`}>
        {t.nights}
      </div>
      <div className={`${cls} total-hours`} role="gridcell" data-total={`${p.code}|hours`} aria-label={`${p.name} 工时 ${t.hours}`}>
        {t.hours}
      </div>
    </>
  );
}

export const RosterGrid = memo(function RosterGrid(props: GridProps) {
  const { rows, dates, holidays, dayMarks, shifts, validation, pending } = props;
  const scrollRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 8,
  });
  const template = `${NAME_WIDTH} repeat(${dates.length}, minmax(${CELL_WIDTH}px, 1fr)) repeat(2, ${TOTAL_WIDTH}px)`;
  const width = `max(100%, calc(${NAME_WIDTH} + ${dates.length * CELL_WIDTH + 2 * TOTAL_WIDTH}px))`;
  const countRows = dayCountRows(shifts, dates, validation, pending);

  return (
    <div
      className="grid-scroll"
      ref={scrollRef}
      role="grid"
      aria-rowcount={rows.length + 1 + countRows.length}
      data-staff-rows={rows.length}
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
        <div className="grid-total-head total-nights" role="columnheader">夜班</div>
        <div className="grid-total-head total-hours" role="columnheader" title="计入工时（小时）">工时</div>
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
            <div className="grid-total-blank total-nights" />
            <div className="grid-total-blank total-hours" />
          </div>
        ))}
      </div>
    </div>
  );
});
