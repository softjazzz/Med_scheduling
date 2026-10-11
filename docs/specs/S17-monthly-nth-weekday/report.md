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
