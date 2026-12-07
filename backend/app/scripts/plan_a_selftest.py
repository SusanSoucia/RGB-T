"""方案 A 自测（不需要数据库、不需要模型权重）。

覆盖三块最容易改坏的东西：

1. `EventBus`：后台线程 publish → 事件循环里的订阅者能收到（线程安全）；
2. `frames` 的抽帧规划：`effective_stride` / `expected_samples` 的数学；
3. `pipeline.run_task` 的流式行为：逐帧发事件、批量 flush/commit、
   区域侵入 → 告警、失败时写回状态并推 error。

用法（容器内，或任何装了依赖的环境）：

    PYTHONPATH=backend python -m app.scripts.plan_a_selftest
    # 也可以直接：python backend/app/scripts/plan_a_selftest.py

它刻意不连数据库：用一个 `FakeDB` 替身，只验证"编排逻辑"。
真实的 SQL 读写由 e2e_test 覆盖。
"""

from __future__ import annotations

import asyncio
import sys
import threading
import types
from pathlib import Path

import numpy as np

# 允许 `python backend/app/scripts/plan_a_selftest.py` 直接跑
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


class FakeDB:
    """够用的 Session 替身：记录调用次数，flush 时给对象发 id。"""

    def __init__(self) -> None:
        self.added: list = []
        self.flush_count = 0
        self.commit_count = 0
        self._next_id = 1

    def add(self, obj) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flush_count += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = self._next_id
                self._next_id += 1

    def commit(self) -> None:
        self.commit_count += 1
        self.flush()

    def rollback(self) -> None:
        pass

    def get(self, model, pk):
        return None

    def scalar(self, stmt):
        return None

    def scalars(self, stmt):
        class _Result:
            def __iter__(self):
                return iter(())

            def all(self):
                return []

        return _Result()

    def kinds(self, cls_name: str):
        return [o for o in self.added if type(o).__name__ == cls_name]


def test_events() -> None:
    from app.services.events import EventBus

    print("\n[1] EventBus 线程安全")

    async def scenario() -> list[dict]:
        bus = EventBus()
        loop = asyncio.get_running_loop()
        bus.bind_loop(loop)
        q = await bus.subscribe(7, maxsize=16)

        def pump() -> None:
            for i in range(5):
                bus.publish(7, {"i": i})

        t = threading.Thread(target=pump)
        t.start()
        got = []
        for _ in range(5):
            got.append(await asyncio.wait_for(q.get(), timeout=2.0))
        t.join()
        bus.unsubscribe(7, q)
        return got

    got = asyncio.run(scenario())
    assert [m["i"] for m in got] == list(range(5)), f"顺序不对：{got}"
    print("  [ok] 后台线程发的 5 条消息按序到达")

    # 队列满时丢最旧，而不是阻塞/抛错
    async def overflow() -> list[int]:
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        q = await bus.subscribe(8, maxsize=2)

        def pump() -> None:
            for i in range(10):
                bus.publish(8, {"i": i})

        t = threading.Thread(target=pump)
        t.start()
        t.join()
        # call_soon_threadsafe 只是把回调排进循环，必须让出一次事件循环它们才会执行
        await asyncio.sleep(0.05)
        items = []
        while not q.empty():
            items.append(q.get_nowait()["i"])
        return items

    kept = asyncio.run(overflow())
    assert kept == [8, 9], f"应只保留最后 2 条，实际 {kept}"
    print(f"  [ok] 队列满时丢最旧，保留 {kept}")


def test_frames_plan() -> None:
    from app.services.frames import effective_stride, expected_samples

    print("\n[2] 抽帧规划")
    assert effective_stride(1000, 1, 100) == 10
    assert expected_samples(1000, 1, 100) == 100
    assert effective_stride(5610, 5, 100) == 57
    assert expected_samples(5610, 5, 100) == 99
    assert expected_samples(0, 5, 100) is None
    print("  [ok] 5610 帧 / stride=5 / limit=100 -> eff=57, 预计 99 帧")


def build_fakes(n_frames: int = 30):
    """构造 task/media/region 替身 + 可控的帧流和检测器。"""
    from app.models.enums import MediaType, ReferenceModality, RequestMode, TaskStatus

    task = types.SimpleNamespace(
        id=42,
        owner_id=1,
        media_id=9,
        requested_mode=RequestMode.auto,
        actual_mode=None,
        decision_reason=None,
        ref_modality=ReferenceModality.rgb,
        status=TaskStatus.pending,
        error_message=None,
        queued_at=None,
        started_at=None,
        finished_at=None,
        elapsed_ms=None,
        inference_ms_total=None,
        frames_processed=0,
        model_version=None,
        confidence_threshold=None,
        iou_threshold=None,
        imgsz=None,
    )
    media = types.SimpleNamespace(
        id=9,
        stored_path="media/fake.mp4",
        ir_stored_path=None,
        has_ir=False,
        media_type=MediaType.video,
        total_frames=n_frames,
        frame_stride=1,
        owner_id=1,
    )
    region = types.SimpleNamespace(
        id=3,
        points=[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        is_active=True,
    )

    frames = [
        types.SimpleNamespace(
            frame_index=i, ts_ms=i * 40,
            rgb=np.zeros((64, 64, 3), np.uint8), ir=None,
        )
        for i in range(n_frames)
    ]

    class FakeDetector:
        name = "fake"

        def __init__(self, fail_at: int | None = None):
            self.fail_at = fail_at

        def detect(self, image, modality="rgb", frame_index=0):
            if self.fail_at is not None and frame_index == self.fail_at:
                raise RuntimeError("模拟推理崩溃")
            from app.services.detector import Box

            return [Box(0.4, 0.4, 0.6, 0.6, score=0.8, class_name="uav")]

    return task, media, region, frames, FakeDetector


def test_pipeline_streaming() -> None:
    from app.core.config import settings
    from app.models.enums import TaskStatus
    from app.services import pipeline

    print("\n[3] pipeline 流式执行")

    messages: list[dict] = []
    saved: list[str] = []

    class FakeBus:
        def publish(self, task_id, message):
            messages.append(message)

    task, media, region, frames, FakeDetector = build_fakes(30)

    # 媒体路径检查会真的碰文件系统：给一个真实存在的空文件，别让测试依赖上传目录
    import tempfile

    _tmp_file = Path(tempfile.mkstemp(prefix="uav_selftest_", suffix=".mp4")[1])
    pipeline._abs = lambda rel: _tmp_file if rel else None

    def fake_iter(*args, **kwargs):
        return iter(frames)

    def fake_save(media_id, frame_index, img):
        saved.append(frame_index)
        return f"frames/{media_id}/{frame_index}.jpg"

    def fake_regions(db, media):
        return [region]

    # 打补丁：帧源 / 落图 / 总线 / 检测器
    pipeline.iter_frame_pairs = fake_iter
    pipeline.save_frame_image = fake_save
    pipeline.bus = FakeBus()
    pipeline.get_detector = lambda modality="rgb": FakeDetector()

    class RegionsDB(FakeDB):
        def scalars(self, stmt):
            class _R:
                def __iter__(self):
                    return iter([region])

            return _R()

    class WorldDB(RegionsDB):
        """在 RegionsDB 基础上让 get() 能返回 task/media，走真实的 run_task 入口。"""

        def __init__(self):
            super().__init__()
            self._objects = {"DetectTask": task, "Media": media}

        def get(self, model, pk):
            return self._objects.get(getattr(model, "__name__", ""))

    db = WorldDB()
    pipeline.run_task(db, task.id)

    assert task.status == TaskStatus.succeeded, task.status
    assert task.frames_processed == 30, task.frames_processed
    assert task.actual_mode.value in ("rgb", "ir", "fusion")

    types_seen = [m["type"] for m in messages]
    assert types_seen[0] == "started", types_seen[:3]
    assert types_seen.count("frame") == 30, types_seen.count("frame")
    assert types_seen[-1] == "done", types_seen[-3:]

    frame_msgs = [m for m in messages if m["type"] == "frame"]
    assert all("boxes" in m for m in frame_msgs)
    assert frame_msgs[0]["processed"] == 1 and frame_msgs[-1]["processed"] == 30
    assert frame_msgs[0]["total"] == 30

    assert any(m["intrusion"] for m in frame_msgs), "区域覆盖全图，应该每帧都判侵入"

    # 批量落库：30 帧里只有第 1 帧新建告警需要 flush，其余走内存归并；
    # 加上每 10 帧一次 flush + 收尾，flush 应该是个位数量级，绝不是 30 次。
    assert 3 <= db.flush_count <= 8, db.flush_count
    assert db.commit_count == 1, db.commit_count
    assert len(saved) == 30

    alerts = db.kinds("Alert")
    assert alerts, "命中区域应产生告警"
    # 位置几乎不变 + 窗口内 -> 归并成 1 条
    assert len(alerts) == 1 and alerts[0].occurrence_count == 30, (
        f"告警应归并，实际 {len(alerts)} 条 / {alerts[0].occurrence_count} 次"
    )
    # 新建告警的 detection_id 应在 flush 后被回填
    assert alerts[0].detection_id is not None, "告警未回填 detection_id"
    print(f"  [ok] 30 帧 -> started + 30 条 frame + done；"
          f"flush={db.flush_count}（非逐帧）commit={db.commit_count} 告警归并="
          f"{alerts[0].occurrence_count}")

    # ---- 失败路径：走真正的 run_task，验证状态回写 + error 事件 ----
    messages.clear()
    saved.clear()
    task2, media2, region2, frames2, FakeDetector2 = build_fakes(10)

    def boom(self, image, modality="rgb", frame_index=0):
        if frame_index == 5:
            raise RuntimeError("模拟推理崩溃")
        from app.services.detector import Box

        return [Box(0.4, 0.4, 0.6, 0.6, 0.5, "uav")]

    FakeDetector2.detect = boom
    pipeline.get_detector = lambda modality="rgb": FakeDetector2()
    pipeline.iter_frame_pairs = lambda *a, **k: iter(frames2)
    pipeline.save_frame_image = lambda *a, **k: "x.jpg"

    class WorldDB2(WorldDB):
        def __init__(self):
            super().__init__()
            self._objects = {"DetectTask": task2, "Media": media2}

        def scalars(self, stmt):
            class _R:
                def __iter__(self):
                    return iter([region2])

            return _R()

    db2 = WorldDB2()
    pipeline.run_task(db2, task2.id)

    assert task2.status == TaskStatus.failed, task2.status
    assert "模拟推理崩溃" in (task2.error_message or ""), task2.error_message
    assert messages[-1]["type"] == "error", messages[-1]["type"]
    print(f"  [ok] 推理第 5 帧崩溃 -> status=failed，error_message={task2.error_message}")


def test_routes() -> None:
    print("\n[4] 路由注册")
    from app.main import app

    paths = {getattr(r, "path", None) for r in app.routes}
    assert "/api/ws/tasks/{task_id}" in paths, sorted(p for p in paths if p and "ws" in p)
    assert "/api/detect-tasks" in paths
    print("  [ok] /api/ws/tasks/{task_id} 已注册")


def main() -> int:
    try:
        test_events()
        test_frames_plan()
        test_pipeline_streaming()
        test_routes()
        print("\n方案 A 自测全部通过 ✅")
        return 0
    except AssertionError as exc:
        print(f"\n[FAIL] {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print(f"\n[ERROR] {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
