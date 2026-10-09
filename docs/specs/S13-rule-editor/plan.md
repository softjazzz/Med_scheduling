# S13 规则编辑界面 — 实施计划

## 1. 服务端（api）

- `domain/rule_catalog.py`：规则类型目录。类型编号为模板编号；T05 按 `kind` 拆成三种：禁止衔接、最小休息、班次序列。
  - 字段种类：`staff`、`shifts`、`dates`、`int`、`hours`（界面填小时，存分钟）、`enum`、`shift_steps`、`date_ranges`、`text`。
  - 每个字段带中文名称、是否必填、范围、选项和说明。
- `domain/rule_text.py`：由参数生成说明，班次显示班种名称，人员显示代号。
- 规则集查询、校验接口的返回中，每条规则增加 `description`。
- 校验时，显式的空列表报错（S13-Q4），在 `validate_entries` 中检查。
- 测试：
  - 目录与引擎参数模型的字段一一对应；
  - 规则卡完整性测试：读取 `engine/tests/cards/fixtures/*.yaml`；
  - 每个模板都有说明；
  - 空列表报错。

## 2. 前端（web）

- `components/rule-editor/`：
  - `SelectorEditors.tsx`：人员、班次、日期选择器的编辑组件；
  - `RuleForm.tsx`：按目录渲染字段；名称、要求、权重、来源、理由；
  - `RuleEditor.tsx`：选择类型 → 表单 → 延迟 300 毫秒调用服务端校验 → 保存。
- 规则页面：分组列表增加说明和操作；版本历史抽屉（查看、恢复）。
- 校验错误的路径 `rules[i].rule.params.<字段>…` 映射到第一层字段名，显示在字段下方；其他路径的错误显示在表单顶部。
- 浏览器验证脚本增加规则编辑流程。
