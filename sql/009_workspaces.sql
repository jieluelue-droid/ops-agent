-- 旧租户全部按企业保留。新账号和存量账号共用同一套个人空间初始化逻辑。
ALTER TABLE tenants
    ADD COLUMN tenant_type text NOT NULL DEFAULT 'enterprise'
        CHECK (tenant_type IN ('personal','enterprise')),
    ADD COLUMN personal_user_id uuid UNIQUE REFERENCES users(id),
    ADD CHECK ((tenant_type = 'personal') = (personal_user_id IS NOT NULL));

ALTER TABLE tenant_members DROP CONSTRAINT tenant_members_tenant_id_user_id_key;
CREATE UNIQUE INDEX one_current_membership ON tenant_members(tenant_id, user_id)
    WHERE status <> 'revoked';
CREATE UNIQUE INDEX one_current_owner ON tenant_members(tenant_id)
    WHERE role = 'owner' AND status <> 'revoked';

CREATE TABLE tenant_invitations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    email_normalized text NOT NULL,
    role text NOT NULL CHECK (role IN ('admin','member')),
    token_hash text NOT NULL UNIQUE,
    invited_by_member_id uuid NOT NULL,
    accepted_by_member_id uuid,
    expires_at timestamptz NOT NULL,
    accepted_at timestamptz,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, invited_by_member_id) REFERENCES tenant_members(tenant_id, id),
    FOREIGN KEY (tenant_id, accepted_by_member_id) REFERENCES tenant_members(tenant_id, id),
    CHECK (expires_at > created_at),
    CHECK (accepted_at IS NULL OR revoked_at IS NULL),
    CHECK ((accepted_at IS NULL) = (accepted_by_member_id IS NULL))
);
CREATE UNIQUE INDEX open_invite_email ON tenant_invitations(tenant_id, email_normalized)
    WHERE accepted_at IS NULL AND revoked_at IS NULL;
ALTER TABLE tenant_invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_invitations FORCE ROW LEVEL SECURITY;

-- 仅表所有者在固定函数内维护目录。业务和认证账号均不获成员表、邀请表写权限。
-- 所有者同样受 FORCE RLS 控制，明确允许所需表的操作，私有对话策略保持原样。
ALTER POLICY authenticated_member ON tenant_members USING (
    current_user = 'ops_agent_migrator' OR user_id IN (SELECT id FROM active_user)
);
CREATE POLICY manage_directory ON tenant_members TO ops_agent_migrator USING (true);
CREATE POLICY manage_directory ON tenants TO ops_agent_migrator USING (true);
CREATE POLICY manage_directory ON tenant_invitations TO ops_agent_migrator USING (true);
CREATE POLICY manage_directory ON audit_logs FOR INSERT TO ops_agent_migrator WITH CHECK (true);
ALTER POLICY audit_writer ON audit_logs WITH CHECK (
    current_user = 'ops_agent_migrator' OR (
        actor_type = 'member'
        AND actor_member_id = nullif(current_setting('app.member_id', true), '')::uuid
    )
);
CREATE POLICY manage_directory ON agents TO ops_agent_migrator USING (true);
CREATE POLICY manage_directory ON agent_versions TO ops_agent_migrator USING (true);
CREATE POLICY manage_directory ON tenant_resources TO ops_agent_migrator USING (true);
CREATE POLICY manage_directory ON agent_version_resources TO ops_agent_migrator USING (true);

-- 只有专属账号能成为个人空间的有效 owner。成员编号及归属一经创建不可修改。
CREATE FUNCTION agent.guard_membership() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    personal_id uuid;
BEGIN
    IF TG_OP = 'UPDATE' AND (
        (NEW.id, NEW.tenant_id, NEW.user_id) IS DISTINCT FROM (OLD.id, OLD.tenant_id, OLD.user_id)
        OR (OLD.status = 'revoked' AND NEW IS DISTINCT FROM OLD)
    ) THEN
        RAISE EXCEPTION 'Immutable membership' USING ERRCODE = '23514';
    END IF;
    SELECT personal_user_id INTO personal_id FROM agent.tenants WHERE id = NEW.tenant_id;
    IF personal_id IS NOT NULL AND (
        NEW.user_id <> personal_id OR NEW.role <> 'owner' OR NEW.status <> 'active'
    ) THEN
        RAISE EXCEPTION 'Private workspace' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION agent.guard_membership() FROM PUBLIC;
CREATE TRIGGER guard_membership BEFORE INSERT OR UPDATE ON tenant_members
    FOR EACH ROW EXECUTE FUNCTION agent.guard_membership();

-- 创建者和空间写入同一个事务，随机短名不泄漏账号信息。
CREATE FUNCTION agent.initialize_workspace(account uuid, title text, personal boolean)
RETURNS uuid LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    space_id uuid := gen_random_uuid();
    owner_id uuid := gen_random_uuid();
BEGIN
    INSERT INTO agent.tenants(id, tenant_type, personal_user_id, slug, name)
    VALUES (space_id, CASE WHEN personal THEN 'personal' ELSE 'enterprise' END,
            CASE WHEN personal THEN account END, 'ws-' || space_id::text, title);
    INSERT INTO agent.tenant_members(id, tenant_id, user_id, role)
    VALUES (owner_id, space_id, account, 'owner');
    IF NOT EXISTS (SELECT FROM agent.agents WHERE tenant_id = space_id AND code = 'default') THEN
        RAISE EXCEPTION 'Missing default assistant';
    END IF;
    INSERT INTO agent.audit_logs(tenant_id, actor_type, actor_member_id, action, target_type,
                                 target_id, request_id, outcome)
    VALUES (space_id, 'member', owner_id, 'tenant.create', 'tenant', space_id, gen_random_uuid(), 'success');
    RETURN space_id;
END;
$$;
REVOKE ALL ON FUNCTION agent.initialize_workspace(uuid,text,boolean) FROM PUBLIC;

CREATE FUNCTION agent.create_personal_workspace() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM agent.initialize_workspace(NEW.id, '个人空间', true);
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION agent.create_personal_workspace() FROM PUBLIC;
CREATE TRIGGER create_personal_workspace AFTER INSERT ON users
    FOR EACH ROW EXECUTE FUNCTION agent.create_personal_workspace();

-- 事务级用户编号只由应用通过登录校验后绑定。未绑定、被停用和未加入均看不到空间。
CREATE FUNCTION agent.my_workspaces(wanted uuid DEFAULT NULL)
RETURNS TABLE (id uuid, name text, tenant_type text, member_id uuid, role text, is_default boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT t.id, t.name, t.tenant_type, m.id, m.role, t.tenant_type = 'personal'
    FROM agent.active_user u
    JOIN agent.tenant_members m ON m.user_id = u.id AND m.status = 'active'
    JOIN agent.tenants t ON t.id = m.tenant_id AND t.status = 'active'
    WHERE (wanted IS NULL OR wanted = t.id)
      AND (t.personal_user_id IS NULL OR t.personal_user_id = u.id)
    ORDER BY (t.tenant_type = 'personal') DESC, t.created_at, t.id
$$;
REVOKE ALL ON FUNCTION agent.my_workspaces(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.my_workspaces(uuid) TO ops_agent_app;

CREATE FUNCTION agent.create_enterprise(title text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    account uuid := (SELECT id FROM agent.active_user);
BEGIN
    IF account IS NULL OR title IS NULL OR length(btrim(title)) NOT BETWEEN 1 AND 80 THEN
        RAISE EXCEPTION 'Invalid workspace' USING ERRCODE = '42501';
    END IF;
    RETURN agent.initialize_workspace(account, btrim(title), false);
END;
$$;
REVOKE ALL ON FUNCTION agent.create_enterprise(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.create_enterprise(text) TO ops_agent_app;
