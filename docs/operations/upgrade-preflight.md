# 升级预检与合成恢复演练

本页说明 S23 的两个工具：只读预检 `nsched_api.upgrade_preflight`，以及只在本机临时实例上运行的合成演练 `tools/dev/upgrade_rehearsal.py`。

两者都不迁移、不维护、不删除、不重发 AI 消息、不停止或重启服务。预检报告"就绪"只代表指定租户和科室在检查那一刻的状态。它不能证明整个数据库、其他科室或将来都处于停写状态，也不能替代部署侧的备份保管、DSH 状态核对和境内部署确认。

## 1. 只读预检

```
python -m nsched_api.upgrade_preflight before-upgrade|before-resume \
    --tenant <UUID> --ward <UUID> --confirm-stopped --report <新文件>
```

### 输入

- **目标库**：只从 `NSCHED_OWNER_DSN` 读取，与维护工具使用同一套目标检查。端口必须显式给出且不是 5432；必须是单一主机、owner 角色，不能是应用角色，不能用 `service`。
- **密钥**：从 `NSCHED_PRIVACY_ACTIVE_KEY_ID` 和 `NSCHED_PRIVACY_KEYS_JSON` 读取，要与 API 和 worker 使用同一套受管 keyring。
- **报告路径**：必须是新文件。路径已存在时，工具在连接数据库之前就拒绝（`PREFLIGHT_REPORT_EXISTS`），已有文件不会被改动。
- **参数错误**：缺少 `--confirm-stopped`、参数不合法或目标被拒绝时，都在连接之前退出。输出只有固定错误码，不回显 DSN、密钥、库里的文字或异常栈。

### 检查方式

工具在一个可重复读、只读的事务里检查，连接超时和语句超时都是 5 秒。

| 检查 | 拦截码 | 说明 |
|---|---|---|
| schema 不在 0007–0011 之内 | `PREFLIGHT_SCHEMA_UNSUPPORTED` | 报告只写 `unrecognized`，不回显库里的版本字符串 |
| 本数据库还有其他连接 | `PREFLIGHT_CONNECTIONS_ACTIVE` | 统计 `pg_stat_activity` 中本库除自己以外的所有后端，包括空闲的连接池连接。owner 看不到其他角色的 `backend_type`，所以无法只挑出业务服务的连接，这是保守拦截。工具不终止任何连接 |
| 有排队中或运行中的生成作业 | `PREFLIGHT_JOBS_ACTIVE` | 整库统计，因为一个 worker 服务所有科室。只报告，不取消、不改状态 |
| `before-resume` 时 schema 还不是 0011 | `PREFLIGHT_SCHEMA_UPGRADE_REQUIRED` | |
| 有待维护的旧明文 | `PRIVACY_MAINTENANCE_REQUIRED` | 复用维护扫描 |
| 有无法分类的历史副本，或规则、提议的封套无法验证 | `PRIVACY_REVIEW_REQUIRED` | 维护扫描的保守结论，原样沿用，不加白名单 |
| 预览或冻结发送的密文打不开（缺历史密钥、密钥错误、被篡改） | `PRIVACY_DATA_UNAVAILABLE` | |
| 有已开始但未确认的发送 | `PREFLIGHT_SEND_RECOVERY_REQUIRED` | 见第 3 节 |

两个阶段的区别：

- **`before-upgrade`**：检查目标、停写状态，以及当前密钥能否生成新封套。结构可以升级时给出 `can_upgrade: true`，但 `can_resume` 永远是 false。这个阶段不验证还不存在的私密字段。
- **`before-resume`**：要求 schema 是 0011。它对指定科室运行维护扫描，并用配置的 keyring 打开该科室所有预览和冻结发送的密文。旧会话（`privacy_version=0`）只计数（`legacy_sessions`），不拦截，也不会被当成已审核过的会话。

### 报告

报告只包含：固定字段、UUID 范围、计数、拦截码和检查时间。`all_copies_clean` 永远是 false。

退出码：就绪为 0，被拦截或被拒绝为 2。

## 2. 合成恢复演练（只用于开发）

```
uv run --project api python tools/dev/upgrade_rehearsal.py --report <新文件>
```

工具只接受 `--report` 一个参数。它启动时先清掉除 `NSCHED_PG_BIN` 以外的所有 `NSCHED_*` 和 `PG*` 环境变量，然后用本机 PostgreSQL 程序在系统临时目录下新建一个 `nsched-rehearsal-*` 私有实例。实例只监听 127.0.0.1 的随机端口，绝不使用 5432。它不接受外部 DSN、已有数据目录或已有备份，也不读取宿主上的业务、bridge 或隐私配置。密钥是本次随机生成的，报告里不包含密钥值。

### 演练步骤

| 步骤 | 内容 |
|---|---|
| 升级与维护 | 在 0007 合成旧数据（带私密备注的规则版本、带原话的提议、旧会话）；用 `pg_dump` 备份；真实迁移到 0011；维护前护士长读取被拦截；预检要求维护；`privacy_maintenance` 先 dry-run 再 apply；维护后护士长能读到原文，护士只能看到安全投影；业务身份字段不变；旧会话的新发送被拒绝；预检就绪 |
| 备份恢复 | 维护后的库 `pg_dump`/`pg_restore` 到新库：schema、密文和业务行逐行一致，源库不受恢复影响；密钥轮换后保留旧密钥可以读取，缺旧密钥或密钥错误被拒绝；升级前的备份恢复成 0007 原样；把源库的维护清单套用到恢复出的库会被拒绝，重新 dry-run 后才能维护 |
| 降级拒绝 | 0011→0010、0010→0009、0009→0008、0008→0007，每项在各自恢复出的副本上、带着对应的状态执行。降级被拒绝后，版本和数据都保留，逐项报告 |
| 发送恢复 | 受控 bridge 收到消息后丢失回执；数据库备份后恢复到新库；预检要求先恢复发送；客户端用同一个幂等键重试；bridge 收到相同的 request_id、文本和上下文，只产生一个用户回合 |

### 结果怎么读

- `status: passed` 只代表这些合成检查通过。报告固定写 `production_ready: false` 和 `all_copies_clean: false`。
- **发送恢复**只证明 request_id 去重这一重试合同，不证明真实 DSH 日志的持久性。
- **恢复后的预检**仍会因为 HTTP 发送产生的幂等缓存而报 `PRIVACY_REVIEW_REQUIRED`。这是维护扫描有意的保守结论，实际结果写在报告的 `observed` 字段里，演练不会为了得到"就绪"去清理缓存。
- **清理**：工具会先停止自己的实例，再删除本次的临时目录。实例停不下来、或目录不在预期位置时，目录会保留，并在报告里如实写明（`kept_*`）。

## 3. 升级顺序建议

1. 停止 API 和 worker 的写入；等排队中、运行中的作业结束或取消（由操作者通过业务流程完成，预检不会代劳）。
2. 运行 `before-upgrade`，直到就绪。
3. 做数据库备份，并确认 keyring 另行妥善保管。
4. 迁移到 0011。
5. 按[旧字段维护](privacy-maintenance.md)流程，先 dry-run、人工审核，再 apply。
6. 运行 `before-resume`，直到就绪；如果拦截原因是有意保守的历史副本，要人工审核，不能删除记录来换取就绪。
7. 出现 `PREFLIGHT_SEND_RECOVERY_REQUIRED` 时：用原预览、同一个幂等键重试确认，不要新建预览重发。真实环境里，是否只产生一个回合取决于 DSH 的持久去重。

不要在存在发送状态、私密封套或预览时直接降级：迁移会拒绝降级，应该恢复兼容的备份。
