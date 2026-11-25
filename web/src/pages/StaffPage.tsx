// Staff list and Excel import (S08 AC-17; S03 AC-21 .. AC-23).

import { UploadOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Space, Table, Tag, Upload } from "antd";
import { useState } from "react";

import { api, download } from "../api/client";
import type { ImportPreview, Staff } from "../api/types";
import { useSession, wardPath } from "../context";
import { hours, POOL_TEXT } from "../labels";
import { errorText, useLoad } from "../useLoad";

export function StaffPage() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const staffQ = useLoad(() => api.get<Staff[]>(`${base}/staff`), [base]);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [busy, setBusy] = useState(false);

  const runPreview = async (f: File) => {
    setFile(f);
    setPreview(null);
    const form = new FormData();
    form.append("file", f);
    try {
      setPreview(await api.upload<ImportPreview>(`${base}/staff-import/preview`, form, false));
    } catch (err) {
      message.error(errorText(err));
    }
  };

  const commit = async () => {
    if (!file || !preview) return;
    setBusy(true);
    const form = new FormData();
    form.append("file", file);
    form.append("expected_version", String(preview.config_version));
    try {
      const done = await api.upload<{ created: number; updated: number }>(`${base}/staff-import/commit`, form, true);
      message.success(`导入完成：新增 ${done.created} 人，更新 ${done.updated} 人`);
      setPreview(null);
      setFile(null);
      await staffQ.reload();
      await session.refreshMe();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page">
      {session.canWrite && (
        <Card size="small" title="从 Excel 导入人员" className="mb">
          <Space wrap>
            <Button
              onClick={() =>
                void download("/staff-import-template", "人员导入模板.xlsx").catch((err: unknown) =>
                  message.error(errorText(err)),
                )
              }
            >
              下载导入模板
            </Button>
            <Upload
              accept=".xlsx"
              showUploadList={false}
              beforeUpload={(f) => {
                void runPreview(f);
                return false;
              }}
            >
              <Button icon={<UploadOutlined />}>选择文件并预览</Button>
            </Upload>
          </Space>
          {preview && (
            <div className="mt">
              {preview.errors.length > 0 ? (
                <Alert
                  type="error"
                  showIcon
                  title={`有 ${preview.errors.length} 处错误，修改后重新上传`}
                  description={
                    <Table
                      size="small"
                      rowKey={(e) => `${e.row}-${e.column}-${e.message}`}
                      pagination={{ pageSize: 10, hideOnSinglePage: true }}
                      scroll={{ x: true }}
                      dataSource={preview.errors}
                      columns={[
                        { title: "行", dataIndex: "row", width: 60 },
                        { title: "列", dataIndex: "column", width: 140 },
                        { title: "问题", dataIndex: "message", className: "wrap-cell" },
                      ]}
                    />
                  }
                />
              ) : (
                <Alert
                  type="success"
                  showIcon
                  title={`共 ${preview.rows} 行：新增 ${preview.create} 人，更新 ${preview.update} 人，不变 ${preview.unchanged} 人`}
                  action={
                    <Button type="primary" loading={busy} onClick={commit} disabled={!preview.create && !preview.update}>
                      确认导入
                    </Button>
                  }
                />
              )}
            </div>
          )}
        </Card>
      )}
      <Table
        size="small"
        rowKey="id"
        loading={staffQ.loading}
        scroll={{ x: true }}
        pagination={{ pageSize: 50, hideOnSinglePage: true }}
        dataSource={staffQ.data ?? []}
        columns={[
          { title: "代号", dataIndex: "code", width: 70 },
          { title: "姓名", dataIndex: "name" },
          { title: "工号", dataIndex: "employee_no" },
          { title: "层级与技能", render: (_, s) => (s.labels ?? []).map((l) => <Tag key={l}>{l}</Tag>) },
          { title: "人员池", render: (_, s) => (s.pools ?? []).map((p) => POOL_TEXT[p] ?? p).join("、") },
          { title: "可去院区", render: (_, s) => ((s.sites ?? []).length ? (s.sites ?? []).join("、") : "全部") },
          {
            title: "在册",
            render: (_, s) =>
              s.employment_start || s.employment_end
                ? `${s.employment_start ?? "…"} 至 ${s.employment_end ?? "…"}`
                : "—",
          },
          { title: "周期目标工时", render: (_, s) => hours(s.target_minutes) },
        ]}
      />
    </div>
  );
}
