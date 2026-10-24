# S18 实验证据交接复核修补报告

日期：2026-10-24。依据[修补计划](../../plans/2026-10-24-s18-evidence-review-fixes.md)。
用户要求 Codex 直接修复已确认缺口；本轮不再增加 Claude 审核前置。

## 1. 范围与验收对照

| 验收 | 修补 | 公开入口测试 |
|---|---|---|
| AC-26/29 | 实际目录项、哈希登记、已记录阶段的必需产物闭合；拒绝额外文件/目录、删登记、同时删输入/登记，以及提前混入已登记的未来结果 | 两套 `test_validator_requires_a_closed_artifact_set`、`test_validator_rejects_registered_artifacts_beyond_recorded_progress` |
| AC-26/27 | 计划及下界的每次/总预算、workers、search seed 与预注册逐项相等 | 两套 `test_validator_binds_*_parameters_to_registration` |
| AC-26 | E3 成功与失败 trial 来源均绑定 manifest 提交 | `test_validator_binds_every_e3_outcome_to_the_manifest_commit`；失败样本来自原冻结 UNKNOWN，不模拟求解器 |
| AC-26/29 | 合法中断前缀仍可独立校验，保持 incomplete | `test_validator_accepts_a_real_incomplete_phase_one_prefix`、`test_validator_accepts_a_real_incomplete_bound_prefix` |

既有独立计数校验、原问题评分、重哈希篡改、Q1–Q5、完整/中断状态、禁止重启目录等断言保留。
仅修补 `tools/bench` 的校验合同；没有改 `engine/src`、API、Web、硬规则、权重或生产默认。

## 2. 实际红绿与异常记录

环境：Windows，engine 独立 Python 3.12.15 虚拟环境；测试和求解严格串行。

1. 文件集闭合：新增具体篡改断言，8 failed / 19.46s（均为 DID NOT RAISE），最小修复后 8 passed / 9.24s。
2. 次数参数：7 failed、2 passed / 6.90s；2 个绿灯分别为合法 incomplete 前缀和既有 workers 拒绝保护。修复后首次 5 passed、4 fixture errors / 10.42s：Windows `manifest.json.tmp.replace()` 返回 WinError 5。未改实现、阈值或测试、未加入重试；原样再跑 9 passed / 10.71s，根因未定。
3. E3 来源：成功和原冻结 UNKNOWN 均先 DID NOT RAISE，2 failed / 152.98s；修复后 2 passed / 48.64s。
4. 已登记但超出实际阶段的产物：2 failed、2 passed / 5.64s（合法中断前缀为绿灯）；补齐进度闭合后快速相关回归 50 passed / 9.80s。

上述均通过公开目录入口，真实 30 人协议生成夹具；仅原有 Git 来源检查在 CI 夹具边界绕开脏工作区校验，不模拟求解器或独立检查器。
历史 T6.1“实现和测试一起写，再移走模块取得收集红灯”是非严格 TDD，保留原记录，不能以本轮补测追认。

## 3. 命令与完整门禁

聚焦命令：`engine/.venv/Scripts/python.exe -m pytest engine/tests/bench/test_s18_spike.py engine/tests/bench/test_s18_large_team.py engine/tests/bench/test_s18_spike_results.py engine/tests/bench/test_s18_large_team_results.py engine/tests/bench/test_s18_spike_inputs.py engine/tests/bench/test_s18_two_phase.py -q`。
最终 69 passed / 225.51s，包含两批原冻结目录的独立重算及真实 UNKNOWN 来源保护。

格式和 lint 使用 engine 配置。曾从仓库根目录直接调用工具而未加载 engine 配置，出现额外全局 Ruff 规则；又曾直接调用 pyright，缺少 `uv run` 的解释器 PATH，报告依赖无法解析。未为这些调用修改产品代码或放宽配置；最终以 engine 项目环境及受控门禁为准。
在 engine 项目中 `uv run ruff check . ../tools` 通过、`uv run ruff format --check . ../tools` 94 files already formatted、`uv run pyright` 0 errors / 0 warnings。

完整门禁只由 `tools/commit-checked.sh -F C:/Users/Coldplay/AppData/Local/Temp/nsched-spike-evidence-fix-20261024-commit.txt` 执行。
日志在仓库外 `C:/Users/Coldplay/AppData/Local/Temp/nsched-spike-evidence-fix-20261024-check.stdout.log` 和同名 `stderr.log`。
不预填门禁通过次数；本报告所在的受控成功提交及日志为最终凭据，实际数字随交付汇报。

## 4. 结果与未完成项

不重跑正式实验，不改两个结果目录中的任何文件、原 manifest 哈希、实现来源、评分和历史结论。
200 人后台档生产预算、API 端到端专项验收、S08/S21、合并与推送均不在本轮范围。
44 个旧 JSON 的 Git CRLF/LF 保真另一个提交；本轮现有工作区字节可通过原清单，但还不能证明普通新检出可通过。

## 5. 环境清理

没有启动开发服务、数据库、模型请求或新的正式实验。pytest 只使用临时合成目录；WSL 仅作 harness 门禁启动检查。
共享 API venv 会在完整门禁同步到本工作区；另一工作区后续应通过其自己的 `uv run` 同步，不直接复用解释器假定来源。
提交后复核本工作区状态、门禁进程及测试端口；不修改主目录三份用户未提交文档，不合并、不推送。
