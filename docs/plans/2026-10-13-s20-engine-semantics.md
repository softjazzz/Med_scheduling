# S20 Engine Semantics Implementation Plan

> **For Claude:** 按AGENTS.md和constitution逐项TDD；使用可用的executing-plans技能。禁止直接git commit，禁止并行性能测试。

**Goal:** 修复T10月度不激活与静态诊断软规则混入，补T13完整自然月随机验收。

**Architecture:** 维持compile/check独立实现；诊断仅把硬规则视为阻碍；公开输入及真实CP-SAT验证，不模拟求解器。

**Tech Stack:** Python3.12、锁定OR-Tools、pytest/Hypothesis。

---

工作目录D:/LLM/nurse-scheduling，不新worktree、不代理并行。用户已同意本批及公开测试边界，按当前会话串行推进。所有pytest在engine目录，先清除UV_PROJECT_ENVIRONMENT，uv使用$env:APPDATA/Python/Python311/Scripts/uv.exe。

## Task 1：T10独立校验（AC-01）

文件：新建engine/tests/test_fairness_monthly.py；修改engine/src/nsched_engine/check/checker.py。

1. 两人台账5/0，2026-11-03..08，日期每月首个周一，固定全休；evaluate必须measure=0。同时覆盖hard/soft和2026年2月第五个周一不存在。
2. `uv run pytest tests/test_fairness_monthly.py -q`：先看到旧结果5而非0。
3. `_fairness`内独立解析`DateSelector(monthly_nth_weekdays=p.dates.monthly_nth_weekdays)`；非空月度集合本期无日期则return，其他逻辑不变。
4. 同命令转绿，记录事实并勾T1。

## Task 2：T10编译与随机验证（AC-02、05）

文件：上一个测试文件；engine/src/nsched_engine/compile/model_builder.py。

1. 同payload实际solve，hard可行、soft solver_measures=0；先红。
2. 编译器自身添加同样的月度条件分类，不调用checker，重跑转绿。
3. 补活跃月度、复合交集空、普通空日期（allow_empty）、台账与人员边界；在固定班表上用独立日期算术验证随机台账/日期，solve与evaluate相符。
4. 聚焦命令加既有test_selectors.py和test_pattern_occurrence.py。

## Task 3：诊断（AC-03、04）

文件：engine/tests/diagnose/test_diagnose.py；engine/src/nsched_engine/diagnose.py。

1. 保留真实硬T02人数不足，引入更大的软T02需求，diagnose.gaps只能包含硬规则；先红，再在_coverage_gaps只遍历hard。
2. 软T03/T04排在真实硬过滤器之前、固定格违反软限制但不违反硬限制；先观察错误available/excluded/fixed_conflicts，再令_Blocker只收集hard过滤器。
3. 参数化三个软优先级；保留结构性缺勤、硬过滤、真实冲突的具体断言。
4. `uv run pytest tests/diagnose/test_diagnose.py -q`及引擎现有回归。

## Task 4：T13完整自然月（AC-06）

文件：新增engine/tests/property/test_calendar_patterns.py和engine/tests/calendar_strategies.py。

1. 用28/29/30/31天月份与whole/history/history_gap/partial/employment场景分层，随机2–3步班种和逐日班表。
2. 独立测试算术：仅完整、历史已知、全窗在册才累加`max(0, min-occurrences)`；逐个自然日起点扫描连续步骤，不调用引擎窗口/匹配辅助函数。
3. 固定全部本期格子，soft的solve/evaluate都等于独立算术；同输入hard按短缺是否为零精确验可行/无解，不能assume掉正短缺。
4. `uv run pytest tests/property/test_calendar_patterns.py -q --hypothesis-show-statistics`。此任务是遗漏验收，若原实现全绿不虚构RED；发现新反例才扩规格/最小修复。

## Task 5：文档与受控提交（AC-07）

更新S20任务/报告、design、S02/S16/S17补验记录、索引、HANDOFF；不改历史测试事实。聚焦通过后完整检查，再用`C:/Program Files/Git/bin/bash.exe tools/commit-checked.sh -F <仓库外说明>`；检查期间不改文件、不并行测试。核对Git与自有进程，停在干净已提交点，不推送。
