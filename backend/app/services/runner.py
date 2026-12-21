"""后台任务执行器。

方案 A 的第一刀：**POST /detect-tasks 不再同步跑完整条流水线**，
把任务丢进线程池后立刻返回，前端随后通过轮询或 WebSocket 拿结果。

为什么是线程池而不是 Celery/队列？

- 单机、单卡、三人团队，引入 broker 只会增加部署负担；
- 任务本身是 IO（解码、DB）与 GPU 混合，线程足够；
- 方案 C 才需要真正的队列与多进程。

**为什么 `max_workers` 默认 1？**

ultralytics 的 `predict` 不是线程安全的，而 `get_detector()` 是进程级
缓存（同一模型实例被反复复用）。两个线程同时推理会得到错乱的框。
要并发就必须多进程（每个进程一份权重 + 独立 CUDA context），
所以这里刻意串行，把并发留给后续的方案 C。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from app.core.config import settings

logger = logging.getLogger(__name__)

_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()

# 正在跑（或已提交）的任务 id。启动恢复和手动重试可能对同一任务重复 submit，
# 没有这个集合的话同一条任务会被执行两次（第二次会撞 frame_results 唯一约束）。
_active: set[int] = set()
_cancel_events: dict[int, threading.Event] = {}
_active_lock = threading.Lock()


def _get_pool() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(
                max_workers=max(1, settings.detect_workers),
                thread_name_prefix="detect",
            )
        return _pool


def submit(task_id: int) -> bool:
    """把任务提交到后台线程，立刻返回。已在执行/已提交的返回 False。"""
    event = threading.Event()
    with _active_lock:
        if task_id in _active:
            return False
        _active.add(task_id)
        _cancel_events[task_id] = event
    try:
        _get_pool().submit(_run, task_id, event)
    except Exception:
        with _active_lock:
            _active.discard(task_id)
            _cancel_events.pop(task_id, None)
        raise
    return True


def cancel(task_id: int) -> bool:
    """请求取消排队/执行中的任务；返回是否找到活动任务。"""
    with _active_lock:
        event = _cancel_events.get(task_id)
        if event is None:
            return False
        event.set()
        return True


def _run(task_id: int, cancel_event: threading.Event) -> None:
    # 延迟导入：避免 api → runner → pipeline 的循环依赖，也让导入期不碰 DB
    from app.db.session import SessionLocal
    from app.services.pipeline import run_task

    db = SessionLocal()
    try:
        run_task(
            db,
            task_id,
            cancel_event=cancel_event,
            timeout_s=float(settings.task_timeout_s),
        )
    except Exception:  # noqa: BLE001
        # run_task 内部已经把失败写进 task.status / error_message 并发了事件，
        # 这里只兜底日志，绝不能让异常吞掉线程池的 worker。
        logger.exception("检测任务 %s 异常退出", task_id)
    finally:
        db.close()
        with _active_lock:
            _active.discard(task_id)
            _cancel_events.pop(task_id, None)


def shutdown(wait: bool = False) -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.shutdown(wait=wait, cancel_futures=True)
            _pool = None
