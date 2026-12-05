"""事件总线：把任务运行时的每一个动作实时推给前端大屏。

设计要点：
- 生产者是同步代码（节点日志、引擎状态变更），所以 publish 用 put_nowait，绝不阻塞任务
- 每个 WebSocket 连接一个队列，满了就丢最旧的，慢客户端不会把底座拖死
- 只做「推送」，不做任何调度决策，前端挂了不影响任务
"""
from __future__ import annotations

import asyncio
import time
from typing import Any


class EventBus:
    def __init__(self, queue_size: int = 300):
        self._subs: set[asyncio.Queue] = set()
        self._queue_size = queue_size

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._queue_size)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    def publish(self, payload: dict[str, Any]) -> None:
        payload.setdefault("ts", round(time.time(), 3))
        for q in list(self._subs):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                # 丢掉最旧的一条，保证新事件能进去
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass
