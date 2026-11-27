// S37 T5 (AC-01, AC-02, AC-08): Three-caliber work-hours ledger & dual-caliber reconciliation tab.

import { LockOutlined, PlusOutlined, SyncOutlined } from "@ant-design/icons";
import {
  App,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type {
  Period,
  Staff,
  WorkHourCaliber,
  WorkHourEntry,
  WorkHourReconcileResponse,
  WorkHourReconcileStaff,
  WorkHourSourceKind,
} from "../api/types";
import { hours, WORK_HOUR_CALIBER_TEXT, WORK_HOUR_SOURCE_KIND_TEXT } from "../labels";
import { errorText } from "../useLoad";

interface Props {
  wardId: string;
  month: string;
  canWrite: boolean;
  staffList: Staff[];
  periods: Period[];
}

interface SupplementFormValues {
  staff_id: string;
  work_date: string;
  caliber: "adjusted" | "actual";
  source_kind: "manual_supplement" | "actual_attendance";
  source_entity_id: string;
  shift_code?: string;
  workload_minutes: number;
  performance_minutes: number;
  perf_eligible: boolean;
  is_night: boolean;
  night_allowance_eligible: boolean;
  overtime_eligible: boolean;
  is_cross_midnight: boolean;
  note?: string;
}

const CALIBER_COLOR: Record<WorkHourCaliber, string> = {
  plan: "blue",
  adjusted: "orange",
  actual: "green",
};

export function WorkHoursLedgerTab({ wardId, month, canWrite, staffList, periods }: Props) {
  const { message } = App.useApp();
  const [caliberFilter, setCaliberFilter] = useState<WorkHourCaliber | undefined>(undefined);
  const [sourceFilter, setSourceFilter] = useState<WorkHourSourceKind | undefined>(undefined);
  const [reconcile, setReconcile] = useState<WorkHourReconcileResponse | null>(null);
  const [entries, setEntries] = useState<WorkHourEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);

  const [syncPeriodId, setSyncPeriodId] = useState<string | undefined>(undefined);
  const [suppOpen, setSuppOpen] = useState(false);
  const [suppForm] = Form.useForm<SupplementFormValues>();
  const suppCaliber = Form.useWatch("caliber", suppForm);

  const publishedPeriods = periods.filter((p) => p.published_version !== null && p.published_version !== undefined);

  useEffect(() => {
    if (!syncPeriodId && publishedPeriods[0]) {
      setSyncPeriodId(publishedPeriods[0].id);
    }
  }, [publishedPeriods, syncPeriodId]);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const entryParams = new URLSearchParams({ ward_id: wardId, month });
      if (caliberFilter) entryParams.set("caliber", caliberFilter);
      if (sourceFilter) entryParams.set("source_kind", sourceFilter);
      const [recRes, entRes] = await Promise.all([
        api.get<WorkHourReconcileResponse>(
          `/hours-payroll/reconcile?ward_id=${encodeURIComponent(wardId)}&month=${encodeURIComponent(month)}`,
        ),
        api.get<{ entries: WorkHourEntry[] }>(`/hours-payroll/entries?${entryParams.toString()}`),
      ]);
      setReconcile(recRes);
      setEntries(entRes.entries);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [wardId, month, caliberFilter, sourceFilter, message]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleSyncPublished = async () => {
    if (!syncPeriodId) {
      message.warning("请先选择已发布的排班周期");
      return;
    }
    setBusy(true);
    try {
      const res = await api.post<{
        created_count: number;
        existing_count: number;
        skipped_settled_count: number;
      }>("/hours-payroll/entries/sync-published", {
        ward_id: wardId,
        period_id: syncPeriodId,
      });
      message.success(
        `周发布工时同步完成：新增 ${res.created_count} 条，已存在 ${res.existing_count} 条` +
          (res.skipped_settled_count > 0 ? `，跳过已冻结日 ${res.skipped_settled_count} 条` : ""),
      );
      await loadData();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSyncOncall = async () => {
    setBusy(true);
    try {
      const res = await api.post<{
        handed_over_events: number;
        created_entries: number;
        created_deltas: number;
      }>("/hours-payroll/entries/sync-oncall", {
        ward_id: wardId,
        month,
      });
      message.success(
        `听班实到同步完成：已交接 ${res.handed_over_events} 笔，新增实绩 ${res.created_entries} 条` +
          (res.created_deltas > 0 ? `，顺延差额 ${res.created_deltas} 条` : ""),
      );
      await loadData();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const handleCreateSupplement = async (values: SupplementFormValues) => {
    setBusy(true);
    try {
      const res = await api.post<WorkHourEntry>("/hours-payroll/entries/supplement", {
        ward_id: wardId,
        staff_id: values.staff_id,
        work_date: values.work_date.trim(),
        caliber: values.caliber,
        source_kind: values.caliber === "adjusted" ? "manual_supplement" : values.source_kind,
        source_entity_id: values.source_entity_id.trim(),
        shift_code: values.shift_code?.trim() || null,
        workload_minutes: values.workload_minutes,
        performance_minutes: values.perf_eligible ? values.performance_minutes : 0,
        perf_eligible: values.perf_eligible,
        is_night: values.is_night,
        night_allowance_eligible: values.night_allowance_eligible,
        overtime_eligible: values.overtime_eligible,
        is_cross_midnight: values.is_cross_midnight,
        note: values.note?.trim() ?? "",
      });
      message.success(res.deduplicated ? "已命中幂等记录，未重复落账" : "受控补录工时已落账");
      setSuppOpen(false);
      suppForm.resetFields();
      await loadData();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const totals = reconcile?.totals;

  return (
    <div data-testid="work-hours-ledger-tab">
      <Card size="small" className="mb">
        <Space wrap size={8} style={{ width: "100%", justifyContent: "space-between" }}>
          <Space wrap size={8}>
            <Select
              allowClear
              style={{ width: 140 }}
              placeholder="全部口径"
              value={caliberFilter}
              onChange={(v) => setCaliberFilter(v)}
              data-testid="wh-caliber-filter"
              aria-label="筛选工时口径"
              options={(Object.keys(WORK_HOUR_CALIBER_TEXT) as WorkHourCaliber[]).map((k) => ({
                value: k,
                label: WORK_HOUR_CALIBER_TEXT[k],
              }))}
            />
            <Select
              allowClear
              style={{ width: 150 }}
              placeholder="全部来源"
              value={sourceFilter}
              onChange={(v) => setSourceFilter(v)}
              data-testid="wh-source-filter"
              aria-label="筛选工时来源"
              options={(Object.keys(WORK_HOUR_SOURCE_KIND_TEXT) as WorkHourSourceKind[]).map((k) => ({
                value: k,
                label: WORK_HOUR_SOURCE_KIND_TEXT[k],
              }))}
            />
            {reconcile?.settled && (
              <Tag color="red" icon={<LockOutlined />} data-testid="wh-month-settled-tag">
                {month} 已月结冻结
              </Tag>
            )}
          </Space>

          {canWrite && (
            <Space wrap size={8}>
              {publishedPeriods.length > 0 && (
                <>
                  <Select
                    size="small"
                    style={{ width: 200 }}
                    value={syncPeriodId}
                    onChange={setSyncPeriodId}
                    aria-label="选择同步周期"
                    options={publishedPeriods.map((p) => ({
                      value: p.id,
                      label: `${p.start_date} ~ ${p.end_date}`,
                    }))}
                  />
                  <Button
                    size="small"
                    icon={<SyncOutlined />}
                    loading={busy}
                    onClick={() => void handleSyncPublished()}
                    data-testid="wh-sync-published-btn"
                  >
                    同步周发布工时
                  </Button>
                </>
              )}
              <Button
                size="small"
                icon={<SyncOutlined />}
                loading={busy}
                onClick={() => void handleSyncOncall()}
                data-testid="wh-sync-oncall-btn"
              >
                同步听班实到
              </Button>
              <Button
                size="small"
                type="primary"
                icon={<PlusOutlined />}
                disabled={Boolean(reconcile?.settled)}
                onClick={() => {
                  suppForm.setFieldsValue({
                    staff_id: staffList[0]?.id,
                    work_date: `${month}-15`,
                    caliber: "adjusted",
                    source_kind: "manual_supplement",
                    source_entity_id: `SUPP-${Date.now()}`,
                    workload_minutes: 120,
                    performance_minutes: 120,
                    perf_eligible: true,
                    is_night: false,
                    night_allowance_eligible: false,
                    overtime_eligible: true,
                    is_cross_midnight: false,
                    note: "",
                  });
                  setSuppOpen(true);
                }}
                data-testid="wh-supplement-btn"
              >
                受控补录工时
              </Button>
            </Space>
          )}
        </Space>
      </Card>

      <Card size="small" title="双口径分开核对汇总（人力负荷工时 vs 绩效口径工时）" className="mb">
        {totals && (
          <Descriptions size="small" column={{ xs: 1, sm: 2, md: 4 }} className="mb" bordered>
            <Descriptions.Item label="计划：人力 / 绩效">
              <strong>{totals.plan.workload_minutes}</strong> 分 ({hours(totals.plan.workload_minutes)}h) /{" "}
              <strong>{totals.plan.performance_minutes}</strong> 分
            </Descriptions.Item>
            <Descriptions.Item label="调整：人力 / 绩效">
              <strong>{totals.adjusted.workload_minutes}</strong> 分 /{" "}
              <strong>{totals.adjusted.performance_minutes}</strong> 分
            </Descriptions.Item>
            <Descriptions.Item label="实绩：人力 / 绩效">
              <strong>{totals.actual.workload_minutes}</strong> 分 /{" "}
              <strong>{totals.actual.performance_minutes}</strong> 分
            </Descriptions.Item>
            <Descriptions.Item label="计费夜班总数">
              <strong>{totals.night_count}</strong> 次（计划双口径差 {totals.diffs.workload_minus_performance_plan} 分）
            </Descriptions.Item>
          </Descriptions>
        )}

        <Table<WorkHourReconcileStaff>
          size="small"
          rowKey="staff_id"
          loading={loading}
          scroll={{ x: true }}
          pagination={{ pageSize: 20, hideOnSinglePage: true }}
          dataSource={reconcile?.staff ?? []}
          locale={{ emptyText: <Empty description="本月暂无工时核对数据" /> }}
          data-testid="wh-reconcile-table"
          columns={[
            {
              title: "姓名",
              fixed: "left",
              render: (_, r) => `${r.staff_name}（${r.staff_code}）`,
            },
            {
              title: "计划人力(分)",
              render: (_, r) => r.plan.workload_minutes,
            },
            {
              title: "计划绩效(分)",
              render: (_, r) => r.plan.performance_minutes,
            },
            {
              title: "调整人力(分)",
              render: (_, r) => r.adjusted.workload_minutes,
            },
            {
              title: "调整绩效(分)",
              render: (_, r) => r.adjusted.performance_minutes,
            },
            {
              title: "实绩人力(分)",
              render: (_, r) => r.actual.workload_minutes,
            },
            {
              title: "实绩绩效(分)",
              render: (_, r) => r.actual.performance_minutes,
            },
            {
              title: "计划双口径差(分)",
              render: (_, r) => (
                <Tag color={r.diffs.workload_minus_performance_plan === 0 ? "default" : "purple"}>
                  {r.diffs.workload_minus_performance_plan}
                </Tag>
              ),
            },
            {
              title: "夜班数",
              dataIndex: "night_count",
            },
          ]}
        />
      </Card>

      <Card size="small" title={`三口径带来源工时台账（${entries.length} 条）`}>
        <Table<WorkHourEntry>
          size="small"
          rowKey="id"
          loading={loading}
          scroll={{ x: true }}
          pagination={{ pageSize: 30, hideOnSinglePage: true }}
          dataSource={entries}
          locale={{ emptyText: <Empty description="暂无工时台账记录" /> }}
          data-testid="wh-entries-table"
          columns={[
            { title: "日期", dataIndex: "work_date", width: 110 },
            {
              title: "姓名",
              render: (_, r) => `${r.staff_name ?? "—"}（${r.staff_code ?? "—"}）`,
            },
            {
              title: "口径",
              dataIndex: "caliber",
              render: (v: WorkHourCaliber) => (
                <Tag color={CALIBER_COLOR[v]}>{WORK_HOUR_CALIBER_TEXT[v] ?? v}</Tag>
              ),
            },
            {
              title: "来源",
              dataIndex: "source_kind",
              render: (v: WorkHourSourceKind) => (
                <Tag>{WORK_HOUR_SOURCE_KIND_TEXT[v] ?? v}</Tag>
              ),
            },
            {
              title: "班种 / 模板版本",
              render: (_, r) =>
                r.shift_code
                  ? `${r.shift_code}${r.shift_template_version ? ` (v${r.shift_template_version})` : ""}`
                  : "—",
            },
            {
              title: "人力负荷(分)",
              dataIndex: "workload_minutes",
              render: (v: number) => <strong>{v}</strong>,
            },
            {
              title: "绩效口径(分)",
              dataIndex: "performance_minutes",
              render: (v: number, r) => (
                <span>
                  {v}
                  {!r.perf_eligible && (
                    <Tag color="default" style={{ marginLeft: 4 }}>
                      非绩效
                    </Tag>
                  )}
                </span>
              ),
            },
            {
              title: "属性",
              render: (_, r) => (
                <Space size={4} wrap>
                  {r.night_allowance_eligible && <Tag color="geekblue">计夜班费</Tag>}
                  {r.is_cross_midnight && <Tag color="purple">跨午夜</Tag>}
                  {r.overtime_eligible && <Tag color="gold">可计加班</Tag>}
                </Space>
              ),
            },
            {
              title: "备注",
              dataIndex: "note",
              render: (v: string) => <Typography.Text type="secondary">{v || "—"}</Typography.Text>,
            },
          ]}
        />
      </Card>

      <Modal
        open={suppOpen}
        title="受控补录工时"
        okText="提交落账"
        cancelText="取消"
        confirmLoading={busy}
        onOk={() => void suppForm.submit()}
        onCancel={() => setSuppOpen(false)}
        destroyOnHidden
      >
        <div data-testid="wh-supplement-modal">
          <Form form={suppForm} layout="vertical" onFinish={(v) => void handleCreateSupplement(v)}>
            <Form.Item name="staff_id" label="人员" rules={[{ required: true, message: "请选择人员" }]}>
              <Select
                showSearch
                optionFilterProp="label"
                data-testid="supp-staff-select"
                options={staffList.map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))}
              />
            </Form.Item>
            <Space style={{ width: "100%" }} size={12}>
              <Form.Item
                name="work_date"
                label="日期（YYYY-MM-DD）"
                rules={[{ required: true, message: "请输入日期" }]}
              >
                <Input placeholder={`${month}-15`} data-testid="supp-work-date-input" />
              </Form.Item>
              <Form.Item name="caliber" label="口径" rules={[{ required: true }]}>
                <Select
                  style={{ width: 140 }}
                  data-testid="supp-caliber-select"
                  options={[
                    { value: "adjusted", label: WORK_HOUR_CALIBER_TEXT.adjusted },
                    { value: "actual", label: WORK_HOUR_CALIBER_TEXT.actual },
                  ]}
                />
              </Form.Item>
              <Form.Item name="source_kind" label="来源" rules={[{ required: true }]}>
                <Select
                  style={{ width: 140 }}
                  disabled={suppCaliber === "adjusted"}
                  options={[
                    { value: "manual_supplement", label: WORK_HOUR_SOURCE_KIND_TEXT.manual_supplement },
                    ...(suppCaliber === "actual"
                      ? [{ value: "actual_attendance", label: WORK_HOUR_SOURCE_KIND_TEXT.actual_attendance }]
                      : []),
                  ]}
                />
              </Form.Item>
            </Space>
            <Space style={{ width: "100%" }} size={12}>
              <Form.Item
                name="source_entity_id"
                label="来源单据号"
                rules={[{ required: true, message: "请输入来源单据号" }]}
              >
                <Input data-testid="supp-entity-input" />
              </Form.Item>
              <Form.Item name="shift_code" label="班种代码（可选）">
                <Input placeholder="如 N / D" data-testid="supp-shift-code-input" />
              </Form.Item>
            </Space>
            <Space style={{ width: "100%" }} size={12}>
              <Form.Item
                name="workload_minutes"
                label="人力负荷工时（分钟）"
                rules={[{ required: true }]}
              >
                <InputNumber style={{ width: 160 }} data-testid="supp-workload-input" />
              </Form.Item>
              <Form.Item
                name="performance_minutes"
                label="绩效口径工时（分钟）"
                rules={[{ required: true }]}
              >
                <InputNumber style={{ width: 160 }} data-testid="supp-perf-input" />
              </Form.Item>
            </Space>
            <Space wrap size={16} className="mb">
              <Form.Item name="perf_eligible" valuePropName="checked" noStyle>
                <Checkbox>计入绩效</Checkbox>
              </Form.Item>
              <Form.Item name="is_night" valuePropName="checked" noStyle>
                <Checkbox>夜班</Checkbox>
              </Form.Item>
              <Form.Item name="night_allowance_eligible" valuePropName="checked" noStyle>
                <Checkbox>计夜班费</Checkbox>
              </Form.Item>
              <Form.Item name="overtime_eligible" valuePropName="checked" noStyle>
                <Checkbox>可计加班</Checkbox>
              </Form.Item>
              <Form.Item name="is_cross_midnight" valuePropName="checked" noStyle>
                <Checkbox>跨午夜</Checkbox>
              </Form.Item>
            </Space>
            <Form.Item name="note" label="补录说明">
              <Input placeholder="说明补录原因" data-testid="supp-note-input" />
            </Form.Item>
          </Form>
        </div>
      </Modal>
    </div>
  );
}
