import { ToolOutlined } from "@ant-design/icons";
import { Alert, App, Button, Card, Drawer, Empty, Form, Input, List, Progress, Select, Space, Spin, Tag, Typography } from "antd";
import { useEffect, useMemo, useRef, useState } from "react";

import { api, ApiError } from "../api/client";
import type { CoverCandidatesResponse, Job, Period, RosterVersion, ShiftType, Staff } from "../api/types";
import { errorText } from "../useLoad";

interface AbsenceWorkbenchProps {
  period: Period;
  base: string;
  pbase: string;
  staff: Staff[];
  shifts: ShiftType[];
  onDirtyChange: (dirty: boolean) => void;
  onRepairFinished: () => Promise<void>;
  onPublished: (version: number) => Promise<void>;
}

interface CoverPreview {
  date: string;
  shift: ShiftType;
  response: CoverCandidatesResponse;
}

function inclusiveDays(start: string, end: string): number | null {
  if (!start || !end || end < start) return null;
  const first = Date.parse(`${start}T00:00:00Z`);
  const last = Date.parse(`${end}T00:00:00Z`);
  return Math.round((last - first) / 86_400_000) + 1;
}

export function AbsenceWorkbench({
  period,
  base,
  pbase,
  staff,
  shifts,
  onDirtyChange,
  onRepairFinished,
  onPublished,
}: AbsenceWorkbenchProps) {
  const { message, modal } = App.useApp();
  const [open, setOpen] = useState(false);
  const [staffId, setStaffId] = useState<string>();
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [publishedRoster, setPublishedRoster] = useState<RosterVersion | null>(null);
  const [loadingRoster, setLoadingRoster] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [previews, setPreviews] = useState<CoverPreview[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [publishProblems, setPublishProblems] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const reportedJobs = useRef(new Set<string>());
  const dismissedJobs = useRef(new Set<string>());
  const previewGeneration = useRef(0);
  const dirty = !submitted && (!!staffId || !!startDate || !!endDate);
  const days = inclusiveDays(startDate, endDate);
  const outOfPeriod =
    (!!startDate && (startDate < period.start_date || startDate > period.end_date)) ||
    (!!endDate && (endDate < period.start_date || endDate > period.end_date));
  const rangeValid = days !== null && !outOfPeriod;

  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange]);
  useEffect(
    () => () => {
      onDirtyChange(false);
    },
    [onDirtyChange],
  );

  useEffect(() => {
    if (!open || period.published_version === null) return;
    let cancelled = false;
    previewGeneration.current += 1;
    setPreviewing(false);
    setLoadingRoster(true);
    setPublishedRoster(null);
    setPreviews(null);
    setError(null);
    api
      .get<RosterVersion>(`${pbase}/rosters/${period.published_version}`)
      .then((roster) => !cancelled && setPublishedRoster(roster))
      .catch((reason: unknown) => !cancelled && setError(errorText(reason)))
      .finally(() => !cancelled && setLoadingRoster(false));
    return () => {
      cancelled = true;
      previewGeneration.current += 1;
    };
  }, [open, pbase, period.published_version]);

  useEffect(() => {
    if (!open || job) return;
    let cancelled = false;
    api
      .get<Job[]>(`${pbase}/solve-jobs`)
      .then(async (jobs) => {
        const latest = jobs.find(
          (item) =>
            item.kind === "repair" &&
            !dismissedJobs.current.has(item.id) &&
            (item.status === "queued" ||
              item.status === "running" ||
              (!!item.result?.roster_version &&
                item.result.roster_version !== period.published_version &&
                item.repair?.base_version === period.published_version)),
        );
        if (!latest) return null;
        return api.get<Job>(`${base}/solve-jobs/${latest.id}`);
      })
      .then((fresh) => {
        if (cancelled || !fresh) return;
        setJob(fresh);
        setSubmitted(true);
        const member = staff.find((item) => item.code === fresh.repair?.staff);
        setStaffId(member?.id);
        setStartDate(fresh.repair?.start_date ?? "");
        setEndDate(fresh.repair?.end_date ?? "");
      })
      .catch((reason: unknown) => !cancelled && setError(errorText(reason)));
    return () => {
      cancelled = true;
    };
  }, [open, job, pbase, base, period.published_version, staff]);

  const activeJob = job && (job.status === "queued" || job.status === "running");
  const terminalWithoutCandidate =
    !!job &&
    (job.status === "failed" ||
      job.status === "cancelled" ||
      (job.status === "succeeded" && !job.result?.roster_version));
  const baselineStale =
    stale || (!!job?.repair && job.repair.base_version !== period.published_version);
  useEffect(() => {
    if (!activeJob || !job) return;
    const timer = setInterval(() => {
      api
        .get<Job>(`${base}/solve-jobs/${job.id}`)
        .then((fresh) => {
          setJob(fresh);
          if (fresh.status !== "queued" && fresh.status !== "running" && !reportedJobs.current.has(fresh.id)) {
            reportedJobs.current.add(fresh.id);
            void onRepairFinished();
          }
        })
        .catch((reason: unknown) => setError(errorText(reason)));
    }, 1000);
    return () => clearInterval(timer);
  }, [activeJob, job, base, onRepairFinished]);

  const options = useMemo(
    () =>
      staff
        .filter((member) => !member.archived)
        .map((member) => ({ value: member.id, label: `${member.name}（${member.code}）` })),
    [staff],
  );
  const names = useMemo(() => new Map(staff.map((member) => [member.code, member.name])), [staff]);
  const shiftMap = useMemo(() => new Map(shifts.map((shift) => [shift.code, shift])), [shifts]);
  const selectedStaff = staff.find((member) => member.id === staffId);
  const assignments = useMemo(() => {
    if (!publishedRoster || !selectedStaff || !rangeValid) return [];
    const row = publishedRoster.cells[selectedStaff.code] ?? [];
    return publishedRoster.dates.flatMap((date, index) => {
      const shift = shiftMap.get(row[index] ?? "");
      return date >= startDate && date <= endDate && shift?.state === "work" ? [{ date, shift }] : [];
    });
  }, [publishedRoster, selectedStaff, startDate, endDate, rangeValid, shiftMap]);

  const resetPreview = () => {
    previewGeneration.current += 1;
    setPreviewing(false);
    setPreviews(null);
  };
  const changeStaff = (value: string) => {
    setSubmitted(false);
    setJob(null);
    setStaffId(value);
    resetPreview();
    setError(null);
  };
  const changeStart = (value: string) => {
    setSubmitted(false);
    setJob(null);
    setStartDate(value);
    resetPreview();
    setError(null);
  };
  const changeEnd = (value: string) => {
    setSubmitted(false);
    setJob(null);
    setEndDate(value);
    resetPreview();
    setError(null);
  };
  const preview = async () => {
    if (!selectedStaff || period.published_version === null || !rangeValid) return;
    const generation = ++previewGeneration.current;
    setPreviewing(true);
    setPreviews(null);
    setError(null);
    try {
      const responses = await Promise.all(
        assignments.map(async ({ date, shift }) => {
          const query = new URLSearchParams({ date, shift_code: shift.code, absent: selectedStaff.code });
          const response = await api.get<CoverCandidatesResponse>(`${pbase}/cover-candidates?${query}`);
          return { date, shift, response };
        }),
      );
      if (generation !== previewGeneration.current) return;
      if (responses.some(({ response }) => response.version !== period.published_version)) {
        setStale(true);
        message.warning("当前预览已过期，请从最新已发布版本重新发起");
        await onRepairFinished();
        throw new Error("当前预览已过期，请关闭后从最新已发布版本重新发起");
      }
      setPreviews(responses);
    } catch (reason) {
      if (generation !== previewGeneration.current) return;
      setPreviews(null);
      setError(errorText(reason));
    } finally {
      if (generation === previewGeneration.current) setPreviewing(false);
    }
  };
  const startRepair = () => {
    if (!selectedStaff || !startDate || !endDate || period.published_version === null || baselineStale) return;
    modal.confirm({
      title: "发起缺岗修复？",
      content: (
        <Space direction="vertical">
          <span>{selectedStaff.name}（{selectedStaff.code}）</span>
          <span>{startDate} 至 {endDate}</span>
          <Typography.Text type="secondary">
            确认后会登记请假并启动真实修复作业；候选不会自动修改或发布第 {period.published_version} 版班表。
          </Typography.Text>
        </Space>
      ),
      okText: "发起修复",
      cancelText: "取消",
      onOk: async () => {
        setSubmitting(true);
        setError(null);
        try {
          const created = await api.post<Job>(`${pbase}/repairs`, {
            staff_id: selectedStaff.id,
            start_date: startDate,
            end_date: endDate,
            expected_version: period.published_version,
          });
          setJob(created);
          setSubmitted(true);
        } catch (reason) {
          if (reason instanceof ApiError && reason.code === "VERSION_CONFLICT") {
            setStale(true);
            setError(null);
            message.warning("当前预览已过期，请从最新已发布版本重新发起");
            await onRepairFinished();
          } else {
            setError(errorText(reason));
          }
        } finally {
          setSubmitting(false);
        }
      },
    });
  };

  const clear = () => {
    if (job) dismissedJobs.current.add(job.id);
    setStaffId(undefined);
    setStartDate("");
    setEndDate("");
    resetPreview();
    setError(null);
    setStale(false);
    setPublishProblems([]);
    setSubmitted(false);
    setJob(null);
  };
  const publishCandidate = () => {
    const candidate = job?.result?.roster_version;
    const baseVersion = job?.repair?.base_version;
    if (!candidate || !baseVersion || !job?.diff) return;
    modal.confirm({
      title: "发布修复候选？",
      content: (
        <Space direction="vertical">
          <span>候选第 {candidate} 版将替代已发布第 {baseVersion} 版。</span>
          <span>共改动 {job.diff.changed_people} 人、{job.diff.changed_cells} 格。</span>
          <Typography.Text type="secondary">
            服务端会按当前规则重新校验并检查版本冲突；未通过时不会发布。
          </Typography.Text>
        </Space>
      ),
      okText: "重新校验并发布",
      cancelText: "取消",
      onOk: async () => {
        setPublishing(true);
        setError(null);
        try {
          const done = await api.post<{ published_version: number }>(`${pbase}/publish`, {
            expected_version: period.roster_version,
            version: candidate,
          });
          await onPublished(done.published_version);
          message.success(`已发布候选第 ${done.published_version} 版`);
          clear();
          setOpen(false);
        } catch (reason) {
          if (reason instanceof ApiError && reason.code === "VERSION_CONFLICT") {
            setStale(true);
            setError(null);
            message.warning("当前候选已过期，请从最新已发布版本重新发起");
            await onRepairFinished();
          } else if (reason instanceof ApiError && reason.code === "PUBLISH_BLOCKED") {
            setPublishProblems(reason.errors.map((item) => item.message).filter(Boolean));
            setError(null);
          } else {
            setError(errorText(reason));
          }
        } finally {
          setPublishing(false);
        }
      },
    });
  };
  const cancelRepair = () => {
    if (!job) return;
    modal.confirm({
      title: "取消这次修复？",
      content: "排队中的作业会直接取消；正在运行的作业会请求取消并丢弃结果。已发布班表不会改变。",
      okText: "确认取消",
      cancelText: "继续等待",
      onOk: async () => {
        setCancelling(true);
        setError(null);
        try {
          setJob(await api.post<Job>(`${base}/solve-jobs/${job.id}/cancel`, {}));
        } catch (reason) {
          setError(errorText(reason));
        } finally {
          setCancelling(false);
        }
      },
    });
  };
  const close = () => {
    if (!dirty) {
      setOpen(false);
      return;
    }
    modal.confirm({
      title: "放弃未提交的缺岗信息？",
      content: "人员和日期尚未提交，关闭后需要重新填写。",
      okText: "放弃并关闭",
      cancelText: "继续填写",
      onOk: () => {
        clear();
        setOpen(false);
      },
    });
  };

  return (
    <>
      <Button icon={<ToolOutlined />} onClick={() => setOpen(true)}>
        缺岗修复
      </Button>
      <Drawer
        title="缺岗修复"
        open={open}
        onClose={close}
        destroyOnHidden
        width="min(520px, 100vw)"
        aria-label="缺岗修复"
      >
        <Space direction="vertical" size="large" className="full-width">
          <div>
            <Typography.Title level={5} style={{ margin: 0 }}>
              标记缺岗
            </Typography.Title>
            <Typography.Text type="secondary">基线：已发布第 {period.published_version} 版</Typography.Text>
          </div>
          <Form layout="vertical" requiredMark>
            <Form.Item label="缺岗人员" required>
              <Select
                showSearch
                aria-label="缺岗人员"
                placeholder="选择一名人员"
                value={staffId}
                optionFilterProp="label"
                options={options}
                onChange={changeStaff}
                disabled={!!job}
              />
            </Form.Item>
            <Form.Item label="缺岗开始日期" required>
              <Input
                type="date"
                aria-label="缺岗开始日期"
                min={period.start_date}
                max={period.end_date}
                value={startDate}
                onChange={(event) => changeStart(event.target.value)}
                disabled={!!job}
              />
            </Form.Item>
            <Form.Item
              label="缺岗结束日期"
              required
              validateStatus={startDate && endDate && endDate < startDate ? "error" : undefined}
              help={startDate && endDate && endDate < startDate ? "结束日期不能早于开始日期" : undefined}
            >
              <Input
                type="date"
                aria-label="缺岗结束日期"
                min={startDate || period.start_date}
                max={period.end_date}
                value={endDate}
                onChange={(event) => changeEnd(event.target.value)}
                disabled={!!job}
              />
            </Form.Item>
          </Form>
          {outOfPeriod && <Typography.Text type="danger">日期必须在当前排班周期内</Typography.Text>}
          {rangeValid && <Typography.Text>已选择 {days} 天缺岗区间</Typography.Text>}
          {loadingRoster && <Spin size="small" tip="正在读取已发布班表" />}
          {error && <Alert type="error" showIcon title={error} />}
          {baselineStale && (
            <Alert
              type="warning"
              showIcon
              title="当前预览已过期，请关闭后从最新已发布版本重新发起"
              description="不会自动改用新的发布版本，也不会重复提交。"
            />
          )}
          {publishProblems.length > 0 && (
            <Alert
              type="error"
              showIcon
              title="当前规则重新校验未通过，候选没有发布"
              description={
                <List
                  size="small"
                  dataSource={publishProblems}
                  renderItem={(problem) => <List.Item>{problem}</List.Item>}
                />
              }
            />
          )}
          <Button
            type="primary"
            loading={previewing}
            disabled={!staffId || !rangeValid || loadingRoster || !publishedRoster}
            onClick={() => void preview()}
          >
            查看合规顶班人选
          </Button>
          {previews?.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="所选区间没有原已排工作班，无需安排顶班" />}
          {previews?.map(({ date, shift, response }) => (
            <Card key={`${date}|${shift.code}`} size="small" title={`${date} · ${shift.code} ${shift.display_name}`}>
              <Space direction="vertical" className="full-width">
                <Typography.Text>
                  不新增硬违规的顶班人选 {response.candidates.length} 人；另有 {response.unsuitable} 人不合适
                </Typography.Text>
                {response.candidates.length === 0 ? (
                  <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有不新增硬违规的单人顶班人选，可继续尝试最小改动修复" />
                ) : (
                  <List
                    size="small"
                    dataSource={response.candidates}
                    renderItem={(candidate) => (
                      <List.Item>
                        <List.Item.Meta
                          title={`${names.get(candidate.staff) ?? candidate.staff}（${candidate.staff}）`}
                          description={
                            <Space wrap>
                              <Tag>当前 {candidate.current ?? "未排班"}</Tag>
                              <span>
                                剩余工时 {candidate.remaining_minutes === null ? "未设置" : `${(candidate.remaining_minutes / 60).toFixed(1)} 小时`}
                              </span>
                              <span>夜班 {candidate.nights} 次</span>
                            </Space>
                          }
                        />
                      </List.Item>
                    )}
                  />
                )}
                {response.unsuitable_examples.length > 0 && (
                  <Typography.Text type="secondary">
                    不合适示例：{response.unsuitable_examples.map((item) => `${names.get(item.staff) ?? item.staff}：${item.reasons.join("、")}`).join("；")}
                  </Typography.Text>
                )}
              </Space>
            </Card>
          ))}
          {previews && previews.length > 0 && !job && (
            <Button type="primary" loading={submitting} disabled={submitting || baselineStale} onClick={startRepair}>
              发起最小改动修复
            </Button>
          )}
          {activeJob && job && (
            <Alert
              type="info"
              showIcon
              title={job.status === "queued" ? "修复作业排队中" : "正在计算最小改动修复"}
              description={
                <Space direction="vertical" className="full-width">
                  <Progress
                    percent={job.status === "queued" ? 0 : Math.min(99, Math.round(((job.elapsed_s ?? 0) / Math.max(1, job.time_limit_s)) * 100))}
                    status="active"
                    size="small"
                  />
                  <Typography.Text type="secondary">
                    已用 {Math.round(job.elapsed_s ?? 0)} 秒 / 预算 {job.time_limit_s} 秒
                  </Typography.Text>
                  <Typography.Text type="secondary">
                    已发布第 {job.repair?.base_version ?? period.published_version} 版保持不变，作业完成后先展示候选差异。
                  </Typography.Text>
                  {!job.cancel_requested ? (
                    <Button size="small" danger loading={cancelling} disabled={cancelling} onClick={cancelRepair}>
                      取消修复作业
                    </Button>
                  ) : (
                    <Typography.Text type="warning">已请求取消，结果不会采用或发布</Typography.Text>
                  )}
                </Space>
              }
            />
          )}
          {job?.status === "cancelled" && (
            <Alert type="info" showIcon title="修复已取消，没有产生候选班表" description="已发布班表保持不变。" />
          )}
          {job?.status === "failed" && (
            <Alert type="error" showIcon title="修复作业失败" description={job.error ?? "没有产生候选班表"} />
          )}
          {job?.status === "succeeded" && job.result?.status === "infeasible" && (
            <Card size="small" title="没有可行修复方案">
              <Space direction="vertical" className="full-width">
                <Alert
                  type="error"
                  showIcon
                  title="没有产生候选班表"
                  description={job.result.message || "当前人员、班次和规则无法同时满足。"}
                />
                <Typography.Text type="secondary">以下建议不会自动应用</Typography.Text>
                <List
                  size="small"
                  dataSource={job.result.diagnosis?.suggestions ?? []}
                  locale={{ emptyText: "服务端没有给出可操作建议" }}
                  renderItem={(suggestion) => <List.Item>{suggestion.text}</List.Item>}
                />
                {(job.result.diagnosis?.gaps ?? []).map((gap) => (
                  <Alert
                    key={`${gap.rule_id}|${gap.date}`}
                    type="warning"
                    title={`${gap.date} ${gap.shift_names.join("、")}缺 ${gap.shortfall} 人`}
                    description={gap.label}
                  />
                ))}
              </Space>
            </Card>
          )}
          {job?.status === "succeeded" && job.result && job.result.status !== "infeasible" && !job.result.roster_version && (
            <Alert type="error" showIcon title="修复没有产生候选班表" description={job.result.message} />
          )}
          {!activeJob && (terminalWithoutCandidate || baselineStale || publishProblems.length > 0) && (
            <Button onClick={clear}>开始新的缺岗修复</Button>
          )}
          {job?.status === "succeeded" && job.result?.roster_version && job.diff && (
            <Card
              size="small"
              title={`候选第 ${job.result.roster_version} 版，尚未生效`}
              extra={<Tag color="gold">待确认</Tag>}
            >
              <Space direction="vertical" className="full-width">
                <Alert
                  type="warning"
                  showIcon
                  title={`改动 ${job.diff.changed_people} 人 · ${job.diff.changed_cells} 格`}
                  description={`已发布第 ${job.diff.from} 版没有改变；只有明确确认并通过服务端重新校验后才会发布候选。`}
                />
                <List
                  size="small"
                  dataSource={job.diff.changes}
                  renderItem={(change) => (
                    <List.Item data-repair-change>
                      <List.Item.Meta
                        title={`${names.get(change.staff) ?? change.staff}（${change.staff}） · ${change.date}`}
                        description={`${shiftMap.get(change.before ?? "")?.display_name ?? change.before ?? "未排班"} → ${shiftMap.get(change.after ?? "")?.display_name ?? change.after ?? "未排班"}`}
                      />
                    </List.Item>
                  )}
                />
                <Button
                  type="primary"
                  loading={publishing}
                  disabled={publishing || baselineStale || publishProblems.length > 0}
                  onClick={publishCandidate}
                >
                  确认并发布候选
                </Button>
              </Space>
            </Card>
          )}
          <Typography.Text type="secondary">顶班人选和排序来自服务端；“不新增”不等于已消除原有缺口，完整可行性以修复作业为准。</Typography.Text>
        </Space>
      </Drawer>
    </>
  );
}
