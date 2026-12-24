-- 每个新空间独立拥有 default 助手和一个模型引用，配置由宿主按空间解释。
-- 模型连接由平台统一管理。用户只能在授权目录中选择，版本不保存密钥。
CREATE FUNCTION agent.seed_workspace_agent() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    assistant uuid;
    version_id uuid;
    model_id uuid;
BEGIN
    IF NEW.role <> 'owner' OR EXISTS (SELECT FROM agent.agents WHERE tenant_id = NEW.tenant_id) THEN
        RETURN NEW;
    END IF;
    INSERT INTO agent.agents(tenant_id, code, name, created_by_member_id)
    VALUES (NEW.tenant_id, 'default', '默认助手', NEW.id) RETURNING id INTO assistant;
    INSERT INTO agent.agent_versions(tenant_id, agent_id, version_no, status, published_at, loop_plugin,
                                    context_plugin, max_steps, max_seconds, max_tool_calls, created_by_member_id)
    VALUES (NEW.tenant_id, assistant, 1, 'published', now(), 'react', 'structured', 8, 20, 128, NEW.id)
    RETURNING id INTO version_id;
    INSERT INTO agent.tenant_resources(tenant_id, kind, code, revision, display_name, provider_key,
                                       created_by_member_id)
    VALUES (NEW.tenant_id, 'model', 'default', 1, '默认模型', 'workspace_default', NEW.id)
    RETURNING id INTO model_id;
    INSERT INTO agent.agent_version_resources(tenant_id, agent_version_id, resource_id, purpose)
    VALUES (NEW.tenant_id, version_id, model_id, 'primary_model');
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION agent.seed_workspace_agent() FROM PUBLIC;
CREATE TRIGGER seed_workspace_agent AFTER INSERT ON tenant_members
    FOR EACH ROW EXECUTE FUNCTION agent.seed_workspace_agent();

-- 迁移时补齐已有账号，包含被停用的账号。停用期间无法取得有效身份。
SELECT agent.initialize_workspace(u.id, '个人空间', true) FROM agent.users u
WHERE NOT EXISTS (SELECT FROM agent.tenants t WHERE t.personal_user_id = u.id);

-- 管理已授权的配置，锁定企业或个人空间后再次检查当前成员。只接收宿主挑选的配置摘要。
CREATE FUNCTION agent.workspace_admin(space_id uuid, owner_only boolean DEFAULT false)
RETURNS uuid LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor uuid;
BEGIN
    PERFORM 1 FROM agent.tenants WHERE id = space_id FOR UPDATE;
    SELECT w.member_id INTO actor FROM agent.my_workspaces(space_id) w
    WHERE (w.role = 'owner' OR (w.role = 'admin' AND NOT owner_only))
      AND w.id = nullif(current_setting('app.tenant_id',true),'')::uuid
      AND w.member_id = nullif(current_setting('app.member_id',true),'')::uuid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Not authorized' USING ERRCODE = '42501';
    END IF;
    RETURN actor;
END;
$$;
REVOKE ALL ON FUNCTION agent.workspace_admin(uuid,boolean) FROM PUBLIC;

CREATE FUNCTION agent.publish_assistant(space_id uuid, assistant_code text, spec jsonb)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor uuid := agent.workspace_admin(space_id, true);
    assistant uuid;
    next_version integer;
    version_id uuid;
    resource agent.tenant_resources;
    item jsonb;
    position_no integer := 0;
    roles text[];
BEGIN
    IF spec ? 'allowed_roles' THEN
        roles := ARRAY(SELECT jsonb_array_elements_text(spec->'allowed_roles'));
    ELSE
        SELECT a.allowed_roles INTO roles FROM agent.agents a
        WHERE a.tenant_id = space_id AND a.code = assistant_code;
        roles := coalesce(roles, ARRAY['owner','admin','member']);
    END IF;
    IF NOT 'owner' = ANY(roles) OR NOT roles <@ ARRAY['owner','admin','member']
       OR assistant_code !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
       OR (spec->>'profile') !~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$' THEN
        RAISE EXCEPTION 'Invalid publication' USING ERRCODE = 'P2002';
    END IF;
    INSERT INTO agent.agents AS a(tenant_id, code, name, allowed_roles, created_by_member_id)
    VALUES (space_id, assistant_code, spec->>'name', roles, actor)
    ON CONFLICT (tenant_id, code) DO UPDATE
    SET name = EXCLUDED.name, allowed_roles = EXCLUDED.allowed_roles, updated_at = now()
    WHERE a.status = 'active' RETURNING id INTO assistant;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Inactive assistant' USING ERRCODE = 'P2002';
    END IF;
    SELECT coalesce(max(version_no),0)+1 INTO next_version FROM agent.agent_versions
    WHERE tenant_id = space_id AND agent_id = assistant;
    UPDATE agent.agent_versions SET status = 'retired', updated_at = now()
    WHERE tenant_id = space_id AND agent_id = assistant AND status = 'published';
    INSERT INTO agent.agent_versions(tenant_id, agent_id, version_no, status, published_at, instructions,
                                     loop_plugin, context_plugin, evidence_plugin, plugin_options,
                                     max_steps, max_seconds, max_tool_calls, created_by_member_id)
    VALUES (space_id, assistant, next_version, 'published', now(), spec->>'instructions',
            spec->>'loop', spec->>'context', spec->>'evidence',
            jsonb_build_object('profile',spec->>'profile','digest',spec->>'digest'),
            (spec->>'max_steps')::integer, (spec->>'max_seconds')::float8,
            (spec->>'max_tool_calls')::integer, actor)
    RETURNING id INTO version_id;
    -- 复用同一空间、同一配置修订。已禁用的资源不会因重新发布而自动获得权限。
    FOR item IN SELECT * FROM jsonb_array_elements(spec->'resources') LOOP
        SELECT r.* INTO resource FROM agent.tenant_resources r
        WHERE r.tenant_id = space_id AND r.kind = item->>'kind' AND r.code = item->>'code'
          AND r.content_hash IS NOT DISTINCT FROM item->>'digest' AND r.provider_key = item->>'provider'
        ORDER BY r.revision DESC LIMIT 1;
        IF NOT FOUND THEN
            INSERT INTO agent.tenant_resources(tenant_id,kind,code,revision,display_name,provider_key,
                                               content_hash,created_by_member_id)
            SELECT space_id, item->>'kind', item->>'code', coalesce(max(r.revision),0)+1,
                   item->>'code', item->>'provider', item->>'digest', actor FROM agent.tenant_resources r
            WHERE r.tenant_id = space_id AND r.kind = item->>'kind' AND r.code = item->>'code'
            RETURNING * INTO resource;
        ELSIF resource.status <> 'active' THEN
            RAISE EXCEPTION 'Resource disabled' USING ERRCODE = 'P2002';
        END IF;
        INSERT INTO agent.agent_version_resources(tenant_id, agent_version_id, resource_id, purpose, sort_order)
        VALUES (space_id, version_id, resource.id,
                CASE WHEN resource.kind = 'model' THEN 'primary_model' ELSE resource.kind END, position_no);
        position_no := position_no + 1;
    END LOOP;
    IF NOT EXISTS (SELECT FROM agent.agent_version_resources WHERE agent_version_id = version_id
                   AND purpose = 'primary_model') THEN
        RAISE EXCEPTION 'Missing platform model' USING ERRCODE = 'P2002';
    END IF;
    PERFORM agent.log_workspace_event(space_id,actor,'agent.publish','agent',assistant,
                                     jsonb_build_object('version_no',next_version,'roles',roles));
    RETURN next_version;
END;
$$;

CREATE FUNCTION agent.set_assistant_roles(space_id uuid, assistant_code text, roles text[])
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor uuid := agent.workspace_admin(space_id, true);
    assistant uuid;
BEGIN
    IF NOT 'owner' = ANY(roles) OR NOT roles <@ ARRAY['owner','admin','member'] THEN
        RAISE EXCEPTION 'Invalid roles' USING ERRCODE = 'P2002';
    END IF;
    UPDATE agent.agents SET allowed_roles = roles, updated_at = now()
    WHERE tenant_id = space_id AND code = assistant_code AND status = 'active' RETURNING id INTO assistant;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'No assistant' USING ERRCODE = 'P2001';
    END IF;
    PERFORM agent.log_workspace_event(space_id,actor,'agent.roles','agent',assistant,
                                     jsonb_build_object('roles', roles));
END;
$$;

CREATE FUNCTION agent.set_resource_status(space_id uuid, resource_id uuid, enabled boolean)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    actor uuid := agent.workspace_admin(space_id);
BEGIN
    UPDATE agent.tenant_resources SET status = CASE WHEN enabled THEN 'active' ELSE 'disabled' END,
        updated_at = now() WHERE tenant_id = space_id AND id = resource_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'No resource' USING ERRCODE = 'P2001';
    END IF;
    PERFORM agent.log_workspace_event(space_id,actor,'resource.status','resource',resource_id,
                                     jsonb_build_object('enabled',enabled));
END;
$$;

REVOKE ALL ON FUNCTION agent.publish_assistant(uuid,text,jsonb), agent.set_assistant_roles(uuid,text,text[]),
    agent.set_resource_status(uuid,uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent.publish_assistant(uuid,text,jsonb), agent.set_assistant_roles(uuid,text,text[]),
    agent.set_resource_status(uuid,uuid,boolean) TO ops_agent_app;
