# S33（3B）14 天联合求解、拆两周独立审批发布与 52 人 × 14 天端到端验收 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已修订（待 `s33-auditor` 复审）**：基于分支 `codex/s25-aurora-workbench`、采购开发计划 3B、开工前技术评审决定 #2/#4/#5 及 S26–S32 既有契约编写，已逐项吸收第 1 轮只读审计（#109）全部 2 P1 / 2 P2 / 2 P3 |
| PRD 覆盖 | [PRD V1.3 §17.4、§17.5、§17.8、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.1–2.8、3.1–3.6、4.2、5；[采购开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 决定 #2/#4/#5 与 3B；[S31](../S31-weekly-approval-publish-workbench/spec.md)、[S32](../S32-dept-joint-solve-smart-drawer/spec.md) |
| 前置 | S26（1B 同日多班）、S27（1A 三层组织与双层 RLS）、S28（1C 合成基准与 ICU52 来源契约）、S29（2A 模板与规则治理）、S30（2B 完整日期约束与跨月外部夜班）、S31（2C 周审批发布与工作台双胶囊）、S32（3A 大科跨病区联合求解与三段式智能排班抽屉）已完成 |

## 1. 目标与范围边界

在**不破坏既有单周期单病区与大科联合求解契约、不破坏既有 575 项真实浏览器 E2E 与 200 人网格虚拟滚动性能（`p95 <= 33ms`）、严守多租户双层 fail-closed RLS 与服务端为准原则**的前提下，交付采购阶段三收口切片 `3B 14 天联合求解、拆两周独立审批发布与 52 人 × 14 天端到端验收`：

1. **14 天联合求解关联连续两周独立周周期**：
   - 扩展大科联合求解接口与快检接口，在保留 `single_period` 默认模式 100% 兼容的同时新增 `fortnight_split` 模式；
   - 每个参与病区显式绑定 `week1_period_id` 与 `week2_period_id` 两个连续 7 天 `schedule_period`，服务端强制校验严格 7+7=14 天、无缝连续、无重叠、同大科跨病区两周日期完全对齐且均未发布；
   - 事务性互斥锁 `solve_period_lock` 同时占用两周全部 `2 × N` 个 `(ward_id, period_id)`，严格遵循全局升序锁序零死锁，全部 5 条终态路径同事务释放全部占用。
2. **14 天求解结果按周拆分为独立候选版本**：
   - Worker 求解 14 天合并快照后，在单事务内按病区、按周（第 1–7 天 / 第 8–14 天）拆分为独立 `roster_version`（每病区产出 `week1` 与 `week2` 两张版本），均携带 `source='joint_solve'` 与 `joint_job_id`；
   - 跨区支援记录（本区 `cell_sources[staff][d]='joint_float_out'` 与受援区 `is_external_support=true, home_ward_id=...`）按实际日期精准切分至对应周，绝不跨周错位或双边重复计覆盖；
   - `week2` 候选版本显式持久化对 `week1` 的依赖追踪元数据（`depends_on_period_id`、`depends_on_version`、`depends_on_published_version`、`depends_on_fingerprint`），逐周独立完成 5 项原子漂移核验与采纳（不覆盖已漂移周的现行 head）。
3. **第 1 周生效后，第 2 周全链路引用第 1 周权威发布版本与自然月有效夜班**：
   - 第 1 周发布后，第 2 周的即时校验、手工编辑、单周重算、送审、审批、发布与发布后换班均引用第 1 周最新有效发布版本（`week1.published_version`）作为近端尾部（`history.tail`）与外部已发布夜班明细来源；
   - 跨周连续上班/连续休息、跨周 48 小时夜班起止时刻间隔（`T05 min_shift_interval`）与同自然月跨病区有效夜班上限（`T06 window=month`）严格生效，且对本周期旧发布草稿替换通过 `replaced_assignment_ids` 精确去重、对跨区支援外部记录过滤 `is_external_support=false`，绝不重复计数。
4. **第 1 周版本变化导致第 2 周依赖过期守卫**：
   - 当第 1 周发布与 `week2` 依赖不一致的新版本，或第 1 周发布后再通过解锁改稿/换班/缺岗修复重新发布新版本时：
     - 同事务自动置废同病区依赖旧 `week1` 版本的 `week2` 活跃审批（`status='invalidated', invalidated_reason='week1_dependency_changed'`）并写审计；
     - 随后针对过期 `week2` 版本发起送审、审批或发布时，服务端明确返回 `409 WEEK1_DEPENDENCY_STALE`（附第 1 周当前权威版本号与原依赖版本号），绝不静默沿用过期第 1 周上下文；
   - 提供服务端重验路径（重校验生成/刷新依赖锚点版本、手工保存或重算），完成重校验并重新送审后方可发布。
5. **两周并发发布严格隔离与护士端按周脱敏可见**：
   - 并发同时发布第 1 周与第 2 周时，每周持有独立 `Idempotency-Key`、独立 `roster_approval` 与独立 `roster_publication`，在病区锁序下零死锁、绝不互相覆盖或误发另一周；
   - 第 1 周发布而第 2 周未发布时，护士端仅可见第 1 周已发布脱敏班表（无 `paid_minutes`、`note`、他人敏感信息），访问未发布第 2 周返回 `403 ROSTER_NOT_PUBLISHED`，周期列表绝不泄露第 2 周审批/过期管理态。
6. **迁移 `0018`、双层 fail-closed RLS 与 S23 预检/演练同步**：
   - 新增迁移 `0018_s33_fortnight_split_weekly_publish.py`，配备同租户/同病区复合 FK、维护 `app_write_department_ids()` 双层 fail-closed RLS、更新 `claim_joint_solve_job`（`DISTINCT ward_id`）与 `published_external_night_assignments`（过滤 `is_external_support`）、实现 `0018 -> 0017` 有状态降级守卫；
   - 同步 S23 `upgrade_preflight.py`（`HEAD_REVISION = "0018"`，保留 `to_regclass` 旧库兼容守卫）与 `tools/dev/upgrade_rehearsal.py`（含 `0018 -> 0017` 有状态降级拒绝检查）。
7. **前端 `SmartSolveDrawer` 与 `Workbench` 双周拆表与过期提示增量**：
   - `SmartSolveDrawer` 支持选择 14 天拆两周联合求解、展示 14 天两周快检与逐病区双周产物卡片（每病区独立呈现第 1 周 / 第 2 周版本号与快捷跳转）；
   - `Workbench` 对依赖过期的第 2 周渲染清晰中文横幅“第 1 周依赖已变更，请重验”及一键重验动作，零破坏既有 `生成班表` 入口、575 项 E2E 与 200 人滚动性能。
8. **52 人（26+26 两病区）× 14 天全链端到端验收与独立产物/截图**：
   - 基于 ICU 52 人（ICU-A 26 人 + ICU-B 26 人 × 14 天，显式标注合成开发夹具）跑通“联合求解 API → 拆两周独立版本 → 第 1 周审批发布 → 护士端脱敏验证 → 第 2 周引用第 1 周有效版本与自然月夜班审批发布 → 第 1 周变更触发第 2 周过期重验”全链路，落盘独立校验产物 `docs/results/s33-icu52-fortnight-e2e.json` 与真实 Chrome 桌面 `1440×900` / 移动 `390×844` 验收截图。

### 明确非目标（Out of Scope）

- **不做 4A 批量框选、按岗位泳道双视图、修饰键拖拽与护理部大科三态总看板**；
- **不做 4B 移动端微信小程序/门户 H5、护士意愿周四截止锁与换班/加减班申请审批流**；
- **不做 4C 分级听班事件台账、4D 工时调休/夜班费核算与 4E HR/门禁/绩效外部接口联调**；
- **不做 80 人四病区 `<= 120s` 采购合同判定**（PRD §17.8/§17.9 仅在院方追加并确认计时边界后判定）。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S33-Q1 | **14 天联合求解采用 `split_mode = 'fortnight_split'` 扩展既有联合任务表与 API，零破坏 S32 `single_period` 契约**。`joint_solve_job` 增加 `split_mode`（默认 `'single_period'`），`joint_solve_job_ward` 增加 `week_index IN (1, 2)` 并以 `UNIQUE (joint_job_id, ward_id, week_index)` 替代旧 `UNIQUE (joint_job_id, ward_id)`，保留 `UNIQUE (joint_job_id, period_id)`。`claim_joint_solve_job` 使用 `array_agg(DISTINCT w.ward_id ORDER BY w.ward_id)` 防重复病区 ID。 | 复用经 S32 验证的锁表、RLS、worker 租约与审计体系，不另起平行任务系统，确保 S32 全部单周期联合求解测试零改动通过。 |
| S33-Q2 | **第 2 周对第 1 周的依赖以四元组显式落库（`depends_on_period_id`、`depends_on_version`、`depends_on_published_version`、`depends_on_fingerprint`），明确平滑发布边界与「先硬校验、再依赖过期、后其余审批/漂移」统一检查顺序**。① 若 `week1` 发布的正是联合求解生成的同一版本（`w1.published_version == w2.depends_on_version` 且指纹一致），视为 `week1` 按既定方案平滑生效，`week2` **不触发**误报过期；② 若 `week1` 在发布前被修改并发布了新版本，或 `week1` 发布后再通过解锁/换班/修复重新发布了新版本，导致 `w1.published_version != coalesce(w2.depends_on_published_version, w2.depends_on_version)`（或 `w1` 未发布但 `w1.roster_version != w2.depends_on_version` 且内容指纹已变），则精确判定为 `week1_dependency_stale`；③ 首次发布或重发布 `week1` 时，同事务置废依赖旧版本的 `week2` 活跃审批（`invalidated_reason='week1_dependency_changed'`）；④ `submit_approval`、`decide_approval(approve)`、`publish` 统一严格执行：① 权限/通道/乐观并发检查 → ② **全量硬规则校验 `check_publishable`（`422 PUBLISH_BLOCKED`）** → ③ **第 1 周依赖过期检查（`409 WEEK1_DEPENDENCY_STALE`，优先级严格高于 `APPROVAL_REQUIRED` / `APPROVAL_INVALIDATED` / `APPROVAL_STALE_REVALIDATE_REQUIRED`）** → ④ 其余审批门禁与输入漂移检查。 | 兼顾临床“第 1 周无改动直接发布后第 2 周顺畅续批”的真实体验，严格遵守 `constitution.md` 2.2 与 S31 先硬校验顺序，同时防止 `APPROVAL_REQUIRED` 遮蔽 `WEEK1_DEPENDENCY_STALE`。 |
| S33-Q3 | **第 2 周重校验、编辑、重算、审批与换班统一经 `snapshot.py::build` 引用第 1 周权威版本，并补齐无治理表行时的外部夜班加载与跨区支援去重**。`history_tail` 保持 `coalesce(published_version, roster_version)`（第 1 周一旦发布即严格锁定读 `published_version`，忽略第 1 周未发布新草稿）；`snapshot.py::build` 除 `has_gov_config` 外，凡规则集显式含 `T06(include_external_published_nights=True)` 或 `T05(kind="min_shift_interval")` 均加载 `published_external_night_assignments` 并通过 `replaced_assignment_ids` 剔除本周期旧发布贡献；`0018` 升级 `published_external_night_assignments` 显式过滤 `coalesce((a->>'is_external_support')::boolean, false) = false`，杜绝跨区支援护士在主/受援两区被重复计数。 | 严格落实技术评审决定 #2 与 #3，保证跨周连续上班/休息、跨周 48h 夜班间隔与自然月有效夜班在所有入口口径 100% 一致。 |
| S33-Q4 | **并发发布隔离复用 `lock_config(ward_id)` + `schedule_period FOR UPDATE` + `run_write` 幂等框架，同病区零死锁、跨病区真并行**。同病区并发发布 `week1` 与 `week2` 均先锁 `ward` 行，故 `publish(week1)` 同事务置废 `week2` 过期审批与 `publish(week2)` 之间严格串行、零 PG `40P01` 死锁；每个周期持有独立 `Idempotency-Key`、`roster_approval` 与 `roster_publication`，绝不互相覆盖或误发另一周。 | 无需新增跨周全局锁即可在数据库层证明零死锁与严格隔离。 |
| S33-Q5 | **新增轻量重验端点 `POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/revalidate-dependency` 形成过期恢复闭环**。当 `week2` 因第 1 周变更触发 `409 WEEK1_DEPENDENCY_STALE` 时，护士长/科护士长既可手工编辑保存或重算 `week2`，也可一键触发服务端重验：基于最新 `week1.published_version` 与自然月有效夜班重跑完整硬约束校验，若 0 硬违规（或记录实际违规数）则生成不可变新版本（继承当前 `cells`/`assignments`/`locks`，刷新 `depends_on_*` 指向最新 `week1` 权威版本并推进 head），满足宪法 3.3 历史不可变原则。 | 不篡改旧版本行，同时为前端“第 1 周依赖已变更，请重验”横幅提供一键无损重验体验。 |
| S33-Q6 | **严守护士侧信道封堵与 S23 旧库兼容**。`Period` 响应新增的 `week1_dependency_stale`、`depends_on_*` 仅对管理角色返回，`is_nurse=True` 时恒返回 `false`/`null` 且不查询下游/上游草稿依赖；`upgrade_preflight.py` 升级至 `0018` 继续保留 `to_regclass('public.joint_solve_job') IS NOT NULL` 守卫，确保 `0007..0017` 旧库预检零异常。 | 延续 S27/S31 零侧信道基线与 S23 全历史版本升级兼容性。 |

---

## 3. 可测试验收标准（AC-01 ~ AC-08）

### AC-01：14 天联合求解关联连续两周独立周周期与事务性互斥锁
- **连续两周输入契约与严格校验**：
  - `POST /api/v1/departments/{department_id}/joint-solve-jobs` 与 `POST /api/v1/departments/{department_id}/joint-solve-preflight` 支持 `split_mode = "fortnight_split"` + `fortnight_wards: [{ward_id, week1_period_id, week2_period_id}]`（至少 2 个病区）；默认 `split_mode = "single_period"` 保持与 S32 100% 兼容；
  - 严格校验并拒绝以下全部反例：
    - 任一周长度不等于 7 天（如 6 天或 8 天）→ `422 FORTNIGHT_WEEK_LENGTH_INVALID`；
    - 两周不连续、存在间隔或重叠（`week2.start_date != week1.end_date + 1 day`）→ `422 FORTNIGHT_WEEKS_NOT_CONTIGUOUS`；
    - 不同参与病区的第 1 周或第 2 周起止日期未对齐 → `422 JOINT_PERIOD_MISMATCH`；
    - 存在重复病区或重复周期 ID → `422 JOINT_DUPLICATE_WARD`；
    - 任一周周期非 `planned` 或已发布（`published_version IS NOT NULL`）→ `409 PERIOD_NOT_PLANNED` / `409 PERIOD_PUBLISHED`；
    - 跨大科或跨租户病区 → `403 WARD_FORBIDDEN`。
- **事务性互斥锁 `solve_period_lock` 与五终态释锁**：
  - 成功创建 14 天联合任务后，`solve_period_lock` 同时持有全部 `2 × N` 个 `(ward_id, period_id)`（两周全覆盖），所有加锁严格按 `ward_id` 升序 → `period_id` 升序执行，并发冲突零 `40P01` 死锁；
  - 任务进行中，对其中任一病区的第 1 周或第 2 周发起单病区求解或另一部分重叠的联合求解均返回 `409 JOB_ALREADY_ACTIVE`；不相交病区/周期可并行；
  - 全部 5 条终态路径（排队取消、运行中 `cancel_requested` 终结、正常落结果、异常失败、租约超时回收）均在同事务释放全部 `2 × N` 条 `solve_period_lock` 记录。

### AC-02：14 天求解结果按周拆分为独立候选版本
- **逐病区双周独立落版本**：
  - Worker 完成 14 天联合求解后，在单事务内为每个参与病区分别写入 `week1`（第 1–7 天）与 `week2`（第 8–14 天）两张独立 `roster_version`，均携带 `source = 'joint_solve'`、`joint_job_id = job.id`，且各自通过单周独立校验 `hard_violations == 0`；
  - `joint_solve_job_ward` 按 `(ward_id, week_index)` 分别记录每张周版本的 `result_roster_version`、`adopted`、`stale_rejected`；
- **跨区支援精准按周拆分**：
  - 第 1 周发生的跨区支援仅写入第 1 周 `home_ward` 的 `cell_sources[staff][d] = "joint_float_out"` / `assignments.service_scope` 与第 1 周 `target_ward` 的 `assignments`（`is_external_support = true, home_ward_id = ...`，不写入 `target_ward.cells`）；第 2 周发生的跨区支援仅写入第 2 周，绝不跨周串扰、漏拆或双边重复计覆盖；
- **第 2 周显式依赖追踪与独立漂移保护**：
  - 每张拆出的 `week2` 版本显式记录 `depends_on_period_id = week1_period_id`、`depends_on_version = week1_result_version`、`depends_on_published_version = NULL` 与 `depends_on_fingerprint = sha256(week1)`；
  - 两周各自执行 5 项原子漂移核验：若某病区第 2 周在求解在途被手工改稿或修改请假，仅该周置 `adopted=false, stale_rejected=true` 不覆盖现行 head，不影响第 1 周及其他病区正常采纳。

### AC-03：第 1 周生效后，第 2 周全链路引用第 1 周权威发布版本与自然月夜班去重
- **跨周连续上班/休息与 48h 夜班间隔**：
  - 第 1 周发布后，第 2 周的即时校验（`POST .../rosters/validate`）、候选绿点（`cell-candidates`）、手工保存（`POST .../rosters`）、单周重算（`POST .../solve-jobs`）、送审/审批/发布与发布后换班（`POST .../swaps`）均严格读取第 1 周 `published_version`（即使第 1 周后续存在未发布草稿，亦以 `published_version` 为准）；
  - 构造跨周固定验真例：
    1. 跨周连续上班/休息：第 1 周末尾连续上班 5 天后，第 2 周第 1 天继续排工作班触发连续上班上限硬违规（`hard_violations > 0`），改排休息后违规清零；
    2. 跨周 48h 夜班间隔：第 1 周周日 22:00 至第 2 周周一 08:00 结束的已发布夜班，第 2 周周三 07:59 开始的夜班被拦截（`hard_violations > 0`），周三 08:00 开始的夜班放行（`hard_violations == 0`）；
- **同自然月有效夜班归集与草稿替换不重复计数**：
  - 同自然月内（含跨月周，如 10 月 28 日–11 月 3 日衔接 11 月 4 日–11 月 10 日），第 1 周已发布夜班（含跨区支援夜班，仅计 1 次不双边叠加）自动归集至第 2 周月度夜班余额，超过 `monthly_night_max` 必拦截；
  - 第 2 周发布后对其草稿替换、单周重算或换班时，第 2 周旧发布夜班的 `assignment_id` 进入 `replaced_assignment_ids` 剔除旧贡献，确保本周期替换**绝不重复计数**。

### AC-04：第 1 周版本变化导致第 2 周依赖过期守卫
- **平滑生效不误报**：
  - 14 天联合求解拆出 `week1 v1` 与 `week2 v1` 后，若 `week1` 未改动直接审批发布 `v1`（`published_version = 1`），`week2 v1` 的依赖状态保持有效（`week1_dependency_stale = false`），可直接审批并发布；
- **第 1 周权威发布版本变更触发自动置废与 `409 WEEK1_DEPENDENCY_STALE`**：
  - 场景 A（发布前改稿）：`week1` 从 `v1` 编辑为 `v2` 并审批发布 `v2` → 原依赖 `week1 v1` 的 `week2` 活跃审批（若有）在 `week1` 发布事务内自动转为 `invalidated`（`invalidated_reason = 'week1_dependency_changed'`）并写审计；
  - 场景 B（发布后重发布/换班）：`week1` 已发布 `v1`、`week2` 已基于 `v1` 送审或获批后，`week1` 通过解锁改稿或换班重新发布 `v2` → `week2` 活跃审批同事务自动置废（`invalidated_reason = 'week1_dependency_changed'`）；
  - 处于过期状态的 `week2` 调用 `POST .../approvals/submit`、`POST .../approvals/{id}/approve` 或 `POST .../publish` 时，统一按「先权限/并发 → 全量硬规则校验 `check_publishable`（存在硬违规必先返 `422 PUBLISH_BLOCKED`）→ 第 1 周依赖过期检查（优先于 `APPROVAL_REQUIRED` / `APPROVAL_INVALIDATED` / `APPROVAL_STALE_REVALIDATE_REQUIRED`）→ 其余审批/输入漂移检查」执行，对 0 硬违规但依赖过期的 `week2` 明确返回 **`409 WEEK1_DEPENDENCY_STALE`**（绝不静默沿用过期第 1 周上下文发布）；
- **重校验恢复闭环**：
  - 调用 `POST .../rosters/revalidate-dependency`（或基于最新 `week1` 编辑保存/单周重算）生成新版本 `week2 v2`（携带最新 `depends_on_published_version = 2` 与最新指纹）：
    - 若新 `week1` 变更导致 `week2` 产生硬违规（如跨周 48h 冲突），新版本标记 `hard_violations > 0, publishable = false`，送审返回 `422 PUBLISH_BLOCKED`；
    - 若新 `week1` 变更下 `week2` 仍 0 硬违规，新版本 `week1_dependency_stale = false`，经重新送审 → 审批后成功发布（`200`）。

### AC-05：两周并发发布严格隔离与护士端按周脱敏可见
- **并发发布隔离**：
  - 两个并发 HTTP 请求携带各自独立 `Idempotency-Key` 同时调用 `POST .../periods/{week1_id}/publish` 与 `POST .../periods/{week2_id}/publish`（两周均已审批通过且依赖有效）：
    - 两个请求均返回 `200`，零死锁、零覆盖；
    - 数据库中 `week1` 与 `week2` 各自存在恰好 1 条独立 `roster_publication` 且指向各自独立的 `approval_id`，绝不误发另一周；
  - 若并发请求中 `week1` 发布的是新版本 `v2`（使 `week2` 依赖过期），则 `week1` 成功（`200`）而 `week2` 必返回 `409 WEEK1_DEPENDENCY_STALE` 且 `week2.published_version` 仍为 `NULL`；
- **护士端按周脱敏可见（绝不泄露未发布第 2 周）**：
  - 当 `week1` 已发布而 `week2` 仍为草稿/待审批/已审批时，以 `nurse` 身份请求：
    - `GET /wards/{ward_id}/periods`：`week1` 为 `published`，`week2` 为 `draft` 且 `active_approval = null`、`week1_dependency_stale = false`（零管理态侧信道）；
    - `GET /wards/{ward_id}/periods/{week1_id}/rosters/{v}`：返回 `200` 且脱敏（无 `paid_minutes`、`note`、`locks`）；
    - `GET /wards/{ward_id}/periods/{week2_id}/rosters`：返回 `[]`；
    - `GET /wards/{ward_id}/periods/{week2_id}/rosters/1` 与 `.../export.xlsx`：返回 `403 ROSTER_NOT_PUBLISHED`。

### AC-06：迁移 `0018`、双层 fail-closed RLS 与 S23 预检/演练同步
- **迁移 `0018_s33_fortnight_split_weekly_publish.py`**：
  - 完成 `joint_solve_job.split_mode`、`joint_solve_job_ward.week_index` + 新唯一约束、`roster_version` 与 `roster_approval` 的 `depends_on_*` 列与同租户/同病区复合 FK、索引、`claim_joint_solve_job`（`DISTINCT ward_id`）及 `published_external_night_assignments`（过滤 `is_external_support`）；
  - 双层 fail-closed RLS 验证（直连 `nsched_app`）：`joint_solve_job` 写操作严格校验 `app_write_department_ids()`，`roster_approval` 置废严格校验 `ward_id = ANY(app_write_ward_ids())`，`nurse`/空角色/跨租户零越权；
  - 有状态降级守卫（`0018 -> 0017`）：存在 `fortnight_split` 任务、`week_index = 2` 或非空 `depends_on_period_id` 时拒绝降级并保留数据；空数据时干净降级并完整还原 `0017` 约束与函数。
- **S23 预检与演练同步**：
  - `upgrade_preflight.py` 更新至 `HEAD_REVISION = "0018"`，保留 `to_regclass('public.joint_solve_job') IS NOT NULL` 旧库兼容守卫；
  - `tools/dev/upgrade_rehearsal.py` 演练全量通过，覆盖 `0007 -> 0018` 升级、恢复及 `0018 -> 0017` 有状态降级拒绝检查。

### AC-07：前端 `SmartSolveDrawer` 与 `Workbench` 双周拆表与过期提示
- **14 天拆两周智能排班抽屉**：
  - `SmartSolveDrawer` 在 `dept_joint` 模式下提供「单周期联合」与「14 天联合 · 拆两周独立发布」切换；
  - 选择 14 天拆两周模式时自动匹配各病区连续 7+7 未发布周期，Step 2 展示 14 天供需快检，Step 3 完成后渲染**逐病区双周产物卡片**（每病区分别展示第 1 周与第 2 周版本号、硬违规 `0`、采纳状态与独立「查看第 1 周 / 查看第 2 周」跳转按钮）；
- **第 1 周依赖变更中文提示与重验**：
  - `Workbench` 对 `week1_dependency_stale === true` 的周期渲染清晰中文提示横幅（包含“第 1 周依赖已变更，请重验”及一键重验按钮），全界面零英文错误码/枚举外露；
- **零回归保障**：
  - 既有 `生成班表`/`重新生成` 按钮与行为 100% 不变；
  - 既有 575 项浏览器 E2E（含 `s31-weekly-approval.mjs`、`s32-joint-solve-drawer.mjs`、`grid-200.mjs` 200 人桌面滚动 `p95 <= 33ms`）100% 零破坏通过。

### AC-08：52 人（26+26 两病区）× 14 天全链端到端验收与独立产物/截图
- **52 人 × 14 天全链端到端校验产物**：
  - 运行独立验收脚本生成 `docs/results/s33-icu52-fortnight-e2e.json`，明确标注 `source_kind = "dev_synthetic_assumption"`、`synthetic_dev_fixture = true`，包含：
    - 环境版本、14 天联合求解分段耗时与状态（`publishable = true`）；
    - `ICU-A`（26 人）与 `ICU-B`（26 人）各自拆出的 `week1` / `week2` 共 4 张周版本的独立校验结果（`hard_violations == 0`）、逐周跨区支援统计与不重复覆盖断言；
    - 第 1 周审批发布 → 护士端脱敏可见性（仅见第 1 周、拒访第 2 周）→ 第 2 周引用第 1 周有效版本与自然月夜班审批发布 → 第 1 周重发布触发第 2 周 `409 WEEK1_DEPENDENCY_STALE` 及重验恢复的全链断言结果；
- **真实 Chrome 桌面与 390px 截图验收**：
  - 新增 `web/e2e/s33-fortnight-split-publish.mjs` 接入 `web/e2e/run.mjs`，在真实无头 Chrome 中跑通双周联合求解、逐周审批发布、护士脱敏可见、第 1 周变更过期横幅与重验闭环；
  - 保存桌面 `1440×900` 与移动 `390×844` 验收截图至 `docs/specs/S33-fortnight-split-weekly-publish/screenshots/` 并在 JSON 产物中登记文件名，断言零水平溢出（`scrollWidth <= innerWidth`）、`0 console.error`、`0 pageerror`、`0 unexpected 4xx/5xx`。
