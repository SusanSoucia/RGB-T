"""启动恢复：把"提交了但没跑完"的任务重新排队。

为什么需要它：任务队列是**进程内**的线程池（不是持久化队列）。进程一崩/一重启，
`pending` 的任务就永远没人处理，`running` 的也会卡在那——用户看到的就是"排队中"不动。

策略：

- `pending` / `running` → **重新排队**（重置结果后重跑）
- 源文件已经不在了 → 直接标记失败，并写明原因（重跑也没用）
- 已经 `succeeded/failed/timeout` 的不动

为什么重启时不直接把 `running` 标记失败？
因为对用户来说"刚传上去还没跑完"和"跑到一半崩了"没有区别，重跑一次最省事；
而且重跑的代价只是一次推理，比让用户手动重试的体验好。
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import DetectTask, Media
from app.models.enums import TaskStatus
from app.services.runner import submit
from app.services.task_reset import reset_for_rerun

logger = logging.getLogger(__name__)


def _media_exists(media: Media | None) -> bool:
    if media is None:
        return False
    upload_dir = Path(settings.upload_dir)
    for rel in (media.stored_path, media.ir_stored_path):
        if rel and (upload_dir / rel).exists():
            return True
    return False


def recover_orphan_tasks(db: Session) -> dict:
    """扫描残留任务并重新排队；返回 {'requeued': [...], 'failed': [...]}。"""
    rows = list(
        db.scalars(
            select(DetectTask)
            .where(DetectTask.status.in_([TaskStatus.pending, TaskStatus.running]))
            .order_by(DetectTask.id)
        ).all()
    )
    requeued: list[int] = []
    failed: list[int] = []

    for task in rows:
        media = db.get(Media, task.media_id)
        if not _media_exists(media):
            task.status = TaskStatus.failed
            task.error_message = "服务重启后恢复：源文件已不存在，任务无法继续"
            db.commit()
            failed.append(task.id)
            continue

        reset_for_rerun(db, task)
        db.commit()
        if submit(task.id):
            requeued.append(task.id)
        else:  # 理论上不会发生（启动时没有在跑的），保险起见留日志
            logger.warning("任务 %s 已在执行中，跳过重复提交", task.id)

    if requeued or failed:
        logger.info("启动恢复：重新排队 %s 个，标记失败 %s 个", len(requeued), len(failed))
    return {"requeued": requeued, "failed": failed}
