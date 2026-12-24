-- 快照只保存可重建的状态与引用，不存密钥、连接和 Python 实例。
CREATE TABLE task_checkpoints (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    task_id uuid NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    request_no integer NOT NULL CHECK (request_no > 0),
    schema_version integer NOT NULL CHECK (schema_version > 0),
    last_event_seq bigint NOT NULL CHECK (last_event_seq >= 0),
    state jsonb NOT NULL CHECK (jsonb_typeof(state) = 'object'),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, task_id, revision),
    FOREIGN KEY (tenant_id, task_id) REFERENCES tasks(tenant_id, id)
);

-- call_index 从 0 开始，按模型给出的顺序记录并行调用。外部编号允许在其他步骤复用。
CREATE TABLE tool_calls (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    task_id uuid NOT NULL,
    request_no integer NOT NULL CHECK (request_no > 0),
    step_no integer NOT NULL CHECK (step_no > 0),
    call_index integer NOT NULL CHECK (call_index >= 0),
    provider_call_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('control', 'skill', 'python', 'http', 'mcp', 'unknown')),
    resource_id uuid,
    tool_name text NOT NULL,
    arguments jsonb NOT NULL CHECK (jsonb_typeof(arguments) = 'object'),
    status text NOT NULL CHECK (status IN ('pending', 'running', 'ok', 'error', 'blocked', 'aborted', 'unknown')),
    result jsonb,
    error_code text,
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, task_id, request_no, id),
    UNIQUE (tenant_id, task_id, step_no, call_index),
    UNIQUE (tenant_id, task_id, step_no, provider_call_id),
    FOREIGN KEY (tenant_id, task_id) REFERENCES tasks(tenant_id, id),
    FOREIGN KEY (tenant_id, resource_id) REFERENCES tenant_resources(tenant_id, id)
);

-- 运行事件可在第一步推理前发生，此时 step_no 为 0。
CREATE TABLE task_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    task_id uuid NOT NULL,
    event_seq bigint NOT NULL CHECK (event_seq > 0),
    request_no integer NOT NULL CHECK (request_no > 0),
    attempt_no integer NOT NULL CHECK (attempt_no > 0),
    step_no integer NOT NULL CHECK (step_no >= 0),
    kind text NOT NULL,
    status text NOT NULL,
    reason text,
    tool_call_id uuid,
    model_resource_id uuid,
    input_tokens bigint CHECK (input_tokens >= 0),
    output_tokens bigint CHECK (output_tokens >= 0),
    elapsed_ms bigint CHECK (elapsed_ms >= 0),
    metadata jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(metadata) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, task_id, event_seq),
    FOREIGN KEY (tenant_id, task_id) REFERENCES tasks(tenant_id, id),
    FOREIGN KEY (tenant_id, task_id, request_no, tool_call_id)
        REFERENCES tool_calls(tenant_id, task_id, request_no, id),
    FOREIGN KEY (tenant_id, model_resource_id) REFERENCES tenant_resources(tenant_id, id)
);

-- E1、E2 等编号在任务内连续，读取时按当前 request_no 限定可引用的范围。
CREATE TABLE evidence_records (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    task_id uuid NOT NULL,
    request_no integer NOT NULL CHECK (request_no > 0),
    evidence_no integer NOT NULL CHECK (evidence_no > 0),
    tool_call_id uuid NOT NULL,
    item_index integer NOT NULL CHECK (item_index >= 0),
    source text NOT NULL,
    scope jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(scope) = 'object'),
    observed_at timestamptz,
    collected_at timestamptz NOT NULL,
    data jsonb NOT NULL,
    validation_status text NOT NULL DEFAULT 'unverified'
        CHECK (validation_status IN ('unverified', 'valid', 'limited')),
    limitations text[] NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, task_id, evidence_no),
    UNIQUE (tenant_id, tool_call_id, item_index),
    FOREIGN KEY (tenant_id, task_id, request_no, tool_call_id)
        REFERENCES tool_calls(tenant_id, task_id, request_no, id)
);
