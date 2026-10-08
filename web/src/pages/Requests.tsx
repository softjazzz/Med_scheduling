// Leave and wishes entered by the head nurse (S08 AC-07; nurse self-service is S10/S11).

import { App, Button, Card, DatePicker, Empty, Form, Radio, Select, Table, Tag } from "antd";
import type { Dayjs } from "dayjs";
import { useState } from "react";

import { api } from "../api/client";
import type { Period, PeriodRequest, ShiftType, Staff } from "../api/types";
import { useSession, wardPath } from "../context";
import { errorText, useLoad } from "../useLoad";

interface FormValues {
  staff_id: string;
  kind: "leave" | "wish";
  range: [Dayjs, Dayjs];
  wish_mode?: "prefer" | "avoid";
  wish_target?: "shifts" | "work" | "rest";
  shift_codes?: string[];
}

const TARGET_TEXT = { work: "上班", rest: "休息", shifts: "指定班次" } as const;

export function Requests() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const [form] = Form.useForm<FormValues>();
  const [busy, setBusy] = useState(false);
  const periodsQ = useLoad(() => api.get<Period[]>(`${base}/periods`), [base]);
  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff`), [base]);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  const period =
    periodsQ.data?.find((p) => p.id === session.periodId) ?? periodsQ.data?.[0] ?? null;
  const requestsQ = useLoad(
    () => (period ? api.get<PeriodRequest[]>(`${base}/periods/${period.id}/requests`) : Promise.resolve([])),
    [base, period?.id],
  );
  const names = new Map((staffQ.data ?? []).map((s) => [s.code, s.name]));
  const kind = Form.useWatch("kind", form);
  const target = Form.useWatch("wish_target", form);

  if (!period) return <Empty description="请先在排班工作台新建排班周期" />;

  const submit = async (v: FormValues) => {
    setBusy(true);
    try {
      await api.post(`${base}/periods/${period.id}/requests`, {
        staff_id: v.staff_id,
        kind: v.kind,
        start_date: v.range[0].format("YYYY-MM-DD"),
        end_date: v.range[1].format("YYYY-MM-DD"),
        ...(v.kind === "wish"
          ? {
              wish_mode: v.wish_mode,
              wish_target: v.wish_target,
              shift_codes: v.wish_target === "shifts" ? (v.shift_codes ?? []) : [],
            }
          : {}),
      });
      message.success("已记录");
      form.resetFields(["range", "shift_codes"]);
      await requestsQ.reload();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page">
      <div className="toolbar">
        <Select
          className="period-select"
          value={period.id}
          onChange={(id: string) => session.setPeriodId(id)}
          options={(periodsQ.data ?? []).map((p) => ({ value: p.id, label: `${p.start_date} 至 ${p.end_date}` }))}
          aria-label="排班周期"
        />
      </div>
      {session.canWrite && (
        <Card size="small" title="代录请假或意愿" className="mb">
          <Form
            form={form}
            layout="inline"
            className="request-form"
            initialValues={{ kind: "leave", wish_mode: "avoid", wish_target: "work" }}
            onFinish={submit}
          >
            <Form.Item name="staff_id" rules={[{ required: true, message: "请选择人员" }]}>
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="人员"
                className="staff-select"
                options={(staffQ.data ?? []).map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))}
                aria-label="人员"
              />
            </Form.Item>
            <Form.Item name="kind">
              <Radio.Group
                optionType="button"
                options={[
                  { value: "leave", label: "请假" },
                  { value: "wish", label: "意愿" },
                ]}
              />
            </Form.Item>
            <Form.Item name="range" rules={[{ required: true, message: "请选择日期" }]}>
              <DatePicker.RangePicker aria-label="日期" />
            </Form.Item>
            {kind === "wish" && (
              <>
                <Form.Item name="wish_mode">
                  <Radio.Group
                    options={[
                      { value: "avoid", label: "不希望" },
                      { value: "prefer", label: "希望" },
                    ]}
                  />
                </Form.Item>
                <Form.Item name="wish_target">
                  <Select
                    className="target-select"
                    options={Object.entries(TARGET_TEXT).map(([value, label]) => ({ value, label }))}
                    aria-label="意愿对象"
                  />
                </Form.Item>
                {target === "shifts" && (
                  <Form.Item name="shift_codes" rules={[{ required: true, message: "请选择班次" }]}>
                    <Select
                      mode="multiple"
                      className="staff-select"
                      placeholder="班次"
                      options={(shiftsQ.data ?? []).map((s) => ({ value: s.code, label: s.display_name }))}
                    />
                  </Form.Item>
                )}
              </>
            )}
            <Button type="primary" htmlType="submit" loading={busy}>
              添加
            </Button>
          </Form>
          <p className="muted mt">不记录请假原因。请假按“必须遵守”处理，意愿按“尽量满足（中）”处理。</p>
        </Card>
      )}
      <Table
        size="small"
        rowKey="id"
        loading={requestsQ.loading}
        scroll={{ x: true }}
        dataSource={requestsQ.data ?? []}
        columns={[
          { title: "人员", render: (_, r) => `${names.get(r.staff_code) ?? r.staff_code}（${r.staff_code}）` },
          { title: "类型", render: (_, r) => (r.kind === "leave" ? <Tag color="red">请假</Tag> : <Tag color="blue">意愿</Tag>) },
          { title: "日期", render: (_, r) => (r.start_date === r.end_date ? r.start_date : `${r.start_date} 至 ${r.end_date}`) },
          {
            title: "内容",
            render: (_, r) =>
              r.kind === "leave"
                ? "不排班"
                : `${r.wish_mode === "avoid" ? "不希望" : "希望"}${
                    r.wish_target === "shifts" ? r.shift_codes.join("、") : TARGET_TEXT[r.wish_target ?? "work"]
                  }`,
          },
          ...(session.canWrite
            ? [
                {
                  title: "操作",
                  render: (_: unknown, r: PeriodRequest) => (
                    <Button
                      size="small"
                      onClick={async () => {
                        try {
                          await api.post(`${base}/periods/${period.id}/requests/${r.id}/withdraw`, {
                            expected_version: r.version,
                          });
                          await requestsQ.reload();
                        } catch (err) {
                          message.error(errorText(err));
                        }
                      }}
                    >
                      撤销
                    </Button>
                  ),
                },
              ]
            : []),
        ]}
      />
    </div>
  );
}
