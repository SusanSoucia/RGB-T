"""用任务 150 的真实检测结果回放 tracker，验证第 5 帧不再告警。

不写 DB；只读 detections / regions。
"""

from collections import defaultdict

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models.detect import Detection
from app.models.region import Region
from app.services.detector import Box
from app.services.intrusion import region_contains
from app.services.tracker import SimpleTracker

TASK_ID = 150
MEDIA_ID = 121


def main():
    db = SessionLocal()
    try:
        rows = db.scalars(
            select(Detection)
            .where(Detection.task_id == TASK_ID)
            .order_by(Detection.frame_index, Detection.id)
        ).all()
        regions = db.scalars(
            select(Region).where(Region.media_id == MEDIA_ID, Region.is_active.is_(True))
        ).all()
        by_frame = defaultdict(list)
        for r in rows:
            by_frame[r.frame_index].append(
                Box(
                    x1=r.x1, y1=r.y1, x2=r.x2, y2=r.y2,
                    score=r.score, class_name=r.class_name,
                    source_modality="unknown",
                )
            )

        tr = SimpleTracker()
        before = after = 0
        for fi in sorted(by_frame):
            ts = int(fi / 25.0 * 1000)
            out = tr.update(by_frame[fi], ts, fi)
            for b in out:
                for r in regions:
                    if region_contains(r.points, *b.center):
                        before += 1
                        if b.alert_allowed:
                            after += 1
                        if fi == 5:
                            print(
                                f"frame5 detection score={b.score:.3f} "
                                f"center={b.center} state={b.track_state} "
                                f"allowed={b.alert_allowed} track={b.track_id}"
                            )
        print(f"raw_region_hits={before}  confirmed_region_hits={after}")
        print(f"active_tracks={len(tr.tracks)}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
