// Generation progress, honest result status and infeasibility diagnosis (S08 AC-08).

import { Alert, Button, Card, List, Progress, Space, Table, Tag, Typography } from "antd";

import type { Job } from "../api/types";
import { JOB_TEXT, RESULT_TEXT } from "../labels";

export function JobProgress({ job, onCancel }: { job: Job; onCancel?: () => void }) {
  const elapsed = job.elapsed_s ?? 0;
  const percent = Math.min(99, Math.round((elapsed / Math.max(1, job.time_limit_s)) * 100));
  return (
    <Alert
      type="info"
      showIcon
      className="mb"
      title={`${JOB_TEXT[job.status]}：已用 ${elapsed.toFixed(0)} 秒 / 预算 ${job.time_limit_s} 秒`}
      description={
        <Space direction="vertical" className="full">
          <Progress percent={job.status === "queued" ? 0 : percent} status="active" size="small" />
          <Typography.Text type="secondary">生成期间可以继续查看和操作其他页面。</Typography.Text>
          {onCancel && !job.cancel_requested && (
            <Button size="small" onClick={onCancel}>
              取消生成
            </Button>
          )}
          {job.cancel_requested && <Typography.Text type="warning">已请求取消，本次结果将被丢弃</Typography.Text>}
        </Space>
      }
    />
  );
}

export function JobResult({
  job,
  names,
  onAdopt,
  onClose,
}: {
  job: Job;
  names: ReadonlyMap<string, string>;
  onAdopt?: () => void;
  onClose: () => void;
}) {
  const name = (code: string) => (names.get(code) ? `${names.get(code)}（${code}）` : code);
  if (job.status === "failed") {
    return <Alert type="error" showIcon closable onClose={onClose} className="mb" title={job.error ?? "生成失败"} />;
  }
  if (job.status === "cancelled") {
    return <Alert type="info" showIcon closable onClose={onClose} className="mb" title="已取消生成，没有产生新版本" />;
  }
  const result = job.result;
  if (!result) return null;
  const status = RESULT_TEXT[result.status];
  const diagnosis = result.diagnosis;
  return (
    <div className="mb">
      <Alert
        type={status.type}
        showIcon
        closable
        onClose={onClose}
        title={status.text}
        description={
          result.roster_version !== null &&
          (result.adopted ? (
            `已成为当前班表（第 ${result.roster_version} 版）。`
          ) : (
            <Space wrap>
              <span>生成期间当前班表被修改过，结果保存为候选第 {result.roster_version} 版。</span>
              {onAdopt && (
                <Button size="small" type="primary" onClick={onAdopt}>
                  采用这个结果
                </Button>
              )}
            </Space>
          ))
        }
      />
      {diagnosis && (
        <Card size="small" title="排不出的原因" className="diagnosis">
          <Typography.Paragraph type="secondary">
            以下内容只是指引，不会自动采纳；排不出时不会给出班表。
          </Typography.Paragraph>
          <List
            size="small"
            header={<b>建议</b>}
            dataSource={diagnosis.suggestions}
            renderItem={(s) => (
              <List.Item>
                {s.text.replace(/S\d{3,}/g, (code) => name(code))}
              </List.Item>
            )}
          />
          {diagnosis.gaps.length > 0 && (
            <Table
              size="small"
              rowKey={(g) => `${g.rule_id}|${g.date}`}
              pagination={{ pageSize: 5, hideOnSinglePage: true }}
              scroll={{ x: true }}
              dataSource={diagnosis.gaps}
              columns={[
                { title: "日期", dataIndex: "date" },
                { title: "班次", render: (_, g) => g.shift_names.join("、") },
                { title: "要求", dataIndex: "required" },
                { title: "能上", dataIndex: "available" },
                { title: "缺", dataIndex: "shortfall" },
                {
                  title: "不能上的人",
                  render: (_, g) =>
                    g.excluded.map((e) => (
                      <Tag key={e.staff}>
                        {name(e.staff)}：{e.reason}
                      </Tag>
                    )),
                },
              ]}
            />
          )}
          {diagnosis.conflicts.map((c) => (
            <Alert
              key={c.rule_ids.join(",")}
              type="warning"
              className="mt"
              title="这些规则不能同时满足"
              description={c.labels.join("；")}
            />
          ))}
        </Card>
      )}
    </div>
  );
}
