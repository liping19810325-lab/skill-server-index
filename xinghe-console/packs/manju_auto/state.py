"""漫流自动化包 v0.7 状态。"""
from __future__ import annotations

from typing import Annotated

from core.state import BaseState, add


class ManjuAutoState(BaseState, total=False):
    title: str
    premise: dict
    outline: dict
    setting: dict
    episodes: list
    script: dict
    asset_prompt_mode: str
    asset_prompts: list
    assets: Annotated[list, add]
    video_prompts: list
    videos: Annotated[list, add]
    package: dict
    notes: Annotated[list, add]
