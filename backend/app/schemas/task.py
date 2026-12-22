"""检测任务与帧/目标结果。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import DetectionMode, MediaType, ReferenceModality, RequestMode, TaskStatus


class TaskCreate(BaseModel):
    media_id: int
    requested_mode: RequestMode = RequestMode.auto


class MediaBrief(BaseModel):
    """任务列表要显示的媒体信息。

    放进任务响应而不是让前端再查一次，是为了避免 N+1：
    20 条任务就少发 20 个请求。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    original_name: str
    media_type: MediaType
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    total_frames: int | None = None
    duration_ms: int | None = None
    frame_stride: int = 1
    has_ir: bool = False
    # 任务管理（删除/清理）要用：让前端能显示这条任务占用了多少磁盘
    size_bytes: int | None = None


class TaskBulkDelete(BaseModel):
    """批量删除。`delete_media=True` 时连同媒体文件一起清掉（不可恢复）。"""

    ids: list[int] = Field(min_length=1, max_length=200)
    delete_media: bool = False


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    owner_id: int
    media_id: int
    media: MediaBrief | None = None
    requested_mode: RequestMode
    actual_mode: DetectionMode | None = None
    decision_reason: str | None = None
    decision_evidence: str | None = None
    ref_modality: ReferenceModality
    status: TaskStatus
    error_message: str | None = None

    model_version: str | None = None
    confidence_threshold: float | None = None
    iou_threshold: float | None = None
    imgsz: int | None = None

    queued_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    elapsed_ms: int | None = None
    inference_ms_total: int | None = None
    frames_processed: int = 0

    created_at: datetime


class FrameOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    frame_index: int
    frame_ts_ms: int | None = None
    target_count: int
    intrusion_count: int
    max_score: float | None = None
    inference_ms: int | None = None
    has_image: bool = Field(default=False, description="该帧是否已落盘，前端据此取图")
    state: dict | None = None


class DetectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    frame_index: int
    frame_ts_ms: int | None = None
    class_name: str
    score: float
    x1: float
    y1: float
    x2: float
    y2: float
    track_id: int | None = None
    track_state: str = ""
    alert_allowed: bool = True
    ref_modality: ReferenceModality
