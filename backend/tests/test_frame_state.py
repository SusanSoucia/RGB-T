"""逐帧 state 构造测试。"""

import unittest
from types import SimpleNamespace

from app.models.enums import DetectionMode
from app.services.frame_state import build_frame_state
from app.services.imaging import ImageStats


def box(score, state="confirmed", allowed=True):
    return SimpleNamespace(score=score, track_state=state, alert_allowed=allowed)


class FrameStateTests(unittest.TestCase):
    def test_build_state(self):
        s = build_frame_state(
            mode=DetectionMode.fusion,
            image_rgb=ImageStats(120.1234, 27.9876, 9.5678),
            image_ir=ImageStats(98.8, 43.1, 18.7),
            output_boxes=[box(0.76), box(0.5, "tentative", False)],
            rgb_raw_boxes=[box(0.52)],
            ir_raw_boxes=[box(0.34), box(0.18)],
            hits={41: object()},
            frame_index=272,
        )
        self.assertEqual(s["version"], 1)
        self.assertEqual(s["frame_index"], 272)
        self.assertEqual(s["mode"], "fusion")
        self.assertEqual(s["image"]["rgb"]["brightness"], 120.123)
        self.assertEqual(s["image"]["ir"]["sharpness"], 18.7)
        self.assertEqual(s["detection"]["output"]["count"], 2)
        self.assertEqual(s["detection"]["output"]["max"], 0.76)
        self.assertEqual(s["detection"]["output"]["top3_mean"], 0.63)
        self.assertEqual(s["detection"]["rgb_raw"]["max"], 0.52)
        self.assertEqual(s["detection"]["ir_raw"]["count"], 2)
        self.assertEqual(s["tracker"]["confirmed"], 1)
        self.assertEqual(s["tracker"]["tentative"], 1)
        self.assertEqual(s["tracker"]["alert_allowed"], 1)
        self.assertTrue(s["intrusion"]["hit"])
        self.assertEqual(s["intrusion"]["region_ids"], [41])

    def test_empty_boxes_and_no_hits(self):
        s = build_frame_state(
            mode=DetectionMode.rgb,
            image_rgb=ImageStats(100, 30, 120),
            ir_raw_boxes=[],
            hits={},
            frame_index=0,
        )
        self.assertEqual(s["detection"]["output"], {"count": 0, "max": None, "top3_mean": None})
        self.assertEqual(s["image"]["ir"], None)
        self.assertFalse(s["intrusion"]["hit"])
        self.assertEqual(s["intrusion"]["region_ids"], [])

    def test_top3_mean_only_uses_top3(self):
        s = build_frame_state(
            mode=DetectionMode.fusion,
            output_boxes=[box(0.1), box(0.9), box(0.5), box(0.7), box(0.3)],
        )
        self.assertEqual(s["detection"]["output"]["top3_mean"], 0.7)


if __name__ == "__main__":
    unittest.main()
