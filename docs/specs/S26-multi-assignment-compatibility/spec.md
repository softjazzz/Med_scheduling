# S26（1B）同日多班兼容性 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已审阅修订（待开工）**：基于本地提交 `6f5031d`、开发计划 1B 及首轮只读审阅四项 P1 修正定稿；已同步约束模型与规格索引 |
| PRD 覆盖 | [PRD V1.3 §17.2、§17.3](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.2、2.4、2.5、3.1–3.5；[约束模型](../../design/constraint-model.md) 3.1、3.4、4、11；[S07](../S07-solve-jobs/spec.md)、[S08](../S08-workbench/spec.md)、[S10](../S10-publish-change/spec.md)、[S14](../S14-ledgers-statistics/spec.md) |
| 前置 | S07、S08、S10、S14 已完成；开工前技术评审决定已选定**路线 A（主班状态保留 T01 + 独立听班安排）** |

## 1. 目标

在**不破坏既有单班周期历史数据、API 回读与 50/100/200 人回归**的前提下，建立支持“单条多时段组合班”与“同一人员同一天多条独立安排（主班、备班、二值、三值）”的统一数据契约、持久化、权限守卫与引擎投影边界：

1. API 与存储层以带稳定标识的安排列表（`assignments[]`）为规范真相，同时提供单班兼容视图（`cells`）；
2. 引擎采用**路线 A**：主班轨道继续保留 `T01 DailyState`（每人每日恰好一个主班状态），备班、二值、三值作为独立可选安排建模；
3. 占位状态 `ONCALL_ONLY` **当且仅当**有听班且无实际主班时成立，严格不匹配 `states={"rest"}` 或 `counts_as_rest_day=true`，防止仅听班日被误判为完整休息日；
4. 明确以**能否相对基准版本无损写回**作为旧 `cells` 写回判据，禁止静默丢弃第二条安排或用今日模板篡改已发布历史版本；
5. 发布路径按完整 `assignments` 计算差异、校验硬规则并核对授权；在 2B 完整校验与 2C 审批流接通前，多班版本仅允许保存草稿，服务端明确拦截发布；
6. 服务归属（`service_scope`）、班种版本与时段均由服务端从受信模板与授权范围解析校验，拒绝客户端伪造无权大科或跨院区归属。

本切片聚焦**数据表达、保存／回读、无损兼容、发布拦截、权限归属与引擎路线 A 骨架**；不实现 1A 跨大科组织权限体系、2B 完整采购约束（带教弱绑定、48 小时跨日夜班间隔、跨月自然月夜班上限）、3A/3B 大科联合求解与 14 天拆两周发布、4A 多班网格 UI 及 4C 呼叫签到台账。

## 2. 产品与架构决定（路线 A）

| 编号 | 决定 | 理由 |
|---|---|---|
| S26-Q1 | **存储与交换格式以 `assignments[]` 为主，`cells` 为兼容投影**。每条独立安排包含：`assignment_id`、`staff`、`date`、`slot`（`primary` / `standby` / `oncall_tier2` / `oncall_tier3`）、`shift_code`、`shift_version`、`service_scope`（`level` + `id`）、`segments[]`、`paid_minutes`、`source`。 | 支撑跨病区/大科/院区服务归属、按发布时班种版本冻结属性（含实际时段与计薪分钟），以及 4C 呼叫事件与 4D 差额更正的精确关联。 |
| S26-Q2 | **服务端解析受信字段与授权边界**。客户端写入时仅指定 `staff`、`date`、`slot`、`shift_code`（及可选的目标 `service_scope`）；`shift_version`、`segments`、`paid_minutes` 由服务端从受信模板解析，且 `service_scope` 必须经过服务端授权校验。**1A 就绪前**，公开 API 仅接受服务端可核实的归属（当前调用方获授权的病区）；跨大科/跨院区样例仅在引擎/领域合成夹具中验证表达能力，公开入口收到无权大科或其他院区归属时直接拒绝（`403 FORBIDDEN_SERVICE_SCOPE`）且不新增班表版本。 | 遵守项目原则 3.5（多租户与组织隔离由服务端保证），防止在 1A 落地前由病区写权限越权排二值/三值。 |
| S26-Q3 | **引擎采用路线 A：主班轨道保留 T01，听班轨道独立建模；占位状态 `ONCALL_ONLY` 充要绑定**。`ONCALL_ONLY` 采用独立状态语义（`state="oncall_only"`，不落入 `states={"rest"}` 或 `states={"work"}`，且 `counts_as_work_day=False`、`counts_as_rest_day=False`、`paid_minutes=0`）。编译与独立校验均强制**双向充要约束**：当日存在任意听班安排时，主班轨道不得取任何 `state="rest"` / `counts_as_rest_day=True` 班种（仅可为工作班或 `ONCALL_ONLY`）；**反之，当日完全没有听班安排时，禁止选出 `ONCALL_ONLY`**。 | 修复 `ShiftSelector(states={"rest"})`（如 T13 完整周末休息）可能将 `state="rest"` 占位误判为休息日的漏洞，同时杜绝无听班日期凭空选择占位状态规避规则。 |
| S26-Q4 | **两段组合班为单条 `primary` 安排，时段与计薪分离**。多时段组合班（如两头班）在 `assignments[]` 中存为 1 条 `slot="primary"`，其 `segments[]` 保留全部不重叠时段（沿用现有 `Segment.day_offset` 表示“该段开始日偏移”的定义），`paid_minutes` 独立保存计薪分钟数。在岗覆盖按条计 1 人次；时段冲突与最小休息读 `segments[]` 实际起止时刻；排班工时（T06 `minutes` / T09）与计薪统计读 `paid_minutes`。 | 符合 PRD §17.2 与现有 `ShiftType.paid_minutes` 模型，避免新格式悄悄改变卡班/组合班的既有工时与报表口径。 |
| S26-Q5 | **旧客户端写回判据：能否相对基准版本无损写回**。不再仅凭“是否多班”放行 `cells` 写回；当基准版本包含以下任一情形时，旧客户端仅提交 `cells` 写回必须被拒绝（`409 LEGACY_CELLS_WRITE_LOSSY`，版本与内容不变）：① 存在任一非 `primary` 安排或同日多条安排；② 存在仅凭班种代码无法无损还原的历史冻结 `shift_version` / `segments` / `paid_minutes`（例如同码班种模板已从 `v1` 升为 `v2`，而基准版本含已发布 `v1` 安排）。对于未发布草稿，同码模板更新按 PRD §17.2 立即作用于草稿；若缺少历史模板依据，严禁拿今天的模板补造历史时段。 | 杜绝旧客户端静默覆盖第二条安排，也防止单条主班（尤其是组合班）在模板版本升级后被旧 `cells` 有损回写。 |
| S26-Q6 | **多班发布边界与变更授权粒度**。发布入口（`domain/publishing.py`）必须按完整 `assignments`（而非 `cells`）计算差异、校验硬规则并核对变更授权；授权与锁定粒度均升级至 `(staff, date, slot)` / `assignment_id`（纯单班兼容旧 `{staff, date}`）。**在 2B 完整采购约束校验与 2C 周审批流接通前，含非 `primary` 安排或同日多条安排的版本仅允许保存草稿，服务端在发布入口一律拦截（`422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`）；填写 `unlock_reason` 不能代替审批或绕过拦截。** | 防止现有发布函数仅比对 `cells` 而漏掉“主班不变、只改二值”或“只获准改主班却同时改二值”的越权变更。 |

## 3. 路线 A 七类样例验证矩阵

以下七类样例覆盖全部已冻结的岗位白名单（PRD §17.2–17.3）及旧单班场景。时段沿用现有 `Segment` 模型：`day_offset` 表示该段开始日相对归属日的偏移（`0` 或 `1`），`end <= start` 表示跨零点在次日 `end` 结束。

| 样例 | 保存结果（`assignments[]`） | 回读结果（`assignments[]` 与 `cells` 投影） | 在岗人数（T02 覆盖） | 工时（T06/T09 与时段分离） | 夜班次数 | 连续休息 / 周休（T06/T13） | 锁定、发布与历史 |
|---|---|---|---|---|---|---|---|
| **1. 旧单班**<br>（如白班 `A` 08:00–16:00，或 `休`） | 1 条 `slot="primary"`，`shift_code="A"`（或 `"休"`），服务端填 `shift_version`、`service_scope=本病区`、`segments`、`paid_minutes`。 | `assignments[]` 返回该 1 条；`cells[s][i]="A"`（或 `"休"`）；纯单班且无版本损失时允许旧 `cells` 写回。 | `A` 计本病区在岗 `+1`；`休` 计 `0`。 | `A` 读 `paid_minutes`（480）；`休` 为 `0`。 | 按 `night` 标识计 `0` 或 `1`。 | `A` 不计；`休`（`state="rest", counts_as_rest_day=true`）计 `1` 天休息日。 | 旧 `{staff, date}` 锁等效锁该 `primary`；发布与历史沿用原单班路径。 |
| **2. 两段组合班**<br>（如 `Z`：`08:00–12:00` + `16:00–20:00`，两段合计 480 分钟，模板 `paid_minutes=420`） | **1 条** `slot="primary"`，`shift_code="Z"`，冻结 `shift_version`、2 段 `segments` 与 `paid_minutes=420`。 | `assignments[]` 返回 1 条（含 2 段 `segments` 与 `paid_minutes=420`）；`cells[s][i]="Z"`。若 `Z` 模板从 `v1` 改为 `v2`，旧客户端仅写 `cells` 时须按无损规则判定（已发布 `v1` 不可被 `v2` 覆盖）。 | 计本病区在岗 `+1`（不按段数计 `2`）。 | **时段冲突/最小休息**读 2 段实际时刻（480 分钟）；**排班工时（T06/T09）与计薪统计**读 `paid_minutes=420`。 | 按班种 `night` 标识计 `0` 或 `1`（不计 `2`）。 | 工作班，不计休息日；T05 最小休息取首段开始与末段结束。 | 按 `assignment_id` / `(staff, date, primary)` 锁定；`history.tail` 记 `"Z"` 及冻结版本引用。 |
| **3. 主班＋备班**<br>（如主班夜班 `N` 22:00–次日 08:00 `day_offset=0` + 备班 `SB` 次日 `08:00–12:00` `day_offset=1`） | **2 条独立安排**：① `slot="primary"`（`N`）；② `slot="standby"`（`SB`），均为本病区。跨日边界：次日 `07:59` 开始报重叠硬违规，`08:00` 开始首尾相接合法。 | `assignments[]` 返回 2 条；`cells[s][i]="N"`；**拒绝旧客户端仅用 `cells` 写回**（`409 LEGACY_CELLS_WRITE_LOSSY`）。 | 主班 `N` 计本病区在岗 `+1`；备班 `SB` 仅计备班覆盖 `+1`，**不计在岗**。 | 仅主班 `N` 计入在岗工时 `paid_minutes`；备班听班本身计 `0`（实际到岗由 4C 事件另计）。 | 主班 `N` 计一值夜班 `+1`；备班独立计备班次数。 | 主班为工作班，不计休息日。 | 两条独立锁定；本切片允许存草稿、拦截发布；主班进 `history.tail`，备班进 `history.oncall_tail`。 |
| **4. 主班＋二值**<br>（主班 `A` 08:00–16:00 本病区 + 二值 `T2` 16:00–次日 08:00 本大科） | **2 条独立安排**：① `slot="primary"`（本病区）；② `slot="oncall_tier2"`（本大科，1A 前仅在合成夹具中放行跨级归属，公开 API 须核实授权）。 | `assignments[]` 返回 2 条；`cells[s][i]="A"`；**拒绝旧客户端仅用 `cells` 写回**。 | 主班 `A` 计本病区在岗 `+1`；二值 `T2` 仅计大科二值覆盖 `+1`，**不计在岗**。 | 仅主班 `A` 计入在岗工时；二值听班本身计 `0`。 | 一值夜班 `0`；二值独立计二值次数，**不混入一值夜班**。 | 主班为工作班，不计休息日。 | 两条独立锁定与授权（只改二值或仅获准改主班却改二值均须被发布守卫捕获）；本切片拦截发布。 |
| **5. 仅备班**<br>（无主班在岗，仅 `SB` 08:00–次日 08:00 本病区待命） | **1 条** `slot="standby"`。引擎主班轨道充要落位 `ONCALL_ONLY`（`state="oncall_only"`）。 | `assignments[]` 返回该 1 条 `standby`；`cells[s][i]=""`；**拒绝旧客户端仅用 `cells` 写回**。 | 病区在岗 `0`；备班覆盖 `+1`。 | 在岗工时 `0`（实际到岗走 4C 事件）。 | 一值夜班 `0`；独立计备班 `+1`。 | **不计入完整休息日**（不匹配 `states={"rest"}` 且 `counts_as_rest_day=false`；周六仅备班＋周日休不满足完整周末）。 | 按 `standby` 的 `assignment_id` 锁定；`history.tail` 记 `ONCALL_ONLY`（不记 `休`），`history.oncall_tail` 记 `SB`。 |
| **6. 备班＋二值**<br>（无主班在岗，`SB` 与 `T2` 时段不重叠） | **2 条独立安排**：`slot="standby"` + `slot="oncall_tier2"`；引擎主班轨道落位 `ONCALL_ONLY`。 | `assignments[]` 返回 2 条；`cells[s][i]=""`；**拒绝旧客户端仅用 `cells` 写回**。 | 病区在岗 `0`；分别计备班 `+1`、二值 `+1`。 | 在岗工时 `0`。 | 一值夜班 `0`；分别计备班 `+1`、二值 `+1`。 | **不计入完整休息日**（`ONCALL_ONLY`）。 | 两条独立锁定；本切片拦截发布；`history.tail` 记 `ONCALL_ONLY`，`history.oncall_tail` 记两条。 |
| **7. 应急二值＋三值**<br>（应急开关开启，`T2` 大科 + `T3` 院区，时段不重叠） | **2 条独立安排**：`slot="oncall_tier2"` + `slot="oncall_tier3"`；校验应急开关开启且时段不重叠；主班轨道落位 `ONCALL_ONLY`。 | `assignments[]` 返回 2 条；`cells[s][i]=""`；**拒绝旧客户端仅用 `cells` 写回**。 | 病区在岗 `0`；分别计二值 `+1`、三值 `+1`。 | 在岗工时 `0`。 | 一值夜班 `0`；分别计二值 `+1`、三值 `+1`。 | **不计入完整休息日**（`ONCALL_ONLY`）。 | 两条独立锁定；本切片拦截发布；`history.tail` 记 `ONCALL_ONLY`，`history.oncall_tail` 记两条。 |

### 3.1 路线 A 表达边界与潜在反例

对照 PRD §17.2–17.3 已冻结的岗位白名单，**路线 A 能够完整表达全部已冻结的合法组合，目前无阻断性反例**。超出现行白名单的两类边界反例登记如下（若 §17.9 补充确认出现，须重新评审路线 A）：

1. **反例 A（同日两条独立在岗主班）**：同一人同日跨两病区各排一条独立在岗主班（两条 `slot="primary"` 且不配置为单一组合班）——路线 A 的单槽位 `primary` 无法直接表达。
2. **反例 B（同日同听班槽位两条独立记录）**：同一人同日拆成两条独立的 `slot="standby"` 记录（而非一条含两段的组合备班）——API 存储层 `assignments[]` 可容纳，但引擎单槽位每格至多 1 个班种的假设需在 §17.9 确认。

## 4. 验收标准与必备可观察失败用例

- **AC-01（多班保存与回读往返）**：公开 API 保存包含同日两条独立安排（主班＋备班、主班＋二值、备班＋二值、应急二值＋三值）的班表版本并回读，各条的 `assignment_id`、`staff`、`date`、`slot`、`shift_code`、`shift_version`、`service_scope`、`segments`、`paid_minutes` 完整一致、顺序确定且不丢条；主班＋备班跨日边界验证 `07:59` 报重叠、`08:00` 首尾相接合法。
- **AC-02（两段组合班往返与时段/计薪分离）**：以两段合计 480 分钟（`08:00–12:00` + `16:00–20:00`）、模板 `paid_minutes=420` 的合成组合班为例，公开 API 保存回读仍为 1 条 `slot="primary"` 且同时保留两段 `segments` 与 `paid_minutes=420`；独立校验与统计断言：在岗覆盖 `+1`、时段冲突/休息读 480 分钟实际时段、排班工时（T06/T09）与计薪统计读 `420` 分钟、夜班次数不重复计数。
- **AC-03（无损写回判据与历史模板保真 — P1 必备红灯）**：
  - 既有纯单班历史版本回读无损，旧 `nsched-problem/v1` 指纹在未启用多班字段时不变；
  - **必备失败用例（单条主班模板升级）**：同码班种模板从 `v1` 升为 `v2` 后，旧客户端仅通过 `cells` 修改另一格并写回；断言：若基准含已发布 `v1` 安排，服务端保留 `v1` 历史时段（或因旧格式无法无损表达而返回 `409 LEGACY_CELLS_WRITE_LOSSY` 拒绝），绝不用今日 `v2` 模板静默篡改或补造历史时段；未发布草稿按 PRD 模板生效规则处理；
  - **必备失败用例（多班旧客户端写回）**：基准版本含非 `primary` 或同日多条安排时，旧客户端仅提交 `cells` 写回返回 `409 LEGACY_CELLS_WRITE_LOSSY`，版本号与内容不变。
- **AC-04（发布差异、授权与多班发布拦截 — P1 必备红灯）**：
  - `domain/publishing.py` 按完整 `assignments` 计算差异、校验硬规则并核对 `(staff, date, slot)` / `assignment_id` 授权；
  - **必备失败用例 1（多班发布拦截）**：在 2B 完整校验与 2C 审批流接通前，含多班或听班的版本可保存草稿，调用发布接口被服务端拦截返回 `422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`，填写 `unlock_reason` 亦不得绕过；
  - **必备失败用例 2（只改二值 & 越权改二值）**：在发布差异与变更授权单元测试/领域接缝中构造“周一主班白班不动、只换同日二值”与“仅获准修改 `(staff, date, primary)` 却同时修改同日 `oncall_tier2`”，两者均必须被检测出变更并拒绝未授权发布（`PUBLISHED_CHANGE_NOT_AUTHORIZED`）。
- **AC-05（`ONCALL_ONLY` 充要语义与不推断休息 — P1 必备红灯）**：
  - 求解器编译与独立校验器 `evaluate_schedule` 分别验证三个固定班表：
    1. **周六仅备班＋周日休息**：不能满足 T13 完整周末休息（即使 T13 按 `states={"rest"}` 选班）；
    2. **周六休息＋周日休息（无听班）**：满足 T13 完整周末休息；
    3. **无听班日期选出 `ONCALL_ONLY`**：求解器不可行且独立校验器报硬违规；
  - 补充含听班安排的小规模随机固定班表交叉验证（延续 `test_cross_validation.py` 方法），断言编译侧与独立校验器在覆盖、工时、休息日与硬违规上 100% 一致。
- **AC-06（服务归属服务端解析与越权拒绝 — P1 必备红灯）**：
  - 公开 API 仅接受服务端可核实授权的 `service_scope`，并由服务端填充 `shift_version`、`segments`、`paid_minutes`；
  - **必备失败用例**：调用方以病区写权限在公开 API 提交指定无权大科或其他院区 `service_scope` 的二值/三值安排，服务端返回 `403 FORBIDDEN_SERVICE_SCOPE`，不新增班表版本、不写入脏数据。
- **AC-07（锁定粒度与 7 条旧路径兼容护栏）**：
  - 锁定支持 `assignment_id` / `(staff, date, slot)` 并向下兼容 `{staff, date}`；
  - 节假日、锁定、差异（`diff`）、缺岗修复、换班、导入导出、台账 7 条旧路径各至少 1 条回归用例验证：单班行为不退化，遇多班数据时无损处理或显式报错，绝不静默丢班。

## 5. 错误与状态合同

| 场景 | HTTP 状态 / 引擎结果 | 错误码 / 行为 | 数据保证 |
|---|---|---|---|
| 旧客户端用 `cells` 写回无法相对基准无损还原的版本（含多班/听班/模板版本差异） | `409 Conflict` | `LEGACY_CELLS_WRITE_LOSSY` | 不建新版本，不改 `roster_version` |
| 客户端提交无权大科或其他院区的 `service_scope` | `403 Forbidden` | `FORBIDDEN_SERVICE_SCOPE` | 不建新版本，不写入 |
| 在 2B/2C 就绪前尝试发布含多班或听班的版本 | `422 Unprocessable Entity` | `PUBLISH_MULTI_ASSIGNMENT_NOT_READY` | 草稿保留，已发布版本不变，`unlock_reason` 不可绕过 |
| 修改已发布听班但变更授权仅覆盖主班（或未授权） | `422 Unprocessable Entity` | `PUBLISHED_CHANGE_NOT_AUTHORIZED` | 拒绝发布 |
| 同一请求同时提交不自洽的 `cells` 与 `assignments` | `422 Unprocessable Entity` | `ROSTER_PAYLOAD_CONFLICT` | 拒绝写入 |
| `assignments` 中存在未知 `slot`/`shift_code`、越界日期或缺少历史模板依据 | `422 Unprocessable Entity` | `ASSIGNMENT_INVALID` | 返回字段路径，不补造历史模板 |
| 同人同日时段重叠（含跨日 `07:59` 重叠）或未开应急排二值＋三值 | `201` 草案（`publishable=false`）或独立校验硬违规 | 独立校验报告硬违规 | 不可发布（原则 2.5） |
| 无听班日选出 `ONCALL_ONLY` 占位 | 独立校验硬违规 / 编译不可行 | 硬规则违规 | 禁止凭空占位 |
