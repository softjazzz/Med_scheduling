# S27（1A）组织、人员与授权 — 完成报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-11-23 |
| 状态 | **已实现并通过专项受控门禁**（非全量门禁；本地分支 `codex/s25-aurora-workbench`，未推送） |
| 规格基线 | `e33fe4c`（[spec.md](spec.md)、[plan.md](plan.md)、[tasks.md](tasks.md)） |
| 提交序列 | `e33fe4c`（规格定稿与架构同步，docs）→ `589a9a7`（T1 迁移 `0013`、24 表双层 fail-closed RLS 与 S23 升至 `0013`，focused）→ `29f5eb7`（T2 五角色统一授权、专员管理与 S26 `service_scope` 真实鉴权，focused）→ 本次提交（T3–T4 人员单条编辑、孕哺生命周期、全量 `nurse` 脱敏与收口报告，focused） |

## 1. 交付物与改动范围

| 阶段 | 主要文件 | 内容 |
|---|---|---|
| T1 迁移与双层 RLS | `0013_s27_org_staff_auth.py`、`db.py`、`admin.py`、`worker.py`、`ai/gateway.py`、`upgrade_preflight.py`、`tools/dev/upgrade_rehearsal.py` | 新增 `department`/`user_org_scope`/`staff_pregnancy_lactation`，扩展 `ward`/`app_user`/`staff` 与复合唯一/外键；24 表双层 fail-closed RLS（含 `ai_event` 经 `ai_session` 继承）；全仓 `db.tx` 迁至单次覆写事务 GUC；`DROP+CREATE` 升级 `claim_solve_job`/`claim_ai_events` 保留 `0010` 抑制条件；S23 head 推进至 `0013`（含 `0013->0012` 降级拒绝） |
| T2 角色、专员与 S26 归属 | `auth.py`、`domain/org.py`、`routes/org.py`、`routes/me.py`、`domain/rosters.py`、`routes/rosters.py`、`idempotency.py`、`audit.py`、`cli.py`、`ai/tools.py` | 统一 `load_principal` 与细粒度能力拆分（排班写权与隐私读权解耦）；`GET /org/tree`、按职称/工号检索专员候选、专员授权与撤销末条自动降回 `nurse`（零残余权限）；S26 `resolve_assignments` 接入真实组织拓扑与写权鉴权，移除 `ward_scope` 静默覆写 |
| T3 人员、孕哺与全接口脱敏 | `domain/pregnancy.py`、`routes/staff.py`、`routes/me.py`、`domain/config.py`、`domain/staff_import.py`、`routes/{rosters,jobs,periods,publishing,rule_sets,wards,history,staff_import,ledgers}.py`、`domain/{ledgers,statistics}.py` | 人员单条编辑（`phone`/`job_title`/`mentor_qualified`，审计无手机号明文）；孕哺登记/时区到期推导/提前终止（CAS + 防重叠）；`GET /me/restrictions` 兼容专员本人；三档 `staff_out` 投影与全量 `nurse` 侧信道封堵（草稿/`diff`/`solve-jobs`/`quality`/他人 `explain`/`candidates`/`audit-events`/`patterns`/导入预览），`statistics` 与 `statistics.xlsx` 改出 `scheduled_minutes` 且保留 S21G 审计 |

## 2. 验收标准与红→绿证据对照

| AC | 覆盖内容 | 红灯证据 | 绿灯测试文件 |
|---|---|---|---|
| AC-01 | 组织树与迁移 `0013`（有状态降级拒绝、干净回溯、S23 head `0013`） | T1.1 缺 `department` 与 `0013`（1 failed, 13 errors） | `api/tests/test_org_rls.py`、`test_upgrade_preflight.py`、`test_upgrade_rehearsal.py`、`test_ai_send_migration.py` |
| AC-02 | 双层 fail-closed RLS（空 GUC 0 行、同大科读/异大科写阻断、`ai_event`、孕哺含专员本人、防自提权、复合外键） | T1.1 仅设 `tenant_id` 返回 1 行 | `api/tests/test_org_rls.py`、`test_database.py` |
| AC-03 | 五角色统一解析、同大科读取、默认只读越权写 `403 ROLE_FORBIDDEN`、异范围统一 `403 WARD_FORBIDDEN` | T2.1 4 failed（`/me` 空 wards、`session_scope` None 等） | `api/tests/test_org_authorization.py`、`test_auth_errors.py`、`test_ai.py`、`test_cli.py` |
| AC-04 | S26 `service_scope` 真实鉴权（`department`/`campus` 正例保留原归属，`head_nurse` 与无权/仅读范围 `403 FORBIDDEN_SERVICE_SCOPE`，`/validate` 同等拦截） | T2.1 `spec_icu` 403 `WARD_FORBIDDEN` | `api/tests/test_org_authorization.py`、`test_multi_assignment_roundtrip.py` |
| AC-05 | 排班专员候选筛选、授权与撤销自动降回 `nurse` 零残余权限、非护理部 `403`、跨租户 `403 ORG_SCOPE_FORBIDDEN` | T2.1 `/admin/specialist-candidates` 404 | `api/tests/test_org_authorization.py` |
| AC-06 | 人员单条编辑（手机号/职称/带教）、CAS/幂等/非法格式、审计无手机号、`engine_staff`/AI 不含敏感字段、旧 10 列导入兼容 | T3.1 5 failed（`KeyError: 'phone'`、`PATCH` 422 等） | `api/tests/test_staff_pregnancy_privacy.py`、`test_staff_and_writes.py`、`test_import_templates.py`、`test_ai.py` |
| AC-07 | 孕哺登记、时区自动到期、提前终止 CAS/防重、重叠 `409`、非本病区 `head_nurse` `403` | T3.1 `/pregnancy-lactation` 404 | `api/tests/test_staff_pregnancy_privacy.py` |
| AC-08 | 孕哺 4 类合法角色与专员本人可见、全量接口 `nurse` 剥离能级/手机号/孕哺/`paid_minutes`/`note` 并封堵全部侧信道 | T3.1 同上 | `api/tests/test_staff_pregnancy_privacy.py`、`test_privacy_boundaries.py`、`test_rule_privacy_storage.py`、`test_proposal_privacy_storage.py` |
| AC-09 | 既有单病区回归与 S21G `statistics.xlsx` 审计不退化 | 各阶段专项回归全绿 | `test_workbench_api.py`、`test_publishing.py`、`test_export_audit.py`、`test_ledgers.py`、`test_quality_explain.py` |

## 3. 实际验证范围、未运行项与环境清理

- **已实际运行并验证**：
  - 全程采用 Swarm 模式（均使用 Gemini 4 Neon High：`spec-architect`、`org-rls-dev`、`auth-scope-dev`、`staff-privacy-dev` + 独立只读 `qa-reviewer`，T1/T2/T3 三轮审查均 **0 项 P1 / 0 项 P2**）；
  - `engine` 与 `api` 的 `ruff check`、`ruff format --check`、`pyright` 全部 0 错误；
  - 累计在隔离临时 PostgreSQL 上串行通过 T1（11 文件 107 passed）、T2（10 文件 75 passed）、T3（19 文件 159 passed），本次受控提交实际复跑范围见提交说明 `Check-Run:`。
- **未运行项（不冒充全量通过）**：
  - 未运行默认全量门禁（`tools/check.ps1`）、完整浏览器 E2E（`web/e2e/run.mjs`）、`perf_200` 及 WSL `harness/check.sh`；待阶段一（1A/1B/1C）全部完成后串行执行一次完整全量门禁收口。
- **环境清理与安全边界**：
  - 全部测试使用合成数据与临时隔离 PostgreSQL 实例，测试退出后自动清理，未连接或修改本机 5432，未调用真实模型，未推送或合并。

## 4. 待定边界（PRD §17.9）

- `spec.md §7` 登记的 OQ-1..OQ-6（跨院区/大科审批节点、默认 `nursing_dept` 是否直接写单病区排班、专员跨区复制开关的业务策略、小程序实名绑定流程等）继续按 §17.9 管理，待院方口径确认后在 2A/2C/4A/4B 落地。
