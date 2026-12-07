"""进程内事件总线。

检测任务跑在后台线程里，而 WebSocket 连接在事件循环里。
两者不能直接共享 `asyncio.Queue`——后台线程往队列里 put 必须通过
`loop.call_soon_threadsafe`，否则会出现"队列里有数据但协程永远不被唤醒"。

设计取舍：

- **进程内**，不依赖 Redis。方案 A 明确要求单进程部署（ultralytics 的
  `predict` 非线程安全，多 worker 会出诡异结果），所以进程内总线够用。
  将来要上多进程（方案 C），把 `publish` 换成 Redis Pub/Sub 即可，
  上层的订阅/发布接口不用动。
- **有界队列 + 丢旧帧**：慢客户端不能把后台线程拖死。
  实时告警场景里"漏一帧旧消息"比"整条流水线卡住"划算得多。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import defaultdict

logger = logging.getLogger(__name__)

# 订阅者队列满了就丢最旧的：保证后台线程永不阻塞
def _put_drop_old(q: asyncio.Queue, message: dict) -> None:
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:  # pragma: no cover - 极小概率竞态
            pass
    try:
        q.put_nowait(message)
    except asyncio.QueueFull:  # pragma: no cover
        pass


class EventBus:
    """按 task_id 广播进度事件。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[int, list[asyncio.Queue]] = defaultdict(list)
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """在 FastAPI lifespan 里登记当前事件循环。"""
        self._loop = loop

    async def subscribe(self, task_id: int, maxsize: int = 256) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        with self._lock:
            self._subs[task_id].append(q)
        return q

    def unsubscribe(self, task_id: int, q: asyncio.Queue) -> None:
        with self._lock:
            subs = self._subs.get(task_id)
            if not subs:
                return
            if q in subs:
                subs.remove(q)
            if not subs:
                self._subs.pop(task_id, None)

    def publish(self, task_id: int, message: dict) -> None:
        """线程安全：可以被后台线程调用。"""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with self._lock:
            subs = list(self._subs.get(task_id, ()))
        if not subs:
            return
        for q in subs:
            try:
                loop.call_soon_threadsafe(_put_drop_old, q, message)
            except RuntimeError:  # 循环已关闭
                return

    def subscriber_count(self, task_id: int) -> int:
        with self._lock:
            return len(self._subs.get(task_id, ()))


bus = EventBus()
