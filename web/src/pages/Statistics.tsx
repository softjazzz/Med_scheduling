// Multi-period statistics and fairness ledgers (S14 AC-11, AC-12). All figures come
// from the server.

import { AccountBookOutlined, DownloadOutlined, EditOutlined, FundProjectionScreenOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  DatePicker,
  Empty,
  InputNumber,
  Modal,
  Radio,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import dayjs, { type Dayjs } from "dayjs";
import { useMemo, useState } from "react";

import { api, download } from "../api/client";
import type { Staff } from "../api/types";
import { useSession, wardPath } from "../context";
import { hours } from "../labels";
import { errorText, useLoad } from "../useLoad";

interface StaffTotals {
  paid_minutes?: number;
  scheduled_minutes?: number;
  work_days: number;
  rest_days: number;
  nights: number;
  weekends: number;
  holidays: number;
  shift_counts: Record<string, number>;
}

interface Stats {
  from: string;
  to: string;
  note: string;
  periods: { id: string; start_date: string; end_date: string; roster_version: number; published: boolean }[];
  staff: Record<string, StaffTotals>;
  ledgers: Record<string, Record<string, number>>;
}

interface Ledgers {
  window: "year" | "rolling_12m";
  keys: { key: string; rules: string[]; in_rules: boolean; opening: { as_of: string; counts: Record<string, number> } | null }[];
}

export function Statistics() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const [range, setRange] = useState<[Dayjs, Dayjs]>([dayjs().startOf("year"), dayjs().endOf("year")]);
  const from = range[0].format("YYYY-MM-DD");
  const to = range[1].format("YYYY-MM-DD");
  const statsQ = useLoad(() => api.get<Stats>(`${base}/statistics?from=${from}&to=${to}`), [base, from, to]);
  const ledgersQ = useLoad(() => api.get<Ledgers>(`${base}/ledgers`), [base]);
  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff?include_archived=true`), [base]);
  const names = useMemo(() => new Map((staffQ.data ?? []).map((s) => [s.code, s.name])), [staffQ.data]);
  const [opening, setOpening] = useState<{ key: string; asOf: Dayjs; counts: Record<string, number> } | null>(null);
  const [saving, setSaving] = useState(false);

  const stats = statsQ.data;
  const keys = Object.keys(stats?.ledgers ?? {}).sort();
  const shiftCodes = [...new Set(Object.values(stats?.staff ?? {}).flatMap((s) => Object.keys(s.shift_counts)))].sort();
  const rows = Object.keys({ ...(stats?.staff ?? {}), ...(keys.length ? stats?.ledgers[keys[0]!] : {}) })
    .sort()
    .map((code) => ({ code, totals: stats?.staff[code] }));

  const refreshAll = async () => {
    await session.refreshMe();
    await Promise.all([ledgersQ.reload(), statsQ.reload()]);
  };

  const setWindow = async (window: Ledgers["window"]) => {
    try {
      await api.patch(`${base}/settings`, { expected_version: session.ward.config_version, ledger_window: window });
      message.success("统计窗口已修改，已生成的班表需要重新生成");
      await refreshAll();
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const saveOpening = async () => {
    if (!opening) return;
    setSaving(true);
    try {
      const counts = Object.fromEntries(Object.entries(opening.counts).filter(([, n]) => n > 0));
      await api.put(`${base}/ledgers/${encodeURIComponent(opening.key)}/opening`, {
        expected_version: session.ward.config_version,
        as_of: opening.asOf.format("YYYY-MM-DD"),
        counts,
      });
      message.success("期初值已保存");
      setOpening(null);
      await refreshAll();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="page">
      <div className="toolbar">
        <DatePicker.RangePicker
          value={range}
          allowClear={false}
          onChange={(v) => v && v[0] && v[1] && setRange([v[0], v[1]])}
          aria-label="统计范围"
        />
        <Button
          icon={<DownloadOutlined />}
          onClick={() =>
            void download(`${base}/statistics.xlsx?from=${from}&to=${to}`, `统计-${from}-${to}.xlsx`).catch((err: unknown) =>
              message.error(errorText(err)),
            )
          }
        >
          导出 Excel
        </Button>
        <Button
          icon={<AccountBookOutlined />}
          data-testid="statistics-hours-payroll-link"
          onClick={() => {
            window.location.hash = "#/hours-payroll";
          }}
        >
          工时、调休与夜班费
        </Button>
        <Button
          icon={<FundProjectionScreenOutlined />}
          data-testid="statistics-org-reports-link"
          onClick={() => {
            window.location.hash = "#/org-reports";
          }}
        >
          组织报表与院内接口
        </Button>
      </div>
      {stats && (
        <Alert
          type="info"
          showIcon
          className="mb"
          title={stats.note}
          description={
            stats.periods.length ? (
              <Space wrap>
                包含周期：
                {stats.periods.map((p) => (
                  <Tag key={p.id}>
                    {p.start_date} 至 {p.end_date}（第 {p.roster_version} 版）
                  </Tag>
                ))}
              </Space>
            ) : (
              "范围内还没有已生成班表的周期"
            )
          }
        />
      )}
      <Table
        size="small"
        rowKey="code"
        loading={statsQ.loading}
        scroll={{ x: true }}
        pagination={{ pageSize: 50, hideOnSinglePage: true }}
        dataSource={rows}
        locale={{ emptyText: <Empty description="没有数据" /> }}
        columns={[
          { title: "姓名", fixed: "left", render: (_, r) => `${names.get(r.code) ?? r.code}（${r.code}）` },
          { title: "工时(时)", render: (_, r) => (r.totals ? hours(r.totals.paid_minutes ?? r.totals.scheduled_minutes ?? 0) : "—") },
          { title: "上班", render: (_, r) => r.totals?.work_days ?? "—" },
          { title: "休息", render: (_, r) => r.totals?.rest_days ?? "—" },
          { title: "夜班", render: (_, r) => r.totals?.nights ?? "—" },
          { title: "周末", render: (_, r) => r.totals?.weekends ?? "—" },
          { title: "节假日", render: (_, r) => r.totals?.holidays ?? "—" },
          ...shiftCodes.map((c) => ({
            title: c,
            render: (_: unknown, r: (typeof rows)[number]) => r.totals?.shift_counts[c] ?? 0,
          })),
          ...keys.map((k) => ({
            title: `台账：${k}`,
            render: (_: unknown, r: (typeof rows)[number]) => <b data-ledger={`${k}|${r.code}`}>{stats?.ledgers[k]?.[r.code] ?? 0}</b>,
          })),
        ]}
      />

      <Card size="small" title="公平台账设置" className="mt">
        <Typography.Paragraph type="secondary">
          台账由“次数均衡”规则中的“跨周期台账”名称定义。新周期排班时，系统按台账累计数均衡，欠账的人会多排、超额的人会少排。
        </Typography.Paragraph>
        <Space wrap className="mb">
          <span>统计窗口：</span>
          <Radio.Group
            value={ledgersQ.data?.window}
            disabled={!session.canWrite}
            onChange={(e) => void setWindow(e.target.value as Ledgers["window"])}
            options={[
              { value: "year", label: "按自然年清零" },
              { value: "rolling_12m", label: "滚动 12 个月" },
            ]}
          />
        </Space>
        {ledgersQ.data && ledgersQ.data.keys.length === 0 ? (
          <Empty description="还没有台账：在规则中给“次数均衡”规则填写台账名称" image={Empty.PRESENTED_IMAGE_SIMPLE} />
        ) : (
          <Table
            size="small"
            rowKey="key"
            pagination={false}
            scroll={{ x: true }}
            dataSource={ledgersQ.data?.keys ?? []}
            columns={[
              { title: "台账", dataIndex: "key" },
              { title: "使用它的规则", render: (_, k) => (k.rules.length ? k.rules.join("、") : <Tag>规则中已不再使用</Tag>) },
              {
                title: "期初值",
                render: (_, k) =>
                  k.opening ? `截至 ${k.opening.as_of}，${Object.keys(k.opening.counts).length} 人` : "未录入",
              },
              ...(session.canWrite
                ? [
                    {
                      title: "操作",
                      render: (_: unknown, k: Ledgers["keys"][number]) => (
                        <Button
                          size="small"
                          icon={<EditOutlined />}
                          onClick={() =>
                            setOpening({
                              key: k.key,
                              asOf: k.opening ? dayjs(k.opening.as_of) : dayjs().subtract(1, "day"),
                              counts: { ...(k.opening?.counts ?? {}) },
                            })
                          }
                        >
                          录入期初值
                        </Button>
                      ),
                    },
                  ]
                : []),
            ]}
          />
        )}
      </Card>

      <Modal
        open={!!opening}
        title={`期初值：${opening?.key ?? ""}`}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        onOk={saveOpening}
        onCancel={() => setOpening(null)}
        destroyOnHidden
      >
        {opening && (
          <div>
            <Typography.Paragraph type="secondary">
              期初值是截至某天、系统之外的历史次数。只有在这一天之后开始的周期，才会在此基础上继续累计。
            </Typography.Paragraph>
            <Space className="mb">
              截至
              <DatePicker value={opening.asOf} allowClear={false} onChange={(d) => d && setOpening({ ...opening, asOf: d })} aria-label="截至日期" />
            </Space>
            <Table
              size="small"
              rowKey="code"
              pagination={false}
              scroll={{ x: "max-content", y: 360 }}
              dataSource={(staffQ.data ?? []).filter((s) => !s.archived)}
              columns={[
                { title: "姓名", render: (_, s) => `${s.name}（${s.code}）` },
                {
                  title: "次数",
                  render: (_, s) => (
                    <InputNumber
                      min={0}
                      size="small"
                      value={opening.counts[s.code] ?? 0}
                      aria-label={`${s.code} 期初次数`}
                      onChange={(v) => setOpening({ ...opening, counts: { ...opening.counts, [s.code]: v ?? 0 } })}
                    />
                  ),
                },
              ]}
            />
          </div>
        )}
      </Modal>
    </div>
  );
}
