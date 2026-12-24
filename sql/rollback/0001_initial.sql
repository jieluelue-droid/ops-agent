-- 仅在明确要求回退整个初始版本时使用。任一业务表有记录即中止。
-- 迁移账号是表所有者，先在当前事务内解除强制 RLS，确保能看见全部已有数据。
DO $guard$
DECLARE
    relation_name text;
    populated boolean;
BEGIN
    FOREACH relation_name IN ARRAY ARRAY[
        'tenants', 'users', 'tenant_members', 'login_sessions', 'agents', 'agent_versions',
        'tenant_resources', 'agent_version_resources', 'conversations', 'tasks', 'messages',
        'message_requests', 'task_checkpoints', 'tool_calls', 'task_events', 'evidence_records', 'audit_logs'
    ] LOOP
        EXECUTE format('ALTER TABLE %I NO FORCE ROW LEVEL SECURITY', relation_name);
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I)', relation_name) INTO populated;
        IF populated THEN
            RAISE EXCEPTION 'Refusing to drop nonempty table %', relation_name;
        END IF;
    END LOOP;
END
$guard$;

DROP POLICY authenticated_member ON tenant_members;
DROP VIEW active_user;
DROP TABLE audit_logs, evidence_records, task_events, tool_calls, task_checkpoints,
    message_requests, messages, tasks, conversations, agent_version_resources,
    tenant_resources, agent_versions, agents, login_sessions, tenant_members, users, tenants;
REVOKE USAGE ON SCHEMA agent FROM ops_agent_app;
