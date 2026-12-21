"""双模态结果级融合的纯单元测试。"""
import unittest

from app.services.detector import Box
from app.services.fusion import FusionConfig, fuse_boxes, match_boxes


def box(x1, y1, x2, y2, score, source="rgb"):
    return Box(x1=x1, y1=y1, x2=x2, y2=y2, score=score,
               class_name="drone", source_modality=source)


class FusionTest(unittest.TestCase):
    def test_matched_pair_uses_rgb_geometry_and_or_score(self):
        rgb = [box(0.40, 0.40, 0.50, 0.50, 0.50, "rgb")]
        ir = [box(0.41, 0.40, 0.51, 0.50, 0.40, "ir")]
        out = fuse_boxes(rgb, ir, FusionConfig(output_conf=0.25))
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0].x1, 0.40)
        self.assertAlmostEqual(out[0].score, 0.70, places=3)
        self.assertEqual(out[0].source_modality, "fusion")

    def test_center_distance_fallback_when_iou_gate_is_strict(self):
        # Force IoU gate off; center distance should still pair weakly aligned boxes.
        rgb = [box(0.40, 0.40, 0.50, 0.50, 0.50)]
        ir = [box(0.42, 0.40, 0.52, 0.50, 0.30)]
        pairs = match_boxes(rgb, ir, FusionConfig(min_iou=0.95, max_dist=0.6))
        self.assertEqual(len(pairs), 1)

    def test_unmatched_kept_and_low_score_gated(self):
        rgb = [box(0.1, 0.1, 0.2, 0.2, 0.60)]
        ir = [box(0.7, 0.7, 0.8, 0.8, 0.20), box(0.9, 0.9, 0.99, 0.99, 0.10)]
        out = fuse_boxes(rgb, ir, FusionConfig(output_conf=0.25))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].score, 0.60)

    def test_or_score_boosts_both_weak(self):
        rgb = [box(0.4, 0.4, 0.5, 0.5, 0.20)]
        ir = [box(0.4, 0.4, 0.5, 0.5, 0.15)]
        out = fuse_boxes(rgb, ir, FusionConfig(output_conf=0.25))
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0].score, 0.32, places=3)
        self.assertGreaterEqual(out[0].score, 0.25)

    def test_no_match_returns_both_high_boxes(self):
        rgb = [box(0.1, 0.1, 0.2, 0.2, 0.6)]
        ir = [box(0.8, 0.8, 0.9, 0.9, 0.7, "ir")]
        out = fuse_boxes(rgb, ir, FusionConfig(output_conf=0.25))
        self.assertEqual(len(out), 2)
        self.assertEqual(sorted(round(b.score, 2) for b in out), [0.6, 0.7])


if __name__ == "__main__":
    unittest.main()
