"""磁盘清理：删任务/删媒体时把不再需要的文件真的删掉。

为什么单独一个模块：数据库的外键级联只能保证"行"被删，
**文件不会自己消失**。之前删媒体只删了库里的记录，视频和抽出来的帧图
仍然躺在 `/data/uploads` 里——这正是"删了任务空间却没释放"的原因。

约定（与 services/frames.py、services/render.py 保持一致）：
- 原始媒体：`<upload_dir>/<stored_path>`（相对路径存在 media 表里）
- 抽帧图：  `<frames_dir>/<media_id>/<frame_index>.jpg`
- 标注视频：`<render_dir>/task_<task_id>.mp4|.webm`
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from app.core.config import settings

logger = logging.getLogger(__name__)


def purge_task_files(task_id: int) -> None:
    """删掉某个任务的导出视频缓存（标注视频导出产物）。"""
    for ext in (".mp4", ".webm"):
        p = Path(settings.render_dir) / f"task_{task_id}{ext}"
        try:
            p.unlink(missing_ok=True)
        except OSError as exc:  # pragma: no cover - 文件被占用时只记日志
            logger.warning("删除渲染产物失败 %s: %s", p, exc)


def purge_media_files(media_id: int, stored_path: str | None, ir_stored_path: str | None) -> None:
    """删掉媒体原始文件 + 该媒体的整个抽帧目录。"""
    for rel in (stored_path, ir_stored_path):
        if not rel:
            continue
        p = Path(settings.upload_dir) / rel
        try:
            p.unlink(missing_ok=True)
        except OSError as exc:  # pragma: no cover
            logger.warning("删除媒体文件失败 %s: %s", p, exc)

    frames = Path(settings.frames_dir) / str(media_id)
    try:
        shutil.rmtree(frames, ignore_errors=True)
    except OSError as exc:  # pragma: no cover
        logger.warning("删除抽帧目录失败 %s: %s", frames, exc)
