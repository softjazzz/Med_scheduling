// Violations, statistics, quality, explanation and versions (S08 AC-10, AC-12 .. AC-14).
// Every number shown here comes from the server.

import { CheckCircleFilled } from "@ant-design/icons";
import { Badge, Descriptions, List, Select, Spin, Table, Tabs, Tag, Typography } from "antd";

import type { Diff, Explanation, Quality, Validation, VersionSummary } from "../api/types";
import { CELL_SOURCE_TEXT, dayLabel, hours, PRIORITY_TEXT, stageText, VERSION_SOURCE_TEXT } from "../labels";

export interface InsightProps {
  active: string;
  onActive: (key: string) => void;
  validation: Validation | null;
  validating: boolean;
  quality: Quality | null;
  qualityNote: string | null;
  explanation: Explanation | null;
  explainNote: string | null;
  versions: VersionSummary[];
  viewing: number;
  compareWith: number | null;
  diff: Diff | null;
  onCompare: (version: number | null) => void;
  names: ReadonlyMap<string, string>;
}

export function InsightTabs(p: InsightProps) {
  const name = (code: string | null) => (code ? (p.names.get(code) ?? code) : "整个科室");
  const violations = p.validation?.violations ?? [];
  return (
    <Tabs
      activeKey={p.active}
      onChange={p.onActive}
      className="insights"
      items={[
        {
          key: "violations",
          label: (
            <span>
              校验结果 <Badge count={p.validation?.hard_violations ?? 0} overflowCount={999} showZero color={violations.length ? "#cf1322" : "#52c41a"} />
            </span>
          ),
          children: !p.validation || p.validating ? (
            <Spin />
          ) : violations.length === 0 ? (
            <div className="validation-success">
              <CheckCircleFilled aria-hidden="true" />
              <strong>没有违反必须遵守的规则</strong>
              <span>发布前将再次校验</span>
            </div>
          ) : (
            <List
              size="small"
              dataSource={violations}
              pagination={{ pageSize: 8, hideOnSinglePage: true, size: "small" }}
              renderItem={(v) => (
                <List.Item>
                  <Typography.Text type="danger">{v.label}</Typography.Text>
                  <span className="muted">
                    {name(v.staff)} · {v.dates.map((d) => dayLabel(d).day).join("–")}
                  </span>
                </List.Item>
              )}
            />
          ),
        },
        {
          key: "stats",
          label: "统计",
          children: p.quality ? <Stats quality={p.quality} names={p.names} /> : <Note text={p.qualityNote} />,
        },
        {
          key: "quality",
          label: "质量",
          children: p.quality ? <QualityView quality={p.quality} /> : <Note text={p.qualityNote} />,
        },
        {
          key: "explain",
          label: "依据",
          children: p.explanation ? (
            <div>
              <Typography.Paragraph>
                <b>{name(p.explanation.staff)}</b> {dayLabel(p.explanation.date).day}{" "}
                <Tag>{p.explanation.shift_code ?? "未排"}</Tag>
                来源：<Tag color="blue">{CELL_SOURCE_TEXT[p.explanation.source]}</Tag>
              </Typography.Paragraph>
              <List
                size="small"
                dataSource={p.explanation.reasons}
                renderItem={(r) => <List.Item>{r.text}</List.Item>}
              />
            </div>
          ) : (
            <Note text={p.explainNote ?? "切换到“查看依据”后点击格子"} />
          ),
        },
        {
          key: "versions",
          label: "版本",
          children: (
            <div>
              <div className="toolbar">
                <span>与第 {p.viewing} 版对比：</span>
                <Select
                  allowClear
                  placeholder="选择版本"
                  className="compare-select"
                  value={p.compareWith ?? undefined}
                  onChange={(v: number | undefined) => p.onCompare(v ?? null)}
                  options={p.versions
                    .filter((v) => v.version !== p.viewing)
                    .map((v) => ({ value: v.version, label: `第 ${v.version} 版` }))}
                  aria-label="对比版本"
                />
                {p.diff && (
                  <span>
                    变化 {p.diff.changed_cells} 格，涉及 {p.diff.changed_people} 人（网格中以虚线框标出）
                  </span>
                )}
              </div>
              <Table
                size="small"
                rowKey="version"
                pagination={false}
                scroll={{ x: true }}
                dataSource={p.versions}
                columns={[
                  { title: "版本", render: (_, v) => `第 ${v.version} 版${v.is_head ? "（当前）" : ""}` },
                  { title: "来源", render: (_, v) => VERSION_SOURCE_TEXT[v.source] ?? v.source },
                  {
                    title: "状态",
                    render: (_, v) => (
                      <>
                        {v.published && <Tag color="blue">已发布</Tag>}
                        {v.publishable ? <Tag color="green">无违规</Tag> : <Tag color="red">有违规，不可发布</Tag>}
                        {v.stale && <Tag color="orange">需重新生成</Tag>}
                      </>
                    ),
                  },
                  { title: "时间", render: (_, v) => new Date(v.created_at).toLocaleString("zh-CN") },
                  { title: "备注", dataIndex: "note" },
                ]}
              />
            </div>
          ),
        },
      ]}
    />
  );
}

function Note({ text }: { text: string | null }) {
  return text ? <Typography.Text type="secondary">{text}</Typography.Text> : <Spin />;
}

function Stats({ quality, names }: { quality: Quality; names: ReadonlyMap<string, string> }) {
  const rows = Object.entries(quality.staff).map(([code, s]) => ({ code, ...s }));
  const d = quality.distribution;
  const spread = (label: string, s: Quality["distribution"]["nights"]) =>
    s && (
      <Descriptions.Item label={label}>
        最少 {s.min}，最多 {s.max}，差距 {s.spread}，平均 {s.mean}
      </Descriptions.Item>
    );
  return (
    <div>
      <Descriptions size="small" column={{ xs: 1, md: 3 }} className="mb" title={`统计范围：全周期在岗的轮转人员（${d.group.length} 人）`}>
        {spread("夜班", d.nights)}
        {spread("周末上班", d.weekends)}
        {spread("节假日上班", d.holidays)}
      </Descriptions>
      <Table
        size="small"
        rowKey="code"
        scroll={{ x: true }}
        pagination={{ pageSize: 20, hideOnSinglePage: true, size: "small" }}
        dataSource={rows}
        columns={[
          { title: "姓名", render: (_, r) => names.get(r.code) ?? r.code, fixed: "left" },
          { title: "工时(时)", render: (_, r) => hours(r.paid_minutes), sorter: (a, b) => a.paid_minutes - b.paid_minutes },
          { title: "目标", render: (_, r) => hours(r.target_minutes) },
          {
            title: "偏差",
            render: (_, r) => (r.deviation_minutes === null ? "—" : `${r.deviation_minutes > 0 ? "+" : ""}${hours(r.deviation_minutes)}`),
          },
          { title: "夜班", dataIndex: "nights", sorter: (a, b) => a.nights - b.nights },
          { title: "周末", dataIndex: "weekends", sorter: (a, b) => a.weekends - b.weekends },
          { title: "节假日", dataIndex: "holidays" },
          { title: "休息", dataIndex: "rest_days" },
          {
            title: "各班次",
            render: (_, r) =>
              Object.entries(r.shift_counts)
                .map(([c, n]) => `${c}${n}`)
                .join(" "),
          },
        ]}
      />
    </div>
  );
}

function QualityView({ quality }: { quality: Quality }) {
  return (
    <div>
      <Descriptions size="small" column={{ xs: 1, md: 3 }} className="mb">
        <Descriptions.Item label="覆盖要求满足">
          {quality.coverage.met}/{quality.coverage.total}（{(quality.coverage.rate * 100).toFixed(0)}%）
        </Descriptions.Item>
        <Descriptions.Item label="意愿满足率">
          {quality.wishes.rate === null ? "无意愿" : `${(quality.wishes.rate * 100).toFixed(0)}%`}
        </Descriptions.Item>
        <Descriptions.Item label="必须遵守的规则违规">{quality.hard_violations}</Descriptions.Item>
      </Descriptions>
      <Table
        size="small"
        rowKey="rule_id"
        pagination={false}
        scroll={{ x: true }}
        dataSource={quality.rules}
        columns={[
          { title: "规则", dataIndex: "label" },
          { title: "要求", render: (_, r) => PRIORITY_TEXT[r.priority] ?? r.priority },
          {
            title: "情况",
            render: (_, r) =>
              r.satisfied ? <Tag color="green">满足</Tag> : <Tag color={r.priority === "hard" ? "red" : "orange"}>偏离 {r.measure}</Tag>,
          },
        ]}
      />
      {quality.stages.length > 0 && (
        <Typography.Paragraph type="secondary" className="mt">
          {quality.stages.map(stageText).join("；")}
        </Typography.Paragraph>
      )}
    </div>
  );
}
