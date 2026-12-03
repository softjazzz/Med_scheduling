// Cross-ward support direct grant & revocation tab (S42 AC-05).
// Strictly visible and mounted for `dept_head_nurse` and `nursing_dept`.

import { PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Form, Modal, Popconfirm, Select, Table, Tag } from "antd";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type { OrgTree, StaffDetail, SupportWardGrant } from "../api/s42aTypes";
import { useSession } from "../context";
import { errorText } from "../useLoad";
import {
  flattenOrgTree,
  formatScopeLabel,
  getReadableDepartments,
  getTargetSupportWards,
} from "./staffAdminHelpers";
import { SupportWardRequestPanel } from "./SupportWardRequestPanel";

interface SupportFormValues {
  home_ward_id: string;
  staff_id: string;
  support_ward_id: string;
}

export function SupportWardAuthTab() {
  const session = useSession();
  const { message } = App.useApp();
  const [form] = Form.useForm<SupportFormValues>();

  const [orgTree, setOrgTree] = useState<OrgTree | null>(null);
  const [orgLoading, setOrgLoading] = useState(false);
  const [selectedDeptId, setSelectedDeptId] = useState<string | undefined>(undefined);

  const [grants, setGrants] = useState<SupportWardGrant[]>([]);
  const [grantsLoading, setGrantsLoading] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [homeWardId, setHomeWardId] = useState<string | undefined>(undefined);
  const [homeStaff, setHomeStaff] = useState<StaffDetail[]>([]);
  const [homeStaffLoading, setHomeStaffLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const flatOrg = useMemo(() => flattenOrgTree(orgTree), [orgTree]);
  const readableDepts = useMemo(
    () => getReadableDepartments(orgTree, session.me.scopes),
    [orgTree, session.me.scopes],
  );
  const selectedDept = useMemo(
    () => readableDepts.find((d) => d.id === selectedDeptId) ?? null,
    [readableDepts, selectedDeptId],
  );

  const loadOrg = useCallback(async () => {
    setOrgLoading(true);
    try {
      const tree = await api.get<OrgTree>("/org/tree");
      setOrgTree(tree);
      const depts = getReadableDepartments(tree, session.me.scopes);
      setSelectedDeptId((prev) => {
        if (prev && depts.some((d) => d.id === prev)) return prev;
        const currentWardDept = session.ward.department_id;
        if (currentWardDept && depts.some((d) => d.id === currentWardDept)) {
          return currentWardDept;
        }
        return depts[0]?.id;
      });
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setOrgLoading(false);
    }
  }, [message, session.me.scopes, session.ward.department_id]);

  const loadGrants = useCallback(async () => {
    if (!selectedDeptId) {
      setGrants([]);
      return;
    }
    setGrantsLoading(true);
    try {
      const list = await api.get<SupportWardGrant[]>(
        `/departments/${selectedDeptId}/support-wards`,
      );
      setGrants(list);
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setGrantsLoading(false);
    }
  }, [message, selectedDeptId]);

  useEffect(() => {
    void loadOrg();
  }, [loadOrg]);

  useEffect(() => {
    void loadGrants();
  }, [loadGrants]);

  const loadHomeWardStaff = useCallback(
    async (wardId: string) => {
      setHomeStaffLoading(true);
      try {
        const list = await api.get<StaffDetail[]>(`/wards/${wardId}/staff?include_archived=false`);
        setHomeStaff(list.filter((s) => !s.archived));
      } catch (err) {
        message.error(errorText(err));
        setHomeStaff([]);
      } finally {
        setHomeStaffLoading(false);
      }
    },
    [message],
  );

  const openCreateModal = () => {
    setSubmitError(null);
    form.resetFields();
    setHomeWardId(undefined);
    setHomeStaff([]);
    setModalOpen(true);
  };

  const handleHomeWardChange = (nextWardId: string) => {
    setHomeWardId(nextWardId);
    form.setFieldsValue({ staff_id: undefined });
    if (form.getFieldValue("support_ward_id") === nextWardId) {
      form.setFieldsValue({ support_ward_id: undefined });
    }
    void loadHomeWardStaff(nextWardId);
  };

  const targetSupportWards = useMemo(
    () => getTargetSupportWards(selectedDept?.wards ?? [], homeWardId),
    [selectedDept, homeWardId],
  );

  const handleCreateSubmit = async () => {
    if (!selectedDeptId || !selectedDept?.canWrite) return;
    setSubmitError(null);
    let values: SupportFormValues;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }

    setSubmitting(true);
    try {
      await api.post<SupportWardGrant>(`/departments/${selectedDeptId}/support-wards`, {
        staff_id: values.staff_id,
        home_ward_id: values.home_ward_id,
        support_ward_id: values.support_ward_id,
      });
      message.success("已新增跨区支援授权");
      setModalOpen(false);
      await loadGrants();
      await session.refreshMe();
    } catch (err) {
      setSubmitError(errorText(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleRevoke = async (grant: SupportWardGrant) => {
    if (!selectedDeptId) return;
    setRevokingId(grant.id);
    try {
      await api.del<SupportWardGrant>(
        `/departments/${selectedDeptId}/support-wards/${grant.id}`,
      );
      message.success("已撤销跨区支援授权");
      await loadGrants();
      await session.refreshMe();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setRevokingId(null);
    }
  };

  const canCreate = Boolean(selectedDept?.canWrite && (selectedDept?.wards.length ?? 0) >= 2);

  return (
    <div data-testid="support-ward-auth-tab">
      <Alert
        type="info"
        showIcon
        className="mb"
        data-testid="support-ward-s43-notice"
        title="已启用 S43 跨区支援二级申请审批流：同大科申请由科护士长或护理部审批，跨大科申请须由护理部终审；下方同时保留大科直接授权。"
      />

      <SupportWardRequestPanel onApproved={loadGrants} />

      <Card size="small" title="大科跨病区支援授权">
        <div className="staff-toolbar-row mb">
          <div className="staff-toolbar-group">
            <span className="staff-count-caption">所属大科</span>
            <Select
              className="staff-dept-select support-dept-select"
              loading={orgLoading}
              placeholder="选择大科"
              value={selectedDeptId}
              onChange={setSelectedDeptId}
              options={readableDepts.map((d) => ({
                value: d.id,
                label: `${d.name}（${d.code}）`,
              }))}
              aria-label="选择大科"
              data-testid="support-dept-select"
            />
            {selectedDept && (
              <Tag color={selectedDept.canWrite ? "blue" : "default"}>
                {selectedDept.canWrite ? "可写大科" : "只读大科"}
              </Tag>
            )}
            <Button
              size="small"
              icon={<ReloadOutlined />}
              loading={grantsLoading}
              onClick={() => void loadGrants()}
            >
              刷新
            </Button>
          </div>

          {selectedDept?.canWrite && (
            <Button
              type="primary"
              icon={<PlusOutlined />}
              disabled={!canCreate}
              onClick={openCreateModal}
              data-testid="support-grant-open-btn"
            >
              新增跨区支援
            </Button>
          )}
        </div>

        {selectedDept && selectedDept.wards.length < 2 && (
          <Alert
            type="warning"
            showIcon
            className="mb"
            title="当前大科下少于 2 个病区，无法配置跨病区支援。"
          />
        )}

        <Table<SupportWardGrant>
          size="small"
          rowKey="id"
          loading={grantsLoading}
          scroll={{ x: true }}
          pagination={{ pageSize: 20, hideOnSinglePage: true }}
          dataSource={grants}
          data-testid="support-grants-table"
          columns={[
            { title: "人员代号", render: (_, g) => g.staff_code || "—", width: 95 },
            { title: "姓名", render: (_, g) => g.staff_name || g.staff_id, width: 120 },
            {
              title: "所属病区",
              render: (_, g) => formatScopeLabel("ward", g.home_ward_id, flatOrg.scopeLabelMap),
            },
            {
              title: "支援病区",
              render: (_, g) => formatScopeLabel("ward", g.support_ward_id, flatOrg.scopeLabelMap),
            },
            {
              title: "创建时间",
              width: 165,
              render: (_, g) => g.created_at.slice(0, 19).replace("T", " "),
            },
            ...(selectedDept?.canWrite
              ? [
                  {
                    title: "操作",
                    width: 110,
                    render: (_: unknown, g: SupportWardGrant) => (
                      <Popconfirm
                        title="确认撤销该跨区支援授权？"
                        description="撤销后该人员将不再作为目标病区的跨区支援人选。"
                        okText="确认撤销"
                        cancelText="取消"
                        onConfirm={() => void handleRevoke(g)}
                      >
                        <Button
                          size="small"
                          danger
                          loading={revokingId === g.id}
                          data-testid={`support-revoke-btn-${g.id}`}
                        >
                          撤销支援
                        </Button>
                      </Popconfirm>
                    ),
                  },
                ]
              : []),
          ]}
        />
      </Card>

      <Modal
        open={modalOpen}
        title={selectedDept ? `新增跨区支援：${selectedDept.name}` : "新增跨区支援"}
        onCancel={() => setModalOpen(false)}
        onOk={() => void handleCreateSubmit()}
        okText="确认授权"
        cancelText="取消"
        confirmLoading={submitting}
        destroyOnHidden
        okButtonProps={{ "data-testid": "support-grant-submit" } as Record<string, string>}
      >
        <div data-testid="support-grant-modal">
          {submitError && (
            <Alert
              type="error"
              showIcon
              className="mb"
              data-testid="support-grant-error"
              title={submitError}
            />
          )}

          <Form form={form} layout="vertical" requiredMark="optional">
            <Form.Item
              label="所属病区"
              name="home_ward_id"
              rules={[{ required: true, message: "请选择所属病区" }]}
            >
              <Select
                className="support-home-ward-select"
                placeholder="选择人员所属病区"
                onChange={handleHomeWardChange}
                options={(selectedDept?.wards ?? []).map((w) => ({
                  value: w.id,
                  label: `${w.name}（${w.code}）`,
                }))}
                aria-label="所属病区"
              />
            </Form.Item>

            <Form.Item
              label="支援人员"
              name="staff_id"
              rules={[{ required: true, message: "请选择支援人员" }]}
            >
              <Select
                className="support-staff-select"
                placeholder={homeWardId ? "选择在册人员" : "请先选择所属病区"}
                disabled={!homeWardId}
                loading={homeStaffLoading}
                options={homeStaff.map((s) => ({
                  value: s.id,
                  label: `${s.name}（${s.code}）`,
                }))}
                aria-label="支援人员"
              />
            </Form.Item>

            <Form.Item
              label="目标支援病区"
              name="support_ward_id"
              rules={[{ required: true, message: "请选择目标支援病区" }]}
            >
              <Select
                className="support-target-ward-select"
                placeholder="选择同大科内其他病区"
                disabled={!homeWardId}
                options={targetSupportWards.map((w) => ({
                  value: w.id,
                  label: `${w.name}（${w.code}）`,
                }))}
                aria-label="目标支援病区"
              />
            </Form.Item>
          </Form>
        </div>
      </Modal>
    </div>
  );
}
