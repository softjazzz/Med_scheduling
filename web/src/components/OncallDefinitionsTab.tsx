// S36 T5 (AC-07): Tiered on-call definitions and rotation order management tab.

import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  TeamOutlined,
} from "@ant-design/icons";
import {
  App,
  Button,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from "antd";
import { useEffect, useRef, useState } from "react";

import { api } from "../api/client";
import type {
  OncallDefinition,
  OncallRotationMember,
  OncallScopeLevel,
  OncallTier,
  Staff,
} from "../api/types";
import { ONCALL_SCOPE_LEVEL_TEXT, ONCALL_TIER_TEXT } from "../labels";
import { errorText } from "../useLoad";

export interface ScopeStaffOption {
  staff: Staff;
  wardId: string;
  wardName: string;
}

interface Props {
  tier: OncallTier;
  scopeLevel: OncallScopeLevel;
  scopeId: string | null;
  scopeName: string;
  canManage: boolean;
  definitions: OncallDefinition[];
  loading: boolean;
  includeInactive: boolean;
  onIncludeInactiveChange: (v: boolean) => void;
  candidateStaff: ScopeStaffOption[];
  onReload: () => Promise<void>;
}

interface DefinitionFormValues {
  name: string;
  description: string;
  group_name: string;
  shift_code: string;
  start_time: string;
  end_time: string;
  rotation_enabled: boolean;
}

function formatSegments(segs: OncallDefinition["default_segments"]): string {
  if (!segs || segs.length === 0) return "18:00–08:00";
  return segs.map((s) => `${s.start}–${s.end}`).join("，");
}

export function OncallDefinitionsTab({
  tier,
  scopeLevel,
  scopeId,
  scopeName,
  canManage,
  definitions,
  loading,
  includeInactive,
  onIncludeInactiveChange,
  candidateStaff,
  onReload,
}: Props) {
  const { message } = App.useApp();
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<OncallDefinition | null>(null);
  const [saving, setSaving] = useState(false);
  const [form] = Form.useForm<DefinitionFormValues>();

  const [rotationDef, setRotationDef] = useState<OncallDefinition | null>(null);
  const [rotationDraft, setRotationDraft] = useState<OncallRotationMember[]>([]);
  const [selectedStaffId, setSelectedStaffId] = useState<string | undefined>(undefined);
  const [savingRotation, setSavingRotation] = useState(false);

  // P2-03: Guard post-write refresh callbacks against scope/tier/includeInactive switches or unmount
  const scopeKey = `${tier}:${scopeLevel}:${scopeId ?? ""}:${includeInactive}`;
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

  const openCreate = () => {
    setEditing(null);
    form.setFieldsValue({
      name: "",
      description: "",
      group_name: "默认分组",
      shift_code: tier === "standby" ? "备班" : tier === "oncall_tier2" ? "二值" : "三值",
      start_time: "18:00",
      end_time: "08:00",
      rotation_enabled: true,
    });
    setModalOpen(true);
  };

  const openEdit = (def: OncallDefinition) => {
    setEditing(def);
    const firstSeg = def.default_segments[0];
    form.setFieldsValue({
      name: def.name,
      description: def.description,
      group_name: def.group_name,
      shift_code: def.shift_code,
      start_time: firstSeg?.start ?? "18:00",
      end_time: firstSeg?.end ?? "08:00",
      rotation_enabled: def.rotation_enabled,
    });
    setModalOpen(true);
  };

  const handleSaveDefinition = async (values: DefinitionFormValues) => {
    if (!scopeId) return;
    const originScopeKey = scopeKeyRef.current;
    setSaving(true);
    try {
      const default_segments = [
        { start: values.start_time.trim(), end: values.end_time.trim(), day_offset: 0 },
      ];
      if (editing) {
        await api.patch<OncallDefinition>(`/oncall/definitions/${editing.id}`, {
          expected_version: editing.version,
          name: values.name.trim(),
          description: (values.description ?? "").trim(),
          group_name: values.group_name.trim() || "默认分组",
          shift_code: values.shift_code.trim(),
          default_segments,
          rotation_enabled: values.rotation_enabled,
        });
        message.success("听班定义已更新");
      } else {
        await api.post<OncallDefinition>("/oncall/definitions", {
          tier,
          scope_level: scopeLevel,
          scope_id: scopeId,
          name: values.name.trim(),
          description: (values.description ?? "").trim(),
          group_name: values.group_name.trim() || "默认分组",
          shift_code: values.shift_code.trim(),
          default_segments,
          rotation_enabled: values.rotation_enabled,
        });
        message.success("听班定义已创建");
      }
      if (isSameActiveScope(originScopeKey)) {
        setModalOpen(false);
        await onReload();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setSaving(false);
    }
  };

  const handleToggleActive = async (def: OncallDefinition) => {
    const originScopeKey = scopeKeyRef.current;
    setSaving(true);
    try {
      await api.patch<OncallDefinition>(`/oncall/definitions/${def.id}`, {
        expected_version: def.version,
        active: !def.active,
      });
      message.success(def.active ? "已停用听班定义" : "已重新启用听班定义");
      if (isSameActiveScope(originScopeKey)) {
        await onReload();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setSaving(false);
    }
  };

  const openRotation = (def: OncallDefinition) => {
    setRotationDef(def);
    setRotationDraft(
      [...def.rotation_members].sort((a, b) => a.sort_order - b.sort_order),
    );
    setSelectedStaffId(undefined);
  };

  const addRotationMember = () => {
    if (!selectedStaffId || !rotationDef) return;
    if (rotationDraft.some((m) => m.staff_id === selectedStaffId)) {
      message.warning("该人员已在轮转名单中");
      return;
    }
    const found = candidateStaff.find((c) => c.staff.id === selectedStaffId);
    if (!found) return;
    setRotationDraft((prev) => [
      ...prev,
      {
        id: `draft-${found.staff.id}`,
        staff_id: found.staff.id,
        staff_ward_id: found.wardId,
        staff_code: found.staff.code,
        staff_name: found.staff.name,
        ward_name: found.wardName,
        group_name: rotationDef.group_name || "默认分组",
        sort_order: prev.length,
        qualified: true,
        active: true,
      },
    ]);
    setSelectedStaffId(undefined);
  };

  const moveMember = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= rotationDraft.length) return;
    setRotationDraft((prev) => {
      const next = [...prev];
      const item = next[index];
      const other = next[target];
      if (!item || !other) return prev;
      next[index] = other;
      next[target] = item;
      return next.map((m, i) => ({ ...m, sort_order: i }));
    });
  };

  const removeMember = (staffId: string) => {
    setRotationDraft((prev) =>
      prev.filter((m) => m.staff_id !== staffId).map((m, i) => ({ ...m, sort_order: i })),
    );
  };

  const saveRotation = async () => {
    if (!rotationDef) return;
    const originScopeKey = scopeKeyRef.current;
    setSavingRotation(true);
    try {
      await api.put<OncallDefinition>(`/oncall/definitions/${rotationDef.id}/rotation`, {
        expected_version: rotationDef.version,
        members: rotationDraft.map((m, idx) => ({
          staff_id: m.staff_id,
          group_name: m.group_name || rotationDef.group_name || "默认分组",
          sort_order: idx,
          qualified: m.qualified,
          active: m.active,
        })),
      });
      message.success("轮转顺序已保存");
      if (isSameActiveScope(originScopeKey)) {
        setRotationDef(null);
        await onReload();
      }
    } catch (err) {
      message.error(errorText(err));
    } finally {
      if (mountedRef.current) setSavingRotation(false);
    }
  };

  const remainingCandidates = candidateStaff.filter(
    (c) => !rotationDraft.some((m) => m.staff_id === c.staff.id),
  );

  return (
    <div data-testid="oncall-definitions-tab">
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
          <Typography.Text type="secondary">
            当前范围：{ONCALL_TIER_TEXT[tier]} · {ONCALL_SCOPE_LEVEL_TEXT[scopeLevel]}（{scopeName}）
          </Typography.Text>
          <Space size={4}>
            <Switch
              size="small"
              checked={includeInactive}
              onChange={onIncludeInactiveChange}
              aria-label="显示已停用"
            />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              显示已停用
            </Typography.Text>
          </Space>
        </Space>
        {canManage && (
          <Button
            type="primary"
            icon={<PlusOutlined />}
            disabled={!scopeId}
            onClick={openCreate}
            data-testid="oncall-add-definition-btn"
          >
            新增听班定义
          </Button>
        )}
      </div>

      <Table<OncallDefinition>
        rowKey="id"
        size="small"
        loading={loading}
        dataSource={definitions}
        pagination={false}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无听班定义" /> }}
        columns={[
          {
            title: "名称",
            dataIndex: "name",
            render: (name: string, rec) => (
              <div>
                <strong>{name}</strong>
                {rec.description && (
                  <Typography.Text type="secondary" style={{ display: "block", fontSize: 12 }}>
                    {rec.description}
                  </Typography.Text>
                )}
              </div>
            ),
          },
          { title: "分组", dataIndex: "group_name", width: 110 },
          {
            title: "班次代码",
            dataIndex: "shift_code",
            width: 100,
            render: (code: string) => <Tag color="blue">{code}</Tag>,
          },
          {
            title: "默认时段",
            key: "segments",
            width: 140,
            render: (_, rec) => formatSegments(rec.default_segments),
          },
          {
            title: "轮转名单",
            key: "members",
            render: (_, rec) => (
              <Space size={4} wrap>
                <Tag color="geekblue">{rec.rotation_members.length} 人</Tag>
                {rec.rotation_members.slice(0, 3).map((m, idx) => (
                  <Typography.Text key={m.staff_id} type="secondary" style={{ fontSize: 12 }}>
                    {idx + 1}.{m.staff_name}
                  </Typography.Text>
                ))}
                {rec.rotation_members.length > 3 && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    等
                  </Typography.Text>
                )}
              </Space>
            ),
          },
          {
            title: "状态",
            dataIndex: "active",
            width: 80,
            render: (active: boolean) => (
              <Tag color={active ? "green" : "default"}>{active ? "启用" : "停用"}</Tag>
            ),
          },
          {
            title: "操作",
            key: "actions",
            width: 220,
            render: (_, rec) => (
              <Space size={4} wrap>
                <Button
                  size="small"
                  icon={<TeamOutlined />}
                  onClick={() => openRotation(rec)}
                  data-testid={`oncall-rotation-btn-${rec.id}`}
                >
                  {canManage ? "维护轮转" : "查看轮转"}
                </Button>
                {canManage && (
                  <>
                    <Button
                      size="small"
                      icon={<EditOutlined />}
                      onClick={() => openEdit(rec)}
                      data-testid={`oncall-edit-def-btn-${rec.id}`}
                    >
                      编辑
                    </Button>
                    <Button
                      size="small"
                      danger={rec.active}
                      loading={saving}
                      onClick={() => void handleToggleActive(rec)}
                    >
                      {rec.active ? "停用" : "启用"}
                    </Button>
                  </>
                )}
              </Space>
            ),
          },
        ]}
      />

      <Modal
        open={modalOpen}
        title={editing ? "编辑听班定义" : `新增${ONCALL_TIER_TEXT[tier]}定义`}
        onCancel={() => setModalOpen(false)}
        onOk={() => form.submit()}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        destroyOnHidden
      >
        <div data-testid="oncall-definition-modal">
          <Form form={form} layout="vertical" onFinish={(v) => void handleSaveDefinition(v)}>
            <Form.Item
              name="name"
              label="定义名称"
              rules={[{ required: true, message: "请输入定义名称" }]}
            >
              <Input placeholder="例如：大科夜班二值 / 院区总值三值" />
            </Form.Item>
            <Form.Item name="group_name" label="分组名称" rules={[{ required: true }]}>
              <Input placeholder="默认分组" />
            </Form.Item>
            <Form.Item
              name="shift_code"
              label="班次代码"
              rules={[{ required: true, message: "请输入班次代码" }]}
            >
              <Input placeholder="例如：二值 / 三值 / 备班" />
            </Form.Item>
            <Space style={{ display: "flex" }} size={12}>
              <Form.Item
                name="start_time"
                label="默认开始时间（HH:MM）"
                rules={[{ required: true, pattern: /^\d{2}:\d{2}$/, message: "格式如 18:00" }]}
              >
                <Input placeholder="18:00" />
              </Form.Item>
              <Form.Item
                name="end_time"
                label="默认结束时间（HH:MM）"
                rules={[{ required: true, pattern: /^\d{2}:\d{2}$/, message: "格式如 08:00" }]}
              >
                <Input placeholder="08:00" />
              </Form.Item>
            </Space>
            <Form.Item name="description" label="说明">
              <Input.TextArea rows={2} placeholder="可选：听班职责或响应时限说明" />
            </Form.Item>
            <Form.Item name="rotation_enabled" label="启用自动轮转" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Form>
        </div>
      </Modal>

      <Drawer
        open={rotationDef !== null}
        onClose={() => setRotationDef(null)}
        title={rotationDef ? `轮转顺序维护 · ${rotationDef.name}` : "轮转顺序维护"}
        size={520}
        extra={
          canManage ? (
            <Button
              type="primary"
              loading={savingRotation}
              onClick={() => void saveRotation()}
              data-testid="rotation-save-btn"
            >
              保存轮转顺序
            </Button>
          ) : null
        }
      >
        <div data-testid="oncall-rotation-drawer">
          {canManage && (
            <Space.Compact style={{ width: "100%", marginBottom: 12 }}>
              <Select
                style={{ width: "100%" }}
                showSearch
                optionFilterProp="label"
                placeholder="选择目标组织范围内的在册人员"
                value={selectedStaffId}
                onChange={setSelectedStaffId}
                options={remainingCandidates.map((c) => ({
                  value: c.staff.id,
                  label: `${c.staff.name}（${c.staff.code} · ${c.wardName}）`,
                }))}
                aria-label="添加轮转人员"
                data-testid="rotation-staff-select"
              />
              <Button
                type="primary"
                icon={<PlusOutlined />}
                disabled={!selectedStaffId}
                onClick={addRotationMember}
                data-testid="rotation-add-member-btn"
              >
                添加
              </Button>
            </Space.Compact>
          )}

          <Table<OncallRotationMember>
            rowKey="staff_id"
            size="small"
            pagination={false}
            dataSource={rotationDraft}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无轮转成员" /> }}
            columns={[
              {
                title: "顺位",
                key: "order",
                width: 60,
                render: (_, __, idx) => <Tag color="blue">#{idx + 1}</Tag>,
              },
              {
                title: "人员",
                key: "staff",
                render: (_, rec) => (
                  <span>
                    <strong>{rec.staff_name}</strong>（{rec.staff_code}）
                    <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 4 }}>
                      {rec.ward_name}
                    </Typography.Text>
                  </span>
                ),
              },
              {
                title: "操作",
                key: "actions",
                width: 130,
                render: (_, rec, idx) =>
                  canManage ? (
                    <Space size={4}>
                      <Button
                        size="small"
                        icon={<ArrowUpOutlined />}
                        disabled={idx === 0}
                        onClick={() => moveMember(idx, -1)}
                        aria-label={`上移 ${rec.staff_name}`}
                        data-testid={`rotation-move-up-${rec.staff_code}`}
                      />
                      <Button
                        size="small"
                        icon={<ArrowDownOutlined />}
                        disabled={idx === rotationDraft.length - 1}
                        onClick={() => moveMember(idx, 1)}
                        aria-label={`下移 ${rec.staff_name}`}
                        data-testid={`rotation-move-down-${rec.staff_code}`}
                      />
                      <Button
                        size="small"
                        danger
                        icon={<DeleteOutlined />}
                        onClick={() => removeMember(rec.staff_id)}
                        aria-label={`移除 ${rec.staff_name}`}
                      />
                    </Space>
                  ) : null,
              },
            ]}
          />
        </div>
      </Drawer>
    </div>
  );
}
