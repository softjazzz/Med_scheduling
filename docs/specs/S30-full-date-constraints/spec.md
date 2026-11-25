# S30（2B）完整日期约束 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已审阅修订（待 `s30-auditor` 复审）**：基于分支 `codex/s25-aurora-workbench`、采购开发计划 2B、开工前技术评审决定 #2/#3/#5 及 S26/S27/S28/S29 既有契约编写，已逐项吸收第 1 轮只读审计（#52）全部 4 P1 / 2 P2 / 2 P3 |
| PRD 覆盖 | [PRD V1.3 §17.1–§17.4、§17.8–§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.1–2.6、3.1–3.6、4.2–4.3；[采购开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 决定 #2/#3/#5 与 2B；[S26](../S26-multi-assignment-compatibility/spec.md)、[S27](../S27-org-staff-authorization/spec.md)、[S28](../S28-synthetic-acceptance-benchmarks/spec.md)、[S29](../S29-templates-rules-governance/spec.md) |
| 前置 | S26（1B 路线 A 同日多班）、S27（1A 三层组织与双层 RLS）、S28（1C 合成基准与 7 点计时观测）、S29（2A 锁定模板与 `rule_governance_switch` 4 开关 + 5 参数）已完成 |

## 1. 目标与范围边界

在**不破坏既有单班模式、旧 `nsched-problem/v1` 指纹、S01–S29 全量回归与隐私隔离**的前提下，交付采购阶段二 `2B 完整日期约束`：

1. **引擎完整日期与时刻轴约束**：在 `nsched_engine` 的问题模型、语义校验、CP-SAT 编译（`ModelBuilder`）、多班求解提取（`solve.py`）与独立校验（`checker.py`）五处同步落地：
   - 同日岗位白名单、全时段轴冲突（含主班对主班、主班对听班、听班对听班在跨午夜 `day_delta ∈ {0, 1, 2}` 及历史尾部交界处出现的重叠）与应急二值+三值开关；
   - 带教弱绑定容量（1 师同班最多带 $K$ 名实习生，默认 $K=2$）与实习生/进修生不计入有效在岗覆盖；
   - 按 `on_date` 生效区间精确判定的资格与孕哺禁忌（覆盖主班与听班，区外不误伤、区内硬拦截）；
   - 单日工时上限与连续休息语义（与 S26 路线 A 主班+听班口径一致，听班不计入在岗工时且绝不充当休息日）；
   - **48 小时夜班间隔**：在完整时刻轴上约束所有可能相距不足阈值（默认 48h，可配 12–96h）的夜班对，覆盖求解窗左侧历史与右侧已发布夜班，及多段组合班末段结束时刻；
   - **自然月有效夜班上限**：按「人员 + 自然月」合并外部有效已发布夜班与窗内候选夜班，保留外部明细 `assignment_id` 与 `source_version`，替换重算时精确剔除被替换安排旧贡献，支持跨月周、跨病区同人归集与月内窗后已发布记录。
2. **API 快照与 S29 规则治理开关联动**：
   - 将 S29 `rule_governance_switch` 的 4 项硬开关与 5 项核心参数贯通至 `domain/snapshot.py`；
   - 通过最小化、零表结构变更的只读 `SECURITY DEFINER` 辅助函数（迁移 `0015`，仅含 2 个受控只读函数、降级无损），在不泄露孕哺隐私和跨病区敏感数据的前提下，保障 `scheduler_specialist` 执行求解/校验/保存时不绕过孕哺硬约束，且单病区 `head_nurse` 可正确归集同人跨病区当月已发布夜班。
3. **编译与独立校验一致性验证**：固定边界反例 + 小规模随机固定班表交叉验证（扩展 `test_cross_validation.py`，同时覆盖路线 A 多班新约束与原单班零回归）。
4. **52 人 × 14 天开发夹具规模观测**：基于 `procurement.py` 固化 52 人 × 14 天全规则开发观测夹具并落盘观测产物（输入指纹、建模耗时、变量与约束数、依赖版本）。

### 明确非目标（Out of Scope）

- **不做 2C 周审批与发布流**：不改写周三态审批状态机，S26 `PUBLISH_MULTI_ASSIGNMENT_NOT_READY` 多班发布拦截保持不变直至 2C 接通；
- **不做 3A 多病区联合求解**：不做大科跨病区调剂变量、各病区联合覆盖及大科负荷均衡目标优化（`department_load_balance_enabled` 在 S30 快照元数据中透传预留，不在单病区求解中改写目标）；
- **不做前端工作台大改**：本切片不改动 `web/` 目录。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S30-Q1 | **全时段轴重叠校验默认按 `enforce_segment_overlap` 或路线 A 启用，覆盖 `day_delta ∈ {0, 1, 2}` 及 `history.tail`/`oncall_tail` 跨边界重叠**。为保障 S01/S02 既有随机单班测试（其中 `卡` 班次日 `06:00–08:00` 与次日 `N` `00:00–08:00` 在未配 `T05` 时可能随机相邻）零回归，纯单班旧输入默认 `enforce_segment_overlap=False`（且省略于规范指纹）；当 `enforce_segment_overlap=True` 或问题存在非 `primary` 听班班种时，对所有工作主班与听班在 `0 <= d2 - d1 <= 2`（含历史尾部跨入窗口首日/次日）执行物理时段不重叠硬约束。 | 既完整覆盖 AC-01 跨午夜重叠（含主班对主班与跨历史边界），又确保既有 625+ 引擎单班测试与指纹 100% 零破坏。 |
| S30-Q2 | **带教容量扩展 `T08`（`PairingParams.max_mentees_per_mentor: int \| None = None`），实习生不计覆盖扩展 `Staff.counts_for_coverage: bool = True`**。`max_mentees_per_mentor` 仅在 `mode="mentor"` 时允许（范围 `1..5`），编译与独立校验均对每个 `(day, code)` 执行 `mentee_count <= K * mentor_count`（`mentor` 池排除 `staff_a` 成员杜绝自代教），违规量精确为 `max(0, mentee_count - K * mentor_count)`；`T02` 覆盖统计（含诊断缺口分析）自动跳过 `counts_for_coverage=False` 的人员。API 中仅对携带显式非覆盖标签（`intern`/`trainee`/`实习生`/`进修生`）的人员置 `counts_for_coverage=False`，不误伤既有 `ward30` 的 `N0` 轮转护士。 | 与现有 `T08`/`T02` 模板及诊断体系无缝融合，未启用新字段时旧指纹与语义 100% 不变。 |
| S30-Q3 | **有效期资格与孕哺禁忌扩展 `T03`（`EligibilityParams.ranges: tuple[DateRange, ...] \| None = None`），并同时覆盖主班与听班轨道**。`ranges=None` 时沿用全周期语义；非空时按 `on_date` 精确判定 `any(r.contains(day) for r in ranges)`，区间外绝不误伤、区间内硬拦截匹配的主班（如夜班、高危班）与听班（如 `oncall_tier2`）。`solve_input.problem` 中由孕哺生成的规则一律使用脱敏标识与中性标签（`受限班次禁排`），严禁写入 `pregnancy`/`lactation` 或任何医疗敏感字样（原则 4.3、S27-Q6）。 | 复用 `T03` 域过滤、诊断假设核心与独立校验链路，同时堵死 `T03` 原先仅过滤主班、漏掉 `oncall_tier2` 的漏洞。 |
| S30-Q4 | **48 小时夜班间隔扩展 `T05` 新分支 `TransitionMinShiftInterval`（`kind="min_shift_interval"`），在完整时刻轴上约束所有夜班对**。每条夜班（无论窗内候选或窗外/跨病区已发布）均取其全部 `segments` 的最早开始时刻 `earliest_start` 与最晚结束时刻 `latest_end`（多段组合班自然取末段结束）；任意两条属于同一人且至少一条在求解窗内的夜班（含跨病区异代码但带有效 `segments` 的外部夜班），若 `later.earliest_start - earlier.latest_end < timedelta(hours=min_interval_hours)` 即判硬违规（编译器逐对加 `v1 + v2 <= 1` 或 `v_in <= 0`）。覆盖窗前历史、窗内跨日（最高跨 `ceil(hours/24)+2` 天）、同窗异病区及窗后已发布夜班。 | 严格落实评审决定 #3，解决旧 `T05.min_rest` 仅比较 `i` 与 `i+1` 且无视窗后与跨病区已发布夜班的根本局限。 |
| S30-Q5 | **自然月有效夜班上限采用 `History.external_published_nights` + `History.replaced_assignment_ids` 与 `T06`（`include_external_published_nights=True`）精确合并扣重**。每条外部已发布夜班携带 `assignment_id`、`staff_id`、`date`（班次归属日）、`shift_code`、`slot`、`segments`、`source_ward_id`、`source_period_id`、`source_version`。计算某人某自然月有效外部次数时：① 剔除 `assignment_id ∈ replaced_assignment_ids` 的被替换旧记录；② 按 `assignment_id` 去重（同 ID 仅计一次）；③ 匹配本病区目标夜班代码或跨病区异代码带 `segments` 的外部夜班；④ 按班次归属日归入对应 `(year, month)`（跨午夜班次归属其起始归属日，与 PRD §17.9 口径一致）；⑤ 与模型内该自然月全部有效夜班求和受 `<= max` 约束，且不再重复叠加 `history.tail`。独立校验基于同一明细与候选集独立重算。 | 严格落实评审决定 #2，完整覆盖跨月周、发布后改稿扣重、跨病区同人异代码归集与月内窗后已发布记录，并彻底消除与 `history.tail` 的双重计数风险。 |
| S30-Q6 | **单日工时上限扩展 `T06.window="day"`（`basis="minutes"`），路线 A 听班不计工时且不充当休息**。`T06(basis="minutes", window="day", max=daily_work_minutes_max)` 对每人每日求和主班 `paid_minutes`（组合班按冻结 `paid_minutes`，听班 `paid_minutes=0` 不计入）；仅听班日主班轨道充要落位 `ONCALL_ONLY`（`counts_as_rest_day=False`、`state="oncall_only"`），绝不被 `T06(rest_days)`、`T07(rest)` 或 `T13(states=["rest"])` 误判为休息日。 | 与 S26-Q3/Q4 完全对齐，单日上限与连续休息语义零分叉。 |
| S30-Q7 | **最小化纯函数迁移 `0015`（零表/零列改动，降级无损）解决 RLS 与硬约束执行冲突**。因 S27 RLS 禁止 `scheduler_specialist` 读他人 `staff_pregnancy_lactation`、禁止单病区 `head_nurse` 读兄弟病区 `roster_version`，若零迁移则专员排班会静默绕过孕哺硬禁排且单病区护士长无法归集跨病区当月夜班。迁移 `0015` 仅新增 2 个只读 `SECURITY DEFINER` 函数（`effective_ward_restriction_windows`、`published_external_night_assignments`），强制校验 `app_current_tenant()` 与 `p_ward_id = ANY(app_read_ward_ids())`（fail-closed），仅返回脱敏日期/时段/标识（绝不返回孕哺类型、姓名或手机号），`0015 -> 0014` 降级仅 `DROP FUNCTION` 零数据损失，并同步推进 S23 `HEAD_REVISION = "0015"`。 | 兼顾“优先零迁移、确需则充分论证”、S27 隐私隔离与原则 2.2 硬约束零妥协。 |
| S30-Q8 | **API 快照 S29 治理规则激活边界（保障 556+ 既有 API 回归零破坏）**。`snapshot.build(...)` 对安全底线记录（有效孕哺窗口、实习生带教与非独立值班人员）始终按有效治理开关执行；对 4 项全局数值上限（`night_interval_hours`、`monthly_night_max`、`daily_work_minutes_max`、`consecutive_night_max`），当病区继承链（`tenant`/`campus`/`department`/`ward`）存在任一 `rule_governance_switch` 配置行或调用方显式传 `apply_default_governance=True` 时注入对应硬规则；无任何治理配置行的既有遗留测试病区保持快照与指纹零变化。同时补齐 `solve.py` 对 `builder.oncall_x` 的提取与 `evaluate_schedule` 独立校验闭环。 | 消除既有小规模测试因突然注入 48h 夜班间隔而无解的风险，同时在所有启用治理配置的医院/病区完整贯通 4 开关 + 5 参数。 |

---

## 3. 可测试验收标准（AC-01 ~ AC-08）

### AC-01：同日岗位白名单、全时段轴冲突（含跨午夜后重叠）与应急开关
- **同日白名单**：允许 `主班`、`主班+备班`、`主班+二值`、`仅备班`、`仅二值`、`仅三值`、`备班+二值`；硬拦截 `主班+三值`、`备班+三值`、同日超 2 条有效安排及同槽位重复安排；
- **应急开关（`emergency_allow_tier2_tier3`）**：关闭时同日 `二值+三值` 编译不可行且独立校验报 `route_a.emergency_required`；开启且时段不重叠时编译与独立校验均通过；
- **跨午夜后才出现的重叠（固定例）**：
  - 例 1（主班对主班）：周一主班夜班 `N`（`22:00–次日 08:00`）后，周二主班早班 `E`（`07:30–15:30`，跨午夜后在 `07:30–08:00` 重叠 30 分钟）→ 报时段重叠硬违规；周二主班白班 `A`（`08:00–16:00`，首尾相接无重叠）→ 不报重叠违规；
  - 例 2（主班对听班 / 跨日 `day_offset=1` / 历史尾部跨入首日）：周一 `N`（`22:00–次日 08:00`）+ 周一归属 `day_offset=1` 备班 `07:59–12:00`（重叠 1 分钟）→ 硬违规，`08:00–12:00` → 通过；`history.tail` 末日（求解窗前一日）的 `N`（`22:00–次日 08:00`）与求解窗首日 `07:30` 早班/听班重叠 → 硬违规。

### AC-02：带教容量（1 师带 ≤2 人）与实习生/进修生不计有效岗位覆盖
- **带教容量固定例（`max_mentees_per_mentor=2`）**：
  - 同一天同一班次，1 名合格带教老师 + **2 名**实习生 → 编译可行且独立校验 **0 违规**；
  - 同一天同一班次，1 名合格带教老师 + **3 名**实习生 → 编译不可行且独立校验报硬违规（`amount = 1`）；
  - 0 名合格带教老师 + 1 名实习生 → 硬违规；
  - 2 名合格带教老师 + 3 名实习生 → 合法（`3 <= 2 * 2`）；
  - 支持参数化（如 `mentor_capacity=1` 时 1 师带 2 人报硬违规）；
- **实习生/进修生不计有效岗位覆盖**：
  - 标记 `counts_for_coverage=False`（API 中含 `intern`/`trainee`/`实习生`/`进修生` 标签）的人员排在 `A` 班时，**不计入** `T02` 最低/最高在岗人数；
  - 固定例：`T02(A, min=2)`，当班排 1 名正式护士 + 2 名实习生 → 有效覆盖为 `1 < 2`，编译不可行且独立校验报 `T02` 硬违规（短缺 `1` 人）；排 2 名正式护士 + 1 名实习生 → 有效覆盖为 `2 >= 2`，通过。

### AC-03：有效期内的资格与孕哺禁忌（按 `on_date` 生效区间精确判定）
- **区间精确边界固定例**：
  - 某护士 `S01` 登记孕哺/受限区间 `[2026-11-03, 2026-11-05]`（禁排夜班 `N`、高危班 `HR`、大科二值 `T2`）：
    - `2026-11-02`（区间前一日）排 `N` 或 `T2` → **不误伤（0 违规）**；
    - `2026-11-03`（起始日）排 `N`、`HR` 或 `T2` → **硬拦截**；
    - `2026-11-05`（截止日当日）排 `N` 或 `T2` → **硬拦截**；
    - `2026-11-06`（截止日次日，已到期失效）排 `N` 或 `T2` → **不误伤（0 违规）**；
- **独立值班资质**：`independent_duty_check_enabled=True` 时，无独立值班资质人员在生效区间内禁排独立夜班与二值/三值；关闭开关后解除该硬拦截；
- **隐私与 RLS 不绕过**：通过 API 验证 `scheduler_specialist` 保存/校验含孕哺护士排夜班的草稿时仍被服务端硬违规拦截（`publishable=false`），且 `solve_input.problem` 与校验响应中**绝不出现** `pregnancy`/`lactation`/`孕期`/`哺乳期` 等敏感词。

### AC-04：单日工时上限与连续休息（路线 A 对齐）
- **单日工时上限固定例（`daily_work_minutes_max=720`）**：
  - 单日主班 `paid_minutes=720`（含两段组合班合计 `paid_minutes=720`）→ 通过；
  - 单日主班 `paid_minutes=780`（> 720）→ 硬违规（超出 `60` 分钟）；
  - 单日主班 `A`（`paid_minutes=480`）+ 听班 `T2`（`paid_minutes=0`）→ 计 `480 <= 720`，通过（听班不计入在岗工时）；
- **连续休息与听班不充当休息**：
  - 周六仅排备班 `SB`（主班 `ONCALL_ONLY`）+ 周日 `休` → 不计周六为休息日，不满足 `T06(rest_days, min=2)`、不满足 `T07(rest, min_run=2)`、不满足 `T13` 完整双休；
  - 组合班（如 `08:00–12:00` + `16:00–20:00`）与次日早班 `06:30–14:30` 的 `T05.min_rest(11h)` 按末段结束 `20:00` 到次日首段开始 `06:30` 计 `10.5h < 11h` → 硬违规，次日 `07:00` 开始计 `11.0h` → 通过。

### AC-05：48 小时夜班间隔（完整时段轴 + 两侧外部已发布 + 组合班末段）
- **固定例 1（精确到分钟）**：周一 `2026-11-02` 排夜班 `N`（`22:00–周二 08:00`）：
  - 周四 `2026-11-05` 排 `07:59–15:59`（夜班标记，间隔 `47h 59m < 48h`）→ 编译不可行且独立校验报 **硬违规**；
  - 周四 `2026-11-05` 排 `08:00–16:00`（夜班标记，间隔 `48h 00m >= 48h`）→ 编译可行且独立校验 **通过**；
- **固定例 2（周日跨周 — 左侧历史已发布）**：第 1 周周日 `2026-11-01` 已发布夜班 `N`（`22:00–周一 08:00`），求解第 2 周 `2026-11-02..11-08`：
  - 周三 `2026-11-04` `07:59` 开始的夜班（间隔 `47h 59m`）→ 硬违规；`08:00` 开始的夜班（间隔 `48h 00m`）→ 通过；
- **固定例 3（求解窗右侧已发布）**：第 2 周周一 `2026-11-09` 已发布夜班 `N`（`22:00–周二 08:00`），重算/编辑第 1 周 `2026-11-02..11-08`：
  - 周六 `2026-11-07` 排 `12:01–22:01` 夜班（结束于 `11-07 22:01`，距 `11-09 22:00` 为 `47h 59m`）→ 硬违规；`12:00–22:00`（距 `11-09 22:00` 为 `48h 00m`）→ 通过；
- **固定例 4（组合班最后一段结束）**：周一排两段夜班组合班 `N_SPLIT`（`20:00–00:00` + 次日 `04:00–09:00`，`day_offset=1`），其最后一段结束于周二 `09:00`：
  - 周四 `08:59` 开始的夜班（间隔 `47h 59m`）→ 硬违规；周四 `09:00` 开始的夜班（间隔 `48h 00m`）→ 通过。

### AC-06：自然月有效夜班上限（跨月、替换扣重、跨病区、窗后已发布）
- **固定例 1（7→8 通过 / 第 9 个违规）**：某护士 10 月外部有效已发布夜班已有 **7** 个（上限 `8`）：
  - 本次 10 月内再排 **1** 个夜班（合计 `8`）→ 编译可行且独立校验 **通过**；
  - 本次 10 月内再排 **2** 个夜班（合计 `9`）→ 编译不可行且独立校验报 **硬违规（超出 `1`）**；
- **固定例 2（跨月周 `2026-10-28..2026-11-03` 独立余额）**：
  - 10 月外部已有 `7` 个夜班（余额 `1`），11 月外部已有 `1` 个夜班（余额 `7`）；
  - 在 `10-28..10-31` 排 `1` 个夜班（含 `10-31` 跨午夜 `22:00–08:00` 按归属日 `10-31` 计入 10 月）且在 `11-01..11-03` 排 `2` 个夜班 → 10 月合计 `8 <= 8`、11 月合计 `3 <= 8`，**通过**；若 `10-28..10-31` 排 `2` 个夜班 → 10 月 `9 > 8` **硬违规**，绝不串月抵扣；
- **固定例 3（同一安排发布后再改 / 替换扣重）**：
  - 10 月此前已发布 `7` 个夜班，加上当前周已发布的 `1` 个夜班（`assignment_id="A-pub-8"`，合计 `8` 个）；现修改/重算当前周（`replaced_assignment_ids={"A-pub-8"}`），当前周仍排 `1` 个夜班 → 剔除 `A-pub-8` 旧贡献后合计 `7 + 1 = 8 <= 8`，**通过**（绝不重复计为 `9`）；
- **固定例 4（跨病区同人归集）**：
  - 同一护士在 `WARD-A` 已发布 `5` 个 10 月夜班，在兄弟病区 `WARD-B` 已发布 `2` 个 10 月夜班（不同 `source_ward_id`，未在 `replaced_assignment_ids` 中）→ 合计外部 `7` 个，在 `WARD-A` 再排第 `8` 个通过、第 `9` 个硬违规；
- **固定例 5（月内求解窗之后已有发布记录）**：
  - 11 月第 2 周（`11-09..11-15`）已发布 `3` 个夜班，现编辑/重算 11 月第 1 周（`11-02..11-08`，上限 `4` 演示或已有前期+后期合计 `7`）→ 求解器与独立校验均计入窗后 `11-09..11-15` 的已发布夜班，超上限时硬拦截。

### AC-07：编译与独立校验一致性 + API 快照与 S29 治理贯通
- **引擎交叉验证（`test_cross_validation.py` + S30 专项属性测试）**：
  - 性质 1（编译不弱于校验）：随机生成含路线 A 听班、`enforce_segment_overlap`、`T03(ranges)`、`T05(min_shift_interval)`、`T06(day/external_nights)`、`T08(mentor capacity)`、`counts_for_coverage=False` 的小规模问题，求解器输出的任意可行解（主班 + `oncall_assignments`）均 100% 通过 `evaluate_schedule`（0 硬违规且软违规度量逐条相等）；
  - 性质 2（编译不严于校验）：随机或结构化生成通过 `evaluate_schedule` 的完整班表（主班 + 听班）全量固定后，求解器必返回可行且原样还原；
  - **原单班零回归**：既有 `test_cross_validation.py` 全部属性测试与既有引擎测试 100% 通过，旧单班问题 `fingerprint` 字节不变；
- **API 快照与 S29 4 开关 + 5 参数贯通 + 迁移 `0015` 演练**：
  - 真实隔离 PostgreSQL API 集成测试验证：修改 `rule_governance_switch`（含 tenant→dept→ward 继承与病区白名单覆盖）后，`snapshot.build`、`POST .../rosters/validate`、`POST .../rosters`、`POST .../solve-jobs` 均按最新生效开关与参数校验/求解；
  - 验证 `scheduler_specialist` 不绕过孕哺禁排、`head_nurse` 单病区快照正确归集同人跨病区已发布夜班与替换扣重；
  - 验证迁移 `0015` 升级、无损降级 `0015 -> 0014` 及 S23 `upgrade_preflight` / `upgrade_rehearsal` 全链条通过。

### AC-08：52 人 × 14 天开发夹具规模观测
- 在 `engine/src/nsched_engine/benchmarks/procurement.py` 新增 `build_icu52_s30_scale_fixture()`（52 人 × 14 天，覆盖全部 S30 2B 约束，清晰标注 `dev_synthetic_assumption` 与 3A 待定项）；
- 执行标准化观测并落盘 `docs/results/s30-icu52-scale-observation.json`，记录并校验非空字段：
  - `scenario_sha256`、`problem_fingerprint`；
  - `dependencies`（`ortools`、`pydantic`、`python` 版本）；
  - `timing_points_s`（含 `parse_and_validate_s`、`model_compile_s`、`first_feasible_wall_s`、`solver_wall_s`、`independent_check_s`、`end_to_end_wall_s`）；
  - `model_size`（`assignment_variables`、`oncall_variables`、`model_variables_total`、`model_boolean_variables`、`model_integer_variables`、`model_constraints_total`、`template_deltas`）；
  - `status`、`publishable`、`independent_hard_violations`（若可行则必须为 `0`）。

---

## 4. 违规标识与错误契约

| 场景 | 引擎 `rule_id` / `template` 或错误码 | 行为与数据保证 |
|---|---|---|
| 跨午夜或同日时段重叠（主班-主班 / 主班-听班 / 听班-听班 / 历史尾部跨入） | `route_a.overlap`（或 `timeline.overlap`） / `structural` | 编译不可行；独立校验报硬违规；草案 `publishable=false` |
| 同日岗位白名单违规或未开应急排二值+三值 | `route_a.whitelist` / `route_a.emergency_required` / `structural` | 同上 |
| 带教超容量（如 1 师带 3 人） | `<rule.id>` / `T08` | 违规量 `amount = mentee_count - K * mentor_count` |
| 实习生不计覆盖导致人数不足 | `<rule.id>` / `T02` | 仅计 `counts_for_coverage=True` 人员，违规量 `min - valid_count` |
| 生效区间内排入禁止班次（含夜班/高危/二值） | `<rule.id>` / `T03` | 仅 `[start, end]` 内拦截，区外不误伤；快照不含孕哺敏感字样 |
| 单日工时超上限 | `<rule.id>` / `T06`（`window="day"`） | 违规量 `paid_minutes - max`；听班计 `0` |
| 夜班间隔不足（如 47h 59m < 48h） | `<rule.id>` / `T05`（`kind="min_shift_interval"`） | 每对违规夜班 `amount=1`，含窗外两侧已发布夜班 |
| 自然月有效夜班超上限（如第 9 个 > 8） | `<rule.id>` / `T06`（`include_external_published_nights=True`） | 按 `(staff, year, month)` 扣重后求和，违规量 `total - max` |
| `T08` 非 `mentor` 模式传入 `max_mentees_per_mentor`、`T06` 非 `shifts+month` 启用外部夜班计数 | `IssueCode.PARAM_INVALID` / `PARAM_OUT_OF_RANGE` | 阶段二语义校验拒绝，返回精确字段路径 |
| `external_published_nights` 含未知人员或重复 `assignment_id` | `IssueCode.UNKNOWN_STAFF` / `DUPLICATE_CELL` | 阶段二语义校验拒绝 |
