// History import and pattern hypotheses (S04 AC-09). Patterns and their evidence come
// from the server's deterministic statistics; adopting one opens the rule editor.

import { UploadOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Empty, List, Select, Space, Table, Tag, Typography, Upload } from "antd";
import { useMemo, useState } from "react";

import { api, ApiError } from "../api/client";
import type { RuleEntry, RuleSet, RuleType, ShiftType, Staff } from "../api/types";
import { RuleEditor } from "../components/rule-editor/RuleEditor";
import { useSession, wardPath } from "../context";
import { errorText, useLoad } from "../useLoad";

interface Preview {
  start: string;
  end: string;
  matched: number;
  skipped: { row: number; name: string; reason: string }[];
  unknown_values: { value: string; count: number; suggestion: string | null }[];
  blanks: number;
  blank_as: string;
  periods: { start: string; end: string; days: number }[];
  overlaps: { start: string; end: string }[];
  config_version: number;
}

interface Hypothesis {
  kind: string;
  key: string;
  text: string;
  evidence: {
    start: string;
    end: string;
    samples: number;
    matches: number;
    chance?: number;
    counterexamples: { staff: string; date: string; shift: string }[];
  };
  rule: RuleEntry;
}

const KIND_TEXT: Record<string, string> = {
  never_on_weekday: "固定的回避",
  never_together: "从不同班",
  next_day: "班次衔接",
  max_consecutive_work: "连续上班",
  weekly_rest: "每周休息",
  coverage_min: "每班人数",
};

export function History() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff?include_archived=true`), [base]);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  const patternsQ = useLoad(() => api.get<{ hypotheses: Hypothesis[]; start: string | null; end: string | null }>(`${base}/patterns`), [base]);
  const catalogQ = useLoad(() => api.get<RuleType[]>("/rule-types"), []);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [blankAs, setBlankAs] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const [adopting, setAdopting] = useState<{ hypothesis: Hypothesis; rules: RuleSet } | null>(null);
  const names = useMemo(() => new Map((staffQ.data ?? []).map((s) => [s.code, s.name])), [staffQ.data]);
  const withNames = (text: string) => text.replace(/S\d{3,}/g, (code) => (names.get(code) ? `${names.get(code)}（${code}）` : code));
  const shiftOptions = (shiftsQ.data ?? []).map((s) => ({ value: s.code, label: `${s.code} ${s.display_name}` }));

  const form = (f: File) => {
    const data = new FormData();
    data.append("file", f);
    data.append("mapping", JSON.stringify(mapping));
    if (blankAs) data.append("blank_as", blankAs);
    return data;
  };

  const runPreview = async (f: File) => {
    setFile(f);
    try {
      const p = await api.upload<Preview>(`${base}/history-import/preview`, form(f), false);
      setPreview(p);
      setBlankAs(p.blank_as);
      setMapping(Object.fromEntries(p.unknown_values.filter((u) => u.suggestion).map((u) => [u.value, u.suggestion!])));
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const commit = async () => {
    if (!file || !preview) return;
    setBusy(true);
    const data = form(file);
    data.append("expected_version", String(preview.config_version));
    try {
      const done = await api.upload<{ periods: unknown[]; people: number }>(`${base}/history-import/commit`, data, true);
      message.success(`已导入 ${done.people} 人、${done.periods.length} 个月的历史班表`);
      setPreview(null);
      setFile(null);
      await Promise.all([patternsQ.reload(), session.refreshMe()]);
    } catch (err) {
      message.error(err instanceof ApiError ? err.display : errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const decide = async (h: Hypothesis, decision: "accepted" | "rejected") => {
    try {
      await api.post(`${base}/patterns/${h.key}/decision`, { decision, kind: h.kind });
      if (decision === "rejected") message.success("已忽略，这条规律不会再提出");
      await patternsQ.reload();
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const adopt = async (h: Hypothesis) => {
    try {
      setAdopting({ hypothesis: h, rules: await api.get<RuleSet>(`${base}/rule-set`) });
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const unresolved = preview?.unknown_values.filter((u) => !mapping[u.value]) ?? [];
  const hypotheses = patternsQ.data?.hypotheses ?? [];

  return (
    <div className="page">
      {session.canWrite && (
        <Card size="small" title="导入历史班表" className="mb">
          <Typography.Paragraph type="secondary">
            Excel 第一行写“姓名”“工号”和日期（如 2026-09-01），每格填班种代码或名称。导入后按月保存为历史周期，计入台账和统计，并用于发现排班规律。
          </Typography.Paragraph>
          <Upload accept=".xlsx" showUploadList={false} beforeUpload={(f) => { void runPreview(f); return false; }}>
            <Button icon={<UploadOutlined />}>选择文件并预览</Button>
          </Upload>
          {preview && (
            <div className="mt">
              <Alert
                type={preview.overlaps.length ? "error" : "info"}
                showIcon
                className="mb"
                title={`${preview.start} 至 ${preview.end}：匹配 ${preview.matched} 人，将保存为 ${preview.periods.length} 个历史周期`}
                description={
                  preview.overlaps.length
                    ? `与已有周期重叠：${preview.overlaps.map((o) => `${o.start} 至 ${o.end}`).join("、")}`
                    : preview.skipped.length
                      ? `跳过 ${preview.skipped.length} 行：${preview.skipped.map((s) => `第 ${s.row} 行 ${s.name}（${s.reason}）`).join("；")}`
                      : undefined
                }
              />
              {preview.unknown_values.length > 0 && (
                <Table
                  size="small"
                  className="mb"
                  rowKey="value"
                  pagination={false}
                  scroll={{ x: true }}
                  dataSource={preview.unknown_values}
                  columns={[
                    { title: "表中的写法", dataIndex: "value" },
                    { title: "出现次数", dataIndex: "count" },
                    {
                      title: "对应的班种",
                      render: (_, u) => (
                        <Select
                          className="tri-select"
                          placeholder="请选择"
                          value={mapping[u.value]}
                          options={shiftOptions}
                          onChange={(v: string) => setMapping({ ...mapping, [u.value]: v })}
                          aria-label={`写法 ${u.value} 对应的班种`}
                        />
                      ),
                    },
                  ]}
                />
              )}
              <Space wrap className="mb">
                <span>空格（{preview.blanks} 处）按</span>
                <Select className="tri-select" value={blankAs} options={shiftOptions} onChange={setBlankAs} aria-label="空格按哪个班种处理" />
                <span>处理</span>
              </Space>
              <div>
                <Button type="primary" loading={busy} disabled={unresolved.length > 0 || preview.overlaps.length > 0} onClick={commit}>
                  确认导入
                </Button>
                {unresolved.length > 0 && <Typography.Text type="warning" className="ml">还有 {unresolved.length} 种写法没有对应的班种</Typography.Text>}
              </div>
            </div>
          )}
        </Card>
      )}

      <Card
        size="small"
        title={`历史中的排班规律${patternsQ.data?.start ? `（${patternsQ.data.start} 至 ${patternsQ.data.end}）` : ""}`}
      >
        <Typography.Paragraph type="secondary">
          以下规律由统计得出，每条都附有证据。只列出“偶然很难出现”的规律；已有规则覆盖的、已采用或忽略的不再列出。采用前请确认它确实是科室的要求，而不只是过去的习惯。
        </Typography.Paragraph>
        {hypotheses.length === 0 ? (
          <Empty description={patternsQ.data?.start ? "没有发现新的规律" : "还没有历史班表"} />
        ) : (
          <List
            className="patterns"
            dataSource={hypotheses}
            renderItem={(h) => (
              <List.Item
                actions={
                  session.canWrite
                    ? [
                        <Button key="adopt" size="small" type="primary" onClick={() => void adopt(h)}>
                          采用为规则
                        </Button>,
                        <Button key="reject" size="small" onClick={() => void decide(h, "rejected")}>
                          忽略
                        </Button>,
                      ]
                    : []
                }
              >
                <List.Item.Meta
                  title={
                    <span>
                      <Tag color="blue">{KIND_TEXT[h.kind] ?? h.kind}</Tag>
                      {withNames(h.text)}
                    </span>
                  }
                  description={
                    <span>
                      样本 {h.evidence.samples}，符合 {h.evidence.matches}
                      {h.evidence.chance !== undefined && `，偶然出现的可能性约 ${(h.evidence.chance * 100).toFixed(2)}%`}
                      {h.evidence.counterexamples.length > 0 &&
                        `；例外：${h.evidence.counterexamples
                          .slice(0, 3)
                          .map((c) => `${names.get(c.staff) ?? c.staff} ${c.date}（${c.shift}）`)
                          .join("、")}`}
                      ；建议规则：{withNames(h.rule.rule.business_label)}
                    </span>
                  }
                />
              </List.Item>
            )}
          />
        )}
      </Card>

      {adopting && catalogQ.data && (
        <RuleEditor
          open
          editing={null}
          initial={adopting.hypothesis.rule}
          rules={adopting.rules.rules}
          version={adopting.rules.version}
          catalog={catalogQ.data}
          staff={(staffQ.data ?? []).filter((s) => !s.archived)}
          shifts={shiftsQ.data ?? []}
          sites={session.ward.sites}
          base={base}
          onClose={() => setAdopting(null)}
          onSaved={() => {
            const h = adopting.hypothesis;
            setAdopting(null);
            void decide(h, "accepted").then(() => session.refreshMe());
          }}
        />
      )}
    </div>
  );
}
