// Printable roster (S08 AC-15). All rows, no virtualisation. Only a published version
// without hard violations prints without the draft mark, as in the Excel export (S21D).

import { Button, Result, Space, Spin } from "antd";
import { useEffect } from "react";

import { api } from "../api/client";
import type { Period, RosterVersion, ShiftType, Staff } from "../api/types";
import { useSession } from "../context";
import { dayLabel } from "../labels";
import { evaluatePrintViewPhase } from "../printHelpers";
import { useLoad } from "../useLoad";

export function PrintView({ wardId, periodId, version }: { wardId?: string; periodId: string; version: number }) {
  const session = useSession();
  // The link names its ward, so a new tab whose session defaults to another ward still
  // reads the right data; the ward name comes from the server's ward list.
  const ward = wardId ? session.me.wards.find((w) => w.id === wardId) : session.ward;
  const base = `/wards/${ward?.id ?? ""}`;
  // A ward outside the session's list is never requested.
  const get = <T,>(path: string) => (ward ? api.get<T>(base + path) : new Promise<T>(() => undefined));
  const periodQ = useLoad(() => get<Period>(`/periods/${periodId}`), [base, periodId]);
  const rosterQ = useLoad(() => get<RosterVersion>(`/periods/${periodId}/rosters/${version}`), [base, periodId, version]);
  const staffQ = useLoad(() => get<Staff[]>("/staff?include_archived=true"), [base]);
  const shiftsQ = useLoad(() => get<ShiftType[]>("/shift-types"), [base]);
  const anyLoading = periodQ.loading || rosterQ.loading || staffQ.loading || shiftsQ.loading;
  const loadError = periodQ.error ?? rosterQ.error ?? staffQ.error ?? shiftsQ.error;
  const viewState = evaluatePrintViewPhase({
    wardId: ward?.id,
    periodId,
    version,
    period: periodQ.data,
    roster: rosterQ.data,
    staffLoaded: Boolean(staffQ.data),
    shiftsLoaded: Boolean(shiftsQ.data),
    anyLoading,
    anyLoadingOrStale:
      anyLoading || periodQ.stale || rosterQ.stale || staffQ.stale || shiftsQ.stale,
    error: loadError,
  });
  const ready = viewState.phase === "ready";
  const published = viewState.published;

  useEffect(() => {
    if (ready && ward) document.title = `${ward.name} 排班表（${published ? "已发布" : "草案"}）`;
  }, [ready, ward, published]);

  if (viewState.phase === "forbidden") return <Result status="403" title="没有这个科室的访问权限" />;
  if (viewState.phase === "error") {
    return (
      <Result
        status="error"
        title="加载排班打印数据失败"
        subTitle={viewState.error}
        extra={
          <Space>
            <Button
              type="primary"
              onClick={() => {
                void periodQ.reload();
                void rosterQ.reload();
                void staffQ.reload();
                void shiftsQ.reload();
              }}
            >
              重试
            </Button>
            <Button
              onClick={() => {
                window.location.hash = "#/";
              }}
            >
              返回
            </Button>
          </Space>
        }
      />
    );
  }
  if (!ready || !ward) return <Spin fullscreen />;
  const roster = rosterQ.data!;
  const period = periodQ.data!;
  const names = new Map(staffQ.data!.map((s) => [s.code, s.name]));
  const colors = new Map(shiftsQ.data!.map((s) => [s.code, s.color]));
  const holidays = new Set(period.holidays);
  const oncallByCell = new Map<string, string[]>();
  for (const item of roster.assignments ?? []) {
    if (item.slot === "primary") continue;
    const k = `${item.staff}|${item.date}`;
    const list = oncallByCell.get(k) ?? [];
    list.push(item.shift_code);
    oncallByCell.set(k, list);
  }
  const reasons = [
    period.published_version !== version ? "未发布" : null,
    roster.hard_violations > 0 ? `有 ${roster.hard_violations} 处违规，不可发布` : null,
  ].filter(Boolean);
  return (
    <div className="print-view">
      {!published && (
        <div className="watermark" aria-hidden>
          草案
        </div>
      )}
      <div className="print-actions">
        <Button type="primary" onClick={() => window.print()}>
          打印
        </Button>
      </div>
      <h2>
        {ward.name} {period.start_date} 至 {period.end_date} 排班表
        <span className="draft-note">{published ? "（已发布）" : `（草案：${reasons.join("；")}）`}</span>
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
                {(roster.cells[code] ?? []).map((v, i) => {
                  const iso = roster.dates[i] ?? "";
                  const oc = oncallByCell.get(`${code}|${iso}`) ?? [];
                  return (
                    <td key={i} style={{ background: colors.get(v) }}>
                      {oc.length > 0 && v ? (
                        <span className="print-dual">
                          <span className="print-primary">{v}</span>
                          <span className="print-sep"> / </span>
                          <span className="print-oncall">{oc.join("+")}</span>
                        </span>
                      ) : oc.length > 0 ? (
                        <span className="print-oncall">{oc.join("+")}</span>
                      ) : (
                        v
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  );
}
