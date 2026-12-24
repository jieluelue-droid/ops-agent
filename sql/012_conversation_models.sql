-- 模型编号是平台菜单内的公开标识。会话可切换，任务创建后沿用原编号。
ALTER TABLE conversations ADD COLUMN model_id text NOT NULL DEFAULT 'default'
    CHECK (model_id ~ '^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$');
ALTER TABLE tasks ADD COLUMN model_id text NOT NULL DEFAULT 'default'
    CHECK (model_id ~ '^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$');

-- 按客户端请求定位收到的消息，列表与模型上下文只读取已经完成的投递。
CREATE INDEX requests_by_input ON message_requests (tenant_id, conversation_id, input_message_id);
