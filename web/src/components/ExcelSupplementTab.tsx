// S38 T5 (AC-08): Tab 3 — Excel temporary supplement (staff_change & attendance_supplement)
// with template download, zero-write dry-run preview, frozen-month delta hint, and idempotent commit.

import { CheckOutlined, DownloadOutlined, EyeOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Empty, Input, Select, Space, Table, Tag, Typography } from "antd";
import { useState } from "react";

import { api, download } from "../api/client";
import type {
  ExcelSupplementKind,
  ExcelSupplementPreviewResponse,
  ExcelSupplementPreviewRow,
  IntegrationDeliveryBatch,
} from "../api/types";
import { EXCEL_SUPPLEMENT_KIND_TEXT, HR_SYNC_ACTION_TEXT } from "../labels";
import { errorText } from "../useLoad";

interface Props {
  wardId: string;
  wardName: string;
  canWrite: boolean;
}

export function ExcelSupplementTab({ wardId, wardName, canWrite }: Props) {
  const { message } = App.useApp();
  const [kind, setKind] = useState<ExcelSupplementKind>("attendance_supplement");
  const [file, setFile] = useState<File | null>(null);
  const [deliveryId, setDeliveryId] = useState("excel-supp-demo-001");
  const [previewing, setPreviewing] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [preview, setPreview] = useState<ExcelSupplementPreviewResponse | null>(null);
  const [commitResult, setCommitResult] = useState<IntegrationDeliveryBatch | null>(null);

  if (!canWrite) {
    return (
      <Alert
        type="info"
        showIcon
        data-testid="excel-supp-readonly-alert"
        title="当前角色无权执行 Excel 临时异动补录"
        description="仅持有目标病区写权限的护士长、科护士长或护理部可下载模板、预检并提交临时异动补录。"
      />
    );
  }

  const handleDownloadTemplate = () => {
    void download(
      `/integrations/excel-supplement/template.xlsx?kind=${encodeURIComponent(kind)}`,
      `s38-${kind}-template.xlsx`,
    ).catch((err: unknown) => message.error(errorText(err)));
  };

  const handlePreview = async () => {
    if (!file) {
      message.warning("请先选择要预检的 .xlsx 文件");
      return;
    }
    setPreviewing(true);
    setCommitResult(null);
    try {
      const form = new FormData();
      form.append("kind", kind);
      form.append("ward_id", wardId);
      form.append("file", file);
      const res = await api.upload<ExcelSupplementPreviewResponse>(
        "/integrations/excel-supplement/preview",
        form,
        false,
      );
      setPreview(res);
      if (res.can_commit) {
        message.success(`预检通过：共 ${res.valid_rows} 行可提交`);
      } else {
        message.warning(`预检发现 ${res.error_rows} 处错误，请修正后重试`);
      }
    } catch (err) {
      message.error(errorText(err));
      setPreview(null);
    } finally {
      setPreviewing(false);
    }
  };

  const handleCommit = async () => {
    if (!file) {
      message.warning("请先选择 .xlsx 文件");
      return;
    }
    setCommitting(true);
    try {
      const form = new FormData();
      form.append("kind", kind);
      form.append("ward_id", wardId);
      form.append("delivery_id", deliveryId.trim() || `excel-${Date.now()}`);
      form.append("file", file);
      const res = await api.upload<IntegrationDeliveryBatch>(
        "/integrations/excel-supplement/commit",
        form,
        true,
      );
      setCommitResult(res);
      message.success(
        res.deduplicated
          ? `补录批次 ${res.delivery_id} 命中幂等防重，未重复写入`
          : `补录提交完成：直接落账 ${res.accepted_records} · 顺延差额 ${res.delta_routed_records}`,
      );
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setCommitting(false);
    }
  };

  return (
    <div data-testid="excel-supplement-tab">
      <Card size="small" className="mb">
        <Space orientation="vertical" size={10} className="full">
          <Typography.Text type="secondary">
            当前补录目标病区：<strong>{wardName}</strong>（补录固定绑定单一授权病区，支持零落库
            dry-run 预检与批次幂等防重；命中已冻结月时自动顺延至差额表）
          </Typography.Text>

          <Space wrap size={10} align="center">
            <Select<ExcelSupplementKind>
              size="small"
              style={{ width: 170 }}
              value={kind}
              onChange={(v) => {
                setKind(v);
                setPreview(null);
                setCommitResult(null);
              }}
              data-testid="excel-supp-kind"
              options={[
                { value: "attendance_supplement", label: EXCEL_SUPPLEMENT_KIND_TEXT.attendance_supplement },
                { value: "staff_change", label: EXCEL_SUPPLEMENT_KIND_TEXT.staff_change },
              ]}
            />
            <Button
              size="small"
              icon={<DownloadOutlined />}
              onClick={handleDownloadTemplate}
              data-testid="excel-supp-template-btn"
            >
              下载标准模板 .xlsx
            </Button>
            <input
              type="file"
              accept=".xlsx"
              aria-label="选择补录 Excel 文件"
              data-testid="excel-supp-file-input"
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null);
                setPreview(null);
                setCommitResult(null);
              }}
            />
            <Input
              size="small"
              style={{ width: 200 }}
              value={deliveryId}
              onChange={(e) => setDeliveryId(e.target.value)}
              prefix="批次键:"
              data-testid="excel-supp-delivery-id"
            />
            <Button
              size="small"
              icon={<EyeOutlined />}
              loading={previewing}
              disabled={!file}
              onClick={() => void handlePreview()}
              data-testid="excel-supp-preview-btn"
            >
              执行预检（Dry-Run）
            </Button>
            <Button
              size="small"
              type="primary"
              icon={<CheckOutlined />}
              loading={committing}
              disabled={!file || !preview?.can_commit}
              onClick={() => void handleCommit()}
              data-testid="excel-supp-commit-btn"
            >
              确认提交
            </Button>
          </Space>
        </Space>
      </Card>

      {preview && (
        <Card size="small" title="预检结果（零落库）" className="mb" data-testid="excel-supp-preview-result">
          <Space wrap size={8} className="mb">
            <Tag>总行数：{preview.total_rows}</Tag>
            <Tag color="green">有效行：{preview.valid_rows}</Tag>
            <Tag color={preview.error_rows > 0 ? "red" : "default"}>错误行：{preview.error_rows}</Tag>
            <Tag color={preview.delta_routed_rows > 0 ? "orange" : "default"}>
              冻结月顺延差额：{preview.delta_routed_rows}
            </Tag>
            <Tag color={preview.can_commit ? "green" : "red"}>
              {preview.can_commit ? "允许提交" : "存在错误，禁止提交"}
            </Tag>
          </Space>

          {preview.delta_routed_rows > 0 && (
            <Alert
              type="warning"
              showIcon
              className="mb"
              title={`检测到 ${preview.delta_routed_rows} 行考勤命中已月结冻结自然月`}
              description="提交后系统将自动把这些记录顺延写入下月差额表（settlement_delta_record），绝不篡改已冻结月数据。"
            />
          )}

          {preview.errors.length > 0 && (
            <Table
              size="small"
              className="mb"
              rowKey={(e) => `${e.row}-${e.column}-${e.message}`}
              pagination={false}
              dataSource={preview.errors}
              columns={[
                { title: "行号", dataIndex: "row", width: 80 },
                { title: "列名", dataIndex: "column", width: 140 },
                { title: "错误原因", dataIndex: "message" },
              ]}
            />
          )}

          <Table<ExcelSupplementPreviewRow>
            size="small"
            rowKey="row"
            scroll={{ x: "max-content" }}
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
            dataSource={preview.preview_rows}
            locale={{ emptyText: <Empty description="无预检明细" /> }}
            columns={[
              { title: "行号", dataIndex: "row", width: 70 },
              {
                title: kind === "staff_change" ? "工号" : "打卡流水号",
                render: (_, r) => r.external_emp_no ?? r.external_punch_id ?? "—",
              },
              ...(kind === "staff_change"
                ? [
                    {
                      title: "计划动作",
                      render: (_: unknown, r: ExcelSupplementPreviewRow) =>
                        r.action ? HR_SYNC_ACTION_TEXT[r.action] ?? r.action : "—",
                    },
                  ]
                : [
                    { title: "归属日期", dataIndex: "attributed_work_date" },
                    { title: "归属月", dataIndex: "settlement_month" },
                    { title: "时长(分)", dataIndex: "worked_minutes" },
                  ]),
              {
                title: "路由提示",
                render: (_, r) =>
                  r.reject_reason ? (
                    <Tag color="red">{r.reject_reason}</Tag>
                  ) : r.will_route_to_delta ? (
                    <Tag color="orange">冻结月顺延差额</Tag>
                  ) : r.deduplicated ? (
                    <Tag color="blue">已存在（幂等跳过）</Tag>
                  ) : (
                    <Tag color="green">正常落账</Tag>
                  ),
              },
            ]}
          />
        </Card>
      )}

      {commitResult && (
        <Alert
          type={commitResult.deduplicated ? "info" : "success"}
          showIcon
          data-testid="excel-supp-commit-result"
          title={
            commitResult.deduplicated
              ? `补录提交命中幂等防重（${commitResult.delivery_id}）`
              : `补录提交成功（${commitResult.delivery_id}）`
          }
          description={`总计 ${commitResult.total_records} · 直接落账 ${commitResult.accepted_records} · 顺延差额 ${commitResult.delta_routed_records} · 防重跳过 ${commitResult.deduplicated_records}`}
        />
      )}
    </div>
  );
}
