"""启动恢复 / 重试 / 去重 自测。

模拟三种"任务卡住"的场景，验证恢复逻辑：
1. 库里遗留 pending（提交后进程崩了，从没被执行）
2. 库里遗留 running（跑到一半进程崩了）
3. 失败任务手动重试（POST /retry）

用法（容器内）：
    docker compose exec api python -m app.scripts.task_recovery_check
"""

from __future__ import annotations

import sys
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import func, select

import app.models  # noqa: F401
from app.db.session import SessionLocal
from app.models import DetectTask, FrameResult, Media
from app.models.enums import RequestMode, TaskStatus
from app.services.recovery import recover_orphan_tasks
from app.services.runner import shutdown, submit

BASE = "http://localhost:8000"
VIDEO = "/data/uploads/demo/uavcb_outdoor_6s_360p.mp4"

fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("  [ok] " if cond else "  [FAIL] ") + msg)
    if not cond:
        fails.append(msg)


def wait_done(db_factory, task_id: int, timeout: float = 90) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        db = db_factory()
        try:
            task = db.get(DetectTask, task_id)
            if task is not None and task.status in (
                TaskStatus.succeeded, TaskStatus.failed, TaskStatus.timeout
            ):
                return task.status.value
        finally:
            db.close()
        time.sleep(0.3)
    return "timeout-waiting"


def main() -> int:
    c = httpx.Client(base_url=BASE, timeout=180)
    r = c.post("/api/auth/login", json={"username": "admin", "password": "Admin@12345"})
    hdr = {"Authorization": f"Bearer {r.json()['access_token']}"}

    with open(VIDEO, "rb") as f:
        media = c.post("/api/media", headers=hdr, files={"file": ("recovery.mp4", f, "video/mp4")}).json()
    mid = media["id"]

    # ---------- 1. 遗留 pending ----------
    print("\n[1] 遗留 pending 任务 → 启动恢复应重新排队")
    db = SessionLocal()
    task = DetectTask(
        owner_id=1, media_id=mid, requested_mode=RequestMode.auto,
        status=TaskStatus.pending, queued_at=datetime.now(timezone.utc),
    )
    db.add(task)
    db.commit()
    pending_id = task.id
    db.close()
    check(c.get(f"/api/detect-tasks/{pending_id}", headers=hdr).json()["status"] == "pending",
          f"任务 #{pending_id} 处于 pending（模拟崩前状态）")

    db = SessionLocal()
    info = recover_orphan_tasks(db)
    db.close()
    check(pending_id in info["requeued"], f"恢复后进入重排列表 {info}")

    status = wait_done(SessionLocal, pending_id)
    check(status == "succeeded", f"恢复后跑完（{status}）")

    # ---------- 2. 遗留 running ----------
    print("\n[2] 遗留 running 任务 → 启动恢复应重跑且不重复写帧")
    db = SessionLocal()
    task = DetectTask(
        owner_id=1, media_id=mid, requested_mode=RequestMode.auto,
        status=TaskStatus.running, queued_at=datetime.now(timezone.utc),
        started_at=datetime.now(timezone.utc),
    )
    db.add(task)
    db.commit()
    running_id = task.id
    db.close()

    db = SessionLocal()
    info = recover_orphan_tasks(db)
    db.close()
    check(running_id in info["requeued"], f"running 任务被重排 {info}")
    status = wait_done(SessionLocal, running_id)
    check(status == "succeeded", f"重跑完成（{status}）")

    db = SessionLocal()
    try:
        rows = db.scalar(select(func.count()).select_from(FrameResult).where(FrameResult.task_id == running_id))
        t = db.get(DetectTask, running_id)
        check(rows == t.frames_processed,
              f"帧记录数与处理帧数一致（{rows} == {t.frames_processed}），没有重复写")
    finally:
        db.close()

    # ---------- 3. 手动重试 ----------
    print("\n[3] 失败任务手动重试")
    with open(VIDEO, "rb") as f:
        m2 = c.post("/api/media", headers=hdr, files={"file": ("recovery2.mp4", f, "video/mp4")}).json()
    r = c.post("/api/detect-tasks", headers=hdr, json={"media_id": m2["id"], "requested_mode": "rgb"})
    retry_id = r.json()["id"]
    check(wait_done(SessionLocal, retry_id) == "succeeded", "首次执行成功")

    # 人为置为 failed，模拟"失败后想重跑"
    db = SessionLocal()
    t = db.get(DetectTask, retry_id)
    t.status = TaskStatus.failed
    t.error_message = "人为失败（测试）"
    db.commit()
    db.close()

    r = c.post(f"/api/detect-tasks/{retry_id}/retry", headers=hdr)
    check(r.status_code == 202, f"retry 返回 {r.status_code}")
    check(wait_done(SessionLocal, retry_id) == "succeeded", "重试后成功")

    # 排队中的任务不允许重试（会被 409 拒绝，避免把等待中的任务再排一遍）
    db = SessionLocal()
    t_wait = DetectTask(
        owner_id=1, media_id=mid, requested_mode=RequestMode.auto,
        status=TaskStatus.pending, queued_at=datetime.now(timezone.utc),
    )
    db.add(t_wait)
    db.commit()
    wait_id = t_wait.id
    db.close()
    r2 = c.post(f"/api/detect-tasks/{wait_id}/retry", headers=hdr)
    check(r2.status_code == 409, f"pending 任务重试被拒（{r2.status_code}）")
    # pending 状态不允许通过 API 删除（会被 409 拒绝），测试产物直接走 DB 清理
    db = SessionLocal()
    t_wait = db.get(DetectTask, wait_id)
    t_wait.status = TaskStatus.failed
    db.commit()
    db.close()
    c.delete(f"/api/detect-tasks/{wait_id}?delete_media=false", headers=hdr)

    # ---------- 4. 重复提交去重 ----------
    print("\n[4] 重复提交去重")
    db = SessionLocal()
    t3 = DetectTask(
        owner_id=1, media_id=mid, requested_mode=RequestMode.auto,
        status=TaskStatus.pending, queued_at=datetime.now(timezone.utc),
    )
    db.add(t3)
    db.commit()
    dup_id = t3.id
    db.close()
    first = submit(dup_id)
    second = submit(dup_id)
    check(first is True and second is False, f"第一次提交={first}，第二次={second}")
    wait_done(SessionLocal, dup_id)

    # ---------- 清理 ----------
    print("\n[清理]")
    db = SessionLocal()
    try:
        leftover = list(
            db.scalars(
                select(DetectTask.id).where(DetectTask.media_id.in_([mid, m2["id"]]))
            ).all()
        )
    finally:
        db.close()
    # 测试里可能有 pending 任务（API 删不掉），先统一置为 failed
    db = SessionLocal()
    try:
        for tid in leftover:
            task = db.get(DetectTask, tid)
            if task and task.status in (TaskStatus.pending, TaskStatus.running):
                task.status = TaskStatus.failed
        db.commit()
    finally:
        db.close()
    for tid in leftover:
        c.delete(f"/api/detect-tasks/{tid}?delete_media=true", headers=hdr)
    # 媒体若还残留（上面的 delete 因"共享媒体"没删掉），单独删一次
    for m in (mid, m2["id"]):
        c.delete(f"/api/media/{m}", headers=hdr)
    db = SessionLocal()
    try:
        left = db.scalar(select(func.count()).select_from(DetectTask).where(DetectTask.media_id.in_([mid, m2["id"]])))
        check(left == 0, f"测试任务已清理（剩余 {left}）")
        check(db.get(Media, mid) is None, "测试媒体已清理")
    finally:
        db.close()

    shutdown(wait=True)
    c.close()
    if fails:
        print(f"\n失败 {len(fails)} 项：")
        for f in fails:
            print("  - " + f)
        return 1
    print("\n启动恢复自测通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
