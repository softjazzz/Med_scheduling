// S34 T5 / AC-07: Read-only monthly roster aggregation view with server summary, Excel export, and print link.

import { DownloadOutlined, PrinterOutlined } from "@ant-design/icons";
import { Button, DatePicker, Empty, Space, Spin, Table, Tag } from "antd";
import dayjs from "dayjs";
import { useMemo, useState } from "react";

import { api, download } from "../api/client";
import type { MonthlyRosterResponse, ShiftType } from "../api/types";
import { dayLabel } from "../labels";
import { buildOncallByCell, formatMonthlyCell, resolveMonthlyExportDescriptor } from "../printHelpers";
import { errorText, useLoad } from "../useLoad";

export interface MonthlyRosterViewProps {
  wardId: string;
  initialMonth: string;
  isNurse: boolean;
  shifts: ReadonlyMap<string, ShiftType>;
  onError: (text: string) => void;
}

export function MonthlyRosterView({
  wardId,
  initialMonth,
  isNurse,
  shifts,
  onError,
}: MonthlyRosterViewProps) {
  const [month, setMonth] = useState(initialMonth);
  const monthlyQ = useLoad(
    () => api.get<MonthlyRosterResponse>(`/wards/${wardId}/rosters/monthly?month=${encodeURIComponent(month)}`),
    [wardId, month],
  );
  const data = monthlyQ.data;

  const summaryRows = useMemo(() => {
    if (!data) return [];
    const nameMap = new Map(data.staff.map((s) => [s.code, s.name]));
    return Object.entries(data.staff_summary)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([code, entry]) => ({
        key: code,
        code,
        name: nameMap.get(code) ?? code,
        ...entry,
      }));
  }, [data]);

  const holidays = useMemo(() => new Set(data?.holidays ?? []), [data]);
  const oncallByCell = useMemo(() => buildOncallByCell(data?.assignments), [data]);
  const exportDesc = useMemo(
    () =>
      resolveMonthlyExportDescriptor({
        wardId,
        requestedMonth: month,
        isNurse,
        data,
        loading: monthlyQ.loading,
        stale: monthlyQ.stale,
      }),
    [wardId, month, isNurse, data, monthlyQ.loading, monthlyQ.stale],
  );
  const hasDraft = exportDesc.hasDraft;
  const canExport = exportDesc.canExport;

  return (
    <div className="monthly-view" data-testid="monthly-roster-view">
      <div className="toolbar" style={{ marginBottom: 12 }}>
        <Space wrap align="center">
          <span>月份：</span>
          <DatePicker
            picker="month"
            allowClear={false}
            aria-label="选择汇总月份"
            data-testid="monthly-picker"
            value={dayjs(`${month}-01`)}
            onChange={(d) => {
              if (d) setMonth(d.format("YYYY-MM"));
            }}
          />
          {data && (
            <>
              {hasDraft ? (
                <Tag color="gold" data-testid="monthly-draft-tag">含未发布草案周</Tag>
              ) : data.periods.length > 0 ? (
                <Tag color="green" data-testid="monthly-published-tag">全部已发布</Tag>
              ) : (
                <Tag>本月无排班周</Tag>
              )}
              {data.periods.map((p) => (
                <Tag key={p.id} color={p.published ? "blue" : "orange"}>
                  {p.start_date.slice(5)}~{p.end_date.slice(5)} {p.published ? `发布 v${p.version}` : `草案 v${p.version}`}
                </Tag>
              ))}
            </>
          )}
        </Space>
        <span className="command-spacer" />
        <Space wrap>
          <Button
            icon={<DownloadOutlined />}
            disabled={!canExport}
            data-testid="monthly-export-excel"
            onClick={() =>
              void download(exportDesc.url, exportDesc.filename, {
                preferServerFilename: true,
              }).catch((err: unknown) => onError(errorText(err)))
            }
          >
            导出月度 Excel
          </Button>
          <Button
            icon={<PrinterOutlined />}
            disabled={!canExport}
            data-testid="monthly-print-btn"
            onClick={() => window.open(`#/print-monthly/${wardId}/${exportDesc.month}`, "_blank")}
          >
            打印月表
          </Button>
        </Space>
      </div>

      {monthlyQ.loading && !data && <Spin />}

      {data && data.periods.length === 0 && (
        <Empty description={isNurse ? `${month} 暂无已发布班表` : `${month} 暂无排班周期数据`} />
      )}

      {data && data.periods.length > 0 && (
        <>
          <div className="monthly-grid-scroll mb" data-testid="monthly-matrix">
            <table className="monthly-table">
              <thead>
                <tr>
                  <th className="monthly-sticky-col">姓名</th>
                  {data.dates.map((iso) => {
                    const l = dayLabel(iso);
                    const src = data.day_sources[iso];
                    return (
                      <th
                        key={iso}
                        className={[
                          l.weekend || holidays.has(iso) ? "swimlane-weekend" : "",
                          src?.is_draft ? "monthly-draft-col" : "",
                        ].join(" ")}
                      >
                        <div>{Number(iso.slice(-2))}</div>
                        <div className="muted">{holidays.has(iso) ? "节" : l.weekday}</div>
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {Object.keys(data.cells)
                  .sort()
                  .map((code) => {
                    const staff = data.staff.find((s) => s.code === code);
                    return (
                      <tr key={code}>
                        <td className="monthly-sticky-col">{staff?.name ?? code}</td>
                        {(data.cells[code] ?? []).map((shiftCode, idx) => {
                          const iso = data.dates[idx] ?? "";
                          const oc = oncallByCell.get(`${code}|${iso}`) ?? [];
                          const colorKey = shiftCode || oc[0] || "";
                          const s = shifts.get(colorKey);
                          const displayText = formatMonthlyCell(shiftCode, oc, "·");
                          return (
                            <td
                              key={iso}
                              style={{
                                background: colorKey
                                  ? `color-mix(in srgb, ${s?.color ?? "#e4ebfb"} 22%, white)`
                                  : undefined,
                              }}
                            >
                              {displayText}
                            </td>
                          );
                        })}
                      </tr>
                    );
                  })}
              </tbody>
            </table>
          </div>

          <Table
            size="small"
            pagination={false}
            scroll={{ x: "max-content" }}
            dataSource={summaryRows}
            data-testid="monthly-summary-table"
            columns={[
              { title: "姓名", dataIndex: "name", key: "name", fixed: "left", width: 110 },
              { title: "代号", dataIndex: "code", key: "code", width: 76 },
              { title: "上班天数", dataIndex: "work_days", key: "work_days", width: 88 },
              { title: "休息天数", dataIndex: "rest_days", key: "rest_days", width: 88 },
              { title: "夜班", dataIndex: "nights", key: "nights", width: 70 },
              { title: "周末上班", dataIndex: "weekends", key: "weekends", width: 88 },
              { title: "节假日", dataIndex: "holidays", key: "holidays", width: 76 },
              {
                title: isNurse ? "排班工时(h)" : "计薪工时(h)",
                key: "hours",
                width: 108,
                render: (_: unknown, row) => {
                  const mins = isNurse ? (row.scheduled_minutes ?? 0) : (row.paid_minutes ?? 0);
                  return (mins / 60).toFixed(1);
                },
              },
            ]}
          />
        </>
      )}
    </div>
  );
}
