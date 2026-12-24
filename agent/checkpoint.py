"""可移植的任务检查点。仅使用 JSON、已注册的工厂和宿主提供的执行参数。"""

import json
from collections import deque
from dataclasses import asdict

from evidence import EvidenceStore

from .context import TaskContext
from .events import invoke_adapter
from .types import Call, ModelRequest, State, ToolCalls

SCHEMA = 1


async def snapshot(agent, stage, action=None):
    """记录已经接受的输入和下一步决策，不序列化客户端、授权、连接或技能正文。"""
    state, runtime = agent.state, agent.runtime
    plugins = []
    for plugin in runtime.active_plugins():
        exporter = getattr(plugin, "checkpoint", None)
        plugins.append(await invoke_adapter(exporter) if exporter else None)
    saved = {
        "stage": stage,
        "action": asdict(action) if action else None,
        "task_id": state.task_id,
        "messages": state.messages[1:],
        "trace": state.trace,
        "step": state.step,
        "tool_calls": state.tool_calls,
        "task_context": state.task_context.snapshot(),
        "problem": state.problem,
        "steering": list(state.steering),
        "follow_ups": list(state.follow_ups),
        "skills": list(runtime.skill_tools.outputs),
        "skill_problem": runtime._skill_problem,
        "plugins": plugins,
    }
    return json.loads(json.dumps(saved, ensure_ascii=False, allow_nan=False))


async def restore(agent, task_id, saved, records):
    """只恢复同一任务的完整检查点，原步骤继续使用已扣减的预算。"""
    runtime = agent.runtime
    stage = saved["stage"]
    if saved["task_id"] != str(task_id) or stage not in ("waiting_input", "batch", "model_start"):
        raise ValueError("任务或检查点类型不匹配")
    if not (0 < saved["step"] <= runtime.max_steps and 0 <= saved["tool_calls"] <= runtime.max_tool_calls):
        raise ValueError("检查点超出运行预算")
    state = State(
        task_id=str(task_id),
        phase="waiting_input" if stage == "waiting_input" else "running",
        messages=[{"role": "system", "content": agent.instructions}, *saved["messages"]],
        trace=saved["trace"],
        step=saved["step"],
        tool_calls=saved["tool_calls"],
        task_context=TaskContext(**saved["task_context"]),
        evidence_store=EvidenceStore.restore(str(task_id), records),
        problem=saved["problem"],
        steering=deque(saved["steering"]),
        follow_ups=deque(saved["follow_ups"]),
    )
    await runtime.restore_plugins(state, saved)
    if stage == "model_start":
        runtime.pending_model = ModelRequest(**saved["action"])
        runtime.recovery = runtime.pending_model
    elif stage == "batch":
        batch = saved["action"]
        runtime.recovery = ToolCalls(
            tuple(Call(**call) for call in batch["calls"]), batch["content"], batch["provider_items"]
        )
    agent.state = state
