-- 仅回退空库或只含初始个人空间的账号库。保留全局用户、登录与原企业。
-- 先阻止注册和成员变更，所有检查和清理均随 Alembic 事务提交或回滚。
LOCK TABLE agent.users, agent.tenants, agent.tenant_members IN ACCESS EXCLUSIVE MODE;
ALTER TABLE audit_logs NO FORCE ROW LEVEL SECURITY;
ALTER TABLE conversations NO FORCE ROW LEVEL SECURITY;
DO $guard$
BEGIN
    IF EXISTS (SELECT FROM tenant_invitations)
       OR EXISTS (SELECT FROM tenant_members GROUP BY tenant_id, user_id HAVING count(*) > 1)
       OR EXISTS (SELECT FROM conversations c JOIN tenants t ON t.id=c.tenant_id WHERE t.tenant_type='personal')
       OR EXISTS (SELECT FROM audit_logs a JOIN tenants t ON t.id=a.tenant_id
                  WHERE a.action <> 'tenant.create' OR t.tenant_type <> 'personal')
       OR EXISTS (SELECT FROM tenants t WHERE t.tenant_type='personal' AND (
            t.updated_at <> t.created_at OR t.settings <> '{}' OR t.name <> '个人空间'
            OR EXISTS (SELECT FROM agents a WHERE a.tenant_id=t.id AND
                (a.code <> 'default' OR a.updated_at <> a.created_at OR a.created_at <> t.created_at))
            OR EXISTS (SELECT FROM agent_versions v WHERE v.tenant_id=t.id AND
                (v.version_no <> 1 OR v.updated_at <> v.created_at OR v.created_at <> t.created_at))
            OR EXISTS (SELECT FROM tenant_resources r WHERE r.tenant_id=t.id AND
                (r.provider_key <> 'workspace_default' OR r.updated_at <> r.created_at OR r.created_at <> t.created_at))
       )) THEN
        RAISE EXCEPTION 'Refusing to drop nonempty table or workspace history';
    END IF;
END
$guard$;
ALTER TABLE conversations FORCE ROW LEVEL SECURITY;

DROP TRIGGER create_personal_workspace ON users;
DROP FUNCTION agent.publish_assistant(uuid,text,jsonb), agent.set_assistant_roles(uuid,text,text[]),
    agent.set_resource_status(uuid,uuid,boolean), agent.workspace_admin(uuid,boolean);
DROP TRIGGER seed_workspace_agent ON tenant_members;
DROP TRIGGER guard_membership ON tenant_members;
DROP FUNCTION agent.create_personal_workspace(), agent.seed_workspace_agent(), agent.guard_membership();
DROP FUNCTION agent.workspace_members(uuid), agent.workspace_invitations(uuid),
    agent.invite_member(uuid,text,text,text), agent.cancel_invitation(uuid,uuid),
    agent.accept_invitation(uuid,text), agent.change_membership(uuid,text,uuid,text);
DROP FUNCTION agent.enterprise_actor(uuid,boolean), agent.log_workspace_event(uuid,uuid,text,text,uuid,jsonb);
DROP FUNCTION agent.create_enterprise(text), agent.initialize_workspace(uuid,text,boolean), agent.my_workspaces(uuid);
DROP TABLE tenant_invitations;
DELETE FROM audit_logs WHERE tenant_id IN (SELECT id FROM tenants WHERE tenant_type='personal');
ALTER TABLE audit_logs FORCE ROW LEVEL SECURITY;
DELETE FROM agent_version_resources WHERE tenant_id IN (SELECT id FROM tenants WHERE tenant_type='personal');
DELETE FROM tenant_resources WHERE tenant_id IN (SELECT id FROM tenants WHERE tenant_type='personal');
DELETE FROM agent_versions WHERE tenant_id IN (SELECT id FROM tenants WHERE tenant_type='personal');
DELETE FROM agents WHERE tenant_id IN (SELECT id FROM tenants WHERE tenant_type='personal');
DELETE FROM tenant_members WHERE tenant_id IN (SELECT id FROM tenants WHERE tenant_type='personal');
DELETE FROM tenants WHERE tenant_type='personal';

DROP POLICY manage_directory ON tenants;
DROP POLICY manage_directory ON tenant_members;
DROP POLICY manage_directory ON agents;
DROP POLICY manage_directory ON agent_versions;
DROP POLICY manage_directory ON tenant_resources;
DROP POLICY manage_directory ON agent_version_resources;
DROP POLICY manage_directory ON audit_logs;
ALTER POLICY authenticated_member ON tenant_members USING (user_id IN (SELECT id FROM active_user));
ALTER POLICY audit_writer ON audit_logs WITH CHECK (
    actor_type = 'member' AND actor_member_id = nullif(current_setting('app.member_id',true),'')::uuid
);
DROP INDEX one_current_membership, one_current_owner;
ALTER TABLE tenant_members ADD UNIQUE (tenant_id,user_id);
ALTER TABLE tenants DROP COLUMN personal_user_id, DROP COLUMN tenant_type;
