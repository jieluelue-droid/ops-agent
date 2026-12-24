-- 会话、当前执行状态和消息相互引用，按会话、任务、消息、请求的顺序建表。
CREATE TABLE conversations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    owner_member_id uuid NOT NULL,
    agent_id uuid NOT NULL,
    title text,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    last_message_at timestamptz,
    next_seq bigint NOT NULL DEFAULT 1 CHECK (next_seq > 0),
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, id, agent_id, owner_member_id),
    FOREIGN KEY (tenant_id, owner_member_id) REFERENCES tenant_members(tenant_id, id),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id)
);

CREATE INDEX conversations_by_owner ON conversations
    (tenant_id, owner_member_id, last_message_at DESC NULLS LAST, id);

-- 追问恢复同一任务，排队追加的新目标才递增 request_no。
CREATE TABLE tasks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    conversation_id uuid NOT NULL,
    agent_id uuid NOT NULL,
    agent_version_id uuid NOT NULL,
    initiator_member_id uuid NOT NULL,
    phase text NOT NULL DEFAULT 'running'
        CHECK (phase IN ('running', 'waiting_input', 'succeeded', 'failed', 'aborted')),
    request_no integer NOT NULL DEFAULT 1 CHECK (request_no > 0),
    attempt_no integer NOT NULL DEFAULT 1 CHECK (attempt_no > 0),
    step_count integer NOT NULL DEFAULT 0 CHECK (step_count >= 0),
    tool_call_count integer NOT NULL DEFAULT 0 CHECK (tool_call_count >= 0),
    task_context jsonb NOT NULL CHECK (jsonb_typeof(task_context) = 'object'),
    problem_code text,
    finish_reason text,
    last_reply_message_id uuid,
    lock_version bigint NOT NULL DEFAULT 0 CHECK (lock_version >= 0),
    lease_owner text,
    lease_until timestamptz,
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, conversation_id, id),
    FOREIGN KEY (tenant_id, conversation_id, agent_id, initiator_member_id)
        REFERENCES conversations(tenant_id, id, agent_id, owner_member_id),
    FOREIGN KEY (tenant_id, agent_id, agent_version_id)
        REFERENCES agent_versions(tenant_id, agent_id, id),
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL))
);

CREATE UNIQUE INDEX tasks_one_active_per_conversation ON tasks (tenant_id, conversation_id)
    WHERE phase IN ('running', 'waiting_input');

-- 这里只保留用户能看到的消息。模型的协议数据随检查点保存。
CREATE TABLE messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    conversation_id uuid NOT NULL,
    task_id uuid NOT NULL,
    seq bigint NOT NULL CHECK (seq > 0),
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL,
    author_member_id uuid,
    metadata jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(metadata) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, conversation_id, seq),
    UNIQUE (tenant_id, conversation_id, task_id, id),
    FOREIGN KEY (tenant_id, conversation_id, task_id) REFERENCES tasks(tenant_id, conversation_id, id),
    FOREIGN KEY (tenant_id, author_member_id) REFERENCES tenant_members(tenant_id, id),
    CHECK ((role = 'user') = (author_member_id IS NOT NULL))
);

-- 先插入任务，等助手消息写入后再回填最后一条回复。
ALTER TABLE tasks ADD CONSTRAINT tasks_last_reply_fk
    FOREIGN KEY (tenant_id, conversation_id, id, last_reply_message_id)
    REFERENCES messages(tenant_id, conversation_id, task_id, id);

-- 每次提交独立保存首次响应，重发旧请求时仍能返回当时的追问。
CREATE TABLE message_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    conversation_id uuid NOT NULL,
    client_message_id uuid NOT NULL,
    payload_hash text NOT NULL,
    task_id uuid NOT NULL,
    input_message_id uuid NOT NULL,
    answer_message_id uuid,
    status text NOT NULL DEFAULT 'processing' CHECK (status IN ('processing', 'completed', 'failed')),
    response_snapshot jsonb,
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, conversation_id, client_message_id),
    FOREIGN KEY (tenant_id, conversation_id, task_id, input_message_id)
        REFERENCES messages(tenant_id, conversation_id, task_id, id),
    FOREIGN KEY (tenant_id, conversation_id, task_id, answer_message_id)
        REFERENCES messages(tenant_id, conversation_id, task_id, id),
    CHECK (status <> 'completed' OR
        (answer_message_id IS NOT NULL AND response_snapshot IS NOT NULL AND finished_at IS NOT NULL))
);

CREATE UNIQUE INDEX requests_one_processing_per_conversation ON message_requests (tenant_id, conversation_id)
    WHERE status = 'processing';
