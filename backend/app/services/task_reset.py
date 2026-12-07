"""把任务恢复到"待执行"，并清掉上一次的结果。

用于两个场景：
1. **启动恢复**：进程崩溃/重启后，库里可能残留 `pending`（提交后没跑）或
   `running`（跑到一半被打断）的任务，重启时把它们重新排队。
2. **手动重试**：失败/超时的任务重新跑一次。

⚠️ 重跑前必须清 `frame_results`——这张表有 `(task_id, frame_index)` 唯一约束，
不清的话第二次跑到同一帧会直接撞 UniqueViolation。
"""

from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models import Alert, Detection, DetectTask, FrameResult
from app.models.enums import TaskStatus


def reset_for_rerun(db: Session, task: DetectTask) -> None:
    db.execute(delete(Alert).where(Alert.task_id == task.id))
    db.execute(delete(Detection).where(Detection.task_id == task.id))
    db.execute(delete(FrameResult).where(FrameResult.task_id == task.id))

    task.status = TaskStatus.pending
    task.error_message = None
    task.actual_mode = None
    task.decision_reason = None
    task.frames_processed = 0
    task.elapsed_ms = None
    task.inference_ms_total = None
    task.started_at = None
    task.finished_at = None
    db.flush()
