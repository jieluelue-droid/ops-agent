"""使用空间会话接口发送消息、接续追问、展示后端返回的结果。"""

import streamlit as st

from .api import Api, ApiError
from .session import Inbox, display_names

PHASE = {"succeeded": "执行完成", "waiting_input": "等待补充", "failed": "执行失败", "aborted": "已中止"}


def render_message(message: dict) -> None:
    """将执行状态和证据分开显示，不把任务完成当作结论已验证。"""
    if message["role"] == "user":
        with st.chat_message("user"):
            st.text(message["text"])
        return
    with st.chat_message("assistant"):
        st.markdown(message["text"])
        phase = message["phase"]
        label = PHASE.get(phase, phase)
        if phase == "failed":
            st.warning("本次任务执行失败。")
        with st.expander(f"{label} · {message['model_id']} · 任务详情"):
            st.caption(f"任务编号 {message['task_id']}")
            if message.get("at"):
                st.caption(message["at"])
            if counts := message.get("usage"):
                st.caption(f"输入 {counts.get('input_tokens', '—')} tokens · 输出 {counts.get('output_tokens', '—')} tokens")
            for key, title in (("task_context", "任务上下文"), ("trace", "执行轨迹"), ("evidence", "证据")):
                if message.get(key):
                    st.write(title)
                    st.json(message[key], expanded=1)


def cancel_task(api, path, task_id, thread):
    """通过当前私聊路径停止任务，取消成功后无需重发消息。"""
    try:
        api.post(f"{path}/tasks/{task_id}/cancel")
        thread.pending = None
    except ApiError as exc:
        st.session_state.warning = str(exc)


def send_live(api, root, thread, prompt, model):
    """逐段显示本轮回复和工具状态，任务开始后立即提供停止入口。"""
    with st.chat_message("assistant"):
        status = st.empty()
        output = st.empty()
        stop = st.empty()
        status.caption("正在连接…")
        text = ""
        step = None

        def notify(kind, data):
            """文字按轮次合并，工具调用和暂停由服务端事件驱动。"""
            nonlocal text, step
            if kind == "start":
                task_id = data["task_id"]
                stop.button("停止生成", key=f"stop-live-{task_id}", on_click=cancel_task,
                            args=(api, f"{root}/conversations/{thread.id}", task_id, thread))
            elif kind == "keepalive":
                # 让 Streamlit 在模型静默时也能响应用户的停止操作。
                status.caption("正在等待响应…")
            elif kind == "turn_start":
                status.caption(f"第 {data['step']} 步 · 正在处理")
            elif kind == "delta":
                if step != data["step"]:
                    text = ""
                    step = data["step"]
                text += data["text"]
                output.markdown(text + "▌")
            elif kind in ("tool_start", "tool_update", "tool_end"):
                label = "正在调用"
                if kind == "tool_update":
                    progress = data.get("progress", {})
                    label = str(progress.get("message") or progress.get("progress") or "正在处理")
                if kind == "tool_end":
                    label = "已完成" if data.get("status") == "ok" else "调用失败"
                status.caption(f"{data['tool']} · {label}")

        thread.send(api, root, prompt, model, notify=notify)


def manage_thread(api, path, history, thread):
    """支持重命名、归档和恢复，活动任务仍可在当前页继续。"""
    archived = history["status"] == "archived"
    with st.expander("管理对话"):
        with st.form(f"edit-{thread.id}", border=False):
            title = st.text_input("对话名称", value=history["title"], max_chars=120)
            if st.form_submit_button("保存名称") and title.strip():
                api.request("PATCH", path, json={"title": title.strip()})
                st.rerun()
        if st.button("恢复对话" if archived else "归档对话", key=f"archive-{thread.id}",
                     disabled=bool(thread.pending or history.get("active_task"))):
            api.request("PATCH", path, json={"status": "active" if archived else "archived"})
            st.rerun()


def chat(api: Api, root: str, inbox: Inbox) -> None:
    """新会话可选助手，追问固定原模型。请求结果未知时仅允许原样重试。"""
    st.subheader("对话", anchor=False)
    try:
        assistants = api.get(f"{root}/agents")
        models = api.get(f"{root}/models")
    except ApiError as exc:
        if exc.status != 404:
            raise
        st.info("当前后端没有对话接口。请配置模型并使用 personal:create_app 启动完整服务。")
        return
    agents = display_names({a["code"]: a["name"] for a in assistants if a["ready"]})
    choices = display_names({m["id"]: m["name"] for m in models})
    thread = inbox.recent.get(inbox.current)
    if not thread and (not agents or not choices):
        st.info("暂无可用助手或模型，请检查空间授权和资源开关。")
        if st.button("刷新可用配置"):
            st.rerun()
        return
    history = {}
    if thread:
        try:
            path = f"{root}/conversations/{thread.id}"
            history = api.get(path, limit=100)
            manage_thread(api, path, history, thread)
        except ApiError as exc:
            if exc.status != 404:
                raise
            inbox.forget()
            st.session_state.warning = "会话已失效或无权访问，请新建对话。"
            st.rerun()
    if warning := st.session_state.pop("warning", ""):
        st.warning(warning)

    messages = history.get("messages", [])
    if thread and history.get("next_before"):
        pages = st.session_state.setdefault("history-pages", {})
        if st.button("加载更早的消息"):
            pages[thread.id] = pages.get(thread.id, 0) + 1
        before = history["next_before"]
        for _ in range(pages.get(thread.id, 0)):
            older = api.get(path, before=before, limit=100)
            messages = older["messages"] + messages
            before = older.get("next_before")
            if not before:
                break
    last = messages[-1] if messages else {}
    task = history.get("active_task") or {}
    waiting = task.get("phase") == "waiting_input"
    pending = thread.pending if thread else None
    agent = history.get("agent_code")
    model = pending["model_id"] if pending else history.get("model_id")
    locked = bool(task or pending) or history.get("status") == "archived"
    scope = f"{root}-{inbox.current}"

    left, right = st.columns(2)
    with left:
        if thread:
            st.text_input(
                "助手",
                value=agents.get(agent, f"{agent}（不可用）"),
                disabled=True,
                help="切换助手请新建对话。",
            )
        else:
            agent = st.selectbox("助手", list(agents), format_func=agents.get, key=f"agent-{scope}")
    with right:
        if locked:
            st.text_input("模型", value=choices.get(model, model), disabled=True)
        else:
            ids = list(choices)
            if model is None:
                model = next((m["id"] for m in models if m["is_default"]), next(iter(ids), None))
            model = st.selectbox(
                "模型",
                ids,
                index=ids.index(model) if model in ids else None,
                format_func=choices.get,
                key=f"model-{scope}",
                placeholder="请选择可用模型",
            )

    if not messages and not pending:
        st.caption("输入消息开始对话。每条消息最多 2000 字。")
    for message in messages:
        render_message(message)

    if history.get("status") == "archived":
        st.info("这段对话已归档，恢复后即可继续。")
        return
    if task:
        tid = task["task_id"]
        st.button("取消任务" if waiting else "停止生成", key=f"stop-{tid}",
                  on_click=cancel_task, args=(api, path, tid, thread))
        if task["phase"] == "running":
            st.info(f"第 {task['step']} 步 · {'任务已中断' if task['recoverable'] else '正在执行'}")
            if task["recoverable"] and st.button("从断点继续"):
                api.post(f"{path}/tasks/{tid}/resume")
                thread.pending = None
                st.rerun()
            if st.button("刷新进度"):
                st.rerun()
            if not pending:
                return
    if pending:
        st.warning("上次发送未收到明确结果。重试会沿用原消息编号。")
        st.text(pending["text"])
        if not st.button("重试原消息", type="primary"):
            return
        prompt = pending["text"]
    elif agent not in agents or model not in choices:
        st.info("缺少可用的助手或模型，请检查空间授权或新建对话。")
        return
    else:
        confirmed = False
        if waiting:
            st.info("助手正在等待补充信息，本轮将沿用原模型。")
            if proposed := last.get("task_context", {}).get("pending_scope"):
                st.write("待确认的只读查询范围")
                st.json(proposed)
                confirmed = st.button("确认以上范围")
        prompt = (
            "确认"
            if confirmed
            else st.chat_input(
                "补充信息…" if waiting else "输入消息…",
                key=f"message-{scope}",
                max_chars=2000,
            )
        )
        if not prompt or not prompt.strip():
            return
        prompt = prompt.strip()
        if not thread:
            new = api.post(f"{root}/conversations", agent_code=agent, model_id=model)
            thread = inbox.open(new["id"], prompt)
        elif not messages:
            inbox.open(thread.id, prompt)
        with st.chat_message("user"):
            st.text(prompt)

    try:
        send_live(api, root, thread, prompt, model)
    except ApiError as exc:
        if exc.status == 401:
            raise
        st.session_state.warning = str(exc)
    st.rerun()
