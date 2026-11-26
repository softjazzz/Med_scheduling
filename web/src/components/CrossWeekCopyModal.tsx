// S34 T4 / AC-06: Cross-week roster copy modal with dry_run preview, 3 conflict strategies, and cross-month guard.

import { Alert, Checkbox, Descriptions, Form, Modal, Select, Spin, Tag, Typography } from "antd";
import { useEffect, useMemo, useState } from "react";

import { api } from "../api/client";
import type { ConflictStrategy, CopyFromWeekResponse, Period, WardSummary } from "../api/types";
import { errorText } from "../useLoad";
import { CONFLICT_STRATEGY_OPTIONS } from "./BatchActionBar";

export interface CrossWeekCopyModalProps {
  open: boolean;
  onClose: () => void;
  wardId: string;
  wards: WardSummary[];
  role: string;
  crossWardCopyIds: readonly string[];
  targetPeriod: Period | null;
  currentWardPeriods: Period[];
  onCopied: (result: CopyFromWeekResponse) => void;
}

export function CrossWeekCopyModal({
  open,
  onClose,
  wardId,
  wards,
  role,
  crossWardCopyIds,
  targetPeriod,
  currentWardPeriods,
  onCopied,
}: CrossWeekCopyModalProps) {
  const [sourceWardId, setSourceWardId] = useState<string>(wardId);
  const [sourcePeriods, setSourcePeriods] = useState<Period[]>(currentWardPeriods);
  const [loadingPeriods, setLoadingPeriods] = useState(false);
  const [sourcePeriodId, setSourcePeriodId] = useState<string | null>(null);
  const [strategy, setStrategy] = useState<ConflictStrategy>("empty_only");
  const [includeOncall, setIncludeOncall] = useState(false);
  const [allowCrossMonth, setAllowCrossMonth] = useState(false);
  const [preview, setPreview] = useState<CopyFromWeekResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  // Eligible source wards based on role and cross_ward_copy_ward_ids
  const eligibleWards = useMemo(() => {
    const current = wards.find((w) => w.id === wardId);
    if (!current) return wards;
    if (role === "nursing_dept" || role === "dept_head_nurse") return wards;
    if (role === "scheduler_specialist") {
      if (!crossWardCopyIds.includes(wardId)) return [current];
      const set = new Set(crossWardCopyIds);
      return wards.filter((w) => w.id === wardId || set.has(w.id));
    }
    // head_nurse: same department or explicit cross_ward_copy_ward_ids
    const set = new Set(crossWardCopyIds);
    return wards.filter(
      (w) =>
        w.id === wardId ||
        set.has(w.id) ||
        (current.department_id != null && w.department_id === current.department_id),
    );
  }, [wards, wardId, role, crossWardCopyIds]);

  // Reset when modal opens
  useEffect(() => {
    if (!open) return;
    setSourceWardId(wardId);
    setSourcePeriods(currentWardPeriods);
    setStrategy("empty_only");
    setIncludeOncall(false);
    setAllowCrossMonth(false);
    setPreview(null);
    setPreviewError(null);
    setSubmitError(null);
  }, [open, wardId, currentWardPeriods]);

  // Load periods when switching source ward
  useEffect(() => {
    if (!open) return;
    if (sourceWardId === wardId) {
      setSourcePeriods(currentWardPeriods);
      return;
    }
    let alive = true;
    setLoadingPeriods(true);
    api
      .get<Period[]>(`/wards/${sourceWardId}/periods`)
      .then((list) => {
        if (alive) setSourcePeriods(list);
      })
      .catch(() => {
        if (alive) setSourcePeriods([]);
      })
      .finally(() => {
        if (alive) setLoadingPeriods(false);
      });
    return () => {
      alive = false;
    };
  }, [open, sourceWardId, wardId, currentWardPeriods]);

  // Filter candidate source periods: same days, not targetPeriod itself, has roster_version > 0
  const candidatePeriods = useMemo(() => {
    if (!targetPeriod) return [];
    return sourcePeriods.filter(
      (p) =>
        p.id !== targetPeriod.id &&
        p.days === targetPeriod.days &&
        (p.published_version !== null || p.roster_version > 0),
    );
  }, [sourcePeriods, targetPeriod]);

  // Pick default source period when candidate list changes
  useEffect(() => {
    if (!open) return;
    if (sourcePeriodId && candidatePeriods.some((p) => p.id === sourcePeriodId)) return;
    setSourcePeriodId(candidatePeriods[0]?.id ?? null);
  }, [open, candidatePeriods, sourcePeriodId]);

  // Live dry_run preview
  useEffect(() => {
    if (!open || !targetPeriod || !sourcePeriodId) {
      setPreview(null);
      setPreviewError(null);
      return;
    }
    let alive = true;
    setPreviewLoading(true);
    setPreviewError(null);
    setSubmitError(null);
    setAllowCrossMonth(false);
    api
      .post<CopyFromWeekResponse>(`/wards/${wardId}/periods/${targetPeriod.id}/rosters/copy-from-week`, {
        expected_version: targetPeriod.roster_version,
        source_period_id: sourcePeriodId,
        source_ward_id: sourceWardId === wardId ? null : sourceWardId,
        strategy,
        allow_cross_month: false,
        include_oncall: includeOncall,
        dry_run: true,
      })
      .then((res) => {
        if (alive) setPreview(res);
      })
      .catch((err: unknown) => {
        if (alive) {
          setPreview(null);
          setPreviewError(errorText(err));
        }
      })
      .finally(() => {
        if (alive) setPreviewLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [open, wardId, targetPeriod, sourceWardId, sourcePeriodId, strategy, includeOncall]);

  const handleConfirm = async () => {
    if (!targetPeriod || !sourcePeriodId) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const res = await api.post<CopyFromWeekResponse>(
        `/wards/${wardId}/periods/${targetPeriod.id}/rosters/copy-from-week`,
        {
          expected_version: targetPeriod.roster_version,
          source_period_id: sourcePeriodId,
          source_ward_id: sourceWardId === wardId ? null : sourceWardId,
          strategy,
          allow_cross_month: allowCrossMonth,
          include_oncall: includeOncall,
          dry_run: false,
          note: "跨周复制",
        },
      );
      onCopied(res);
      onClose();
    } catch (err) {
      setSubmitError(errorText(err));
    } finally {
      setSubmitting(false);
    }
  };

  const crossMonthNeedsConfirm = Boolean(preview?.cross_month && !allowCrossMonth);

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title="跨周复制班表"
      okText="确认复制"
      cancelText="取消"
      confirmLoading={submitting}
      okButtonProps={{
        disabled: !sourcePeriodId || previewLoading || !!previewError || crossMonthNeedsConfirm,
        id: "cross-week-copy-confirm",
      }}
      onOk={() => void handleConfirm()}
      destroyOnHidden
    >
      <Form layout="vertical" size="middle">
        {eligibleWards.length > 1 && (
          <Form.Item label="源病区">
            <Select
              aria-label="源病区"
              data-testid="copy-source-ward"
              value={sourceWardId}
              onChange={(v) => {
                setSourceWardId(v);
                setSourcePeriodId(null);
              }}
              options={eligibleWards.map((w) => ({ value: w.id, label: w.name }))}
            />
          </Form.Item>
        )}
        <Form.Item label="源周周期（需与目标周期天数相同）">
          <Select
            aria-label="源周周期"
            data-testid="copy-source-period"
            loading={loadingPeriods}
            value={sourcePeriodId ?? undefined}
            onChange={setSourcePeriodId}
            placeholder={candidatePeriods.length ? "选择源周周期" : "暂无可复制的同长度已有班表周期"}
            options={candidatePeriods.map((p) => ({
              value: p.id,
              label: `${p.start_date} 至 ${p.end_date}${p.published_version ? "（已发布）" : `（草案 v${p.roster_version}）`}`,
            }))}
          />
        </Form.Item>
        <Form.Item label="冲突策略">
          <Select
            aria-label="跨周复制冲突策略"
            data-testid="copy-strategy"
            value={strategy}
            onChange={setStrategy}
            options={CONFLICT_STRATEGY_OPTIONS}
          />
        </Form.Item>
        <Form.Item>
          <Checkbox
            checked={includeOncall}
            onChange={(e) => setIncludeOncall(e.target.checked)}
            data-testid="copy-include-oncall"
          >
            同时复制听班/备班安排（自动重绑目标病区范围）
          </Checkbox>
        </Form.Item>
      </Form>

      {previewLoading && (
        <div className="mb">
          <Spin size="small" /> 正在计算复制预览…
        </div>
      )}
      {previewError && <Alert type="error" showIcon className="mb" title={previewError} />}
      {submitError && <Alert type="error" showIcon className="mb" title={submitError} />}

      {preview && !previewLoading && (
        <div data-testid="copy-preview-panel">
          <Descriptions bordered size="small" column={2} className="mb">
            <Descriptions.Item label="预计写入格数">
              <Typography.Text strong data-testid="copy-preview-affected">
                {preview.affected_count}
              </Typography.Text>
            </Descriptions.Item>
            <Descriptions.Item label="受保护锁定格">
              <Tag color={preview.skipped_locked_count > 0 ? "gold" : "default"} data-testid="copy-preview-locked">
                {preview.skipped_locked_count} 格
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="按策略跳过">
              <span data-testid="copy-preview-skipped-filled">{preview.skipped_filled_count} 格</span>
            </Descriptions.Item>
            <Descriptions.Item label="无变化格数">{preview.unchanged_count} 格</Descriptions.Item>
            {(preview.skipped_unmatched_staff_count > 0 || preview.skipped_unknown_shift_count > 0) && (
              <Descriptions.Item label="未匹配跳过" span={2}>
                未匹配人员 {preview.skipped_unmatched_staff_count}，未知班种 {preview.skipped_unknown_shift_count}
              </Descriptions.Item>
            )}
          </Descriptions>

          {preview.cross_month && (
            <Alert
              type="warning"
              showIcon
              className="mb"
              data-testid="cross-month-warning"
              title="跨自然月复制需显式确认"
              description={
                <div>
                  <p style={{ marginBottom: 8 }}>
                    源周属于 {preview.source_months.join(" / ")}，目标周属于 {preview.target_months.join(" / ")}。
                    跨月复制后服务端将重跑完整月度夜班上限与跨周 48h 间隔校验。
                  </p>
                  <Checkbox
                    checked={allowCrossMonth}
                    onChange={(e) => setAllowCrossMonth(e.target.checked)}
                    data-testid="cross-month-confirm"
                  >
                    我已知晓跨自然月风险，确认执行跨月复制
                  </Checkbox>
                </div>
              }
            />
          )}
        </div>
      )}
    </Modal>
  );
}
