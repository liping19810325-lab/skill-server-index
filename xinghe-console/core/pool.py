"""资源池：控制 GPU / CPU / 网络并发。

作用很直接 —— 一张 12G 卡同时跑 ComfyUI 生图和 8B 模型推理必爆显存，
所以所有重任务必须先拿池子里的名额。池子大小写在 config 里，按客户机器调。

注意：同一个任务内部可重入。节点已经占了 gpu，节点里再调 LLM/ComfyUI 时
不会二次申请同一个池子 —— 否则真机模式第一步就自锁（mock 模式因为不占池子看不出来）。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import AsyncIterator

# 当前任务已持有的池子，ContextVar 保证不同任务互不串
_held: ContextVar[frozenset[str]] = ContextVar("xinghe_pool_held", default=frozenset())

# 进程级共享给 ContextVar 用（RunContext 建协程时继承）
_hold_state: ContextVar[frozenset[str]] = _held


class ResourcePools:
    def __init__(self, sizes: dict[str, int]):
        self._sizes = {k: max(1, int(v)) for k, v in (sizes or {}).items()}
        self._sems: dict[str, asyncio.Semaphore] = {}
        self._waiting: dict[str, int] = {}

    def _sem(self, name: str) -> asyncio.Semaphore | None:
        if name not in self._sizes:
            return None
        if name not in self._sems:
            self._sems[name] = asyncio.Semaphore(self._sizes[name])
        return self._sems[name]

    @asynccontextmanager
    async def acquire(self, name: str) -> AsyncIterator[None]:
        held = _hold_state.get()
        if name in held:  # 可重入：本级任务已经攥着这个池子
            yield
            return
        sem = self._sem(name)
        if sem is None:
            yield
            return
        self._waiting[name] = self._waiting.get(name, 0) + 1
        try:
            async with sem:
                self._waiting[name] -= 1
                token = _hold_state.set(held | {name})
                try:
                    yield
                finally:
                    _hold_state.reset(token)
        finally:
            if self._waiting.get(name, 0) > 0:
                pass

    def snapshot(self) -> dict:
        return {
            "sizes": self._sizes,
            "in_use": {k: self._sizes[k] - s._value for k, s in self._sems.items()},
            "waiting": dict(self._waiting),
        }

    def resize(self, sizes: dict[str, int]) -> dict:
        """面板上调并发：立刻换新名额，已占用的算进新配额里。"""
        in_use = {k: self._sizes.get(k, 0) - s._value for k, s in self._sems.items()}
        self._sizes = {k: max(1, int(v)) for k, v in (sizes or {}).items()}
        for k in list(self._sems):
            if k not in self._sizes:
                del self._sems[k]
                continue
            used = max(0, in_use.get(k, 0))
            self._sems[k] = asyncio.Semaphore(max(1, self._sizes[k] - used))
        return self.snapshot()
