# S20 引擎语义整改与验收报告

日期2026-10-13；基线76b8859，codex/s18-quality-baseline，目录D:/LLM/nurse-scheduling。状态：实现及完整检查通过，最终受控提交以Git成功记录为准。只用合成数据，未推送。

## 改动与验收

| AC | 交付与证据 |
|---|---|
| 01 | T10独立evaluate/check在月度条件自然无日期时返回0；短周期及第五个星期一不存在，两种日期×4优先级 |
| 02、05 | 编译器独立实现相同激活边界；真实solve硬可行、软measure0；月度活跃/复合空交集/普通空日期仍计台账，单人及无台账保护；160个随机固定班表与独立日期算术对照 |
| 03、04 | 静态诊断两个入口分别过滤非hard；软T02不报告缺口，软T03/T04不减少available、不遮蔽硬排除或固定冲突；保留真实hard及结构性诊断 |
| 06 | 专用自然月生成器，28/29/30/31天×whole/history/history_gap/partial/employment/trailing六场景，每组12个样例，共288；同班表soft/hard真实求解，不assume剔除无解；独立算术明确有效窗口数，2项闰二月重叠计数断言 |
| 07 | check.ps1全绿，详细报告/索引/交接和旧切片补验记录完成；受控提交以包含本文的Git记录为最终凭证 |

## 实际红绿记录

命令均在engine目录，由项目uv运行，未设置API虚拟环境变量，全部串行。

- `uv run pytest tests/test_fairness_monthly.py -q --tb=short`：独立校验先8 failed/0.92s（错误台账5而非0），仅修checker后8 passed/0.50s；再加入求解测试8 failed、8 passed/1.54s（hard假无解，soft solver measure5），仅修compiler后16 passed/0.79s。
- 补T10边界、四优先级各40个随机样例，连同`test_selectors.py test_pattern_occurrence.py`：75 passed/1.82s。边界/随机属于修复后保护测试，不虚构先红。
- `uv run pytest tests/diagnose/test_diagnose.py -k soft_coverage -q --tb=short`：3 failed/0.90s（多报soft-gap），仅过滤软T02后3 passed/0.64s。
- `... -k soft_filters`：12 failed/0.96s（available从5误降到4、hard原因被soft-first遮蔽、多报固定冲突）；仅过滤软T03/T04后完整诊断25 passed/1.06s。
- `uv run pytest tests/property/test_calendar_patterns.py -q --tb=short --hypothesis-show-statistics`：26 passed/3.37s；24组各12个通过样例，有效窗口三类中每种月份均观察到正/零短缺。不完整/缺历史/在册不足各组的有效窗口数明确断言为0。Hypothesis有2次生成重试，测试未使用assume/filter排除业务失败。T13生产代码原本通过，这次补遗漏验收，不是新生产修复。
- 初次Ruff报告一个未使用timedelta导入，已移除；Pyright当次0错误，格式化4个测试文件。最终静态复查见后续门禁。
- 修正后的Ruff/format通过；`uv run pytest tests/test_fairness_monthly.py tests/diagnose/test_diagnose.py tests/property/test_calendar_patterns.py tests/property/test_cross_validation.py tests/cards/test_cards.py -q --tb=short`：122 passed/31.11s。
- `./tools/check.ps1`：engine **365 passed/87.67s**、API **433 passed/269.10s**、Web **6 passed＋134浏览器检查**、harness **8 passed/1116.18ms**，退出0；Ruff/format/Pyright/TypeScript/build全部通过。浏览器即时校验最大48ms/12次（原门槛300ms），无控制台错误或意外网络失败。
- 完整检查结束后仅更新报告/交接，随后使用`C:/Program Files/Git/bin/bash.exe tools/commit-checked.sh -F <仓库外说明文件>`再跑全门禁，成功才git add-A与提交。检查期间无文件修改或其他CPU密集任务。完成后核对Git工作区和本次进程；准确提交身份与最后门禁输出以Git和执行日志为准。

## 环境与证据边界

所有测试串行，本次没有子代理、新worktree、数据库常驻服务或真实模型调用。API/浏览器使用自建临时PG；未连接5432、未操作现有开发库；未读取密钥目录或打印.env。完整检查进程已退出，临时数据库/浏览器由fixture清理。没有更新、覆盖S18历史实验产物。Code/writing-plans用于拆分可验收任务，tdd要求先公开反例再最小实现；T13新增保护验收明确不追认历史TDD。

## 边界与下一步

生产改动仅checker/compile/diagnose的12行增量，无新依赖、无共享约束计算、无预算或权重变化。不是200人质量解决方案；S18筛选仍暂停。T13使用单人规则性质，人员范围等继续由原有通用交叉验证覆盖；不替代真实医院验收或性能矩阵。

第二阶段剩余为编辑往返与业务一致性、S08合成200人浏览器验收；S15事后文档、S02旧门槛回写和修改后提议卡已在S19处理，不重复开发。然后才进入S18结果验证加固及受控筛选。
