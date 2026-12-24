-- 回退认证入口并废止已有登录。保留用户和登录历史，仅丢弃临时限流计数。
UPDATE login_sessions SET revoked_at = now(), updated_at = now() WHERE revoked_at IS NULL;
DROP TRIGGER revoke_changed_logins ON users;
DROP FUNCTION agent.revoke_changed_logins();
DROP TABLE auth_rate_limits;
REVOKE SELECT (id, email_normalized, display_name, status, password_hash),
       INSERT (email_normalized, display_name, password_hash),
       UPDATE (last_login_at, updated_at, password_hash)
    ON users FROM ops_agent_auth;
REVOKE SELECT (id, user_id, token_hash, expires_at, revoked_at, last_seen_at),
       INSERT (user_id, token_hash, expires_at, last_seen_at),
       UPDATE (revoked_at, last_seen_at, updated_at)
    ON login_sessions FROM ops_agent_auth;
REVOKE USAGE ON SCHEMA agent FROM ops_agent_auth;
