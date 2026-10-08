import { DatePicker, Form, Modal } from "antd";
import type { Dayjs } from "dayjs";
import { useState } from "react";

export interface NewPeriod {
  start_date: string;
  end_date: string;
  holidays: string[];
}

export function PeriodModal({
  open,
  onCancel,
  onCreate,
}: {
  open: boolean;
  onCancel: () => void;
  onCreate: (period: NewPeriod) => Promise<void>;
}) {
  const [form] = Form.useForm<{ range: [Dayjs, Dayjs]; holidays?: Dayjs[] }>();
  const [busy, setBusy] = useState(false);
  return (
    <Modal
      title="新建排班周期"
      open={open}
      okText="创建"
      confirmLoading={busy}
      onCancel={onCancel}
      onOk={async () => {
        const values = await form.validateFields();
        setBusy(true);
        try {
          await onCreate({
            start_date: values.range[0].format("YYYY-MM-DD"),
            end_date: values.range[1].format("YYYY-MM-DD"),
            holidays: (values.holidays ?? []).map((d) => d.format("YYYY-MM-DD")),
          });
          form.resetFields();
        } finally {
          setBusy(false);
        }
      }}
      destroyOnHidden
    >
      <Form form={form} layout="vertical">
        <Form.Item
          name="range"
          label="起止日期（7–62 天）"
          rules={[{ required: true, message: "请选择起止日期" }]}
        >
          <DatePicker.RangePicker className="full" />
        </Form.Item>
        <Form.Item name="holidays" label="节假日（可选）">
          <DatePicker multiple className="full" placeholder="选择节假日" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
