-- 全局身份尚未选定租户。计数器只保存限定用途的键摘要和短期窗口。
CREATE TABLE auth_rate_limits (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    bucket_hash text NOT NULL UNIQUE,
    attempts integer NOT NULL CHECK (attempts > 0),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX auth_rate_limits_expiry ON auth_rate_limits (expires_at);

-- 停用账号或替换密码后撤销原登录，重新启用也不能复活旧令牌。
CREATE FUNCTION agent.revoke_changed_logins() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE agent.login_sessions SET revoked_at = now(), updated_at = now()
    WHERE user_id = NEW.id AND revoked_at IS NULL;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION agent.revoke_changed_logins() FROM PUBLIC;
CREATE TRIGGER revoke_changed_logins
    AFTER UPDATE OF status, password_hash ON users
    FOR EACH ROW WHEN (NEW.status = 'disabled' OR OLD.password_hash IS DISTINCT FROM NEW.password_hash)
    EXECUTE FUNCTION agent.revoke_changed_logins();

-- 认证账号由管理员执行 bootstrap_auth.psql 创建。它不能管理租户或修改账号状态。
GRANT USAGE ON SCHEMA agent TO ops_agent_auth;
GRANT SELECT (id, email_normalized, display_name, status, password_hash),
      INSERT (email_normalized, display_name, password_hash),
      UPDATE (last_login_at, updated_at, password_hash)
    ON users TO ops_agent_auth;
GRANT SELECT (id, user_id, token_hash, expires_at, revoked_at, last_seen_at),
      INSERT (user_id, token_hash, expires_at, last_seen_at),
      UPDATE (revoked_at, last_seen_at, updated_at)
    ON login_sessions TO ops_agent_auth;
GRANT SELECT, INSERT, UPDATE, DELETE ON auth_rate_limits TO ops_agent_auth;
