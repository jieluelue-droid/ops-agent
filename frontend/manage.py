"""空间、成员和助手管理，只加载当前页面用到的接口。"""

import re
from uuid import UUID

import streamlit as st

from .account import ROLES
from .api import Api, ApiError


def done(message: str, space: dict | None = None) -> None:
    """刷新授权和列表，创建或加入企业后切换到对应空间。"""
    st.session_state.notice = message
    if space:
        st.session_state.goto = space["id"]
    st.rerun()


def settings(api: Api, root: str, space: dict) -> None:
    """展示当前身份，支持创建企业、接受邀请和退出企业。"""
    st.text(f"{space['name']} · {ROLES[space['role']]}")
    st.caption("空间编号")
    st.code(space["id"], language=None)
    with st.form("create-space", clear_on_submit=True):
        name = st.text_input("企业名称", max_chars=80).strip()
        if st.form_submit_button("创建企业"):
            if name:
                done("已创建企业。", api.post("/tenants", name=name))
            st.warning("请填写企业名称。")
    with st.form("accept", clear_on_submit=True):
        workspace = st.text_input("受邀企业的空间编号")
        token = st.text_input("邀请码", type="password")
        if st.form_submit_button("加入企业"):
            try:
                target = UUID(workspace.strip())
            except ValueError:
                st.error("空间编号格式不正确。")
            else:
                joined = api.post(f"/tenants/{target}/invitations/accept", token=token.strip())
                done("已加入企业。", joined)
    if space["tenant_type"] == "enterprise" and space["role"] != "owner":
        with st.expander("退出当前企业"):
            confirmed = st.checkbox("确认退出，重新加入后无法访问旧私聊", key=f"leave-{root}")
            if st.button("退出企业", disabled=not confirmed):
                api.post(f"{root}/leave")
                done("已退出企业。")


def members(api: Api, root: str, space: dict) -> None:
    """管理员可管理普通成员，所有者可额外管理管理员和转让企业。"""
    owner = space["role"] == "owner"
    users = api.get(f"{root}/members")
    invites = api.get(f"{root}/invitations")
    st.dataframe(
        [
            {
                "姓名": u["display_name"],
                "邮箱": u["email"],
                "角色": ROLES[u["role"]],
                "状态": "正常" if u["status"] == "active" else "已停用",
            }
            for u in users
        ],
        hide_index=True,
    )
    with st.form(f"invite-{root}", clear_on_submit=True):
        email = st.text_input("邀请邮箱")
        role = st.selectbox("邀请角色", ["member", "admin"] if owner else ["member"], format_func=ROLES.get)
        if st.form_submit_button("生成邀请"):
            invitation = api.post(f"{root}/invitations", email=email.strip(), role=role)
            st.success("邀请码仅显示一次，请将空间编号和邀请码通过可信渠道交给本人。")
            st.code(f"空间编号 {space['id']}\n邀请码 {invitation['token']}", language=None)
            invites.append(invitation)
    if invites:
        with st.expander(f"待接受邀请 · {len(invites)}"):
            for row in invites:
                st.text(f"{row['email']} · {ROLES[row['role']]} · 到期 {row['expires_at'][:10]}")
                if (owner or row["role"] == "member") and st.button("撤销邀请", key=row["id"]):
                    api.request("DELETE", f"{root}/invitations/{row['id']}")
                    done("已撤销邀请。")

    editable = {
        u["member_id"]: u for u in users if u["role"] == "member" or (owner and u["role"] == "admin")
    }
    if not editable:
        return
    with st.expander("调整成员"):
        key = st.selectbox("选择成员", list(editable), format_func=lambda i: editable[i]["email"])
        member = editable[key]
        path = f"{root}/members/{key}"
        active = member["status"] == "active"
        actions = {"停用": "suspend"} if active else {"恢复": "restore"}
        if owner and active:
            actions["设为管理员" if member["role"] == "member" else "设为普通成员"] = "role"
            actions["转让所有权"] = "transfer"
        actions["永久移除"] = "remove"
        label = st.selectbox("操作", list(actions))
        action = actions[label]
        if action == "transfer":
            st.warning("转让后你将成为管理员。")
        if action == "remove":
            st.warning("移除后该成员将失去旧私聊。")
        confirmed = st.checkbox(f"确认对 {member['email']} 执行「{label}」", key=f"{key}-{label}")
        if st.button("执行操作", disabled=not confirmed):
            if action == "role":
                api.request(
                    "PATCH", path, json={"role": "admin" if member["role"] == "member" else "member"}
                )
            elif action == "transfer":
                api.post(f"{root}/transfer", member_id=key)
            elif action == "remove":
                api.request("DELETE", path)
            else:
                api.post(f"{path}/{action}")
            done("成员信息已更新。")


def assistants(api: Api, root: str, space: dict) -> None:
    """助手版本和角色分开更新，发布时不覆盖现有授权。"""
    data = api.get(f"{root}/agents")
    agents = {a["code"]: a["name"] for a in data}
    st.dataframe(
        [{"助手": a["name"], "编号": a["code"], "版本": a["version_no"], "可用": a["ready"]} for a in data],
        hide_index=True,
    )
    profiles = api.get(f"{root}/profiles")
    if space["role"] == "owner":
        with st.expander("新建助手 / 发布版本"):
            existing = st.selectbox("发布对象", ["", *agents], format_func=lambda c: c or "新建助手")
            with st.form(f"publish-{root}-{existing}", clear_on_submit=True):
                code = (
                    existing or st.text_input("助手编号", max_chars=64, placeholder="例如 writer").strip()
                )
                name = st.text_input("助手名称", value=agents.get(existing, ""), max_chars=80)
                profile = st.selectbox("扩展配置", profiles)
                instructions = st.text_area("完整指令（留空表示无指令）", max_chars=8000)
                if existing:
                    st.caption("将发布新版本并保留已有角色授权。请重新填写完整配置和指令。")
                else:
                    roles = st.multiselect(
                        "除所有者外，允许使用的角色",
                        ["admin", "member"],
                        default=["admin", "member"],
                        format_func=ROLES.get,
                    )
                if st.form_submit_button("发布助手"):
                    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", code) or not name.strip():
                        st.error("请填写名称。编号以字母或数字开头，仅支持字母、数字、点、下划线和短横线。")
                    elif not existing and code in agents:
                        st.error("编号已存在，请在发布对象中选择对应助手。")
                    else:
                        options = {} if existing else {"allowed_roles": ["owner", *roles]}
                        result = api.post(
                            f"{root}/agents/{code}/versions",
                            name=name.strip(),
                            profile=profile,
                            instructions=instructions,
                            **options,
                        )
                        done(f"已发布版本 v{result['version_no']}。")
        if agents and space["tenant_type"] == "enterprise":
            with st.expander("修改助手授权"):
                selected = st.selectbox("助手编号", list(agents))
                st.caption("接口未返回原授权。请选择完整的新授权范围，所有者始终保留。")
                roles = st.multiselect(
                    "其他可用角色",
                    ["admin", "member"],
                    format_func=ROLES.get,
                    key=f"roles-{root}-{selected}",
                )
                if st.button("替换角色授权"):
                    api.request(
                        "PATCH", f"{root}/agents/{selected}", json={"allowed_roles": ["owner", *roles]}
                    )
                    done("助手授权已更新。")
    else:
        st.text("可用扩展配置 · " + "、".join(profiles))

    with st.expander("资源开关"):
        st.caption("调整会影响所有引用该资源的助手版本。")
        for resource in api.get(f"{root}/resources"):
            label = f"{resource['kind']} · {resource['code']} v{resource['revision']}"
            enabled = resource["status"] == "active"
            action = "停用" if enabled else "启用"
            confirmed = st.checkbox(f"{action} {label}", key=f"{resource['id']}-{action}")
            if confirmed and st.button(f"确认{action}", key=f"apply-{resource['id']}"):
                api.request("PATCH", f"{root}/resources/{resource['id']}", json={"enabled": not enabled})
                done(f"已{action}资源。")


def manage(api: Api, root: str, space: dict, page: str) -> None:
    """只进入侧边栏已根据角色开放的页面。"""
    st.subheader(page, anchor=False)
    if page == "空间设置":
        settings(api, root, space)
    elif page == "成员与邀请":
        members(api, root, space)
    elif page == "助手与资源":
        try:
            assistants(api, root, space)
        except ApiError as exc:
            if exc.status != 404:
                raise
            st.info("请使用 personal:create_app 启动支持助手管理的完整后端。")
    elif page == "审计日志":
        number = st.number_input("页码（每页 30 条）", min_value=1, step=1, key=f"audit-{root}")
        logs = api.get(f"{root}/audit-logs", limit=30, offset=(number - 1) * 30)
        if logs:
            st.dataframe(
                logs,
                hide_index=True,
                column_config={
                    "created_at": "操作时间",
                    "action": "操作",
                    "outcome": "结果",
                    "actor_member_id": "操作人编号",
                    "target_type": "对象",
                    "target_id": "对象编号",
                    "changes": "变更内容",
                    "id": "日志编号",
                },
                column_order=[
                    "created_at",
                    "action",
                    "outcome",
                    "actor_member_id",
                    "target_type",
                    "target_id",
                    "changes",
                ],
            )
        else:
            st.caption("本页暂无审计记录。")
