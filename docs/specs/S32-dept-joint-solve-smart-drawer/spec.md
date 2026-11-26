# S32（3A）大科跨病区联合求解与三段式可控智能排班抽屉 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已修订（待 `s32-auditor` 复审）**：基于分支 `codex/s25-aurora-workbench`、采购开发计划 3A、开工前技术评审决定 #4/#5、融合蓝图 3A 三段式可控智能排班抽屉及 S26–S31 既有契约编写，已逐项吸收第 1 轮只读审计（#88）全部 6 P1 / 3 P2 |
| PRD 覆盖 | [PRD V1.3 §17.4、§17.5、§17.8、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.1–2.8、3.1–3.6、4.2、5；[采购开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 决定 #4/#5 与 3A；[融合蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md) §四.3 与 §六；[S26](../S26-multi-assignment-compatibility/spec.md)、[S27](../S27-org-staff-authorization/spec.md)、[S28](../S28-synthetic-acceptance-benchmarks/spec.md)、[S29](../S29-templates-rules-governance/spec.md)、[S30](../S30-full-date-constraints/spec.md)、[S31](../S31-weekly-approval-publish-workbench/spec.md) |
| 前置 | S26（1B 同日多班）、S27（1A 三层组织与双层 RLS）、S28（1C 合成基准与 ICU52 来源契约）、S29（2A 模板与规则治理）、S30（2B 完整日期约束）、S31（2C 周审批发布与工作台双胶囊）已完成 |

## 1. 目标与范围边界

在**不破坏既有单病区求解与指纹字节稳定、不破坏既有 561 项真实浏览器 E2E 与 200 人网格性能、严守多租户双层 fail-closed RLS 隔离与服务端为准原则**的前提下，交付采购阶段三首个切片 `3A 大科跨病区联合求解 + 三段式可控智能排班抽屉`：

1. **多病区联合问题表达与跨区支援唯一服务**：
   - 在引擎 `ScheduleProblem` 上以完全向后兼容的方式扩展多病区声明（`wards`）、人员归属与授权支援病区（`home_ward_id`、`support_ward_ids`）及按病区覆盖约束（`T02.ward_id`）；
   - 严格保证每人仅可在其所属病区或授权支援病区排主班，同日同一人最多服务一个主班病区，绝不重复计入两区覆盖；
   - 以固定验真例（**仅授权一名护士跨区才能补足覆盖的两病区算例**）证明无跨区授权时无解、授权 1 人后可行且独立校验逐病区与汇总 0 硬违规。
2. **大科负荷均衡优先层高于个人意愿与可解释公式**：
   - 新增引擎优先级分层 `dept_balance`（位于 `hard` 之下、严格高于 `high`/`normal`/`low`）及大科负荷均衡规则模板 `T14`，明确定义整数线性数学公式（每日跨病区在岗冗余极差）与缺省基准需求 $R_{w,d}$ 的精确聚合谓词；
   - 词典序分阶段优化确保宁可牺牲个人意愿（`T11`）也要优先满足大科跨病区负荷均衡，独立校验产出与求解器一致的真实评分与逐日解释依据。
3. **联合任务数据模型、事务性互斥占用与逐病区独立落候选**：
   - 新增迁移 `0017_s32_dept_joint_solve.py`（含 `staff_support_ward`、`joint_solve_job`、`joint_solve_job_ward`、`solve_period_lock` 四张新表、同租户且同大科复合 FK、新增 `app_write_department_ids()` 与双层 fail-closed RLS 含 `worker` 策略、有状态降级守卫，并同步 S23 预检/演练至 `0017`）；
   - 通过数据库唯一键表 `solve_period_lock` 与全链路固定升序锁序实现单病区求解与大科联合求解在任意重叠 `(ward_id, period_id)` 上的严格事务性互斥（无死锁），不相交任务可并行；全部 5 条终态路径（排队取消、运行中取消、正常落结果、异常失败、租约超时回收）同事务释放占用；
   - Worker 完成联合求解后按病区独立拆分并写入 `roster_version`，跨区支援班次以统一 `service_scope` / `is_external_support` 契约落表（绝不触发 `T01 unknown staff` 或双边重复计覆盖），逐病区原子复核 `published_version IS NULL` 及 `base_roster_version / rule_set_version / config_version / requests_version`，过期结果仅存候选不覆盖现行版本；成功采纳时同事务置废受影响病区的活跃审批。
4. **大科联合求解授权边界与审计留痕**：
   - 严格落实五角色边界（注：本系统 S27 `0013` 数据库 `app_user.role` 枚举为五角色，无独立 `admin` 枚举，由 `nursing_dept` 承担全院护理管理/管理员职责）：仅 `dept_head_nurse` 与 `nursing_dept`（须具目标大科 `write_department_ids` 写范围，遵循 S27/S31 既有契约）可发起、取消大科联合求解及维护跨区支援白名单；
   - `head_nurse`、`scheduler_specialist`、`nurse` 越权调用联合求解接口一律返 `403`；只读 `dept_head_nurse` 在应用层与 DB 层 RLS 均禁止写操作；跨大科/跨租户请求一律返 `403`；全量写操作以锚点 `ward_id` + `detail.department_id` 记入 `audit_event`；严守 S05 AC-09 不越界调用 `save_rule_set(`。
5. **入队前供需快检 API（只读、毫秒级）**：
   - 提供单病区与大科联合两条只读快检接口，综合评估周期内可用合格人班供应 vs 覆盖需求缺口、孕哺/请假扣减及跨区支援余量，毫秒级返回红/黄/绿结构化风险提示与只读软目标顺序，不写库。
6. **三段式可控智能排班抽屉与真实 Chrome 验收**：
   - 在工作台保留既有 `生成班表`/`重新生成` 按钮与行为 100% 兼容的同时，新增 `智能排班` 抽屉入口，实现三段式闭环：① 底盘模式（全自动 / 固定轮班矩阵铺底 / 同大科多病区联合）与约束确认 → ② 入队前供需快检红黄绿诊断 → ③ 固定软目标顺序只读展示 + 确认发起求解并查看逐病区结果；
   - 前端中文标签完整覆盖 `dept_balance`（`大科负荷均衡`）与 `joint_solve`（`大科联合生成`），通过真实 Chrome 桌面 `1440×900` 与移动 `390×844` 验收（零溢出、0 console/pageerror、零破坏既有 561 项 E2E 与 200 人滚动性能）。
7. **ICU 52 人（26+26 两病区）联合求解实测观测产物**：
   - 基于 S28 预留的 `icu52_14d_multi_ward`（ICU-A 26 人 + ICU-B 26 人 × 14 天）合成开发夹具执行联合求解，记录预处理、建模、首解、求解与独立校验耗时、状态、变量/约束数、逐病区覆盖与均衡指标，明确标注为合成开发夹具并落盘 `docs/results/s32-icu52-joint-observation.json`。

### 明确非目标（Out of Scope）

- **不做 3B 14 天拆两个 7 天周单元独立审批发布**：本切片不把单次 14 天联合结果自动拆分成两个独立 7 天 `schedule_period` 周单元审批发布（保留到 S33/3B）；本切片联合求解直接映射到各参与病区对应的同日期范围 `schedule_period`；
- **不做 4A 批量框选、按岗位泳道双视图、修饰键快捷体系与护理部大科三态总看板**；
- **不做 4B 移动端微信小程序/门户 H5、护士意愿周四截止锁与跨区换班申请流**；
- **不做 80 人四病区 `<= 120s` 采购合同判定**（PRD §17.8/§17.9 明确 80 人仅在院方追加并确认计时边界后判定）。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S32-Q1 | **引擎多病区服务归属采用线性分拆变量 `xw[s, i, w, c]`，非跨区人员零额外变量**。在 `problem.wards` 为空（单病区）时，`ModelBuilder` 与 `checker.py` 走完全原有路径，旧问题 `canonical()` 与 `fingerprint()` 字节 100% 不变。在多病区模式下，每人每日主班仍保留 `T01`（`sum_c x[s, i, c] == 1`）；对每个工作班次 `c` 及人员允许服务的病区集合 `W(s) = {home_ward_id} ∪ support_ward_ids`，建立 `sum_{w ∈ W(s)} xw[s, i, w, c] == x[s, i, c]`。当 `|W(s)| == 1` 时 `xw` 直接复用 `x` 不建新变量。 | 天然由数学恒等式保证 `sum_{w, c ∈ work} xw[s, i, w, c] <= 1`，彻底杜绝同一人同日重复计入两区覆盖；所有线性约束（T02 按病区、T08 同病区带教、T14 大科均衡）零非线性项。 |
| S32-Q2 | **大科负荷均衡采用专用优先层 `dept_balance` + 模板 `T14`（每日跨病区在岗冗余极差），缺省基准需求 $R_{w,d}$ 严格限定全员无过滤硬 T02**。`Priority` 扩展为 `("hard", "dept_balance", "high", "normal", "low")`，`TIERS` 扩展为 `("dept_balance", "high", "normal", "low")`。单病区无 `dept_balance` 规则时 `tiers` 与原有完全一致。`T14` 精确数学公式与缺省 $R_{w,d}$ 聚合谓词见 §3 AC-02，编译侧与独立校验侧分别实现并保证 `solver_measures == checker.measures`。 | 词典序优化严格保证 `hard > dept_balance > fairness/personal_preference`，无需依赖易漂移的大权重魔法数；排除带 `staff` 子集过滤（如 N3/N4≥1）的 T02 规则避免重复叠加基准需求；解释直接追溯 `measures` 与逐日 `breaches`。 |
| S32-Q3 | **单病区与联合任务共用数据库唯一键表 `solve_period_lock` + 全链路固定升序锁序 + 五终态路径同事务释锁**。迁移 `0017` 建立 `solve_period_lock (period_id PRIMARY KEY, ...)`；所有单病区与联合创建/落结果事务均严格按 `ward_id` 升序锁 `ward` → `period_id` 升序锁 `schedule_period` → `solve_period_lock`；冲突由主键约束捕获得 `409 JOB_ALREADY_ACTIVE`。`cancel` queued、`worker::_finish` cancel_requested、`write_result`/`write_joint_result`、`_fail`、`claim_*` 租约过期回收 5 条终态路径均同事务删除 `solve_period_lock`。 | 彻底消除单病区与联合求解、部分重叠两联合求解间的竞态与 PG `40P01` 死锁，杜绝取消运行中任务或租约过期导致锁永久残留，同时允许不相交 `(ward_id, period_id)` 完全并行。 |
| S32-Q4 | **联合求解跨区支援落表与逐病区原子漂移保护契约**。Worker 完成联合求解后在单事务内逐病区落 `roster_version (source='joint_solve', joint_job_id=...)`：① 每人主班记入其 `home_ward` 的 `cells`（保持 T01 完整不缺格），当该人跨区支援 `W_target` 时，其 `assignments` 标注 `service_scope={"level":"ward","id":W_target}`、`cell_sources[staff][d]="joint_float_out"`；② 受援病区 `W_target` 的 `cells` 仅含本区在册人员（绝不写入外来人员导致 `T01 unknown staff`），其 `assignments` 追加标记 `is_external_support=true, home_ward_id=W_home, service_scope={"level":"ward","id":W_target}` 的支援记录，单病区校验/发布时排除本区 `joint_float_out` 覆盖贡献并计入已授权的 `is_external_support` 覆盖贡献（且核验无跨区撞班）；③ 逐病区锁 `ward` 与 `schedule_period` 后原子核验 `published_version IS NULL` 且 `roster_version / rule_set_version / config_version / requests_version` 五项全部未漂移方推进 head 并在同事务调用 `invalidate_active_approvals`，任一项漂移则置 `adopted=false, stale_rejected=true` 绝不覆盖现行 head。 | 解决跨区支援护士在双边病区落表、单区校验与发布的完整闭环，零 `T01` 误报、零重复计覆盖，且严格落实决定 #4 与 S31 审批一致性。 |
| S32-Q5 | **DB 层补齐 `app_write_department_ids()`、同大科复合 FK 与锚点 `ward_id` 审计留痕**。迁移 `0017` 新增 `app_write_department_ids()` GUC 辅助函数，`joint_solve_job` 与 `staff_support_ward` 写 RLS 严格校验 `department_id = ANY(app_write_department_ids())`（含 `USING` + `WITH CHECK`），封堵只读 `dept_head_nurse` DB 层越权写；`ward` 增加 `UNIQUE (tenant_id, department_id, id)`，两表携带 `department_id` 挂同大科复合 FK；大科级写操作写 `audit_event` 时传入有序首个参与病区（或 `home_ward_id`）作为锚点 `ward_id` 并在 `detail` 记录 `department_id`，既零修改且不放宽既有 `org_audit_insert/select` RLS，又确保异大科审计零串读。智能排班抽屉轮班矩阵仅作临时软规则传给 `create_job`，严守 S05 AC-09 绝不调用 `save_rule_set(`。 | 实现应用层与数据库层双重 fail-closed 隔离，满足 AC-04/AC-05 与 S05 AC-09 静态审计守卫。 |
| S32-Q6 | **工作台保留原有 `生成班表`/`重新生成` 一键入口，新增独立 `智能排班` 抽屉按钮**。原有按钮点击行为与 DOM 选择器 100% 不变，确保既有 561 项 E2E（含 S08/S22/S24/S25/S31）与 200 人滚动性能（`p95 <= 33ms`）零退化；新增 `智能排班` 按钮打开 `SmartSolveDrawer` 三段式抽屉（`destroyOnHidden`），桌面宽 `min(680px, 100vw)`、移动端全宽单列无横向溢出，并在 `labels.ts` 补齐 `dept_balance` 与 `joint_solve` 中文文案。 | 零破坏既有 E2E 与工作台高频单点操作习惯，同时完整交付融合蓝图三段式可控智能排班体验。 |

---

## 3. 可测试验收标准（AC-01 ~ AC-08）

### AC-01：多病区联合问题表达与跨区不重复计覆盖
- **问题表达与合法性校验**：
  - `ScheduleProblem` 支持可选字段 `wards: tuple[WardConfig, ...]`，`Staff` 支持可选字段 `home_ward_id: Ident | None` 与 `support_ward_ids: StrSet`，`CoverageParams`（T02）支持可选字段 `ward_id: Ident | None`，`Fixed` 支持可选字段 `ward_id: Ident | None`；
  - 多病区模式下（`len(wards) >= 1`），`parse_problem` 必须校验：所有 `staff.home_ward_id` 非空且存在于 `wards`、所有 `support_ward_ids` 存在于 `wards`、所有 `T02.ward_id` 与 `Fixed.ward_id`（若指定）存在于 `wards`、`wards` 中 `id` 无重复、`Fixed.ward_id` 仅允许用于 `state == "work"` 的班次且属于该人员的 `{home_ward_id} | support_ward_ids`；违反任一项均在语义校验阶段返回结构化错误。
- **跨区唯一服务与不重复计覆盖**：
  - 每人每日仅可在 `home_ward_id` 或 `support_ward_ids` 内排主班；未授权支援病区绝不可分配；
  - 同日同一人最多服务一个主班病区，绝不重复计入两个病区的 `T02` 覆盖人数；
  - 独立校验 `evaluate_schedule` 拒绝任何将人员分配到未授权病区、缺失工作班服务病区或违反 `Fixed.ward_id` 固定病区的解（产出结构化硬违规 `multi_ward.unauthorized_ward` / `multi_ward.missing_ward` / `fixed`）。
- **固定验真例（仅授权 1 名护士跨区才可补足覆盖的两病区算例）**：
  - 构造两病区 `W-A` 与 `W-B`（例如 1 天或 3 天）：`W-A` 有 3 名合格护士、每日需 2 人；`W-B` 有 1 名合格护士、每日需 2 人；
  - **反例（无跨区授权）**：所有护士 `support_ward_ids = ()` → `solve()` 必返回 `status == "infeasible"`、`roster is None`、`publishable is False`；
  - **正例（仅授权 1 名 `W-A` 护士支援 `W-B`）**：仅给 `N-A3` 配置 `support_ward_ids = {"W-B"}` → `solve()` 必返回可行/最优解（`publishable is True`），`N-A3` 服务病区为 `W-B`，`W-A` 与 `W-B` 逐病区覆盖各为 2 人、汇总覆盖为 4 人（绝非 5 人），独立校验 0 硬违规。

### AC-02：大科负荷均衡优先层高于个人意愿（含精确数学公式）
- **精确数学公式（模板 `T14`：`DepartmentBalanceParams`，软约束专用，默认优先级 `dept_balance`）**：
  - 给定参与病区集合 $W$（$|W| \ge 2$）、选中主班工作班次集合 $C_{\text{sel}}$、选中日期集合 $D$、各病区基准需求 $R_{w,d} \ge 0$ 及容忍极差 `max_spread`（非负整数，默认 `0`）：
  - **基准需求 $R_{w,d}$ 精确定义**：若 `w in params.ward_targets`，取 `params.ward_targets[w]`；否则取 `problem.rules` 中同时满足以下 6 项条件的全部规则的 `min` 之和（无匹配规则时为 `0`）：
    1. `r.template == "T02"` 且 `r.priority == "hard"`；
    2. `r.params.ward_id == w`；
    3. `r.params.min is not None`；
    4. `r.params.staff == StaffSelector()`（仅聚合全员无过滤的病区底线，排除如 N3/N4≥1 的子集覆盖规则避免重复叠加）；
    5. `d in resolve_dates(r.params.dates, problem)`；
    6. `resolve_shifts(r.params.shifts, problem)` 非空且全为 `C_sel` 的子集（仅主班工作班次）。
  - 对每个日期 $d \in D$ 与每个病区 $w \in W$：
    - 病区当日有效在岗人数（仅计 `counts_for_coverage=True` 且当日主班服务病区为 $w$ 的人员）：
      $$A_{w,d} = \sum_{s \in S_{\text{cov}}} \sum_{c \in C_{\text{sel}}} xw[s, d, w, c]$$
    - 病区当日在岗冗余（相对需求余量）：
      $$\Delta_{w,d} = A_{w,d} - R_{w,d}$$
    - 当日大科跨病区负荷极差：
      $$S_d = \max_{w \in W} \Delta_{w,d} - \min_{w \in W} \Delta_{w,d}$$
    - 当日大科负荷均衡违约量：
      $$v_d = \max(0,\; S_d - \text{max\_spread})$$
  - 全周期大科负荷均衡指标总评分（越小越均衡，`0` 表示完全均衡）：
    $$M_{\text{dept\_balance}} = \sum_{d \in D} v_d$$
- **目标层级顺序**：
  - 求解器词典序分层严格按 `hard > dept_balance > high > normal > low` 执行；
  - `dept_balance` 层求得的最优目标值作为硬上界锁定后，才优化 `high`/`normal`（公平与个人意愿 `T11`）及 `low`。
- **构造性单测与真实评分解释**：
  - 构造两病区算例：在所有硬约束均满足的前提下，存在方案甲（满足全部个人意愿 `T11`，但两病区冗余为 `+2 / 0`，`M_dept_balance = 2`）与方案乙（牺牲 1 条个人意愿 `T11`，但两病区冗余为 `+1 / +1`，`M_dept_balance = 0`）；
  - 断言求解器必选方案乙：`result.measures[t14_id] == 0`、`result.solver_measures[t14_id] == result.measures[t14_id]`、`result.measures[t11_id] == 1`；
  - 断言 `result.breaches` 与质量/解释输出直接来源于实际评分（方案甲经独立校验必含带具体病区 $A_{w,d}, R_{w,d}, \Delta_{w,d}$ 的 `T14` 违约说明）。

### AC-03：引擎编译与独立校验逐病区覆盖及汇总一致性（含向后兼容）
- **老单病区 100% 向后兼容与旧指纹字节不变**：
  - 既有全部单病区问题在升级后 `canonical(problem)` 与 `fingerprint(problem)` 保持字节级完全不变；既有 `engine` 全量测试 100% 通过。
- **逐病区覆盖与汇总一致性**：
  - 多病区求解结果中，对任意日期 $d$ 与主班工作班次集合 $C$，各病区独立校验覆盖数之和严格等于大科汇总覆盖数（$\sum_{w \in W} A_{w,d} = A_{\text{dept}, d}$），绝无重复计数或漏计；
  - `T02(ward_id=w)` 涉及听班班次时，编译侧与校验侧采用完全一致的归属口径（`staff.home_ward_id == w`，全院/大科二三值覆盖用 `ward_id=None`），对 `ONCALL_ONLY` 零分叉；
  - 多病区下 `T08`（带教/同班）按服务病区一致校验（带教老师与实习生须服务于同一病区同一班次）。
- **双向随机交叉验证零分叉**：
  - 扩展 `engine/tests/property/test_cross_validation.py` 增加多病区随机固定班表交叉验证（覆盖 `T02(ward_id)`、`T02(汇总)`、`T02(听班/ONCALL_ONLY)`、`Fixed(ward_id)`、`T08(跨区带教)`、`T14(dept_balance)`、`T11(个人意愿)` 及未授权病区拒绝），断言 CP-SAT 求解可行性/软目标评分与独立校验 `evaluate_schedule` 零分叉。

### AC-04：联合任务数据模型、迁移 `0017` 与事务性互斥占用
- **迁移 `0017_s32_dept_joint_solve.py` 完整性**：
  - 新增 `app_write_department_ids()` GUC 辅助函数，`ward` 增加 `UNIQUE (tenant_id, department_id, id)`；
  - 新增 `staff_support_ward`、`joint_solve_job`、`joint_solve_job_ward`、`solve_period_lock` 四张表，配备同租户及同大科复合 FK 与双层 fail-closed RLS（`joint_solve_job` 与 `staff_support_ward` 写 RLS 严格校验 `department_id = ANY(app_write_department_ids())` 含 `USING`+`WITH CHECK`，包含 `worker` 角色策略，拒绝 `nurse`、只读角色与空角色）；
  - `roster_version` 增加可空 `joint_job_id`（同租户复合 FK）并扩展 `source` CHECK 约束加入 `'joint_solve'`；
  - 有状态降级守卫（`0017 -> 0016`）：存在任一新表数据或 `joint_solve` 版本时拒绝降级并保留数据；降级时完整还原 `0013` 三列版 `claim_solve_job`（含 `REVOKE/GRANT`）、清理新增函数/约束并还原 `roster_version_source_check`；
  - S23 `upgrade_preflight.py` 更新至 `HEAD_REVISION = "0017"`，先判 `to_regclass('public.joint_solve_job') IS NOT NULL` 再检出活跃 `joint_solve_job`（保证 `0007..0016` 旧库 `before-upgrade` 零崩溃）；`tools/dev/upgrade_rehearsal.py` 同步演练至 `0017` 并包含 `0017 -> 0016` 有状态降级拒绝检查。
- **事务性互斥占用、防死锁与五终态释锁**：
  - 全链路按固定升序锁序（`ward` 升序 → `schedule_period` 升序 → `solve_period_lock` 升序）加锁，重叠并发零 `40P01` 死锁；
  - 重叠的 `(ward_id, period_id)` 上：单病区求解进行中发起包含该病区周期的联合求解返回 `409 JOB_ALREADY_ACTIVE`；联合求解进行中对其中任一病区发起单病区求解或另一部分重叠的联合求解均返回 `409 JOB_ALREADY_ACTIVE`；
  - 不相交的 `(ward_id, period_id)` 任务可并发入队并由 worker 执行；
  - 全部 5 条终态路径（排队取消、运行中 `cancel_requested` 终结、正常落结果、异常失败、租约超时回收）均在同事务删除 `solve_period_lock`，释放后可立即重新发起新任务。
- **逐病区落候选、跨区支援闭环、过期防覆盖与活跃审批置废**：
  - 联合求解完成后为每个参与病区独立生成 `roster_version (source='joint_solve')`，遵循 S32-Q4 跨区支援落表与单区校验/发布契约（无 `T01 unknown staff`、无双边重复计覆盖、逐区可独立回读校验）；
  - 逐病区原子复核 `published_version IS NULL` 且 `roster_version / rule_set_version / config_version / requests_version` 五项均未漂移时推进 head，并在同事务将该病区处于 `pending_approval` / `approved` 的 `roster_approval` 置为 `invalidated`（写 `audit_event`）；
  - 若某病区在联合求解在途期间被发布、手工改稿或修改规则/配置/请假导致任一项漂移，该病区结果仅存为非采纳候选（`adopted=false, stale_rejected=true`），**绝不覆盖现行 head**，且不影响同次联合任务中未漂移病区的正常采纳。

### AC-05：大科联合求解授权边界与审计留痕
- **角色与范围授权（真实隔离 PG API 测试 + 直连 `nsched_app` RLS 测试）**：
  - `dept_head_nurse` 仅可对写权内（`write_department_ids`）同大科病区发起/取消联合求解与维护跨区支援白名单；只读 `dept_head_nurse` 在应用层返 `403` 且在 DB 层被 `app_write_department_ids()` RLS 拒绝；访问异大科病区或混合两个不同大科的病区返 `403`（且 DB 复合 FK 兜底）；
  - `nursing_dept`（全院护理管理/管理员角色，须具对应大科写范围，遵循 S27/S31 既有契约）可对同租户内授权大科下属病区发起联合求解，跨租户伪造 ID 返 `403` / `404`（RLS 零泄漏）；
  - `head_nurse`、`scheduler_specialist`、`nurse` 调用联合求解创建/取消/查询/快检及跨区支援写接口一律返 `403 ROLE_FORBIDDEN`；
- **全量审计与 S05 AC-09 守卫**：
  - 跨区支援授权/撤销、联合任务创建/取消/完成落候选均以锚点 `ward_id` + `detail.department_id` 写入 `audit_event`（不放宽既有 `org_audit_insert/select` RLS，异大科审计零串读）；
  - 全仓新增代码严守 S05 AC-09，绝不在非授权规则保存路径调用 `save_rule_set(`（`test_ai.py` 静态检查通过）。

### AC-06：入队前供需快检 API
- **单病区与大科联合两条只读接口**：
  - `POST /api/v1/wards/{ward_id}/periods/{period_id}/solve-preflight` 与 `POST /api/v1/departments/{department_id}/joint-solve-preflight`；
  - 严格只读不写库（事务后数据库行计数无任何变化，无需 `Idempotency-Key`）；
  - 准确计算目标病区/大科在周期内的总可用合格人班供应 vs 覆盖需求缺口，显式扣减实习生（不计覆盖）、请假（`period_request.kind='leave'`）及孕哺夜班禁忌（`effective_ward_restriction_windows`），并统计跨区支援余量（`staff_support_ward`）；
  - 返回 `risk_level`（`green` / `yellow` / `red`）、逐病区明细、结构化 `risks` 风险提示、`soft_objective_order`（只读）与 `elapsed_ms`（30–52 人规模服务端耗时 `<= 200ms`）；
  - 覆盖正常绿灯、需跨区支援黄灯、覆盖缺口红灯三类场景的自动化断言。

### AC-07：三段式可控智能排班抽屉前端与真实 Chrome 验收
- **三段式抽屉完整交互（`SmartSolveDrawer.tsx`）**：
  - 工作台工具栏新增 `智能排班` 入口（不改变既有 `生成班表`/`重新生成` 按钮与交互）；
  - **第 1 步（底盘模式与约束确认）**：支持单病区全自动、单病区固定轮班矩阵铺底（可选轮班序列及同组同班/错开倾向）及大科多病区联合求解（仅 `dept_head_nurse`/`nursing_dept` 可选，勾选同大科 ≥2 个病区）；
  - **第 2 步（入队前供需快检）**：调用服务端快检 API 展示红/黄/绿诊断徽标、逐病区供应/需求/扣减/支援余量及具体风险提示；
  - **第 3 步（固定软目标顺序只读展示与确认发起）**：只读展示服务端返回的固定软目标顺序（`大科内各病区负荷均衡 > 跨周期公平 > 个人意愿满足`），点击确认后发起任务并轮询展示逐病区结果（硬违规数、采纳状态、均衡评分与切换查看入口）；
  - `web/src/labels.ts` 补齐 `PRIORITY_TEXT["dept_balance"] = "大科负荷均衡"` 与 `VERSION_SOURCE_TEXT["joint_solve"] = "大科联合生成"`，界面零英文枚举值外露。
- **真实 Chrome 验收与零回归**：
  - 新增 `web/e2e/s32-joint-solve-drawer.mjs` 并接入 `web/e2e/run.mjs`，在真实无头 Chrome 中分别验证桌面 `1440×900` 与移动 `390×844`：零水平溢出（`scrollWidth <= innerWidth`）、`0 console.error`、`0 pageerror`、`0 unexpected 4xx/5xx`；
  - 既有 `web/e2e/run.mjs` 全部 561 项浏览器检查（含 `grid-200.mjs` `p95 <= 33ms`）100% 零破坏通过。

### AC-08：ICU 52 人（26+26 两病区）联合求解实测观测产物
- 基于 `build_icu52_multi_ward_scenario()` 构建真实多病区联合求解问题（ICU-A 26 人 + ICU-B 26 人 × 14 天，含跨区支援白名单、逐病区覆盖、`T14` 大科负荷均衡、带教容量、48h 夜班间隔与 Route A 听班）；
- 运行实测观测脚本并落盘 `docs/results/s32-icu52-joint-observation.json`，包含：
  - 明确来源标注：`source_kind = "dev_synthetic_assumption"`、`synthetic_dev_fixture = true`（明确声明为合成开发夹具，非真实医院验收数据）；
  - 环境与版本（`ortools`、`pydantic`、`python`、`problem_fingerprint`）；
  - 分段计时（`parse_and_validate_s`、`model_compile_s`、`first_feasible_wall_s`、`solver_wall_s`、`independent_check_s`、`end_to_end_wall_s`）；
  - 求解状态（`optimal` / `feasible` / `time_limit`）、`publishable = true`、模型变量/约束数；
  - 独立校验结果：`hard_violations == 0`、ICU-A 与 ICU-B 逐病区每日覆盖核对、汇总一致性断言、跨区支援排班人次及 `T14` 大科负荷均衡指标值。
