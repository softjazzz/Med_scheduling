// Single-staff create/edit modal with phone privacy isolation, long absences,
// server-side 422 field error mapping, and 409 VERSION_CONFLICT handling (S42 AC-01, AC-02).

import { MinusCircleOutlined, PlusOutlined } from "@ant-design/icons";
import { Alert, App, Button, DatePicker, Form, Input, InputNumber, Modal, Select, Switch } from "antd";
import type { NamePath } from "antd/es/form/interface";
import dayjs, { type Dayjs } from "dayjs";
import { useEffect, useMemo, useState } from "react";

import { api, ApiError } from "../api/client";
import type { LongAbsenceCategory, StaffDetail, StaffPool } from "../api/s42aTypes";
import type { Site } from "../api/types";
import { POOL_TEXT } from "../labels";
import {
  buildStaffCreatePayload,
  buildStaffPatchPayload,
  formatConflictMessage,
  LONG_ABSENCE_CATEGORY_TEXT,
  MAX_TARGET_HOURS,
  type StaffFormValues,
  validateStaffCode,
} from "./staffAdminHelpers";

interface FormAbsenceItem {
  start?: Dayjs | null;
  end?: Dayjs | null;
  category?: LongAbsenceCategory;
}

interface InternalFormValues {
  code?: string;
  employee_no: string;
  name: string;
  job_title?: string;
  phone?: string;
  mentor_qualified?: boolean;
  labels?: string[];
  pools?: StaffPool[];
  sites?: string[];
  employment_start?: Dayjs | null;
  employment_end?: Dayjs | null;
  target_hours?: number | null;
  long_absences?: FormAbsenceItem[];
}

export interface StaffFormModalProps {
  open: boolean;
  mode: "create" | "edit";
  wardId: string;
  staff: StaffDetail | null;
  wardSites: Site[];
  canEditPhone: boolean;
  existingLabels: string[];
  onClose: () => void;
  onSaved: (saved: StaffDetail) => Promise<void> | void;
  onConflictRefresh?: () => Promise<void> | void;
}

const DEFAULT_LEVEL_OPTIONS = ["N0", "N1", "N2", "N3", "N4"];

const POOL_OPTIONS: Array<{ value: StaffPool; label: string }> = [
  { value: "rotating", label: POOL_TEXT.rotating ?? "轮转" },
  { value: "fixed_admin", label: POOL_TEXT.fixed_admin ?? "固定行政班" },
  { value: "fixed_night", label: POOL_TEXT.fixed_night ?? "专职夜班" },
];

const ABSENCE_CATEGORY_OPTIONS: Array<{ value: LongAbsenceCategory; label: string }> = [
  { value: "leave", label: LONG_ABSENCE_CATEGORY_TEXT.leave },
  { value: "training", label: LONG_ABSENCE_CATEGORY_TEXT.training },
  { value: "other", label: LONG_ABSENCE_CATEGORY_TEXT.other },
];

function mapServerPathToField(path: string | undefined): NamePath<InternalFormValues> | null {
  if (!path) return null;
  const cleaned = path.replace(/^body\./, "");
  if (cleaned === "target_minutes") return "target_hours";
  const absenceMatch = /^long_absences\[(\d+)\]\.(start|end|category)$/.exec(cleaned);
  if (absenceMatch) {
    const sub = absenceMatch[2] as "start" | "end" | "category";
    return ["long_absences", Number(absenceMatch[1]), sub];
  }
  switch (cleaned) {
    case "code":
    case "employee_no":
    case "name":
    case "job_title":
    case "phone":
    case "mentor_qualified":
    case "labels":
    case "pools":
    case "sites":
    case "employment_start":
    case "employment_end":
    case "long_absences":
      return cleaned;
    default:
      return null;
  }
}

export function StaffFormModal({
  open,
  mode,
  wardId,
  staff,
  wardSites,
  canEditPhone,
  existingLabels,
  onClose,
  onSaved,
  onConflictRefresh,
}: StaffFormModalProps) {
  const { message } = App.useApp();
  const [form] = Form.useForm<InternalFormValues>();
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<{ text: string; isVersionConflict: boolean } | null>(null);

  const labelOptions = useMemo(() => {
    const merged = Array.from(new Set([...DEFAULT_LEVEL_OPTIONS, ...existingLabels]));
    return merged.map((v) => ({ value: v, label: v }));
  }, [existingLabels]);

  const siteOptions = useMemo(
    () => wardSites.map((s) => ({ value: s.code, label: `${s.name}（${s.code}）` })),
    [wardSites],
  );

  useEffect(() => {
    if (!open) return;
    setSubmitError(null);
    if (mode === "edit" && staff) {
      form.setFieldsValue({
        code: staff.code,
        employee_no: staff.employee_no ?? "",
        name: staff.name,
        job_title: staff.job_title ?? "",
        phone: canEditPhone ? (staff.phone ?? "") : undefined,
        mentor_qualified: Boolean(staff.mentor_qualified),
        labels: staff.labels ?? [],
        pools: staff.pools && staff.pools.length > 0 ? staff.pools : ["rotating"],
        sites: staff.sites ?? [],
        employment_start: staff.employment_start ? dayjs(staff.employment_start) : null,
        employment_end: staff.employment_end ? dayjs(staff.employment_end) : null,
        target_hours:
          staff.target_minutes !== null && staff.target_minutes !== undefined
            ? Number((staff.target_minutes / 60).toFixed(1))
            : null,
        long_absences: (staff.long_absences ?? []).map((a) => ({
          start: a.start ? dayjs(a.start) : null,
          end: a.end ? dayjs(a.end) : null,
          category: a.category,
        })),
      });
    } else {
      form.resetFields();
      form.setFieldsValue({
        code: "",
        employee_no: "",
        name: "",
        job_title: "",
        phone: canEditPhone ? "" : undefined,
        mentor_qualified: false,
        labels: [],
        pools: ["rotating"],
        sites: [],
        employment_start: null,
        employment_end: null,
        target_hours: null,
        long_absences: [],
      });
    }
  }, [open, mode, staff, canEditPhone, form]);

  const handleSubmit = async () => {
    setSubmitError(null);
    let raw: InternalFormValues;
    try {
      raw = await form.validateFields();
    } catch {
      return;
    }

    const normalized: StaffFormValues = {
      code: raw.code,
      employee_no: raw.employee_no,
      name: raw.name,
      job_title: raw.job_title,
      phone: canEditPhone ? raw.phone : undefined,
      mentor_qualified: Boolean(raw.mentor_qualified),
      labels: raw.labels ?? [],
      pools: raw.pools && raw.pools.length > 0 ? raw.pools : ["rotating"],
      sites: raw.sites ?? [],
      employment_start: raw.employment_start ? raw.employment_start.format("YYYY-MM-DD") : null,
      employment_end: raw.employment_end ? raw.employment_end.format("YYYY-MM-DD") : null,
      target_hours: raw.target_hours ?? null,
      long_absences: (raw.long_absences ?? [])
        .filter((item) => item?.start && item?.end)
        .map((item) => ({
          start: item.start!.format("YYYY-MM-DD"),
          end: item.end!.format("YYYY-MM-DD"),
          category: item.category ?? "other",
        })),
    };

    setSubmitting(true);
    try {
      let saved: StaffDetail;
      if (mode === "create") {
        const payload = buildStaffCreatePayload(normalized, { includePhone: canEditPhone });
        saved = await api.post<StaffDetail>(`/wards/${wardId}/staff`, payload);
        message.success(`已新增人员 ${saved.name}（${saved.code}）`);
      } else {
        if (!staff) return;
        const payload = buildStaffPatchPayload(staff, normalized, { includePhone: canEditPhone });
        saved = await api.patch<StaffDetail>(`/wards/${wardId}/staff/${staff.id}`, payload);
        message.success(`已保存 ${saved.name}（${saved.code}）`);
      }
      await onSaved(saved);
      onClose();
    } catch (err) {
      if (err instanceof ApiError && err.status === 422 && err.errors.length > 0) {
        const fieldErrors: Array<{ name: NamePath<InternalFormValues>; errors: string[] }> = [];
        const unmapped: string[] = [];
        for (const item of err.errors) {
          const target = mapServerPathToField(item.path);
          if (target) {
            fieldErrors.push({ name: target, errors: [item.message] });
          } else {
            unmapped.push(item.message);
          }
        }
        if (fieldErrors.length > 0) {
          form.setFields(fieldErrors);
        }
        setSubmitError({
          text: unmapped.length > 0 ? `${err.display}（${unmapped.join("；")}）` : err.display,
          isVersionConflict: false,
        });
      } else {
        const text = formatConflictMessage(err);
        setSubmitError({
          text,
          isVersionConflict: err instanceof ApiError && err.code === "VERSION_CONFLICT",
        });
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      open={open}
      title={mode === "create" ? "新增人员" : `编辑人员：${staff?.name ?? ""}（${staff?.code ?? ""}）`}
      onCancel={onClose}
      onOk={() => void handleSubmit()}
      okText="保存"
      cancelText="取消"
      confirmLoading={submitting}
      width={680}
      destroyOnHidden
      rootClassName="staff-form-modal"
      okButtonProps={{ "data-testid": "staff-form-submit" } as Record<string, string>}
    >
      <div data-testid="staff-form-modal">
        {submitError && (
          <Alert
            type="error"
            showIcon
            className="mb"
            data-testid="staff-form-error"
            title={submitError.text}
            action={
              submitError.isVersionConflict && onConflictRefresh ? (
                <Button
                  size="small"
                  onClick={() => {
                    void onConflictRefresh();
                    onClose();
                  }}
                >
                  刷新名册
                </Button>
              ) : undefined
            }
          />
        )}
        <Form form={form} layout="vertical" requiredMark="optional">
          <div className="staff-form-grid">
            <Form.Item
              label="代号"
              name="code"
              extra={mode === "create" ? "留空由系统自动生成（如 S001）" : "代号创建后不可修改"}
              rules={[
                {
                  validator: async (_, val: string | undefined) => {
                    if (mode === "edit") return;
                    const err = validateStaffCode(val);
                    if (err) throw new Error(err);
                  },
                },
              ]}
            >
              <Input
                disabled={mode === "edit"}
                placeholder={mode === "create" ? "留空自动生成" : undefined}
                aria-label="代号"
                data-testid="staff-form-code"
              />
            </Form.Item>

            <Form.Item
              label="工号"
              name="employee_no"
              rules={[
                { required: true, whitespace: true, message: "请输入工号" },
                { max: 32, message: "工号最长 32 位" },
              ]}
            >
              <Input placeholder="例如 E2001" aria-label="工号" data-testid="staff-form-employee-no" />
            </Form.Item>

            <Form.Item
              label="姓名"
              name="name"
              rules={[
                { required: true, whitespace: true, message: "请输入姓名" },
                { max: 32, message: "姓名最长 32 字" },
              ]}
            >
              <Input placeholder="请输入姓名" aria-label="姓名" data-testid="staff-form-name" />
            </Form.Item>

            <Form.Item
              label="职称"
              name="job_title"
              rules={[{ max: 32, message: "职称最长 32 字" }]}
            >
              <Input placeholder="例如 护师 / 主管护师" aria-label="职称" data-testid="staff-form-job-title" />
            </Form.Item>

            {canEditPhone && (
              <Form.Item
                label="手机号"
                name="phone"
                extra="11 位中国大陆手机号（可留空）"
              >
                <Input
                  placeholder="例如 13800138000"
                  aria-label="手机号"
                  data-testid="staff-form-phone"
                />
              </Form.Item>
            )}

            <Form.Item label="带教资质" name="mentor_qualified" valuePropName="checked">
              <Switch
                checkedChildren="可带教"
                unCheckedChildren="否"
                aria-label="带教资质"
                data-testid="staff-form-mentor"
              />
            </Form.Item>

            <Form.Item label="层级与技能" name="labels">
              <Select
                mode="tags"
                allowClear
                placeholder="选择或输入标签（如 N2、ICU）"
                options={labelOptions}
                aria-label="层级与技能"
                data-testid="staff-form-labels"
              />
            </Form.Item>

            <Form.Item label="人员池" name="pools">
              <Select
                mode="multiple"
                placeholder="默认轮转"
                options={POOL_OPTIONS}
                aria-label="人员池"
                data-testid="staff-form-pools"
              />
            </Form.Item>

            <Form.Item label="可去院区" name="sites">
              <Select
                mode="multiple"
                allowClear
                placeholder={siteOptions.length ? "留空表示全部院区" : "本科室未配置多院区"}
                disabled={siteOptions.length === 0}
                options={siteOptions}
                aria-label="可去院区"
                data-testid="staff-form-sites"
              />
            </Form.Item>

            <Form.Item label="周期目标工时（小时）" name="target_hours">
              <InputNumber
                className="full"
                min={0}
                max={MAX_TARGET_HOURS}
                step={0.5}
                placeholder="留空不设目标"
                aria-label="周期目标工时"
                data-testid="staff-form-target-hours"
              />
            </Form.Item>

            <Form.Item label="在册开始日期" name="employment_start">
              <DatePicker
                className="full"
                format="YYYY-MM-DD"
                placeholder="选择日期"
                aria-label="在册开始日期"
                data-testid="staff-form-employment-start"
              />
            </Form.Item>

            <Form.Item label="在册结束日期" name="employment_end">
              <DatePicker
                className="full"
                format="YYYY-MM-DD"
                placeholder="选择日期"
                aria-label="在册结束日期"
                data-testid="staff-form-employment-end"
              />
            </Form.Item>
          </div>

          <Form.List name="long_absences">
            {(fields, { add, remove }) => (
              <div>
                <div className="staff-pregnancy-record-head">
                  <span>长期缺勤区间</span>
                  <Button
                    type="dashed"
                    size="small"
                    icon={<PlusOutlined />}
                    onClick={() => add({ category: "leave" })}
                    data-testid="staff-add-absence-btn"
                  >
                    添加缺勤区间
                  </Button>
                </div>
                {fields.map(({ key, name, ...restField }, idx) => (
                  <div key={key} className="staff-absence-row">
                    <Form.Item
                      {...restField}
                      name={[name, "start"]}
                      rules={[{ required: true, message: "选开始日" }]}
                    >
                      <DatePicker
                        format="YYYY-MM-DD"
                        placeholder="开始日期"
                        aria-label={`缺勤${idx + 1}开始日期`}
                      />
                    </Form.Item>
                    <Form.Item
                      {...restField}
                      name={[name, "end"]}
                      rules={[{ required: true, message: "选结束日" }]}
                    >
                      <DatePicker
                        format="YYYY-MM-DD"
                        placeholder="结束日期"
                        aria-label={`缺勤${idx + 1}结束日期`}
                      />
                    </Form.Item>
                    <Form.Item
                      {...restField}
                      name={[name, "category"]}
                      initialValue="leave"
                    >
                      <Select
                        style={{ width: 120 }}
                        options={ABSENCE_CATEGORY_OPTIONS}
                        aria-label={`缺勤${idx + 1}类型`}
                      />
                    </Form.Item>
                    <Button
                      type="text"
                      danger
                      icon={<MinusCircleOutlined />}
                      aria-label={`删除第${idx + 1}条缺勤`}
                      onClick={() => remove(name)}
                    />
                  </div>
                ))}
              </div>
            )}
          </Form.List>
        </Form>
      </div>
    </Modal>
  );
}
