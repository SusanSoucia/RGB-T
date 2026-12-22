"""检测管线编排（方案 A：流式执行）。

一条任务跑完的完整链路：

    读帧 → 自适应选模态（或校验手动模式）→ 逐帧检测
         → 落框（detections）→ 侵入判定 → 告警归并（alerts）
         → 帧级汇总（frame_results）→ 回填任务状态与耗时

与改造前的区别（方案 A）：

1. **不再 `list(iter_frame_pairs(...))`**：边解码边处理，首帧结果立刻就能出，
   长视频不会再"先解码完再开始检测"。
2. **批量落库**：每 `db_flush_every` 帧 flush 一次、每 `db_commit_every` 帧
   commit 一次，而不是每帧 flush。GPU 推理很快时，DB 才是瓶颈。
3. **逐帧推送**：每处理完一帧就往事件总线发一条消息，WebSocket 订阅者
   实时拿到框，前端不用等任务结束。
4. **告警归并加了内存缓存**：同一区域在归并窗口内不再每帧查库。

设计约束保持不变：
- 这里**不碰 HTTP**，只依赖 Session 和 services，可被脚本/测试直接调用；
- 检测能力通过 `get_detector()` 注入，换成真模型时本文件不用改；
- 时间口径：`elapsed_ms = finished_at - queued_at`（端到端），
  `inference_ms_total` 只统计模型推理那部分。
"""

from __future__ import annotations

import itertools
import json
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import ApiError
from app.models import (
    Alert,
    AlertStatus,
    Detection,
    DetectTask,
    FrameResult,
    Media,
    ReferenceModality,
    Region,
    TaskStatus,
)
from app.models.enums import DetectionMode, RequestMode
from app.services.detector import Box, get_detector
from app.services.fusion import FusionConfig, fuse_boxes
from app.services.tracker import SimpleTracker
from app.services.events import bus
from app.services.frame_state import build_frame_state
from app.services.frames import expected_samples, iter_frame_pairs, save_frame_image
from app.services.imaging import ImageStats
from app.services.intrusion import bbox_center, region_contains
from app.services.selector import (
    decide_mode,
    evaluate_segment,
    validate_manual_mode,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _abs(rel: str | None) -> Path | None:
    if not rel:
        return None
    return Path(settings.upload_dir) / rel


def _resolve_mode(
    task: DetectTask,
    *,
    has_rgb: bool,
    has_ir: bool,
    stats_rgb: ImageStats | None,
    stats_ir: ImageStats | None = None,
    sample_count: int = 1,
) -> tuple[DetectionMode, str, dict]:
    """手动模式只校验，自动模式才走选择器；返回 mode / reason / evidence。"""
    if task.requested_mode == RequestMode.auto:
        decision = decide_mode(
            has_rgb=has_rgb,
            has_ir=has_ir,
            stats_rgb=stats_rgb,
            stats_ir=stats_ir,
            sample_count=sample_count,
        )
        return decision.mode, decision.reason, decision.evidence

    mode = DetectionMode(task.requested_mode.value)
    validate_manual_mode(mode, has_rgb=has_rgb, has_ir=has_ir)
    evidence: dict = {
        "manual": True,
        "requested_mode": task.requested_mode.value,
        "sample_count": max(1, int(sample_count)),
    }
    if stats_rgb is not None:
        evidence["stats_rgb"] = stats_rgb.as_dict()
    if stats_ir is not None:
        evidence["stats_ir"] = stats_ir.as_dict()
    return mode, "用户手动指定模式", evidence


_MISSING = object()


def _upsert_alert(
    db: Session,
    task: DetectTask,
    media: Media,
    region: Region,
    box: Box,
    detection: Detection,
    frame_index: int,
    ts_ms: int | None,
    snapshot_rel: str | None,
    now: datetime,
    cache: dict[int, tuple[Alert, float, float]],
) -> Alert | None:
    """告警归并（docs/api.md §8.1）。

    同一 (media, region) 上，时间窗内且位置相近的判定并入原告警，
    只累加 occurrence_count——避免视频 25fps 下告警刷屏。

    方案 A 的优化：本次运行内把"该区域最近的告警 + 它的中心点"缓存在内存里，
    命中窗口时直接内存比较，不再每帧 `select` 一次数据库。

    返回值：**只有新建告警时**返回对象（此时还没有 id，调用方 flush 后再回填
    detection_id）。归并路径返回 None——这也是"能批量 flush"的关键。
    """
    entry = cache.get(region.id, _MISSING)
    if entry is _MISSING:
        alert = db.scalar(
            select(Alert)
            .where(
                Alert.media_id == media.id,
                Alert.region_id == region.id,
                Alert.status == AlertStatus.unconfirmed,
            )
            .order_by(Alert.last_seen_at.desc())
            .limit(1)
        )
        cx, cy = box.center
        if alert is not None and alert.detection_id is not None:
            prev = db.get(Detection, alert.detection_id)
            if prev is not None:
                cx, cy = bbox_center(prev.x1, prev.y1, prev.x2, prev.y2)
        cache[region.id] = (alert, cx, cy)
        entry = cache[region.id]

    alert, prev_cx, prev_cy = entry
    cur_cx, cur_cy = box.center

    if alert is not None:
        delta_s = (now - alert.last_seen_at).total_seconds()
        same_place = (
            ((prev_cx - cur_cx) ** 2 + (prev_cy - cur_cy) ** 2) ** 0.5
            <= settings.alert_merge_distance
        )
        if delta_s <= settings.alert_merge_window_s and same_place:
            alert.occurrence_count += 1
            alert.last_seen_at = now
            alert.score_max = max(alert.score_max, box.score)
            if snapshot_rel and not alert.snapshot_path:
                alert.snapshot_path = snapshot_rel
            cache[region.id] = (alert, cur_cx, cur_cy)
            return None

    new_alert = Alert(
        owner_id=task.owner_id,
        task_id=task.id,
        media_id=media.id,
        region_id=region.id,
        # detection 还没 flush，拿不到 id；先留空，调用方 flush 后回填
        detection_id=None,
        frame_index=frame_index,
        frame_ts_ms=ts_ms,
        score_max=box.score,
        snapshot_path=snapshot_rel,
        status=AlertStatus.unconfirmed,
        first_seen_at=now,
        last_seen_at=now,
        occurrence_count=1,
    )
    db.add(new_alert)
    cache[region.id] = (new_alert, cur_cx, cur_cy)
    return new_alert


def _publish(task_id: int, message: dict) -> None:
    bus.publish(task_id, message)


def _fail(db: Session, task_id: int, message: str, code: str, t0: float) -> None:
    """失败收尾：先把会话恢复干净，再重新取对象，避免 rollback 后的过期属性。"""
    db.rollback()
    task = db.get(DetectTask, task_id)
    if task is None:  # pragma: no cover - 任务被并发删除
        return
    task.status = TaskStatus.failed
    task.error_message = message[:500]
    task.finished_at = _now()
    task.elapsed_ms = int((time.perf_counter() - t0) * 1000)
    db.commit()
    _publish(task_id, {
        "type": "error", "task_id": task_id, "code": code, "message": message,
    })


def run_task(
    db: Session,
    task_id: int,
    *,
    cancel_event=None,
    timeout_s: float = 0.0,
) -> None:
    """执行一条检测任务（后台线程入口）。

    失败不会抛给调用方（runner 会兜底），但会把状态、错误信息和事件都写好，
    前端据此能拿到明确的失败原因。
    ``cancel_event`` / ``timeout_s`` 提供协作式停止：每帧开始前检查，
    命中后保留已处理结果并把任务标记为 cancelled / timeout。
    """
    task = db.get(DetectTask, task_id)
    if task is None:  # pragma: no cover - 任务被删除
        return

    t0 = time.perf_counter()

    def should_stop() -> str | None:
        if cancel_event is not None and cancel_event.is_set():
            return "cancelled"
        if timeout_s and (time.perf_counter() - t0) >= timeout_s:
            return "timeout"
        return None

    task.status = TaskStatus.running
    task.started_at = _now()
    db.flush()
    _publish(task_id, {
        "type": "started", "task_id": task_id,
        "queued_at": task.queued_at.isoformat() if task.queued_at else None,
    })

    media = db.get(Media, task.media_id)
    if media is None:
        _fail(db, task_id, "媒体不存在或已被删除", "MEDIA_NOT_FOUND", t0)
        return

    try:
        _execute(db, task, media, t0, should_stop=should_stop)
    except ApiError as exc:
        _fail(db, task_id, exc.message, exc.code, t0)
    except Exception as exc:  # noqa: BLE001
        _fail(db, task_id, f"{type(exc).__name__}: {exc}", "INFERENCE_FAILED", t0)


def _execute(
    db: Session,
    task: DetectTask,
    media: Media,
    t0: float,
    *,
    should_stop: Callable[[], str | None] | None = None,
) -> None:
    rgb_path = _abs(media.stored_path)
    ir_path = _abs(media.ir_stored_path) if media.has_ir else None
    has_rgb = rgb_path is not None and rgb_path.exists()
    has_ir = ir_path is not None and ir_path.exists()
    is_video = media.media_type.value == "video"

    if not has_rgb and not has_ir:
        raise ApiError("MEDIA_NOT_FOUND", "媒体文件不存在或不可读", 422)

    stride = media.frame_stride or 1
    limit = settings.max_process_frames
    total_est = (
        expected_samples(media.total_frames, stride, limit) if is_video else 1
    )

    frames_iter = iter_frame_pairs(
        rgb_path if has_rgb else ir_path,
        ir_path,
        is_video=is_video,
        stride=stride,
        max_frames=limit,
    )

    # 自动选模态：视频取前 N 帧的中位统计，避免首帧黑屏/转场误判；
    # 图片只用唯一一帧。采样帧随后照常进入检测，不丢帧。
    sample_target = max(1, settings.selector_sample_frames) if is_video else 1
    samples = []
    while len(samples) < sample_target:
        fp = next(frames_iter, None)
        if fp is None:
            break
        samples.append(fp)
    if not samples:
        raise ApiError("MEDIA_UNSUPPORTED_FORMAT", "无法从该媒体中解出任何帧", 415)
    first = samples[0]

    stats_rgb = ImageStats.median(
        [ImageStats.from_bgr(fp.rgb) for fp in samples if fp.rgb is not None]
    )
    stats_ir = ImageStats.median(
        [ImageStats.from_bgr(fp.ir) for fp in samples if fp.ir is not None]
    )
    mode, reason, mode_evidence = _resolve_mode(
        task,
        has_rgb=has_rgb or (first.rgb is not None),
        has_ir=has_ir or (first.ir is not None),
        stats_rgb=stats_rgb,
        stats_ir=stats_ir,
        sample_count=len(samples),
    )
    task.actual_mode = mode
    task.decision_reason = reason
    try:
        task.decision_evidence = json.dumps(
            mode_evidence, ensure_ascii=False, sort_keys=True
        )
    except (TypeError, ValueError):
        task.decision_evidence = None
    task.ref_modality = (
        ReferenceModality.ir if mode == DetectionMode.ir else ReferenceModality.rgb
    )
    db.flush()

    det_rgb = get_detector("rgb")
    det_ir = get_detector("ir") if (has_ir or mode == DetectionMode.ir) else None

    regions = list(
        db.scalars(
            select(Region).where(
                Region.media_id == media.id, Region.is_active.is_(True)
            )
        )
    )

    _publish(task.id, {
        "type": "started", "task_id": task.id, "total": total_est,
        "mode": mode.value, "reason": reason, "ref_modality": task.ref_modality.value,
        "media_id": media.id, "is_video": is_video,
    })

    inference_ms_total = 0
    processed = 0
    ref_modality = task.ref_modality
    alert_cache: dict[int, tuple[Alert, float, float]] = {}
    tracker = SimpleTracker() if settings.tracking_enabled else None
    fusion_cfg = FusionConfig(
        min_iou=settings.fusion_min_iou,
        max_dist=settings.fusion_max_dist,
        max_size_ratio=settings.fusion_max_size_ratio,
        dist_weight=settings.fusion_dist_weight,
        score_mode=settings.fusion_score_mode,
        geometry=settings.fusion_geometry,
        boost=settings.fusion_boost,
        post_nms=settings.fusion_post_nms,
        output_conf=settings.default_confidence,
    )
    flush_every = max(1, settings.db_flush_every)
    commit_every = max(1, settings.db_commit_every)
    image_every = max(1, settings.frame_state_image_every)
    segment_frames = max(1, settings.selector_segment_frames)
    segment_states: list[dict] = []
    pending_mode = None
    pending_count = 0
    last_switch_frame = 0
    last_image_stats: tuple[ImageStats | None, ImageStats | None] = (None, None)
    last_image_source: int | None = None

    stop_reason: str | None = None
    for fp in itertools.chain(samples, frames_iter):
        # 协作式取消/超时：每帧开始前检查，保留已处理结果，不再启动新帧。
        if should_stop is not None:
            stop_reason = should_stop()
            if stop_reason:
                break
        # ---------- 检测：全图检测（ROI 已排除）----------
        t_inf = time.perf_counter()
        boxes: list[Box] = []
        rgb_raw_boxes: list[Box] = []
        ir_raw_boxes: list[Box] = []
        if mode == DetectionMode.rgb:
            if fp.rgb is not None:
                boxes = det_rgb.detect(fp.rgb, "rgb", fp.frame_index)
            boxes = [b for b in boxes if b.score >= settings.default_confidence]
            rgb_raw_boxes = boxes
        elif mode == DetectionMode.ir:
            if fp.ir is not None and det_ir is not None:
                boxes = det_ir.detect(fp.ir, "ir", fp.frame_index)
            boxes = [b for b in boxes if b.score >= settings.default_confidence]
            ir_raw_boxes = boxes
        else:  # fusion：两路各测一遍，再做弱对齐感知的结果级融合
            b_rgb = det_rgb.detect(fp.rgb, "rgb", fp.frame_index) if fp.rgb is not None else []
            b_ir = (
                det_ir.detect(fp.ir, "ir", fp.frame_index)
                if (fp.ir is not None and det_ir is not None)
                else []
            )
            rgb_raw_boxes = b_rgb
            ir_raw_boxes = b_ir
            boxes = fuse_boxes(b_rgb, b_ir, fusion_cfg)

        infer_ms = int((time.perf_counter() - t_inf) * 1000)
        inference_ms_total += infer_ms

        # 轨迹关联/预测：只给框打标记，不改变检测结果本身。
        # 默认关闭；关闭时 boxes 完全保持原样。
        if tracker is not None:
            boxes = tracker.update(boxes, fp.ts_ms, fp.frame_index)

        # 单张图片没有时间序列：tracker 第一帧永远是 tentative，若继续套用
        # “confirmed 才允许告警”，图片任务将永远无法告警。图片按高置信度
        # 一次性确认（>= track_high_score_confirm），低分仍保持 tentative。
        if not is_video:
            for i, b in enumerate(boxes, start=1):
                confident = b.score >= settings.track_high_score_confirm
                b.track_id = b.track_id or i
                b.track_state = "confirmed" if confident else "tentative"
                b.alert_allowed = confident
                b.track_score = round(
                    b.score if confident else b.score * settings.track_tentative_score_scale,
                    4,
                )

        # ---------- 参考图（仅告警快照/图片任务需要落盘）----------
        ref_img = fp.ir if mode == DetectionMode.ir else fp.rgb
        if ref_img is None:
            ref_img = fp.rgb if fp.rgb is not None else fp.ir

        # ---------- 落框 ----------
        det_rows: list[Detection] = []
        for b in boxes:
            row = Detection(
                task_id=task.id,
                frame_index=fp.frame_index,
                frame_ts_ms=fp.ts_ms,
                class_name=b.class_name,
                score=b.score,
                x1=b.x1, y1=b.y1, x2=b.x2, y2=b.y2,
                ref_modality=ref_modality,
                track_id=b.track_id,
                track_state=b.track_state,
                alert_allowed=b.alert_allowed,
            )
            db.add(row)
            det_rows.append(row)

        # ---------- 侵入判定 ----------
        hits: dict[int, tuple[Region, Box, Detection]] = {}
        if regions:
            for b, row in zip(boxes, det_rows):
                # 只有 confirmed 轨迹才允许进入告警；单帧 tentative / 静止热斑直接跳过。
                if not b.alert_allowed:
                    continue
                cx, cy = b.center
                for r in regions:
                    if region_contains(
                        r.points, cx, cy,
                        boundary_inclusive=settings.region_boundary_inclusive,
                    ):
                        key = r.id
                        if key not in hits or b.score > hits[key][1].score:
                            hits[key] = (r, b, row)
                        break

        # 视频播放使用 <video>，不需要逐帧 JPEG；只为告警帧（或图片任务 / 显式配置）
        # 保存快照。此前每帧 imwrite 约 11ms，是非推理开销里最大的一项。
        snapshot_rel = None
        if (not is_video) or hits or settings.save_all_frames:
            snapshot_rel = save_frame_image(media.id, fp.frame_index, ref_img)

        # 告警要引用 detection.id，但**只有新建告警**才需要；归并路径完全在内存里完成，
        # 所以绝大多数帧不再产生 flush，批量提交才真正生效。
        now = _now()
        frame_state = None
        if settings.frame_state_enabled:
            compute_image = (processed % image_every == 0) or (last_image_source is None)
            if compute_image:
                last_image_stats = (
                    ImageStats.from_bgr(fp.rgb) if fp.rgb is not None else None,
                    ImageStats.from_bgr(fp.ir) if fp.ir is not None else None,
                )
                last_image_source = fp.frame_index
            frame_state = build_frame_state(
                mode=mode,
                image_rgb=last_image_stats[0],
                image_ir=last_image_stats[1],
                output_boxes=boxes,
                rgb_raw_boxes=rgb_raw_boxes,
                ir_raw_boxes=ir_raw_boxes,
                hits=hits,
                frame_index=fp.frame_index,
                image_source_frame=last_image_source,
                image_reused=not compute_image,
                segment_index=processed // segment_frames,
            )
        new_alerts: list[tuple[Alert, Detection]] = []
        for r, b, row in hits.values():
            created = _upsert_alert(
                db, task, media, r, b, row,
                fp.frame_index, fp.ts_ms, snapshot_rel, now, alert_cache,
            )
            if created is not None:
                new_alerts.append((created, row))
        if new_alerts:
            db.flush()
            for alert_obj, det_row in new_alerts:
                alert_obj.detection_id = det_row.id

        # ---------- 帧级汇总 ----------
        db.add(
            FrameResult(
                task_id=task.id,
                frame_index=fp.frame_index,
                frame_ts_ms=fp.ts_ms,
                target_count=len(boxes),
                intrusion_count=len(hits),
                max_score=max((b.score for b in boxes), default=None),
                inference_ms=infer_ms,
                state=frame_state,
                snapshot_path=snapshot_rel,
            )
        )

        if (
            frame_state is not None
            and is_video
            and task.requested_mode == RequestMode.auto
        ):
            segment_states.append(frame_state)
        processed += 1
        task.frames_processed = processed

        # ---------- 分段反馈：只在段边界评估，带双阈值 + 滞回 + 最短保持 ----------
        if (
            is_video
            and task.requested_mode == RequestMode.auto
            and settings.frame_state_enabled
            and processed % segment_frames == 0
            and processed < total_est
        ):
            segment_index = processed // segment_frames - 1
            feedback = evaluate_segment(
                mode,
                segment_states=segment_states,
                has_rgb=has_rgb,
                has_ir=has_ir,
                pending_mode=pending_mode,
                pending_count=pending_count,
                frames_since_switch=processed - last_switch_frame,
                segment_index=segment_index,
            )
            if feedback["mode"] != mode:
                mode = feedback["mode"]
                task.actual_mode = mode
                ref_modality = (
                    ReferenceModality.ir
                    if mode == DetectionMode.ir
                    else ReferenceModality.rgb
                )
                task.ref_modality = ref_modality
                # 模式切换后旧轨迹的几何/来源假设不再成立，重置 tracker，避免误关联。
                tracker = SimpleTracker() if settings.tracking_enabled else None
                last_switch_frame = processed
                task.decision_reason = (
                    f"{task.decision_reason or ''}；{feedback['reason']}"
                )[:512]
            pending_mode = feedback["pending_mode"]
            pending_count = feedback["pending_count"]
            try:
                ev_current = (
                    json.loads(task.decision_evidence)
                    if task.decision_evidence
                    else {}
                )
            except (TypeError, ValueError):
                ev_current = {}
            ev_current.setdefault("segments", []).append(feedback["evidence"])
            task.decision_evidence = json.dumps(
                ev_current, ensure_ascii=False, sort_keys=True
            )
            db.flush()
            segment_states.clear()

        # ---------- 批量落库（不再每帧 flush）----------
        if processed % flush_every == 0:
            db.flush()
        if processed % commit_every == 0:
            db.commit()

        # ---------- 实时推送 ----------
        _publish(task.id, {
            "type": "frame",
            "task_id": task.id,
            "frame_index": fp.frame_index,
            "ts_ms": fp.ts_ms,
            "processed": processed,
            "total": total_est,
            "intrusion": bool(hits),
            "region_ids": list(hits.keys()),
            "inference_ms": infer_ms,
            "has_image": snapshot_rel is not None,
            "state": frame_state,
            "boxes": [
                {
                    "x1": b.x1, "y1": b.y1, "x2": b.x2, "y2": b.y2,
                    "score": b.score, "class_name": b.class_name,
                    "source_modality": b.source_modality,
                    "track_id": b.track_id,
                    "track_state": b.track_state,
                    "track_score": b.track_score,
                    "alert_allowed": b.alert_allowed,
                }
                for b in boxes
            ],
            "tracks": tracker.snapshot() if tracker is not None else [],
        })

    # ---------- 回填任务 ----------
    db.flush()
    task.frames_processed = processed
    task.inference_ms_total = inference_ms_total
    task.finished_at = _now()
    task.elapsed_ms = int((time.perf_counter() - t0) * 1000)
    task.model_version = f"{settings.detector_backend}-v1"
    task.confidence_threshold = settings.default_confidence
    task.iou_threshold = settings.default_iou
    task.imgsz = settings.default_imgsz
    if stop_reason == "cancelled":
        task.status = TaskStatus.cancelled
        task.error_message = "用户取消"
    elif stop_reason == "timeout":
        task.status = TaskStatus.timeout
        task.error_message = f"任务超过墙钟时间上限（{settings.task_timeout_s:.1f}s）"
    else:
        task.status = TaskStatus.succeeded
        task.error_message = None
    db.commit()

    _publish(task.id, {
        "type": "done", "task_id": task.id, "status": task.status.value,
        "frames": processed, "elapsed_ms": task.elapsed_ms,
        "inference_ms_total": inference_ms_total,
    })
