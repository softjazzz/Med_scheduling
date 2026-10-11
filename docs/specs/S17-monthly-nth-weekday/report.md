# S17 每月第 N 个星期几 — 完成报告

| 项目 | 结果 |
|---|---|
| 日期 | 2026-10-11 |
| 状态 | **两轮只读审核整改完成；完整检查通过；受控提交以 `git log -1` 为准** |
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

## 8. 2026-10-11 GPT Pro 二次复审整改

GPT Pro 对已推送分支 `3388f37..a4feeff` 的二次只读增量审核结论为“修复后合并”，确认 T13 匹配量复用、历史指纹修正和主求解统计方向正确，同时确认 2 项 P1、1 项 P2 运行时缺口。本轮按实际调用链逐项复现并修正，没有把 200 人质量问题混入本提交。

### 8.1 修正内容

- **T13 激活分类**：编译器和独立校验器不再用完整复合选择器的空交集决定月度规则不激活，只在 `monthly_nth_weekdays` 自身于当前 horizon 自然无日期时返回。月度条件有日期、但与 `weekdays` 等附加条件交集为空且 `allow_empty:true` 时，hard 规则仍不可行，soft 规则短缺仍为 1。
- **复合日期编辑**：日期编辑器优先显示已经存在的月度条件；月度、普通星期、范围和具体日期的同模式回调都在完整选择器上合并。真实浏览器从 API 预置 `monthly_nth_weekdays + weekdays + range`，不切换模式修改月度条件，保存回读三个字段，并在清理阶段完整恢复原规则。
- **API 月度空数组**：`monthly_nth_weekdays: []` 纳入显式空集合检查。验证返回 `SELECTOR_EMPTY`，保存返回 422，规则集版本不增加。
- **指纹证据**：补充“缺省 = 显式 null”“允许的显式空列表 ≠ 缺省”“实际月度条件改变必须改变指纹”三组回归。
- **统计口径**：新增 `stats_schema_version=nsched-solve-stats/v2`、`model_size_phase=compiled_before_tier_bounds`、`solver_wall_time_scope=main_schedule_solves`。受控两次求解用 0.25 秒和 0.75 秒验证精确累计为 1.0，并分别保留首次和末次状态。

### 8.2 测试先行和实际结果

| 场景 | 红灯 | 修正后证据 |
|---|---|---|
| 月度条件有日期、复合交集为空 | `3 failed, 18 passed`：校验器漏报、hard 错误可行、soft measure 错为 0 | T13 文件 `22 passed`，含新增随机 hard/soft 交叉验证 |
| API 清空月度多选 | 验证接口错误返回 `valid:true` | 指定接口测试通过；`test_rule_catalog.py` 共 `153 passed` |
| 含 `weekdays` 的复合编辑 | 浏览器在月度组合框等待 30 秒超时，证明模式不可达 | 生产构建通过；`E2E PASSED (97 checks)`，控制台和非预期网络失败均为零 |
| 统计 schema 口径 | 新断言缺少 `stats_schema_version` 等字段，`1 failed, 10 passed` | 指纹与统计聚焦 `11 passed`；多次 solve 精确累计断言通过 |
| 聚焦联合回归 | — | 引擎 `111 passed in 41.94s`；API `153 passed`；Web 单元 `6 passed` |

浏览器测试另有两次临时 E2E PostgreSQL 环境以退出码 2 提前结束，未到达业务断言，不计为通过；开启详细日志后的业务红灯和最终完整绿灯均已记录。所有数据均为合成数据。

### 8.3 S18 规格修订

- 下界改为按每条 T09 人员范围 `I` 认证 `D_I`，覆盖总量与资质子集不得重复相加；无法安全证明时返回“不支持”，不猜值。
- witness 必须绑定同一输入 fingerprint 和完整规则集，由同一班表给出联合质量向量；平衡案例不能替代压力案例。
- 预算/hint 属于同问题策略实验；T13 属于声明的规则集变体，各自固化 fingerprint、评分规则和 witness。
- 状态保留 `infeasible / unknown / error / feasible / time_limit / optimal` 的真实语义；只有已有合法班表但质量层未全部证优才是 `time_limit`。
- 先做固定基准单变量筛选，再对少数入选策略执行 `5 × 5` 数据/搜索 seed，不机械展开 1,800 组笛卡尔积。

S18 仍是“规格已修订、尚未实施”；本轮没有运行新的 200 人性能或质量实验，也没有改变生产默认搜索策略。

### 8.4 完整检查与环境清理

- 第一次 `./tools/check.ps1` 在 engine Pyright 阶段停止：受控 solver 测试通过被测模块访问私有 `cp_model`，得到 2 个 `reportPrivateImportUsage`；改为直接导入 OR-Tools 公共模块后，指定测试 `1 passed`，engine 目录 Pyright 为 0 错误。
- 第二次从头运行 `./tools/check.ps1` 全部通过：engine **203**、API **297**、Web 单元 **6**、浏览器 **97**、harness **8**；Ruff、格式、Pyright、TypeScript 和 Vite 构建全部通过。
- 完整检查期间没有修改仓库文件，也没有并行运行其他测试或求解任务。浏览器脚本启动的临时 PostgreSQL、API、worker 和 Chrome 已清理；未连接本机 5432，未启动容器。
- 提交只通过 `tools/commit-checked.sh`，由它再次执行完整检查后 `git add -A`；本轮不自行推送。
