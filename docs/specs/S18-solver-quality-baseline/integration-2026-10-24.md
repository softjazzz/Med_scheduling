# S18 实验分支本地整合记录

日期：2026-10-24。用户已明确同意“本地合并及三份文档收录，不推送”。

## 1. 范围与提交

在 `D:/LLM/nurse-scheduling` 的 `codex/s18-quality-baseline` 上执行
`git merge --ff-only codex/s18-spike`，从
`51adb2e4255173bff87370020b404c5f44abf67e` 快进至
`b9f5fef6dee36056ba0a16f53b4c879c30372cd1`。没有 squash、重写、合并提交或推送，
本地 `main` 及实验分支/工作区保留不动。

| 原提交 | 内容 |
|---|---|
| `ce6772ffc181524e44421a2efa5d9210c104c548` | Claude 小实验工具与预注册 |
| `c187f945000a50ec959170511c04fa267b020b6d` | 小实验冻结结果及报告 |
| `7b1dc6529887b2cbfab18c9bc36a527f6e37a7b4` | 后台档正式验证工具与预注册 |
| `b085f5d3ef65f95432c76303a7a0f0ec8f62ee73` | 正式验证冻结结果，Q1–Q5 全部通过 |
| `383f542b0f42e157fd3e6f2aa8b2ade73552cade` | Codex 修补目录闭合、次数参数及 E3 来源绑定 |
| `b9f5fef6dee36056ba0a16f53b4c879c30372cd1` | Codex 恢复 44 个历史 JSON 的 Git 原始字节 |

本次文档提交额外收录：

- [Claude 分支说明](../../plans/2026-10-24-claude-spike-branch-report.md)：保留原八节为历史，顶部更正已合并/已修补状态。
- [计时测试整改任务书](../../plans/2026-10-24-perf-test-hardening.md)：保留测法修订方案，但不能把原样重跑通过写成根因已证实或旧失败已通过。
- [300 秒预算任务书](../../plans/2026-10-24-large-team-budget.md)：补整合状态，原排期和其他前置条件不变。

## 2. 验收与实际核对

沿用 S18 AC-01、15、26、29，不新增求解语义；此次仅本地整合和文档同步，
没有新实现，也不把已有红绿记录冒充本轮 TDD。

| 核验项 | 命令/入口与结果 |
|---|---|
| 六个提交可快进 | 合并前 `git merge-base --is-ancestor HEAD codex/s18-spike` 为 0；`git log HEAD..codex/s18-spike` 为上述六个提交；快进成功 |
| 三份原未提交文档安全 | 合并前该分支 `git ls-tree` 无这三个路径，无覆盖冲突；合并后保留，再补当前状态 |
| 生产路径不变 | `git diff --name-only 51adb2e b9f5fef -- engine/src api web harness` 为空；本次新增改动也只在文档 |
| 旧结果字节不漂移 | 固定[44 文件字节清单](legacy-artifact-bytes-2026-10-24.json)中的实际文件及 Git HEAD blob 均逐项匹配；原 `s18-stage4-screening-manifest.json` 的 24 个 trial 哈希也分别匹配工作区和 Git HEAD。忽略行尾后 `383f542..b9f5fef -- docs/results` 零差异。真实 clean/filter/checkout 及严格冻结校验测试保留在完整门禁中 |
| 完整整合门禁 | 只通过 `tools/commit-checked.sh -F <仓库外消息文件>` 提交，重新运行 engine/API/Web/浏览器/WSL harness 全套。以包含本记录的受控成功提交和下列原始日志为凭据；提交前不预填通过数字 |

完整门禁命令：

```powershell
& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F C:/Users/Coldplay/AppData/Local/Temp/nsched-spike-integration-20261024-commit.txt
```

输出和错误日志分别为仓库外：

- `C:/Users/Coldplay/AppData/Local/Temp/nsched-spike-integration-20261024-check.stdout.log`
- `C:/Users/Coldplay/AppData/Local/Temp/nsched-spike-integration-20261024-check.stderr.log`

若脚本失败，本记录保持未提交，不以单项重跑或前序门禁代替。完整检查期间不编辑仓库、
不并行测试或求解。最近一次字节修补的完整门禁为 engine 625、API 434、Web 6+134、
harness 8；这是 `b9f5fef` 的历史结果，不代表本次已经通过。

## 3. 结论、风险与后续

整合不重跑正式实验，不改变 manifest、评分、Q1–Q5 或历史失败。
后台档合成验证通过不等于生产 API 的 200 人端到端验收，也不等于任意输入质量承诺；
生产预算仍为原值，默认仍为 `tier_share` / `current_assignment`。
历史浏览器等待超时及 API 计时超限的根因未确定，保留各轮失败/通过记录，不宣称已修复。

后续先实施计时测试整改，再继续 S08 200 人浏览器验收及 S21 各组；
300 秒生产预算按任务书排在这些工作之后，单独规格、红绿、门禁及专项验收。
本轮均未启动。S06/S09/S11/S12 的边界、真实模型验收及副本清理授权要求不变。

F 盘可见，WSL `DSH-Ubuntu -- true` 成功；共享 API 可编辑环境已恢复主目录。
不操作本机 5432，不读取密钥或旧会话，不调用真实模型；本次仅使用仓库合成证据。
提交后再复核 Git 状态、共享环境指向和本次启动的测试进程/端口，保留实验工作区，
不终止用户或其他项目进程。
