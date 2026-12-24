-- 企业管理只允许应用执行固定函数。更改前先锁企业再复核操作者，串行化转让、入职和退出。
CREATE FUNCTION agent.enterprise_actor(space_id uuid, writing boolean DEFAULT false)
RETURNS agent.tenant_members LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor agent.tenant_members;
BEGIN
    IF space_id IS DISTINCT FROM nullif(current_setting('app.tenant_id',true),'')::uuid THEN
        RAISE EXCEPTION 'Invalid context' USING ERRCODE = '42501';
    END IF;
    IF writing THEN
        PERFORM 1 FROM agent.tenants WHERE id = space_id FOR UPDATE;
    END IF;
    SELECT m.* INTO actor FROM agent.tenant_members m
    JOIN agent.my_workspaces(space_id) w ON w.member_id = m.id
    WHERE w.tenant_type = 'enterprise'
      AND m.id = nullif(current_setting('app.member_id',true),'')::uuid;
    IF NOT FOUND OR (NOT writing AND actor.role = 'member') THEN
        RAISE EXCEPTION 'Not authorized' USING ERRCODE = '42501';
    END IF;
    RETURN actor;
END;
$$;
REVOKE ALL ON FUNCTION agent.enterprise_actor(uuid,boolean) FROM PUBLIC;

CREATE FUNCTION agent.log_workspace_event(space_id uuid, actor uuid, operation text, category text,
                                           target uuid, summary jsonb DEFAULT '{}')
RETURNS void LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $$
    INSERT INTO agent.audit_logs(tenant_id, actor_type, actor_member_id, action, target_type,
                                 target_id, request_id, outcome, changes)
    VALUES (space_id, 'member', actor, operation, category, target, gen_random_uuid(), 'success', summary)
$$;
REVOKE ALL ON FUNCTION agent.log_workspace_event(uuid,uuid,text,text,uuid,jsonb) FROM PUBLIC;

CREATE FUNCTION agent.workspace_members(space_id uuid)
RETURNS TABLE (member_id uuid, display_name text, email text, role text, status text, joined_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM agent.enterprise_actor(space_id);
    RETURN QUERY SELECT m.id, u.display_name, u.email_normalized, m.role, m.status, m.joined_at
        FROM agent.tenant_members m JOIN agent.users u ON u.id = m.user_id
        WHERE m.tenant_id = space_id AND m.status <> 'revoked' ORDER BY m.joined_at, m.id;
END;
$$;

CREATE FUNCTION agent.workspace_invitations(space_id uuid)
RETURNS TABLE (id uuid, email text, role text, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM agent.enterprise_actor(space_id);
    RETURN QUERY SELECT i.id, i.email_normalized, i.role, i.expires_at FROM agent.tenant_invitations i
        WHERE i.tenant_id = space_id AND i.accepted_at IS NULL AND i.revoked_at IS NULL
          AND i.expires_at > clock_timestamp() ORDER BY i.created_at DESC, i.id;
END;
$$;

CREATE FUNCTION agent.invite_member(space_id uuid, recipient text, new_role text, digest text)
RETURNS TABLE (id uuid, email text, role text, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor agent.tenant_members := agent.enterprise_actor(space_id, true);
    invite agent.tenant_invitations;
BEGIN
    IF actor.role = 'member' OR (new_role <> 'member' AND actor.role <> 'owner')
       OR new_role NOT IN ('admin','member') OR digest !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'Not authorized' USING ERRCODE = '42501';
    END IF;
    IF EXISTS (SELECT FROM agent.tenant_members m JOIN agent.users u ON u.id = m.user_id
               WHERE m.tenant_id = space_id AND u.email_normalized = recipient AND m.status <> 'revoked') THEN
        RAISE EXCEPTION 'Already joined' USING ERRCODE = 'P2002';
    END IF;
    UPDATE agent.tenant_invitations i SET revoked_at = clock_timestamp()
    WHERE i.tenant_id = space_id AND i.email_normalized = recipient AND i.expires_at <= clock_timestamp()
      AND i.accepted_at IS NULL AND i.revoked_at IS NULL;
    INSERT INTO agent.tenant_invitations(tenant_id, email_normalized, role, invited_by_member_id,
                                          token_hash, expires_at)
    VALUES (space_id, recipient, new_role, actor.id, digest, clock_timestamp() + interval '7 days')
    ON CONFLICT DO NOTHING RETURNING * INTO invite;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Pending invitation' USING ERRCODE = 'P2002';
    END IF;
    PERFORM agent.log_workspace_event(space_id, actor.id, 'invitation.create', 'invitation', invite.id,
                                     jsonb_build_object('role', new_role));
    RETURN QUERY SELECT invite.id, invite.email_normalized, invite.role, invite.expires_at;
END;
$$;

CREATE FUNCTION agent.cancel_invitation(space_id uuid, invite_id uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor agent.tenant_members := agent.enterprise_actor(space_id, true);
BEGIN
    IF actor.role = 'member' THEN
        RAISE EXCEPTION 'Not authorized' USING ERRCODE = '42501';
    END IF;
    UPDATE agent.tenant_invitations SET revoked_at = clock_timestamp()
    WHERE tenant_id = space_id AND id = invite_id AND revoked_at IS NULL AND accepted_at IS NULL
      AND (role = 'member' OR actor.role = 'owner');
    IF NOT FOUND THEN
        RAISE EXCEPTION 'No invitation' USING ERRCODE = 'P2001';
    END IF;
    PERFORM agent.log_workspace_event(space_id, actor.id, 'invitation.revoke', 'invitation', invite_id);
END;
$$;

-- 接受前还没有成员编号。一次性令牌、登录账号邮箱、有效空间和邀请人现有权限须同时匹配。
CREATE FUNCTION agent.accept_invitation(space_id uuid, digest text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    account uuid := (SELECT id FROM agent.active_user);
    offer agent.tenant_invitations;
    joined uuid;
BEGIN
    PERFORM 1 FROM agent.tenants WHERE id = space_id AND tenant_type = 'enterprise' AND status = 'active'
        FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'No invitation' USING ERRCODE = 'P2001';
    END IF;
    SELECT i.* INTO offer FROM agent.tenant_invitations i
    JOIN agent.users u ON u.id = account AND u.email_normalized = i.email_normalized AND u.status = 'active'
    JOIN agent.tenant_members m ON m.id = i.invited_by_member_id AND m.tenant_id = i.tenant_id
    JOIN agent.users sender ON sender.id = m.user_id AND sender.status = 'active'
    WHERE i.tenant_id = space_id AND i.token_hash = digest AND i.revoked_at IS NULL
      AND i.accepted_at IS NULL AND i.expires_at > clock_timestamp() AND m.status = 'active'
      AND (m.role = 'owner' OR (m.role = 'admin' AND i.role = 'member'))
    FOR UPDATE OF i;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'No invitation' USING ERRCODE = 'P2001';
    END IF;
    INSERT INTO agent.tenant_members(user_id, tenant_id, role) VALUES (account, space_id, offer.role)
    ON CONFLICT DO NOTHING RETURNING id INTO joined;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Already joined' USING ERRCODE = 'P2002';
    END IF;
    UPDATE agent.tenant_invitations SET accepted_at = clock_timestamp(), accepted_by_member_id = joined
    WHERE id = offer.id;
    PERFORM agent.log_workspace_event(space_id, joined, 'member.join', 'member', joined,
                                     jsonb_build_object('role', offer.role, 'invitation_id', offer.id));
END;
$$;

-- 临时停用会保留 member_id，退出或移除后旧身份永久封存。
CREATE FUNCTION agent.change_membership(space_id uuid, operation text, target_id uuid, new_role text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor agent.tenant_members := agent.enterprise_actor(space_id, true);
    target agent.tenant_members;
    summary jsonb;
BEGIN
    IF operation = 'member.leave' THEN
        target_id := actor.id;
        IF actor.role = 'owner' THEN
            RAISE EXCEPTION 'Transfer first' USING ERRCODE = 'P2002';
        END IF;
    ELSIF actor.role = 'member' OR actor.id = target_id OR
          (operation IN ('tenant.transfer','member.role') AND actor.role <> 'owner') THEN
        RAISE EXCEPTION 'Not authorized' USING ERRCODE = '42501';
    END IF;
    SELECT * INTO target FROM agent.tenant_members
        WHERE tenant_id = space_id AND id = target_id AND status <> 'revoked' FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Member unavailable' USING ERRCODE = 'P2001';
    END IF;
    IF target.role = 'owner' OR (actor.role = 'admin' AND target.role = 'admin'
        AND operation <> 'member.leave') THEN
        RAISE EXCEPTION 'Not authorized' USING ERRCODE = '42501';
    END IF;
    summary := jsonb_build_object('previous_role', target.role, 'previous_status', target.status);
    IF operation = 'tenant.transfer' AND target.status = 'active' AND EXISTS (
        SELECT FROM agent.users WHERE id = target.user_id AND status = 'active'
    ) THEN
        UPDATE agent.tenant_members SET role = 'admin', updated_at = now() WHERE id = actor.id;
        UPDATE agent.tenant_members SET role = 'owner', updated_at = now() WHERE id = target.id;
        summary := summary || jsonb_build_object('role', 'owner');
    ELSIF operation = 'member.role' AND new_role IN ('admin','member') AND target.status = 'active'
          AND new_role <> target.role THEN
        UPDATE agent.tenant_members SET role = new_role, updated_at = now() WHERE id = target.id;
        summary := summary || jsonb_build_object('role', new_role);
    ELSIF operation = 'member.suspend' AND target.status = 'active' THEN
        UPDATE agent.tenant_members SET status = 'suspended', updated_at = now() WHERE id = target.id;
    ELSIF operation = 'member.restore' AND target.status = 'suspended' THEN
        UPDATE agent.tenant_members SET status = 'active', updated_at = now() WHERE id = target.id;
    ELSIF operation IN ('member.leave','member.remove') THEN
        UPDATE agent.tenant_members SET status = 'revoked', revoked_at = now(), updated_at = now()
        WHERE id = target.id;
    ELSE
        RAISE EXCEPTION 'Invalid transition' USING ERRCODE = 'P2002';
    END IF;
    -- 降权、退出或停用使此前发出的高权限邀请一并作废，恢复也不会复活它们。
    UPDATE agent.tenant_invitations i SET revoked_at = clock_timestamp()
    FROM agent.tenant_members m WHERE i.tenant_id = space_id AND m.id = i.invited_by_member_id
      AND i.accepted_at IS NULL AND i.revoked_at IS NULL
      AND (m.status <> 'active' OR m.role = 'member' OR (m.role = 'admin' AND i.role = 'admin'));
    PERFORM agent.log_workspace_event(space_id, actor.id, operation, 'member', target.id, summary);
END;
$$;

REVOKE ALL ON FUNCTION agent.workspace_members(uuid), agent.workspace_invitations(uuid),
    agent.invite_member(uuid,text,text,text), agent.cancel_invitation(uuid,uuid),
    agent.accept_invitation(uuid,text), agent.change_membership(uuid,text,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.workspace_members(uuid), agent.workspace_invitations(uuid),
    agent.invite_member(uuid,text,text,text), agent.cancel_invitation(uuid,uuid),
    agent.accept_invitation(uuid,text), agent.change_membership(uuid,text,uuid,text) TO ops_agent_app;
