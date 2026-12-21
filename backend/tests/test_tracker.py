"""traker 状态机的纯单元测试（不碰 DB/模型）。

运行：
    docker compose exec -T api python -m unittest discover -s tests -p "test_tracker.py" -v
"""

import unittest

from app.services.detector import Box
from app.services.tracker import SimpleTracker


def box(cx, cy, w=0.03, h=0.03, score=0.6, source="ir"):
    return Box(
        x1=cx - w / 2,
        y1=cy - h / 2,
        x2=cx + w / 2,
        y2=cy + h / 2,
        score=score,
        class_name="drone",
        source_modality=source,
    )


class TrackerTest(unittest.TestCase):
    def make(self, **kwargs):
        defaults = dict(
            confirm_hits=2,
            max_misses=3,
            gate_min=0.02,
            min_motion=0.003,
            high_score_confirm=0.65,
            tentative_score_scale=0.5,
            static_score_scale=0.3,
        )
        defaults.update(kwargs)
        return SimpleTracker(**defaults)

    def test_single_frame_hotspot_is_tentative_and_not_alertable(self):
        t = self.make()
        out = t.update([box(0.283, 0.608, score=0.389)], 0, 0)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].track_state, "tentative")
        self.assertFalse(out[0].alert_allowed)
        self.assertEqual(out[0].track_id, 1)
        self.assertAlmostEqual(out[0].track_score, 0.1945)

    def test_static_hotspot_never_becomes_alertable(self):
        t = self.make()
        outs = []
        for ts in (0, 200, 400, 600):
            outs = t.update([box(0.283, 0.608, score=0.389)], ts, ts // 200)
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0].track_state, "static")
        self.assertFalse(outs[0].alert_allowed)

    def test_moving_drone_becomes_confirmed(self):
        t = self.make()
        outs = []
        for i, ts in enumerate((0, 200, 400)):
            outs = t.update([box(0.20 + 0.04 * i, 0.40, score=0.55)], ts, i)
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0].track_state, "confirmed")
        self.assertTrue(outs[0].alert_allowed)
        self.assertEqual(outs[0].track_id, 1)

    def test_high_score_single_frame_still_tentative(self):
        t = self.make()
        out = t.update([box(0.5, 0.5, score=0.95)], 0, 0)
        self.assertEqual(out[0].track_state, "tentative")
        self.assertFalse(out[0].alert_allowed)

    def test_far_box_does_not_match_old_track(self):
        t = self.make()
        t.update([box(0.20, 0.20, score=0.5)], 0, 0)
        out = t.update([box(0.80, 0.80, score=0.5)], 200, 1)
        # 旧轨迹没有匹配上，只保留在内部作为 coast，不输出；
        # 新检测创建新轨迹，因此本帧只输出一个 tentative。
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].track_id, 2)
        self.assertEqual(out[0].track_state, "tentative")

    def test_track_is_removed_after_misses(self):
        t = self.make(max_misses=2)
        t.update([box(0.20, 0.20)], 0, 0)
        for i in range(1, 4):
            out = t.update([], i * 200, i)
        self.assertEqual(out, [])
        self.assertEqual(t.tracks, [])

    def test_source_modality_survives_export(self):
        t = self.make()
        out = t.update([box(0.3, 0.3, source="ir")], 0, 0)
        self.assertEqual(out[0].source_modality, "ir")


if __name__ == "__main__":
    unittest.main()
