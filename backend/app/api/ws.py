"""WebSocket：实时推送检测进度与逐帧结果（方案 A）。

前端在发起检测后连上 `/api/ws/tasks/{task_id}?token=<jwt>`，
随后会依次收到：

    {"type":"started", "total":N, "mode":"rgb", "reason":"..."}
    {"type":"frame", "frame_index":123, "boxes":[...], "processed":1, "total":N}
    {"type":"done", "status":"succeeded", "elapsed_ms":...}
    {"type":"error", "code":"...", "message":"..."}

为什么要 token 走 query 而不是 Header：
浏览器的 WebSocket API **不允许自定义请求头**，只能用 URL 参数或子协议。
token 会出现在访问日志里，所以这里只校验、不落库；正式部署建议改成
短期一次性 ticket（`/api/ws-ticket` 签发，30 秒过期），README 里已记为待办。

连接建立时会先发一条"当前状态快照"：任务已经结束（用户刷新页面/断线重连）
也能立刻拿到终态，而不是一直等一个永远不会再来的事件。
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.core.config import settings
from app.core.security import decode_access_token
from app.db.session import SessionLocal
from app.models import DetectTask, Media, TaskStatus, User
from app.models.enums import UserRole
from app.services.events import bus
from app.services.frames import expected_samples

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ws"])


def _authorize(task_id: int, token: str) -> tuple[int, str] | None:
    """返回 (user_id, task_status)，鉴权失败返回 None。

    这里用同步 Session 是刻意的：WebSocket 握手只有一次，查询量极小，
    不值得为此引入 async ORM。
    """
    payload = decode_access_token(token or "")
    if not payload or not payload.get("sub"):
        return None

    db = SessionLocal()
    try:
        user = db.get(User, int(payload["sub"]))
        if user is None or not user.is_active:
            return None
        task = db.get(DetectTask, task_id)
        if task is None:
            return None
        if user.role != UserRole.admin and task.owner_id != user.id:
            return None
        return task.id, (task.status.value if task.status else TaskStatus.pending.value)
    except Exception:  # noqa: BLE001
        logger.exception("WebSocket 鉴权失败 task=%s", task_id)
        return None
    finally:
        db.close()


def _snapshot(task_id: int) -> dict:
    """给刚连上的客户端一条当前状态，避免"错过的消息永远补不回来"。"""
    db = SessionLocal()
    try:
        task = db.get(DetectTask, task_id)
        if task is None:
            return {"type": "error", "task_id": task_id, "code": "TASK_NOT_FOUND",
                    "message": "任务不存在"}
        status = task.status.value if task.status else "pending"
        if status == TaskStatus.succeeded.value:
            return {"type": "done", "task_id": task_id, "status": status,
                    "frames": task.frames_processed, "elapsed_ms": task.elapsed_ms,
                    "inference_ms_total": task.inference_ms_total}
        if status == TaskStatus.failed.value:
            return {"type": "error", "task_id": task_id, "code": "TASK_FAILED",
                    "message": task.error_message or "任务失败"}

        # 还没结束：把"模式/原因/总量/已处理"一起给出去。
        # 很多情况下客户端是在任务 already running 之后才连上来的（比如刷新页面），
        # 如果只发一条 progress，前端就永远不知道这一趟用的什么模式、一共多少帧。
        media = db.get(Media, task.media_id)
        total = None
        if media is not None and media.media_type.value == "video":
            total = expected_samples(
                media.total_frames, media.frame_stride or 1, settings.max_process_frames
            )

        payload = {
            "task_id": task_id,
            "status": status,
            "processed": task.frames_processed,
            "total": total,
        }
        if task.actual_mode is not None:
            payload.update({
                "type": "started",
                "mode": task.actual_mode.value,
                "reason": task.decision_reason,
                "ref_modality": task.ref_modality.value if task.ref_modality else "rgb",
            })
        else:
            payload["type"] = "progress"
        return payload
    finally:
        db.close()


@router.websocket("/ws/tasks/{task_id}")
async def stream_task(websocket: WebSocket, task_id: int, token: str = Query("")) -> None:
    auth = _authorize(task_id, token)
    if auth is None:
        # 1008 = policy violation，比直接 close 更利于前端区分"鉴权失败"
        await websocket.close(code=1008)
        return

    await websocket.accept()
    q = await bus.subscribe(task_id, maxsize=settings.ws_backlog)
    try:
        await websocket.send_json(_snapshot(task_id))
        while True:
            try:
                message = await asyncio.wait_for(q.get(), timeout=settings.ws_idle_timeout_s)
            except asyncio.TimeoutError:
                # 长时间没消息：发心跳，顺便检测客户端是否还活着
                await websocket.send_json({"type": "ping", "task_id": task_id})
                continue
            await websocket.send_json(message)
            if message.get("type") in ("done", "error"):
                break
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        logger.exception("WebSocket 推送异常 task=%s", task_id)
    finally:
        bus.unsubscribe(task_id, q)
        try:
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass
