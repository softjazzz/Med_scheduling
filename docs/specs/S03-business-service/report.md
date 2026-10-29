# S03 业务服务基础 — 完成报告

> **2026-10-24 AC-24 测法修订：** 只读预览预热 1 次后测 5 次中位数（< 2 秒），每次均检查响应状态、50 人创建预览及无错误；提交的原单次起止/请求/断言不变。三轮专项预览中位数 11.83 / 12.49 / 10.08ms，辅助函数红绿及完整门禁凭据见[本轮报告](../../stage-reports/2026-10-24-perf-test-hardening.md)。以下原报告及历史数值不改。

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-08 |
| 结论 | **S03 完成**：28 条验收标准都有对应测试；api 共 45 个测试全部通过 |
| 需求来源 | 桌面调研（PRD Q10）；产品决策 S03-Q1–Q9 均标注为假设 |

## 1. 交付物

| 交付物 | 位置 |
|---|---|
| 数据库迁移：表、行级安全、权限 | `api/src/nsched_api/migrations/versions/0001_s03_core.py` |
| 应用骨架：trace_id、RFC 9457 错误、认证、科室授权、幂等、审计 | `app.py`、`errors.py`、`auth.py`、`idempotency.py`、`audit.py`、`db.py` |
| 人员、班种、规则集、模板、Excel 导入的 API | `routes/`、`domain/` |
| 本机 PostgreSQL 实例管理 | `pgcluster.py`；测试夹具 `tests/conftest.py`；开发脚本 `tools/dev/pg.py` |
| 管理命令（建租户、院区、科室、用户、签发令牌、演示数据） | `cli.py` |
| 检查脚本覆盖 api | `tools/check.ps1`、`tools/check.sh` |

## 2. 验收标准对照

| AC | 内容 | 证据（`api/tests/`） |
|---|---|---|
| AC-01 | 空库迁移到最新 | `test_database.py::test_migrations_run_on_an_empty_database` |
| AC-02 | 行级安全 | `test_rls_hides_everything_without_tenant_and_other_tenants_rows`、`test_rls_blocks_writes_into_another_tenant` |
| AC-03 | 规则集版本、审计不可改、不可删 | `test_append_only_tables`（4 个组合） |
| AC-04 | 401 | `test_auth_errors.py::test_missing_invalid_revoked_and_expired_tokens_are_401`、`test_inactive_user_is_401` |
| AC-05 | 无权科室 403 | `test_foreign_sibling_and_missing_wards_are_403` |
| AC-06 | 护士只读 | `test_nurse_can_read_but_not_write` |
| AC-07 | 拒绝身份字段 | `test_identity_fields_in_body_are_rejected` |
| AC-08 | 必须带幂等键 | `test_staff_and_writes.py::test_writes_require_an_idempotency_key` |
| AC-09 | 重放、键复用、并发只执行一次 | `test_replay_returns_the_first_result_without_reexecuting`、`test_same_key_with_a_different_request_is_rejected`、`test_concurrent_identical_requests_execute_once`（4 个线程）、`test_failed_operations_can_be_retried_with_the_same_key` |
| AC-10 | 版本冲突、并发修改恰好一个成功 | `test_stale_version_is_409_and_concurrent_updates_have_one_winner` |
| AC-11 | RFC 9457、trace_id | 所有错误断言都经过 `conftest.assert_problem`；`test_every_response_has_a_trace_id` |
| AC-12 | 唯一冲突 409、意外异常 500 不泄露 | `test_unique_violations_are_409_with_specific_codes`、`test_unexpected_errors_are_500_without_internals` |
| AC-13 | 人员增改归档 | `test_staff_crud_and_codes`、`test_staff_field_validation`、`test_staff_of_another_ward_is_not_reachable` |
| AC-14 | 班种，用引擎规则校验 | `test_config.py::test_shift_type_crud_and_engine_validation` |
| AC-15 | 修改不得破坏规则集 | `test_config_changes_cannot_break_the_rule_set` |
| AC-16 | 配置版本 | `test_staff_crud_and_codes`、`test_shift_type_crud_and_engine_validation` |
| AC-17 | 规则集不可变版本 | `test_rule_set_versions_are_immutable_and_need_the_current_version` |
| AC-18 | 错误阻止、周期相关为警告 | `test_rule_errors_block_and_period_issues_warn` |
| AC-19 | 配对、个人规则需要理由 | `test_pairing_and_individual_rules_need_a_reason` |
| AC-20 | 只校验不保存 | `test_rule_errors_block_and_period_issues_warn` |
| AC-21 | 导入模板 | `test_import_templates.py::test_template_download` |
| AC-22 | 预览逐行报错、不写库 | `test_preview_reports_row_errors_and_writes_nothing` |
| AC-23 | 提交整体生效、需要配置版本 | `test_commit_is_all_or_nothing_and_versioned`、`test_import_rejects_bad_files` |
| AC-24 | 50 人 2 秒内 | `test_fifty_staff_import_is_fast` |
| AC-25 | 四种模板 | `test_config.py::test_templates` |
| AC-26 | 每种模板 + 30 名合成人员能排出班表 | `test_each_template_solves_for_a_synthetic_ward[apn / long_day_night / apcn / icu]`：硬规则违规为 0，耗时 1–20 秒 |
| AC-27 | 审计 | `test_audit_trail`（含"审计记录不含姓名"） |
| AC-28 | 独立的临时实例 | `test_cluster_is_private_and_local`；夹具结束时停止并删除 |

## 3. 验证证据

- **完整检查**：`tools/check.ps1` 同时检查 engine 和 api，包括 ruff、格式、pyright（0 错误）和 pytest。结果见提交说明。
- **测试先行的情况，如实说明**：
  - 认证和错误处理：先写测试，确认失败（模块不存在），再实现。
  - 数据库迁移、幂等、规则集校验：实现和测试几乎同时写出，没有严格做到先观察到失败。为此补做了变异检查，确认这些测试能发现问题。

**变异检查：**

| 改动 | 结果 |
|---|---|
| 迁移中不开启行级安全，并给规则集版本表加 `UPDATE`/`DELETE` 权限 | 4 个测试失败 |
| 幂等记录不比较请求哈希 | 被抓到 |
| 归档人员时不检查规则集 | 被抓到 |
| 不要求理由 | 被抓到 |

**测试发现的真实缺陷：** 模板中的规则编号原来直接由班种代码生成（如 `cov-白`），不符合引擎的编号格式，"长白/夜"和"AP卡N"两个模板根本无法套用。AC-26 的测试抓到了这个问题，已改为英文编号。

## 4. 与计划的偏差（已回写文档）

1. **SQLAlchemy 只用于迁移**：运行时直接用 psycopg 3 写 SQL，这样事务、行级安全的会话变量和 `SKIP LOCKED` 都更直接。架构文档第 2 节已相应修订。
2. **人员代号永不复用**：唯一索引覆盖已归档的人员，因为班表和历史数据靠代号引用人员；工号允许被归档人员的再入职记录复用。
3. **D 盘空间不足**：D 盘只剩约 250 MB，api 的虚拟环境放在 `%LOCALAPPDATA%\nsched\venv-api`，开发数据库放在 `%LOCALAPPDATA%\nsched\pgdata`。检查脚本会自动设置。
4. **本机的 Claude 桌面应用会重定向 `%LOCALAPPDATA%`**：在本会话中，上述目录实际位于 `AppData\Local\Packages\Claude_…\LocalCache\Local\nsched`。如果你在自己的终端运行，会在真正的 `%LOCALAPPDATA%` 下重新建一份环境（从 C 盘的 uv 缓存硬链接，几乎不占空间）。

## 5. 风险与未完成项

| 项 | 说明 | 建议 |
|---|---|---|
| 认证是临时方案 | 令牌由管理命令签发，没有登录界面 | 微信登录和医院统一认证接入时换发同样的令牌（S11 / 试点前） |
| 敏感原因字段加密 | 本切片不存储原因，暂未实现加密 | 规则记忆库（S05）引入原因字段时一起实现 |
| 模板参数是假设 | 人数、上限都是按 30 人科室估的 | M0 访谈时校准 |
| 规则编辑界面 | API 支持任意规则，但还没有界面 | 规则编辑界面在 S08 之后的切片中实现；AI 访谈（S05/S06）也会生成规则草案 |

## 6. 环境清理

- 测试用的临时 PostgreSQL 实例随测试结束自动停止并删除。
- 开发实例（端口 55432）冒烟测试后已停止，数据保留在 `%LOCALAPPDATA%\nsched\pgdata`，`tools/dev/pg.py reset` 可删除。
- 本机已有的 PostgreSQL 18 服务（端口 5432）没有连接，也没有修改。
