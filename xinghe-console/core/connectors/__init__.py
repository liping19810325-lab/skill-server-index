"""连接器工厂：一个 RunContext 一套连接器，租户配置各自独立。"""
from __future__ import annotations

from pathlib import Path

from ..config import Config, ConnectorCfg, deep_merge
from .comfy import ComfyClient
from .http_sink import SinkClient
from .llm import LLMClient
from .tts import TTSClient


def build_connectors(cfg: Config, tenant_id: str, pool=None, overrides: dict | None = None) -> dict:
    """按租户构建连接器；overrides 为该租户在 SQLite 里保存的私密配置。"""
    mock = cfg.app.mock
    ov = overrides or {}

    def conn(name: str) -> ConnectorCfg:
        base = cfg.connector(tenant_id, name)          # 全局 + yaml 租户覆盖
        custom = ov.get(name)                           # 用户自己填的（含 key）
        if custom:
            merged = deep_merge(base.model_dump(), custom)
            return ConnectorCfg(**merged)
        return base

    return {
        "llm": LLMClient(conn("llm"), mock=mock, pool=pool),
        "comfy": ComfyClient(conn("comfy"), mock=mock, pool=pool, root=cfg.root),
        "tts": TTSClient(conn("tts"), mock=mock, pool=pool),
        "sink": SinkClient(conn("sink"), mock=mock, pool=pool),
    }


async def close_connectors(connectors: dict) -> None:
    for c in connectors.values():
        try:
            await c.close()
        except Exception:
            pass
