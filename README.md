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
api/       业务服务 nsched-api（Python，FastAPI + PostgreSQL）
web/       护士长工作台（React + Ant Design）
harness/   AI 层：DSH 插件 nsched-bridge 和启动、检查脚本（在 WSL 中运行）
tools/     合成数据、基准测试、检查脚本、开发数据库脚本
```

其余目录（`miniapp/`、`deploy/`）在对应切片开始时创建。

## 本地开发

Windows完整检查默认使用WSL发行版`DSH-Ubuntu`。若本机环境在D盘的`DSH-Ubuntu-D`，先设置
`$env:NSCHED_WSL_DISTRO = 'DSH-Ubuntu-D'`，再运行`./tools/check.ps1`或受控提交脚本。
此设置只选择harness运行环境，检查步骤和失败拦截不变；不需要Docker，不要求项目代码放在F盘。
运行性能验收前确认接通电源且节电模式未开启；本机曾在电量8%时连空白Chrome页都受限到约33ms帧间隔，接电对照与原始失败记录见[S25报告](docs/specs/S25-aurora-workbench/report.md)。不通过重试或修改阈值掩盖环境问题。

不需要 Docker。数据库用本机已安装的 PostgreSQL 程序创建独立实例，不碰已有的数据库服务：

```powershell
uv run --project api python tools/dev/pg.py start   # 首次自动初始化并迁移
uv run --project api python tools/dev/pg.py seed    # 合成的演示医院，令牌写到本机文件
uv run --project api python tools/dev/pg.py env     # 给 API 用的连接串

# 设置 NSCHED_DATABASE_DSN 后：
uv run --project api uvicorn nsched_api.app:create_app --factory --port 8000   # API
uv run --project api python -m nsched_api.worker                               # 求解 worker
```

前端：

```powershell
cd web; npm ci
npm run dev          # 开发服务器 http://localhost:5173，/api 代理到 8000
npm run build        # 构建到 web/dist；设置 NSCHED_WEB_DIST=web/dist 后由 API 在同一端口提供
npm run e2e          # 浏览器验证（需要本机 Chrome；自动创建并清理临时数据库）
```

登录：开发阶段粘贴 `tools/dev/pg.py seed` 写入本机文件的令牌。

D 盘空间不足，api 的虚拟环境放在 C 盘：运行 api 相关命令前设置 `$env:UV_PROJECT_ENVIRONMENT = "$env:LOCALAPPDATA
schedenv-api"`（检查脚本会自动设置）。
