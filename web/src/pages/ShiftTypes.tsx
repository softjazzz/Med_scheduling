import { Table, Tag } from "antd";

import { api } from "../api/client";
import type { ShiftType } from "../api/types";
import { useSession, wardPath } from "../context";
import { hours } from "../labels";
import { useLoad } from "../useLoad";

const STATE_TEXT = { work: "上班", rest: "休息", leave: "假" } as const;

export function ShiftTypes() {
  const session = useSession();
  const base = wardPath(session);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  return (
    <div className="page">
      <Table
        size="small"
        rowKey="id"
        loading={shiftsQ.loading}
        scroll={{ x: true }}
        pagination={false}
        dataSource={shiftsQ.data ?? []}
        columns={[
          {
            title: "班种",
            render: (_, s) => (
              <span>
                <i className="swatch" style={{ background: s.color }} /> {s.code} {s.display_name}
              </span>
            ),
          },
          { title: "类型", render: (_, s) => STATE_TEXT[s.state] },
          {
            title: "时段",
            render: (_, s) =>
              s.segments.map((g) => `${g.start}–${g.end}${g.day_offset ? "（次日）" : ""}`).join("，") || "—",
          },
          { title: "计入工时(时)", render: (_, s) => hours(s.paid_minutes) },
          { title: "属性", render: (_, s) => s.tags.map((t) => <Tag key={t}>{t}</Tag>) },
          { title: "院区", render: (_, s) => s.site ?? "—" },
        ]}
      />
    </div>
  );
}
