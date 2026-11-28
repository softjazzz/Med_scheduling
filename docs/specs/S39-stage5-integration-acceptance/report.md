# S39（采购阶段五）：集成验收与最终交付 — 总验收报告

- **日期**：2026-11-27
- **分支**：`codex/s25-aurora-workbench`
- **数据库迁移**：零新迁移，复用最新唯一 head `0022`
- **提交范围**：`--mode focused`（本地专项门禁通过；2026-11-27 外部独立审计指出 `.github/workflows/ci.yml` 存在 `runner.temp` 启动错误及 6 项 P0 / 19 项 P1 / 6 项 P2 跨切片缺陷，当前进入分批整改，待全部整改完成并取得同一提交四路 CI 全绿后方可用于合并或院方验收）
- **独立审计结论**：单切片自审阶段通过；**2026-11-27 Codex 跨切片全仓独立审计结论为 `CHANGES REQUESTED`（6 P0 / 19 P1 / 6 P2），正在按第 0 批至第 3 批逐项修复闭合**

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
2. **公开 API 与隔离库小规模回归证据**：24 人 × 4 病区 × 7 天公开联合求解 API 回归、S23 `0022` 升级演练及 56 表 RLS 元数据枚举已运行；**2026-11-27 Codex 审计指出的跨切片硬规则/权限/财务/RLS 正对照缺陷（P0-01~P0-06、P1-01~P1-18、P2-01~P2-06）正在分批整改并用实证测试闭合**。
3. **浏览器界面证据**：6 张真实 Chrome PNG 与 720 项 E2E 证明页面可渲染、8 项侧边栏与 200 人 `p95=16.80ms` 基线及基本交互通过；H5 意愿提交/撤回、截图 03 偏好解释及跨模块资金/工时守恒将在整改第 2–3 批补足端到端真断言。
4. **待外部输入 / 院方实网联调（不提前虚构）**：
   - **PRD §17.9**：院方正式 52/80 人脱敏分布与计时起止点确认、岗位组合边界与调休/夜班费最终制度算例、审批链与“完成”归并口径、HR/门禁/绩效实网地址与测试环境联调。
   - **既有外部依赖切片（按原规划独立管理）**：S06（实网告警通道）、S09（真实历史数据试点）、S11（微信小程序主体资质与正式发布授权）、S12（真实生产部署与切流授权）。
