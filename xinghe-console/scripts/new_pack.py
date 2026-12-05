"""新建一个行业包骨架（3 分钟出一个可跑的行业包）。

    python3 scripts/new_pack.py --id contract --name "合同审查包" --nodes "parse,review,export"

生成 packs/contract/ 下的 pack.yaml / state.py / nodes.py / graph.py，
线性流程，节点里已带 @step 与占位实现，改业务逻辑即可。
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PACK_YAML = """id: {pid}
name: {name}
version: 0.1.0
entry: graph:build
state: state:{cls}
description: {name}（自动生成的骨架，改完业务即可用）
requires: [llm, sink]
options:
  human_review: false
"""

STATE_PY = '''"""{name} 状态。"""
from __future__ import annotations

from core.state import BaseState


class {cls}(BaseState, total=False):
    result: dict
'''

NODES_PY = '''"""{name} 节点。"""
from __future__ import annotations

import json

from core.decorators import step
from core.runtime import RunContext

MOCK = {{"summary": "占位结果", "items": []}}


def _opt(state: dict, key: str, default):
    return (state.get("options") or {{}}).get(key, default)


{node_funcs}
'''

NODE_TPL = '''def {fn}(ctx: RunContext):
    @step(ctx, "{fn}", pool="{pool}")
    async def _run(state: dict) -> dict:
        # TODO: 换成真实业务逻辑
        data = await ctx.llm.chat_json(
            [{{"role": "user", "content": state.get("user_prompt", "")}}],
            example=MOCK,
        )
        path = ctx.out_path("{fn}.json")
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {{"result": data, "artifacts": [ctx.artifact("json", path, name="{fn}")]}}

    return _run


'''

GRAPH_PY = '''from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from core.runtime import RunContext

from . import nodes
from .state import {cls}


def build(ctx: RunContext) -> StateGraph:
    sg = StateGraph({cls})
{add_nodes}
{add_edges}
    return sg
'''


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True, help="目录名，英文小写，如 contract")
    ap.add_argument("--name", required=True, help="中文名，如 合同审查包")
    ap.add_argument("--nodes", default="parse,generate,export", help="节点名，逗号分隔")
    args = ap.parse_args()

    d = ROOT / "packs" / args.id
    if d.exists():
        raise SystemExit(f"目录已存在：{d}")
    d.mkdir(parents=True)

    fns = [n.strip() for n in args.nodes.split(",") if n.strip()]
    cls = "".join(p.capitalize() for p in args.id.split("_")) + "State"

    (d / "pack.yaml").write_text(PACK_YAML.format(pid=args.id, name=args.name, cls=cls), encoding="utf-8")
    (d / "state.py").write_text(STATE_PY.format(name=args.name, cls=cls), encoding="utf-8")

    node_src = "".join(
        NODE_TPL.format(fn=fn, pool="gpu" if i == 0 else ("net" if i == len(fns) - 1 else "cpu"))
        for i, fn in enumerate(fns)
    )
    (d / "nodes.py").write_text(NODES_PY.format(name=args.name, node_funcs=node_src), encoding="utf-8")

    add_nodes = "\n".join(f'    sg.add_node("{fn}", nodes.{fn}(ctx))' for fn in fns)
    edges = [("START", fns[0])] + [(fns[i], fns[i + 1]) for i in range(len(fns) - 1)] + [(fns[-1], "END")]
    add_edges = "\n".join(
        (f'    sg.add_edge({a}, "{b}")' if a == "START" else f'    sg.add_edge("{a}", {b if b == "END" else repr(b)})')
        for a, b in edges
    )
    (d / "graph.py").write_text(GRAPH_PY.format(cls=cls, add_nodes=add_nodes, add_edges=add_edges), encoding="utf-8")

    print(f"✅ 已生成 packs/{args.id}/")
    print("   1) 改 nodes.py 里的业务逻辑")
    print("   2) 重启服务，GET /packs 会自动出现它")
    print(f'   3) python3 cli.py run --pack {args.id} --prompt "测试需求"')


if __name__ == "__main__":
    main()
