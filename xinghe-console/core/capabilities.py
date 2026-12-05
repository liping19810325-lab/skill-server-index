"""能力路由：同一个能力（生图 / 文本 / 配音）有多个实现时按策略选择并自动降级。

现有 connectors 是「连接到某台机器」，这一层是「这件事该找谁做」。
策略：
- local_first：优先本机 ComfyUI / 本地 LLM，失败再走第三方 API
- cost_first：优先第三方按量付费（适合夜里没人盯着、本机算力要留着）
- quality_first：优先标记质量分更高的实现
"""
from __future__ import annotations

from typing import Any

from .connectors.base import BaseConnector


class CapabilityRouter:
    def __init__(self, connectors: dict, cfg: Any):
        self.connectors = connectors
        self.policy = str(getattr(getattr(cfg, "routing", None), "policy", "local_first") or "local_first")

    def _image_order(self) -> list[str]:
        comfy = self.connectors.get("comfy")
        provider = str(getattr(getattr(comfy, "cfg", None), "provider", "") or "").lower()
        if provider == "openai":
            return ["comfy", "comfy_local"]
        if self.policy == "cost_first":
            return ["comfy_api", "comfy"]
        return ["comfy", "comfy_api"]

    async def generate_image(self, *, positive: str, negative: str = "", width: int = 1024,
                             height: int = 1024, seed: int | None = None, out_path, tag: str = "",
                             mock_text: str = "") -> dict:
        errors = []
        primary = self.connectors.get("comfy")
        if primary is None:
            raise RuntimeError("没有生图连接器")
        attempts = self._image_order()
        tried = set()
        for name in attempts:
            if name in tried:
                continue
            tried.add(name)
            try:
                if name == "comfy_api":
                    api = getattr(primary, "generate_image_api", None)
                    if api is None:
                        continue
                    return await api(positive=positive, negative=negative, width=width,
                                     height=height, seed=seed, out_path=out_path)
                return await primary.txt2img(positive=positive, negative=negative, width=width,
                                             height=height, seed=seed, out_path=out_path, tag=tag)
            except Exception as e:
                errors.append(f"{name}: {type(e).__name__}: {e}")
        raise RuntimeError("所有生图实现都失败 → " + " | ".join(errors[:3]))
