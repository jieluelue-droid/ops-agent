"""在项目根目录执行 uv run --group ui streamlit run streamlit_app.py。"""

import streamlit as st

from frontend.account import login, reset, sidebar
from frontend.api import Api, ApiError
from frontend.chat import chat
from frontend.manage import manage


def main() -> None:
    """所有数据都经过 FastAPI，同一个客户端只在当前浏览器会话复用。"""
    st.set_page_config(page_title="Ops Agent", page_icon=":material/forum:", layout="centered")
    state = st.session_state
    try:
        if "api" not in state:
            state.api = Api()
        if "user" not in state:
            login(state.api)
            return
        with st.sidebar:
            space, inbox, page = sidebar(state.api)
        if notice := state.pop("notice", ""):
            st.success(notice)
        root = f"/tenants/{space['id']}"
        if page == "对话":
            chat(state.api, root, inbox)
        else:
            manage(state.api, root, space, page)
    except ApiError as exc:
        if exc.status == 401 and "user" in state:
            reset(state.api, "登录已失效，请重新登录。")
        st.error(str(exc))
        if exc.status == 0 and "api" in state and str(state.api.client.base_url) == "http://127.0.0.1:8765":
            st.caption("请在项目目录设置 AGENT_MODEL_API_KEY 后启动后端。")
            st.code("uv run uvicorn personal:create_app --factory --port 8765", language="powershell")
        if st.button("刷新页面"):
            st.rerun()


if __name__ == "__main__":
    main()
