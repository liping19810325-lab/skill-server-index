"""Sink 连接器：把成品推给客户的业务系统（漫流导演台、WMS、OA、飞书等）。

默认收一份标准 payload：
    {run_id, tenant_id, pack_id, prompt, artifacts:[{kind,name,path,meta}], summary}
业务侧想怎么落库由对方决定，底座不关心。
"""
from __future__ import annotations

from typing import Any

import httpx

from .base import BaseConnector


class SinkClient(BaseConnector):
    name = "sink"

    def __init__(self, cfg, *, mock: bool = False, pool=None):
        super().__init__(cfg, mock=mock, pool=pool)
        self._client = httpx.AsyncClient(timeout=float(cfg.timeout or 120))

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.base_url) and not self.mock

    async def push(self, payload: dict[str, Any]) -> dict:
        if not self.enabled:
            return {"ok": True, "mode": "local-only"}
        async with self.pool.acquire("net") if self.pool else _null():
            r = await self._client.post(self.cfg.base_url, json=payload)
        r.raise_for_status()
        try:
            return r.json()
        except Exception:
            return {"ok": True, "status_code": r.status_code}


class _null:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False
