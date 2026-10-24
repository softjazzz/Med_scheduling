# 只读交互接口计时测试整改报告

日期：2026-10-24；基线 `40b0f2421e25e23c389292b882285d0bdfd74be4`。
用户明确授权按 Claude [任务书](../plans/2026-10-24-perf-test-hardening.md)实施，先红后绿，完整门禁后提交，暂不推送。

## 1. 范围与合同

只修改测试测法和相应文档；生产代码、依赖、时限数值、旧结果不变。
先更新 S03 AC-24、S07 AC-21、S08 AC-01、S10 AC-12 的测量口径，再动测试。
公开边界为 `api/tests/timing.py::measure/p95` 和现有真实 HTTP 接口。
时钟仅在辅助函数测试中注入；接口使用真实测试 PostgreSQL、引擎和 Worker，不模拟业务实现。

| AC | 测法与验收测试 |
|---|---|
| S03 AC-24 只读预览 | 预热 1 次＋5 样本中位数 < 2s；`test_fifty_staff_import_is_fast`；每次状态 200、create=50、errors=[] |
| S07 AC-21 质量报告 | 预热 1 次＋5 样本中位数 ≤ 2s；100 人 `test_end_to_end_generation_time`；每次状态 200、硬违规 0、100 人统计 |
| S07 AC-21 单格解释 | 预热 1 次＋5 样本中位数 ≤ 1s；同上；每次状态 200、绑定目标人员/日期、1–3 条依据 |
| S08 AC-01 即时校验 | 预热 1 次＋20 样本，原 `quantiles(n=20)[18]` exclusive p95 ≤ 300ms；`test_validation_is_fast_at_100_staff`；每次状态 200、全休构造有硬违规、软公平量存在 |
| S10 AC-12 顶班候选 | 预热 1 次＋5 样本中位数 ≤ 2s；100 人 `test_end_to_end_generation_time`；每次状态 200、候选非空 |

辅助函数不重试、不吞异常、不删除或裁剪离群值；每次计时包含 HTTP 回调及响应断言。
阈值失败的 assertion message 包含全部样本，成功运行也打印全部样本。
本轮是已批准的测量口径修订，不声称生产性能变快，也不追认历史超限为“误报”或通过。
预热排除冷启动，不因此声称证明了冷启动性能。

## 2. 红灯→绿灯及保护用例

按公开入口逐切片运行 `uv run pytest tests/test_timing.py -q`：

| 轮次 | 实际红灯 | 最小实现后的绿灯 |
|---|---|---|
| 预热及样本 | 新测试先写，缺 `timing` 模块，1 个收集错误 / 0.38s；没有通过移走既有实现制造红灯 | 新增 `measure`，预热默认 1 次不计样本，1 passed / 0.02s |
| p95 | `AttributeError: module timing has no attribute p95`，1 failed / 2 passed / 0.26s | 沿用原 exclusive 算法，3 passed / 0.02s；假时钟 1–20s 样本预期 19.95s |
| 无效次数 | runs=0/-1 或 warmup=-1 不拒绝，3 failed / 9 passed / 0.28s | 调用前拒绝无效次数，12 passed / 0.03s |

其余保护用例加入时已通过，不冒称曾观察生产缺陷：可配置 warmup=0/2；
5/1/1000/2/3 秒全部保留，中位数=3；预热或首个样本的 AssertionError/RuntimeError
原对象原样抛出、立即停止、不重试。用例不调用数据库，不模拟内部协作者。
日志在 `%TEMP%/nsched-perf-hardening-20261024-helper-{red,green}-{1,2,3}.log`。

静态检查初次发现一条测试函数签名超长，以及嵌套回调引用后来被重用为字符串的 `roster`；
分别换行及将 A 类质量请求路径命名为 `roster_path` 后，Ruff/格式通过、Pyright 0 errors / 0 warnings。
不删除断言或更改类型检查配置。

## 3. B 类与生产路径不变

对基线与工作区提取相应代码块比较（只归一化 CRLF/LF）：

- `test_perf_e2e.py` 从测试函数开头至首个 100 人分支之前的完整代码块逐字相同，包含 50/100 人生成原计时、30/60s 断言及 50 人修复原计时和 30s 断言。
- `test_import_templates.py` 的 t1→提交请求→t2，以及原 preview/create 与 commit/created 联合断言、`t2-t1 < 2.0` 断言逐字相同。预览最后一次响应保留给原联合断言，不重复写入提交。
- `git diff 40b0f24 -- engine/tests/perf` 无变化。
- `git diff 40b0f24 -- api/src engine/src web harness` 无变化；检查脚本和锁文件也未改动。

未添加 flaky、重试、skip、测试排除或改变默认门禁范围。

## 4. 三轮专项复测（完整门禁之外）

同一份测试连续串行运行三次，无代码改动、无并发测试/求解：

```powershell
uv run pytest tests/test_timing.py 'tests/test_perf_e2e.py::test_end_to_end_generation_time[100-60.0]' tests/test_import_templates.py::test_fifty_staff_import_is_fast tests/test_workbench_api.py::test_validation_is_fast_at_100_staff -q -s
```

每轮 15 passed（12 个辅助函数保护＋3 个真实 API 用例）。下表时间为秒，最后一列为毫秒；
显示值已四舍五入，[完整精度原始样本](2026-10-24-perf-test-hardening-samples.json)逐项保存，不丢离群值。

| 轮次 | pytest 耗时 | 顶班中位数 | 质量中位数 | 解释中位数 | 预览中位数 | 校验 p95(ms) |
|---|---|---|---|---|---|---|
| 1 | 56.78 | 0.8391 | 0.0906 | 0.1172 | 0.0118 | 87.83 |
| 2 | 51.83 | 0.8396 | 0.0916 | 0.1233 | 0.0125 | 81.21 |
| 3 | 50.08 | 0.8279 | 0.0826 | 0.1131 | 0.0101 | 84.62 |

三轮生成均为 `time_limit`，质量报告硬违规均为 0；日志显示端到端约 39.8/36.6/36.1s（原打印精度 1 位小数），
不称最优；仍执行原 100 人 ≤ 60s 断言。预览测量之后仅提交一次并执行原写入断言。
原始输出位于仓库外 `%TEMP%/nsched-perf-hardening-20261024-round-{1,2,3}.log`。
样本提取脚本首次未识别 pytest 点号前缀，未生成文件；修正只读解析后从上述日志提取，未重跑或改写数据。

## 5. 完整门禁与提交凭据

完成上述工作后冻结仓库文件，只有受控脚本的完整门禁全部通过才提交本记录：

```powershell
& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F C:/Users/Coldplay/AppData/Local/Temp/nsched-perf-hardening-20261024-commit.txt
```

日志为仓库外：

- `C:/Users/Coldplay/AppData/Local/Temp/nsched-perf-hardening-20261024-check.stdout.log`
- `C:/Users/Coldplay/AppData/Local/Temp/nsched-perf-hardening-20261024-check.stderr.log`

包含本报告的受控成功提交与原始日志为实际凭据，不预填未运行过的通过数字；
三轮专项或此前 `40b0f24` 的完整门禁都不能替代本次完整检查。
检查范围仍为 engine/API 的 lint、格式、类型、全量 pytest，Web 类型/单元/构建/真实浏览器，
以及 WSL harness 类型与单元；不会调用真实模型。

## 6. 风险、未完成项与环境

历史计时超限根因未确定；预热＋聚合也不能保证所有实际请求均在时限内。
不据三轮结果宣称修复性能缺陷或诊断资源争用根因；若完整门禁再超限，保留全部样本交回，不自行放宽。
S08 200 人浏览器验收、S21、300 秒生产预算尚未执行；其他暂缓项和真实模型授权边界不变。

开发只用合成数据，测试自动创建随机端口的私有 PostgreSQL，三轮夹具均正常退出。
没有连接/修改本机 5432、读取密钥或旧会话、推送、部署或调用真实模型。
完整门禁期间不编辑仓库、不并行运行其他测试/求解；完成后复核工作区干净、
共享 API 环境仍指向本目录、本次测试进程及端口已退出，不终止用户其他进程。
