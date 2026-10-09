# S14 统计与公平台账 — 实施计划

## 1. 数据库（迁移 0003）

- `ward.ledger_window`：`year` / `rolling_12m`，默认 `year`。
- `ledger_opening`：`(ward_id, ledger_key, staff_code)` 唯一，字段为 `count`、`as_of`；开启行级安全。应用角色有增、删、改、查权限。修改时整体替换某个台账的全部期初值，并在审计中记录。

## 2. 计算（`api/src/nsched_api/domain/ledgers.py`）

- `ledger_definitions(rules)`：台账名称 → (班次选择器, 日期选择器)；不一致时报 `LEDGER_KEY_CONFLICT`（在 `validate_entries` 中检查）。
- `balances(conn, ward_id, before, keys, staff_codes)`：对每个台账计算期初值和窗口内、`before` 之前开始的各周期计数。
  - 各周期用自己当前班表对应的输入快照（`solve_input`）还原日期、节假日和班种，再用引擎的 `resolve_shifts` / `resolve_dates` 解析规则的选择器；
  - 只计入当前在册人员。
- 快照组装（`snapshot.build`）写入 `history.ledgers`。
- `UNKNOWN_LEDGER` 改为保存规则时的警告（与 S03-Q4 同类）。

## 3. 统计（`domain/statistics.py`）

- 范围内的周期：开始日期在范围内、且已有当前班表的周期。
- 每个周期用 `quality_report` 中的人员统计（以该版本的输入快照为准）累加。
- 台账余额：`balances(before = 范围结束日 + 1)`。
- 导出：openpyxl，一张"汇总"表加一张"各周期"表。

## 4. 接口

| 接口 | 说明 |
|---|---|
| `GET /wards/{w}/ledgers` | 台账名称、统计窗口、期初值 |
| `PUT /wards/{w}/ledgers/{key}/opening` | `{expected_version, as_of, counts}` |
| `PATCH /wards/{w}/settings` | `{expected_version, ledger_window}` |
| `GET /wards/{w}/statistics?from=&to=` | 多周期统计 |
| `GET /wards/{w}/statistics.xlsx?from=&to=` | 导出 |

## 5. 前端

新页面"统计与台账"（`web/src/pages/Statistics.tsx`）：日期范围、统计表（含台账列）、导出、台账设置卡片（统计窗口、期初值编辑）。
