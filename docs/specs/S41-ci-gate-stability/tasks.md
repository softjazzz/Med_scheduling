# S41 任务

- [x] T1 调查 grid-200 门槛来源与云端数据（spec §2）。读 S08 AC-09 细则与 S18 任务书 §3.1；用 `gh run view --log` 抽取 9 次运行的四组 `framesMs`，统计掉帧与 long task；二项分布估算失败率。只读，未改代码。
- [x] T2 S36 409 红灯（spec §3.1–3.2）。
  - 方法：仓库外副本（会话临时目录 `repro-s36-crossday.mjs`，由 `make-repro.mjs` 从当前 `s36-tiered-oncall-ledger.mjs` 生成），只改一个变量：第 5 段移动端的 `nowUtc` 固定为 `${nextDate}T${REPRO_AT}+08:00`（`nextDate = firstDate + 1`），复现 CI 当时“浏览器日期仍是 firstDate、上海已过午夜”的关系；其余流程、断言与真实 API/PG/Chrome 夹具不变。本机构建 `npm ci` + `npm run build` 后运行。
  - 红（`REPRO_AT=00:30`，exit 1）：`called_at=2026-12-02T00:28:00+08:00 -> 409 ONCALL_DUTY_CONFLICT`，`conflict_kind=active_oncall_event`，指向 OC01 的第 4 段事件（`duty_date=2026-12-01`，到岗 `2026-12-02T00:15+08:00`，交接 `02:30+08:00`），失败消息与 CI 运行 46690478654 相同：`create mobile call event: 409`。
  - 对照（`REPRO_AT=02:40`，exit 0）：同一副本 `called_at=02:38+08:00 -> 201`，16 项检查通过。冲突仅由第 4 段回填窗口 [00:15, 02:30) 引起，已证实。
  - 本机不复现的原因：本机浏览器时区为上海，`firstDate+1 00:15` 总在未来。
- [ ] T3 待用户选定 grid-200 方案（spec §2.4，推荐 A）后，先改 S08 spec/本规格，再写红灯，再实现。
- [ ] T4 待用户确认 S36 方案（spec §3.3，推荐 S1）后实施；绿灯需含：原文件本机通过、用 T2 副本方法验证固定 00:30 时不再冲突。
- [ ] T5 收口：focused 门禁受控提交；不推送，除非用户同意。
