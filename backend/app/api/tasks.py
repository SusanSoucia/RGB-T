"""检测任务（docs/api.md §7）。

**方案 A：异步执行。** POST 只做参数校验 + 建任务 + 提交后台线程，
立刻返回 `status=pending`；前端随后用 WebSocket（推荐）或轮询拿结果。

历史说明：MVP 阶段这里是同步的（POST 返回时任务已经跑完），好处是前端简单，
坏处是长视频直接撞 60 秒超时。改成异步后接口形状没变，只是状态从终态变成了 pending。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import FileResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import current_user, get_db, owned_or_admin
from app.core.errors import ApiError, not_found
from app.models import (
    Alert,
    Detection,
    DetectTask,
    FrameResult,
    Media,
    MediaStatus,
    Region,
    User,
)
from app.models.enums import DetectionMode, MediaType, RequestMode, TaskStatus
from app.schemas import DetectionOut, FrameOut, Page, TaskBulkDelete, TaskCreate, TaskOut
from app.services.frames import frame_image_path
from app.services.render import boxes_from_detections, export_annotated
from app.services.runner import cancel as cancel_job
from app.services.runner import submit
from app.services.selector import validate_manual_mode
from app.services.storage import purge_media_files, purge_task_files
from app.services.task_reset import reset_for_rerun

router = APIRouter(prefix="/detect-tasks", tags=["detect"])


def _get_task(db: Session, task_id: int, user: User) -> DetectTask:
    task = db.get(DetectTask, task_id)
    if task is None:
        raise not_found("检测任务")
    owned_or_admin(user, task.owner_id)
    return task


@router.post("", response_model=TaskOut, status_code=202, summary="发起检测")
def create_task(
    payload: TaskCreate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> TaskOut:
    media = db.get(Media, payload.media_id)
    if media is None:
        raise not_found("媒体")
    owned_or_admin(user, media.owner_id)

    if media.status != MediaStatus.ready:
        raise ApiError(
            "MEDIA_UNSUPPORTED_FORMAT",
            f"媒体状态为 {media.status.value}，无法检测（{media.error_message or '未就绪'}）",
            422,
        )

    # 同一媒体不允许并发跑两条任务：单卡是串行执行，重复提交只会让两条都变慢，
    # 而且 25fps 下同一个视频会被写两遍告警。这里直接拒绝，前端提示"正在检测中"。
    running = db.scalar(
        select(DetectTask)
        .where(
            DetectTask.media_id == media.id,
            DetectTask.status.in_([TaskStatus.pending, TaskStatus.running]),
        )
        .limit(1)
    )
    if running is not None:
        raise ApiError(
            "TASK_ALREADY_RUNNING",
            f"该媒体已有检测任务（#{running.id}）在运行，请等待完成后再试",
            409,
            {"task_id": running.id},
        )

    # 手动模式的输入校验必须留在**入队之前**：否则"请求红外但没红外通道"会
    # 变成一个异步失败的 task，接口契约从 422 退化成 201+failed，前端不好处理。
    if payload.requested_mode != RequestMode.auto:
        validate_manual_mode(
            DetectionMode(payload.requested_mode.value),
            has_rgb=bool(media.stored_path),
            has_ir=bool(media.has_ir and media.ir_stored_path),
        )

    task = DetectTask(
        owner_id=user.id,
        media_id=media.id,
        requested_mode=payload.requested_mode,
        status=TaskStatus.pending,
        queued_at=datetime.now(timezone.utc),
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    # 提交后台线程后立刻返回；任务状态由 worker 回写，前端通过 WS/轮询拿结果
    submit(task.id)
    return TaskOut.model_validate(task)


@router.get("", response_model=Page[TaskOut], summary="我的检测任务（支持筛选/分页）")
def list_tasks(
    media_id: int | None = Query(None, description="只看某个媒体"),
    status: TaskStatus | None = Query(None, description="按状态筛选"),
    requested_mode: RequestMode | None = Query(None, description="按请求模式筛选"),
    q: str | None = Query(None, max_length=100, description="媒体文件名关键字"),
    created_from: datetime | None = Query(None, description="创建时间 >=（ISO8601）"),
    created_to: datetime | None = Query(None, description="创建时间 <=（ISO8601）"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Page[TaskOut]:
    stmt = select(DetectTask)
    if user.role.value != "admin":
        stmt = stmt.where(DetectTask.owner_id == user.id)
    if media_id is not None:
        stmt = stmt.where(DetectTask.media_id == media_id)
    if status is not None:
        stmt = stmt.where(DetectTask.status == status)
    if requested_mode is not None:
        stmt = stmt.where(DetectTask.requested_mode == requested_mode)
    if created_from is not None:
        stmt = stmt.where(DetectTask.created_at >= created_from)
    if created_to is not None:
        stmt = stmt.where(DetectTask.created_at <= created_to)
    if q:
        stmt = stmt.join(Media, DetectTask.media_id == Media.id).where(
            Media.original_name.ilike(f"%{q.strip()}%")
        )

    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = db.scalars(
        stmt.order_by(DetectTask.id.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return Page[TaskOut](
        items=[TaskOut.model_validate(r) for r in rows],
        total=total, page=page, page_size=page_size,
    )


@router.get("/{task_id}", response_model=TaskOut, summary="任务详情")
def get_task(
    task_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> TaskOut:
    return TaskOut.model_validate(_get_task(db, task_id, user))


def _delete_tasks(
    db: Session, tasks: list[DetectTask], *, delete_media: bool
) -> int:
    """删除任务及其结果行；`delete_media=True` 时连磁盘文件一起清掉。

    为什么不用 ORM `db.delete(task)`：
    一条任务可能有上百帧、上千个检测框，ORM 会先把它们全查出来再逐条删；
    这里直接用批量 DELETE，快一个数量级。
    """
    if not tasks:
        return 0
    ids = [t.id for t in tasks]
    media_ids = {t.media_id for t in tasks}

    db.execute(delete(Alert).where(Alert.task_id.in_(ids)))
    db.execute(delete(Detection).where(Detection.task_id.in_(ids)))
    db.execute(delete(FrameResult).where(FrameResult.task_id.in_(ids)))
    db.execute(delete(DetectTask).where(DetectTask.id.in_(ids)))

    for tid in ids:
        purge_task_files(tid)

    if delete_media:
        for mid in media_ids:
            # 同一媒体上还有别的任务就不删媒体，避免误删
            remain = db.scalar(
                select(func.count()).select_from(DetectTask).where(DetectTask.media_id == mid)
            )
            if remain:
                continue
            media = db.get(Media, mid)
            if media is None:
                continue
            # 外键 ON DELETE CASCADE 会连带删掉 regions / alerts
            db.execute(delete(Media).where(Media.id == mid))
            purge_media_files(mid, media.stored_path, media.ir_stored_path)

    db.commit()
    return len(ids)


@router.delete("/{task_id}", status_code=204, response_class=Response, summary="删除检测任务")
def delete_task(
    task_id: int,
    delete_media: bool = Query(
        False,
        description="同时删除所属媒体（视频 + 抽帧图，不可恢复）。仅当该媒体没有其它任务时生效",
    ),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    task = _get_task(db, task_id, user)
    if task.status in (TaskStatus.pending, TaskStatus.running):
        raise ApiError(
            "TASK_RUNNING_CANNOT_DELETE",
            "任务正在执行，等它结束再删（否则会边写边删）",
            409,
        )
    _delete_tasks(db, [task], delete_media=delete_media)
    return Response(status_code=204)


@router.post("/{task_id}/retry", response_model=TaskOut, status_code=202, summary="重新执行任务")
def retry_task(
    task_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> TaskOut:
    """失败/超时/中断的任务重跑一次；也用于把卡住的 pending 任务重新拉起来。

    - 先清掉上一次的结果（`frame_results` 有 (task_id, frame_index) 唯一约束，
      不清会撞唯一键）
    - 然后把任务重置为 pending 并提交线程池，立刻返回 202
    """
    task = _get_task(db, task_id, user)
    if task.status in (TaskStatus.pending, TaskStatus.running):
        raise ApiError(
            "TASK_ALREADY_RUNNING",
            "任务正在排队或执行中，不需要重试",
            409,
            {"task_id": task.id},
        )
    if db.get(Media, task.media_id) is None:
        raise not_found("媒体")

    reset_for_rerun(db, task)
    db.commit()
    db.refresh(task)

    if not submit(task.id):  # 并发时被别人抢先提交了
        raise ApiError("TASK_ALREADY_RUNNING", "任务已在执行中", 409)
    return TaskOut.model_validate(task)


@router.post("/{task_id}/cancel", response_model=TaskOut, summary="取消排队或执行中的任务")
def cancel_task(
    task_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> TaskOut:
    """协作式取消：执行中的任务在下一帧前停下，保留已处理结果。"""
    task = _get_task(db, task_id, user)
    if task.status not in (TaskStatus.pending, TaskStatus.running):
        raise ApiError(
            "TASK_NOT_RUNNING",
            "任务不在排队或执行中，无法取消",
            409,
            {"task_id": task.id, "status": task.status.value},
        )
    if not cancel_job(task.id):
        # pending 但尚未被线程池接手（例如启动恢复前的任务）
        task.status = TaskStatus.cancelled
        task.error_message = "用户取消"
        task.finished_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(task)
    return TaskOut.model_validate(task)


@router.post("/bulk-delete", summary="批量删除检测任务")
def bulk_delete(
    payload: TaskBulkDelete,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """返回 {deleted, skipped, missing}，前端据此提示"哪些没删成、为什么"。"""
    tasks = list(
        db.scalars(select(DetectTask).where(DetectTask.id.in_(payload.ids))).all()
    )
    allowed: list[DetectTask] = []
    skipped: list[dict] = []
    for task in tasks:
        if user.role.value != "admin" and task.owner_id != user.id:
            skipped.append({"id": task.id, "reason": "无权删除别人的任务"})
            continue
        if task.status in (TaskStatus.pending, TaskStatus.running):
            skipped.append({"id": task.id, "reason": "任务正在执行"})
            continue
        allowed.append(task)

    deleted = _delete_tasks(db, allowed, delete_media=payload.delete_media)
    missing = sorted(set(payload.ids) - {t.id for t in tasks})
    return {
        "deleted": deleted,
        "skipped": skipped,
        "missing": missing,
        "delete_media": payload.delete_media,
    }


@router.get("/{task_id}/frames", response_model=list[FrameOut], summary="帧级结果（时间轴）")
def get_task_frames(
    task_id: int,
    intrusion_only: bool = Query(False, description="只看有侵入的帧"),
    with_target: bool = Query(False, description="只看检出了目标的帧"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[FrameOut]:
    task = _get_task(db, task_id, user)
    stmt = select(FrameResult).where(FrameResult.task_id == task.id)
    if intrusion_only:
        stmt = stmt.where(FrameResult.intrusion_count > 0)
    if with_target:
        stmt = stmt.where(FrameResult.target_count > 0)
    rows = db.scalars(stmt.order_by(FrameResult.frame_index)).all()

    out: list[FrameOut] = []
    for r in rows:
        item = FrameOut.model_validate(r)
        item.has_image = frame_image_path(task.media_id, r.frame_index).exists()
        out.append(item)
    return out


@router.get(
    "/{task_id}/detections",
    response_model=list[DetectionOut],
    summary="某一帧的检测框",
)
def get_task_detections(
    task_id: int,
    frame_index: int | None = Query(None, description="不传则返回全部"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[DetectionOut]:
    task = _get_task(db, task_id, user)
    stmt = select(Detection).where(Detection.task_id == task.id)
    if frame_index is not None:
        stmt = stmt.where(Detection.frame_index == frame_index)
    rows = db.scalars(stmt.order_by(Detection.frame_index, Detection.id)).all()
    return [DetectionOut.model_validate(r) for r in rows]


@router.get("/{task_id}/render", summary="导出标注视频（区域轮廓 + 检测框）")
def render_task(
    task_id: int,
    refresh: bool = Query(False, description="true 则忽略缓存重新渲染"),
    fmt: str = Query("auto", alias="format", pattern="^(auto|mp4|webm)$",
                     description="auto=有 ffmpeg 就给 MP4，否则退回 WebM"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    """把警戒区域轮廓和检测框烧进画面，输出可下载的视频。

    - **每一帧都画区域轮廓**，方便一眼看出重点区域；
    - 检测框只在「已处理帧」上更新（抽帧步长 >1 时沿用最近一个已处理帧）；
    - 默认输出 **H.264 MP4**（靠系统 ffmpeg 转码），PPT/手机/浏览器都能放；
      没有 ffmpeg 时自动退回 **WebM(VP8)**；
    - 结果缓存在 `settings.render_dir`，加 `?refresh=true` 强制重渲染。
    """
    task = _get_task(db, task_id, user)
    media = db.get(Media, task.media_id)
    if media is None:
        raise not_found("媒体")

    if media.media_type != MediaType.video:
        raise ApiError("MEDIA_UNSUPPORTED_FORMAT", "该任务是静态图片，没有可导出的视频", 422)

    src = Path(settings.upload_dir) / media.stored_path
    if not src.exists():
        raise not_found("源视频")

    out_dir = Path(settings.render_dir)
    stem = f"task_{task.id}"
    prefer_mp4 = fmt != "webm"

    # 命中缓存直接返回，避免每次下载都重渲染
    if not refresh:
        cached = out_dir / (f"{stem}.mp4" if prefer_mp4 else f"{stem}.webm")
        if cached.exists():
            mime = "video/mp4" if cached.suffix == ".mp4" else "video/webm"
            return FileResponse(cached, media_type=mime, filename=cached.name)

    regions = [
        {"name": r.name, "points": r.points}
        for r in db.scalars(
            select(Region).where(Region.media_id == media.id, Region.is_active.is_(True))
        )
    ]

    dets = db.scalars(select(Detection).where(Detection.task_id == task.id)).all()
    det_dicts = [
        {"frame_index": d.frame_index, "x1": d.x1, "y1": d.y1,
         "x2": d.x2, "y2": d.y2, "score": d.score}
        for d in dets
    ]
    boxes_by_frame = boxes_from_detections(det_dicts, regions)

    result = export_annotated(
        src_path=src,
        out_dir=out_dir,
        stem=stem,
        regions=regions,
        boxes_by_frame=boxes_by_frame,
        prefer_mp4=prefer_mp4,
    )
    if result is None:
        raise ApiError("INFERENCE_FAILED", "标注视频渲染失败", 500)

    path, mime = result
    return FileResponse(path, media_type=mime, filename=f"{stem}_annotated{path.suffix}")
