# S18 第一步测量：2026-10-14 第二批原始数据汇总

来源实现：`e92615b4b97cf48f54109c5f14841ca9e2b927d6`。本页从冻结 JSON 提取，不替代独立 validator。完整原始文件及 SHA256 见 [manifest](../../results/s18-step1-measurement-20261014-batch2/manifest.json)。

## 1. 每次观测

工时为 T09 非加权分钟罚分；high/normal 为完整规则加权目标，非同一单位。首次可行为 feasibility 调用内 callback wall time，不含之前建模；engine 为引擎端到端时间。unknown 行不虚构质量值。均开启 trace，不是关闭 trace 的生产性能验收。

| trial | 状态 | 工时分钟 | 夜极差 | 周末极差 | high | normal | 首次可行秒 | 建模秒 | engine秒 |
|---|---|---|---|---|---|---|---|---|---|
| m2-search-0 | time_limit | 0 | 1 | 1 | 60 | 0 | 1.771 | 0.688 | 21.282 |
| m2-search-1 | time_limit | 0 | 1 | 1 | 60 | 0 | 1.465 | 0.781 | 21.937 |
| m2-search-2 | optimal | 0 | 1 | 1 | 60 | 0 | 1.678 | 0.797 | 15.687 |
| m2-search-3 | time_limit | 0 | 1 | 1 | 60 | 0 | 1.935 | 0.906 | 22.375 |
| m2-search-4 | time_limit | 0 | 1 | 2 | 120 | 0 | 2.019 | 0.844 | 22.594 |
| m2-search-5 | time_limit | 0 | 2 | 2 | 180 | 0 | 1.605 | 0.813 | 21.438 |
| m2-search-6 | time_limit | 0 | 1 | 1 | 60 | 0 | 1.707 | 0.719 | 21.704 |
| m2-search-7 | time_limit | 0 | 1 | 1 | 60 | 0 | 1.703 | 0.609 | 21.344 |
| m2-search-8 | time_limit | 0 | 1 | 1 | 60 | 0 | 1.945 | 0.546 | 20.64 |
| m2-search-9 | time_limit | 0 | 1 | 1 | 60 | 0 | 2.108 | 0.781 | 22.796 |
| m1-search-0 | time_limit | 0 | 3 | 2 | 240 | 0 | 4.67 | 1.609 | 48.734 |
| m1-search-1 | time_limit | 0 | 1 | 1 | 60 | 0 | 3.46 | 1.5 | 46.375 |
| m1-search-2 | time_limit | 0 | 3 | 3 | 300 | 0 | 3.42 | 1.562 | 47.328 |
| m1-search-3 | time_limit | 0 | 1 | 2 | 120 | 0 | 4.418 | 1.25 | 48.032 |
| m1-search-4 | time_limit | 0 | 1 | 1 | 60 | 0 | 4.811 | 1.5 | 48.234 |
| m1-search-5 | time_limit | 0 | 1 | 1 | 60 | 0 | 3.436 | 1.343 | 47.89 |
| m1-search-6 | time_limit | 0 | 4 | 3 | 360 | 0 | 4.857 | 1.609 | 46.468 |
| m1-search-7 | time_limit | 0 | 2 | 1 | 120 | 0 | 4.644 | 1.484 | 47.078 |
| m1-search-8 | time_limit | 0 | 1 | 2 | 120 | 0 | 6.843 | 1.437 | 45.765 |
| m1-search-9 | time_limit | 0 | 3 | 3 | 300 | 0 | 6.461 | 1.546 | 45.468 |
| m0-search-0 | time_limit | 53682 | 7 | 5 | 54342 | 55 | 9.562 | 1.922 | 60.75 |
| m0-search-1 | time_limit | 60635 | 8 | 7 | 61475 | 26 | 9.744 | 3.234 | 61.375 |
| m0-search-2 | time_limit | 73966 | 8 | 5 | 74686 | 202 | 8.938 | 2.015 | 61.265 |
| m0-search-3 | time_limit | 91571 | 7 | 6 | 92291 | 272 | 16.78 | 3.329 | 61.579 |
| m0-search-4 | unknown | — | — | — | — | — | — | 7.156 | 34.812 |
| m0-search-5 | time_limit | 63158 | 7 | 7 | 63938 | 125 | 14.693 | 3.797 | 61.156 |
| m0-search-6 | time_limit | 141584 | 7 | 8 | 142424 | 273 | 20.034 | 3.422 | 63.453 |
| m0-search-7 | unknown | — | — | — | — | — | — | 6.297 | 34.625 |
| m0-search-8 | time_limit | 137125 | 9 | 7 | 138025 | 273 | 20.631 | 3.047 | 62.11 |
| m0-search-9 | unknown | — | — | — | — | — | — | 7.516 | 34.594 |

## 2. 分布及距次数层下界差距

每格为最小 / 中位 / 最大。质量仅统计可发布结果，200 人为 7 份，另外 3 份 unknown 不计成零；建模/engine 统计全部 10 次。gap 是距松弛下界，不是已经证明可通过搜索消除的损失。

| 人数 | 指标 | 样本数 | 最小 / 中位 / 最大 |
|---|---|---|---|
| 50 | hours | 10 | 0 / 0 / 0 |
| 50 | night | 10 | 1 / 1 / 2 |
| 50 | weekend | 10 | 1 / 1 / 2 |
| 50 | high | 10 | 60 / 60 / 180 |
| 50 | normal | 10 | 0 / 0 / 0 |
| 50 | first | 10 | 1.465 / 1.739 / 2.108 |
| 50 | build | 10 | 0.546 / 0.781 / 0.906 |
| 50 | engine | 10 | 15.687 / 21.571 / 22.796 |
| 50 | gap_hours | 10 | 0 / 0 / 0 |
| 50 | gap_high | 10 | 0 / 0 / 120 |
| 100 | hours | 10 | 0 / 0 / 0 |
| 100 | night | 10 | 1 / 1.5 / 4 |
| 100 | weekend | 10 | 1 / 2 / 3 |
| 100 | high | 10 | 60 / 120 / 360 |
| 100 | normal | 10 | 0 / 0 / 0 |
| 100 | first | 10 | 3.42 / 4.657 / 6.843 |
| 100 | build | 10 | 1.25 / 1.5 / 1.609 |
| 100 | engine | 10 | 45.468 / 47.203 / 48.734 |
| 100 | gap_hours | 10 | 0 / 0 / 0 |
| 100 | gap_high | 10 | 0 / 60 / 300 |
| 200 | hours | 7 | 53682 / 73966 / 141584 |
| 200 | night | 7 | 7 / 7 / 9 |
| 200 | weekend | 7 | 5 / 7 / 8 |
| 200 | high | 7 | 54342 / 74686 / 142424 |
| 200 | normal | 7 | 26 / 202 / 273 |
| 200 | first | 7 | 8.938 / 14.693 / 20.631 |
| 200 | build | 10 | 1.922 / 3.375 / 7.516 |
| 200 | engine | 10 | 34.594 / 61.211 / 63.453 |
| 200 | gap_hours | 7 | 32361 / 52645 / 120263 |
| 200 | gap_high | 7 | 32961 / 53305 / 121043 |

## 3. 十五份供需审计

| 输入 | 支持 | 最低需求分钟 | 目标分钟 | 有效容差分钟 | 供需下界分钟 |
|---|---|---|---|---|---|
| s18-pressure-50-seed-0 | True | 342240 | 320981 | 22080 | 0 |
| s18-pressure-50-seed-1 | True | 342240 | 323071 | 22080 | 0 |
| s18-pressure-50-seed-2 | True | 342240 | 323768 | 22080 | 0 |
| s18-pressure-50-seed-3 | True | 342240 | 322142 | 22080 | 0 |
| s18-pressure-50-seed-4 | True | 342240 | 322606 | 22080 | 0 |
| s18-pressure-100-seed-0 | True | 699360 | 656826 | 45120 | 0 |
| s18-pressure-100-seed-1 | True | 699360 | 659149 | 45120 | 0 |
| s18-pressure-100-seed-2 | True | 699360 | 662400 | 45120 | 0 |
| s18-pressure-100-seed-3 | True | 699360 | 661007 | 45120 | 0 |
| s18-pressure-100-seed-4 | True | 699360 | 662399 | 45120 | 0 |
| s18-pressure-200-seed-0 | True | 1443360 | 1330839 | 91200 | 21321 |
| s18-pressure-200-seed-1 | True | 1443360 | 1333627 | 91200 | 18533 |
| s18-pressure-200-seed-2 | True | 1443360 | 1331768 | 91200 | 20392 |
| s18-pressure-200-seed-3 | True | 1443360 | 1340361 | 91200 | 11799 |
| s18-pressure-200-seed-4 | True | 1443360 | 1334555 | 91200 | 17605 |

## 4. 次数层下界与预算

C 全阶段记录墙钟 3606.035 秒，超过 3600 秒约 6.035 秒；这是预算口径偏差，不能宣称严格墙钟达标。截止后状态落盘、哈希及验证仍有开销；没有完整阶段时间轨迹，不能精确归因每一秒。所有控制参数原样保留，未扩大限时。

| 人数 | data seed | 目标 | 状态 | 最好值 | bound | solver秒 | 输入预算秒 |
|---|---|---|---|---|---|---|---|
| 200 | 0 | lb_hours | OPTIMAL | 21321 | 21321 | 8.218 | 600 |
| 200 | 0 | lb_high | OPTIMAL | 21381 | 21381 | 11.12 | 600 |
| 100 | 0 | lb_hours | OPTIMAL | 0 | 0 | 0.836 | 600 |
| 100 | 0 | lb_high | OPTIMAL | 60 | 60 | 3.338 | 600 |
| 50 | 0 | lb_hours | OPTIMAL | 0 | 0 | 0.496 | 600 |
| 50 | 0 | lb_high | OPTIMAL | 60 | 60 | 4.535 | 600 |
| 200 | 1 | lb_hours | OPTIMAL | 18533 | 18533 | 6.639 | 600 |
| 200 | 1 | lb_high | OPTIMAL | 18593 | 18593 | 14.628 | 600 |
| 200 | 2 | lb_hours | OPTIMAL | 20392 | 20392 | 6.681 | 600 |
| 200 | 2 | lb_high | FEASIBLE | 21431 | 20452 | 59.797 | 600 |
| 200 | 3 | lb_hours | OPTIMAL | 11799 | 11799 | 10.126 | 600 |
| 200 | 3 | lb_high | FEASIBLE | 12215 | 11859 | 59.9 | 600 |
| 200 | 4 | lb_hours | OPTIMAL | 17605 | 17605 | 11.827 | 600 |
| 200 | 4 | lb_high | FEASIBLE | 17725 | 17665 | 59.484 | 600 |

2026-10-23 更正：本机mtime重核五份200人相邻最终写出间隔约632.46/644.30/674.73/671.16/628.42秒，均高于单输入600秒；间隔含交接准备且Git不保存mtime。总超6.035秒不能代表单输入偏差只有6秒，50/100人提前结束留出余量。截止后逐格publish、全目录哈希、验证均有尾部成本；格子级not_run缺截止证据，原降序遍历的信息覆盖也不足。已求解格的下界/计数证据保留，原硬墙钟未达，不追认、不重跑；方法、逐输入表和与Claude数字的取整差异见[报告更正](step1-measurement-2026-10-13.md#2026-10-23-更正)。

## 5. 完整取舍表（次数层）

a=夜班实际极差上限，b=周末实际极差上限。O=OPTIMAL，F=FEASIBLE，I=INFEASIBLE，i=implied_infeasible，—=not_run，U=UNKNOWN。O/F 后为工时最好值/bound；Δ 为相对 lb_hours 的次数层代价：单值=精确，区间=仅界，?=不可计算。它不是完整排班公平代价；次数层可行不保证按天可排。I/i 的详细推断来源见原始 JSON。

### 200 人，data seed 0

| a \ b | 6 | 5 | 4 | 3 | 2 | 1 | 0 |
|---|---|---|---|---|---|---|---|
| 9 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 |
| 8 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 |
| 7 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 |
| 6 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 | O 21321/21321; Δ0 |
| 5 | F 22916/21321; Δ{"kind":"interval","proven":false,"lower":0,"upper":1595.0} | — | — | — | — | — | — |
| 4 | — | — | — | — | — | — | — |
| 3 | — | — | — | — | — | — | — |
| 2 | — | — | — | — | — | — | — |
| 1 | — | — | — | — | — | — | — |
| 0 | — | — | — | — | — | — | — |

自洽检查：`{"optimal_grid_monotone":true,"lb_hours_le_hours_9_6":true,"lb_high_grid_check_applicable":true,"lb_high_le_grid_expression":true,"lb_hours_grid_equality":{"applicable":false,"passed":null},"lb_high_grid_equality":{"applicable":false,"passed":null}}`。

### 100 人，data seed 0

| a \ b | 6 | 5 | 4 | 3 | 2 | 1 | 0 |
|---|---|---|---|---|---|---|---|
| 9 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 8 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 7 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 6 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 5 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 4 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 3 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 2 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 1 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 0 | I | i | i | i | i | i | i |

自洽检查：`{"optimal_grid_monotone":true,"lb_hours_le_hours_9_6":true,"lb_high_grid_check_applicable":true,"lb_high_le_grid_expression":true,"lb_hours_grid_equality":{"applicable":false,"passed":null},"lb_high_grid_equality":{"applicable":true,"passed":true}}`。

### 50 人，data seed 0

| a \ b | 6 | 5 | 4 | 3 | 2 | 1 | 0 |
|---|---|---|---|---|---|---|---|
| 9 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 8 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 7 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 6 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 5 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 4 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 3 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 2 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 1 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 | O 0/0; Δ0 |
| 0 | I | i | i | i | i | i | i |

自洽检查：`{"optimal_grid_monotone":true,"lb_hours_le_hours_9_6":true,"lb_high_grid_check_applicable":true,"lb_high_le_grid_expression":true,"lb_hours_grid_equality":{"applicable":false,"passed":null},"lb_high_grid_equality":{"applicable":true,"passed":true}}`。

### 200 人，data seed 1

| a \ b | 6 | 5 | 4 | 3 | 2 | 1 | 0 |
|---|---|---|---|---|---|---|---|
| 9 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | F 83705/18533; Δ{"kind":"interval","proven":false,"lower":0,"upper":65172.0} |
| 8 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 |
| 7 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 |
| 6 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 |
| 5 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | F 44453/18533; Δ{"kind":"interval","proven":false,"lower":0,"upper":25920.0} |
| 4 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | O 18533/18533; Δ0 | U —/—; Δ? | — | — | — |
| 3 | — | — | — | — | — | — | — |
| 2 | — | — | — | — | — | — | — |
| 1 | — | — | — | — | — | — | — |
| 0 | — | — | — | — | — | — | — |

自洽检查：`{"optimal_grid_monotone":true,"lb_hours_le_hours_9_6":true,"lb_high_grid_check_applicable":true,"lb_high_le_grid_expression":true,"lb_hours_grid_equality":{"applicable":false,"passed":null},"lb_high_grid_equality":{"applicable":false,"passed":null}}`。

### 200 人，data seed 2

| a \ b | 6 | 5 | 4 | 3 | 2 | 1 | 0 |
|---|---|---|---|---|---|---|---|
| 9 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 |
| 8 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 |
| 7 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | F 84712/20392; Δ{"kind":"interval","proven":false,"lower":0,"upper":64320.0} |
| 6 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | O 20392/20392; Δ0 | F 24124/20392; Δ{"kind":"interval","proven":false,"lower":0,"upper":3732.0} | — |
| 5 | — | — | — | — | — | — | — |
| 4 | — | — | — | — | — | — | — |
| 3 | — | — | — | — | — | — | — |
| 2 | — | — | — | — | — | — | — |
| 1 | — | — | — | — | — | — | — |
| 0 | — | — | — | — | — | — | — |

自洽检查：`{"optimal_grid_monotone":true,"lb_hours_le_hours_9_6":true,"lb_high_grid_check_applicable":true,"lb_high_le_grid_expression":null,"lb_hours_grid_equality":{"applicable":false,"passed":null},"lb_high_grid_equality":{"applicable":false,"passed":null}}`。

### 200 人，data seed 3

| a \ b | 6 | 5 | 4 | 3 | 2 | 1 | 0 |
|---|---|---|---|---|---|---|---|
| 9 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 |
| 8 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 |
| 7 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 |
| 6 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | O 11799/11799; Δ0 | F 11876/11799; Δ{"kind":"interval","proven":false,"lower":0,"upper":77.0} | — |
| 5 | — | — | — | — | — | — | — |
| 4 | — | — | — | — | — | — | — |
| 3 | — | — | — | — | — | — | — |
| 2 | — | — | — | — | — | — | — |
| 1 | — | — | — | — | — | — | — |
| 0 | — | — | — | — | — | — | — |

自洽检查：`{"optimal_grid_monotone":true,"lb_hours_le_hours_9_6":true,"lb_high_grid_check_applicable":true,"lb_high_le_grid_expression":null,"lb_hours_grid_equality":{"applicable":false,"passed":null},"lb_high_grid_equality":{"applicable":false,"passed":null}}`。

### 200 人，data seed 4

| a \ b | 6 | 5 | 4 | 3 | 2 | 1 | 0 |
|---|---|---|---|---|---|---|---|
| 9 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 |
| 8 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | F 17930/17605; Δ{"kind":"interval","proven":false,"lower":0,"upper":325.0} | O 17605/17605; Δ0 |
| 7 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | F 43741/17605; Δ{"kind":"interval","proven":false,"lower":0,"upper":26136.0} |
| 6 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | O 17605/17605; Δ0 | F 18301/17605; Δ{"kind":"interval","proven":false,"lower":0,"upper":696.0} | — |
| 5 | — | — | — | — | — | — | — |
| 4 | — | — | — | — | — | — | — |
| 3 | — | — | — | — | — | — | — |
| 2 | — | — | — | — | — | — | — |
| 1 | — | — | — | — | — | — | — |
| 0 | — | — | — | — | — | — | — |

自洽检查：`{"optimal_grid_monotone":true,"lb_hours_le_hours_9_6":true,"lb_high_grid_check_applicable":true,"lb_high_le_grid_expression":null,"lb_hours_grid_equality":{"applicable":false,"passed":null},"lb_high_grid_equality":{"applicable":false,"passed":null}}`。

## 6. 每次质量调用的目标观测

保留完整 solution_info；这里的频率只表示本批返回解元数据差异，不能证明具体子求解器存在 bug，也不能反推旧批 619 差异的来源。

| trial | 层 | 调用状态 | response | solution | 差值 | 分类 | solution_info |
|---|---|---|---|---|---|---|---|
| m2-search-0 | high | FEASIBLE | 60 | 60 | 0 | consistent | graph_arc_lns (d=7.48e-01 s=106 t=0.10 p=0.60 stall=2 h=base) [hint] |
| m2-search-0 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_arc_lns (d=4.62e-01 s=29 t=0.10 p=0.50 stall=1 h=base) [combined with: graph_var_lns (d=2.9...] |
| m2-search-1 | high | FEASIBLE | 60 | 60 | 0 | consistent | graph_cst_lns (d=9.01e-01 s=63 t=0.10 p=0.83 stall=6 h=base) [hint] |
| m2-search-1 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_dec_lns (d=7.52e-01 s=35 t=0.10 p=0.75 stall=0 h=base) |
| m2-search-2 | high | OPTIMAL | 60 | 60 | 0 | consistent | ls_restart_perturb(batch:1 lin{mvs:104 evals:3'195} #w_updates:41 #perturb:0) |
| m2-search-2 | normal | OPTIMAL | 0 | 0 | 0 | consistent | ls_restart(batch:1 lin{mvs:2'678 evals:54'911} #w_updates:478 #perturb:0) |
| m2-search-3 | high | FEASIBLE | 60 | 60 | 0 | consistent | graph_arc_lns (d=3.59e-01 s=60 t=0.10 p=0.33 stall=0 h=base) [hint] |
| m2-search-3 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_var_lns (d=4.62e-01 s=32 t=0.10 p=0.50 stall=0 h=base) [combined with: graph_var_lns (d=2.9...] |
| m2-search-4 | high | FEASIBLE | 120 | 120 | 0 | consistent | graph_var_lns (d=7.98e-01 s=111 t=0.10 p=0.67 stall=6 h=base) [hint] |
| m2-search-4 | normal | OPTIMAL | 0 | 0 | 0 | consistent | rnd_var_lns (d=7.52e-01 s=36 t=0.10 p=0.75 stall=0 h=base) |
| m2-search-5 | high | FEASIBLE | 180 | 180 | 0 | consistent | graph_arc_lns (d=6.36e-01 s=101 t=0.10 p=0.57 stall=5 h=base) [combined with: graph_var_lns (d=8.5...] |
| m2-search-5 | normal | OPTIMAL | 0 | 0 | 0 | consistent | rnd_var_lns (d=6.41e-01 s=30 t=0.10 p=0.67 stall=2 h=base) |
| m2-search-6 | high | FEASIBLE | 60 | 60 | 0 | consistent | rnd_cst_lns (d=9.13e-01 s=99 t=0.10 p=0.83 stall=5 h=base) [hint] [combined with: rins_lp_lns (d=2.81e...] |
| m2-search-6 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_cst_lns (d=7.07e-01 s=26 t=0.10 p=1.00 stall=0 h=base) |
| m2-search-7 | high | FEASIBLE | 60 | 60 | 0 | consistent | graph_cst_lns (d=6.41e-01 s=70 t=0.10 p=0.67 stall=3 h=base) [hint] |
| m2-search-7 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_arc_lns (d=7.07e-01 s=23 t=0.10 p=1.00 stall=0 h=base) |
| m2-search-8 | high | FEASIBLE | 60 | 60 | 0 | consistent | ls_restart_perturb(batch:1 lin{mvs:1'993 evals:41'541} gen{mvs:1 evals:27} #w_updates:477 #perturb:0) |
| m2-search-8 | normal | OPTIMAL | 0 | 0 | 0 | consistent | ls_restart_decay_compound(batch:1 lin{mvs:0 evals:61} gen{mvs:226 evals:5'975} comp{mvs:18 btracks:104} #w_updates:2 #perturb:0) |
| m2-search-9 | high | FEASIBLE | 60 | 60 | 0 | consistent | rnd_cst_lns (d=8.08e-01 s=65 t=0.10 p=0.75 stall=1 h=base) [hint] [combined with: rnd_var_lns (d=9.14e...] |
| m2-search-9 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_var_lns (d=4.62e-01 s=36 t=0.10 p=0.50 stall=0 h=base) |
| m1-search-0 | high | FEASIBLE | 240 | 240 | 0 | consistent | graph_cst_lns (d=8.03e-01 s=113 t=0.10 p=0.67 stall=4 h=base) [hint] |
| m1-search-0 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_var_lns (d=3.55e-01 s=91 t=0.10 p=0.50 stall=1 h=base) |
| m1-search-1 | high | FEASIBLE | 60 | 60 | 0 | consistent | graph_arc_lns (d=7.33e-01 s=153 t=0.10 p=0.64 stall=9 h=base) [hint] |
| m1-search-1 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_dec_lns (d=5.83e-01 s=59 t=0.10 p=0.57 stall=4 h=base) |
| m1-search-2 | high | FEASIBLE | 300 | 300 | 0 | consistent | rnd_cst_lns (d=8.70e-01 s=155 t=0.10 p=0.71 stall=3 h=base) [hint] [combined with: rnd_var_lns (d=5.66e...] |
| m1-search-2 | normal | OPTIMAL | 0 | 0 | 0 | consistent | ls_restart_perturb(batch:1 lin{mvs:763 evals:22'275} gen{mvs:3 evals:248} #w_updates:147 #perturb:0) |
| m1-search-3 | high | FEASIBLE | 120 | 120 | 0 | consistent | rins_lp_lns (d=2.56e-01 s=116 t=0.10 p=0.46 stall=0 h=base) |
| m1-search-3 | normal | OPTIMAL | 0 | 0 | 0 | consistent | ls_restart_compound_perturb(batch:1 lin{mvs:0 evals:255} gen{mvs:1'054 evals:34'007} comp{mvs:54 btracks:500} #w_updates:6 #perturb:0) [combined with: rnd_cst_lns (d=5.83e...] |
| m1-search-4 | high | FEASIBLE | 60 | 60 | 0 | consistent | rnd_cst_lns (d=7.39e-01 s=151 t=0.10 p=0.62 stall=0 h=base) [hint] |
| m1-search-4 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_cst_lns (d=6.06e-01 s=70 t=0.10 p=0.60 stall=0 h=base) |
| m1-search-5 | high | FEASIBLE | 60 | 60 | 0 | consistent | ls_restart_perturb(batch:1 lin{mvs:2'097 evals:51'953} gen{mvs:2 evals:125} #w_updates:326 #perturb:0) |
| m1-search-5 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_arc_lns (d=5.68e-01 s=68 t=0.10 p=0.60 stall=0 h=base) |
| m1-search-6 | high | FEASIBLE | 360 | 360 | 0 | consistent | graph_arc_lns (d=6.96e-01 s=108 t=0.10 p=0.57 stall=5 h=base) [hint] |
| m1-search-6 | normal | OPTIMAL | 0 | 0 | 0 | consistent | ls_restart(batch:1 lin{mvs:1'368 evals:33'407} gen{mvs:3 evals:176} #w_updates:250 #perturb:0) [combined with: ls_restart_decay(bat...] |
| m1-search-7 | high | FEASIBLE | 120 | 120 | 0 | consistent | ls_restart(batch:1 lin{mvs:2'792 evals:61'691} gen{mvs:1 evals:59} #w_updates:468 #perturb:0) |
| m1-search-7 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_arc_lns (d=5.68e-01 s=62 t=0.10 p=0.60 stall=0 h=base) |
| m1-search-8 | high | FEASIBLE | 120 | 120 | 0 | consistent | ls_restart(batch:1 lin{mvs:496 evals:10'994} gen{mvs:2 evals:140} #w_updates:180 #perturb:0) |
| m1-search-8 | normal | OPTIMAL | 0 | 0 | 0 | consistent | rnd_cst_lns (d=6.41e-01 s=43 t=0.10 p=0.67 stall=0 h=base) |
| m1-search-9 | high | FEASIBLE | 300 | 300 | 0 | consistent | graph_arc_lns (d=6.52e-01 s=146 t=0.10 p=0.57 stall=0 h=base) [hint] |
| m1-search-9 | normal | OPTIMAL | 0 | 0 | 0 | consistent | graph_var_lns (d=2.52e-01 s=62 t=0.10 p=0.40 stall=0 h=base) |
| m0-search-0 | high | FEASIBLE | 54342 | 54342 | 0 | consistent | rnd_var_lns (d=5.38e-01 s=86 t=0.10 p=0.50 stall=0 h=base) |
| m0-search-0 | normal | FEASIBLE | 55 | 55 | 0 | consistent | graph_arc_lns (d=1.86e-01 s=81 t=0.10 p=0.00 stall=0 h=base) [hint] |
| m0-search-1 | high | FEASIBLE | 61696 | 61696 | 0 | consistent | ls_restart_decay(batch:1 lin{mvs:13 evals:1'040} gen{mvs:2 evals:46} #w_updates:7 #perturb:0) |
| m0-search-1 | normal | FEASIBLE | 26 | 26 | 0 | consistent | rnd_var_lns (d=4.62e-01 s=51 t=0.10 p=0.50 stall=0 h=base) |
| m0-search-2 | high | FEASIBLE | 83217 | 74686 | 8531 | response_above_solution | graph_cst_lns (d=7.07e-01 s=20 t=0.10 p=1.00 stall=0 h=base) |
| m0-search-2 | normal | FEASIBLE | 202 | 202 | 0 | consistent | graph_arc_lns (d=5.00e-01 s=14 t=0.10 p=0.00 stall=0 h=base) |
| m0-search-3 | high | FEASIBLE | 97571 | 92291 | 5280 | response_above_solution | rnd_var_lns (d=5.00e-01 s=10 t=0.10 p=0.00 stall=0 h=base) |
| m0-search-3 | normal | UNKNOWN | — | — | — | — | — |
| m0-search-5 | high | FEASIBLE | 71804 | 63938 | 7866 | response_above_solution | graph_cst_lns (d=5.00e-01 s=19 t=0.10 p=0.00 stall=0 h=base) |
| m0-search-5 | normal | FEASIBLE | 125 | 125 | 0 | consistent | graph_dec_lns (d=5.00e-01 s=18 t=0.10 p=0.00 stall=0 h=base) |
| m0-search-6 | high | UNKNOWN | — | — | — | — | — |
| m0-search-6 | normal | UNKNOWN | — | — | — | — | — |
| m0-search-8 | high | UNKNOWN | — | — | — | — | — |
| m0-search-8 | normal | UNKNOWN | — | — | — | — | — |

| solution_info 首项 | 总调用 | 一致 | 报告偏高 | 报告偏低 | 不可比较 |
|---|---|---|---|---|---|
| (无返回解信息) | 5 | 0 | 0 | 0 | 5 |
| graph_arc_lns | 12 | 12 | 0 | 0 | 0 |
| graph_cst_lns | 7 | 5 | 2 | 0 | 0 |
| graph_dec_lns | 3 | 3 | 0 | 0 | 0 |
| graph_var_lns | 5 | 5 | 0 | 0 | 0 |
| ls_restart | 4 | 4 | 0 | 0 | 0 |
| ls_restart_compound_perturb | 1 | 1 | 0 | 0 | 0 |
| ls_restart_decay | 1 | 1 | 0 | 0 | 0 |
| ls_restart_decay_compound | 1 | 1 | 0 | 0 | 0 |
| ls_restart_perturb | 4 | 4 | 0 | 0 | 0 |
| rins_lp_lns | 1 | 1 | 0 | 0 | 0 |
| rnd_cst_lns | 5 | 5 | 0 | 0 | 0 |
| rnd_var_lns | 5 | 4 | 1 | 0 | 0 |

## 7. 第一批中断记录（不混入上述分布）

第一批目录 `docs/results/s18-step1-measurement-20261013/` 保持 incomplete，M2/M1 各十次全部可发布（M2 一次 optimal、其余 time_limit；M1 全部 time_limit），M0/C 无落盘结果。只读目录校验通过。执行会话退出码 1073807364，根因未知；原 manifest 和全部文件未修改。第二批按新注册完整执行，没有选择性只重跑坏结果。
