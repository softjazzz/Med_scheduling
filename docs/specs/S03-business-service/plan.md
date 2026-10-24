# S03 业务服务基础 — 实施计划

引用：[系统架构](../../design/architecture.md) 第 2–4、6、7 节。本文只写本切片的增量。

## 1. 代码结构

```text
api/
  pyproject.toml            依赖精确锁定；引擎以路径依赖引入
  alembic.ini、migrations/  迁移（SQL 写在迁移脚本里，含行级安全策略和权限）
  src/nsched_api/
    app.py                  FastAPI 应用工厂、中间件（trace_id）、异常处理
    settings.py             配置（数据库连接串等，来自环境变量）
    db.py                   连接池；每个请求一个事务，事务内设置租户会话变量
    errors.py               ApiError、RFC 9457 响应、数据库异常映射
    auth.py                 令牌校验、当前用户、科室授权、角色检查
    idempotency.py          幂等记录
    audit.py                审计写入
    ids.py                  UUIDv7
    routes/                 me、wards、staff、shift_types、rule_sets、imports、templates、audit
    domain/
      config.py             读取科室配置，组装成引擎可用的形式
      rules.py              规则集校验（调用引擎 parse_problem，区分错误和警告）
      templates.py          四种科室模板
      staff_import.py       Excel 解析、逐行校验、差异计算
    cli.py                  管理命令：建租户、院区、科室、用户、签发令牌；生成演示数据
  tests/
    conftest.py             临时 PostgreSQL 实例、迁移、每个测试前清空数据
```

## 2. 本地 PostgreSQL（AC-28）

- 程序位置：环境变量 `NSCHED_PG_BIN`；未设置时依次尝试 `PATH` 和 `D:\Program Files\PostgreSQL\18\bin`。
- 测试：会话级夹具用 `initdb` 在系统临时目录（C 盘）创建实例，只监听 `127.0.0.1` 的随机空闲端口，本机信任认证，不设密码；建两个角色：
  - `nsched_owner`：表的所有者，运行迁移；
  - `nsched_app`：应用使用，没有 `BYPASSRLS`，不是表的所有者，所以行级安全对它生效。
- 每个测试前用所有者角色 `TRUNCATE` 全部业务表。
- 结束时 `pg_ctl stop` 并删除目录。
- 开发：`tools/dev/pg.py start|stop|reset|seed` 在 `%LOCALAPPDATA%\nsched\pgdata` 管理一个开发实例（端口 55432），数据只有合成数据。
- 由于 D 盘空间不足，`api` 的虚拟环境放在 `%LOCALAPPDATA%\nsched\venv-api`（通过 `UV_PROJECT_ENVIRONMENT`），uv 缓存也在 C 盘，可以硬链接，基本不占空间。检查脚本自动设置。

## 3. 数据库结构

所有业务表都有 `tenant_id`，行级安全策略为 `tenant_id = current_setting('app.tenant_id', true)::uuid`（未设置时为空，读不到任何行）。

| 表 | 主要字段 | 说明 |
|---|---|---|
| `tenant` | id、name | 没有行级安全，应用角色只读 |
| `site` | id、tenant_id、code、name | 院区；`(tenant_id, code)` 唯一 |
| `ward` | id、tenant_id、code、name、timezone、config_version、rule_set_version | 科室；两个版本号分别是配置版本和规则集当前版本 |
| `ward_site` | ward_id、site_id、tenant_id | 科室关联的院区 |
| `app_user` | id、tenant_id、display_name、role、active | 无行级安全（认证时还不知道租户），应用角色只读 |
| `user_ward` | user_id、ward_id、tenant_id | 用户可访问的科室；无行级安全，只读 |
| `api_token` | token_hash、user_id、tenant_id、expires_at、revoked_at | 只存 SHA-256；无行级安全，只读 |
| `staff` | id、ward_id、code、employee_no、name、labels[]、pools[]、sites[]、employment_start/end、target_minutes、long_absences（JSONB）、version、archived_at | 姓名只在这张表 |
| `shift_type` | id、ward_id、code、display_name、color、state、segments（JSONB）、paid_minutes、tags[]、site、counts_as_rest_day、counts_as_work_day、sort_order、version、archived_at | |
| `rule_set_version` | ward_id、version、rules（JSONB）、note、created_by、created_at | 只追加；主键 `(ward_id, version)` |
| `audit_event` | id、ward_id、actor_user_id、action、target_type、target_id、detail（JSONB）、trace_id、at | 只追加 |
| `idempotency_record` | user_id、key、request_hash、status_code、body、created_at | 主键 `(user_id, key)` |

**唯一性：** 人员的代号和工号在科室内唯一，只对未归档的人员生效（部分唯一索引）；班种代号同理。

**权限：** 应用角色对 `rule_set_version`、`audit_event` 只有 `SELECT, INSERT`（AC-03）。

## 4. 请求处理

1. 中间件生成 `trace_id`，写入响应头和所有错误体。
2. 认证依赖：解析 `Authorization: Bearer`，查令牌和用户（无行级安全的表）。
3. 打开事务，`SET LOCAL app.tenant_id`，之后的查询都受行级安全约束。
4. 科室授权：路径中的 `ward_id` 必须在用户的科室列表中；写操作要求 `head_nurse`。
5. 写操作：`Idempotency-Key` → 在同一事务中先插入幂等记录占位（`ON CONFLICT DO NOTHING`），插入成功才执行业务，最后写回响应；插入冲突时读取已有记录，比较请求哈希后重放或报错。并发的相同请求会在插入时等待前一个事务结束，因此只执行一次。业务出错时整个事务回滚，占位一起撤销，可以安全重试。
6. 乐观并发：`UPDATE ... WHERE id = :id AND version = :expected`，影响 0 行时再区分 404 和 409。规则集保存：`UPDATE ward SET rule_set_version = v + 1 WHERE rule_set_version = v`。
7. 请求体模型都设 `extra='forbid'`，因此身份字段无法传入（AC-07）。

## 5. 规则集的存储与校验

- 每条规则存为 `{rule: <引擎 RuleInstance>, meta: {source_level, reason}}`；`source_level` 为国家 / 医院 / 科室 / 个人。
- 校验：用科室当前在册（未归档）的人员和班种，加一个 28 天的占位周期，组装成 `ScheduleProblem` 调用 `parse_problem`。返回的问题中，`UNKNOWN_LABEL`、`UNKNOWN_POOL`、`EMPTY_SELECTION`、`DATE_OUT_OF_HORIZON` 是警告，其余为错误；路径从 `rules[i]` 映射回请求中的规则编号。
- 人员 / 班种修改时，在同一事务中用修改后的配置重新校验当前规则集，出现新的错误则回滚并返回 409（AC-15）。

## 6. Excel 导入

- 列：工号、姓名、代号（可空，自动分配 `S###`）、层级、技能标签、人员池、可去院区、在册开始、在册结束、周期目标工时（小时）。
- 人员池使用中文名：轮转 / 固定行政班 / 专职夜班，对应 `rotating` / `fixed_admin` / `fixed_night`。
- 多值列用中英文逗号或顿号分隔。
- 预览不需要幂等键；提交需要幂等键和 `expected_version`（科室配置版本）。

## 7. 测试策略

2026-10-24 按[计时测试整改任务书](../../plans/2026-10-24-perf-test-hardening.md)修订 AC-24 的只读预览测法：使用 `api/tests/timing.py` 的公开辅助函数，先以可注入时钟验证预热/样本/异常合同，再改真实 HTTP 测试。写入提交的原单次计时保留，生产代码不变。跨切片红绿、三轮复测及完整门禁统一记录在[本轮报告](../../stage-reports/2026-10-24-perf-test-hardening.md)。

- 每条验收标准对应 `tests/` 中的测试，用 FastAPI 的 TestClient 走完整的 HTTP 路径，连接真实的 PostgreSQL。
- 并发测试用两个线程同时发请求。
- 行级安全测试直接以应用角色连接数据库。
- 模板测试（AC-26）用合成人员调用引擎求解。
