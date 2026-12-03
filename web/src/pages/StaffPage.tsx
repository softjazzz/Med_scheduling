// Staff list, single-record CRUD/phone/archive, pregnancy drawer, specialist & support tabs,
// and Excel import (S03 AC-21..23; S08 AC-17; S42 AC-01..05).

import { KeyOutlined, PlusOutlined, ReloadOutlined, SwapOutlined, UploadOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Drawer, Popconfirm, Space, Switch, Table, Tabs, Tag, Upload } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useMemo, useState } from "react";

import { api, download } from "../api/client";
import type { StaffDetail } from "../api/s42aTypes";
import type { ImportPreview } from "../api/types";
import { canManageUserCredentials } from "../components/s43bHelpers";
import { SpecialistAuthTab } from "../components/SpecialistAuthTab";
import {
  canEditStaffPhone,
  canManagePregnancy,
  canOpenPregnancyDrawer,
  canViewPregnancyColumn,
  canViewSpecialistTab,
  canViewStaffPhoneColumn,
  canViewSupportWardTab,
  formatConflictMessage,
  PREGNANCY_STATUS_TEXT,
  shouldShowStaffTabs,
} from "../components/staffAdminHelpers";
import { StaffFormModal } from "../components/StaffFormModal";
import { StaffPregnancyDrawer } from "../components/StaffPregnancyDrawer";
import { SupportWardAuthTab } from "../components/SupportWardAuthTab";
import { SupportWardRequestPanel } from "../components/SupportWardRequestPanel";
import { UserCredentialsModal } from "../components/UserCredentialsModal";
import { useSession, wardPath } from "../context";
import { hours, POOL_TEXT } from "../labels";
import { errorText, useLoad } from "../useLoad";
import "./staff-admin.css";

export function StaffPage() {
  const session = useSession();
  const { message } = App.useApp();
  const base = wardPath(session);
  const role = session.me.role;
  const isNurse = role === "nurse";
  const showTabs = shouldShowStaffTabs(role);

  const [activeTab, setActiveTab] = useState("roster");
  const [includeArchived, setIncludeArchived] = useState(false);

  const staffQ = useLoad(
    () =>
      api.get<StaffDetail[]>(
        `${base}/staff${!isNurse && includeArchived ? "?include_archived=true" : ""}`,
      ),
    [base, isNurse, includeArchived],
  );

  // Excel import state (preserved verbatim for S03 / S08 / run.mjs regressions)
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [busy, setBusy] = useState(false);

  // Single-staff CRUD modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [modalMode, setModalMode] = useState<"create" | "edit">("create");
  const [editingStaff, setEditingStaff] = useState<StaffDetail | null>(null);
  const [archivingId, setArchivingId] = useState<string | null>(null);
  const [archiveError, setArchiveError] = useState<string | null>(null);

  // Pregnancy drawer state
  const [pregnancyStaff, setPregnancyStaff] = useState<StaffDetail | null>(null);

  // S43-B: head_nurse support-request drawer (preserves flat #/staff layout without tabs)
  // & manager user credentials modal
  const [supportDrawerOpen, setSupportDrawerOpen] = useState(false);
  const [credentialsModalOpen, setCredentialsModalOpen] = useState(false);
  const canManageCredentials = canManageUserCredentials(role);
  const isHeadNurse = role === "head_nurse";

  const staffList = staffQ.data ?? [];
  const existingLabels = useMemo(() => {
    const set = new Set<string>();
    for (const s of staffList) {
      for (const lbl of s.labels ?? []) set.add(lbl);
    }
    return Array.from(set);
  }, [staffList]);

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
      const done = await api.upload<{ created: number; updated: number }>(
        `${base}/staff-import/commit`,
        form,
        true,
      );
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

  const openCreateModal = () => {
    setModalMode("create");
    setEditingStaff(null);
    setModalOpen(true);
  };

  const openEditModal = (staff: StaffDetail) => {
    setModalMode("edit");
    setEditingStaff(staff);
    setModalOpen(true);
  };

  const handleArchive = async (staff: StaffDetail) => {
    setArchiveError(null);
    setArchivingId(staff.id);
    try {
      await api.post<StaffDetail>(`${base}/staff/${staff.id}/archive`, {
        expected_version: staff.version ?? 0,
      });
      message.success(`已停用 ${staff.name}（${staff.code}）`);
      await staffQ.reload();
      await session.refreshMe();
    } catch (err) {
      const text = formatConflictMessage(err);
      setArchiveError(text);
      message.error(text);
    } finally {
      setArchivingId(null);
    }
  };

  const columns = useMemo<ColumnsType<StaffDetail>>(() => {
    if (isNurse) {
      return [
        { title: "代号", dataIndex: "code", width: 80 },
        {
          title: "姓名",
          render: (_, s) => (
            <Space size={4}>
              <span>{s.name}</span>
              {session.me.staff_id && s.id === session.me.staff_id && <Tag color="blue">本人</Tag>}
            </Space>
          ),
        },
        {
          title: "手机号",
          width: 140,
          render: (_, s) =>
            session.me.staff_id && s.id === session.me.staff_id && s.phone ? s.phone : "—",
        },
        {
          title: "孕哺限制",
          width: 160,
          render: (_, s) => {
            if (!canOpenPregnancyDrawer(role, session.me.staff_id, s.id)) return "—";
            return (
              <Space size={6}>
                {s.pregnancy_lactation?.active && (
                  <Tag color="magenta">
                    {PREGNANCY_STATUS_TEXT[s.pregnancy_lactation.status_type]}
                  </Tag>
                )}
                <Button
                  size="small"
                  type="link"
                  onClick={() => setPregnancyStaff(s)}
                  data-testid={`staff-pregnancy-btn-${s.code}`}
                >
                  查看本人限制
                </Button>
              </Space>
            );
          },
        },
      ];
    }

    const cols: ColumnsType<StaffDetail> = [
      {
        title: "代号",
        width: 96,
        render: (_, s) => (
          <Space size={4}>
            <span>{s.code}</span>
            {s.archived && <Tag data-testid={`staff-archived-tag-${s.code}`}>已停用</Tag>}
          </Space>
        ),
      },
      {
        title: "姓名",
        render: (_, s) => (
          <Space size={4}>
            <span>{s.name}</span>
            {s.mentor_qualified && <Tag color="cyan">带教</Tag>}
          </Space>
        ),
      },
      { title: "工号", dataIndex: "employee_no", width: 100 },
      { title: "职称", render: (_, s) => s.job_title || "—", width: 96 },
    ];

    if (canViewStaffPhoneColumn(role)) {
      cols.push({
        title: "手机号",
        width: 128,
        render: (_, s) => s.phone || "—",
      });
    }

    cols.push(
      {
        title: "层级与技能",
        render: (_, s) => (s.labels ?? []).map((l) => <Tag key={l}>{l}</Tag>),
      },
      {
        title: "人员池",
        render: (_, s) => (s.pools ?? []).map((p) => POOL_TEXT[p] ?? p).join("、"),
      },
      {
        title: "可去院区",
        render: (_, s) => ((s.sites ?? []).length ? (s.sites ?? []).join("、") : "全部"),
      },
      {
        title: "在册",
        render: (_, s) =>
          s.employment_start || s.employment_end
            ? `${s.employment_start ?? "…"} 至 ${s.employment_end ?? "…"}`
            : "—",
      },
      { title: "周期目标工时", render: (_, s) => hours(s.target_minutes), width: 108 },
    );

    if (canViewPregnancyColumn(role)) {
      cols.push({
        title: "孕哺状态",
        width: 148,
        render: (_, s) => (
          <Space size={6}>
            {s.pregnancy_lactation?.active ? (
              <Tag color="magenta" data-testid={`staff-pregnancy-tag-${s.code}`}>
                {PREGNANCY_STATUS_TEXT[s.pregnancy_lactation.status_type]}
              </Tag>
            ) : (
              <span className="staff-count-caption">无</span>
            )}
            <Button
              size="small"
              type="link"
              onClick={() => setPregnancyStaff(s)}
              aria-label={`孕哺限制 ${s.name}`}
              data-testid={`staff-pregnancy-btn-${s.code}`}
            >
              {canManagePregnancy(role, session.canWrite) ? "管理" : "查看"}
            </Button>
          </Space>
        ),
      });
    }

    if (session.canWrite) {
      cols.push({
        title: "操作",
        width: 132,
        render: (_, s) => (
          <Space size={4}>
            <Button
              size="small"
              type="link"
              disabled={s.archived}
              onClick={() => openEditModal(s)}
              aria-label={`编辑 ${s.name}`}
              data-testid={`staff-edit-btn-${s.code}`}
            >
              编辑
            </Button>
            <Popconfirm
              title={`确认停用 ${s.name}（${s.code}）？`}
              description="停用后该人员将不再参与排班；若规则仍引用该人员将被拦截。"
              okText="确认停用"
              cancelText="取消"
              disabled={s.archived}
              onConfirm={() => void handleArchive(s)}
            >
              <Button
                size="small"
                type="link"
                danger
                disabled={s.archived}
                loading={archivingId === s.id}
                aria-label={`停用 ${s.name}`}
                data-testid={`staff-archive-btn-${s.code}`}
              >
                停用
              </Button>
            </Popconfirm>
          </Space>
        ),
      });
    }

    return cols;
  }, [archivingId, isNurse, role, session.canWrite, session.me.staff_id]);

  const rosterToolbarContent = (
    <div className="staff-toolbar-row">
      <div className="staff-toolbar-group">
        <span className="staff-count-caption">显示已停用</span>
        <Switch
          size="small"
          checked={includeArchived}
          onChange={setIncludeArchived}
          aria-label="显示已停用"
          data-testid="staff-include-archived-switch"
        />
        <span className="staff-count-caption" data-testid="staff-total-count">
          共 {staffList.length} 人
        </span>
        <Button
          size="small"
          icon={<ReloadOutlined />}
          loading={staffQ.loading}
          onClick={() => void staffQ.reload()}
          data-testid="staff-refresh-btn"
        >
          刷新
        </Button>
      </div>
      <div className="staff-toolbar-group">
        {isHeadNurse && session.canWrite && (
          <Button
            icon={<SwapOutlined />}
            onClick={() => setSupportDrawerOpen(true)}
            data-testid="staff-support-requests-open-btn"
          >
            申请跨区支援
          </Button>
        )}
        {canManageCredentials && (
          <Button
            icon={<KeyOutlined />}
            onClick={() => setCredentialsModalOpen(true)}
            data-testid="staff-credentials-open-btn"
          >
            账号密码管理
          </Button>
        )}
        {session.canWrite && (
          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={openCreateModal}
            data-testid="staff-create-btn"
          >
            新增人员
          </Button>
        )}
      </div>
    </div>
  );

  const importCard = session.canWrite ? (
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
                <Button
                  type="primary"
                  loading={busy}
                  onClick={commit}
                  disabled={!preview.create && !preview.update}
                >
                  确认导入
                </Button>
              }
            />
          )}
        </div>
      )}
    </Card>
  ) : null;

  const rosterTable = (
    <Table<StaffDetail>
      size="small"
      rowKey="id"
      loading={staffQ.loading}
      scroll={{ x: true }}
      pagination={{ pageSize: 50, hideOnSinglePage: true }}
      dataSource={staffList}
      columns={columns}
      data-testid="staff-table"
    />
  );

  const tabItems = useMemo(() => {
    if (!showTabs) return [];
    const items = [
      {
        key: "roster",
        label: "病区人员名册",
        children: (
          <div>
            <div className="staff-subtoolbar mb">{rosterToolbarContent}</div>
            {archiveError && (
              <Alert
                type="error"
                showIcon
                closable
                onClose={() => setArchiveError(null)}
                className="mb"
                data-testid="staff-archive-error"
                title={archiveError}
              />
            )}
            {importCard}
            {rosterTable}
          </div>
        ),
      },
    ];
    if (canViewSpecialistTab(role)) {
      items.push({
        key: "specialists",
        label: "排班专员授权",
        children: activeTab === "specialists" ? <SpecialistAuthTab /> : <div />,
      });
    }
    if (canViewSupportWardTab(role)) {
      items.push({
        key: "support-wards",
        label: "跨区支援授权",
        children: activeTab === "support-wards" ? <SupportWardAuthTab /> : <div />,
      });
    }
    return items;
  }, [activeTab, archiveError, importCard, role, rosterTable, rosterToolbarContent, showTabs]);

  return (
    <div className="page">
      {showTabs ? (
        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={tabItems}
          data-testid="staff-admin-tabs"
        />
      ) : (
        <>
          {!isNurse && <div className="toolbar">{rosterToolbarContent}</div>}
          {archiveError && (
            <Alert
              type="error"
              showIcon
              closable
              onClose={() => setArchiveError(null)}
              className="mb"
              data-testid="staff-archive-error"
              title={archiveError}
            />
          )}
          {importCard}
          {rosterTable}
        </>
      )}

      {session.canWrite && (
        <StaffFormModal
          open={modalOpen}
          mode={modalMode}
          wardId={session.ward.id}
          staff={editingStaff}
          wardSites={session.ward.sites}
          canEditPhone={canEditStaffPhone(role)}
          existingLabels={existingLabels}
          onClose={() => setModalOpen(false)}
          onSaved={async () => {
            await staffQ.reload();
            await session.refreshMe();
          }}
          onConflictRefresh={async () => {
            await staffQ.reload();
          }}
        />
      )}

      <StaffPregnancyDrawer
        open={Boolean(pregnancyStaff)}
        wardId={session.ward.id}
        staff={pregnancyStaff}
        canManage={canManagePregnancy(role, session.canWrite)}
        onClose={() => setPregnancyStaff(null)}
        onChanged={async () => {
          await staffQ.reload();
        }}
      />

      {isHeadNurse && (
        <Drawer
          title="跨病区支援申请"
          open={supportDrawerOpen}
          onClose={() => setSupportDrawerOpen(false)}
          size={860}
          styles={{ wrapper: { maxWidth: "100vw" } }}
          destroyOnHidden
        >
          <div data-testid="staff-support-requests-drawer">
            {supportDrawerOpen && <SupportWardRequestPanel compact />}
          </div>
        </Drawer>
      )}

      {canManageCredentials && (
        <UserCredentialsModal
          open={credentialsModalOpen}
          onClose={() => setCredentialsModalOpen(false)}
        />
      )}
    </div>
  );
}
