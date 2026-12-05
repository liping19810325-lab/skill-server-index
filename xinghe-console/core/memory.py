"""轻量记忆：把审核决定、成功提示词、失败教训沉淀下来，供下次规划复用。

scope: user / project / run；key 支持前缀查询。 value 是 JSON。
"""
from __future__ import annotations

import json
import time
from typing import Any


class Memory:
    def __init__(self, store):
        self.store = store

    def remember(self, scope: str, key: str, value: Any, *, confidence: float = 1.0) -> None:
        self.store.memory_put(scope, key, json.dumps(value, ensure_ascii=False, default=str), confidence)

    def recall(self, scope: str = "", prefix: str = "", limit: int = 20) -> list[dict]:
        rows = self.store.memory_list(scope, prefix, limit)
        for r in rows:
            try:
                r["value"] = json.loads(r.get("value") or "null")
            except Exception:
                pass
        return rows

    def forget(self, scope: str, key: str) -> None:
        self.store.memory_delete(scope, key)
