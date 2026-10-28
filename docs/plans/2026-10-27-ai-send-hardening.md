# AI send hardening Implementation Plan

**Goal:** 公开确认等待 bridge 时归还全部池连接，保留人工预览、跨请求互斥和相同 request_id 恢复。

**Architecture:** 仅确认接口使用两阶段发送；普通 run_write 原子性不变。首次 run_write 在同一个短事务中持久绑定 HTTP 幂等键并领取预览；已有预约的重试另外以短事务重新检查／领取。预览行以令牌围栏保护，事务外 prompt，短事务记录回执。无后台服务。

**Tech Stack:** FastAPI、psycopg、PostgreSQL、既有 AESGCM 封套、受控 FakeBridge。

任务书授权本会话逐项实施；不提交、不推送，不启动额外代理。

## 方案与文件边界

- 仅移出 prompt：失去跨请求互斥，不采用。
- 独立连接持有 advisory lock：仍占用数据库连接，不采用。
- 采用持久化领取／租约；修改 domain/message_previews.py、routes/ai_previews.py、test_ai_previews.py；增加迁移0011及专项迁移测试。S19 spec/plan/tasks归A；不改共享 idempotency.py、worker.py、gateway.py、harness 或公共夹具。

## 状态机、恢复与升级合同

- ready：confirmed_at/send_started_at为空；首次领取前检查10分钟有效期、身份、会话协议和认证密文。
- sending：首次领取持久化 send_started_at、加密 dispatch_payload（仅 model_text/context）、claim_token、claim_until。事务提交之后才允许外发；request_id固定 user_preview_<UUID>。有效租约内重复确认409 AI_PREVIEW_SENDING，用户可用原键重试；不会持数据库连接等待。
- retryable：bridge失败只释放匹配令牌的领取，不标记成功，不清除首次人工确认与发送快照。重试不因原预览到期而失去恢复能力，始终重放相同 text/context/request_id。错误只给固定AI_UNAVAILABLE。
- accepted：bridge回执后短事务写 confirmed_at 和 session 时间；以后确认返回202 accepted，无外发。
- 租约60秒（正常HttpBridge超时10秒）；进程中断／提交确认失败时，保留发送快照，租约到期后由下一次公开确认恢复。没有自动后台重发；用户必须重试。旧领取者只可按原令牌完成或释放，不能覆盖新领取者。租约过期后极慢旧请求与新请求可能同时到达bridge，依赖既有DSH同request_id去重（待处理队列＋会话日志）；不声称数据库与外部系统跨所有故障 exactly-once。DSH日志丢失、恢复不一致或去重合同失效需人工核对，不能换ID自动发送。
- HTTP幂等键在首次领取提交时永久绑定 method/path/query/body；若首次领取事务本身失败则预约也回滚，尚未外发。领取提交后的发送失败，同键只能重试同一请求。缓存202是内部预约记录，确认路由绝不直接重放为成功，必须继续检查预览状态；实际重新投递不标Idempotent-Replayed，仅已确认结果的缓存重放带此头。普通写操作仍走原run_write单事务。与普通写操作跨路由复用同键仍422，在外发前拒绝。
- 数据库领取或回执提交失败给固定503 AI_SEND_STATE_UNAVAILABLE；bridge失败时释放领取若也失败，只保留租约等待恢复，仍返回固定AI_UNAVAILABLE，不串联记录外部异常原文。
- 0011仅加可空列，不回填虚构发送；0009旧confirmed行照常成功，旧未确认行仍受原有效期保护。升级需暂停AI确认、完成迁移再启用新代码，不能混跑旧确认实现。降级先锁表，有任何新发送状态则拒绝，避免丢失恢复记录或使预约缓存被旧代码冒充成功；恢复兼容备份须与DSH状态人工核对。密钥轮转保留旧kid以便解密冻结快照。

## 逐项红绿

1. 公开HTTP慢bridge暂停时把池缩至1；普通staff读取须在bridge释放前完成，先观察失败，再实现迁移/两阶段发送（AC-11）。
2. 将旧观察pg_locks的并发验收改为公开冲突／重试：第二请求在bridge仍暂停时完成409；第一次完成后原键重试202；模型仅一轮。保留同键不同body/跨路由拒绝、桥接失败及权限隐私断言（AC-07/11）。
3. 受控bridge已接收后丢回执，跨过预览有效期重试仍重放同ID和全部发送内容；验证进程中断／租约到期／旧令牌围栏，确认提交失败恢复（AC-11）。时间为可注入边界；隔离数据库故障/中断注入不模拟业务状态机。
4. 迁移升级旧行和降级保护，相关AI/隐私回归、Ruff、Pyright串行执行。每条命令、时间、退出码、失败及未运行项写仓库外 A-output/redgreen.log。全量门禁由主目录集成后统一运行。
5. git add -A 后原生git diff --cached --binary --output生成changes.patch，交base.txt、report-draft.md；不提交、不推送。

## 执行记录口径

独立红绿覆盖连接占用、bridge失败且释放失败的异常泄漏、回执提交失败的结构化错误、预约重试错误标记为缓存重放。并发公开冲突／重试、租约围栏、领取提交回滚、密文篡改、旧已确认行、真实子进程终止恢复及迁移回滚并发为核心实现后的保护回归，不追认它们都曾独立红灯。真实进程测试仅终止本用例启动的临时API，桥接受控、数据库隔离；没有调用真实模型。
