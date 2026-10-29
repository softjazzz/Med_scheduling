# S19 隐私存储与发送边界

2026-10-12，用户确认采用逐条发送前预览。本设计补充 architecture/ai-harness，S19 验收优先；不扩展 S06/S09。

## 发送合同

- `POST /wards/{ward}/ai/sessions/{session}/message-previews` 接受 `{text, private_note?}`。文本1–2000字，私密备注最多2000字；空白文本拒绝。仅会话所有者且有写权限可调用。
- 在业务服务代号化，返回 `{id, model_text, expires_at}`；不调用 bridge，不建立模型消息。界面展示实际 model_text，提示检查患者、外科室人员及健康/家庭原因。private_note 不出现在预览、标题、模型上下文或工具结果。
- 预览绑定 tenant/ward/user/session；随机 UUID，不允许客户端指定。数据库保存实际 model_text 和备注的认证密文，使用服务器时钟10分钟有效期。标题使用通用“排班对话”，不保存未经审核的输入。
- `POST .../messages` 改为仅接受 `{preview_id}`，extra forbid；不再接受直接 text 或 confirmed=true。确认从数据库取回完全相同的 model_text；再次编辑必须创建新预览。旧调用方要显式迁移，不能暗中自动确认。
- 错会话/用户/科室返回404；首次领取前已过期返回409 `AI_PREVIEW_EXPIRED`。领取提交后允许恢复，不受原10分钟期限阻断；bridge request_id固定为`user_preview_<预览UUID>`，新的HTTP幂等键也不能启动第二模型回合。首次领取短事务原子绑定HTTP键并持久化发送快照；同键不同method/path/query/body外发前422，领取提交后失败仍保留键绑定。普通写操作继续使用原run_write单事务。
- 0011新增`send_started_at`、认证加密的`dispatch_payload`（仅model_text/context）、`claim_token`和`claim_until`。60秒有效租约内重复确认409 `AI_PREVIEW_SENDING`；bridge网络等待在事务外，归还全部池连接。bridge失败不标记成功，只释放匹配令牌的领取；重试沿用原text/context/request_id。过期旧领取者不能覆盖新领取者。回执丢失、进程中断或回执落库失败由下一次公开确认在租约过期后恢复，无自动后台重发。
- bridge错误只给固定503 `AI_UNAVAILABLE`；数据库发送状态写入失败给固定503 `AI_SEND_STATE_UNAVAILABLE`。bridge失败后释放领取若也失败，保留租约，不把外部异常串进日志。缓存202仅是确认接口内部键预约，不能直接当bridge回执重放；真正已确认结果的缓存重放才带`Idempotent-Replayed`。恢复依赖既有DSH待处理队列和会话日志的request_id去重，不承诺跨系统所有故障exactly-once；DSH日志丢失或数据库/DSH恢复不一致必须人工核对，不换ID自动发送。
- 预览记录受租户RLS保护，回执短事务写确认时间；私密备注只在本地业务库加密留存，不进入冻结发送快照。0011仅加可空列，旧已确认行不虚构发送快照，旧未确认行仍检查期限。升级先暂停AI确认、迁移后再启用新代码，禁止混跑旧确认实现；降级先锁预览表，存在任何新发送状态便拒绝。恢复兼容备份时须与DSH状态核对；保留旧kid以便解密未完成快照。详细合同和测试见[发送加固计划](../plans/2026-10-27-ai-send-hardening.md)。
- 人工确认不能保证用户未在指令中保留敏感信息；这不是通用自动脱敏承诺。未配置隐私密钥时AI私密流程失败关闭，普通排班不受影响。
- harness提示与新接口同步：歧义只显示候选代号标记，完整标记可交staff_lookup；模型不知道业务侧私密备注或拒绝理由，不应猜测、复述或追问健康/家庭细节。对AI提示的单元检查不等于真实模型遵循性验收。
- 同名/同称呼候选不超过8人时使用`〔待确认人员：S001、S002〕`；超过8人时使用`〔待确认人员组：<规范排序候选代号的SHA256>〕`，避免包括归档人员的历史索引把单个标记无限展开。摘要输入为排序代号数组的UTF-8 JSON（ensure_ascii=False，separators=(',', ':')），使用完整64位十六进制摘要，不含原姓名。组标记不包含姓名、工号或客户端身份；staff_lookup只从当前会话科室的现有候选索引解析并完整返回候选，不截断、不跨科室。候选集合变化或标记不存在时返回`STAFF_CANDIDATES_CHANGED`，要求重新预览或指定人员代号，不能猜测原姓名。
- 既有DSH对话历史可能已经包含旧链路未经审核的文字。0009给ai_session增加privacy_version，旧行保留0，新建会话由服务端写1；不按创建时间猜测安全。版本0会话不得创建预览、确认新消息或自动唤醒，返回`AI_SESSION_PRIVACY_UPGRADE_REQUIRED`并提示新建会话。旧事件不能重试成对旧会话的再次外发；标记终止/跳过但不删除业务提议历史。历史DSH内容不自动读取/清洗/删除，部署时另行受控处置，不能声称新预览追溯清除了旧对话。
- 0010增加`ai_event.suppressed_at`：在构造唤醒上下文之前抑制旧会话事件，`delivered_at`仍为null，`last_error`只记固定错误码。定时claim与即时投递均排除已抑制事件。存在抑制记录时拒绝降级，防止回滚后再次外发；无抑制记录才可恢复旧函数与结构。数据库函数维持既有SECURITY DEFINER、固定search_path和最小执行权限。
- 旧会话的DSH工具回调同样拒绝：避免升级时仍在运行的旧轮次继续查询或创建提议。业务端的人类历史读取不因协议版本被禁止，私密读取仍遵守加密维护和授权要求。

## 存储合同

- 使用精确锁定的 `cryptography==50.0.2` AESGCM（256位），每次随机12字节nonce。封套包含schema/alg/kid/nonce/ciphertext；认证附加数据包含这些固定元信息以及tenant、ward、entity_type、entity_id、field、version，拒绝跨记录搬运。版本及API核对：[PyPI](https://pypi.org/project/cryptography/50.0.2/)、[官方AEAD文档](https://cryptography.io/en/50.0.2/hazmat/primitives/aead/)；不自行实现密码算法，不复用nonce。
- Settings注入active key id及kid到32字节密钥的映射；无默认密钥、无打印、无提交。Database/Conn持有实例cipher，不使用全局可变密钥单例。
- `rule_set_version.private_fields` 和 `proposal.private_fields` 保存私密副本，现有业务字段保持可被引擎独立读取的安全结构。所有规则meta.quote作为原话封存，公开字段始终为null，不因reason_sensitive=false把已加密提议原话复制成正式规则明文。敏感规则的reason使用“个人原因”、label用80字以内结构化摘要；原始entry和note仅在授权读取时还原。提议原话、拒绝理由、preview自由文本同样纳入私密载荷。修改后确认不能因省略标记而将原敏感提议隐式降级为公开；本轮不提供降密操作。
- reason_sensitive=false的业务理由和规则名称仍按现有合同视为公开配置（包括未显式填写标记而采用默认值的情况），不承诺自动识别其中任意敏感文字；原话、版本备注和提议副本的封存不依赖该标记。没有quote、私密备注或敏感标记的纯结构规则仍可在无密钥时保存。
- head_entries默认读取安全业务结构；护士长编辑/确认显式请求私密还原，不可因无密钥而把原文当作已删除。模型和护士永远不解密私密字段。
- 用户填写的规则版本note作为私密文本加密；只有内部调用生成的固定内置模板note可显式作为公开文本，不能由HTTP请求切换。0008新增`rule_set_version.public_note`，默认false，只有上述可信写入才能设true；旧note不据关键词猜为公开。即使规则没有敏感标记/quote，旧note单独存在且无可信公开标记/封套也须先维护，不能绕过私密读取门禁。无密钥仍可读写不含私密备注的结构规则和套用新内置模板；旧敏感明文记录的私密读取/编辑要求先完成维护，护士与引擎仍使用安全业务投影。
- proposal新增private_version，用于可变私密载荷AAD；resolved_entry/resolved_preview记录真正采用的规则，与原草案历史分开。涉及副本的幂等响应使用显式private_response封套；普通响应不依赖加密。
- 旧accepted_modified若没有resolved字段，不将原draft冒充实际采用内容：模型保留状态但返回未记录实际内容的说明和空实际规则；人类界面可看原草案，但明确它是历史原提议并指引查看规则历史。本轮不猜测回填旧resolved，不改写不可变历史。
- 私密幂等缓存v2把完整请求摘要与response一起认证加密，AAD使用固定格式版本2并绑定tenant/ward/user/key；数据库request_hash仅存`v2:`加method/path的公开路由身份摘要，不含query或body，避免以明文SHA256枚举低熵私密理由。同路由重放解密后比较完整摘要，不同路由/科室先比较公开摘要，均保留不匹配422；旧kid在保留旧key时可重放，不要求active key。非v2记录若既有摘要不匹配本次请求仍返回422（保留普通缓存碰撞合同）；相同的旧v1私密封套或旧明文缓存不静默当v2读取，返回`PRIVACY_MIGRATION_REQUIRED`并进入显式维护阻断项。旧有明文摘要的历史风险仍须维护处置，不通过兼容读取声称已消失。
- 缺key返回503 `PRIVACY_KEY_UNAVAILABLE`；坏封套/错上下文返回503 `PRIVACY_DATA_UNAVAILABLE`，不输出底层异常、密文或密钥。
- 外部bridge异常消息可能夹带私密文本或凭据，不写入业务响应、日志或ai_event.last_error；只保留固定错误码和可安全关联的trace/request标识。用合成异常验证，不读取真实日志或密钥文件。已有未被处理的旧last_error不擅自清空，显式维护扫描将未分类原文列为review_required，不能声称新日志处理追溯清除了历史副本。
- 新迁移的降级拒绝保护在同一事务中先按固定顺序锁定受影响表，再检查是否存在私密/已抑制记录，最后才允许删列；不得采用先检查、后等待DDL锁的可竞态顺序。维护操作仍要求停写，数据库保护不依赖操作者恰好停写。
- 迁移0008只加结构，不自动转换现有明文；预览结构使用0009。旧数据需显式维护dry-run/apply，仅转换已有适配与验证的规则/提议存储表示，保持业务版本/确认记录不变。历史求解输入/诊断的敏感副本、无法可靠归属科室的旧私密幂等响应和其他未分类自由文本必须报告并阻断apply；不能擦除label破坏旧fingerprint、猜科室或删除历史记录来冒充清理完成。不能读取或改动任何现有实例；仅在隔离合成测试库验收。上线前备份、密钥托管、历史副本处置和恢复演练是部署门槛，不假称已在现有开发/生产库完成。SQL转换不代表WAL、导出、DSH会话与备份中的明文已物理消失。
- 维护只接受已明确支持的持久化字段；旧规则若混入description、confirmed_by_name等只读展示自由文本，按未分类副本阻断，不能原样投影后宣称无明文。dry-run manifest绑定实际转换及投影实现（含privacy.py、rule_text.py）；apply在锁内重扫并比对，任一记录失败整体回滚。CLI非法参数和底层异常只输出固定错误码，报告不回显参数原文、DSN或业务文本。

## 验收

HTTP/真实浏览器验证权限与确认；FakeBridge检查实际发送内容；直接检查隔离测试库验证原始存储无合成私密标记。修改密文、换AAD、移除密钥应失败。随机密钥由每个测试实例生成，不使用真实凭据。旧13项模型验收仅代表旧链路；新链路没有运行就标待补。
