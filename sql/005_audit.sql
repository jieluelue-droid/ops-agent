-- 只追加管理操作摘要。changes 经脱敏后写入，避免包含会话正文和凭据。
CREATE TABLE audit_logs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    actor_member_id uuid,
    actor_type text NOT NULL CHECK (actor_type IN ('member', 'system')),
    action text NOT NULL,
    target_type text NOT NULL,
    target_id uuid,
    request_id text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('success', 'denied', 'failed')),
    changes jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(changes) = 'object'),
    reason_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, actor_member_id) REFERENCES tenant_members(tenant_id, id),
    CHECK ((actor_type = 'member') = (actor_member_id IS NOT NULL))
);

CREATE INDEX audit_by_tenant_time ON audit_logs (tenant_id, created_at DESC, id);
