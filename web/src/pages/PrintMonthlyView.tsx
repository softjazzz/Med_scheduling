// S34 T5 / AC-02: Printable monthly roster (#/print-monthly/<wardId>/<month>).

import { Button, Result, Space, Spin } from "antd";
import { useEffect } from "react";

import { api } from "../api/client";
import type { MonthlyRosterResponse, ShiftType } from "../api/types";
import { useSession } from "../context";
import { dayLabel } from "../labels";
import { buildOncallByCell, evaluatePrintMonthlyPhase } from "../printHelpers";
import { useLoad } from "../useLoad";

export function PrintMonthlyView({ wardId, month }: { wardId: string; month: string }) {
  const session = useSession();
  const isNurse = session.me.role === "nurse";
  const ward = session.me.wards.find((w) => w.id === wardId);
  const get = <T,>(path: string) => (ward ? api.get<T>(`/wards/${ward.id}${path}`) : new Promise<T>(() => undefined));
  const monthlyQ = useLoad(
    () => get<MonthlyRosterResponse>(`/rosters/monthly?month=${encodeURIComponent(month)}`),
    [ward?.id, month],
  );
  const shiftsQ = useLoad(() => get<ShiftType[]>("/shift-types"), [ward?.id]);

  const anyLoading = monthlyQ.loading || shiftsQ.loading;
  const anyStale = monthlyQ.stale || shiftsQ.stale;
  const loadError = monthlyQ.error ?? shiftsQ.error;
  const viewState = evaluatePrintMonthlyPhase({
    wardId: ward?.id,
    month,
    isNurse,
    data: monthlyQ.data,
    shiftsLoaded: Boolean(shiftsQ.data),
    anyLoading,
    anyStale,
    error: loadError,
  });
  const ready = viewState.phase === "ready";
  const data = ready ? monthlyQ.data : undefined;
  const draft = viewState.draft;

  useEffect(() => {
    if (ready && ward) {
      document.title = `${ward.name} ${month} 月度排班表（${draft ? "草案" : "已发布"}）`;
    }
  }, [ready, ward, month, draft]);

  if (viewState.phase === "forbidden") return <Result status="403" title="没有这个科室的访问权限" />;
  if (viewState.phase === "error") {
    return (
      <Result
        status="error"
        title="加载月度排班打印数据失败"
        subTitle={viewState.error}
        extra={
          <Space>
            <Button
              type="primary"
              onClick={() => {
                void monthlyQ.reload();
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
  if (!ready || !data) return <Spin fullscreen />;

  const names = new Map(data.staff.map((s) => [s.code, s.name]));
  const colors = new Map((shiftsQ.data ?? []).map((s) => [s.code, s.color]));
  const holidays = new Set(data.holidays);
  const oncallByCell = buildOncallByCell(data.assignments);

  return (
    <div className="print-view" data-testid="print-monthly-view">
      {draft && (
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
        {data.ward_name} {data.month} 月度排班表
        <span className="draft-note">{draft ? "（草案：含未发布周或违规）" : "（已发布）"}</span>
      </h2>
      <table className="print-table">
        <thead>
          <tr>
            <th>姓名</th>
            {data.dates.map((d) => {
              const l = dayLabel(d);
              return (
                <th key={d} className={l.weekend || holidays.has(d) ? "weekend" : ""}>
                  {Number(d.slice(-2))}
                  <br />
                  {holidays.has(d) ? "节" : l.weekday}
                </th>
              );
            })}
            <th>上班</th>
            <th>夜班</th>
            <th>工时(h)</th>
          </tr>
        </thead>
        <tbody>
          {Object.keys(data.cells)
            .sort()
            .map((code) => {
              const sum = data.staff_summary[code];
              const mins = isNurse ? (sum?.scheduled_minutes ?? 0) : (sum?.paid_minutes ?? 0);
              return (
                <tr key={code}>
                  <td className="print-name">{names.get(code) ?? code}</td>
                  {(data.cells[code] ?? []).map((v, i) => {
                    const iso = data.dates[i] ?? "";
                    const oc = oncallByCell.get(`${code}|${iso}`) ?? [];
                    const bg = colors.get(v || oc[0] || "");
                    return (
                      <td key={i} style={{ background: bg }}>
                        {v && oc.length > 0 ? (
                          <span className="print-dual">
                            <span className="print-primary">{v}</span>
                            <span className="print-sep"> + </span>
                            <span className="print-oncall">{oc.join(" + ")}</span>
                          </span>
                        ) : oc.length > 0 ? (
                          <span className="print-oncall">{oc.join(" + ")}</span>
                        ) : (
                          v
                        )}
                      </td>
                    );
                  })}
                  <td>{sum?.work_days ?? 0}</td>
                  <td>{sum?.nights ?? 0}</td>
                  <td>{(mins / 60).toFixed(1)}</td>
                </tr>
              );
            })}
        </tbody>
      </table>
    </div>
  );
}
