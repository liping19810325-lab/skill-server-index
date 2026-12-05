"""通用工位审核断点：任何工位都可以通过 review_steps 配置成人工关卡。"""
from __future__ import annotations

from langgraph.types import interrupt

from .decorators import step
from .runtime import RunContext


def review_gate(ctx: RunContext, station: str):
    """生成一个插在指定工位之后的审核节点。"""
    @step(ctx, f"review::{station}")
    async def _run(state: dict) -> dict:
        payload = interrupt({
            "reason": f"工位「{station}」待审核",
            "station": station,
            "run_id": state.get("run_id"),
            "artifacts": state.get("artifacts") or [],
            "title": state.get("title", ""),
            "style": state.get("style", ""),
            "shots": state.get("shots", []),
            "preview": {
                "title": state.get("title", ""),
                "style": state.get("style", ""),
                "shots": state.get("shots", []),
                "images": (state.get("images") or [])[-9:],
                "audios": (state.get("audios") or [])[-9:],
                "notes": state.get("notes", []),
            },
        })
        note = str((payload or {}).get("note", "")) if isinstance(payload, dict) else ""
        out: dict = {"review_note": note, "needs_review": True}
        if isinstance(payload, dict):
            for key in ("shots", "style", "title", "options"):
                if payload.get(key) is not None:
                    out[key] = payload[key]
        return out

    return _run
