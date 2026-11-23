# S26（1B）同日多班兼容性 — 任务清单

每个功能按“公开入口/领域接缝红灯测试 → 最小实现 → 绿灯回归”推进；完成后勾选并注明对应 AC。四项 P1 审阅发现均已绑定独立的可观察失败用例。

## 0. 规格定稿与设计同步（本轮执行）

- [x] T0.1 按首轮审阅意见修订 `S26` 三件套：补齐多班发布差异与拦截、占位态双向充要约束、无损写回与模板版本升级、服务归属授权、主班＋备班跨日边界及组合班时段/计薪分离（全部 AC）。
- [x] T0.2 同步更新 `docs/design/constraint-model.md` 第 11 节与 `docs/specs/README.md` 索引，准备 `--mode docs` 受控提交（全部 AC）。

## 1. API 持久化、往返、无损守卫与服务归属（首个实现提交）

- [x] T1.1 新建 `api/tests/test_multi_assignment_roundtrip.py`，先写公开 API 红灯用例：
  - 七类样例（旧单班、两段组合班 480m/420m、主班＋备班含 `07:59/08:00` 跨日边界，以及合成夹具验证的主班＋二值、仅备班、备班＋二值、应急二值＋三值）保存与回读（AC-01、AC-02）；
  - **P1 失败用例（无损写回 / 模板升级）**：同码模板从 `v1` 升为 `v2` 后，旧客户端通过 `cells` 仅改另一格，断言已发布 `v1` 历史时段不被 `v2` 静默篡改或补造；多班版本被旧 `cells` 写回时返回 `409 LEGACY_CELLS_WRITE_LOSSY` 且版本号与内容不变（AC-03）；
  - **P1 失败用例（服务归属越权）**：病区写权限在公开 API 提交无权大科或其他院区的 `service_scope`，断言返回 `403 FORBIDDEN_SERVICE_SCOPE` 且不新增班表版本（AC-06）。
- [x] T1.2 新增 Alembic 迁移 `0012`（并同步 S23 预检/演练 schema head 至 `0012` 与 `0012->0011` 降级守卫）并在 `domain/rosters.py`、`routes/rosters.py` 实现服务端字段解析、归属核验与无损写回判定，使 T1.1 转绿且既有单班 API、迁移及演练测试全绿（AC-01–AC-03、AC-06）。

## 2. 发布守卫与多班发布拦截（早于任何多班发布放开）

- [x] T2.1 新建 `api/tests/test_multi_assignment_publishing_guard.py`，先写红灯用例：
  - **P1 失败用例（多班发布拦截）**：含多班或听班的版本可保存草稿，调用发布接口返回 `422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`，填写 `unlock_reason` 仍被拦截（AC-04）；
  - **P1 失败用例（只改二值 & 越权改二值）**：在发布差异与授权校验路径构造“主班未动、只改同日二值”与“仅获准改主班却同时改二值”，断言准确检出变更并拒绝未授权发布（`PUBLISHED_CHANGE_NOT_AUTHORIZED`）（AC-04）。
- [x] T2.2 在 `domain/publishing.py` 按完整 `assignments` 实现差异计算、授权核对与 1B 阶段多班发布拦截（注明 2B+2C 完成后再按审批状态放开），使 T2.1 转绿且既有发布回归全绿（AC-04）。

## 3. 引擎路线 A、`ONCALL_ONLY` 充要语义与独立校验

- [x] T3.1 新建 `engine/tests/test_multi_assignment_route_a.py`，先写红灯用例：
  - **P1 失败用例（`ONCALL_ONLY` 双向充要与 T13 完整周末）**：三个固定班表分别在求解器编译与独立校验器 `evaluate_schedule` 上验证：① 周六仅备班＋周日休息不满足完整周末；② 两天真正休息满足完整周末；③ 完全无听班日期选出 `ONCALL_ONLY` 报硬违规/不可行（AC-05）；
  - **组合班时段/计薪分离 & 主班＋备班跨日边界**：验证两段合计 480m、`paid_minutes=420` 时在岗覆盖 `+1`、冲突/休息读 480m、T06/T09 读 420m；验证次日 `07:59` 重叠报硬违规、`08:00` 首尾相接合法（AC-01、AC-02）；
  - 含听班安排的小规模随机固定班表交叉验证（编译 vs 独立校验逐规则一致），以及历史 `nsched-problem/v1` 单班指纹不变测试（AC-03、AC-05）。
- [x] T3.2 在 `engine/src/nsched_engine/problem/`、`selectors.py`、`compile/model_builder.py` 与 `check/checker.py` 完成最小实现，使 T3.1 转绿且全量引擎回归无退化（AC-01–AC-03、AC-05）。

## 4. 锁定粒度、7 条旧路径护栏与前端防误写

- [x] T4.1 扩展 `locks` 粒度（支持 `assignment_id` / `(staff, date, slot)` 并向下兼容 `{staff, date}`），先红后绿覆盖主班与听班独立锁定（AC-07）。
- [x] T4.2 补齐节假日、锁定、差异（`diff`）、缺岗修复、换班、导入导出、台账 7 条旧路径兼容回归用例，确认单班无退化且多班不静默丢班（AC-07）。
- [x] T4.3 更新 `web/src/api/types.ts` 与工作台只读防误写守卫（`has_multi_assignments=true` 时禁止以旧 `cells` 提交），补前端单元测试（AC-03）。

## 5. 验收与收口

- [x] T5.1 串行执行专项门禁（engine/api 静态检查与回归 + web 类型/单测/构建），核对 `git diff --check` 与环境清理（全量门禁与浏览器 E2E 留待阶段一集成收口）。
- [x] T5.2 编写 `docs/specs/S26-multi-assignment-compatibility/report.md`，记录红绿日志、AC 对照、已知边界（反例 A/B、2B/2C 多班发布前置与 §17.9 待定项），走受控提交，不推送。
