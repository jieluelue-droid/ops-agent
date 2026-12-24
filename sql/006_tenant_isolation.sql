-- 在 001 至 005 之后运行。登录和租户选择由独立的认证入口完成。
-- 业务连接必须使用无 BYPASSRLS 权限的普通角色，禁止授予超级用户权限。
-- 服务端验证登录和成员身份后，在每个短事务内设置 app.tenant_id 和 app.member_id。
-- 只使用事务级 set_config(..., true)，避免连接池复用上一次请求的身份。
-- 未单独指定 WITH CHECK 时，PostgreSQL 对新增和修改使用相同的 USING 条件。

-- 成员表只暴露当前成员自己的记录，成员管理需通过单独授权的管理入口。
ALTER TABLE tenant_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_members FORCE ROW LEVEL SECURITY;
CREATE POLICY own_membership ON tenant_members USING (
    tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
    AND id = nullif(current_setting('app.member_id', true), '')::uuid
    AND status = 'active'
);

ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY active_tenant ON tenants USING (
    status = 'active' AND EXISTS (
        SELECT 1 FROM tenant_members AS m WHERE m.tenant_id = tenants.id
    )
);

-- 所有业务表先按有效租户过滤，再对私有会话和审计记录增加限制。
DO $policies$
DECLARE
    table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'agents', 'agent_versions', 'tenant_resources', 'agent_version_resources',
        'conversations', 'tasks', 'messages', 'message_requests', 'task_checkpoints',
        'tool_calls', 'task_events', 'evidence_records', 'audit_logs'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY active_tenant ON %I USING (tenant_id IN (SELECT id FROM tenants))',
            table_name
        );
    END LOOP;
END
$policies$;

-- 只有会话创建者可以读写会话。下游记录沿外键继承可见范围。
CREATE POLICY private_conversation ON conversations AS RESTRICTIVE USING (
    owner_member_id = nullif(current_setting('app.member_id', true), '')::uuid
);

CREATE POLICY private_task ON tasks AS RESTRICTIVE USING (
    conversation_id IN (SELECT id FROM conversations)
);

CREATE POLICY private_message ON messages AS RESTRICTIVE USING (
    conversation_id IN (SELECT id FROM conversations)
    AND (author_member_id IS NULL
        OR author_member_id = nullif(current_setting('app.member_id', true), '')::uuid)
);

CREATE POLICY private_request ON message_requests AS RESTRICTIVE USING (
    conversation_id IN (SELECT id FROM conversations)
);

CREATE POLICY private_checkpoint ON task_checkpoints AS RESTRICTIVE USING (
    task_id IN (SELECT id FROM tasks)
);

CREATE POLICY private_call ON tool_calls AS RESTRICTIVE USING (
    task_id IN (SELECT id FROM tasks)
);

CREATE POLICY private_event ON task_events AS RESTRICTIVE USING (
    task_id IN (SELECT id FROM tasks)
);

CREATE POLICY private_evidence ON evidence_records AS RESTRICTIVE USING (
    task_id IN (SELECT id FROM tasks)
);

-- 审计记录只允许本租户管理员查看。业务角色另行授予 SELECT、INSERT，禁止修改或删除。
CREATE POLICY audit_reader ON audit_logs AS RESTRICTIVE FOR SELECT USING (
    EXISTS (SELECT 1 FROM tenant_members WHERE role IN ('owner', 'admin'))
);
