# S18 200 人求解质量可信基线 — 阶段 1 报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-11 |
| 状态 | **阶段 1 完成，S18 整体仍在实施中** |
| 范围 | T1.1–T1.3：固化压力输入、输入身份、独立供需下界 |
| 分支 | `codex/s18-quality-baseline` |

## 1. 交付物

| 交付物 | 位置 |
|---|---|
| 固化的 200 人完整合成 payload、data seed、生成参数、基线提交和 fingerprint | `docs/results/s18-pressure-200-seed-0.json` |
| 独立供需审计器及命令行入口 | `tools/bench/s18_supply_audit.py` |
| 不复制生成逻辑的压力输入入口 | `tools/bench/s18_input.py` |
| 可复算的逐日、逐班覆盖和逐人员容量审计结果 | `docs/results/s18-supply-audit-200-seed-0.json` |
| 行为与边界测试 | `engine/tests/bench/test_s18_supply_audit.py` |

## 2. 验收对照

| AC | 阶段结论 | 证据 |
|---|---|---|
| AC-01 | `data_seed` 已独立命名并进入输入身份；搜索 seed 属于后续求解生命周期阶段 | 固化输入顶层字段；确定性测试 |
| AC-02 | 原 S02 的 200 人、31 天、seed 0、soft payload 未修改业务含义 | fingerprint 仍为 `sha256:3399fa14adc070ad15e979510cc44ee937cd4890fdb2988e1b70b52fa74a5eb3`；固化文件与生成器逐字段相等 |
| AC-03 | seed 0 的 T09 安全下界复算为 `21,321` 分钟 | 必需工时 `1,443,360`，折算目标 `1,330,839`，有效容差 `91,200`；固化审计结果和字面量断言 |
| AC-04 | 审计器不依赖编译/求解；覆盖重叠、T09 人员范围、硬资格、固定班次、长期缺勤、中途入职和容差有效性有边界测试 | `test_s18_supply_auditor_does_not_import_compilation_or_solver_code`；11 项聚焦测试 |

审计器对同日同班的总覆盖与资质子集覆盖取安全最大值，并在结果中保留参与去重的规则 ID。多班种集合无法安全归属时返回“不支持”；已知硬覆盖在结构容量上不可行时也不输出伪下界。

## 3. 红灯与绿灯记录

实际观察到的红灯包括：输入模块不存在、固化文件不存在、审计报告缺少序列化合同、fingerprint 篡改未有入口校验、不可行硬覆盖被误报为受支持，以及资质子集未进入去重依据。每项均先出现失败，再加入最小实现。

已运行：

```text
uv run --project engine pytest engine/tests/bench/test_s18_supply_audit.py -q
11 passed

./tools/check.ps1
engine: Ruff、格式、Pyright 通过；215 passed
api: Ruff、格式、Pyright 通过；297 passed
web: TypeScript、6 项单元测试、Vite 构建、97 项浏览器检查通过
harness: 8 passed
```

提交时第一次用裸 `bash` 启动 `commit-checked.sh`，Windows 将它解析为损坏的 WSL 入口并在检查前报 `MountVhd/ERROR_FILE_NOT_FOUND`；该次没有暂存或提交任何文件。随后显式使用 `C:\Program Files\Git\bin\bash.exe`，同一受控脚本完整通过并提交。

补交上述环境说明时，受控脚本两次稳定暴露既有 `test_published_cells_are_fixed` 的夹具前提错误：测试假定任意求解结果都存在“删除一个白班仍合法”的松弛格，CP-SAT 返回紧覆盖班表时该前提不成立；每次均为 296 通过、1 失败，脚本按约定拒绝提交。目标用例单独连续 6 次均通过，加入前置套件后复现失败。修复只改测试夹具：交换两名同标签人员的完整班表行，按构造保留覆盖、资质和个人序列，并仍由服务端独立校验确认硬违规为零；没有修改生产代码、断言强度或排除用例。原 65 项复现套件和 `test_publishing.py` 7 项随后通过。

## 4. 未完成项与边界

- S18 阶段 2–5 均未开始：尚无平衡 witness、阶段快照、预算/hint 对照或新的 200 人 CP-SAT 质量结果。
- `21,321` 是已认证的工时罚分安全下界，不是最优排班质量，也不证明剩余 `3,995` 分钟一定可消除。
- 第一版对跨多个班种的覆盖下限返回“不支持”，不会用不安全的拆分或简单相加制造下界。
- 本阶段没有改变求解器、业务权重、硬规则、覆盖需求或生产默认策略。

## 5. 数据与环境

所有内容由 `tools/synth/ward.py` 生成，只含人员代号；未读取 `.env`，未访问本机 PostgreSQL 5432，未启动服务、容器或后台求解进程。
