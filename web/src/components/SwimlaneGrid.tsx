// S34 T5 / AC-05: Shift/post swimlane view showing daily assigned nurses per shift/oncall lane.

import { Tag } from "antd";
import { useMemo } from "react";

import type { Cells, OncallEntry, ShiftType } from "../api/types";
import { dayLabel } from "../labels";
import type { GridRow } from "./RosterGrid";

export interface SwimlaneGridProps {
  rows: GridRow[];
  dates: string[];
  holidays: ReadonlySet<string>;
  cells: Cells;
  oncallByCell?: Record<string, OncallEntry[]>;
  shifts: ReadonlyMap<string, ShiftType>;
  onMemberClick?: (code: string, index: number, anchor: HTMLElement) => void;
}

interface LaneDef {
  key: string;
  label: string;
  code: string;
  color: string;
  isOncall: boolean;
}

export function SwimlaneGrid({
  rows,
  dates,
  holidays,
  cells,
  oncallByCell,
  shifts,
  onMemberClick,
}: SwimlaneGridProps) {
  const nameByCode = useMemo(() => new Map(rows.map((r) => [r.code, r.name])), [rows]);

  const { lanes, matrix } = useMemo(() => {
    const orderedShifts = [...shifts.values()].filter((s) => !s.archived).sort((a, b) => a.sort_order - b.sort_order);
    const workLanes: LaneDef[] = [];
    const restLanes: LaneDef[] = [];
    const oncallCodes = new Set<string>();

    for (const list of Object.values(oncallByCell ?? {})) {
      for (const item of list) oncallCodes.add(item.shift_code);
    }

    for (const s of orderedShifts) {
      const def: LaneDef = {
        key: `primary:${s.code}`,
        label: `${s.code} ${s.display_name}`,
        code: s.code,
        color: s.color,
        isOncall: false,
      };
      if (s.state === "work") workLanes.push(def);
      else restLanes.push(def);
    }

    const oncallLanes: LaneDef[] = [...oncallCodes].sort().map((code) => {
      const s = shifts.get(code);
      return {
        key: `oncall:${code}`,
        label: `听班 ${code}${s ? ` ${s.display_name}` : ""}`,
        code,
        color: s?.color ?? "#e6f4ff",
        isOncall: true,
      };
    });

    const allLanes = [...workLanes, ...oncallLanes, ...restLanes];
    const grid = new Map<string, string[][]>();
    for (const lane of allLanes) {
      grid.set(
        lane.key,
        dates.map(() => []),
      );
    }

    for (const row of rows) {
      const rowCells = cells[row.code] ?? [];
      for (let i = 0; i < dates.length; i += 1) {
        const code = rowCells[i] ?? "";
        if (code) {
          const bucket = grid.get(`primary:${code}`);
          if (bucket) bucket[i]!.push(row.code);
        }
        const iso = dates[i]!;
        const ocList = oncallByCell?.[`${row.code}|${iso}`];
        if (ocList) {
          for (const oc of ocList) {
            const bucket = grid.get(`oncall:${oc.shift_code}`);
            if (bucket) bucket[i]!.push(row.code);
          }
        }
      }
    }

    return { lanes: allLanes, matrix: grid };
  }, [rows, dates, cells, oncallByCell, shifts]);

  return (
    <div className="swimlane-scroll" data-testid="swimlane-grid" role="region" aria-label="按岗位泳道视图">
      <table className="swimlane-table">
        <thead>
          <tr>
            <th className="swimlane-head-lane">岗位 / 班次</th>
            {dates.map((iso) => {
              const l = dayLabel(iso);
              return (
                <th key={iso} className={l.weekend || holidays.has(iso) ? "swimlane-weekend" : undefined}>
                  <div>{dates.length <= 7 ? Number(iso.slice(-2)) : l.day}</div>
                  <div className="muted">{holidays.has(iso) ? "节" : `周${l.weekday}`}</div>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {lanes.map((lane) => {
            const cols = matrix.get(lane.key) ?? [];
            return (
              <tr key={lane.key} data-swimlane={lane.key}>
                <td className="swimlane-lane-name">
                  <span
                    className="swimlane-dot"
                    style={{ background: lane.color }}
                    aria-hidden="true"
                  />
                  <span>{lane.label}</span>
                </td>
                {dates.map((iso, index) => {
                  const members = cols[index] ?? [];
                  return (
                    <td key={iso} className="swimlane-cell" data-swimlane-cell={`${lane.key}|${iso}`}>
                      <div className="swimlane-cell-head">
                        <Tag bordered={false} color={members.length > 0 ? "blue" : "default"}>
                          {members.length}人
                        </Tag>
                      </div>
                      <div className="swimlane-pills">
                        {members.map((staffCode) => (
                          <button
                            key={staffCode}
                            type="button"
                            className="swimlane-member-pill"
                            style={{ background: `color-mix(in srgb, ${lane.color} 22%, white)` }}
                            data-swimlane-member={`${staffCode}|${iso}`}
                            onClick={(e) => onMemberClick?.(staffCode, index, e.currentTarget)}
                          >
                            {nameByCode.get(staffCode) ?? staffCode}
                          </button>
                        ))}
                      </div>
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
