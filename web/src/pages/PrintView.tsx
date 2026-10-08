// Printable roster with a draft watermark (S08 AC-15). All rows, no virtualisation.

import { Button, Spin } from "antd";
import { useEffect } from "react";

import { api } from "../api/client";
import type { Period, RosterVersion, ShiftType, Staff } from "../api/types";
import { useSession, wardPath } from "../context";
import { dayLabel } from "../labels";
import { useLoad } from "../useLoad";

export function PrintView({ periodId, version }: { periodId: string; version: number }) {
  const session = useSession();
  const base = wardPath(session);
  const periodQ = useLoad(() => api.get<Period>(`${base}/periods/${periodId}`), [base, periodId]);
  const rosterQ = useLoad(
    () => api.get<RosterVersion>(`${base}/periods/${periodId}/rosters/${version}`),
    [base, periodId, version],
  );
  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff?include_archived=true`), [base]);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  const ready = periodQ.data && rosterQ.data && staffQ.data && shiftsQ.data;

  useEffect(() => {
    if (ready) document.title = `${session.ward.name} 排班表（草案）`;
  }, [ready, session.ward.name]);

  if (!ready) return <Spin fullscreen />;
  const roster = rosterQ.data!;
  const names = new Map(staffQ.data!.map((s) => [s.code, s.name]));
  const colors = new Map(shiftsQ.data!.map((s) => [s.code, s.color]));
  const holidays = new Set(periodQ.data!.holidays);
  return (
    <div className="print-view">
      <div className="watermark" aria-hidden>
        草案
      </div>
      <div className="print-actions">
        <Button type="primary" onClick={() => window.print()}>
          打印
        </Button>
      </div>
      <h2>
        {session.ward.name} {periodQ.data!.start_date} 至 {periodQ.data!.end_date} 排班表
        <span className="draft-note">（草案，未发布{roster.publishable ? "" : "；有违规，不可发布"}）</span>
      </h2>
      <table className="print-table">
        <thead>
          <tr>
            <th>姓名</th>
            {roster.dates.map((d) => {
              const l = dayLabel(d);
              return (
                <th key={d} className={l.weekend || holidays.has(d) ? "weekend" : ""}>
                  {l.day}
                  <br />
                  {holidays.has(d) ? "节" : l.weekday}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {Object.keys(roster.cells)
            .sort()
            .map((code) => (
              <tr key={code}>
                <td className="print-name">{names.get(code) ?? code}</td>
                {(roster.cells[code] ?? []).map((v, i) => (
                  <td key={i} style={{ background: colors.get(v) }}>
                    {v}
                  </td>
                ))}
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  );
}
