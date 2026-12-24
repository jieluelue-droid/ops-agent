# 通用 Agent 后端

项目面向企业生产环境开发。原生 Python 异步 [Agent Core](agent/agent.py) 支持多轮会话、外部模型、[Skills](BACKEND.md#按需使用-skills) 以及统一注册的 [Python、HTTP](BACKEND.md#自定义工具) 和 [MCP 工具](BACKEND.md#接入-mcp-工具)。默认不附带业务技能，不连接 MCP 服务。

注册后自动获得个人空间和默认助手，也可以创建企业或接受邀请加入多家企业。各空间独立管理成员、助手版本与扩展权限。账号、登录状态、空间和管理记录保存在 [PostgreSQL](sql/README.md)。私聊按空间和成员隔离，会话、任务和证据保存在单进程内存中，重启后清空。

**用户可以选择平台提供的模型。** [登录](BACKEND.md#用户认证) 后通过 `GET /tenants` 选择空间，`GET /tenants/{tenant_id}/models` 查看可用模型。创建会话或开始新任务时可传 `model_id`。省略时沿用当前选择，新会话默认使用 `default`。平台维护[模型清单](config/models.toml)和凭据。详见[选择模型与开始对话](BACKEND.md#选择模型与开始对话)。

数据库升级到 `0003_workspaces` 后，可单独运行认证和成员管理服务，无需模型密钥。

```powershell
uv run uvicorn personal:create_auth_app --factory --host 127.0.0.1 --port 8765
```

打开 [Swagger](http://127.0.0.1:8765/docs) 即可测试。平台配置好[默认模型](config/model.toml)后，把上面的入口换成 `personal:create_app` 即可使用模型选择、助手管理和会话接口。

[运行说明](BACKEND.md) · [插件配置](config/agent.toml) · [开发业务插件](BACKEND.md#开发业务插件) · [MVP 与迭代路线](docs/个人Agent-MVP与迭代路线.md)
