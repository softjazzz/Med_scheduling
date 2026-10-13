# 全仓审核整改 Implementation Plan

> **For Claude:** 按本仓库 AGENTS.md 和 constitution 执行逐项 TDD。技能可用时使用 executing-plans；不得跳过红灯或直接 git commit。

**Goal:** 修复已确认安全和语义缺陷，补齐验收证据，再恢复S18受控实验。

**Architecture:** 保持引擎/独立校验/业务服务/AI提议边界。服务端负责发布授权、配置一致性、隐私投影和发送确认；前端保留结构化参数。实验仍保持冻结输入、独立评分、原预注册门槛。

**Tech Stack:** Python3.12、FastAPI/PostgreSQL、OR-Tools9.15.6755、React/AntD、DSH0.2.0-rc.2。

## 第一阶段：S19安全与配置完整性

每个子任务：写一个公开入口反例→主代理安排串行运行并记录FAIL→最小实现→原反例及相邻回归PASS→任务勾选（浏览器/完整门禁未完成时不提前勾总验收）。

| 任务 | 修改/新增文件 | RED / GREEN命令与预期 |
|---|---|---|
| 发布锁 | api/domain/publishing、domain/rosters、routes/publishing、routes/rosters，0007迁移；tests/test_publication_guards.py | api环境 python -m pytest tests/test_publication_guards.py -q；先因错误200失败，修复后旧候选409/422，合法流程通过 |
| 历史边界 | api/routes/history.py；tests/test_history_boundary.py | pytest tests/test_history_boundary.py tests/test_history_import.py -q；先未来导入201失败，修复后拒绝且无部分写入 |
| 配置并发 | api/domain/wards.py；routes/staff、shift_types、rule_sets；tests/test_config_serialization.py | pytest tests/test_config_serialization.py -q；先双成功失败，修复后后到请求基于新状态拒绝 |
| 跨日班种 | web/src/pages/ShiftTypes.tsx；web/e2e/shift-day-offset.mjs、run.mjs | 真浏览器预置跨日班→仅改名称→API回读逐字段比较；先offset丢失失败，修复后相等；再测试新增控件 |
| 隐私读取与消歧 | api/domain/proposals、pseudonym、routes/ai、ai/tools；独立隐私测试 | FakeBridge/护士HTTP读取：先敏感明文/错误单人失败，修复后屏蔽与候选代号通过 |
| 发送与加密 | api/settings、隐私存储/预览模块、routes/ai；web/pages/Assistant；0008迁移；专用API/浏览器测试 | 先未确认直发/敏感副本明文失败，修复后确认绑定、密文检查和授权读取通过 |

路径中的api/domain均为api/src/nsched_api/domain，routes同理。加密封套/密钥维护详细设计在实现前补入S19，禁止自制密码算法和静默明文降级。

提交前主代理整合设计、报告、旧切片状态与HANDOFF；所有worker停止编辑后运行 `& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <仓库外消息文件>`。成功后检查git状态和进程，不推送。

## 第二阶段：规则语义、编辑往返与验收补全

2026-10-13进度：第1批已形成[S20](../specs/S20-engine-semantic-repairs/report.md)，T10自然无日期、诊断软规则边界已修复，完整自然月随机验收已补，完整检查通过，受控提交以Git为准。后续从人员/班次复合selector保真开始；修改后提议卡、S15事后文档及S02门槛回写已由S19完成，不重复开发。

S19完成后新建对应规格：T10月度不激活分别修compile/check；诊断排除软规则；补T13完整month随机策略；人员/班次复合selector保真；节假日stale；未保存导航保护；打印科室和发布状态；修改后提议状态；台账日期/取消竞态/导出审计。补S08合成200人浏览器验收、S15事后plan/tasks、S02撤销门槛回写。不得伪造历史TDD或真实医院验收。

## 第三阶段：S18结果验证与原定实验

先修非发布trial状态/controls/telemetry校验、提交身份及跨arm一致性、T13差分、重复实验唯一性、hint准备耗时；保留原始response objective与精确重算值的独立诊断字段。逐项反例先红后绿，不改旧产物。

干净新实现提交后，在无其他重任务时先30人机制，再新目录8arm×3次200人筛选；只有原门槛晋级策略进入baseline加至多两策略的5×5。所有失败保留、不选择性重跑、不改60秒口径、不放宽规则。最终完整门禁和受控提交，不推送。
