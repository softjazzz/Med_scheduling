# nsched-engine

护理排班规则引擎：约束模板、CP-SAT 求解、独立校验、不可行诊断。

纯 Python 库，不依赖数据库和 Web 框架，只认人员代号，不接触姓名。设计见 [约束模型](../docs/design/constraint-model.md)。

```powershell
uv sync
uv run pytest
```

完整检查（代码风格、类型、测试）见仓库根目录的 `tools/check.ps1`。
