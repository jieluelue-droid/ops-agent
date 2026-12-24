# 通用 Agent 后端

项目面向企业生产环境开发。原生 Python 异步 [Agent Core](agent/agent.py) 支持多轮会话、外部模型、[Skills](BACKEND.md#按需使用-skills) 以及统一注册的 [Python、HTTP](BACKEND.md#自定义工具) 和 [MCP 工具](BACKEND.md#接入-mcp-工具)。默认不附带业务技能，不连接 MCP 服务。

已接入 [PostgreSQL 数据库基础设施](sql/README.md)，提供异步事务、租户行级隔离和 Alembic 迁移。`GET /ready` 可检查数据库就绪状态。当前会话和证据仍保存在内存中，登录、租户管理和会话持久化尚未接入业务接口。Milvus 暂缓。

[运行说明](BACKEND.md) · [插件配置](config/agent.toml) · [开发业务插件](BACKEND.md#开发业务插件) · [MVP 与迭代路线](docs/个人Agent-MVP与迭代路线.md)
