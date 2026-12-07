"""任务管理（查询 / 删除 / 磁盘释放）自测。

对着正在运行的服务跑：上传两个视频 → 各自建任务 → 等完成 →
用筛选查出来 → 单删（含媒体）→ 批量删 → 检查磁盘文件是否真的没了。

用法（容器内）：
    docker compose exec api python -m app.scripts.task_mgmt_check
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import func, select

import app.models  # noqa: F401  注册所有表到 Base.metadata，否则 sorted_tables 是空的
from app.db.base import Base
from app.db.session import SessionLocal

BASE = "http://localhost:8000"
VIDEO = "/data/uploads/demo/uavcb_outdoor_6s_360p.mp4"
MEDIA_DIR = Path("/data/uploads/media")
FRAMES_DIR = Path("/data/uploads/frames")


def main() -> int:
    fails: list[str] = []

    def check(cond: bool, msg: str) -> None:
        print(("  [ok] " if cond else "  [FAIL] ") + msg)
        if not cond:
            fails.append(msg)

    db = SessionLocal()

    def assert_no_rows(field: str, value, scope: str) -> None:
        """遍历所有表，确认没有任何表还引用这条记录（"注意数据库内对应的表"）。"""
        for table in Base.metadata.sorted_tables:
            if field not in table.c:
                continue
            n = db.execute(
                select(func.count()).select_from(table).where(table.c[field] == value)
            ).scalar()
            check(n == 0, f"{scope}: {table.name}.{field}={value} 无残留（{n}）")

    c = httpx.Client(base_url=BASE, timeout=120)

    r = c.post("/api/auth/login", json={"username": "admin", "password": "Admin@12345"})
    check(r.status_code == 200, f"登录 {r.status_code}")
    if r.status_code != 200:
        return 1
    token = r.json()["access_token"]
    hdr = {"Authorization": f"Bearer {token}"}

    # ---------- 1. 上传 + 建任务 ----------
    created: list[dict] = []  # {media_id, task_id}
    for i in range(3):
        with open(VIDEO, "rb") as f:
            r = c.post("/api/media", headers=hdr,
                       files={"file": (f"mgmt_{i}.mp4", f, "video/mp4")})
        check(r.status_code == 201, f"上传 {i} → {r.status_code}")
        media = r.json()
        r = c.post("/api/detect-tasks", headers=hdr,
                   json={"media_id": media["id"], "requested_mode": "auto"})
        check(r.status_code == 202, f"建任务 {i} → {r.status_code}")
        created.append({"media_id": media["id"], "task_id": r.json()["id"]})

    # 等两个任务跑完
    for item in created:
        deadline = time.time() + 120
        while time.time() < deadline:
            t = c.get(f"/api/detect-tasks/{item['task_id']}", headers=hdr).json()
            if t["status"] in ("succeeded", "failed", "timeout"):
                break
            time.sleep(0.4)
        check(t["status"] == "succeeded", f"任务 {item['task_id']} 完成（{t['status']}）")

    # ---------- 2. 查询：关键字 / 状态 / 模式 ----------
    print("\n[查询]")
    r = c.get("/api/detect-tasks?q=mgmt_&page=1&page_size=50", headers=hdr).json()
    ids = {t["id"] for t in r["items"]}
    check(all(item["task_id"] in ids for item in created),
          f"关键字查询命中（total={r['total']}）")
    r = c.get("/api/detect-tasks?status=succeeded&page_size=50", headers=hdr).json()
    check(all(item["task_id"] in {t["id"] for t in r["items"]} for item in created),
          "status=succeeded 命中")
    r = c.get("/api/detect-tasks?requested_mode=auto&page_size=50", headers=hdr).json()
    check(all(item["task_id"] in {t["id"] for t in r["items"]} for item in created),
          "requested_mode=auto 命中")
    one = c.get("/api/detect-tasks?page_size=1", headers=hdr).json()["items"][0]
    check(one["media"].get("size_bytes") is not None,
          f"列表带 size_bytes（{one['media'].get('size_bytes')}）")
    r = c.get("/api/detect-tasks?q=根本不存在的名字&page=1", headers=hdr).json()
    check(r["total"] == 0, "无匹配时 total=0")

    # ---------- 3. 单删（含媒体）：文件要真的消失 ----------
    print("\n[单删 + 释放磁盘]")
    target = created[0]
    media_id, task_id = target["media_id"], target["task_id"]
    frames_before = (FRAMES_DIR / str(media_id)).exists()
    check(frames_before, f"删除前抽帧目录存在：{FRAMES_DIR / str(media_id)}")

    r = c.delete(f"/api/detect-tasks/{task_id}?delete_media=true", headers=hdr)
    check(r.status_code == 204, f"DELETE → {r.status_code}")

    check(not (FRAMES_DIR / str(media_id)).exists(), "抽帧目录已删除")
    t = c.get(f"/api/detect-tasks/{task_id}", headers=hdr)
    check(t.status_code == 404, f"任务已不存在（{t.status_code}）")
    r = c.get("/api/detect-tasks?q=mgmt_&page_size=50", headers=hdr).json()
    check(task_id not in {x["id"] for x in r["items"]}, "列表里不再出现")
    assert_no_rows("task_id", task_id, "单删")
    assert_no_rows("media_id", media_id, "单删")

    # ---------- 4. 批量删除 ----------
    print("\n[批量删除]")
    remaining = [x["task_id"] for x in created[1:]]
    r = c.post("/api/detect-tasks/bulk-delete", headers=hdr,
               json={"ids": remaining, "delete_media": True})
    check(r.status_code == 200, f"bulk-delete → {r.status_code}")
    body = r.json()
    check(body["deleted"] == len(remaining), f"deleted={body['deleted']}")
    check(not body["skipped"], f"skipped 为空（{body['skipped']}）")
    for item in created[1:]:
        check(not (FRAMES_DIR / str(item["media_id"])).exists(), f"媒体 {item['media_id']} 抽帧目录已删")
        assert_no_rows("task_id", item["task_id"], "批量删")
        assert_no_rows("media_id", item["media_id"], "批量删")

    # ---------- 4b. 只删任务（不删媒体）：文件应保留，删媒体后才释放 ----------
    print("\n[只删任务 vs 删媒体]")
    before = set(MEDIA_DIR.glob("*"))
    with open(VIDEO, "rb") as f:
        r = c.post("/api/media", headers=hdr, files={"file": ("mgmt_keep.mp4", f, "video/mp4")})
    media3 = r.json()
    new_files = set(MEDIA_DIR.glob("*")) - before
    check(bool(new_files), f"上传后磁盘多出文件 {[p.name for p in new_files]}")
    with open(VIDEO, "rb") as f:
        pass
    r = c.post("/api/detect-tasks", headers=hdr,
               json={"media_id": media3["id"], "requested_mode": "rgb"})
    task3 = r.json()["id"]
    deadline = time.time() + 120
    while time.time() < deadline:
        t3 = c.get(f"/api/detect-tasks/{task3}", headers=hdr).json()
        if t3["status"] in ("succeeded", "failed", "timeout"):
            break
        time.sleep(0.4)

    r = c.delete(f"/api/detect-tasks/{task3}?delete_media=false", headers=hdr)
    check(r.status_code == 204, f"只删任务 → {r.status_code}")
    check((FRAMES_DIR / str(media3["id"])).exists(), "抽帧目录保留（符合预期：只删了任务）")
    check(all(f.exists() for f in new_files), "视频文件保留（符合预期）")

    r = c.delete(f"/api/media/{media3['id']}", headers=hdr)
    check(r.status_code == 204, f"删除媒体 → {r.status_code}")
    check(not (FRAMES_DIR / str(media3["id"])).exists(), "删媒体后抽帧目录消失")
    check(not any(f.exists() for f in new_files), "删媒体后视频文件消失（磁盘真正释放）")

    # ---------- 4c. 执行中的任务不允许删（409）----------
    print("\n[执行中删除保护]")
    with open("/data/uploads/demo/uavcb_outdoor_30s.mp4", "rb") as f:
        r = c.post("/api/media", headers=hdr, files={"file": ("mgmt_running.mp4", f, "video/mp4")})
    media4 = r.json()
    r = c.post("/api/detect-tasks", headers=hdr,
               json={"media_id": media4["id"], "requested_mode": "rgb"})
    task4 = r.json()["id"]
    r = c.delete(f"/api/detect-tasks/{task4}", headers=hdr)
    check(r.status_code in (409, 404), f"执行中删除被拒（{r.status_code}）")
    deadline = time.time() + 120
    while time.time() < deadline:
        t4 = c.get(f"/api/detect-tasks/{task4}", headers=hdr).json()
        if t4["status"] in ("succeeded", "failed", "timeout"):
            break
        time.sleep(0.4)
    r = c.delete(f"/api/detect-tasks/{task4}?delete_media=true", headers=hdr)
    check(r.status_code == 204, f"结束后可删（{r.status_code}）")
    check(not (FRAMES_DIR / str(media4["id"])).exists(), "媒体已清")

    # ---------- 5. 列表里看不到测试数据 ----------
    r = c.get("/api/detect-tasks?q=mgmt_&page_size=50", headers=hdr).json()
    check(r["total"] == 0, f"清理后 total={r['total']}")

    c.close()
    if fails:
        print(f"\n失败 {len(fails)} 项：")
        for f in fails:
            print("  - " + f)
        return 1
    print("\n任务管理自测通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
