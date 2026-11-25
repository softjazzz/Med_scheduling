# S29（2A）护理部锁定模板、冬夏基准、规则开关授权与护理规则芯片 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已修订（待复核）**：基于基线 `8f6d933`（阶段一 1A+1B+1C 全量收口）、采购开发计划 2A 与 SaaS 融合蓝图 2A 增量起草，并已逐项吸收第 1 轮只读安全与架构审计（#33）全部 3 P1 / 5 P2 / 2 P3 |
| PRD 覆盖 | [PRD V1.3 §17.1、§17.2、§17.4、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.2、2.4、3.1、3.3–3.6；[系统架构](../../design/architecture.md) 3、4、7；[SaaS 融合蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md) 四.4、六；[S13](../S13-rule-editor/spec.md)、[S15](../S15-shift-editor/spec.md)、[S23](../S23-upgrade-preflight-recovery/spec.md)、[S26](../S26-multi-assignment-compatibility/spec.md)、[S27](../S27-org-staff-authorization/spec.md) |
| 前置 | S26（1B 同日多班路线 A）、S27（1A 三层组织与 24 表双层 RLS）、S28（1C 合成基准与双线演示种子包）已完成 |

## 1. 目标与边界

在不破坏既有单病区班种/规则配置、S03/S13/S15/S21/S23/S25/S26/S27/S28 回归契约的前提下，交付阶段二 `2A 模板与规则配置` 及融合蓝图 2A 前端增量的完整闭环：

1. **护理部锁定班种模板与冬夏时段基准（迁移 `0014`）**：
   - 新增租户级 `hospital_shift_template`（护理部维护、版本递增、双层 RLS、同租户复合外键）；
   - 锁定字段覆盖常规/冬季时段（`segments`）、夏季时段基准（`summer_segments`）及冬夏切换参数（`winter_summer_schedule`）、夜班标识（`is_night`）、夜班费标记（`night_allowance_eligible`）、加班标记（`overtime_eligible`）、标准工时（`paid_minutes`）、绩效标记（`perf_eligible`，休假/公休/外出培训强制 `false`）与绩效分组（`perf_group`）；
   - 扩展病区侧 `shift_type`，建立病区锁定守卫（模板衍生班种仅允许病区改 `display_name`/`color`/`note`/`sort_order`，越权改锁定字段返 `403 TEMPLATE_FIELD_LOCKED`），同时保留病区自由创建/编辑私有班种（`template_id IS NULL`）的能力；
   - 护理部同步模板至关联病区采用迁移 `0014` 内受控 `SECURITY DEFINER` 函数，不破坏 S27 `nursing_dept` 默认 `write_ward_ids='{}'` 的最小权限隔离；同步后对受影响病区复跑 `ensure_rules_still_valid`（冲突返 `409 RULES_WOULD_BREAK` 并原子回滚）；
   - 严守模板更新生效边界：模板更新同步后，未发布草稿重校验、手工保存冻结与新求解快照统一按排班周期起始日解析冬/夏时段并立即生效；已发布历史班表与历史统计**绝不被新模板篡改**。
2. **硬规则开关治理与固定软目标优先顺序**：
   - 新增 `rule_governance_switch`（迁移 `0014` + 双层 RLS + 同租户复合外键），支持按 `tenant`/`campus`/`department`/`ward` 分层配置、确定性向下继承解析与审计留痕（`audit_event`）；
   - 覆盖 4 项硬规则开关（孕哺禁排、独立值班资质校验、大科负荷均衡、应急二值+三值）与 5 项核心治理参数（夜班间隔、自然月夜班上限、单日工时上限、连续夜班上限、带教容量）；
   - 严格按角色与组织范围授权（仅 `nursing_dept` 可写全院/院区/大科级及下放白名单，`head_nurse` 仅可查看或修改本病区获准非锁定项），并落实 `nurse` 严格脱敏边界；
   - 提供只读「固定软目标优先顺序」元数据（`1. 大科内各病区负荷均衡 → 2. 跨周期公平 → 3. 个人意愿满足`），前端只读展示，**不开放改序控件**。
3. **S23 升级预检与演练同步**：
   - 将 `upgrade_preflight.py` 与 `upgrade_rehearsal.py` 的 `HEAD_REVISION` 推进至 `0014`，同步 `upgraded_to_0014` / 备份还原断言，新增有状态 `0014 -> 0013` 降级拒绝并修正 `rehearsal_down_0013` 先降级至 `0013` 再验拒绝的链路。
4. **前端工作台升级（`ShiftTypes.tsx` + `Rules.tsx` + `RuleEditor.tsx`）**：
   - `ShiftTypes.tsx` 区分护理部锁定模板班种（锁徽标 + 锁定字段只读）与病区私有班种，展示绩效属性/分组（对 `nurse` 隐藏脱敏）与冬夏时段基准（夏季时段控件使用独立可访问标签，避免与既有 E2E 选择器冲突）；
   - `Rules.tsx` 与 `RuleEditor.tsx` 落地 **12 个填空式护理规则预设芯片**、**4 元组班序衔接禁令器**（编译为既有严格 `T05.forbid` / `T05.sequence`）、只读固定软目标顺序提示条与硬规则治理开关面板（编辑权独立于 `session.canWrite`，支持 `nursing_dept`），保持 390px 窄屏 0 溢出与既有 E2E 零退化。

**不在本切片范围**：2B 引擎层 48h 连续夜班间隔/月度夜班上限/带教容量/孕哺硬约束的求解器编译与独立校验（本切片先固化治理开关与参数配置契约，2B 直接读取本切片的有效治理配置参与编译与校验）、2C 周审批状态机、3A/3B 大科联合求解与 14 天拆两周发布、4D 夜班费与调休核算公式。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S29-Q1 | **护理部模板独立建表 `hospital_shift_template`，病区 `shift_type` 通过可空 `(tenant_id, template_id)` 关联并冗余保存最新同步的锁定字段**。病区既有班种与所有历史测试行保持 `template_id IS NULL`，既有 `shift_out` 字段零破坏，仅追加新字段（且对 `nurse` 剥离薪酬/绩效敏感字段）。 | 既保证 `shift_type` 在引擎快照、校验与既有路由中零联表退化，又能清晰区分「护理部模板班种」与「病区私有班种」，并在数据库层通过复合外键杜绝跨租户挂载模板。 |
| S29-Q2 | **冬夏时段基准解析统一归属服务端 `domain/config.py::effective_shift_segments(row, on_date)`，贯通 `domain/snapshot.py`、`domain/rosters.py` 与 `routes/rosters.py`**。`winter_summer_schedule` 结构为 `{"enabled": bool, "summer_start_mmdd": "MM-DD", "summer_end_mmdd": "MM-DD"}`，服务端校验 `MM-DD` 合法日历日期（拒 `"13-45"` / `"02-30"`）且 `enabled=true` 时强制 `summer_segments` 非空（否则 `422 VALIDATION_FAILED`）。当 `enabled=true` 且 `summer_segments` 非空且周期起始日（`period.start_date`）落入夏季区间时，求解快照、未发布草稿重校验与手工保存冻结（`assignments_from_cells` / `resolve_assignments` / `check_legacy_cells_write_lossless`）全部采用 `summer_segments`，否则采用常规/冬季 `segments`。 | 遵守原则 3.1「服务端为准」，消除夏季周期中 `solve_input.problem` 与 `roster_version.assignments` 时段分裂的隐患（P2-1）；老数据 `summer_segments IS NULL` 时行为与既有完全等价。 |
| S29-Q3 | **绩效底线强约束（PRD §17.2）由服务端统一拦截**：凡 `state IN ('rest', 'leave')` 或 `tags` 包含任一非出勤标签（`off`、`leave`、`training`、`public_holiday`）的模板或病区班种，`perf_eligible` 必须为 `false`；创建时未显式传入则自动默认 `false`，显式传入 `true` 一律返回 `422 VALIDATION_FAILED`（`path: "perf_eligible"`）。 | 确保休假、公休、外出培训在模板层与病区私有班种层都绝不会被误计入绩效，消除上游口径污染。 |
| S29-Q4 | **模板更新同步采用受控 `SECURITY DEFINER` 函数 + 规则完整性复核 + 历史冻结边界（P1-1 / P2-4 / PRD §17.2 / S26-Q5）**：因 S27 中 `nursing_dept` 默认 `write_ward_ids = '{}'`，迁移 `0014` 新增 `sync_hospital_shift_template_to_wards(p_template_id, p_ward_ids)`（`SECURITY DEFINER`、`SET search_path = public`、`REVOKE ALL FROM PUBLIC; GRANT EXECUTE TO nsched_app`），函数内强制校验 `app_current_tenant()` 与 `app_actor_user_id()` 对应活跃 `nursing_dept`，仅同步模板关联病区的锁定字段并递增 `shift_type.version`、`template_version` 与 `ward.config_version`（保留病区自定义 `display_name`/`color`/`note`/`sort_order`，绝不向 `nursing_dept` 开放病区私有班种或 `ward` 全列写权）。同步后同一事务内对所有受影响病区复跑 `ensure_rules_still_valid`（冲突返 `409 RULES_WOULD_BREAK` 并原子回滚）。未发布草稿因 `config_version` 递增即刻生效；已发布历史因 `roster_version.assignments` 与 `solve_input.problem` 冻结发布时定义，绝不受新模板影响。 | 彻底解决 `nursing_dept` 同步写 `shift_type`/`ward` 触发 S27 RLS `InsufficientPrivilege`（500）的问题，同时防止模板改 `state`/`tags` 导致既有病区规则静默失效，并严守原则 3.3 历史不可变。 |
| S29-Q5 | **病区对模板班种的编辑与停用守卫**：当 `shift_type.template_id IS NOT NULL` 时，`PATCH /wards/{ward_id}/shift-types/{shift_id}` 仅放行 `display_name`、`color`、`note`、`sort_order` 四个字段；请求体中出现任一锁定字段（即使传值与现值相同，只要客户端显式提交）即返回 **`403 TEMPLATE_FIELD_LOCKED`**，并在 `errors` 中列出全部被锁字段。病区侧 `POST .../archive` 对模板班种同样返回 **`403 TEMPLATE_FIELD_LOCKED`**（须由护理部归档模板或解除同步）。 | 防止前端或第三方客户端悄悄覆盖护理部标准工时/夜班/绩效定义，错误语义明确可测。 |
| S29-Q6 | **硬规则治理开关采用四层稀疏覆写 + 确定性继承 + `nurse` 严格脱敏（P1-2 / P2-3）**：`rule_governance_switch` 按 `(tenant_id, scope_level, scope_id)` 存储稀疏配置（列可空表示继承上级），解析顺序为 `平台默认 → tenant → campus（先按 sorted(非主院区 campus_ids) 依次合并，最后叠加 department.campus_id 确保主院区确定性优先）→ department → ward`。3 项硬安全开关（`pregnancy_prohibition_enabled`、`independent_duty_check_enabled`、`emergency_tier2_tier3_enabled`）**永远不可下放给病区修改**；仅 `ward_overridable_keys` 白名单内的非锁定参数允许 `head_nurse` 在本病区范围内微调。对 `nurse` 角色：`GET /wards/{ward_id}/shift-types` 剥离 `night_allowance_eligible`/`overtime_eligible`/`perf_eligible`/`perf_group`（保留 `paid_minutes` 兼容既有 `ShiftTypes.tsx`）；`GET /hospital-shift-templates` 与 `GET /rule-governance/scopes/{scope_level}/{scope_id}` 统一返 `403 ROLE_FORBIDDEN`；`GET /wards/{ward_id}/rule-governance` 仅返 `effective`（键值映射）与 `soft_objective_order`（隐藏 `ward_overridable_keys`、`ward_record_version` 与继承链细节）。 | 兼顾 PRD §17.4 范围治理、§17.5 护士脱敏铁律与多院区病区合并确定性。 |
| S29-Q7 | **12 个护理规则预设芯片与 4 元组班序衔接禁令器 100% 编译为既有严格类型 `RuleEntry`**。前端不发明任何新的引擎 `template`；所有预设芯片与班序禁令器仅做护理语言填空预填，最终均经 `POST /wards/{ward_id}/rule-set/validate` 与 `PUT /wards/{ward_id}/rule-set` 落库，引擎与独立校验器零语义分叉（芯片 #6 `basis="rest_days"` 不传 `shifts`，芯片 #10 `T08` 必填 `meta.reason`）。 | 严守原则 3.1 与 3.2，保证所有通过芯片和禁令器创建的规则均可立即参与求解、独立校验与护理语言解释。 |
| S29-Q8 | **S23 升至 `0014`，降级守卫仅阻断真实 2A 数据，演练链路同步修正（P1-3）**。`0014 -> 0013` 降级在固定锁序下仅于存在 `hospital_shift_template` 行、`rule_governance_switch` 行，或 `shift_type` 任一 2A 扩展列被写入非默认值时拒绝降级；`upgrade_rehearsal.py` 同步 `upgraded_to_0014` 与备份还原断言，新增 `rehearsal_down_0014` 并在 `rehearsal_down_0013` 中先执行 `downgrade(db, "0013")` 再验证 `0013 -> 0012` 拒绝。 | 延续 S27-Q8 契约，保障 S23 全链条升级/备份还原/降级演练零阻断且生产有数据库绝不静默丢列。 |

---

## 3. 数据模型与 RLS 合同（迁移 `0014`）

### 3.1 新增表 `hospital_shift_template`（护理部锁定模板）

```sql
CREATE TABLE hospital_shift_template (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    code text NOT NULL,
    display_name text NOT NULL,
    color text NOT NULL DEFAULT '#4096ff',
    state text NOT NULL CHECK (state IN ('work', 'rest', 'leave')),
    segments jsonb NOT NULL DEFAULT '[]'::jsonb,
    summer_segments jsonb,
    winter_summer_schedule jsonb,
    paid_minutes integer NOT NULL DEFAULT 0 CHECK (paid_minutes >= 0 AND paid_minutes <= 1440),
    tags text[] NOT NULL DEFAULT '{}'::text[],
    counts_as_rest_day boolean,
    counts_as_work_day boolean,
    is_night boolean NOT NULL DEFAULT false,
    night_allowance_eligible boolean NOT NULL DEFAULT false,
    overtime_eligible boolean NOT NULL DEFAULT false,
    perf_eligible boolean NOT NULL DEFAULT true,
    perf_group text,
    note text,
    sort_order integer NOT NULL DEFAULT 0,
    version integer NOT NULL DEFAULT 1,
    archived_at timestamptz,
    created_by uuid,
    updated_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, code),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)
);
```

### 3.2 扩展表 `shift_type`（病区班种，老数据零破坏）

在既有 `shift_type` 表追加以下列（全部可空或带安全默认值）：

- `template_id uuid`（复合外键 `FOREIGN KEY (tenant_id, template_id) REFERENCES hospital_shift_template (tenant_id, id)`）
- `template_version integer`
- `note text`
- `summer_segments jsonb`
- `winter_summer_schedule jsonb`
- `is_night boolean NOT NULL DEFAULT false`
- `night_allowance_eligible boolean NOT NULL DEFAULT false`
- `overtime_eligible boolean NOT NULL DEFAULT false`
- `perf_eligible boolean NOT NULL DEFAULT true`
- `perf_group text`
- 索引：`CREATE INDEX shift_type_template_idx ON shift_type (tenant_id, template_id) WHERE template_id IS NOT NULL`

> **锁定字段清单（`LOCKED_TEMPLATE_FIELDS`）**：
> `state`, `segments`, `summer_segments`, `winter_summer_schedule`, `paid_minutes`, `tags`, `site`, `counts_as_rest_day`, `counts_as_work_day`, `is_night`, `night_allowance_eligible`, `overtime_eligible`, `perf_eligible`, `perf_group`。
>
> **病区可改字段清单（`WARD_EDITABLE_TEMPLATE_FIELDS`）**：
> `display_name`, `color`, `note`, `sort_order`。

### 3.3 新增表 `rule_governance_switch`（硬规则开关与核心参数治理）

```sql
CREATE TABLE rule_governance_switch (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward')),
    scope_id uuid NOT NULL,
    pregnancy_prohibition_enabled boolean,
    independent_duty_check_enabled boolean,
    department_load_balance_enabled boolean,
    emergency_tier2_tier3_enabled boolean,
    night_interval_hours integer CHECK (night_interval_hours IS NULL OR night_interval_hours BETWEEN 12 AND 96),
    monthly_night_max integer CHECK (monthly_night_max IS NULL OR monthly_night_max BETWEEN 1 AND 31),
    daily_work_minutes_max integer CHECK (daily_work_minutes_max IS NULL OR daily_work_minutes_max BETWEEN 240 AND 1440),
    consecutive_night_max integer CHECK (consecutive_night_max IS NULL OR consecutive_night_max BETWEEN 1 AND 7),
    mentor_capacity integer CHECK (mentor_capacity IS NULL OR mentor_capacity BETWEEN 1 AND 5),
    ward_overridable_keys text[] NOT NULL DEFAULT '{}'::text[],
    version integer NOT NULL DEFAULT 1,
    updated_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, scope_level, scope_id),
    FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)
);
```

### 3.4 PostgreSQL RLS 策略与受控 `SECURITY DEFINER` 函数（迁移 `0014` 增量）

| 对象 | 授权（`nsched_app`） | `SELECT` 策略 | `INSERT` / `UPDATE` 策略（`UPDATE` 同时声明 `USING` 与 `WITH CHECK`） |
|---|---|---|---|
| `hospital_shift_template` | `SELECT, INSERT, UPDATE`（无 `DELETE`） | `tenant_id = app_current_tenant()` | `tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept'` |
| `rule_governance_switch` | `SELECT, INSERT, UPDATE`（无 `DELETE`） | `tenant_id = app_current_tenant()` 且满足范围可见：`app_actor_role() = 'nursing_dept'` 或 `scope_level = 'tenant'` 或（`scope_level = 'campus' AND scope_id = ANY(app_read_campus_ids())`）或（`scope_level = 'department' AND scope_id = ANY(app_read_department_ids())`）或（`scope_level = 'ward' AND scope_id = ANY(app_read_ward_ids())`） | `tenant_id = app_current_tenant()` 且（`app_actor_role() = 'nursing_dept'` 或（`app_actor_role() = 'head_nurse' AND scope_level = 'ward' AND scope_id = ANY(app_write_ward_ids())`）） |
| `sync_hospital_shift_template_to_wards(p_template_id uuid, p_ward_ids uuid[] DEFAULT NULL)` | `REVOKE ALL FROM PUBLIC; GRANT EXECUTE TO nsched_app` | `SECURITY DEFINER SET search_path = public`：强制校验 `app_current_tenant()` 与 `app_actor_user_id()` 为同租户活跃 `nursing_dept`，绝不信任调用方传入租户/身份参数 | 仅允许按模板创建/更新模板关联 `shift_type` 锁定字段并递增对应 `ward.config_version`，遇同 `code` 私有班种（`template_id IS NULL`）以定制错误码阻断，绝不赋予 `nursing_dept` 病区私有班种或 `ward` 全列写权 |

> **Fail-Closed 铁律**：未注入 `app.tenant_id` 或 `app.actor_role` 时，`SELECT` 返 0 行，`INSERT`/`UPDATE` 及受控同步函数一律被拒绝。

---

## 4. API 契约

所有写接口均强制要求 `Idempotency-Key`、`expected_version`（更新时冲突返 `409 VERSION_CONFLICT`），返回结构化错误并记录 `audit_event`。

### 4.1 护理部锁定班种模板接口（租户级）

| 方法与路径 | 权限 | 行为与核心契约 |
|---|---|---|
| `GET /hospital-shift-templates` | 租户内非 `nurse` 角色（`nurse` 一律返 `403 ROLE_FORBIDDEN`） | 列出本租户护理部班种模板（支持 `?include_archived=true`），按 `sort_order, code` 排序 |
| `POST /hospital-shift-templates` | 仅 `nursing_dept`（否则 `403 ROLE_FORBIDDEN`） | 创建锁定模板；复跑引擎 `check_with_engine`（同时校验 `segments` 与非空 `summer_segments`）、`winter_summer_schedule` 日期合法性校验及 `perf_eligible` 休假/公休/培训底线；审计 `hospital_shift_template.create` |
| `PATCH /hospital-shift-templates/{template_id}` | 仅 `nursing_dept` | 乐观并发更新模板（`expected_version`）；支持可选参数 `sync_wards: bool = true`，为 `true` 时在同一事务内调用 `sync_hospital_shift_template_to_wards(template_id, NULL)` 将锁定字段同步至所有已关联病区的 `shift_type`（保留病区 `display_name`/`color`/`note`/`sort_order`），随后对所有受影响病区复跑 `ensure_rules_still_valid`（任一病区规则冲突则返 `409 RULES_WOULD_BREAK` 并整体回滚）；审计 `hospital_shift_template.update` |
| `POST /hospital-shift-templates/{template_id}/sync` | 仅 `nursing_dept` | 调用 `sync_hospital_shift_template_to_wards(template_id, ward_ids)` 将指定模板同步到指定 `ward_ids`（省略则同步到已关联全部病区；若目标病区尚无该模板班种则按模板创建，若已有同 `code` 私有班种则返回 `409 SHIFT_CODE_CONFLICT` 绝不静默覆盖）；对受影响病区复跑 `ensure_rules_still_valid`（冲突返 `409 RULES_WOULD_BREAK` 并回滚）；返回 `{synced_ward_ids, created_count, updated_count}`；审计 `hospital_shift_template.sync` |
| `POST /hospital-shift-templates/{template_id}/archive` | 仅 `nursing_dept` | 归档模板（`expected_version`）；审计 `hospital_shift_template.archive` |

### 4.2 病区班种接口扩展（向后兼容 + `nurse` 脱敏）

- `GET /wards/{ward_id}/shift-types`、`POST /wards/{ward_id}/shift-types`、`PATCH /wards/{ward_id}/shift-types/{shift_id}`、`POST /wards/{ward_id}/shift-types/{shift_id}/archive`：
  - **管理/专员视角 `shift_out`**：保留全部既有字段，追加：`template_id`、`template_version`、`locked_fields`（模板班种返回完整锁定字段名数组，私有班种返回 `[]`）、`note`、`summer_segments`、`winter_summer_schedule`、`is_night`、`night_allowance_eligible`、`overtime_eligible`、`perf_eligible`、`perf_group`；
  - **`nurse` 视角脱敏（P1-2）**：`GET /wards/{ward_id}/shift-types` 对 `nurse` **剥离** `night_allowance_eligible`、`overtime_eligible`、`perf_eligible`、`perf_group`（保留 `paid_minutes` 以兼容既有 `ShiftTypes.tsx` 渲染，不泄露夜班费/加班/绩效核算标记）；
  - `POST /wards/{ward_id}/shift-types` 创建病区私有班种（`template_id` 恒为 `NULL`，拒绝客户端传入 `template_id`）；新列均可选且有安全默认值，既有客户端不传新列仍 `201`；
  - `PATCH /wards/{ward_id}/shift-types/{shift_id}`：若该行 `template_id IS NOT NULL`，检测到请求体包含任一 `LOCKED_TEMPLATE_FIELDS` 时直接返回 **`403 TEMPLATE_FIELD_LOCKED`**（`errors` 列出所有被锁字段名），不递增版本、不改库；仅改 `display_name`/`color`/`note`/`sort_order` 时正常更新；
  - `POST /wards/{ward_id}/shift-types/{shift_id}/archive`：若该行 `template_id IS NOT NULL`，返 **`403 TEMPLATE_FIELD_LOCKED`**。

### 4.3 硬规则开关治理与固定软目标顺序接口

| 方法与路径 | 权限 | 行为与核心契约 |
|---|---|---|
| `GET /rule-governance/soft-objective-order` | 任意已认证用户 | 返回只读固定软目标顺序：`[{"rank": 1, "key": "department_load_balance", "label": "大科内各病区负荷均衡"}, {"rank": 2, "key": "cross_period_fairness", "label": "跨周期公平（夜班/周末/节假日）"}, {"rank": 3, "key": "personal_preferences", "label": "个人意愿满足"}]` 与 `immutable: true` |
| `GET /wards/{ward_id}/rule-governance` | `ReadScope` | **非 `nurse` 角色**返回完整结构：`effective`（含每项 `value`、`source_level`、`locked_for_ward`）、`ward_overridable_keys`、`ward_record_version`、`can_edit_ward_governance`（布尔值，区分 `nursing_dept` 或获准编辑非锁定项的 `head_nurse`）与 `soft_objective_order`；**`nurse` 角色**仅返回脱敏精简视图：`{effective: {<key>: <value>}, soft_objective_order}`（不含 `ward_overridable_keys`、`ward_record_version`、`locked_for_ward` 与继承链细节） |
| `GET /rule-governance/scopes/{scope_level}/{scope_id}` | 非 `nurse` 且具备对应范围读权（`nurse` 显式返 `403 ROLE_FORBIDDEN`；越范围返 `403 ORG_SCOPE_FORBIDDEN`） | 查询指定组织节点自身存储的稀疏配置、版本号与合并后的有效值 |
| `PUT /rule-governance/scopes/{scope_level}/{scope_id}` | 严格分级授权（见下） | 乐观并发（`expected_version`，新建时为 `0`）更新指定组织节点的开关与参数，写入 `audit_event`（`rule_governance.upsert`，含变更前后对比） |

**`PUT /rule-governance/scopes/{scope_level}/{scope_id}` 授权守卫**：
1. `nurse` / `scheduler_specialist` / `dept_head_nurse`：一律返 **`403 ROLE_FORBIDDEN`**；
2. `nursing_dept`：允许写本租户内合法的 `tenant` / `campus` / `department` / `ward`（目标组织节点不属于本租户返 `403 ORG_SCOPE_FORBIDDEN`）；允许维护 `ward_overridable_keys`（但若尝试把 3 个硬安全开关 `pregnancy_prohibition_enabled` / `independent_duty_check_enabled` / `emergency_tier2_tier3_enabled` 加入 `ward_overridable_keys`，返 `422 VALIDATION_FAILED`）；
3. `head_nurse`：
   - 若 `scope_level != 'ward'`，返 **`403 ROLE_FORBIDDEN`**；
   - 若 `scope_id not in principal.write_ward_ids`，返 **`403 ORG_SCOPE_FORBIDDEN`**；
   - 若请求体包含 `ward_overridable_keys`，返 **`403 ROLE_FORBIDDEN`**；
   - 若请求体修改的任一字段不在上级有效 `ward_overridable_keys` 白名单中，返 **`403 GOVERNANCE_SWITCH_LOCKED`**（`errors` 列出被锁字段名）。

**平台基线默认值（当 `tenant` 及所有上级均未显式配置时）**：

| 键名 | 含义 | 默认值 | 是否允许下放病区 |
|---|---|---|---|
| `pregnancy_prohibition_enabled` | 孕哺禁排硬开关 | `true` | ❌ 永不下放 |
| `independent_duty_check_enabled` | 独立值班资质校验开关 | `true` | ❌ 永不下放 |
| `emergency_tier2_tier3_enabled` | 跨日/同日应急二值+三值开关 | `false` | ❌ 永不下放 |
| `department_load_balance_enabled` | 大科负荷均衡开关 | `true` | ✅ 需护理部显式放行 |
| `night_interval_hours` | 夜班最小间隔（小时） | `48` | ✅ 需护理部显式放行 |
| `monthly_night_max` | 自然月夜班上限（次） | `8` | ✅ 需护理部显式放行 |
| `daily_work_minutes_max` | 单日工时上限（分钟） | `720` | ✅ 需护理部显式放行 |
| `consecutive_night_max` | 连续夜班上限（天） | `3` | ✅ 需护理部显式放行 |
| `mentor_capacity` | 带教容量（1 师最多带实习生数） | `2` | ✅ 需护理部显式放行 |

---

## 5. 前端工作台规格（`ShiftTypes.tsx` + `Rules.tsx` + `RuleEditor.tsx`）

### 5.1 `ShiftTypes.tsx` 升级
- 表格新增展示列/徽标：
  - **来源徽标**：模板班种显示 `护理部锁定`（带锁图标 `LockOutlined`），私有班种显示 `病区私有`；
  - **冬夏时段**：展示常规/冬季时段，若配置了 `summer_segments` 同步展示 `夏：...`；
  - **绩效与标记**（`nurse` 视角不渲染已脱敏的绩效/夜班费/加班列，仅展示 `夜班` 基础标识或隐藏该列）：管理视角展示 `绩效：参与/不参与` + `perf_group`，以及 `夜班` / `夜班费` / `加班` 紧凑标签；
- 编辑弹窗（`Modal`）：
  - 当编辑模板班种（`template_id != null`）时，顶部显示提示条「护理部锁定模板：仅可修改显示名称、颜色、备注与排序」，全部锁定字段处于只读禁用态（`disabled`），提交 `PATCH` 时**仅发送** `expected_version` 与 4 个可改字段（`display_name`/`color`/`note`/`sort_order`）；表格操作列隐藏或禁用模板班种的「停用」按钮；
  - 当新增或编辑私有班种（`template_id == null`）时，全字段可编辑，新增备注、夏季时段基准（独立可访问标签 `夏季时段1开始` / `夏季时段1结束` / `夏季时段1开始日期` / `再加一个夏季时段`，绝不与既有 `时段1开始`/`再加一个时段` E2E 选择器冲突）、夜班/夜班费/加班开关、绩效开关与绩效分组；当 `state` 为 `rest`/`leave` 或 `tags` 含休假/公休/培训标签时，前端自动将绩效开关置为 `false` 并只读提示「休假/公休/外出培训不参与绩效」。

### 5.2 `Rules.tsx` + `RuleEditor.tsx` 升级（融合蓝图 2A 增量）
1. **顶部只读「固定软目标优先顺序」提示条（PRD §17.4）**：
   - 从服务端 `GET /wards/{ward_id}/rule-governance` 渲染固定 3 级顺序徽章流：`1. 大科内各病区负荷均衡 → 2. 跨周期公平 → 3. 个人意愿满足`，标注「院方固定顺序，不可调序」，**严禁渲染任何拖拽句柄或上下移动按钮**。
2. **「硬规则治理开关」折叠面板**：
   - 非 `nurse` 视角展示本病区生效的 4 个硬开关与 5 个核心参数、每项的生效来源层级（`院级默认` / `全院` / `院区` / `大科` / `本病区`）与锁定徽标；`nurse` 视角仅只读展示生效参数摘要；
   - 编辑权由服务端返回的 `can_edit_ward_governance`（以及 `session.role === "nursing_dept"`）驱动，**不直接依赖 `session.canWrite`**（确保 `nursing_dept` 默认 `canWrite=false` 时仍可按权编辑治理开关），保存时携带 `Idempotency-Key` 与 `expected_version`。
3. **12 个填空式护理规则预设芯片（`RulePresetChips`）**：
   - 位于规则页顶部（`canEdit` 时可点击），以紧凑换行芯片流呈现，每枚芯片点击打开轻量填空弹窗（仅 1–3 个护理语言参数），确认后构造合法严格类型 `RuleEntry` 并传入 `RuleEditor`（`initial` prop）实时触发服务端 `/rule-set/validate` 与保存：

| # | 芯片名称 | 编译目标模板 | 默认优先级 | 简明填空项与编译约束 |
|---|---|---|---|---|
| 1 | 每班最低在岗人数 | `T02` | `hard` | 班次、至少人数 |
| 2 | 夜班高年资（N3+）值守 | `T02` | `hard` | 夜班班次、最少人数（默认 `1`，自动带 `labels_any: ["N3", "N4"]`） |
| 3 | 夜班次日不上白班 | `T05.forbid` | `hard` | 前一日夜班、次日禁排白班 |
| 4 | 大夜后连排夜下与休息 | `T05.sequence` | `hard` | 依次 3 步班次（默认匹配夜班→夜下→休） |
| 5 | 相邻两班最短间隔 | `T05.min_rest` | `hard` | 至少间隔小时数（默认 `11`） |
| 6 | 每周至少休息 N 天 | `T06` | `hard` | 每周最少休息天数（默认 `2`，`basis: "rest_days", window: "week"`，**不传 `shifts` 键**） |
| 7 | 自然月夜班上限 | `T06` | `hard` | 夜班班次、自然月上限（默认 `8`，`basis: "shifts", window: "month"`） |
| 8 | 每周工时上限 | `T06` | `hard` | 周工时上限小时数（默认 `40`，换算为 `max: 2400` 分钟） |
| 9 | 最多连续夜班天数 | `T07` | `hard` | 夜班班次、最多连续天数（默认 `3`） |
| 10 | 新人同班须有老师带教 | `T08` | `hard` | 新人/带教标签、班次、**必填理由 `meta.reason`**（`mode: "mentor"`） |
| 11 | 跨周期夜班/周末均衡 | `T10` | `high` | 均衡班次、允许最大差距（默认 `1`）、台账名称 |
| 12 | 每月至少一次完整双休日 | `T13` | `hard` | 休息班次、每月至少次数（默认 `1`，`weekdays: [5]`） |

4. **4 元组班序衔接禁令器（`ShiftTransitionBuilder`）**：
   - 紧凑单行/窄屏自适应表单：`当排了 [班种A] 之后，次日 [禁止排 / 必须排] [班种B]` + 按钮「生成规则」；
   - 选择 `禁止排` → 生成 `T05`（`params: {kind: "forbid", from_shifts: {codes: [A]}, to_shifts: {codes: [B]}}`，`priority: "hard"`）；
   - 选择 `必须排` → 生成 `T05`（`params: {kind: "sequence", steps: [{codes: [A]}, {codes: [B]}]}`，`priority: "hard"`）；
   - 点击「生成规则」后将构造好的 `RuleEntry` 传入 `RuleEditor`（`initial`）实时由服务端校验并保存。
5. **窄屏与回归底线**：390px 宽度下页面横向滚动溢出为 `0`，不破坏 S13/S15/S24/S25 既有可访问性标签（`aria-label`）与 `web/e2e/run.mjs` 断言。

---

## 6. 可测试验收标准（AC-01 .. AC-07）

| 编号 | 验收标准 | 验证方式 |
|---|---|---|
| **AC-01** | **护理部锁定模板 CRUD、冬夏日期校验、绩效底线、RLS 隔离与 `nurse` 脱敏**：`nursing_dept` 可通过公开 API 创建/查询/更新/归档 `hospital_shift_template`（含常规时段、夏季时段基准、冬夏切换参数、夜班/夜班费/加班/绩效/绩效分组）并产生 `audit_event`；非法 `MM-DD` 或 `enabled=true` 但缺 `summer_segments` 返 `422`；休假/公休/外出培训尝试设 `perf_eligible=true` 返 `422 VALIDATION_FAILED`；`head_nurse`/`scheduler_specialist`/`nurse` 写入模板返 `403 ROLE_FORBIDDEN`；`nurse` 调 `GET /hospital-shift-templates` 返 `403 ROLE_FORBIDDEN`，调 `GET /wards/{ward_id}/shift-types` 剥离 `night_allowance_eligible`/`overtime_eligible`/`perf_eligible`/`perf_group`；跨租户不可见；直连 `nsched_app` RLS 测试证实非 `nursing_dept` 无法直接 `INSERT`/`UPDATE` 模板表。 | 真实隔离 PostgreSQL API 集成测试 + RLS 测试 |
| **AC-02** | **病区锁定守卫、受控同步与私有班种自由度**：无 `write_ward_ids` 的默认 `nursing_dept` 通过受控 `SECURITY DEFINER` 函数成功将模板同步至关联病区（且若模板变更导致某病区规则失效则返 `409 RULES_WOULD_BREAK` 并原子回滚）；病区（`head_nurse` / `scheduler_specialist`）修改模板班种的 `display_name`/`color`/`note`/`sort_order` 返回 `200` 且保留锁定字段；尝试修改任一锁定字段或停用模板班种一律返回 `403 TEMPLATE_FIELD_LOCKED` 且版本与内容不变；病区仍可自由新增、编辑与停用私有班种（`template_id IS NULL`），且私有班种同样遵守休假/公休/培训 `perf_eligible=false` 底线。 | 真实隔离 PostgreSQL API 集成测试 |
| **AC-03** | **模板更新生效边界（未发布草稿与夏季冻结即刻生效 vs 已发布历史与统计冻结）**：同一病区先基于模板 v1 发布周期 P1（冻结 `assignments` 与 `solve_input`），并存在未发布草稿周期 P2 与落入夏季区间的周期 P3；护理部将模板更新至 v2（修改时段、夏季时段基准与 `paid_minutes`）并同步后：① 病区 `config_version` 递增，P2 重校验与新求解快照立即读取 v2 时段与工时，P3 的快照与手工保存冻结的 `roster_version.assignments` 均一致采用 `summer_segments`；② P1 已发布班表回读的 `assignments` 中 `shift_version`/`segments`/`paid_minutes` 与 `GET /statistics` 返回的 P1 统计数值**与更新前逐字段一致**，绝不被 v2 篡改。 | 真实隔离 PostgreSQL API + 快照 + 统计端到端集成测试 |
| **AC-04** | **硬规则治理开关分级授权、确定性继承、留痕、`nurse` 脱敏与固定软目标顺序**：`nursing_dept` 可在 `tenant`/`campus`/`department`/`ward` 配置 4 项硬开关与 5 项核心参数并产生 `audit_event`；未配置层级按 `默认 → tenant → campus（主院区优先）→ department → ward` 确定性继承；`head_nurse` 仅可修改本病区获准 `ward_overridable_keys` 中的非锁定项，改上级返 `403 ROLE_FORBIDDEN`，改跨病区返 `403 ORG_SCOPE_FORBIDDEN`，改锁定项返 `403 GOVERNANCE_SWITCH_LOCKED`，把 3 项硬安全开关加入下放白名单返 `422`；`nurse` 调 `GET /rule-governance/scopes/...` 返 `403 ROLE_FORBIDDEN`，调 `GET /wards/{ward_id}/rule-governance` 仅见 `effective` + `soft_objective_order`；`GET /rule-governance/soft-objective-order` 返回固定 3 级只读序列且无写入口。 | 真实隔离 PostgreSQL API + RLS 测试 |
| **AC-05** | **迁移 `0014` 与 S23 预检/演练同步及有状态降级拒绝**：`upgrade_preflight.py` 推进 `HEAD_REVISION = "0014"`，`before-upgrade` / `before-resume` 检查通过；`upgrade_rehearsal.py`（含 `upgraded_to_0014` 与备份还原断言）全流程通过，新增有状态 `0014 -> 0013` 降级拒绝（存在 `hospital_shift_template` 与 `rule_governance_switch` 行时拒绝降级并保持数据完整），且 `rehearsal_down_0013` 经 `0014 -> 0013` 后再测 `0013 -> 0012` 拒绝及更早版本级联全通。 | `upgrade_preflight` 单元测试 + `upgrade_rehearsal.py` 实跑 |
| **AC-06** | **前端 `ShiftTypes.tsx` 模板锁定态与绩效/冬夏展示**：真实浏览器打开班种页，验证模板班种带锁徽标、绩效分组与冬夏时段展示；打开模板班种编辑弹窗，锁定字段均禁用只读，仅改显示名称与备注后保存成功且网络请求不含锁定字段；私有班种可正常新增与编辑（休假类自动锁绩效为不参与，夏季时段控件独立标签不冲突）；390px 窄屏 0 水平溢出、无控制台错误。 | 真实无界面 Chrome 浏览器 E2E 测试（桌面 + 390px） |
| **AC-07** | **前端 `Rules.tsx` + `RuleEditor.tsx` 12 芯片、4 元组班序禁令器、固定优先顺序与开关面板**：真实浏览器验证 ① 顶部只读展示 3 级固定软目标顺序且无改序控件；② 12 个护理规则预设芯片完整呈现，点击填空可预填至 `RuleEditor` 并经服务端校验保存为严格 `RuleEntry`；③ 4 元组班序禁令器分别生成并保存 `T05.forbid` 与 `T05.sequence`；④ 硬规则治理开关面板按角色正确呈现只读/可编辑与锁定态（含 `nursing_dept` 可编辑）；⑤ 390px 窄屏 0 溢出且既有 `web/e2e/run.mjs`（S13/S15/S24/S25）零退化。 | 真实无界面 Chrome 浏览器 E2E 测试（桌面 + 390px） |
