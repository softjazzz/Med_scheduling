# S39（采购阶段五）：集成验收与最终交付 — 总验收报告

- **日期**：2026-11-29
- **分支**：`codex/s25-aurora-workbench`
- **数据库迁移**：阶段五本体零迁移（`0022`）；后续 Codex 审计整改增量加固迁移至唯一 head `0032`（`0032_codex_audit_r8_final_closure`，第三轮 `0027`、第四轮 `0028`、第五轮 `0029`、第六轮 `0030`、第七轮 `0031`、第八轮改动全部落入前向迁移 `0032`，未原位修改 `0023`–`0031`）。升级前置说明：此前 `dadf1f3` 提交中的旧版 `0026` 仅在可重建的一次性合成测试库运行过，不存在需要保留的旧版 `0026` 持久库实例；存量升级路径支持 `0022 -> 0032`、`0026 (fede21b) -> 0032`、`0027 -> 0032`、`0030 -> 0032` 与 `0031 -> 0032`（存量多费率 `0027` 零金额差额、已结算 `0029` 无据差额（含冬夏/节假日实际系数单价唯一性校验）、以及无据 `granted_by IS NULL` 科护长本岗歧义行均已接入 `upgrade_preflight` 阻断门禁，任一项非零即显式写入 `blockers`、置 `status = "blocked"` / `can_upgrade = false` / `can_resume = false` 并返回退出码 `2`）。降级边界如实声明如下：
  - `0032 -> 0031` 在 `0032.downgrade()` 内置 SQL 有损降级守卫（同步接入 `upgrade_preflight --check-downgrade 0031`）：库中存在任意 `ext_plan_0032_adj:%` 纠偏行或 `external_support_billed_state` 同 6 元组存在跨多归属月（`original_month`）双分录记录时直接拒绝降级；干净状态下可无损回滚至 `0031` 并恢复 6 列主键与 `0031`/`0029` 函数定义。
  - `0031 -> 0030` 在 `0031.downgrade()` 内置 SQL 有损降级守卫：库中存在任意 `ext_plan_0031_adj:%` 纠偏行或 `external_support_billed_state.had_zero_delta_transition = true` 行时直接拒绝降级；干净状态下可无损回滚至 `0030` 并清理 `external_support_billed_state` / `staff_lineage_lock_key`、还原 `0030` 函数定义。
  - `0030 -> 0029` 因历史迁移 `0030` 遵循前向不可变原则未原位修改，直接执行原始 `alembic downgrade 0029` 不包含库内 SQL 守卫；运维人员在降级前**必须**执行受支持的降级预检门禁 `python -m nsched_api.upgrade_preflight --check-downgrade 0029_codex_audit_r5_final_closure`（若存在 `ext_plan_0030_adj:%` 行将明确阻断并返回退出码 2）。
  - `0023` 支持无损回滚至 `0022`；`0024`–`0029` 维持原有状态守卫与演练验证。
- **提交范围**：各轮本地门禁与远端 GitHub Actions CI 严格分别记录（例如第七轮收口提交本地执行 `Check-Scope: focused`，并由远端 GitHub Actions Run `#46608065465` 4/4 云端全量通过；第八轮收口后需同步补齐最新云端/本地门禁记录）。
- **独立审计结论**：针对 2026-11-27 第一轮至 2026-12-01 第八轮 Codex 独立审计发现的全部问题，已完成第八轮收口整改（前向迁移 `0032_codex_audit_r8_final_closure`）与内部对抗式复审，待复送 Codex 终审签收

## 1. 院方采购 14 切片全量交付总台账（14 / 14 = 100%）

| 阶段 | 采购条目 | 切片编号 | 核心交付与验证状态 |
|---|---|---|---|
| 阶段一 | 1A | S27 | 院区→大科→病区组织树、迁移 `0013`、五角色与专员授权、孕哺生命周期与脱敏侧信道封堵（已完成） |
| 阶段一 | 1B | S26 | 路线 A 同日多班兼容（主班 T01 + 独立听班）、迁移 `0012`、往返/无损/旧格式覆盖拦截（已完成） |
| 阶段一 | 1C | S28 | 30/52/80 人合成基准来源契约、7 点计时产物、3 套双线演示种子包与阶段一全量门禁收口（已完成） |
| 阶段二 | 2A | S29 | 迁移 `0014`、护理部锁定模板、冬夏基准、4 硬开关 + 5 参数分级治理与 12 项护理规则芯片（已完成） |
| 阶段二 | 2B | S30 | 迁移 `0015`、全时段轴 48h 夜班间隔、带教 1:2、自然月跨病区夜班扣重与随机交叉验证（已完成） |
| 阶段二 | 2C | S31 | 迁移 `0016`、按周审批发布与 PC 守卫、工作台双胶囊、30×7 Chrome 验收与阶段二全量门禁收口（已完成） |
| 阶段三 | 3A | S32 | 迁移 `0017`、大科跨病区联合求解与 `T14` 负载均衡优先层、三段式智能排班抽屉、ICU 52 观测（已完成） |
| 阶段三 | 3B | S33 | 迁移 `0018`、14 天联合求解拆两周独立审批发布、`409 WEEK1_DEPENDENCY_STALE` 与 52×14 Chrome 验收（已完成） |
| 阶段四 | 4A | S34 | 批量框选填班、按岗位泳道双视图、跨周复制三冲突策略、按月导出与护理部三态进度看板（已完成） |
| 阶段四 | 4B | S35 | 迁移 `0019`、周四 5/6 条意愿锁、请假防撞、5 类申请与四态开放班、BCC 私发与 `#/mobile` 脱敏视图（已完成） |
| 阶段四 | 4C | S36 | 迁移 `0020`、备班/二值/三值轮转与分级发布、跨午夜呼叫/签到/交接、幂等/在岗冲突拦截与台账导出（已完成） |
| 阶段四 | 4D | S37 | 迁移 `0021`、三口径带来源工时与双口径核对、三种调休模式、夜班费申报审核与月结冻结防重差额导出（已完成） |
| 阶段四 | 4E | S38 | 迁移 `0022`、五维三口径组织报表与 `.xlsx` 导出、HR/门禁/绩效院内接口合成契约与 Excel 临时补录（已完成） |
| 阶段五 | 5 | **S39** | **80 人四病区 ≤120s 联合求解专项观测、PRD §17.8 六类真实 Chrome 截图、S19/S23（`0022`）51 表动态 RLS 审计与全量 E2E（已完成）** |

## 2. 80 人同一外科大科 4 病区 × 14 天联合求解专项观测（AC-01 / AC-02）

- **来源标注**：`source = "synthetic_dev_benchmark"`、`hospital_formal_acceptance = false`（研发摸底合成输入；院方正式追加输入与计时起止点以 PRD §17.9 确认口径为准）。
- **固化产物**：`docs/results/s39-surgical80-4wards-observation.json`（提交 `c8c6e37`）。
- **求解参数**：`SURG-1..4` 共 80 人（每病区 20 人）× 14 天，`workers = 8, seed = 0, time_limit_s = 120.0`，模型规模 `12,933 vars / 23,822 constraints`。
- **关键结果**：
  - 求解状态：**`optimal`**（全层证明最优），`publishable = true`
  - 独立校验硬规则违反：**`0`**，`coverage_aggregate_consistent = true`
  - 6 类共享约束（48h 夜班间隔、自然月 ≤8 夜班含外部扣重、单日 ≤720min、逐病区 + 大科总量底线 `>= 38`、1:2 带教与实习生不计覆盖、孕哺禁忌 `0` 夜班/二值）：**全部 `true`**，`cross_ward_support_shifts = 111`，`T14 dept_balance_measure = 0`
  - 7 点计时：`parse = 0.0018s`、`compile = 0.484s`、`first_feasible = 4.703s`、`solver = 13.741s`、`diagnose = 0.0s`、`independent_check = 0.069s`、**端到端总墙钟 `end_to_end_wall_s = 15.802s <= 120.0s`（余量 7.6×）**
  - 公开联合求解 API 回归：隔离 `0022` 库 4 病区同构微缩池走通 `POST /api/v1/departments/{department_id}/joint-solve-jobs` + `Worker` + `/rosters/validate` 0 硬违规。

## 3. PRD §17.8 六类真实 Chrome 验收截图证据包（AC-03）

所有截图均由 `web/e2e/s39-procurement-acceptance-evidence.mjs`（接入 `web/e2e/run.mjs`）在隔离合成环境下通过真实 Chrome 采集；默认运行写 `os.tmpdir()` 防脏树，仅 `NSCHED_UPDATE_SCREENSHOTS=1` 时覆写以下 6 张文件：

| 编号 | 文件路径 | 视口 | 大小 | 验收内容 |
|---|---|---|---|---|
| 01 | `screenshots/01-rules-config-priority.png` | `1440×900` | 485,866 B | 规则配置、参数治理与固定优先顺序展示（`head_nurse` 侧边栏严格 8 项） |
| 02 | `screenshots/02-manual-and-smart-solve.png` | `1440×900` | 275,281 B | 手工排班网格与三段式智能排班抽屉 |
| 03 | `screenshots/03-violations-and-preference-explain.png` | `1440×900` | 655,318 B | 排班结果、实时硬冲突告警与未满足偏好依据解释（同框展示具体偏好未满足原因） |
| 04 | `screenshots/04-mobile-nurse-preference-and-roster.png` | `390×844` | 93,913 B | 移动端护士意愿提交/撤回与生效班表（0px 水平溢出，UI/API 双重全行递归脱敏零泄露） |
| 05 | `screenshots/05-head-nurse-draft-and-approval.png` | `1440×900` | 269,255 B | 护士长草稿编辑与审批流转抽屉 |
| 06 | `screenshots/06-procurement-end-to-end-summary.png` | `1440×900` | 381,861 B | 阶段四护理部看板 / 分级听班 / 工时夜班费 / 五维组织报表全链贯通总览 |

## 4. S19/S23（`0022`）部署前置与核心不变量复核（AC-04 ~ AC-06）

- **全库 56 表动态 RLS 审计**（`api/tests/test_s39_deployment_readiness_audit.py`）：`0022` 唯一 Alembic head；无 RLS 表严格双向等于精确 5 表白名单（`alembic_version` + `tenant`/`app_user`/`user_ward`/`api_token`，且 `nsched_app` 对 4 张预认证表无任何写权限）；其余 **51 张业务表** 100% 启用 `relrowsecurity = true`、`policy_count >= 1`、`nsched_app` 空 GUC 恒返 0 行且 `rolsuper = false / rolbypassrls = false / 非任何表属主`。
- **S19 / S23 / S05 / S25 不变量**：S19 隐私加密缺密钥 503 fail-closed；S23 `upgrade_preflight` + `upgrade_rehearsal`（`0022`）全绿（54 passed）；S05 AC-09 `save_rule_set` 全仓 AST 精确 3 模块 0 违规；`head_nurse` PC 侧边栏严格 8 项；`RosterGrid.tsx` 零改动。
- **全量浏览器与性能回归**：`web` `tsc -b && vite build` + `vitest` 49/49 全绿；全量 Chrome E2E `web/e2e/run.mjs` **720/720 checks PASSED**（`grid-200.mjs` 200 人 `1440×900` 滚动 `p95 = 16.80ms <= 33ms`，最大 DOM 行 `28`）；引擎 `test_s28_procurement_benchmarks.py` + `property/test_cross_validation.py` 12/12 全绿。

## 5. 证据分层边界与外部审计整改状态（AC-07）

为避免过度汇总，验收证据严格拆分为以下四层独立表述：

1. **引擎合成观测证据**：`docs/results/s39-surgical80-4wards-observation.json` 证明 80 人 × 4 病区 × 14 天在 CP-SAT 引擎内以 `15.802s` 求得 `optimal` 并经 `evaluate_schedule()` 独立校验 0 硬违规（`hospital_formal_acceptance = false`），该结果不等价于 80 人公开 API 全流程计时。
2. **公开 API 与隔离库回归证据**：24 人 × 4 病区 × 7 天公开联合求解 API 回归、S23 `0007 -> 0032` 升级演练、**预置真实存量业务数据（旧委托/本岗合并行含 `granted_by IS NULL` 只读恢复 + 已核销/已过期调休 + 7 字段门禁流水 + `0022`/`0026` 跨午夜旧考勤 + `0027`/`0029` 外援差额含冬夏/节假日系数 + `0030` 已结外援升级前零差额换班与跨月重归属双分录）的 `0022 -> 0032` / `0026 -> 0032` / `0027 -> 0032` / `0030 -> 0032` / `0031 -> 0032` 升级、`0032 -> 0031` 与 `0031 -> 0030` 内置 SQL 守卫降级演练与 `0030 -> 0029` 预检门禁校验**、全库 26 个 `SECURITY DEFINER` 函数精确签名与 ACL 审计、全库 57 表（52 业务表，含 7 列主键 `external_support_billed_state`）RLS 元数据审计，以及 **26 张核心业务表**有数据正对照 + 四维负对照（空 GUC / 跨租户 / 同租户异病区与同院区/同大科拒绝行 / 撤权与直连 SQL BCC 撤权）均已实证通过（注：上述两项分别表述「52 表均已启用 RLS 与策略」及「26 张核心业务表完成有数据四维策略行为验证」，不混同表述为 52 表全部有数据四维验证）。
3. **浏览器界面与前端单测证据（两类严格分记）**：
   - **真实 Chrome 浏览器 E2E 交互断言**（`web/e2e/run.mjs`）：6 张已刷新的真实 Chrome PNG 与全量 Chrome E2E 通过（含 S33 双病区真实工作台点击编辑、解锁、保存、重载后双侧人员身份与跨区支援属性核验、PC 听班实时与显式补录分离、`approved` 申报「退回重算」UI 恢复闭环、H5 意愿提交→撤回→脱敏班表、截图 03 真实未满足偏好原因同框、以及 200 人 `p95 <= 33ms` 基线）。
   - **前端纯函数 / Vitest 单元测试**（`web/src/state/draft.test.ts`、`web/src/printHelpers.test.ts` 等）：覆盖工作台跨区草稿 `assignments` 无损构造、`useLoad` 首错非永转圈、打印页首载错误态、`OncallSchedulesTab` 日期范围写后刷新守卫、切月快照导出与 `Content-Disposition` 服务端文件名解析（不混同于真实浏览器 E2E 交互断言）。
4. **待外部输入 / 院方实网联调与边界声明（不提前虚构）**：
   - **PC 通道终端可信度边界（`P2-06`）**：当前服务端依据显式通道标识（`X-Client-Channel`）阻断移动端直接调用发布/审核/推送 API（`403 PUBLISH_PC_ONLY`），满足现有约定但不等同于可信终端硬件/网关证明；若院方要求强制可信终端隔离，需在生产接入院方统一认证网关/SSO 签发可信通道声明。
   - **PRD §17.9**：院方正式 52/80 人脱敏分布与计时起止点确认、岗位组合边界与调休/夜班费最终制度算例、审批链与“完成”归并口径、HR/门禁/绩效实网地址与测试环境联调。
   - **既有外部依赖切片（按原规划独立管理）**：S06（实网告警通道）、S09（真实历史数据试点）、S11（微信小程序主体资质与正式发布授权）、S12（真实生产部署与切流授权）。

## 6. Codex 独立审计八轮整改闭环台账

| 批次 | 提交 | 覆盖审计编号 | 核心根因修复与实证测试 |
|---|---|---|---|
| 第一轮 第 0 批 | `7e7b794` | `P1-19` | 修复 `.github/workflows/ci.yml` `api`/`web` job 级 `runner.temp` 语法错误（改于 step 写入 `$GITHUB_ENV`），拆分 S39 四层证据边界 |
| 第一轮 第 1 批 A 线 | `f63ffaf` | `P0-01`~`P0-06`, `P1-07`~`P1-09` | 迁移 `0023`；HR 调动承接未到期孕哺/资质/账号绑定；单区与联合 worker 保存/锁定 `oncall_assignments`；听班资格与孕哺拦截；T04 禁听班 + `history.oncall_tail`；发布冻结 `is_night`/`segments`；外援 DB 受信属性复验；同码异时段/跨区身份冲突/支援撤权拦截 |
| 第一轮 第 1 批 B 线 | `ba0521b` | `P1-01`~`P1-06`, `P2-06` | 迁移 `0024`；拆分本岗与委托孕哺权限；拆分全院与局部 `nursing_dept` 财务/模板/绩效 `covered_ward_ids` 权限；全仓幂等缓存前 `authorize`；`trusted_employee_no` + 绑定码；加固全库 20 个 `SECURITY DEFINER` 函数；跨院区拒绝行隔离；BCC 无条件仅可更新 `read_at` |
| 第一轮 第 2 批 | `af3f97f` | `P1-10`~`P1-18` | 迁移 `0025`；换班/开放班共享 `publish_roster_mutation`；手机实时签到时间；夜班费 `actual>adjusted>plan` 去重；听班已结月重同步 `no_op`；全局升序病区月份锁与防漏差额；5 类原单核验与调休 FIFO `remaining_minutes`；并发绩效原子认领；失租 worker `RETURNING` 释锁；打印版本严配与月表/月 Excel 听班 |
| 第一轮 第 3 批 | `dadf1f3` | `P2-01`~`P2-05` | 迁移 `0026`；25 表有数据四维 RLS；屏蔽护士周期草稿头 + H5 意愿撤回；异步序号防竞态；门禁 16 字段摘要、拒绝流水部分唯一索引、绩效重放强制 `Idempotency-Key`、5 处 `.xlsx` 统一 `excel_safe`；`0012` `downgrade()` 拦截单主班持久 ID |
| 第二轮 R2-A | `592a474` | 第二轮硬规则/回归清零 | 联合带教 `T08` 按实际服务病区统一计容（`PairingParams.ward_id` + 本区/外援共用 `FZ` 冻结别名）；跨区同码别名展开全部人员硬规则（含 `T13` `steps`）；落库独立复验门控采纳与 `publishable` + 锁定院区三值 `campus` 往返；旧班表无关换班从不可变 `solve_input` 还原 `is_night`；`_active_oncall_codes` 保留 `states`-only 选择器并跳过全部 `PairingParams`/`TransitionSequence`；`history.oncall_tail` 按冻结槽位校验；空轮转名单发布拦截；HR 并发调动 `WHERE archived_at IS NULL RETURNING id` 原子认领；旧 `/swaps` 保留完整 `assignments` 与同码外援隔离（Engine 3 + API 9 新增测试） |
| 第二轮 R2-B | `a05e44b` | 第二轮迁移/权限/财务清零 | 修复 `0025` `GREATEST`/`LEAST` SQL 阻断并实跑预置真实存量业务数据的 `0022 -> 0026` 升级；`0024` 精准回填旧委托、同范围不覆盖本岗、不可无损状态降级守卫及恢复 `0014` 模板同步；局部护理部授权范围收敛（API + RLS）与模板写权；`staff` 幂等重放 `sanitize_replay` 剥离失权敏感字段；绑定码绑定目标 `binding_code_staff_id`；精确 20 个 `SECURITY DEFINER` 函数签名与 ACL 断言；分离导航祖先院区与 `app_campus_data_read/write_ids()`（补同院区兄弟病区拒绝行隔离）；门禁矛盾字段 `409` + 7/16 字段版本化摘要兼容；手工 `actual_attendance` 跨午夜对齐；外援夜班费归属 `staff_ward_id` 复合 FK 无 500；`correction_key` 409 优先于 422；`0012` `downgrade()` 逐条核对精确重建 ID（API 12 新增测试） |
| 第二轮 R2-C | `fede21b` | 第二轮前端/导出/证据 + 本地全量门禁 | 修复 `useLoad` 首错永转圈；PC 听班默认实时与显式 Backfill 补录分离；`NightAllowanceTab` `approved` 态「退回重算」UI 恢复闭环；Mobile/PC 表单支持可选 `binding_code`；写后刷新范围 key 守卫；护士版本列表/详情 `is_head` 掩码；周班表与旧统计 Excel 全部接入 `excel_safe`；`explain.py` 未满足偏好原因 + 刷新 6 张 S39 PNG（默认 `os.tmpdir()` 无脏树） |
| 第三轮 R3 | `63fd475` | 第三轮 4 P0 + 6 P1 + 2 P2 + 前向迁移 `0027` | 翻转 `T02` 与 `S27` 两条写反测试预期；单/多病区 `T02` 严格执行 S26 备班仅计备班覆盖且混合多槽按人去重；来源病区无夜班时跨区孕哺禁排直查有效窗口；主班与听班共用冻结时段轴；`solve_input` 显式保存 `is_night`；修复 `T05` 听班序列裁剪、非活跃听班码逐码归零、单区周内换季映射及本区 `staff_id` 一致性 `422`；前向迁移 `0027`（`0023`–`0026` 零改动）：收回科护士长直写 `user_org_scope`、拆分 `app_department_data_read/write_ids()` 隔离大科拒绝行、同范围 `org_assignment`/`specialist_delegation` 共存；`POST /staff` 幂等重放脱敏；外援双病区升序冻结锁与 `sync_external_support_published_hours` 多次重发净差额；`work_date_attributed` 去重；门禁差额夜班标记与强制休息日偏好解释及前端四项修复 |
| 第四轮 R4 | `c15a381` | 第四轮 3 P0 + 7 P1 + 2 P2 + 前向迁移 `0028` | 前向迁移 `0028`（`0023`–`0027` 零改动，24 个 `SECURITY DEFINER` 精确审计）：白班病区外派夜班治理与 `float_out_target_ward_night_governance` 辅助函数；保留前缀 `season-sys:`；3 态历史夜班审计与联合/质量页贯通；冻结主班固定锁核对原班码；`T05` 多槽位布尔归约；`/quality` 与求解/`/validate` 三处同口径；外援夜班费按归属区真实单价计差额并溯源 `'roster_version'`；`0026 -> 0028` 自定义键考勤回填；本岗/委托列表撤销限定 `grant_kind = 'specialist_delegation'`；撤权后隐私门控；旧格式跨季保存防误 `409` 与月导出优先服务端 `Content-Disposition` 文件名 |
| 第五轮 R5 | `d1cf634` | 第五轮 4 P0 + 7 P1 + 2 P2 + 前向迁移 `0029`（第二次全量 `3279` 通过） | 前向迁移 `0029`（`0023`–`0028` 零改动）：归属区较宽松夜班规则下对外派护士施加受援区更严阈值；本区历史 `OFF` 不再遮蔽外援夜班（`T07`）；缺 `solve_input` 不回退实时模板；周内 `unknown` 反事实检查；新快照仅按 `season-sys:` 跳过系统季节规则；旧 `cells` 对外援/`unknown` 草稿拒绝 `409`；`/validate` 接收 `night_status`；`staff.previous_staff_id` 与递归 `staff_lineage` 替换全租户裸工号匹配；外援重发零变化不因改价重算且尊重 `actual_attendance` 优先；`0027` 零金额外援差额补偿；`0022 -> 0029` 独立两晚去重；修复 `snapshot.py` `uuid7` 截断碰撞 `DUPLICATE_RULE_ID` |
| 第六轮 R6 | `7e4decb` | 第六轮 3 P0 + 6 P1 + 2 P2 + 前向迁移 `0030` | 前向迁移 `0030`（`0023`–`0029` 零改动，25 个 `SECURITY DEFINER` 精确签名与 ACL 审计）：新增 `incoming_support_home_ward_night_governance` 使受援区 B 护士长在 `/validate`、`/publish`、`/quality` 同步执行归属区 A 更严夜班阈值（含 B 无治理配置场景）；同一旧版本（`assignments IS NULL`）在 `GET` 详情、`/quality`、`cell-candidates`、`cells` `/validate`、保存、`revalidate-dependency`、`/publish` 全链保持冻结夜班一致；现行班种目录关闭最后夜班后仍为冻结/反事实夜班合成治理规则，同区历史冻结夜班经 `HN1.*` 别名贯通 `T07` 连夜检查；真实工作台 `draft.ts` 保留完整 `baseAssignments`（入援行、外派 `service_ward_id`、`unknown` 状态无损留存）并改造 S33 E2E 为真实 Chrome 浏览器双病区点击编辑/解锁/保存/重载核验；`joint_snapshot.py` 跨周历史保留真实夜班码、`rules.py` 保留 `gov-` 前缀、`quality.py`/`jobs.py` 剥离新快照中文标签换季推断；`0030` 凭 UUIDv4 + 续授审计因果来源清理续授后撤权的 `0028` 复制本岗而不误伤带 `granted_by` 的真实本岗；`check_staff_oncall_duty_conflict` 活动到岗事件纳入递归 `staff_lineage` 并对无读权原病区脱敏 `conflict_event_id`；`sync_external_support_published_hours` 识别同工时夜班计价班种切换（80 元小夜换 120 元大夜准确补付 +40 元，原班不变调价仍 0 差额）；`0027` 零金额差额仅凭已发布凭据/已结明细定价、多费率无据交预检；补齐分阶段 `0022 -> 0026/0027 -> 0030` 可审计对账平账闭环与 `shift_templates` 旧重放去猜测计数 |
| 第七轮 R7 | `cc8adf6`（本地 `Check-Scope: focused` + GitHub Actions Run `#46608065465` 4/4 云端全量通过） | 第七轮 R7-A + R7-B（Items 1–7）+ 前向迁移 `0031_codex_audit_r7_final_closure` | 前向迁移 `0031`（`0023`–`0030` 零改动，57 表 / 52 RLS 业务表，26 个 `SECURITY DEFINER` 精确签名与 ACL 审计）：R7-B 闭环历史 `granted_by IS NULL` `0028` 复制本岗精准清理（仅凭精确时间戳或 `specialist.grant` 续授审计因果删除，保留真实本岗并将无据歧义行交 `upgrade_preflight` 明确角色与清零步骤）；新增 `staff_lineage_lock_key(uuid)` 实现调动前后档案双向链路共享同一事务咨询锁（双连接 `Barrier(2)` 并发实测至多 1 成功）并扩展 `check_staff_oncall_duty_conflict` 双向链路与受援区先发布的 `is_external_support = true` 主班冲突检测及跨区字段脱敏；新增 RLS 保护表 `external_support_billed_state`（含 `0030 -> 0031` 回填与单调版本守卫）持久化同价零差额换班（`E80 -> N80 -> N调价120 -> 无关重发` 净差额严格为 0）；对已结算 `0029` 错价 `0027` 差额按已发布溯源在下一未结月幂等补发独立 `ext_plan_0031_adj:<id>` 纠偏行并纳入 `v_total_booked_amount`（无据多费率交预检）；`0031.downgrade()` 内置 `ext_plan_0031_adj` 与 `had_zero_delta_transition` 有损降级拒绝守卫，并在 `upgrade_preflight` 新增 `--check-downgrade <rev>` 显式阻断 `0031 -> 0030` 与不可变 `0030 -> 0029`（含 `ext_plan_0030_adj`）有损降级 |
| 第八轮 R8（最终收口） | 待提交 | 第八轮 R8-A + R8-B（P0-3 SQL 侧、P1-3、P1-4、P1-5、P1-6、S39 报告诚实化）+ 前向迁移 `0032_codex_audit_r8_final_closure` | 前向迁移 `0032`（`0023`–`0031` 零改动，57 表 / 52 RLS 业务表，26 个 `SECURITY DEFINER` 精确签名与 ACL 审计不变）：重建 `published_external_night_audit` 与 `published_support_staff_night_audit` 仅对同 `(staff, work_date, slot, eff_service_scope_id, shift_code, night_status, 非空规范化 norm_segs)` 的跨区镜像去重，完整保留独立第三病区夜班与失配/缺段记录；补齐 `granted_by IS NULL` `0028` 复制本岗保行降权至 `coalesce(v_audit_mode, 'read')`；`check_staff_oncall_duty_conflict` 优先采信冻结在岗态（`item_state` / `solve_input` / 冻结时段）并将回看窗口拓宽至 3 天覆盖 `day_offset >= 1` 跨多日班次；`0032` 从最新实际发布 `roster_version`（`schedule_period.published_version`）回填升级前（`0030`）同价零差额换班（`had_zero_delta_transition = true`）；将 `external_support_billed_state` 主键扩展为含 `original_month` 的 7 列主键，修复 8 月 31 日跨月重归属（`2026-08` 冲销 `-8000` + `2026-09` 新增 `+12000`，`2026-10` 净额 `+4000`）双分录；`0032` 与 `upgrade_preflight` 统一按 `summer_multiplier` + `holiday_multiplier` 实际应付分值校验唯一性，并将无据 `NULL granted_by` 与歧义外援差额正式接入 `blockers`（`status = "blocked"` / `can_upgrade = false` / `can_resume = false` / 退出码 `2`）；新增 `0032.downgrade()` 与 `--check-downgrade 0031` 对 `ext_plan_0032_adj:%` 与跨多归属月双分录的有损降级阻断 |
