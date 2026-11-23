# S26（1B）同日多班兼容性 — 实施计划

引用：[系统架构](../../design/architecture.md)、[约束模型](../../design/constraint-model.md) 3.1 / 3.4 / 4 / 11、[院方采购场景开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 1B 与开工前技术评审决定第 1 条。本文只写本切片增量。

## 1. 全局设计同步（已完成于本轮规格提交）

已在 [约束模型](../../design/constraint-model.md) 第 11 节补充路线 A 增量设计：

- 主班轨道保留 `T01 DailyState`，听班（`standby` / `oncall_tier2` / `oncall_tier3`）独立建模；
- 明确 `ONCALL_ONLY` 独立状态（`state="oncall_only"`，不匹配 `states={"rest"}` / `states={"work"}`）及其与听班存在的**双向充要约束**；
- 明确 `nsched-problem/v1` 未启用听班字段时 canonical form 与历史指纹不变。

## 2. 数据库与存储层增量（`api/`）

新增 Alembic 迁移（不改旧迁移、不改写历史 `roster_version` 行，遵守原则 3.3）：

- `roster_version` 新增：
  - `assignments JSONB`（可空；历史单班行保持 `NULL`，回读时按 `cells` 与原快照 `solve_input.problem` 中的班种定义确定性投影；缺少历史模板依据时不得用当前模板补造）；
  - `has_multi_assignments BOOLEAN NOT NULL DEFAULT false`（辅助索引/快速判定，但不作为唯一无损判据）。
- `locks` JSONB 向下兼容旧 `{"staff", "date"}`，新增可选 `assignment_id` 与 `slot`。
- `change_authorization` JSONB 向下兼容旧 `cells`，扩展 `assignments` 授权项（按 `assignment_id` 或 `(staff, date, slot)` 匹配）。
- 同步将 S23 只读升级预检（`upgrade_preflight.py`）与合成恢复演练（`tools/dev/upgrade_rehearsal.py`）的 schema head 从 `0011` 推进至 `0012`（`before-resume` 阻断 `0011` 以防缺列恢复，演练补齐 `0012->0011` 有状态降级拒绝）；`test_ai_send_migration.py` 显式钉到 `0011` 保留 S19 降级守卫测试。

## 3. 领域层、权限归属与公开 API 增量（`api/src/nsched_api/`）

### 3.1 `domain/rosters.py`

- 保留 `cells_to_roster` / `roster_to_cells` 供单班兼容投影使用。
- 新增规范化与无损判定函数：
  - `resolve_assignments(conn, scope, ward_id, raw_assignments, shift_types)`：**由服务端解析** `shift_version`、`segments`、`paid_minutes`，并核验 `service_scope` 是否落在当前调用方获授权范围（1A 就绪前仅允许当前 `scope.ward_id`；越权大科或跨院区立即抛出 `403 FORBIDDEN_SERVICE_SCOPE`）；
  - `is_legacy_cells_write_lossless(base_version_row, base_problem, current_shift_types, incoming_cells) -> tuple[bool, str | None]`：综合检查基准版本是否含非 `primary` / 同日多条安排，以及基准版本（特别是已发布版本）的班种版本/时段是否会被旧 `cells` 写回静默篡改；只要存在任一有损情形即返回 `False`，由路由层抛出 `409 LEGACY_CELLS_WRITE_LOSSY`；
  - `project_primary_cells(assignments, dates, staff_codes)`：生成兼容 `cells` 视图（无主班日投影 `""`）。

### 3.2 `routes/rosters.py`

- `ManualVersion` 与 `Validate` 支持 `assignments` 与 `cells`（二选一；同时提供时须投影自洽，否则 `422 ROSTER_PAYLOAD_CONFLICT`）。
- `save_manual_version`：
  1. 校验 `expected_version` CAS；
  2. 若仅提交 `cells`，先执行 `is_legacy_cells_write_lossless`，不无损则直接返回 `409 LEGACY_CELLS_WRITE_LOSSY`；
  3. 若提交 `assignments`，先执行 `resolve_assignments` 完成服务端模板解析与 `service_scope` 授权核验；
  4. 已发布版本解锁检测（`unlocked_assignments`）按完整 `assignments` 对比（覆盖主班与听班的增删改），并写入 `change_authorization.assignments`。
- `GET .../rosters/{version}` 返回 `assignments`、`has_multi_assignments` 及既有 `cells` / `cell_sources` / `locks`。

### 3.3 `domain/publishing.py`（发布守卫与多班发布时机）

- `changes_between_assignments(before_assignments, after_assignments)`：按 `(staff, date, slot)` / `assignment_id` 与冻结属性计算完整差异，彻底消除“主班未动、只改二值导致 `cells` 差异为空”的漏检。
- `check_change_authorization`：核对每条变更的 `(staff, date, slot)` / `assignment_id` 是否均在授权集合内，拦截“只获准改主班却同时改二值”。
- **多班草稿何时允许发布**：
  - **本切片（1B）阶段**：多班或含听班的版本**可保存草稿、可做即时校验**；但在 `domain/publishing.py::publish` 入口，只要目标版本或上一发布版本含非 `primary` 安排或同日多条安排，一律拦截返回 `422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`（填写 `unlock_reason` 不能代替审批或绕过该拦截）。
  - **放开条件**：待 **2B（完整日期与岗位约束校验）** 与 **2C（周审批状态机）** 全部落地并经公开入口验收后，方在 2C 切片中按审批状态放开多班发布。

### 3.4 7 条旧路径兼容护栏

逐项检查并补回归测试（单班无退化，多班无损或显式拒绝）：节假日、锁定、差异（`diff`）、缺岗修复、换班、导入导出、台账。

## 4. 引擎与独立校验器增量（`engine/src/nsched_engine/`）

- **`problem/models.py` & `selectors.py`**：
  - `State` 扩展内部占位态 `"oncall_only"`（仅由启用听班的模型内部使用，不匹配 `states={"rest"}`、`states={"work"}` 或 `states={"leave"}`）；
  - `ShiftType` 新增可选 `slot: Literal["primary", "standby", "oncall_tier2", "oncall_tier3"] = "primary"`（为 `"primary"` 时不进 canonical JSON，保持历史 `nsched-problem/v1` 指纹不变）；
  - `ScheduleProblem` 新增可选 `oncall_fixed`、`history.oncall_tail`、`emergency_allow_tier2_tier3: bool = False`。
- **`compile/model_builder.py`**：
  - 主班轨道保留 `T01`；启用听班时加入 `ONCALL_ONLY` 并强制双向充要约束：
    - `has_any_oncall[s, d] == 1` ⇒ 禁止主班选任何 `state == "rest"` 或 `counts_as_rest_day == True` 班种；
    - `has_any_oncall[s, d] == 0` ⇒ `x[s, d, ONCALL_ONLY] == 0`。
  - 编译同人同日独立安排的绝对时刻不重叠约束（含跨日 `day_offset` 边界：`07:59` 冲突、`08:00` 首尾相接合法）及未开应急开关时禁止二值＋三值。
- **`check/checker.py`**：
  - 独立实现 `evaluate_schedule(problem, primary_roster, oncall_assignments=())`（原 `evaluate(problem, roster)` 签名不变），不复用编译器布尔变量；
  - 独立校验：七类样例、组合班 `segments`（480m）与 `paid_minutes`（420m）分离计算、`ONCALL_ONLY` 双向充要约束、T13 完整周末三固定班表，以及含听班的随机固定班表交叉验证。

## 5. 前端类型与防误写守卫（`web/`）

- 更新 `web/src/api/types.ts` 增加 `Assignment` 与 `has_multi_assignments`；
- 工作台在 4A 多班网格落地前，检测到 `has_multi_assignments === true` 时禁用旧 `cells` 保存按钮并提示只读。

## 6. 实施顺序与受控提交

1. **规格定稿提交（本轮）**：修订三件套 + 同步 `constraint-model.md` 与 `specs/README.md`，走 `--mode docs` 受控提交。
2. **T1（API 往返 + 无损判据 + 归属授权）**：先跑 `test_multi_assignment_roundtrip.py` 红灯，再做迁移与 API 实现。
3. **T2（发布差异/授权 + 多班发布拦截）**：先跑 `test_multi_assignment_publishing_guard.py` 红灯，再改 `publishing.py`。
4. **T3（引擎路线 A + `ONCALL_ONLY` 充要语义 + 随机交叉验证）**：先跑 `test_multi_assignment_route_a.py` 红灯，再改引擎与独立校验器。
5. **T4（锁定 + 7 条旧路径护栏 + 前端类型保护 + 全量收口）**。
