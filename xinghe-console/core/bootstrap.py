"""环境初始化 bootstrap 图：独立小图，不塞进主流水线。

detect → probe → decide → persist
- 每次首次进入 / 手动重新检测时跑一次，和 run() 无关。
- 输入：租户填的目标（kind / base_url / api_key）；输出：分类 + 修复指引 + 是否可保存。
- decide 按 A/B/C/D 分级；只有探通（A）才允许 persist 写自有算力并触发断供。
"""
from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import guide as G
from .platform_access import GuideAccess


class BootstrapState(TypedDict, total=False):
    tenant_id: str
    kind: str
    base_url: str
    api_key: str
    result: dict
    hint: str
    verdict: str


def build(assistant: G.GuideAssistant, access: GuideAccess) -> StateGraph:
    sg = StateGraph(BootstrapState)

    async def detect(state: BootstrapState) -> dict:
        return {"result": {"kind": state.get("kind", ""), "target": state.get("base_url", "")}}

    async def probe(state: BootstrapState) -> dict:
        r = await G.probe(state.get("base_url", ""), state.get("kind", ""),
                          api_key=state.get("api_key", ""))
        return {"result": r}

    async def decide(state: BootstrapState) -> dict:
        cls = state["result"].get("class", "")
        verdict = {
            "A_ok": "A", "D_auth": "D", "D_path": "D", "D_server": "D", "D_other": "D",
            "C_unreachable": "C", "C_other": "C",
        }.get(cls, "C")
        return {"verdict": verdict}

    async def hint(state: BootstrapState) -> dict:
        # 只有失败时才调 LLM 生成修复指引；探通了不浪费额度。
        if state.get("verdict") == "A":
            return {"hint": ""}
        if not assistant.available():
            return {"hint": _rule_hint(state["result"])}
        try:
            return {"hint": await assistant.fix_hint(state["result"], state["tenant_id"])}
        except RuntimeError:
            return {"hint": _rule_hint(state["result"])}

    async def persist(state: BootstrapState) -> dict:
        # 只有探通才写自有算力并永久断供平台引导助手。
        if state.get("verdict") == "A":
            access.revoke(state["tenant_id"])
        return {}

    sg.add_node("detect", detect)
    sg.add_node("probe", probe)
    sg.add_node("decide", decide)
    sg.add_node("hint", hint)
    sg.add_node("persist", persist)
    sg.add_edge(START, "detect")
    sg.add_edge("detect", "probe")
    sg.add_edge("probe", "decide")
    sg.add_edge("decide", "hint")
    sg.add_edge("hint", "persist")
    sg.add_edge("persist", END)
    return sg


def _rule_hint(result: dict) -> str:
    """无 LLM 时的兜底排查文案，纯规则不泄露任何内部信息。"""
    cls = result.get("class", "")
    if cls == "D_auth":
        return "1. 检查密钥是否填写正确\n2. 确认服务是否开启了鉴权\n3. 核对 API Key 权限"
    if cls == "D_path":
        return "1. 核对端口号是否正确\n2. 确认服务已启动\n3. 检查路径前缀（如 /v1）"
    if cls == "D_server":
        return "1. 服务内部报错，查看服务日志\n2. 确认模型已加载完成\n3. 稍后重试"
    return ("1. 确认服务是否已经启动\n2. 检查防火墙是否放行该端口\n"
            "3. 浏览器跨域设置是否正确\n4. 核对 IP 和端口号")
