# S27（1A）组织、人员与授权 — 任务清单

每个阶段均按“合成夹具红灯测试 → 最小实现 → 绿灯回归”推进；不连接本机 `5432`，所有数据库测试使用临时隔离 PostgreSQL 实例与全合成数据。完成后勾选并注明对应 AC。

## 0. 规格评审与设计同步

- [x] T0.1 完成 `docs/specs/S27-org-staff-authorization/{spec.md,plan.md,tasks.md}` 只读评审与修订（落实 5 项 P1 与 4 项 P2），确认全部 AC、可观察失败用例与 §17.9 待验边界无遗漏（AC-01–AC-09）。
- [x] T0.2 同步登记 `docs/specs/README.md` 索引与 `docs/design/architecture.md` 组织/RLS 增量，走 `--mode docs` 受控提交（AC-01–AC-09）。

## 1. 迁移 `0013`、真库双层 RLS 与 S23 预检演练

- [x] T1.1 新建 `api/tests/test_org_rls.py`，构建“两院区（`CAMPUS_A`/`CAMPUS_B`）、同大科两病区（`DEPT_ICU`: `A1`/`A2`）、异大科一病区（`DEPT_SURG`: `B1`）、异院区一病区（`C1`）+ 异租户（`X1`）”合成夹具，先写**真库 RLS 红灯测试**：
  - 未设 `app.tenant_id` 或未设 `app.read_ward_ids` 时 `SELECT` `ward`/`department`/`staff`/`ai_event`/`staff_pregnancy_lactation` 均返回 `0` 行（fail-closed）（AC-02）；
  - `read_ward_ids={A1, A2}` 时直查 `ward`/`staff`/`ai_event` 仅见同大科 `A1`/`A2`，不可见同租户 `B1`/`C1` 与异租户 `X1`（AC-02）；
  - `write_ward_ids={A1}` 时向 `A2`/`B1`/`C1`/`X1` 写 `staff` 被 PostgreSQL RLS `WITH CHECK` 抛 `InsufficientPrivilege` 阻断（AC-02）；
  - `nurse`（`actor_staff_id=S002`）与 `scheduler_specialist`（`actor_staff_id=S002`）直查 `staff_pregnancy_lactation` 均不可见 `S001` 行；`actor_staff_id=S001`（不论 `nurse` 或 `scheduler_specialist`）可见本人行（AC-02、AC-08）；
  - 非 `nursing_dept` 角色直连 `INSERT`/`UPDATE user_org_scope` 或调用 `promote_specialist_role`/`demote_specialist_if_no_grants` 企图自提权被 RLS / 函数校验阻断；跨租户/跨病区外键插入 `user_org_scope`、`staff_pregnancy_lactation` 被复合外键拒绝（AC-02）；
  - `0013 -> 0012` 有状态降级拒绝（存在 `department` / `user_org_scope` / `staff_pregnancy_lactation` / 新角色时原子报错且保留数据）与干净库可回溯且 `claim_ai_events` 保持 `0010` 抑制条件（AC-01）。
- [x] T1.2 编写迁移 `api/src/nsched_api/migrations/versions/0013_s27_org_staff_auth.py`（新表/新列、复合外键、GUC 函数、双层 RLS 含 `ai_event`、`resolve_user_org_scopes`、`promote_specialist_role`/`demote_specialist_if_no_grants`、`DROP+CREATE` 升级 `claim_solve_job`/`claim_ai_events` 保留 `suppressed_at IS NULL`、固定锁序降级守卫），全仓迁移 53 处 `db.tx(...)` 调用（含 `message_previews.py`、`ai_previews.py`、`shift_types.py`、`ai/gateway.py::deliver_for_proposal`、`worker.py`）、`admin.py` 与 `conftest.py`（`ALL_TABLES`），使 T1.1 与 `test_database.py` 转绿（AC-01、AC-02）。
- [x] T1.3 推进 S23 预检与演练至 `0013`：更新 `upgrade_preflight.py`、`tools/dev/upgrade_rehearsal.py`（含 `0013->0012` 降级拒绝与 `rehearsal_down_0012` 先降回 `0012` 再测 `0012->0011`）、`test_upgrade_preflight.py`、`test_upgrade_rehearsal.py`，验证 `before-resume` 阻断 `0012` 且演练全项通过（AC-01）。

## 2. 五角色授权、排班专员选取与 S26 `service_scope` 真实鉴权

- [x] T2.1 新建 `api/tests/test_org_authorization.py`，基于主合成拓扑夹具先写**公开 API 红灯测试**：
  - 同大科读取与越权写阻断：默认只读 `dept_head_nurse`（仅持 `department` `read`）可读 `A1`/`A2` 及对应 `/org/tree`，访问 `B1`/`C1`/`X1`/不存在 UUID 统一 `403 WARD_FORBIDDEN`；默认只读 `dept_head_nurse` 与默认未获写权的 `nursing_dept` 尝试写 `A1` 人员或班表返回 `403 ROLE_FORBIDDEN`（AC-03）；
  - **P1 失败与正例（S26 `service_scope` 真实鉴权）**：
    - 获授 `DEPT_ICU` `write` 的 `scheduler_specialist`（及同样获显式 `write` 的管理者）在 `A1` 提交 `oncall_tier2` + `service_scope=(department, DEPT_ICU)` 保存成功且回读保留 `department` 归属（验证不再静默覆写为 `ward`）；获授 `CAMPUS_A` `write` 的专员/管理者提交 `oncall_tier3` + `service_scope=(campus, CAMPUS_A)` 保存回读成功（AC-04）；
    - `head_nurse`（`A1`）提交 `department`/`campus`/`A2` 仍返回 `403 FORBIDDEN_SERVICE_SCOPE`；专员提交异大科 `DEPT_SURG`、异院区 `CAMPUS_B`、异租户 `DEPT_X` 或仅读未授写的 `CAMPUS_A` 均返回 `403 FORBIDDEN_SERVICE_SCOPE` 且不建新版本；`primary` 指定 `department` 返回 `422 ASSIGNMENT_INVALID`；`POST .../rosters/validate` 同等拦截越权归属且拒绝 `nurse`（AC-04）；
  - 排班专员全流程与撤销无残余权限：护理部按 `job_title` + `employee_no` 检索候选 → 将病区 `A1` 的 `nurse` 授予 `DEPT_ICU` 写权（`allow_cross_ward_copy=false`）→ 其可写 `A1`/`A2`、被拒 `B1` → 撤销最后一条授权后自动降回 `nurse`，再访 `A2` 返回 `403`，访 `A1` `/staff` 立即恢复普通护士脱敏视图且 `solve-jobs/input` 返回 `403`（零残余专员权限）；非护理部调用候选/授权/撤销返回 `403 ROLE_FORBIDDEN`；跨租户 `scope_id` 返回 `403 ORG_SCOPE_FORBIDDEN`；对 `nursing_dept` 授权返回 `422 INVALID_GRANT_TARGET`（AC-05）。
- [x] T2.2 实现 `auth.py` 统一 `load_principal` 与细粒度能力拆分（解耦写权与隐私读权）、`ai/gateway.py` 复用 `load_principal`、`idempotency.py`/`audit.py` 适配 `TenantScope`、`routes/org.py`、`routes/me.py`、`domain/wards.py`、`cli.py`、`ai/tools.py`，以及 `domain/rosters.py::resolve_assignments` + `routes/rosters.py` 的 S26 真实鉴权接线，使 T2.1、`test_multi_assignment_roundtrip.py`、`test_auth_errors.py`、`test_ai.py`、`test_cli.py` 全绿（AC-03–AC-05、AC-09）。

## 3. 人员单条编辑、孕哺生命周期与护士敏感字段剥离

- [x] T3.1 新建 `api/tests/test_staff_pregnancy_privacy.py`，先写**公开 API 红灯测试**：
  - 人员单条编辑：`PATCH /wards/{w}/staff/{id}` 修改与清空 `phone`、`job_title`、`mentor_qualified`，验证 CAS `409`、幂等键、非法手机号 `422`、`audit_event.detail` 不含手机号明文、`engine_staff` 与 AI `staff_lookup` 不含 `phone`/孕哺（AC-06）；
  - 孕哺限制生命周期：本病区 `head_nurse` 登记 `pregnancy`/`lactation` → `end_date == today` 仍 `active=true` → `end_date < today` 自动到期 `effective_state="expired", active=false` → 人工提前终止（CAS `409`、重复终止 `409`）立即 `terminated` → 重叠登记 `409` → 非本病区 `head_nurse` 登记/终止返回 `403`（AC-07）；
  - **P1 失败用例（孕哺隐私与全接口脱敏矩阵）**：
    - 孕哺可见性：`nurse_self` 及获授 `scheduler_specialist` 的本人（经 `/me/restrictions`）、本病区 `head_nurse`、本大科 `dept_head_nurse`、`nursing_dept` 返回 `200`；同病区 `nurse_peer`、其他 `scheduler_specialist`、异病区 `head_nurse`、异大科 `dept_head_nurse`、异租户用户返回 `403`（AC-08）；
    - `nurse_peer` 调 `GET /staff` 与 `GET /staff/{S001}` 返回 `200` 且严格剥离 `labels`（能级）、`phone`、`job_title`、`target_minutes`、`long_absences`、`pregnancy_lactation`、薪酬字段；调 `GET /rosters/{published}` 返回 `200` 且剥离 `paid_minutes`/`note`/`locks`、返回 `scheduled_minutes`；调 `GET /publications` 剥离 `note`；调 `GET /statistics` 剥离 `paid_minutes` 改出 `scheduled_minutes`；调未发布草稿返 `403 ROSTER_NOT_PUBLISHED`（AC-08）；
    - **全侧信道堵死**：`nurse_peer` 调 `rosters/{a}/diff/{b}`、`solve-jobs`、`solve-jobs/{id}`、`solve-jobs/{id}/input`、`/quality`、他人 `/explain`、`/cover-candidates`、`/swap-candidates`、`/audit-events`、`/patterns`、`POST /rosters/validate`、导入预览均返 `403 ROLE_FORBIDDEN`；`GET /requests` 仅返回本人；`GET /rule-set/attention` 与 `/rule-notes` 绝不泄露私密规则原话/敏感理由；`GET /ai/proposals` 只读投影正常返回 `200`（不触发写 RLS 报错）且不泄露私密文本；`GET /statistics.xlsx` 保持 `200` 且记审计且不含敏感字段（AC-08、AC-09）。
- [x] T3.2 实现 `domain/pregnancy.py`、`routes/staff.py` 扩展与三档投影、`domain/config.py`、`domain/staff_import.py` 可选列兼容，以及全部既有路由（`rosters.py`、`jobs.py`、`periods.py`、`publishing.py`、`rule_sets.py`、`ai.py` 无写权实时投影过期、`wards.py`、`history.py`、`staff_import.py`、`ledgers.py`/`statistics.py`）的权限与脱敏收口，使 T3.1 与既有隐私/人员/导出测试全绿（AC-06–AC-09）。

## 4. 验收与收口

- [x] T4.1 串行执行静态检查（ruff / pyright）与受影响 API 回归（含 `test_org_rls.py`、`test_org_authorization.py`、`test_staff_pregnancy_privacy.py`、`test_database.py`、`test_auth_errors.py`、`test_staff_and_writes.py`、`test_import_templates.py`、`test_ai.py`、`test_export_audit.py`、`test_privacy_boundaries.py`、`test_rule_privacy_storage.py`、`test_proposal_privacy_storage.py`、`test_multi_assignment_roundtrip.py`、`test_upgrade_preflight.py`、`test_upgrade_rehearsal.py` 等）并核对无临时进程/端口残留（AC-01–AC-09；全量门禁留待阶段一收口）。
- [x] T4.2 编写 `docs/specs/S27-org-staff-authorization/report.md`（记录红绿日志、AC 对照、真库 RLS 证据、S23 演练结果与 §17.9 待验边界），按 `AGENTS.md` 走受控提交，不推送。
