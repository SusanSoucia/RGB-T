"""回填历史任务的 tracker 字段（track_id / track_state / alert_allowed）。

用于已经跑完、但检测表还没有轨迹字段的任务。只更新 detections，不改 alerts。
用法：
    docker compose exec api python -m app.scripts.backfill_track_fields --task 171
"""
from __future__ import annotations

import argparse
from collections import defaultdict

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models.detect import Detection
from app.services.detector import Box
from app.services.tracker import SimpleTracker


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", type=int, required=True)
    args = ap.parse_args()

    db = SessionLocal()
    try:
        rows = db.scalars(
            select(Detection).where(Detection.task_id == args.task).order_by(Detection.frame_index, Detection.id)
        ).all()
        by_frame: dict[int, list[Detection]] = defaultdict(list)
        for r in rows:
            by_frame[r.frame_index].append(r)

        tracker = SimpleTracker()
        updated = 0
        states: dict[str, int] = defaultdict(int)
        for fi in sorted(by_frame):
            frame_rows = by_frame[fi]
            boxes = [
                Box(
                    x1=r.x1, y1=r.y1, x2=r.x2, y2=r.y2,
                    score=r.score, class_name=r.class_name,
                    source_modality=str(r.ref_modality.value if hasattr(r.ref_modality, "value") else r.ref_modality),
                )
                for r in frame_rows
            ]
            ts = frame_rows[0].frame_ts_ms
            if ts is None:
                ts = int(fi / 25.0 * 1000)
            out = tracker.update(boxes, int(ts), fi)

            # tracker 输出顺序是“已匹配轨迹 + 新轨迹”，不保证与输入行顺序一致；
            # 用几何/分数做精确 key 匹配后回填。
            pending = defaultdict(list)
            for r in frame_rows:
                pending[(round(r.x1, 6), round(r.y1, 6), round(r.x2, 6), round(r.y2, 6), round(r.score, 6))].append(r)
            for b in out:
                key = (round(b.x1, 6), round(b.y1, 6), round(b.x2, 6), round(b.y2, 6), round(b.score, 6))
                if pending.get(key):
                    r = pending[key].pop()
                    r.track_id = b.track_id
                    r.track_state = b.track_state or ""
                    r.alert_allowed = bool(b.alert_allowed)
                    updated += 1
                    states[r.track_state or "legacy"] += 1
                else:
                    print(f"[warn] frame {fi}: no row for track {b.track_id} {key}")
        db.commit()
        print(f"task {args.task}: updated {updated}/{len(rows)} detections; states={dict(states)}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
