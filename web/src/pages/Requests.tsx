// Leave, wishes, same-day conflict calendar, 5-type change requests & open shifts (S08, S35).

import {
  Alert,
  App,
  Button,
  Card,
  DatePicker,
  Empty,
  Form,
  Input,
  Radio,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import { useMemo, useState } from "react";

import { api } from "../api/client";
import type { Period, PeriodRequest, ShiftType, Staff } from "../api/types";
import type { S43WardSummary } from "../api/s43aTypes";
import { ChangeRequestsTab } from "../components/ChangeRequestsTab";
import { LeaveConflictPanel } from "../components/LeaveConflictPanel";
import { LeaveRequestsTab } from "../components/LeaveRequestsTab";
import { OpenShiftsTab } from "../components/OpenShiftsTab";
import { isManagerRole } from "../components/s43aHelpers";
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

interface NurseWishValues {
  range: [Dayjs, Dayjs];
  wish_mode: "prefer" | "avoid";
  wish_target: "shifts" | "work" | "rest";
  shift_codes?: string[];
}

interface BindFormValues {
  employee_no: string;
  name: string;
  binding_code?: string;
}

const TARGET_TEXT = { work: "上班", rest: "休息", shifts: "指定班次" } as const;

function formatDeadline(iso: string | null | undefined): string {
  if (!iso) return "每周四 24:00";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function Requests() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const [form] = Form.useForm<FormValues>();
  const [nurseForm] = Form.useForm<NurseWishValues>();
  const [bindForm] = Form.useForm<BindFormValues>();
  const [busy, setBusy] = useState(false);
  const [bindBusy, setBindBusy] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState("leave-wish");
  const [conflictRefresh, setConflictRefresh] = useState(0);

  const periodsQ = useLoad(() => api.get<Period[]>(`${base}/periods`), [base]);
  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff`), [base]);
  const shiftsQ = useLoad(() => api.get<ShiftType[]>(`${base}/shift-types`), [base]);
  const period =
    periodsQ.data?.find((p) => p.id === session.periodId) ?? periodsQ.data?.[0] ?? null;
  const requestsQ = useLoad(
    () => (period ? api.get<PeriodRequest[]>(`${base}/periods/${period.id}/requests`) : Promise.resolve([])),
    [base, period?.id],
  );

  const names = useMemo(
    () => new Map((staffQ.data ?? []).map((s) => [s.code, s.name])),
    [staffQ.data],
  );
  const kind = Form.useWatch("kind", form);
  const target = Form.useWatch("wish_target", form);
  const selectedStaffId = Form.useWatch("staff_id", form);
  const selectedRange = Form.useWatch("range", form);
  const nurseTarget = Form.useWatch("wish_target", nurseForm);

  const isNurse = session.me.role === "nurse";
  const myStaffId = session.me.staff_id ?? null;
  const canManageLeaveRules =
    session.canWrite &&
    (session.me.role === "head_nurse" ||
      session.me.role === "dept_head_nurse" ||
      session.me.role === "nursing_dept");

  const myActiveWishCount = useMemo(() => {
    if (!isNurse || !myStaffId) return 0;
    return (requestsQ.data ?? []).filter(
      (r) => r.kind === "wish" && !r.withdrawn && r.staff_id === myStaffId,
    ).length;
  }, [isNurse, myStaffId, requestsQ.data]);

  if (!period) return <Empty description="请先在排班工作台新建排班周期" />;

  const submit = async (v: FormValues) => {
    setBusy(true);
    setSubmitError(null);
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
      setConflictRefresh((n) => n + 1);
    } catch (err) {
      const msg = errorText(err);
      setSubmitError(msg);
      message.error(msg);
    } finally {
      setBusy(false);
    }
  };

  const submitNurseWish = async (v: NurseWishValues) => {
    setBusy(true);
    setSubmitError(null);
    try {
      await api.post(`${base}/periods/${period.id}/requests`, {
        kind: "wish",
        start_date: v.range[0].format("YYYY-MM-DD"),
        end_date: v.range[1].format("YYYY-MM-DD"),
        wish_mode: v.wish_mode,
        wish_target: v.wish_target,
        shift_codes: v.wish_target === "shifts" ? (v.shift_codes ?? []) : [],
      });
      message.success("意愿已提交");
      nurseForm.resetFields(["range", "shift_codes"]);
      await requestsQ.reload();
    } catch (err) {
      const msg = errorText(err);
      setSubmitError(msg);
      message.error(msg);
    } finally {
      setBusy(false);
    }
  };

  const submitBind = async (v: BindFormValues) => {
    setBindBusy(true);
    setSubmitError(null);
    try {
      const bindingCode = v.binding_code?.trim();
      await api.post("/me/bind-staff", {
        ward_id: session.ward.id,
        employee_no: v.employee_no.trim(),
        name: v.name.trim(),
        ...(bindingCode ? { binding_code: bindingCode } : {}),
      });
      message.success("实名绑定成功");
      await session.refreshMe();
    } catch (err) {
      const msg = errorText(err);
      setSubmitError(msg);
      message.error(msg);
    } finally {
      setBindBusy(false);
    }
  };

  const conflictStart = selectedRange?.[0]?.format("YYYY-MM-DD");
  const conflictEnd = selectedRange?.[1]?.format("YYYY-MM-DD");

  return (
    <div className="page">
      <div className="toolbar">
        <Select
          className="period-select"
          value={period.id}
          onChange={(id: string) => session.setPeriodId(id)}
          options={(periodsQ.data ?? []).map((p) => ({
            value: p.id,
            label: `${p.start_date} 至 ${p.end_date}`,
          }))}
          aria-label="排班周期"
        />
        {period.effective_preference_deadline_at && (
          <Tag color={period.preference_locked ? "red" : "blue"} data-testid="wish-deadline-tag">
            意愿截止：{formatDeadline(period.effective_preference_deadline_at)}
            {period.preference_locked ? "（已截止）" : ""}
          </Tag>
        )}
      </div>

      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: "leave-wish",
            label: "请假与意愿",
            children: (
              <div className="requests-split">
                <div className="requests-main">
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
                            options={(staffQ.data ?? []).map((s) => ({
                              value: s.id,
                              label: `${s.name}（${s.code}）`,
                            }))}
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
                                options={Object.entries(TARGET_TEXT).map(([value, label]) => ({
                                  value,
                                  label,
                                }))}
                                aria-label="意愿对象"
                              />
                            </Form.Item>
                            {target === "shifts" && (
                              <Form.Item
                                name="shift_codes"
                                rules={[{ required: true, message: "请选择班次" }]}
                              >
                                <Select
                                  mode="multiple"
                                  className="staff-select"
                                  placeholder="班次"
                                  options={(shiftsQ.data ?? []).map((s) => ({
                                    value: s.code,
                                    label: s.display_name,
                                  }))}
                                />
                              </Form.Item>
                            )}
                          </>
                        )}
                        <Button type="primary" htmlType="submit" loading={busy}>
                          添加
                        </Button>
                      </Form>
                      <p className="muted mt">
                        不记录请假原因。请假按“必须遵守”处理并校验禁休期与在岗底线，意愿按“尽量满足（中）”处理。
                      </p>
                    </Card>
                  )}

                  {isNurse && !myStaffId && (
                    <Card
                      size="small"
                      title="实名绑定本人排班身份"
                      className="mb"
                      data-testid="self-bind-card"
                    >
                      <Typography.Paragraph type="secondary" style={{ fontSize: 13 }}>
                        绑定本病区在册工号与姓名后，即可自助提交排班意愿、发起班表变更申请与认领开放班。
                      </Typography.Paragraph>
                      <Form form={bindForm} layout="inline" onFinish={submitBind}>
                        <Form.Item
                          name="employee_no"
                          rules={[{ required: true, message: "请输入工号" }]}
                        >
                          <Input placeholder="工号（如 D0001）" aria-label="工号" />
                        </Form.Item>
                        <Form.Item name="name" rules={[{ required: true, message: "请输入姓名" }]}>
                          <Input placeholder="姓名" aria-label="姓名" />
                        </Form.Item>
                        <Form.Item name="binding_code">
                          <Input
                            placeholder="一次性绑定码（院方发放，选填）"
                            aria-label="一次性绑定码"
                            data-testid="self-bind-code-input"
                          />
                        </Form.Item>
                        <Button
                          type="primary"
                          htmlType="submit"
                          loading={bindBusy}
                          data-testid="self-bind-submit"
                        >
                          确认绑定
                        </Button>
                      </Form>
                    </Card>
                  )}

                  {isNurse && myStaffId && (
                    <Card
                      size="small"
                      title={
                        <Space>
                          <span>提交本人排班意愿</span>
                          <Tag
                            color={myActiveWishCount >= 5 ? "red" : "blue"}
                            data-testid="nurse-wish-quota"
                          >
                            已用 {myActiveWishCount}/5 条
                          </Tag>
                        </Space>
                      }
                      className="mb"
                      data-testid="nurse-wish-card"
                    >
                      {period.preference_locked && (
                        <Alert
                          type="warning"
                          showIcon
                          className="mb"
                          title="已过周四 24:00 意愿截止时间，本周期暂不可新增或撤回意愿"
                        />
                      )}
                      <Form
                        form={nurseForm}
                        layout="inline"
                        className="request-form"
                        initialValues={{ wish_mode: "avoid", wish_target: "work" }}
                        onFinish={submitNurseWish}
                      >
                        <Form.Item name="range" rules={[{ required: true, message: "请选择日期" }]}>
                          <DatePicker.RangePicker aria-label="意愿日期" />
                        </Form.Item>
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
                            options={Object.entries(TARGET_TEXT).map(([value, label]) => ({
                              value,
                              label,
                            }))}
                            aria-label="本人意愿对象"
                          />
                        </Form.Item>
                        {nurseTarget === "shifts" && (
                          <Form.Item
                            name="shift_codes"
                            rules={[{ required: true, message: "请选择班次" }]}
                          >
                            <Select
                              mode="multiple"
                              className="staff-select"
                              placeholder="班次"
                              options={(shiftsQ.data ?? []).map((s) => ({
                                value: s.code,
                                label: s.display_name,
                              }))}
                            />
                          </Form.Item>
                        )}
                        <Button
                          type="primary"
                          htmlType="submit"
                          loading={busy}
                          data-testid="nurse-wish-submit"
                        >
                          提交意愿
                        </Button>
                      </Form>
                    </Card>
                  )}

                  {submitError && (
                    <Alert
                      type="error"
                      showIcon
                      closable
                      onClose={() => setSubmitError(null)}
                      className="mb"
                      title={submitError}
                      data-testid="leave-submit-error"
                    />
                  )}

                  <Table
                    size="small"
                    rowKey="id"
                    loading={requestsQ.loading}
                    scroll={{ x: true }}
                    dataSource={requestsQ.data ?? []}
                    columns={[
                      {
                        title: "人员",
                        render: (_, r) => `${names.get(r.staff_code) ?? r.staff_code}（${r.staff_code}）`,
                      },
                      {
                        title: "类型",
                        render: (_, r) =>
                          r.kind === "leave" ? <Tag color="red">请假</Tag> : <Tag color="blue">意愿</Tag>,
                      },
                      {
                        title: "日期",
                        render: (_, r) =>
                          r.start_date === r.end_date ? r.start_date : `${r.start_date} 至 ${r.end_date}`,
                      },
                      {
                        title: "内容",
                        render: (_, r) =>
                          r.kind === "leave"
                            ? "不排班"
                            : `${r.wish_mode === "avoid" ? "不希望" : "希望"}${
                                r.wish_target === "shifts"
                                  ? r.shift_codes.join("、")
                                  : TARGET_TEXT[r.wish_target ?? "work"]
                              }`,
                      },
                      ...(session.canWrite || (isNurse && Boolean(myStaffId))
                        ? [
                            {
                              title: "操作",
                              render: (_: unknown, r: PeriodRequest) => {
                                const allowWithdraw =
                                  session.canWrite ||
                                  (isNurse && r.kind === "wish" && r.staff_id === myStaffId);
                                if (!allowWithdraw) return "—";
                                return (
                                  <Button
                                    size="small"
                                    onClick={async () => {
                                      setSubmitError(null);
                                      try {
                                        await api.post(
                                          `${base}/periods/${period.id}/requests/${r.id}/withdraw`,
                                          { expected_version: r.version },
                                        );
                                        await requestsQ.reload();
                                        setConflictRefresh((n) => n + 1);
                                      } catch (err) {
                                        const msg = errorText(err);
                                        setSubmitError(msg);
                                        message.error(msg);
                                      }
                                    }}
                                  >
                                    撤销
                                  </Button>
                                );
                              },
                            },
                          ]
                        : []),
                    ]}
                  />
                </div>

                <div className="requests-side">
                  <LeaveConflictPanel
                    wardId={session.ward.id}
                    period={period}
                    startDate={conflictStart}
                    endDate={conflictEnd}
                    staffId={selectedStaffId}
                    canManageRules={canManageLeaveRules}
                    isNurse={isNurse}
                    refreshKey={conflictRefresh}
                  />
                </div>
              </div>
            ),
          },
          {
            key: "leave-approvals",
            label: "请假审批",
            children: (
              <LeaveRequestsTab
                wardId={session.ward.id}
                period={period}
                canWrite={session.canWrite}
                isManager={isManagerRole(session.me.role)}
                isNurse={isNurse}
                myStaffId={myStaffId}
                onApproved={() => {
                  void requestsQ.reload();
                  setConflictRefresh((n) => n + 1);
                }}
              />
            ),
          },
          {
            key: "change-requests",
            label: "班表变更申请",
            children: (
              <ChangeRequestsTab
                wardId={session.ward.id}
                period={period}
                staff={staffQ.data ?? []}
                shifts={shiftsQ.data ?? []}
                canWrite={session.canWrite}
                isManager={isManagerRole(session.me.role)}
                isNurse={isNurse}
                myStaffId={myStaffId}
                ward={session.ward as S43WardSummary}
                onRefreshWard={session.refreshMe}
              />
            ),
          },
          {
            key: "open-shifts",
            label: "开放班认领",
            children: (
              <OpenShiftsTab
                wardId={session.ward.id}
                period={period}
                shifts={shiftsQ.data ?? []}
                canWrite={session.canWrite}
                isNurse={isNurse}
                myStaffId={myStaffId}
              />
            ),
          },
        ]}
      />
    </div>
  );
}
