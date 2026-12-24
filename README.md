# 通用 Agent 后端

项目面向企业生产环境开发。原生 Python 异步 [Agent Core](agent/agent.py) 支持多轮会话、外部模型、[Skills](BACKEND.md#按需使用-skills) 以及统一注册的 [Python、HTTP](BACKEND.md#自定义工具) 和 [MCP 工具](BACKEND.md#接入-mcp-工具)。默认不附带业务技能，不连接 MCP 服务。

已接入 [PostgreSQL](sql/README.md) 和 [邮箱登录](BACKEND.md#用户认证)。通过 `POST /auth/register` 注册、`POST /auth/login` 登录后，浏览器会自动携带登录 Cookie。对话归已登录账号所有。账号和登录状态保存在 PostgreSQL 中，对话和证据暂存在内存中。租户管理与对话持久化待接入。

已初始化数据库的本机可以单独运行认证服务，无需模型密钥。

```powershell
uv run uvicorn personal:create_auth_app --factory --host 127.0.0.1 --port 8765
```

打开 [Swagger](http://127.0.0.1:8765/docs) 即可测试。完整 Agent 使用 `personal:create_app`，已包含同一套认证接口。

[运行说明](BACKEND.md) · [插件配置](config/agent.toml) · [开发业务插件](BACKEND.md#开发业务插件) · [MVP 与迭代路线](docs/个人Agent-MVP与迭代路线.md)
