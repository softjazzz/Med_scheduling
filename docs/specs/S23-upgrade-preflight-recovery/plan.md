# S23 实施计划

引用：本spec；[架构6–8节](../../design/architecture.md)、[隐私边界](../../design/privacy-boundary.md)、[旧字段维护](../../operations/privacy-maintenance.md)、S19 spec/plan及[发送加固](../../plans/2026-10-27-ai-send-hardening.md)。只写运维增量，不修改S22、引擎、依赖或迁移语义。

## 方案选择

仅补手工清单无法证明可恢复；让API启动时自动维护会扩大副作用并违背S19显式确认边界；采用只读预检＋仅生成临时目标的合成演练。schema迁移/维护仍由操作者独立执行，预检只报告。

## 文件和步骤

1. `api/tests/test_upgrade_preflight.py`：先一个公开CLI失败测试，再新增`api/src/nsched_api/upgrade_preflight.py`最小实现。依次补schema/只读、停写、维护阻断、密钥/预览/发送状态红绿。测试专用数据库由独立fixture创建，seed连接先关闭，防止把测试夹具误当活动客户端。需要复用扫描时，仅为`privacy_maintenance.py`增加窄的公开只读接口，保持CLI输出/转换/manifest约束不变。
2. `api/tests/test_upgrade_rehearsal.py`与`api/src/nsched_api/upgrade_rehearsal.py`：公开演练CLI从缺失红灯开始，逐步加入真实临时集群、迁移/维护、备份恢复、HTTP读取、降级保护及发送恢复。复用既有LocalCluster，不接受外部DSN。pg_dump/restore仅作用本次创建的新库。
3. `api/tests/upgrade_fixture.py`（按需）负责测试合成存储，不污染公共conftest；演练自身合成数据构造可拆至`api/src/nsched_api/rehearsal_fixture.py`，与工具逻辑分开。实际PG工具失败只输出固定码，异常原文不出边界。
4. 文档：`docs/operations/upgrade-preflight.md`说明阶段、停写的证据边界、旧kid、manifest目标绑定、恢复和保守阻断；同步privacy-maintenance、隐私设计、HANDOFF和切片索引。
5. 每个目标一个红→最小实现→绿循环，记录仓库外日志。模块完成后相关回归/静态检查；冻结所有写入，最终统一默认完整门禁受控提交。事实补记可以docs模式，不能把专项当全量。不推送。

## 安全与清理

报告只含固定字段/计数；未知schema不回显任意库内字符串；DSN/密钥仅环境注入不进参数。连接/语句/子进程均有界超时。预检用repeatable-read/read-only事务，不取得可授权后续写入的凭证。

合成工具在已解析、已校验前缀的系统临时根下创建专属目录；清理前先停止自己的PG，停止失败则保留目录且报固定清理失败，不能删除运行中数据库。外部PG环境变量不得覆盖本次显式目标。只有本次目标可恢复/删除，原有实例和两个交付工作树不动。

## 执行记录

计划起点 ed75cec。相同意外难题两次有证据尝试仍不能解决时保留证据交回；预期 TDD 红灯不计入。

2026-10-28 执行记录：

- Codex 完成预检的前 5 项红绿后交回。
- Claude 接手完成 T1–T7，红绿日志保存在仓库外 `D:\LLM\nsched-agent-handoffs\2026-10-28\S23-output\claude-*.log`，详见[完成报告](report.md)。
- 与计划的两处偏差：
  - 演练工具改放在 `tools/dev/upgrade_rehearsal.py`（原因见 spec 第 2 节）；
  - 演练的合成数据构造写在工具内部，没有另建 `rehearsal_fixture.py`。
