# S41 任务

- [x] T1 调查 grid-200 门槛来源与云端数据（spec §2）。读 S08 AC-09 细则与 S18 任务书 §3.1；用 `gh run view --log` 抽取 9 次运行的四组 `framesMs`，统计掉帧与 long task；二项分布估算失败率。只读，未改代码。
- [x] T2 S36 409 红灯（spec §3.1–3.2）。
  - 方法：仓库外副本（会话临时目录 `repro-s36-crossday.mjs`，由 `make-repro.mjs` 从当前 `s36-tiered-oncall-ledger.mjs` 生成），只改一个变量：第 5 段移动端的 `nowUtc` 固定为 `${nextDate}T${REPRO_AT}+08:00`（`nextDate = firstDate + 1`），复现 CI 当时“浏览器日期仍是 firstDate、上海已过午夜”的关系；其余流程、断言与真实 API/PG/Chrome 夹具不变。本机构建 `npm ci` + `npm run build` 后运行。
  - 红（`REPRO_AT=00:30`，exit 1）：`called_at=2026-12-02T00:28:00+08:00 -> 409 ONCALL_DUTY_CONFLICT`，`conflict_kind=active_oncall_event`，指向 OC01 的第 4 段事件（`duty_date=2026-12-01`，到岗 `2026-12-02T00:15+08:00`，交接 `02:30+08:00`），失败消息与 CI 运行 46690478654 相同：`create mobile call event: 409`。
  - 对照（`REPRO_AT=02:40`，exit 0）：同一副本 `called_at=02:38+08:00 -> 201`，16 项检查通过。冲突仅由第 4 段回填窗口 [00:15, 02:30) 引起，已证实。
  - 本机不复现的原因：本机浏览器时区为上海，`firstDate+1 00:15` 总在未来。
- [x] T3 grid-200 方案 A（AC-01、AC-02）。先改 S08 spec AC-09（云端补充段）与本规格 §5。
  - 红：新增 `web/e2e/grid-200-gate.test.mjs`（vitest include 增加 `e2e/**/*.test.mjs`），`grid-200-gate.mjs` 不存在时测试文件加载失败（1 failed, no tests）。
  - 绿：新增纯函数 `grid-200-gate.mjs`，7 项通过：未设/空为 local，仅 `ci` 为 ci，其余值抛错；local 下阻塞项与原两条标签逐字相同；用云端 46690433348 的样本（5 帧 33.3ms）ci 不阻塞、local 阻塞；S08 红灯形态（long task、max 120ms）在 ci 下仍阻塞。
  - 接线：`grid-200.mjs` 只经该函数判定，只报告项写入 `metrics.reported_only` 并打印 `REPORT ONLY`；`ci.yml` 仅在 run.mjs 步骤设 `NSCHED_PERF_PROFILE=ci`。
  - 本机真实浏览器（`node e2e/grid-200.mjs`，40 项）：未设变量 exit 0，p95 16.90ms，long task 只报告；`ci` exit 0，**本次本机也掉 6 帧，p95 33.30ms，按 ci 只报告**，max 50.10ms、long task 0 阻塞通过；`bogus` exit 1，报 `NSCHED_PERF_PROFILE must be unset or "ci"`。注意：本机同样会出现 ≥4 帧掉帧，本机全量门禁的 p95 判据未改，仍可能因机器负载失败。
- [x] T4 S36 方案 S1（AC-03）。第 4 段在呼叫弹窗选择 OC01 距 `firstDate` ≥ 2 天的最后一条已发布排班（断言存在），呼叫/到岗/重复签到/交接相对该日期；其余断言不变。
  - 绿（T2 同一方法，固定 `firstDate+1 00:30`）：`firstDate=2026-12-01`，回填事件移到 `2026-12-07`（窗口 12-08 00:15–02:30），移动端 `called_at=2026-12-02T00:28+08:00 -> 201`，exit 0。
  - 原文件本机 `node e2e/s36-tiered-oncall-ledger.mjs`：20 项通过，含跨午夜回填与 135 分钟断言。
- [x] T5 收口：`fe34c9b` 以 focused 模式受控提交（不是全量）：engine/api 风格与 Pyright、web 构建、vitest 77 项、`grid-200.mjs` 40 项（本机 p95 18.20ms）、`s36-tiered-oncall-ledger.mjs` 20 项通过。首次门禁因 worktree 缺 engine 虚拟环境（离线缓存缺 hypothesis）在第一步失败、未提交，`uv sync --frozen` 后重跑。未推送；云端效果需推送后由 CI 验证。
- [x] T6 云端验证（用户授权推送，2026-12-02）：推送 `codex/ci-flake-investigation`（HEAD `d8e6a1b`），运行 46780818448。Engine、API、Harness 通过；Web 任务里 grid-200 四组掉帧都是 0，200/1440 打印 `REPORT ONLY (ci) met: p95 16.70ms`，40 项通过。随后 `run.mjs` 在 `unsaved-navigation` 步骤失败：点击 AntD 下拉选项 `2041-02-05 至 2041-02-11` 时，元素先在视口外，随后从 DOM 脱离，30 秒超时。所以 S36 这次**没跑到**，修正后的 S36 尚无云端结果。该失败与本切片的两项修正无关，属于第三类不稳定：AntD 下拉虚拟列表点击。早先运行 46641134408（`a7aabf4`）在另一步骤点选项 `S001` 时也这样超时。不在本切片范围，另行处理。
