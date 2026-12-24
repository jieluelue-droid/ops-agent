-- 登录账号表保持私有。应用只能通过视图确认当前身份的账号是否有效。
CREATE VIEW active_user WITH (security_barrier = true) AS
SELECT id FROM users
WHERE id = nullif(current_setting('app.user_id', true), '')::uuid AND status = 'active';

CREATE POLICY authenticated_member ON tenant_members AS RESTRICTIVE FOR SELECT USING (
    user_id IN (SELECT id FROM active_user)
);

-- 应用只代表当前成员写入审计，系统级事件需要独立授权。
CREATE POLICY audit_writer ON audit_logs AS RESTRICTIVE FOR INSERT WITH CHECK (
    actor_type = 'member'
    AND actor_member_id = nullif(current_setting('app.member_id', true), '')::uuid
);

-- 迁移账号拥有 agent 模式及其中的表。业务账号只能操作明确列出的对象。
REVOKE ALL ON SCHEMA agent FROM PUBLIC;
GRANT USAGE ON SCHEMA agent TO ops_agent_app;
GRANT SELECT ON active_user, tenants, tenant_members, agents, agent_versions,
    tenant_resources, agent_version_resources TO ops_agent_app;
GRANT SELECT, INSERT, UPDATE ON conversations, tasks, message_requests, tool_calls TO ops_agent_app;
GRANT SELECT, INSERT ON messages, task_checkpoints, task_events, evidence_records, audit_logs TO ops_agent_app;

-- 以下版本表由 Alembic 自动创建和维护，应用只读版本号供就绪检查使用。
-- CREATE TABLE alembic_version (version_num varchar(32) NOT NULL PRIMARY KEY);
GRANT SELECT ON alembic_version TO ops_agent_app;
