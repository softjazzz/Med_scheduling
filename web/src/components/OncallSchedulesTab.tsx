// S36 T5 (AC-07): Tiered on-call schedule generation, manual entry, and PC-only publishing tab.

import { PlusOutlined, ReloadOutlined, SendOutlined, ThunderboltOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  DatePicker,
  Empty,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import { useEffect, useRef, useState } from "react";

import { api } from "../api/client";
import type {
  OncallDefinition,
  OncallGenerateSchedulesResponse,
  OncallPublishSchedulesResponse,
  OncallScheduleEntry,
  OncallScopeLevel,
  OncallTier,
} from "../api/types";
import { ONCALL_SCHEDULE_STATUS_TEXT, ONCALL_TIER_TEXT } from "../labels";
import { errorText } from "../useLoad";
import type { ScopeStaffOption } from "./OncallDefinitionsTab";

interface Props {
  tier: OncallTier;
  scopeLevel: OncallScopeLevel;
  scopeId: string | null;
  canManage: boolean;
  definitions: OncallDefinition[];
  schedules: OncallScheduleEntry[];
  loading: boolean;
  dateRange: [Dayjs, Dayjs];
  onDateRangeChange: (next: [Dayjs, Dayjs]) => void;
  candidateStaff: ScopeStaffOption[];
  onReload: () => Promise<void>;
}

interface ManualScheduleForm {
  definition_id: string;
  duty_date: Dayjs;
  staff_id: string;
  note?: string;
}

const STATUS_COLOR: Record<string, string> = {
  draft: "orange",
  published: "green",
  superseded: "default",
};

function fmtWindow(startIso: string, endIso: string): string {
  return `${startIso.slice(0, 16).replace("T", " ")} ~ ${endIso.slice(0, 16).replace("T", " ")}`;
}

/** R3-B: Include date_from & date_to in the active scope key so stale post-mutation refreshes
 * from a previous date range cannot overwrite a newly selected range.
 */
export function buildOncallSchedulesScopeKey(
  tier: OncallTier,
  scopeLevel: OncallScopeLevel,
  scopeId: string | null,
  dateFrom: string,
  dateTo: string,
): string {
  return `${tier}:${scopeLevel}:${scopeId ?? ""}:${dateFrom}:${dateTo}`;
}

export function OncallSchedulesTab({
  tier,
  scopeLevel,
  scopeId,
  canManage,
  definitions,
  schedules,
  loading,
  dateRange,
  onDateRangeChange,
  candidateStaff,
  onReload,
}: Props) {
  const { message } = App.useApp();
  const activeDefs = definitions.filter((d) => d.active);
  const [selectedDefId, setSelectedDefId] = useState<string | undefined>(activeDefs[0]?.id);
  const [busy, setBusy] = useState(false);
  const [manualOpen, setManualOpen] = useState(false);
  const [manualForm] = Form.useForm<ManualScheduleForm>();

  const dateFrom = dateRange[0].format("YYYY-MM-DD");
  const dateTo = dateRange[1].format("YYYY-MM-DD");
  const scopeKey = buildOncallSchedulesScopeKey(tier, scopeLevel, scopeId, dateFrom, dateTo);
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const isSameActiveScope = (originKey: string) =>
    mountedRef.current && scopeKeyRef.current === originKey;

  useEffect(() => {
    if (!selectedDefId || !activeDefs.some((d) => d.id === selectedDefId)) {
      setSelectedDefId(activeDefs[0]?.id);
    }
  }, [activeDefs, selectedDefId]);

  const draftCount = schedules.filter((s) => s.status === "draft").length;

  const handleGenerate = async () => {
    if (!selectedDefId) {
      message.warning("请先选择听班定义");
      return;
    }
    const originScopeKey = scopeKeyRef.current;
    setBusy(true);
    try {
      const resp = await api.post<OncallGenerateSchedulesResponse>("/oncall/schedules/generate", {
        definition_id: selectedDefId,
        date_from: dateFrom,
        date_to: dateTo,
        overwrite_drafts: false,
      });
      message.success(`已按轮转顺序生成 ${resp.generated_count} 条听班草案`);
      if (isSameActiveScope(originScopeKey)) {
        await onReload();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const handlePublish = async () => {
    if (!scopeId) return;
    const originScopeKey = scopeKeyRef.current;
    setBusy(true);
    try {
      const resp = await api.post<OncallPublishSchedulesResponse>("/oncall/schedules/publish", {
        tier,
        scope_level: scopeLevel,
        scope_id: scopeId,
        date_from: dateFrom,
        date_to: dateTo,
        ...(selectedDefId ? { definition_id: selectedDefId } : {}),
      });
      message.success(
        `已发布 ${resp.published_count} 条${ONCALL_TIER_TEXT[tier]}排班（第 ${resp.published_version} 版）并发送私发通知`,
      );
      if (isSameActiveScope(originScopeKey)) {
        await onReload();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const openManualAdd = () => {
    manualForm.setFieldsValue({
      definition_id: selectedDefId ?? activeDefs[0]?.id,
      duty_date: dateRange[0],
      staff_id: candidateStaff[0]?.staff.id,
      note: "",
    });
    setManualOpen(true);
  };

  const handleManualSave = async (values: ManualScheduleForm) => {
    const originScopeKey = scopeKeyRef.current;
    setBusy(true);
    try {
      await api.post<OncallScheduleEntry>("/oncall/schedules", {
        definition_id: values.definition_id,
        duty_date: values.duty_date.format("YYYY-MM-DD"),
        staff_id: values.staff_id,
        note: values.note?.trim() || null,
      });
      message.success("已新增听班草案");
      if (isSameActiveScope(originScopeKey)) {
        setManualOpen(false);
        await onReload();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  return (
    <div data-testid="oncall-schedules-tab">
      {tier === "standby" && (
        <Alert
          type="info"
          showIcon
          className="mb"
          title="备班随病区周排班发布生效"
          description="病区备班请在“排班工作台”排入并随周班表发布；此处只读展示当前病区已发布的备班班次，可直接用于发起呼叫。"
        />
      )}

      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: 8,
          marginBottom: 12,
        }}
      >
        <Space wrap>
          <DatePicker.RangePicker
            value={dateRange}
            allowClear={false}
            onChange={(vals) => {
              if (vals && vals[0] && vals[1]) onDateRangeChange([vals[0], vals[1]]);
            }}
            data-testid="schedule-date-range"
          />
          {tier !== "standby" && (
            <Select
              style={{ minWidth: 200 }}
              placeholder="选择听班定义"
              value={selectedDefId}
              onChange={setSelectedDefId}
              options={activeDefs.map((d) => ({ value: d.id, label: `${d.name}（${d.shift_code}）` }))}
              aria-label="排班听班定义"
              data-testid="schedule-definition-select"
            />
          )}
          <Button icon={<ReloadOutlined />} onClick={() => void onReload()} loading={loading}>
            刷新
          </Button>
        </Space>

        {tier !== "standby" && canManage && (
          <Space wrap>
            <Button
              icon={<ThunderboltOutlined />}
              loading={busy}
              disabled={!selectedDefId}
              onClick={() => void handleGenerate()}
              data-testid="schedule-generate-btn"
            >
              按轮转生成草案
            </Button>
            <Button
              icon={<PlusOutlined />}
              disabled={activeDefs.length === 0}
              onClick={openManualAdd}
              data-testid="schedule-manual-add-btn"
            >
              手工新增
            </Button>
            <Button
              type="primary"
              icon={<SendOutlined />}
              loading={busy}
              disabled={!scopeId || draftCount === 0}
              onClick={() => void handlePublish()}
              data-testid="schedule-publish-btn"
            >
              发布听班排班{draftCount > 0 ? `（${draftCount} 条草案）` : ""}
            </Button>
          </Space>
        )}
      </div>

      <Table<OncallScheduleEntry>
        rowKey="id"
        size="small"
        loading={loading}
        dataSource={schedules}
        pagination={{ pageSize: 20, hideOnSinglePage: true }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="选定日期范围内暂无听班排班" /> }}
        columns={[
          { title: "归属日", dataIndex: "duty_date", width: 110 },
          {
            title: "值班护士",
            key: "staff",
            width: 150,
            render: (_, rec) => (
              <span>
                <strong>{rec.staff_name}</strong>（{rec.staff_code}）
              </span>
            ),
          },
          {
            title: "班次代码",
            dataIndex: "shift_code",
            width: 90,
            render: (code: string) => <Tag color="blue">{code}</Tag>,
          },
          {
            title: "有效听班时段",
            key: "window",
            render: (_, rec) => (
              <Typography.Text style={{ fontSize: 12 }}>
                {fmtWindow(rec.shift_start_at, rec.shift_end_at)}
              </Typography.Text>
            ),
          },
          {
            title: "状态",
            dataIndex: "status",
            width: 100,
            render: (st: OncallScheduleEntry["status"], rec) => (
              <Space size={4}>
                <Tag color={STATUS_COLOR[st] ?? "default"}>
                  {ONCALL_SCHEDULE_STATUS_TEXT[st] ?? st}
                </Tag>
                {rec.published_version != null && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    v{rec.published_version}
                  </Typography.Text>
                )}
              </Space>
            ),
          },
          {
            title: "备注",
            dataIndex: "note",
            render: (note: string | null | undefined) => note || "—",
          },
        ]}
      />

      <Modal
        open={manualOpen}
        title="手工新增听班草案"
        onCancel={() => setManualOpen(false)}
        onOk={() => manualForm.submit()}
        okText="保存草案"
        cancelText="取消"
        confirmLoading={busy}
        destroyOnHidden
      >
        <div data-testid="schedule-manual-modal">
          <Form form={manualForm} layout="vertical" onFinish={(v) => void handleManualSave(v)}>
            <Form.Item name="definition_id" label="听班定义" rules={[{ required: true }]}>
              <Select
                options={activeDefs.map((d) => ({ value: d.id, label: `${d.name}（${d.shift_code}）` }))}
              />
            </Form.Item>
            <Form.Item name="duty_date" label="归属日" rules={[{ required: true }]}>
              <DatePicker className="full" />
            </Form.Item>
            <Form.Item name="staff_id" label="值班护士" rules={[{ required: true }]}>
              <Select
                showSearch
                optionFilterProp="label"
                options={candidateStaff.map((c) => ({
                  value: c.staff.id,
                  label: `${c.staff.name}（${c.staff.code} · ${c.wardName}）`,
                }))}
              />
            </Form.Item>
            <Form.Item name="note" label="备注">
              <Input placeholder="可选备注" />
            </Form.Item>
          </Form>
        </div>
      </Modal>
    </div>
  );
}
