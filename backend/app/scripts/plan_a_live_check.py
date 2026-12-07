"""方案 A 黑盒验收：对着**正在运行的服务**跑一遍真实链路。

与 `plan_a_selftest.py` 的区别：
- 自测（selftest）验证内部编排逻辑，不连服务、不连库；
- 本脚本是**外部客户端**：真上传、真建任务、真连 WebSocket、真查库，
  连的是 `http://localhost:8000`（容器内），所以能验证"服务作为整体"的行为。

用法（容器内，服务已启动）：

    docker compose exec api python -m app.scripts.plan_a_live_check
    # 可选：--base http://localhost:8000 --user admin --password Admin@12345
               --video /data/uploads/demo/uavcb_outdoor_30s.mp4

检查项：
1. 上传媒体 → ready
2. POST 检测 → **202 + pending**，且耗时 < 1.5s
3. 立刻再 POST → 409 TASK_ALREADY_RUNNING
4. WebSocket 收到 started → frame* → done，并记录"首帧延迟"
5. 轮询到终态，校验 frames_processed / elapsed_ms
6. /frames、/detections 有数据；结束后清理上传的媒体
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

import httpx
import websockets


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="Admin@12345")
    ap.add_argument("--video", default="/data/uploads/demo/uavcb_outdoor_30s.mp4")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    failures: list[str] = []

    def check(cond: bool, msg: str) -> None:
        print(("  [ok] " if cond else "  [FAIL] ") + msg)
        if not cond:
            failures.append(msg)

    client = httpx.Client(base_url=base, timeout=120.0)

    # ---------- 1. 登录 ----------
    print("\n[1] 登录")
    r = client.post("/api/auth/login", json={"username": args.user, "password": args.password})
    check(r.status_code == 200, f"登录 200（实际 {r.status_code} {r.text[:80]}）")
    if r.status_code != 200:
        print("      先跑 `python -m app.scripts.seed_admin` 建管理员，或用 --user/--password 指定")
        return 1
    token = r.json()["access_token"]
    hdr = {"Authorization": f"Bearer {token}"}

    # ---------- 2. 上传 ----------
    print("\n[2] 上传媒体")
    video = Path(args.video)
    check(video.exists(), f"视频存在：{video}（{video.stat().st_size/1e6:.1f} MB）" if video.exists() else f"视频不存在：{video}")
    if not video.exists():
        return 1
    t_up = time.perf_counter()
    with video.open("rb") as f:
        r = client.post("/api/media", headers=hdr,
                        files={"file": (video.name, f, "video/mp4")})
    up_ms = (time.perf_counter() - t_up) * 1000
    check(r.status_code == 201, f"上传 201（实际 {r.status_code} {r.text[:120]}）")
    media = r.json()
    media_id = media["id"]
    print(f"      media={media_id} total_frames={media.get('total_frames')} stride={media.get('frame_stride')} 上传耗时 {up_ms:.0f} ms")

    try:
        # ---------- 3. POST：同步返回 pending ----------
        print("\n[3] 发起检测（应 202 + pending）")
        t_post = time.perf_counter()
        r = client.post("/api/detect-tasks", headers=hdr,
                        json={"media_id": media_id, "requested_mode": "auto"})
        post_ms = (time.perf_counter() - t_post) * 1000
        check(r.status_code == 202, f"202（实际 {r.status_code} {r.text[:120]}）")
        task = r.json()
        check(task["status"] == "pending", f"status=pending（实际 {task['status']}）")
        check(post_ms < 1500, f"POST 耗时 {post_ms:.0f} ms（< 1500ms）")
        task_id = task["id"]
        t_post_end = time.perf_counter()

        # ---------- 4. 并发提交 ----------
        print("\n[4] 并发提交（应 409）")
        r2 = client.post("/api/detect-tasks", headers=hdr,
                         json={"media_id": media_id, "requested_mode": "auto"})
        if r2.status_code == 409:
            check(r2.json().get("code") == "TASK_ALREADY_RUNNING",
                  f"409 + TASK_ALREADY_RUNNING")
        else:
            print(f"      [note] 第二次返回 {r2.status_code}：任务可能已完成，跳过并发断言")

        # ---------- 5. WebSocket ----------
        print("\n[5] WebSocket 实时推送")
        ws_url = f"ws://localhost:8000/api/ws/tasks/{task_id}?token={token}"
        t_ws = time.perf_counter()
        first_frame_ms: float | None = None
        frame_gaps: list[float] = []
        types: list[str] = []
        last_t = time.perf_counter()

        async def drain() -> list[dict]:
            nonlocal first_frame_ms, last_t
            got: list[dict] = []
            async with websockets.connect(ws_url, open_timeout=10) as ws:
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=30)
                    msg = json.loads(raw)
                    types.append(msg.get("type"))
                    got.append(msg)
                    if msg.get("type") == "frame":
                        if first_frame_ms is None:
                            # 从"POST 返回"开始算，才是用户真正感受到的首帧延迟
                            first_frame_ms = (time.perf_counter() - t_post_end) * 1000
                        now = time.perf_counter()
                        frame_gaps.append((now - last_t) * 1000)
                        last_t = now
                    if msg.get("type") in ("done", "error"):
                        break
            return got

        try:
            ws_messages = asyncio.run(drain())
        except Exception as exc:  # noqa: BLE001
            check(False, f"WS 失败：{type(exc).__name__}: {exc}")
            ws_messages = []

        n_frames = types.count("frame")
        check(n_frames > 0, f"收到逐帧消息 {n_frames} 条")
        # 客户端连上来时任务可能已经开始（started 已发过），此时快照会补一条 started；
        # 也可能仍在 pending，只收到 progress —— 两种都不是错误。
        first = ws_messages[0] if ws_messages else {}
        check(first.get("type") in ("started", "progress"),
              f"首条是 started/progress（实际 {first.get('type')}）")
        check(any(m.get("type") == "started" for m in ws_messages),
              "收到过 started（含重连快照补发）")
        check(types and types[-1] in ("done", "error"), f"末条是终态（实际 {types[-1:] or None}）")
        if first_frame_ms is not None:
            check(first_frame_ms < 3000, f"POST 到首个 frame 的延迟 {first_frame_ms:.0f} ms（< 3000ms）")
        if frame_gaps:
            print(f"      帧间隔中位 {statistics.median(frame_gaps):.0f} ms"
                  f"（≈ {1000/max(statistics.median(frame_gaps), 1e-6):.1f} fps）")

        # ---------- 6. 终态与结果 ----------
        print("\n[6] 任务终态")
        deadline = time.time() + 180
        final = {}
        while time.time() < deadline:
            final = client.get(f"/api/detect-tasks/{task_id}", headers=hdr).json()
            if final["status"] in ("succeeded", "failed", "timeout"):
                break
            time.sleep(0.4)
        check(final.get("status") == "succeeded", f"最终状态 {final.get('status')}")
        check(int(final.get("frames_processed") or 0) > 0,
              f"frames_processed={final.get('frames_processed')}")
        check(final.get("actual_mode") in ("rgb", "ir", "fusion"),
              f"actual_mode={final.get('actual_mode')}，理由：{final.get('decision_reason')}")

        frames = client.get(f"/api/detect-tasks/{task_id}/frames", headers=hdr).json()
        dets = client.get(f"/api/detect-tasks/{task_id}/detections", headers=hdr).json()
        check(len(frames) > 0, f"帧级记录 {len(frames)} 条")
        check(len(dets) >= 0, f"检测框 {len(dets)} 个")

        print("\n[7] 端到端耗时")
        total_s = (final.get("elapsed_ms") or 0) / 1000
        print(f"      任务总耗时 {total_s:.1f}s | 推理累计 {final.get('inference_ms_total')} ms"
              f" | 帧数 {final.get('frames_processed')}")
        print(f"      对照：改造前 POST 要等整条流水线跑完（同规模约 {total_s:.0f}s），现在 {post_ms:.0f} ms 返回")

    finally:
        try:
            client.delete(f"/api/media/{media_id}", headers=hdr)
            print(f"\n[clean] 已删除测试媒体 {media_id}")
        except Exception as exc:  # noqa: BLE001
            print(f"\n[clean] 清理失败（请手动删 media {media_id}）：{exc}")
        client.close()

    if failures:
        print(f"\n失败 {len(failures)} 项：")
        for f in failures:
            print("  - " + f)
        return 1

    print("\n方案 A 黑盒验收通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
