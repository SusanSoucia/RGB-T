"""对比 frame_stride=5 vs 3。

临时修改 media 121 的 frame_stride，创建任务、跑完、删除、恢复。
两组权重：
  - old：当前线上 ir_yolo11s_640.pt / 640
  - avid：avid_ir_single_y11s_320.pt / 320
"""

from datetime import datetime, timezone

from sqlalchemy import func, select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import DetectTask, Media, TaskStatus
from app.models.alert import Alert
from app.models.detect import Detection
from app.models.enums import ReferenceModality, RequestMode
from app.services.detector import reset_detector
from app.services.pipeline import run_task

MEDIA_ID = 121
OWNER_ID = 1


def _run_case(db, name, stride, weights, imgsz):
    media = db.get(Media, MEDIA_ID)
    old_stride = media.frame_stride
    media.frame_stride = stride
    settings.tracking_enabled = True
    settings.ir_weights = weights
    settings.ir_imgsz = imgsz
    reset_detector()
    task = DetectTask(
        owner_id=OWNER_ID,
        media_id=MEDIA_ID,
        requested_mode=RequestMode.ir,
        ref_modality=ReferenceModality.ir,
        status=TaskStatus.pending,
        queued_at=datetime.now(timezone.utc),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    try:
        run_task(db, task.id)
        alerts = db.scalar(select(func.count()).select_from(Alert).where(Alert.task_id == task.id))
        f5 = db.scalar(
            select(func.count()).select_from(Alert).where(
                Alert.task_id == task.id, Alert.frame_index == 5
            )
        )
        dets = db.scalar(select(func.count()).select_from(Detection).where(Detection.task_id == task.id))
        print(
            f"{name:12s} stride={stride} frames={task.frames_processed} "
            f"alerts={alerts} frame5={f5} detections={dets} "
            f"elapsed_ms={task.elapsed_ms} inference_ms={task.inference_ms_total}"
        )
    finally:
        db.delete(task)
        media.frame_stride = old_stride
        db.commit()


def main():
    db = SessionLocal()
    try:
        _run_case(db, "old-5", 5, "/app/ml/weights/ir_yolo11s_640.pt", 640)
        _run_case(db, "old-3", 3, "/app/ml/weights/ir_yolo11s_640.pt", 640)
        _run_case(db, "avid-5", 5, "/app/ml/weights/avid_ir_single_y11s_320.pt", 320)
        _run_case(db, "avid-3", 3, "/app/ml/weights/avid_ir_single_y11s_320.pt", 320)
    finally:
        db.close()


if __name__ == "__main__":
    main()
