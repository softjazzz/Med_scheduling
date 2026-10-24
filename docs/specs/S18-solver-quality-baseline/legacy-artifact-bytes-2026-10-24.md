# 44 个历史 JSON 的 Git 字节保真修复

日期：2026-10-24；AC-01、AC-15、T8.4。
依据[交接复核修补计划](../../plans/2026-10-24-s18-evidence-review-fixes.md)。

## 1. 原因和修复边界

只读复核确认两个现有工作区的 44 个历史 JSON 均为相同 CRLF 字节，而 Git blob 为 LF。
其中 24 个是 `s18-stage4-screening` trial：工作区的 24 个 SHA256 都符合原 manifest，
Git blob 的 24 个都不符合，因此普通新检出会破坏原字节绑定。
其余 20 个包含 S01/S02 基准、早期 S18 输入、witness、观测和阶段 4 文件，不能都统称阶段 4 trial。

完整路径和原始 SHA256 固化在[字节清单](legacy-artifact-bytes-2026-10-24.json)，
基于实现修补提交 `383f542b0f42e157fd3e6f2aa8b2ade73552cade`。
生成清单时逐项确认：实验工作区字节等于主工作区字节，且与旧 Git blob 仅有 CRLF/LF 差别。

修复只在 `.gitattributes` 对这 44 个路径保留原始字节，并按该属性恢复索引 blob。
没有重写工作区 JSON、修改历史清单哈希、来源提交、规则、评分或失败记录；
新结果仍使用默认 UTF-8/LF，原重新筛选目录的 `-text` 属性不变。

## 2. 测试先行与验收对照

公开测试边界为实际 Git clean filter 和隔离索引的 add/checkout，不模拟 Git。

| 标准 | 测试及证据 |
|---|---|
| AC-01/15，clean 保真 | `test_legacy_artifact_bytes_survive_git_clean_filters`，原字节 SHA256 与固定清单一致，`hash-object --no-filters` 与 `--path` 相等 |
| AC-01/15，新检出保真 | `test_legacy_artifacts_and_screening_hashes_survive_clean_checkout`，只用临时 `GIT_INDEX_FILE`，真实 `read-tree`、`add --renormalize`、`checkout-index`；检出 44 个 SHA256 与原清单一致，再核对历史 manifest 的 24 个 trial |
| 后续写入不变 | 保留原 `test_public_trial_writer_uses_lf_before_artifact_hashing` 和重新筛选目录 filter 测试 |

新增两项先 2 failed / 1.81s，均因 Git 改写行尾导致字节哈希不同；最小属性修复后
2 passed / 6.78s，未改断言或历史哈希。Git 索引恢复后逐项验证 44 个 blob 符合字节清单；
`git diff --cached --ignore-space-at-eol --exit-code -- docs/results` 为 0，证明没有 JSON 内容变化。

聚焦命令：`engine/.venv/Scripts/python.exe -m pytest engine/tests/bench/test_s18_artifact_bytes.py engine/tests/bench/test_s18_experiment.py::test_frozen_screening_is_complete_hash_bound_and_records_zero_solver_budget -q`。
结果 5 passed / 23.87s，包含旧阶段 4 的公开冻结验收；没有模拟或跳过原断言。

## 3. 前一个修补提交和本次完整门禁

前一个提交 `383f542` 完整门禁一次通过：engine 623 / 685.97s，API 434 / 251.72s，
Web 单元 6、浏览器 134（14 次即时校验最大 51ms），harness 8；类型、lint、格式、构建通过。
其日志为仓库外 `nsched-spike-evidence-fix-20261024-check.stdout.log` / `stderr.log`。

本字节修复也必须单独通过 `tools/commit-checked.sh` 的完整门禁后提交，
不预填通过数字；本报告所在受控成功提交和日志为凭据。
日志：`C:/Users/Coldplay/AppData/Local/Temp/nsched-legacy-bytes-20261024-check.stdout.log`
及同名 `stderr.log`，提交说明使用同目录 `nsched-legacy-bytes-20261024-commit.txt`。

本字节修复首轮完整门禁未通过、没有提交：engine 625 / 971.47s、API 434 / 265.84s、
Web 单元 6、类型及构建通过；浏览器规则编辑等待 `S005 不能上大夜班` 30 秒超时，
在最后的全局检查和 harness 之前停止。日志原样保留，不把局部绿灯写成整套通过。
本轮未改 Web/API；原因尚未确定，不据此放宽等待条件、改断言或宣布误报。
原样浏览器复测日志另存 `nsched-legacy-bytes-20261024-browser-probe.stdout.log` / `stderr.log`。
复测原样通过 134 项（14 次即时校验最大 36ms），无控制台错误或意外失败请求；
本次未复现该超时，没有稳定复现证据，因此没有修改生产代码或浏览器断言。
单项复测不替代完整门禁；再次运行同一受控脚本，完整日志另存
`nsched-legacy-bytes-20261024-check-2.stdout.log` / `stderr.log`，以成功提交为最终凭据。

## 4. 风险、未完成项和清理

Git diff 的行数会较大，因为这 44 个历史 JSON 恢复了原始 CRLF blob；应以原 SHA256、
固定路径清单和忽略行尾后的零差异判断，不能把它解读为重新运行或重写实验结果。
实际索引统计为 289,397 行删除/新增，仅行尾变化。engine 项目 lint 通过、格式检查 94 个文件通过、pyright 0 errors / 0 warnings。
不改变两批新实验的任何文件，Q1–Q5 结论不变；不修改生产代码和 300 秒预算。
S08/S21、计时口径整改、生产专项验收、分支合并及推送均未在本轮执行。

没有启动新服务、模型调用或正式实验，没有连接 5432 或读取密钥。
临时 Git 索引只在 pytest 临时目录；实际索引仅恢复明确列出的 44 个文件。
完成受控提交后复核本工作区干净、测试进程及端口退出，并把共享 API 环境同步回主目录。
主目录原有三份未提交文档保留不动。
