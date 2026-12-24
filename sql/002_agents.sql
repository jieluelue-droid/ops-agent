-- 每个租户独立发布 Agent。新任务选用发布版，恢复任务沿用原来的版本。
CREATE TABLE agents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    code text NOT NULL,
    name text NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled', 'archived')),
    allowed_roles text[] NOT NULL DEFAULT ARRAY['owner', 'admin', 'member'],
    created_by_member_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, code),
    FOREIGN KEY (tenant_id, created_by_member_id) REFERENCES tenant_members(tenant_id, id),
    CHECK (allowed_roles <@ ARRAY['owner', 'admin', 'member'])
);

CREATE TABLE agent_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    agent_id uuid NOT NULL,
    version_no integer NOT NULL CHECK (version_no > 0),
    status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'retired')),
    instructions text NOT NULL DEFAULT '',
    loop_plugin text NOT NULL,
    context_plugin text NOT NULL,
    evidence_plugin text,
    plugin_options jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(plugin_options) = 'object'),
    max_steps integer NOT NULL CHECK (max_steps > 0),
    max_seconds double precision NOT NULL CHECK (max_seconds > 0 AND max_seconds < 'Infinity'),
    max_tool_calls integer NOT NULL CHECK (max_tool_calls > 0),
    created_by_member_id uuid NOT NULL,
    published_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, agent_id, id),
    UNIQUE (tenant_id, agent_id, version_no),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id),
    FOREIGN KEY (tenant_id, created_by_member_id) REFERENCES tenant_members(tenant_id, id),
    CHECK (status <> 'published' OR published_at IS NOT NULL)
);

CREATE UNIQUE INDEX agent_one_published_version ON agent_versions (tenant_id, agent_id)
    WHERE status = 'published';

-- 配置只记录受信任的资源标识和密钥引用。配置变化时新建修订。
CREATE TABLE tenant_resources (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    kind text NOT NULL CHECK (kind IN ('model', 'tool', 'mcp', 'skill')),
    code text NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    display_name text NOT NULL,
    provider_key text NOT NULL,
    config jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(config) = 'object'),
    secret_ref text,
    content_hash text,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_by_member_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, kind, code, revision),
    FOREIGN KEY (tenant_id, created_by_member_id) REFERENCES tenant_members(tenant_id, id)
);

CREATE TABLE agent_version_resources (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    agent_version_id uuid NOT NULL,
    resource_id uuid NOT NULL,
    purpose text NOT NULL,
    sort_order integer NOT NULL DEFAULT 0 CHECK (sort_order >= 0),
    options jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(options) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, agent_version_id, resource_id, purpose),
    FOREIGN KEY (tenant_id, agent_version_id) REFERENCES agent_versions(tenant_id, id),
    FOREIGN KEY (tenant_id, resource_id) REFERENCES tenant_resources(tenant_id, id)
);

CREATE UNIQUE INDEX agent_one_primary_model ON agent_version_resources (tenant_id, agent_version_id)
    WHERE purpose = 'primary_model';
