# S17 每月第 N 个星期几 — 完成报告

| 项目 | 结果 |
|---|---|
| 日期 | 2026-10-10 |
| 状态 | **完成；本地提交，未推送** |
| 数据 | 仅使用仓库合成数据；未读取真实个人信息、`.env` 或密钥目录 |
| 数据库 | API 与浏览器测试使用项目自动创建的临时 PostgreSQL 实例；未连接或修改本机 5432 服务 |

## 1. 完成内容

- `DateSelector` 新增 `monthly_nth_weekdays`：支持第 1–5 个星期一至星期日，多项取并集，与范围、普通星期和节假日条件取交集。
- 新值对象校验边界、去重并稳定排序；相同集合的输入顺序和重复项不影响问题指纹。
- `date_matches` 同时覆盖排班周期和历史轴；不存在的第五个星期几自然不匹配。
- 非空月度重复条件在当前短周期没有日期时合法且本期不生效；显式空列表仍由 `allow_empty` 规则拒绝。该边界是在真实浏览器后续生成流程中发现并用失败测试固定的。
- 所有既有日期型模板自动获得新能力；T02/T11 的 CP-SAT 编译路径和纯 Python 校验路径分别做了确定性测试，硬不可行不返回班表，软违反量一致。
- 随机生成策略把新日期条件加入 T02、T08、T10、T11、T13，并在交叉验证中强制至少一条月度序号规则。
- 新增 R14“每月第一个周一固定安排”，含可行、不可行和独立核心语义断言。
- API 规则目录、护理语言、规则保存与查询、React 通用规则编辑器和真实浏览器流程全部贯通。
- 规则覆盖由 43 条直接表达、9 条不顺手、0 条不能表达，更新为 **45 条直接表达、7 条不顺手、0 条不能表达**。

## 2. 验收标准与证据

| 验收标准 | 测试 / 证据 | 结果 |
|---|---|---|
| AC-01、AC-02 | `engine/tests/test_selectors.py`、`engine/tests/problem/test_fingerprint.py` | 字段边界、结构化错误路径、去重排序和指纹稳定均通过 |
| AC-03、AC-04 | `engine/tests/test_selectors.py` | 跨月、第 5 个不存在、条件交集、短周期不生效、显式空列表均通过 |
| AC-05、AC-06 | `engine/tests/check/test_check_s02.py`、`engine/tests/solve/test_solve.py`、`engine/tests/solve/test_soft.py` | 独立校验日期、硬规则可行/不可行、软违反量一致 |
| AC-07 | `engine/tests/property/test_cross_validation.py`、`engine/tests/strategies.py` | 求解结果通过校验；固定合法班表可求解；软违反量一致；历史轴有确定性覆盖 |
| AC-08 | `engine/tests/cards/fixtures/R14.yaml`、`engine/tests/cards/test_cards.py` | 可行、不可行诊断和独立语义断言通过 |
| AC-09、AC-10 | `api/tests/test_rule_catalog.py` | 目录键、单项/多项护理语言、保存与无损查询通过 |
| AC-11、AC-12 | `web/src/components/rule-editor/SelectorEditors.tsx`、`web/e2e/run.mjs` | 新模式可多选并保存；真实浏览器、390px、控制台和网络检查通过 |
| AC-13 | `tools/check.ps1`、`tools/commit-checked.sh` | 完整规则卡、随机测试、性能门槛和全仓检查通过 |

## 3. 测试先行记录

1. 日期模型首轮：新增测试后 `4 failed, 14 passed`，失败均为 `monthly_nth_weekdays` 尚未识别；最小实现后 `18 passed`。
2. R14：仅加入夹具后，`test_every_card_has_semantics` 按预期失败，指出缺少 `R14` 独立语义；补断言后 R14 聚焦 `3 passed`。
3. API：目录测试先失败于日期选择器键缺失；补目录和护理语言后转绿。
4. 浏览器：第一次停在找不到“每月第 N 个星期几”；实现控件后第二次成功保存新规则，但后续短周期生成返回 422；增加短周期失败测试后修复，第三次 `E2E PASSED (93 checks)`。
5. 完整检查的早期尝试分别发现一处导入排序、两处格式和一处测试静态类型问题；全部按工具输出修正，最终完整通过。

## 4. 实际运行的命令与结果

| 命令 | 结果 |
|---|---|
| `uv run --project engine pytest engine/tests/test_selectors.py engine/tests/problem/test_fingerprint.py -q` | 红灯 `4 failed, 14 passed`；实现后 `18 passed` |
| R14、求解/校验/软规则聚焦测试 | R14 `3 passed`；编译与独立校验 `3 passed` |
| 两项 S02 随机交叉验证 | `2 passed`，250 例级设置 |
| S17 相关引擎回归 | `90 passed` |
| `api/tests/test_rule_catalog.py` | `152 passed` |
| `npm test -- --run` | `6 passed` |
| `npm run build` | TypeScript 与 Vite 构建通过 |
| `npm run e2e` | 最终 `E2E PASSED (93 checks)`；即时校验最大 42 ms |
| `./tools/check.ps1` | engine 189、API 296、Web 6 + 浏览器 93、harness 8，全部通过；样式、格式、Pyright、构建和性能门槛通过 |
| `tools/commit-checked.sh -F <消息文件>` | 再次完整检查通过后创建本提交；未推送 |

## 5. 未完成项与风险

- 未支持“每月最后一个星期几”；当前只能表示从月初数第 1–5 个星期几。
- 第 43、45 条及中文表达仍来自桌面调研假设，须在真实科室访谈中验证。
- 200 人规模质量下降、100 人通常未证明最优等既有风险未在本切片处理。
- S06、S09、S11、S12 保持暂缓，没有启动。

## 6. 环境清理

- 浏览器验收启动的 API、worker、Chrome 和临时 PostgreSQL 均由脚本清理；未启动容器。
- 前端依赖和 Python 虚拟环境只存在于 S17 隔离 worktree / 既有项目开发环境中，均为忽略文件。
- 提交后工作区干净；没有本次遗留后台任务；未推送远端。

## 7. 2026-10-11 只读审核修正

GPT Pro 对 `73ac130..3388f37` 的只读增量审核建议“修复后合并”。本地按实际代码复现全部确认项，并额外发现新增可选字段在未使用时改变 `nsched-problem/v1` 历史指纹。

### 7.1 修正内容

- T13 的非空月度起始日条件在当前周期自然无日期时，编译器和独立校验器分别将整条规则视为本期不激活；不再把硬规则编译成 `0 >= 1`，软规则 measure 为 0。普通活动窗口没有出现目标排法时仍产生短缺。
- 日期语义校验先识别显式 `dates: []`、`weekdays: []`、`monthly_nth_weekdays: []`；只有非空月度重复条件自身在本期自然无日期时豁免空选择错误。
- 同模式编辑 `monthly_nth_weekdays` 时在完整选择器上合并，保留 `range` 等复合条件；显式切换日期主模式的既有替换行为不变。
- 指纹 canonical form 只递归移除值为 `null` 的新增字段；未使用 S17 字段的 `base_problem()` 恢复历史值 `sha256:6430e72819b02680df82e3d60b550c26e8bba19cfd76b62fb654d0ffdebb32cd`，显式空列表和实际月度条件仍参与指纹。
- 求解统计区分 `assignment_variables`、`model_variables_total` 和完整约束数；分别记录建模、累计 CP-SAT、独立校验和未截断端到端时间。`cp_sat_status` 表示最后一次求解，首次可行性状态另存为 `feasibility_cp_sat_status`；benchmark 不再把端到端时间标成 solver wall time。

### 7.2 测试先行记录

| 场景 | 红灯 | 最小实现后 |
|---|---|---|
| T13 本期无月度日期；月度条件叠加显式空集合 | `4 failed, 31 passed`：硬规则假性无解、软短缺为 1、两个空集合被接受 | `35 passed` |
| 历史 v1 指纹 | 期望 `6430…`，实际 `1af5…` | 指纹文件 `6 passed` |
| 复合日期同模式编辑 | 浏览器在保存回读时确认 `range` 丢失 | 浏览器 `E2E PASSED (96 checks)`，并在测试内清理复合范围夹具 |
| 求解统计口径 | 缺少 assignment/total、分段耗时和首次状态字段 | 聚焦统计测试通过 |

聚焦联合回归命令覆盖 T13、日期选择器、指纹、随机交叉验证、规则卡和求解，结果为 `91 passed in 38.09s`。前端 `npm run build` 通过；最终浏览器流程 96 项通过，控制台和非预期网络失败均为零。

### 7.3 边界

- 修正没有增加 R13/R14 专用分支，没有修改医院硬规则、覆盖需求或软规则权重。
- 200 人质量归因和优化不在本修正提交中；后续只按 [S18](../S18-solver-quality-baseline/spec.md) 的下界、witness 和受控实验推进。
- S06、S09、S11、S12 继续保持暂缓；未推送、发布或连接本机 5432。

### 7.4 完整检查与环境清理

- 第一次 `./tools/check.ps1` 在新统计测试处为 `194 passed, 1 failed`：不同计时源的严格大小断言不成立；修正测试口径后 `test_solve.py` 13 项通过。
- 第二次完整检查从头通过：engine 195、API 296、Web 单元 6 + 浏览器 96、harness 8；Ruff、Pyright、TypeScript 和 Vite 构建均通过。
- 完整检查期间没有修改文件或并行运行重任务。临时数据库、API、worker 和浏览器由脚本清理；提交脚本会再次完整检查后才创建提交。
