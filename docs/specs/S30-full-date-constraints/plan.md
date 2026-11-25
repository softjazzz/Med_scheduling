# S30（2B）完整日期约束 — 技术实现计划

本计划仅描述相对基线（分支 `codex/s25-aurora-workbench`、迁移 head `0014`）的增量设计，严格遵守 [项目原则](../../constitution.md) 与 [S30 规格](spec.md)。

---

## 1. 引擎数据模型与语义校验增量

### 1.1 `engine/src/nsched_engine/problem/models.py`

1. **`Staff`（向后兼容扩展）**：
   - 新增 `counts_for_coverage: bool = True`（默认 `True`；为 `False` 时表示实习生/进修生，不计入 `T02` 有效在岗人数）。
2. **新增 `ExternalPublishedNight(EngineModel)`**：
   ```python
   class ExternalPublishedNight(EngineModel):
       assignment_id: Ident
       staff_id: Ident
       date: date
       shift_code: ShiftCode
       slot: Slot = "primary"
       segments: tuple[Segment, ...] = ()
       source_ward_id: Ident | None = None
       source_period_id: Ident | None = None
       source_version: int = Field(default=1, ge=1)
   ```
3. **`History`（向后兼容扩展）**：
   - 新增 `external_published_nights: tuple[ExternalPublishedNight, ...] = ()`
   - 新增 `replaced_assignment_ids: StrSet = frozenset()`
4. **`ScheduleProblem`（向后兼容扩展）**：
   - 新增 `enforce_segment_overlap: bool = False`（默认 `False` 保障既有单班随机测试零破坏；为 `True` 或问题包含非 `primary` 听班班种时，全时段轴强制所有工作/听班时段不重叠）。

### 1.2 `engine/src/nsched_engine/templates/params.py`

1. **`EligibilityParams`（T03）**：
   - 新增 `ranges: tuple[DateRange, ...] | None = None`（默认 `None` 表示全周期生效；非空时须 `min_length=1`，按 `on_date` 精确区间判定，同时覆盖主班与听班轨道）。
2. **`TransitionMinShiftInterval`（T05 新分支）**：
   ```python
   class TransitionMinShiftInterval(EngineModel):
       kind: Literal["min_shift_interval"]
       staff: StaffSelector = StaffSelector()
       shifts: ShiftSelector
       min_interval_hours: int = Field(ge=1, le=96)

       def selectors(self) -> Iterator[tuple[str, Selector]]:
           yield "staff", self.staff
           yield "shifts", self.shifts
   ```
   - `TransitionParams` 联合类型扩展为 `TransitionForbid | TransitionMinRest | TransitionSequence | TransitionMinShiftInterval`。
   - `RAW_SELECTOR_FIELDS["T05"]` 增加 `"shifts": ShiftSelector`。
3. **`CounterParams`（T06）**：
   - `window` 扩展为 `Literal["day", "rolling", "week", "month", "horizon"]`。
   - 新增 `include_external_published_nights: bool = False`。
   - `_consistency` 校验：
     - `include_external_published_nights=True` 仅允许在 `basis == "shifts"` 且 `window == "month"` 时使用（否则 `param_out_of_range`）；
     - `window == "day"` 时 `window_days` 必须为 `None`。
4. **`PairingParams`（T08）**：
   - 新增 `max_mentees_per_mentor: int | None = Field(default=None, ge=1, le=5)`。
   - 新增 `@model_validator(mode="after")`：若 `max_mentees_per_mentor is not None` 且 `mode != "mentor"`，抛出 `param_out_of_range`。

### 1.3 `engine/src/nsched_engine/problem/validate.py`

- `_check_external_published_nights(m.history.external_published_nights)`：
  - 校验每条记录 `staff_id in self.staff_ids`（否则 `UNKNOWN_STAFF`）；
  - 校验 `assignment_id` 无重复（否则 `DUPLICATE_CELL`）；
  - 若 `segments` 非空，复检无零长段与无内部重叠（`SEGMENT_ZERO_LENGTH` / `SEGMENT_OVERLAP`）；若 `segments` 为空，要求 `shift_code in self.shift_codes`（否则 `UNKNOWN_SHIFT`）。
- `_check_oncall_fixed(m.oncall_fixed)` 与 `_check_oncall_tail(m.history.oncall_tail)`：校验 `staff_id`、`shift_code`、日期范围及 `shift.slot == item.slot`（否则 `SHIFT_STATE_MISMATCH`）。
- `_check_rules`（修复 `validate.py:292` 空值遍历崩溃）：将 `ranges = getattr(params, "ranges", ())` 改为 `ranges = getattr(params, "ranges", None) or ()`，避免既有 `T03` 规则（`EligibilityParams.ranges = None`）触发 `TypeError`，并对非空 `ranges` 逐项调用 `_check_range(rng, ..., within_horizon=False)`。

### 1.4 `engine/src/nsched_engine/problem/fingerprint.py`（旧指纹字节级不变保证）

在 `canonical(problem)` 中严格执行“默认值省略”原则：
- `staff[i]`：当 `counts_for_coverage is True` 时弹出 `"counts_for_coverage"`；
- `rules[i].params`：
  - `T03`：`ranges is None` 时弹出 `"ranges"`；
  - `T06`：`include_external_published_nights is False` 时弹出 `"include_external_published_nights"`；
  - `T08`：`max_mentees_per_mentor is None` 时弹出 `"max_mentees_per_mentor"`；
- `history`：仅当 `external_published_nights` 非空时序列化（按 `(staff_id, date, assignment_id)` 排序）；仅当 `replaced_assignment_ids` 非空时序列化；
- 顶层：仅当 `enforce_segment_overlap is True` 时序列化 `"enforce_segment_overlap": True`。

结果：全部既有 S01–S29 单班及 S26 多班问题在不启用新字段时，`fingerprint(problem)` 保持 **100% 字节级一致**。

---

## 2. 索引与公共纯函数（`engine/src/nsched_engine/index.py`）

新增纯查询辅助（避免编译与校验侧对外部夜班扣重和时段边界的解析口径分叉，同时各自独立执行约束构建与违例评估）：

1. `ProblemIndex.effective_external_nights() -> tuple[ExternalPublishedNight, ...]`：
   - 过滤掉 `rec.assignment_id in problem.model.history.replaced_assignment_ids`；
   - 按 `(staff_id, date, assignment_id)` 确定性排序。
2. `ProblemIndex.external_nights_for_staff(staff_id: str) -> tuple[ExternalPublishedNight, ...]`。
3. `ProblemIndex.oncall_tail_for(staff_id: str, when: date) -> tuple[OncallAssignment, ...]`。
4. 时段绝对时刻计算（`shift_bounds(segments, day) -> tuple[datetime, datetime]`）：
   - `earliest_start = min(start for start, _ in seg_bounds)`；
   - `latest_end = max(end for _, end in seg_bounds)`（两段或多段组合班自动取末段结束时刻）。

---

## 3. 核心算法：CP-SAT 编译与独立校验逐项设计

原则：编译（`compile/model_builder.py`）与独立校验（`check/checker.py`）分别实现，严禁互相调用，通过 `test_cross_validation.py` 双向性质保证充要一致。

### 3.1 全时段轴重叠（AC-01）

- **触发条件**：`problem.model.enforce_segment_overlap or bool(oncall_codes) or bool(oncall_only_codes)`。
- **范围**：
  - 窗内任意两项有效安排 `(d1, c1, is_prim1)` 与 `(d2, c2, is_prim2)`，满足 `0 <= d2 - d1 <= 2`（覆盖 `day_offset ∈ {0, 1}` 且跨午夜后延伸至 `d+2` 的极端情形），排除同一天同一 `primary` 槽位自身；
  - 窗前历史 `history.tail` / `history.oncall_tail` 中 `d1 ∈ [start-2, start-1]` 的工作/听班安排，与窗内 `d2 ∈ [start, start+1]` 的工作/听班安排（`1 <= d2 - d1 <= 2`）。
- **编译（`ModelBuilder._timeline_overlap_constraints`）**：
  - 独立于 `_route_a_constraints` 中的 `if not all_oc: continue` 分支调用，确保即使某人某日无听班变量，主班对主班及历史尾部跨午夜重叠仍被严格约束；
  - 预计算 `day_delta ∈ {0, 1, 2}` 的所有重叠班种对；
  - 窗内对：`self.model.add(v1 + v2 <= 1)`；
  - 历史-窗内对：若历史存在重叠班种，直接 `self.model.add(v2 == 0)`。
- **独立校验（`checker._timeline_overlap`）**：
  - 按人收集窗前 2 天历史 + 窗内全部有效工作主班与听班的实际 `[start_dt, end_dt)` 区间，两两判定 `ba < eb and bb < ea`（至少一条在窗内），命中即产出 `Violation("route_a.overlap", "structural", ...)`。

### 3.2 带教容量与实习生覆盖排除（AC-02）

- **实习生不计有效岗位覆盖（`T02`）**：
  - `ModelBuilder._coverage`、`checker._coverage`、`diagnose._coverage_gaps` 统一将解析后的 `staff` 过滤为 `[s for s in staff if index.staff[s].counts_for_coverage]`。
- **带教容量（`T08`, `mode="mentor"`, `max_mentees_per_mentor=K`）**：
  - 设 `mentees = sorted(group_a)`，`mentors = [m for m in sorted(group_b) if m not in group_a]`（排除自代教）；
  - 对每个 `(day, code)`：
    - **编译**：`mentee_terms = [t for a in mentees for t in b.terms(a, i, {code})]`，`mentor_terms = [t for m in mentors for t in b.terms(m, i, {code})]`；
      - 约束 `sum(mentee_terms) - K * sum(mentor_terms) <= 0`；
      - 硬规则：`b.enforce(b.model.add(expr <= 0), rule)`；
      - 软规则：`slack = new_int_var(0, len(mentee_terms))`, `add_max_equality(slack, [expr, 0])`, `b.penalize(rule, slack)`。
    - **独立校验**：`checker._pairing` 同步检查主班 `ctx.code(s, day)` 与听班 `ctx.oncall_by_cell.get((s, day), ())`（与 `ModelBuilder.terms()` 严格对齐）：`mentee_cnt = sum(1 for a in mentees if ctx.has_shift(a, day, code))`，`mentor_cnt = sum(1 for m in mentors if ctx.has_shift(m, day, code))`；若 `mentee_cnt > K * mentor_cnt`，yield 违规，违规量 `amount = mentee_cnt - K * mentor_cnt`。
    - 当 `max_mentees_per_mentor is None` 时，沿用既有逐人 `own <= sum(mentors)` 逻辑（并同步在 `checker._pairing` 支持 `ctx.has_shift` 覆盖听班）。

### 3.3 生效区间资格与孕哺禁忌（AC-03）

- **编译（`ModelBuilder.forbidden_cells` + `_filtered`）**：
  - `forbidden_cells` 返回 `(staff_id, day_idx, code, is_primary)` 或分别处理 `self.x` 与 `self.oncall_x`；
  - 对 `EligibilityParams`：
    - 若 `params.ranges is not None`，仅遍历 `any(r.contains(day) for r in params.ranges)` 的日期 `day`；
    - `mode == "deny"`：对 `self.codes` 与 `self.oncall_codes` 中所有 `code in shifts` 均纳入禁用集合；
    - `mode == "only"`：对 `self.codes` 中 `state == "work" and code not in shifts` 以及 `self.oncall_codes` 中 `code not in shifts` 纳入禁用集合；
  - 正常模式硬规则走域过滤（变量不创建，同时过滤 `self.x` 与 `self.oncall_x`）；诊断模式硬规则走 `b.enforce(sum(cells) == 0, rule)`；软规则逐格计罚。
- **独立校验（`checker._eligibility`）**：
  - 若 `p.ranges is not None` 且当日不在任意区间内，直接跳过（区外不误伤）；
  - 同时检查主班 `ctx.shift(staff_id, day)` 与当日全部 `ctx.oncall_by_cell.get((staff_id, day), ())`。
- **诊断（`diagnose._Blocker.rule_reason`）**：同步支持 `params.ranges` 区间判定。

### 3.4 单日工时上限与连续休息（AC-04）

- **`T06` `window="day"`**：
  - 编译与独立校验均对 `p.window in ("horizon", "day")` 仅使用窗内日期轴（无需历史尾部）；
  - `_counter_windows("day", positions, dates, None)` 返回 `[([pos], True) for pos in range(b.n)]`；
  - `checker._windows("day", axis, None)` 返回 `((day,), True)`；
  - `basis="minutes"` 仅求和 `primary` 班种 `paid_minutes`（听班 `paid_minutes=0` 不计入）。
- **连续休息**：维持 `ONCALL_ONLY` 的 `state="oncall_only"`、`counts_as_rest_day=False`、`counts_as_work_day=False`，确保 `T06(rest_days)`、`T07(rest)`、`T13(states=["rest"])` 均不把仅听班日计为休息日。

### 3.5 48 小时夜班间隔（AC-05：`T05.min_shift_interval`）

- 设阈值 `limit = timedelta(hours=p.min_interval_hours)`，选中班种集合 `night_codes = resolve_shifts(p.shifts, problem)`。
- **统一外部夜班匹配谓词（解决跨病区异代码归集）**：
  - `matches_external_night(rec, selected_codes, index) := (rec.shift_code in selected_codes) or (rec.shift_code not in index.shifts and bool(rec.segments))`。
- **外部有效夜班集合（按人）**：
  1. 直接消费已剔除 `replaced_assignment_ids` 的 `index.external_nights_for_staff(s)` 中满足 `matches_external_night(rec, night_codes, index)` 的全部记录（同时涵盖窗前、窗后及同窗兄弟病区异代码夜班），解析精确 `(ext_start, ext_end)`（优先 `rec.segments`，空则回落 `index.shifts[rec.shift_code].segments`）；
  2. 对 `history.tail` 中 `d < horizon.start` 且 `tail_code ∈ night_codes` 的记录：仅当 `(s, d, "primary")` 未被 `history.external_published_nights` 原始记录覆盖时，作为补充外部夜班纳入，杜绝双重计数。
- **编译（`ModelBuilder._transition` 中 `TransitionMinShiftInterval` 分支）**：
  - 预计算窗内班种 `(c1, c2, day_delta)` 冲突表（`day_delta ∈ [0, ceil(min_interval_hours/24) + 2]`）：
    - 当 `day_delta == 0` 时，仅枚举 `c1 < c2` 且跳过同为 `primary` 槽位的班种对（同日 `T01` 互斥且避免软模式重复计罚 2 次）；
    - 取 `shift_bounds(c1, base_day)` 得 `(s1, e1)`、`shift_bounds(c2, base_day + day_delta)` 得 `(s2, e2)`；
    - 规范排序使 `(sa, ea)` 为较早开始者、`(sb, eb)` 为较晚开始者；若 `sb - ea < limit` 则 `(c1, c2, day_delta)` 冲突；
  - 对每人 `s`：
    1. **窗内 vs 窗内**：对 `0 <= d1 <= d2 < n`、`day_delta = d2 - d1`，每对命中冲突表的 `(d1, c1)` 与 `(d2, c2)`（`d1 == d2` 时已由 `c1 < c2` 去重），若 `v1` 与 `v2` 均存在，调用 `b.le([v1, v2], 1, rule)`；
    2. **窗内 vs 外部（窗前 + 窗后 + 同窗异病区）**：对窗内每个 `(d, c)`（`c ∈ night_codes`）及每条外部有效夜班 `(ext_start, ext_end)`，若两者的 `later_start - earlier_end < limit`，调用 `b.le([v], 0, rule)`（若同一 `(d, c)` 与多条外部夜班冲突，逐条调用以与独立校验的违例次数严格一致）。
- **独立校验（`checker._transition` 中 `TransitionMinShiftInterval` 分支）**：
  - 对每人 `s` 收集窗内所有已排 `night_codes` 安排（主班 + 听班）及其实际 `(start_dt, end_dt)`，与上述外部有效夜班列表合并；
  - 枚举所有无序对 `(a, b)`（至少一条在窗内），按开始时间排序后若 `later.start - earlier.end < limit`，yield 1 条 `Violation`（`amount=1`，消息包含实际间隔小时/分钟与要求阈值）。

### 3.6 自然月有效夜班上限（AC-06：`T06.include_external_published_nights=True`）

- 对 `T06(basis="shifts")` 同步对齐 `checker._counter` 与 `ModelBuilder.terms()`：独立校验在统计某日 `shifts` 匹配数时，除主班 `ctx.code(s, d)` 外，同步计入 `ctx.oncall_by_cell.get((s, d), ())` 中命中 `selected` 的听班安排。
- 当 `include_external_published_nights=True` 时，对每个被求解窗触及的自然月 `(year, month)`（如 `2026-10-28..2026-11-03` 触及 `(2026, 10)` 与 `(2026, 11)`）：
  - **外部计数 `ext_count(s, year, month)`**：
    - 统计 `index.effective_external_nights()` 中满足 `rec.staff_id == s`、`rec.date.year == year`、`rec.date.month == month` 且 `matches_external_night(rec, counted, index)` 的记录条数（跨病区同人异代码记录自然归集；被 `replaced_assignment_ids` 剔除的旧记录不计；窗后同月已发布记录自然计入；跨午夜班次按 `rec.date` 班次归属日计数；不叠加 `history.tail` 杜绝重复）；
  - **窗内项 `horizon_terms(s, year, month)`**：
    - 统计所有 `d ∈ horizon` 且 `(d.year, d.month) == (year, month)` 且 `is_employed(s, d)` 的 `counted` 班种变量（含主班与匹配听班）；
  - **编译（统一无分支线性表达）**：
    - 合并项 `all_terms = [1] * ext_count + horizon_terms`；
    - 上限 `p.max`：`b.le(all_terms, p.max, rule)`（统一覆盖 `ext_count > p.max` 与软/硬模式，软违规 slack 精确等于 `max(0, ext_count + sum(horizon_terms) - p.max)`）；
    - 下限 `p.min`（若配置）：与独立校验共用完全一致的守卫条件——当且仅当该自然月所有日期均落入求解窗且人员全月在册（`len(horizon_month_days) == calendar.monthrange(year, month)[1]` 且 `len(employed) == len(horizon_month_days)`）时执行 `b.ge(all_terms, p.min, rule)`。
  - **独立校验**：
    - 独立统计 `total = ext_count + sum(horizon matches in (year, month))`；若 `total > p.max`，yield `Violation(..., amount=total - p.max)`；若配置 `p.min` 且满足上述完全一致的完整月+全月在册守卫且 `total < p.min`，yield `Violation(..., amount=p.min - total)`。

### 3.7 `engine/src/nsched_engine/solve.py` & `diagnose.py` 多班闭环补齐

- `SolveResult` 新增字段 `oncall_assignments: tuple[OncallAssignment, ...] = ()`（默认值保持旧调用方 100% 兼容）；
- `_Values` 新增 `oncall_cells: dict[tuple[str, int, str], int] = field(default_factory=dict)`；
- `_capture_values` 同步读取 `builder.oncall_x`；`_apply_values_hint` 同步 hint `builder.oncall_x`；
- `solve()` 提取 `oncall_assignments` 后调用 `evaluate_schedule(problem, roster, oncall_assignments=oncall_assignments)` 做独立校验；
- `stats` 新增 `"oncall_variables": len(builder.oncall_x)`；
- `diagnose.py::_Oracle._solve` 同步提取 `oncall_assignments` 并调用 `evaluate_schedule`。

---

## 4. API 迁移 `0015`、快照贯通与 S29 治理映射

### 4.1 最小化纯函数迁移 `0015_s30_constraint_snapshot_helpers.py`

**为什么确需迁移（零表/零列改动，仅 2 个只读 `SECURITY DEFINER` 函数）**：
1. S27 RLS 禁止 `scheduler_specialist` 读取他人 `staff_pregnancy_lactation`；若无受控只读函数，排班专员在 `validate`/`save`/`solve-jobs` 中将绕过孕哺硬禁排（违反原则 2.2 与 PRD §17.4）。
2. S27 RLS 禁止单病区 `head_nurse` 读取兄弟病区 `roster_version`；若无受控只读函数，单病区护士长无法按 AC-06 归集同人跨病区当月已发布夜班。
3. 零新表、零新列、无数据变更，`0015 -> 0014` 降级仅执行 `DROP FUNCTION`，**100% 无损**。

**函数 1：`effective_ward_restriction_windows(p_ward_id uuid, p_start date, p_end date)`**
- `LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public`；`REVOKE ALL FROM PUBLIC; GRANT EXECUTE TO nsched_app`。
- 函数内强制 `app_current_tenant()` 非空且 `p_ward_id = ANY(app_read_ward_ids())`（fail-closed，越权返回空集）。
- 查询 `staff_pregnancy_lactation pl JOIN staff s ON s.id = pl.staff_id AND s.tenant_id = pl.tenant_id AND s.ward_id = pl.ward_id`，条件：`pl.tenant_id = v_tenant AND pl.ward_id = p_ward_id AND pl.terminated_at IS NULL AND pl.start_date <= p_end AND pl.end_date >= p_start AND s.archived_at IS NULL`。
- **仅返回** `(staff_code text, start_date date, end_date date)` —— 绝不返回 `status_type`、`termination_note`、`name`、`phone`。

**函数 2：`published_external_night_assignments(p_ward_id uuid, p_range_start date, p_range_end date)`**
- `LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public`；`REVOKE ALL FROM PUBLIC; GRANT EXECUTE TO nsched_app`。
- 函数内强制 `app_current_tenant()` 非空且 `p_ward_id = ANY(app_read_ward_ids())`（fail-closed）。
- **查询窗口（防跨月 48h/96h 间隔漏扫）**：调用方（`snapshot.build`）按 `margin_days = ceil(night_interval_hours / 24) + 2` 计算：
  `p_range_start = min(first_month_start, horizon_start - margin_days)`，
  `p_range_end = max(last_month_end, horizon_end + margin_days)`，确保求解窗紧邻月末/月初时两侧跨月已发布夜班全部纳入。
- **夜班识别口径**：关联源病区 `shift_type`（若该班种已归档或缺失则回落 `solve_input.problem->'shift_types'`），统一按 `(st.is_night OR 'night' = ANY(st.tags))` 判定夜班（兼容 S29 `is_night=true` 与老病区仅靠 `'night'` 标签的班种）。
- **人员关联与替换扣重**：取本病区活跃人员（`s.code`, `s.employee_no`），在同租户内匹配同 `staff.id`（本病区其他周期及当前周期旧发布）或同非空 `employee_no`（跨病区同人已发布周期），扫描 `schedule_period p JOIN roster_version rv ON rv.period_id = p.id AND rv.version = p.published_version`（时间区间与 `[p_range_start, p_range_end]` 相交），全量展开满足夜班判定的已发布记录；
- **回落 `assignment_id` 长度合规**：当旧版本 `rv.assignments IS NULL` 需从 `rv.cells` 还原时，生成的回落 ID 固定为 `legacy:{left(replace(p.id::text, '-', ''), 12)}:{staff_code}:{to_char(work_date, 'YYYYMMDD')}`（保证长度 `<= 64` 且满足 `Ident` 正则，跨病区/跨周期全局唯一）；
- 返回 `(staff_code text, assignment_id text, work_date date, shift_code text, slot text, segments jsonb, source_ward_id uuid, source_period_id uuid, source_version integer)`。
- 快照层将全部返回记录写入 `history.external_published_nights`，并将其中 `source_period_id == str(period["id"])` 的 `assignment_id` 写入 `history.replaced_assignment_ids`，实现完全可追溯的替换扣重（评审决定 #2）。

**S23 同步**：
- `api/src/nsched_api/upgrade_preflight.py` 与 `tools/dev/upgrade_rehearsal.py` 的 `HEAD_REVISION` 推进至 `"0015"`，新增 `0015 -> 0014` 无损降级演练步骤。

### 4.2 S29 `rule_governance_switch` 4 硬开关 + 5 参数逐项映射表

- `api/src/nsched_api/domain/rule_governance.py::resolve_effective_governance` 补充返回 `"has_configured_row": bool(rows_by_key)`，供快照层精确判定继承链是否存在显式治理配置行；
- `api/src/nsched_api/domain/snapshot.py::build` 的 `ward` 查询补充 `tenant_id` 列（`SELECT tenant_id, timezone, config_version FROM ward WHERE id = %s`），调用 `resolve_effective_governance(conn, ward["tenant_id"], ward_id)`，映射如下：

| # | S29 治理键 | 引擎快照映射目标 | 生成规则 ID / 属性 | 激活条件与向后兼容边界 |
|---|---|---|---|---|
| 1 | `pregnancy_prohibition_enabled` | 有效窗口 → 硬 `T03(mode="deny", ranges=[...])` 禁排夜班（`is_night` / `night` 标签）、`oncall_tier2` 及 `high_risk` 标签班种（若 `oncall_tier3` 亦带 `is_night` 或 `night` 标签则一并覆盖；纯非夜班三值按 PRD §17.1 仅禁夜班/二值/高危） | `gov-restrict-<staff>-<idx>`，`business_label="受限班次禁排"`（脱敏） | 开关为 `true`、存在有效窗口且解析出的禁排班种非空时注入（避免 `EMPTY_SELECTION`）；老测试无孕哺行零影响 |
| 2 | `independent_duty_check_enabled` | 无独立值班资质人员（标签含 `intern`/`trainee`/`no_night`/`实习生`/`进修生`）→ 硬 `T03(mode="deny")` 禁排夜班及二值/三值 | `gov-independent-duty` | 开关为 `true` 且存在无独立资质人员与目标禁排班种时注入 |
| 3 | `emergency_tier2_tier3_enabled` | `ScheduleProblem.emergency_allow_tier2_tier3` | 顶层布尔字段（`false` 时省略） | 始终同步；`false` 省略保持旧指纹不变 |
| 4 | `department_load_balance_enabled` | `Snapshot.governance_effective["department_load_balance_enabled"]` | 3A 预留元数据，不改单病区求解目标 | S30 仅记录透传，3A 联合求解消费 |
| 5 | `night_interval_hours` | 硬 `T05(kind="min_shift_interval", shifts=夜班集合, min_interval_hours=值)` | `gov-night-interval` | `has_configured_row` 为 `true`（或 `apply_default_governance=True`）且病区有夜班班种时注入 |
| 6 | `monthly_night_max` | 硬 `T06(basis="shifts", window="month", shifts=夜班集合, max=值, include_external_published_nights=True)` | `gov-monthly-night-max` | 同上；同步装配 `history.external_published_nights` 与 `history.replaced_assignment_ids` |
| 7 | `daily_work_minutes_max` | 硬 `T06(basis="minutes", window="day", max=值)` | `gov-daily-work-max` | 同上（或有孕哺受限人员时对受限人员执行） |
| 8 | `consecutive_night_max` | 硬 `T07(shifts=夜班集合, max_run=值)` | `gov-consecutive-night-max` | `has_configured_row` 为 `true`（或 `apply_default_governance=True`）且病区有夜班班种时注入 |
| 9 | `mentor_capacity` | 硬 `T08(mode="mentor", staff_a={"ids": intern_codes}, staff_b={"ids": mentor_codes}, shifts=工作班, max_mentees_per_mentor=值, allow_empty=True)` | `gov-mentor-capacity` | 只要病区存在实习生（`NON_COVERAGE_LABELS`）即注入；0 名合格带教时 `staff_b.ids=[]` 使 `K * 0 = 0` 精确硬拦截（严格满足 AC-02） |

补充说明：
- `domain/config.py::engine_staff(row)`：
  - 若 `row["labels"]` 与 `NON_COVERAGE_LABELS = {"intern", "trainee", "实习生", "进修生"}` 相交，输出 `"counts_for_coverage": False`；
  - **不**向 `engine_staff["labels"]` 注入任何合成标签（彻底杜绝污染旧指纹或引发 `UNKNOWN_LABEL`），`gov-mentor-capacity` 直接通过 `staff_a.ids` / `staff_b.ids` 精确引用人员代号。
- `domain/config.py::engine_shift(row, on_date=...)`：
  - 快照侧统一按 `{s["code"] for s in shifts if s.get("is_night") or "night" in s.get("tags", ())}` 识别夜班班种集合（不篡改原有 `tags`，保持旧指纹稳定）。
- `domain/diagnosis.py::STRUCTURAL_REASONS`：补充 `route_a.overlap`、`route_a.whitelist`、`route_a.emergency_required`、`route_a.oncall_not_rest`、`route_a.placeholder_without_oncall` 的中文护理语言标签。

---

## 5. 52 人 × 14 天规模观测设计（AC-08）

在 `engine/src/nsched_engine/benchmarks/procurement.py` 新增：
- `build_icu52_s30_scale_fixture() -> ProcurementBenchmarkCase`：
  - 基于 `build_icu52_multi_ward_scenario()` 展开全部 **52 人 × 14 天**（`2026-11-02..2026-11-15`，`ICU-A` 26 人 + `ICU-B` 26 人，各自池覆盖，不跨区调剂，明确标注 3A 待定项）；
  - 启用全部 S30 2B 约束：`enforce_segment_overlap=True`、路线 A 听班（`SB`/`T2`/`T3`/`ONCALL_ONLY`）、实习生 `counts_for_coverage=False` + `T08(max_mentees_per_mentor=2)`、生效区间孕哺禁忌 `T03(ranges)` + 独立夜班资质、单日工时上限 `T06(day, 720)`、48h 夜班间隔 `T05(min_shift_interval, 48)`（含窗前已发布夜班）、自然月夜班上限 `T06(month, max=8, include_external_published_nights=True)`（含跨月/前期外部夜班）；
  - 更新 `provenance.implemented_in_engine` 纳入全部 2B 规则，并从 `deferred_to_slices` 移除已交付的 `mentor_1_to_2_capacity`、`exact_48h_night_gap`、`cross_month_effective_night_dedup`、`nursing_dept_locked_templates`。
- 扩展 `observe_benchmark_case` 的 `model_size` 输出增加 `"oncall_variables"` 与 `"template_deltas"`（取自 `result.trace.model_samples[0].template_deltas`）。
- 运行并保存观测结果至 `docs/results/s30-icu52-scale-observation.json`。

---

## 6. 变更文件清单

| 层级 | 文件 | 变更摘要 |
|---|---|---|
| 引擎模型/校验/指纹 | `engine/src/nsched_engine/problem/{models.py,validate.py,fingerprint.py}`、`templates/params.py`、`index.py` | 扩展 `Staff`/`History`/`ScheduleProblem`、`T03.ranges`、`T05.min_shift_interval`、`T06.day/external_nights`、`T08.max_mentees_per_mentor` 与零破坏规范指纹 |
| 引擎编译/校验/求解 | `engine/src/nsched_engine/compile/model_builder.py`、`check/checker.py`、`solve.py`、`diagnose.py` | 分别实现编译与独立校验、补齐 `solve.py` 多班提取与 `evaluate_schedule` 闭环 |
| 引擎基准/测试 | `engine/src/nsched_engine/benchmarks/procurement.py`、`engine/tests/property/test_cross_validation.py`、新增 `engine/tests/s30/` | 固定边界例、S30 属性交叉验证与 52×14 规模观测 |
| API 迁移/快照/诊断 | `api/src/nsched_api/migrations/versions/0015_s30_constraint_snapshot_helpers.py`、`domain/{config.py,rule_governance.py,snapshot.py,diagnosis.py,workbench.py}`、`api/src/nsched_api/upgrade_preflight.py`、`tools/dev/upgrade_rehearsal.py` | 纯函数迁移 `0015`、`has_configured_row`、S29 4 开关 + 5 参数快照贯通、脱敏孕哺与跨病区夜班归集、S23 升至 `0015` |
| API 测试与观测产物 | 新增 `api/tests/test_s30_full_date_constraints.py`、更新 `api/tests/test_upgrade_preflight.py`、`docs/results/s30-icu52-scale-observation.json` | 真实隔离 PostgreSQL API 集成测试与 52×14 观测落盘 |
