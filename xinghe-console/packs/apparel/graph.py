"""服装包图：基础工位链 + 任意工位审核 + 从某工位切片重跑。"""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from core.review import review_gate
from core.runtime import RunContext

from . import nodes
from .state import ApparelState

BASE = ["brief", "render", "spec", "publish"]


def build(ctx: RunContext, options: dict | None = None, start: str | None = None) -> StateGraph:
    options = options or {}
    review_steps = set(options.get("review_steps") or [])
    seq: list[str] = []
    begin = BASE.index(start) if start in BASE else 0
    for i, name in enumerate(BASE):
        if i < begin:
            continue
        seq.append(name)
        if name in review_steps:
            seq.append(f"review_{name}")

    sg = StateGraph(ApparelState)
    for name in seq:
        if name.startswith("review_"):
            sg.add_node(name, review_gate(ctx, name[len("review_"):]))
        else:
            sg.add_node(name, getattr(nodes, name)(ctx))
    sg.add_edge(START, seq[0])
    for a, b in zip(seq, seq[1:]):
        sg.add_edge(a, b)
    sg.add_edge(seq[-1], END)
    return sg
