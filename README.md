# 护理智能排班

面向中国医院护理单元的智能排班助手：AI 持续学习科室的显性和隐性规则，求解引擎生成合规、公平、可解释的班表。

| 文档 | 说明 |
|---|---|
| [项目原则](docs/constitution.md) | 最高优先级的约束 |
| [PRD](docs/prd/2026-10-08-nurse-scheduling-prd.md) | 做什么、给谁用、做到什么程度 |
| [系统架构](docs/design/architecture.md) | 全局技术设计 |
| [实施切片](docs/specs/README.md) | 按切片推进的规格、计划和任务 |
| [协作约定](AGENTS.md) | 开发方式 |

## 目录

```text
docs/      规格与设计
engine/    规则引擎（Python）
tools/     合成数据、基准测试、检查脚本
```

其余目录（`api/`、`web/`、`dsh/`、`miniapp/`、`deploy/`）在对应切片开始时创建。
