"""底座公共状态定义。

所有行业包的状态都必须继承 BaseState，只允许新增自己的业务字段。
底座引擎只认 BaseState 里的字段，因此行业包可以随便加字段而不用改底座。
"""
from __future__ import annotations

from typing import Annotated, Any, TypedDict


def add(left: list | None, right: list | None) -> list:
    """列表累加 reducer：多个节点往同一个列表里追加，不会互相覆盖。"""
    return (left or []) + (right or [])


def merge_dict(left: dict | None, right: dict | None) -> dict:
    out = dict(left or {})
    out.update(right or {})
    return out


class BaseState(TypedDict, total=False):
    # ---- 运行时元信息（引擎写入，节点只读）----
    run_id: str
    tenant_id: str
    pack_id: str
    user_prompt: str
    options: dict[str, Any]
    plan: dict[str, Any]

    # ---- 执行状态 ----
    status: str          # queued / running / waiting_human / done / failed / cancelled
    step: str            # 当前节点名（进度上报用）
    error: str
    retries: dict[str, int]

    # ---- 产出：所有产物统一登记在这里，前端只读这一个列表 ----
    artifacts: Annotated[list[dict], add]
    logs: Annotated[list[dict], add]
    notes: Annotated[list[str], add]

    # ---- 质量门禁 ----
    quality: dict[str, Any]

    # ---- 人工审核 ----
    needs_review: bool
    review_note: str
