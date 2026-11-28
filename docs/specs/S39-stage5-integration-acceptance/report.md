# S39（采购阶段五）：集成验收与最终交付 — 总验收报告

- **日期**：2026-11-27
- **分支**：`codex/s25-aurora-workbench`
- **数据库迁移**：阶段五本体零迁移（`0022`）；后续 Codex 审计整改增量加固迁移至唯一 head `0026`（`0023`–`0026` 均支持无损回滚与 S23 升级演练）
- **提交范围**：`--mode focused`（本地专项门禁与 727/727 全量 Chrome E2E 通过；全量 `engine`/`api` pytest 与 `harness` 待推送至已修复的 GitHub Actions 4 路并行 CI 取得同一提交全绿实证）
- **独立审计结论**：2026-11-27 Codex 跨切片全仓审计提出的 **6 P0 / 19 P1 / 6 P2（共 31 项）** 已分 4 批全部修复并通过独立对抗式复审（每批 `0 P0 / 0 P1 / 0 P2`），待推送 CI 全绿后复送 Codex 终审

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
| 01 | `screenshots/01-rules-config-priority.png` | `1440×900` | 485,940 B | 规则配置、参数治理与固定优先顺序展示（`head_nurse` 侧边栏严格 8 项） |
| 02 | `screenshots/02-manual-and-smart-solve.png` | `1440×900` | 277,706 B | 手工排班网格与三段式智能排班抽屉 |
| 03 | `screenshots/03-violations-and-preference-explain.png` | `1440×900` | 453,407 B | 排班结果、实时硬冲突告警与未满足偏好依据解释 |
| 04 | `screenshots/04-mobile-nurse-preference-and-roster.png` | `390×844` | 70,170 B | 移动端护士意愿提交与生效班表（0px 水平溢出，UI/API 双重脱敏零泄露） |
| 05 | `screenshots/05-head-nurse-draft-and-approval.png` | `1440×900` | 268,925 B | 护士长草稿编辑与审批流转抽屉 |
| 06 | `screenshots/06-procurement-end-to-end-summary.png` | `1440×900` | 382,427 B | 阶段四护理部看板 / 分级听班 / 工时夜班费 / 五维组织报表全链贯通总览 |

## 4. S19/S23（`0022`）部署前置与核心不变量复核（AC-04 ~ AC-06）

- **全库 56 表动态 RLS 审计**（`api/tests/test_s39_deployment_readiness_audit.py`）：`0022` 唯一 Alembic head；无 RLS 表严格双向等于精确 5 表白名单（`alembic_version` + `tenant`/`app_user`/`user_ward`/`api_token`，且 `nsched_app` 对 4 张预认证表无任何写权限）；其余 **51 张业务表** 100% 启用 `relrowsecurity = true`、`policy_count >= 1`、`nsched_app` 空 GUC 恒返 0 行且 `rolsuper = false / rolbypassrls = false / 非任何表属主`。
- **S19 / S23 / S05 / S25 不变量**：S19 隐私加密缺密钥 503 fail-closed；S23 `upgrade_preflight` + `upgrade_rehearsal`（`0022`）全绿（54 passed）；S05 AC-09 `save_rule_set` 全仓 AST 精确 3 模块 0 违规；`head_nurse` PC 侧边栏严格 8 项；`RosterGrid.tsx` 零改动。
- **全量浏览器与性能回归**：`web` `tsc -b && vite build` + `vitest` 49/49 全绿；全量 Chrome E2E `web/e2e/run.mjs` **720/720 checks PASSED**（`grid-200.mjs` 200 人 `1440×900` 滚动 `p95 = 16.80ms <= 33ms`，最大 DOM 行 `28`）；引擎 `test_s28_procurement_benchmarks.py` + `property/test_cross_validation.py` 12/12 全绿。

## 5. 证据分层边界与外部审计整改状态（AC-07）

为避免过度汇总，验收证据严格拆分为以下四层独立表述：

1. **引擎合成观测证据**：`docs/results/s39-surgical80-4wards-observation.json` 证明 80 人 × 4 病区 × 14 天在 CP-SAT 引擎内以 `15.802s` 求得 `optimal` 并经 `evaluate_schedule()` 独立校验 0 硬违规（`hospital_formal_acceptance = false`），该结果不等价于 80 人公开 API 全流程计时。
2. **公开 API 与隔离库回归证据**：24 人 × 4 病区 × 7 天公开联合求解 API 回归、S23 `0007 -> 0026` 全链路升降级演练、56 表 RLS 元数据审计及 25 张核心业务表有数据正对照 + 四维负对照（空 GUC / 跨租户 / 同租户异区 / 撤权）均已实证通过；2026-11-27 Codex 审计指出的全部 **31 项缺陷（6 P0 / 19 P1 / 6 P2）** 均已完成 TDD 红→绿修复与对抗式复审（见第 6 节）。
3. **浏览器界面证据**：6 张真实 Chrome PNG 与 **727/727** 全量 Chrome E2E 通过（200 人 `1440px p95 = 18.10ms`、`390px p95 = 18.20ms`，实时校验 max `73ms <= 300ms`），已补齐 390px H5 意愿提交→撤回→脱敏班表真操作、慢响应竞态保护与截图 03 冲突解释强断言。
4. **待外部输入 / 院方实网联调（不提前虚构）**：
   - **PRD §17.9**：院方正式 52/80 人脱敏分布与计时起止点确认、岗位组合边界与调休/夜班费最终制度算例、审批链与“完成”归并口径、HR/门禁/绩效实网地址与测试环境联调。
   - **既有外部依赖切片（按原规划独立管理）**：S06（实网告警通道）、S09（真实历史数据试点）、S11（微信小程序主体资质与正式发布授权）、S12（真实生产部署与切流授权）。

## 6. Codex 独立审计整改闭环台账（31 / 31 已修复，待推送 CI 验证）

| 批次 | 提交 | 覆盖审计编号 | 核心根因修复与实证测试 |
|---|---|---|---|
| 第 0 批 | `7e7b794` | `P1-19` | 修复 `.github/workflows/ci.yml` `api`/`web` job 级 `runner.temp` 语法错误（改于 step 写入 `$GITHUB_ENV`），拆分 S39 四层证据边界 |
| 第 1 批 A 线 | `f63ffaf` | `P0-01`~`P0-06`, `P1-07`~`P1-09` | 迁移 `0023`；HR 调动同事务承接未到期孕哺/资质/账号绑定；联合与单病区 worker 完整保存/锁定 `oncall_assignments` 与回读校验；听班发布前统一资格与孕哺拦截；T04 禁听班 + `history.oncall_tail`；发布冻结 `is_night`/`segments`；外援 DB 受信属性复验；同码异时段/跨区身份冲突/支援撤权拦截（Engine 5 + API 14 对抗测试） |
| 第 1 批 B 线 | `ba0521b` | `P1-01`~`P1-06`, `P2-06` | 迁移 `0024`；拆分本岗与排班委托孕哺权限；拆分全院与局部 `nursing_dept` 财务/模板/绩效批次 `covered_ward_ids` 权限；全仓幂等缓存命中前 `authorize` 鉴权；`trusted_employee_no` + 单次绑定码；加固全库 20 个 `SECURITY DEFINER` 函数；跨院区拒绝行隔离；BCC 无条件仅可更新 `read_at`（API 12 对抗测试） |
| 第 2 批 | `af3f97f` | `P1-10`~`P1-18` | 迁移 `0025`；换班/开放班共享 `publish_roster_mutation` 保留冻结值并同步工时；移除手机 `+15/+45min` 伪造改服务端实时时间；夜班费 `actual>adjusted>plan` 去重含跨午夜对齐；听班已结月重同步 `no_op` 与 `existing_delta` 短路；全局升序病区月份锁与防漏差额；5 类原单真伪校验与调休 `remaining_minutes` FIFO 扣减；并发绩效原子认领防双计；失租 worker `RETURNING` 释锁；打印版本严格匹配与月表/月 Excel 完整听班（API 11 并发守恒测试 + Web 5 单测） |
| 第 3 批 | 本次提交 | `P2-01`~`P2-05` | 迁移 `0026`；25 表有数据正对照 + 四维负对照真 RLS 验证；屏蔽护士周期草稿头 + H5 意愿撤回 + S39 强断言；`MobilePortal`/`OncallLedger` 请求序号防竞态 + `page.route` 慢响应 E2E；门禁 16 字段摘要、拒绝流水部分唯一索引、绩效重放强制 `Idempotency-Key`、5 处 `.xlsx` 统一 `excel_safe` 防公式注入；`0012` `downgrade()` 拦截单主班持久 ID；全量 Chrome E2E **727/727 通过** |
