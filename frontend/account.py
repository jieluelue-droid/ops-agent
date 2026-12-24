"""登录、注册与按当前成员隔离的工作空间导航。"""

from uuid import UUID

import streamlit as st

from .api import Api, ApiError
from .session import Inbox, display_names

ROLES = {"owner": "所有者", "admin": "管理员", "member": "成员"}


def reset(api: Api, message: str = "") -> None:
    """退出或登录过期时清除所有本地身份、会话和表单。"""
    api.close()
    st.session_state.clear()
    if message:
        st.session_state.notice = message
    st.rerun()


def login(api: Api) -> None:
    """通过邮箱注册或登录，区分密码错误和已登录后的会话失效。"""
    with st.container(horizontal_alignment="center"), st.container(width=430, border=True):
        st.title("Ops Agent", anchor=False)
        if notice := st.session_state.pop("notice", ""):
            st.info(notice)
        for tab, mode in zip(st.tabs(["登录", "注册"]), ["登录", "注册"]):
            with tab, st.form(mode, border=False, clear_on_submit=True):
                email = st.text_input("邮箱", placeholder="you@example.com", max_chars=320).strip()
                password = st.text_input(
                    "密码",
                    type="password",
                    max_chars=128,
                    placeholder="至少 12 个字符" if mode == "注册" else "请输入密码",
                )
                if mode == "注册":
                    name = st.text_input("显示名称（选填）", max_chars=80)
                if not st.form_submit_button(mode, type="primary", width="stretch"):
                    continue
                if not email or not password:
                    st.warning("请填写邮箱和密码。")
                    continue
                try:
                    if mode == "注册":
                        api.post(
                            "/auth/register",
                            email=email,
                            password=password,
                            display_name=name.strip() or None,
                        )
                        st.success("已创建个人空间和默认助手，请切换到登录。")
                    else:
                        st.session_state.user = api.post("/auth/login", email=email, password=password)
                        st.rerun()
                except ApiError as exc:
                    st.error(str(exc))
        if st.button("检查后端连接", type="tertiary", icon=":material/lan:"):
            st.caption(str(api.client.base_url))
            api.get("/health")
            api.get("/ready")
            st.success("后端与数据库已就绪。")


def sidebar(api: Api) -> tuple[dict, Inbox, str]:
    """按后端最新授权显示功能，退出或重新加入空间后不沿用旧身份。"""
    state = st.session_state
    st.subheader("Ops Agent", anchor=False)
    st.caption(state.user["email"])
    if st.button("退出登录", type="tertiary", icon=":material/logout:"):
        try:
            api.post("/auth/logout")
        except ApiError:
            reset(api, "已清除本地登录，未能确认服务器是否已退出。")
        reset(api)

    spaces = {s["id"]: s for s in api.get("/tenants")}
    inboxes = state.setdefault("inboxes", {})
    members = {s["member_id"] for s in spaces.values()}
    for key in set(inboxes) - members:
        del inboxes[key]
    if not spaces:
        st.warning("暂无可用空间。")
        st.stop()
    if target := state.pop("goto", None):
        state.space = target
        state.page = "对话"
    if state.get("space") not in spaces:
        state.space = next(iter(spaces))
    names = display_names({key: item["name"] for key, item in spaces.items()})
    space = spaces[st.selectbox("当前空间", list(spaces), key="space", format_func=names.get)]
    st.caption(f"{'个人' if space['tenant_type'] == 'personal' else '企业'}空间 · {ROLES[space['role']]}")
    pages = ["对话", "空间设置"]
    if space["role"] != "member":
        pages.append("助手与资源")
        if space["tenant_type"] == "enterprise":
            pages.append("成员与邀请")
        pages.append("审计日志")
    if state.get("page") not in pages:
        state.page = "对话"
    page = st.radio("功能", pages, key="page", label_visibility="collapsed")
    inbox = inboxes.setdefault(space["member_id"], Inbox())
    if page == "对话":
        st.divider()
        if st.button("新建对话", icon=":material/add:", width="stretch", type="primary"):
            inbox.current = None
            st.rerun()
        root = f"/tenants/{space['id']}/conversations"
        archived = st.toggle("查看已归档", key=f"archived-{space['member_id']}")
        status = "archived" if archived else "active"
        page_key = f"history-offset-{space['member_id']}-{status}"
        offset = state.setdefault(page_key, 0)
        try:
            rows = api.get(root, status=status, offset=offset, limit=51)
        except ApiError as exc:
            if exc.status != 404:
                raise
            rows = []
        if archived != state.get(f"last-archived-{space['member_id']}", False):
            inbox.current = None
            state[f"last-archived-{space['member_id']}"] = archived
        inbox.sync(rows[:50])
        if offset and st.button("上一页"):
            state[page_key] = max(0, offset - 50)
            inbox.current = None
            st.rerun()
        if len(rows) > 50 and st.button("下一页"):
            state[page_key] = offset + 50
            inbox.current = None
            st.rerun()
        if inbox.recent:
            ids = list(reversed(inbox.recent))
            inbox.current = st.selectbox(
                "最近对话",
                ids,
                index=ids.index(inbox.current) if inbox.current else None,
                format_func=lambda cid: f"{inbox.recent[cid].title} · {cid[:6]}",
                placeholder="选择历史对话",
            )
        with st.expander("会话编号"):
            if inbox.current:
                st.code(inbox.current, language=None)
            st.caption("可凭编号打开本空间的历史私聊。")
            with st.form("restore", clear_on_submit=True, border=False):
                value = st.text_input("输入会话编号", max_chars=36)
                if st.form_submit_button("打开对话"):
                    try:
                        cid = str(UUID(value.strip()))
                    except ValueError:
                        st.error("请输入有效的会话编号。")
                    else:
                        item = api.get(f"{root}/{cid}")
                        inbox.open(cid, item["title"])
                        st.rerun()
    return space, inbox, page
