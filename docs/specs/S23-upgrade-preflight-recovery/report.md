# S23 升级预检与隔离合成恢复演练：完成报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-28 |
| 分支 | `codex/upgrade-preflight-recovery`（基于 A 分支 `ed75cec`；不推送、不合并） |
| 实施 | Codex 完成规格和预检的前 5 项；Claude 接手完成其余部分 |
| 结论 | 预检和合成演练都已实现。目标测试、相关回归和静态检查都通过。完整门禁以受控提交说明为准 |

## 1. 交付物

| 文件 | 内容 |
|---|---|
| `api/src/nsched_api/upgrade_preflight.py` | 只读预检 CLI |
| `api/src/nsched_api/privacy_maintenance.py` | 公开 `target_dsn`、`check_target`，新增只读的 `inspect_storage`；转换规则和清单约束不变 |
| `api/src/nsched_api/domain/message_previews.py` | 新增 `stored_context(row, field)`：只凭行数据就能构造与发送代码完全相同的加密上下文。`privacy_context` 改为调用它 |
| `tools/dev/upgrade_rehearsal.py` | 合成演练 CLI（只用于开发） |
| `api/tests/test_upgrade_preflight.py`、`api/tests/upgrade_fixture.py` | 预检测试，共 29 项 |
| `api/tests/test_upgrade_rehearsal.py` | 演练测试，共 6 项（一次演练运行，多项断言） |
| `docs/operations/upgrade-preflight.md` | 运维说明 |

## 2. 验收标准对照

| AC | 证据 |
|---|---|
| AC-01 | 不安全目标的 5 种情况、非法参数的 4 种情况：在连接边界（替换后的 `connect_dicts`）证明没有发起连接。已存在的报告先拒绝、内容不变。科室不属于该租户时拒绝且不写报告。未知 schema 不回显。拒绝 5432 是靠目标检查完成的，没有真去连 5432 |
| AC-02 | 0007、0008、0010 只能升级、不能恢复；0011 可以恢复；`before-resume` 在 0007 被拦截；数据库前后不变 |
| AC-03 | 真实的 owner/app 空闲连接会拦截，连接仍可用；排队中、运行中的作业会拦截，作业行不变；已完成的作业不拦截。缺少停写确认时在连接前拒绝 |
| AC-04 | 旧规则需要维护；未分类的幂等记录被拦截，记录不变，键值不回显；被篡改的预览被拦截 |
| AC-05 | 用历史密钥加密的预览、冻结发送和规则：保留旧密钥时通过，缺少时拦截。未确认的发送会拦截，数据完整保留。旧会话只计数 |
| AC-06 | 演练忽略所有宿主上的 `NSCHED_*`/`PG*` 哨兵值（报告和输出里都没有出现）。端口不是 5432。结束后临时目录已删除（`cleanup: removed`） |
| AC-07 | 真实的 0007→0011 升级；维护前读取被拦截（503）；dry-run 后 apply 转换了 2 条；维护后护士长读到原文，护士看不到私密文字；业务身份字段不变；旧会话的发送被拒绝（409） |
| AC-08 | 真实的 `pg_dump`/`pg_restore` 到新库：逐行一致（包括密文），源库不变；保留历史密钥时可读，缺密钥报 `PRIVACY_KEY_UNAVAILABLE`，错密钥报 `PRIVACY_DATA_UNAVAILABLE` |
| AC-09 | 升级前的备份恢复成 0007，原合成记录不变；源库清单套用到恢复出的库时被拒绝（`MAINTENANCE_MANIFEST_STALE`），库没有变化；重新 dry-run 后可以维护 |
| AC-10 | 四项降级 0011→0010、0010→0009、0009→0008、0008→0007，每项在各自带状态的副本上执行，都被拒绝，版本和数据都保留，逐项写在报告的 `downgrades` 字段。到达这些状态时经过的无状态降级是普通迁移，由已有迁移测试覆盖 |
| AC-11 | 回执丢失后返回 503，发送状态被冻结、租约已释放；备份恢复到新库后，预检报 `PREFLIGHT_SEND_RECOVERY_REQUIRED`；用同一个幂等键重试返回 202；bridge 两次收到完全相同的 request_id、文本和上下文，只产生 1 个用户回合；冻结内容不变。恢复后预检仍有 `PRIVACY_REVIEW_REQUIRED`（来自幂等缓存，属于保守阻断），如实写进报告，没有清理缓存 |
| AC-12 | 见第 3、4 节；完整门禁以受控提交说明为准 |

## 3. 运行记录

仓库外日志都在 `D:\LLM\nsched-agent-handoffs\2026-10-28\S23-output\`。Codex 的 `preflight-*.log` 保持原样。

| 日志 | 结果 |
|---|---|
| `claude-baseline.log` | 接手时的基线，5 passed |
| `claude-t1-red.log` / `-green.log` | 1 failed / 18 passed → 19 passed |
| `claude-t2-red.log` / `-green.log` | 3 failed → 22 passed |
| `claude-t3-red.log` / `-green.log` | 4 failed / 3 passed → 29 passed |
| `claude-t4-red.log` / `-green-1.log` | 工具不存在（2 errors）→ 3 passed |
| `claude-t5-red.log` / `-green-1.log` | 1 failed → 4 passed |
| `claude-t6-red.log` / `-green-1.log` | 2 failed / 4 passed → 6 passed |
| `claude-rehearsal-report.json` | 单独运行一次演练：passed，23 项检查全部通过，4 项降级全部被拒绝，`cleanup: removed`，端口 54291 |
| `claude-related-regression.log` | 预检、演练、隐私维护、AI 预览和四个迁移测试，共 86 passed（156.6 秒） |

静态检查：api 和 tools/dev 的 Ruff check、format，Pyright 都是 0 问题；engine 的 Ruff 对 `../tools` 也通过。第一次运行 Pyright 时有几处类型问题，已经修好。

## 4. 偏差、问题与限制

- **演练放在 `tools/dev/`**，不是 `api/src`，原因见 spec 第 2 节。
- **一次环境上的小意外**：有一次在 `api` 目录下运行 `uv run` 时没有设置共享虚拟环境变量，uv 同步了被 git 忽略的 `api/.venv`（卸载 2 个包、安装 5 个包）。仓库内容和共享环境都没有受影响，之后每条命令都显式设置了这个变量。
- **连接统计是保守的**：owner 看不到其他角色的 `backend_type`，所以预检统计的是本库所有其他后端，不能精确识别哪些是业务服务的连接。
- **发送恢复**只证明 request_id 去重这一重试合同，不代表真实 DSH 日志的持久性。
- **保守阻断照旧**：维护扫描对历史副本的保守分类没有改动。真实库很可能因为幂等缓存、审计等历史副本只能得到"被拦截"，需要人工审核。
- **没有做的事**：没有连接或修改任何现有实例（包括 5432）；没有读取密钥目录或 `.env`；没有调用真实模型；没有部署；没有推送。

## 5. 环境清理

- 每次演练都会停止自己的 PostgreSQL 实例，并删除 `nsched-rehearsal-*` 目录（报告里写的是 `removed`）。
- 预检测试用的数据库，在每个测试结束后删除；测试会话结束时，pytest 的临时集群自行停止。
- 交接时没有本轮的测试、门禁或 PostgreSQL 进程残留。
