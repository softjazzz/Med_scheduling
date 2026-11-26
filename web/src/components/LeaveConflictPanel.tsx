// Same-day leave conflict calendar panel and embargo / min-on-duty rule drawer (S35 AC-03, AC-07).

import { SettingOutlined, WarningOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  DatePicker,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Radio,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import dayjs from "dayjs";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type { LeaveConflictDay, LeaveConflictsResponse, LeaveCoverageRule, LeaveCoverageRuleKind, Period } from "../api/types";
import { dayLabel, LEAVE_COVERAGE_RULE_KIND_TEXT } from "../labels";
import { errorText } from "../useLoad";

interface Props {
  wardId: string;
  period: Period;
  startDate?: string;
  endDate?: string;
  staffId?: string;
  canManageRules: boolean;
  isNurse: boolean;
  refreshKey?: number;
}

interface RuleFormValues {
  rule_kind: LeaveCoverageRuleKind;
  name: string;
  range: [Dayjs, Dayjs];
  min_total_on_duty?: number | null;
  min_senior_n3?: number | null;
  min_mentor_count?: number | null;
}

export function LeaveConflictPanel({
  wardId,
  period,
  startDate,
  endDate,
  staffId,
  canManageRules,
  isNurse,
  refreshKey = 0,
}: Props) {
  const { message } = App.useApp();
  const [conflicts, setConflicts] = useState<LeaveConflictsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [rules, setRules] = useState<LeaveCoverageRule[]>([]);
  const [rulesLoading, setRulesLoading] = useState(false);
  const [savingRule, setSavingRule] = useState(false);
  const [ruleBump, setRuleBump] = useState(0);
  const [form] = Form.useForm<RuleFormValues>();
  const ruleKind = Form.useWatch("rule_kind", form) ?? "embargo";

  const effectiveRange = useMemo(() => {
    if (
      startDate &&
      endDate &&
      startDate >= period.start_date &&
      endDate <= period.end_date &&
      startDate <= endDate
    ) {
      return { start: startDate, end: endDate };
    }
    const defaultEnd = dayjs(period.start_date).add(13, "day").format("YYYY-MM-DD");
    return {
      start: period.start_date,
      end: defaultEnd < period.end_date ? defaultEnd : period.end_date,
    };
  }, [period.start_date, period.end_date, startDate, endDate]);

  const loadConflicts = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams({
        start_date: effectiveRange.start,
        end_date: effectiveRange.end,
      });
      if (staffId && !isNurse) qs.set("staff_id", staffId);
      const data = await api.get<LeaveConflictsResponse>(
        `/wards/${wardId}/periods/${period.id}/leave-conflicts?${qs.toString()}`,
      );
      setConflicts(data);
    } catch {
      setConflicts(null);
    } finally {
      setLoading(false);
    }
  }, [wardId, period.id, effectiveRange.start, effectiveRange.end, staffId, isNurse]);

  useEffect(() => {
    void loadConflicts();
  }, [loadConflicts, refreshKey, ruleBump]);

  const loadRules = useCallback(async () => {
    setRulesLoading(true);
    try {
      const list = await api.get<LeaveCoverageRule[]>(
        `/wards/${wardId}/leave-coverage-rules?include_inactive=true`,
      );
      setRules(list);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setRulesLoading(false);
    }
  }, [wardId, message]);

  const openRulesDrawer = () => {
    setDrawerOpen(true);
    form.resetFields();
    form.setFieldsValue({ rule_kind: "embargo" });
    void loadRules();
  };

  const createRule = async (v: RuleFormValues) => {
    setSavingRule(true);
    try {
      await api.post(`/wards/${wardId}/leave-coverage-rules`, {
        rule_kind: v.rule_kind,
        name: v.name.trim(),
        start_date: v.range[0].format("YYYY-MM-DD"),
        end_date: v.range[1].format("YYYY-MM-DD"),
        ...(v.rule_kind === "min_on_duty"
          ? {
              min_total_on_duty: v.min_total_on_duty ?? null,
              min_senior_n3: v.min_senior_n3 ?? null,
              min_mentor_count: v.min_mentor_count ?? null,
            }
          : {}),
      });
      message.success("已保存禁休期/底线规则");
      form.resetFields(["name", "min_total_on_duty", "min_senior_n3", "min_mentor_count"]);
      await loadRules();
      setRuleBump((n) => n + 1);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setSavingRule(false);
    }
  };

  const toggleRule = async (rule: LeaveCoverageRule, active: boolean) => {
    try {
      await api.patch(`/wards/${wardId}/leave-coverage-rules/${rule.id}`, {
        expected_version: rule.version,
        active,
      });
      message.success(active ? "规则已启用" : "规则已停用");
      await loadRules();
      setRuleBump((n) => n + 1);
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const breachDays = (conflicts?.days ?? []).filter((d) => d.would_breach_baseline);

  return (
    <>
      <Card
        size="small"
        title="同日防撞日历"
        className="leave-conflict-card"
        data-testid="leave-conflict-panel"
        extra={
          canManageRules ? (
            <Button
              size="small"
              icon={<SettingOutlined />}
              onClick={openRulesDrawer}
              data-testid="leave-rules-btn"
            >
              禁休期与底线
            </Button>
          ) : null
        }
      >
        <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>
          区间：{effectiveRange.start} 至 {effectiveRange.end}
          {conflicts?.candidate ? ` · 预估扣除 ${conflicts.candidate.staff_name}` : ""}
        </Typography.Paragraph>

        {breachDays.length > 0 && (
          <Alert
            type="warning"
            showIcon
            icon={<WarningOutlined />}
            className="mb"
            data-testid="leave-conflict-warning"
            title={`共 ${breachDays.length} 天命中禁休期或触及在岗底线`}
            description={`预警日期：${breachDays.map((d) => d.date).join("、")}`}
          />
        )}

        {loading ? (
          <div style={{ textAlign: "center", padding: 24 }}>
            <Spin size="small" />
          </div>
        ) : !conflicts || conflicts.days.length === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无日历数据" />
        ) : (
          <div className="conflict-day-list">
            {conflicts.days.map((d: LeaveConflictDay) => {
              const dl = dayLabel(d.date);
              return (
                <div
                  key={d.date}
                  className={`conflict-day-item${d.would_breach_baseline ? " is-breach" : ""}`}
                  data-testid={`conflict-day-${d.date}`}
                >
                  <div className="conflict-day-head">
                    <Space size={6}>
                      <strong>
                        {dl.day}（周{dl.weekday}）
                      </strong>
                      {d.embargo_hits.map((h) => (
                        <Tag key={h.id} color="red">
                          禁休期：{h.name}
                        </Tag>
                      ))}
                      {d.would_breach_baseline && d.embargo_hits.length === 0 && (
                        <Tag color="orange">触及在岗底线</Tag>
                      )}
                    </Space>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      已休 {d.existing_leave_count} 人 · 预计余 {d.projected_remaining_on_duty}/{d.total_active_staff}
                    </Typography.Text>
                  </div>
                  <div className="conflict-day-meta">
                    <span>在岗排班：{d.scheduled_work_count} 人</span>
                    <span>预计余 N3+：{d.projected_remaining_n3} 人</span>
                    <span>预计余带教：{d.projected_remaining_mentors} 人</span>
                  </div>
                  {d.min_on_duty_rules.length > 0 && (
                    <div className="conflict-day-rules">
                      {d.min_on_duty_rules.map((mr) => (
                        <Tag key={mr.id} color="geekblue">
                          底线 {mr.name}
                          {mr.min_total_on_duty != null ? ` 总≥${mr.min_total_on_duty}` : ""}
                          {mr.min_senior_n3 != null ? ` N3+≥${mr.min_senior_n3}` : ""}
                          {mr.min_mentor_count != null ? ` 带教≥${mr.min_mentor_count}` : ""}
                        </Tag>
                      ))}
                    </div>
                  )}
                  {!isNurse && d.existing_leaves.length > 0 && (
                    <div className="conflict-day-leaves">
                      同日已请假：{d.existing_leaves.map((x) => `${x.staff_name}(${x.staff_code})`).join("、")}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Card>

      <Drawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        title="禁休期与最小在岗底线规则"
        size={560}
      >
        <div data-testid="leave-rules-drawer">
          <Form
            form={form}
            layout="vertical"
            initialValues={{ rule_kind: "embargo" }}
            onFinish={createRule}
          >
            <Form.Item name="rule_kind" label="规则类型" rules={[{ required: true }]}>
              <Radio.Group
                optionType="button"
                options={[
                  { value: "embargo", label: "禁休期" },
                  { value: "min_on_duty", label: "最小在岗底线" },
                ]}
              />
            </Form.Item>
            <Form.Item
              name="name"
              label="规则名称"
              rules={[{ required: true, message: "请输入规则名称" }]}
            >
              <Input placeholder="例如：节假日禁休期 / 三甲评审最低在岗" maxLength={100} />
            </Form.Item>
            <Form.Item
              name="range"
              label="生效日期范围"
              rules={[{ required: true, message: "请选择日期范围" }]}
            >
              <DatePicker.RangePicker style={{ width: "100%" }} />
            </Form.Item>
            {ruleKind === "min_on_duty" && (
              <Space wrap style={{ width: "100%" }}>
                <Form.Item name="min_total_on_duty" label="总在岗下限">
                  <InputNumber min={0} max={500} placeholder="人数" />
                </Form.Item>
                <Form.Item name="min_senior_n3" label="N3+ 高年资下限">
                  <InputNumber min={0} max={500} placeholder="人数" />
                </Form.Item>
                <Form.Item name="min_mentor_count" label="合格带教下限">
                  <InputNumber min={0} max={500} placeholder="人数" />
                </Form.Item>
              </Space>
            )}
            <Button
              type="primary"
              htmlType="submit"
              loading={savingRule}
              data-testid="leave-rule-submit"
            >
              新增规则
            </Button>
          </Form>

          <Table
            className="mt"
            size="small"
            rowKey="id"
            loading={rulesLoading}
            pagination={false}
            dataSource={rules}
            columns={[
              {
                title: "类型",
                dataIndex: "rule_kind",
                render: (k: LeaveCoverageRuleKind) => (
                  <Tag color={k === "embargo" ? "red" : "blue"}>
                    {LEAVE_COVERAGE_RULE_KIND_TEXT[k] ?? k}
                  </Tag>
                ),
              },
              { title: "名称", dataIndex: "name" },
              {
                title: "日期",
                render: (_, r) =>
                  r.start_date === r.end_date ? r.start_date : `${r.start_date} ~ ${r.end_date}`,
              },
              {
                title: "阈值",
                render: (_, r) =>
                  r.rule_kind === "embargo"
                    ? "禁止请假"
                    : [
                        r.min_total_on_duty != null ? `总≥${r.min_total_on_duty}` : null,
                        r.min_senior_n3 != null ? `N3+≥${r.min_senior_n3}` : null,
                        r.min_mentor_count != null ? `带教≥${r.min_mentor_count}` : null,
                      ]
                        .filter(Boolean)
                        .join(" / "),
              },
              {
                title: "启用",
                render: (_, r) => (
                  <Switch
                    size="small"
                    checked={r.active}
                    onChange={(checked) => void toggleRule(r, checked)}
                  />
                ),
              },
            ]}
          />
        </div>
      </Drawer>
    </>
  );
}
