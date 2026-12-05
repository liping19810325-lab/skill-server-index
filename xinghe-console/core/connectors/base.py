"""连接器基类与统一工厂。

底座对外只有这几种能力：文本生成(LLM)、出图(ComfyUI)、配音(TTS)、出站推送(Sink)。
行业包只依赖这四个抽象，不直接写 http 请求，换客户换地址不动业务代码。
"""
from __future__ import annotations

from typing import Any


class BaseConnector:
    name = "base"

    def __init__(self, cfg: Any, *, mock: bool = False, pool=None):
        self.cfg = cfg
        self.mock = mock
        self.pool = pool

    async def close(self) -> None:  # 可选
        return None
