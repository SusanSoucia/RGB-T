"""自适应模态选择器测试。"""

import unittest

from app.models.enums import DetectionMode
from app.services.imaging import ImageStats
from app.services.selector import (
    ModeDecision,
    decide_mode,
    evaluate_segment,
    probe_confidence,
    refine_mode,
    validate_manual_mode,
)


def stats(brightness=120.0, contrast=30.0, sharpness=120.0):
    return ImageStats(brightness=brightness, contrast=contrast, sharpness=sharpness)


class SelectorTests(unittest.TestCase):
    def test_only_rgb(self):
        d = decide_mode(has_rgb=True, has_ir=False, stats_rgb=stats())
        self.assertEqual(d.mode, DetectionMode.rgb)
        self.assertIn("红外通道缺失", d.reason)

    def test_only_ir(self):
        d = decide_mode(has_rgb=False, has_ir=True)
        self.assertEqual(d.mode, DetectionMode.ir)
        self.assertIn("可见光通道缺失", d.reason)

    def test_good_rgb_uses_rgb(self):
        d = decide_mode(
            has_rgb=True, has_ir=True,
            stats_rgb=stats(), stats_ir=stats(brightness=100, contrast=45, sharpness=150),
        )
        self.assertEqual(d.mode, DetectionMode.rgb)
        self.assertEqual(d.evidence["sample_count"], 1)
        self.assertIn("stats_rgb", d.evidence)
        self.assertIn("stats_ir", d.evidence)

    def test_dark_rgb_good_ir_uses_ir(self):
        d = decide_mode(
            has_rgb=True, has_ir=True,
            stats_rgb=stats(brightness=20, contrast=15, sharpness=80),
            stats_ir=stats(brightness=100, contrast=45, sharpness=150),
        )
        self.assertEqual(d.mode, DetectionMode.ir)
        self.assertTrue(d.evidence["ir_quality"]["usable"])

    def test_dark_rgb_bad_ir_falls_back_to_fusion(self):
        d = decide_mode(
            has_rgb=True, has_ir=True,
            stats_rgb=stats(brightness=20, contrast=15, sharpness=80),
            stats_ir=stats(brightness=100, contrast=5, sharpness=150),
        )
        self.assertEqual(d.mode, DetectionMode.fusion)
        self.assertFalse(d.evidence["ir_quality"]["contrast_ok"])
        self.assertIn("红外质量不足", d.reason)

    def test_dark_rgb_blurry_ir_falls_back_to_fusion(self):
        d = decide_mode(
            has_rgb=True, has_ir=True,
            stats_rgb=stats(brightness=20, contrast=15, sharpness=80),
            stats_ir=stats(brightness=100, contrast=45, sharpness=1),
        )
        self.assertEqual(d.mode, DetectionMode.fusion)
        self.assertFalse(d.evidence["ir_quality"]["sharpness_ok"])

    def test_bad_rgb_quality_uses_fusion(self):
        d = decide_mode(
            has_rgb=True, has_ir=True,
            stats_rgb=stats(brightness=120, contrast=20, sharpness=60),
            stats_ir=stats(brightness=100, contrast=45, sharpness=150),
        )
        self.assertEqual(d.mode, DetectionMode.fusion)
        self.assertIn("对比度低", d.reason)
        self.assertIn("清晰度低", d.reason)

    def test_bad_rgb_and_bad_ir_still_fusion(self):
        d = decide_mode(
            has_rgb=True, has_ir=True,
            stats_rgb=stats(brightness=120, contrast=20, sharpness=60),
            stats_ir=stats(brightness=100, contrast=3, sharpness=2),
        )
        self.assertEqual(d.mode, DetectionMode.fusion)

    def test_avid_like_stats_still_fusion(self):
        # AVID 原始帧典型值：亮度正常、对比度正常、清晰度 72 < 100
        d = decide_mode(
            has_rgb=True, has_ir=True,
            stats_rgb=stats(brightness=124.7, contrast=27.9, sharpness=72.0),
            stats_ir=stats(brightness=99.6, contrast=43.0, sharpness=148.6),
            sample_count=5,
        )
        self.assertEqual(d.mode, DetectionMode.fusion)
        self.assertEqual(d.evidence["sample_count"], 5)

    def test_dark_without_ir_stats_keeps_legacy_ir(self):
        d = decide_mode(
            has_rgb=True, has_ir=True,
            stats_rgb=stats(brightness=20, contrast=15, sharpness=80),
            stats_ir=None,
        )
        self.assertEqual(d.mode, DetectionMode.ir)


class ImageStatsTests(unittest.TestCase):
    def test_median(self):
        xs = [stats(brightness=10, contrast=1, sharpness=100),
              stats(brightness=30, contrast=3, sharpness=300),
              stats(brightness=20, contrast=2, sharpness=200)]
        m = ImageStats.median(xs)
        self.assertEqual((m.brightness, m.contrast, m.sharpness), (20.0, 2.0, 200.0))

    def test_median_even_and_empty(self):
        m = ImageStats.median([stats(brightness=10, contrast=1, sharpness=100),
                               stats(brightness=30, contrast=3, sharpness=300)])
        self.assertEqual((m.brightness, m.contrast, m.sharpness), (20.0, 2.0, 200.0))
        self.assertIsNone(ImageStats.median([]))


class ManualModeTests(unittest.TestCase):
    def test_manual_missing_ir_raises(self):
        from app.core.errors import ApiError
        with self.assertRaises(ApiError):
            validate_manual_mode(DetectionMode.ir, has_rgb=True, has_ir=False)
        with self.assertRaises(ApiError):
            validate_manual_mode(DetectionMode.fusion, has_rgb=True, has_ir=False)
        with self.assertRaises(ApiError):
            validate_manual_mode(DetectionMode.rgb, has_rgb=False, has_ir=True)

    def test_manual_available_ok(self):
        validate_manual_mode(DetectionMode.rgb, has_rgb=True, has_ir=False)
        validate_manual_mode(DetectionMode.ir, has_rgb=True, has_ir=True)
        validate_manual_mode(DetectionMode.fusion, has_rgb=True, has_ir=True)


def probe(max_score):
    return {"detection": {"output": {"max": max_score}}}


class ConfidenceFeedbackTests(unittest.TestCase):
    def test_probe_confidence(self):
        c = probe_confidence([probe(0.2), probe(None), probe(0.6)])
        self.assertEqual(c["frames"], 3)
        self.assertEqual(c["mean_max_score"], 0.2667)
        self.assertEqual(c["max_score"], 0.6)
        self.assertEqual(c["box_frames"], 2)

    def test_low_conf_rgb_upgrades_to_fusion(self):
        d = ModeDecision(DetectionMode.rgb, "quality ok", {})
        out = refine_mode(
            d,
            probe_states=[probe(0.1), probe(0.2), probe(0.15)],
            has_rgb=True,
            has_ir=True,
            stats_ir=stats(contrast=45, sharpness=150),
        )
        self.assertEqual(out.mode, DetectionMode.fusion)
        self.assertTrue(out.evidence["confidence_feedback"]["switched"])
        self.assertEqual(out.evidence["confidence_feedback"]["from"], "rgb")

    def test_high_conf_rgb_stays(self):
        d = ModeDecision(DetectionMode.rgb, "quality ok", {})
        out = refine_mode(
            d,
            probe_states=[probe(0.7), probe(0.6), probe(0.65)],
            has_rgb=True,
            has_ir=True,
            stats_ir=stats(contrast=45, sharpness=150),
        )
        self.assertEqual(out.mode, DetectionMode.rgb)
        self.assertFalse(out.evidence["confidence_feedback"]["switched"])

    def test_low_conf_rgb_with_bad_ir_stays(self):
        d = ModeDecision(DetectionMode.rgb, "quality ok", {})
        out = refine_mode(
            d,
            probe_states=[probe(0.1), probe(0.2)],
            has_rgb=True,
            has_ir=True,
            stats_ir=stats(contrast=3, sharpness=1),
        )
        self.assertEqual(out.mode, DetectionMode.rgb)
        self.assertFalse(out.evidence["confidence_feedback"]["switched"])

    def test_low_conf_ir_upgrades_to_fusion(self):
        d = ModeDecision(DetectionMode.ir, "dark", {})
        out = refine_mode(
            d,
            probe_states=[probe(0.1)],
            has_rgb=True,
            has_ir=True,
            stats_ir=stats(contrast=45, sharpness=150),
        )
        self.assertEqual(out.mode, DetectionMode.fusion)

    def test_fusion_stays(self):
        d = ModeDecision(DetectionMode.fusion, "initial fusion", {})
        out = refine_mode(
            d,
            probe_states=[probe(0.1)],
            has_rgb=True,
            has_ir=True,
            stats_ir=stats(contrast=45, sharpness=150),
        )
        self.assertEqual(out.mode, DetectionMode.fusion)
        self.assertFalse(out.evidence["confidence_feedback"]["switched"])


def seg_state(score, rgb=(120.0, 30.0, 120.0), ir=(100.0, 45.0, 150.0)):
    return {
        "image": {
            "rgb": {"brightness": rgb[0], "contrast": rgb[1], "sharpness": rgb[2]},
            "ir": {"brightness": ir[0], "contrast": ir[1], "sharpness": ir[2]},
        },
        "detection": {"output": {"max": score}},
    }


class SegmentPolicyTests(unittest.TestCase):
    def test_rgb_low_conf_needs_two_segments_and_dwell(self):
        states = [seg_state(0.1), seg_state(0.2), seg_state(None)]
        first = evaluate_segment(
            DetectionMode.rgb,
            segment_states=states,
            has_rgb=True,
            has_ir=True,
            frames_since_switch=25,
            segment_index=0,
        )
        self.assertFalse(first["switched"])
        self.assertEqual(first["mode"], DetectionMode.rgb)
        self.assertEqual(first["pending_mode"], DetectionMode.fusion)
        self.assertEqual(first["pending_count"], 1)

        second = evaluate_segment(
            DetectionMode.rgb,
            segment_states=states,
            has_rgb=True,
            has_ir=True,
            pending_mode=first["pending_mode"],
            pending_count=first["pending_count"],
            frames_since_switch=50,
            segment_index=1,
        )
        self.assertTrue(second["switched"])
        self.assertEqual(second["mode"], DetectionMode.fusion)
        self.assertEqual(second["pending_count"], 0)

    def test_dwell_blocks_early_switch(self):
        states = [seg_state(0.1)]
        first = evaluate_segment(
            DetectionMode.rgb, segment_states=states, has_rgb=True, has_ir=True,
            frames_since_switch=25,
        )
        second = evaluate_segment(
            DetectionMode.rgb, segment_states=states, has_rgb=True, has_ir=True,
            pending_mode=first["pending_mode"], pending_count=first["pending_count"],
            frames_since_switch=25,
        )
        self.assertFalse(second["switched"])
        self.assertEqual(second["mode"], DetectionMode.rgb)
        self.assertEqual(second["pending_count"], 2)

    def test_rgb_high_conf_stays(self):
        out = evaluate_segment(
            DetectionMode.rgb, segment_states=[seg_state(0.8)], has_rgb=True,
            has_ir=True, frames_since_switch=100,
        )
        self.assertEqual(out["mode"], DetectionMode.rgb)
        self.assertFalse(out["switched"])

    def test_fusion_high_conf_can_downgrade_to_rgb(self):
        states = [seg_state(0.8), seg_state(0.75), seg_state(0.7)]
        first = evaluate_segment(
            DetectionMode.fusion, segment_states=states, has_rgb=True,
            has_ir=True, frames_since_switch=100,
        )
        self.assertEqual(first["candidate"], DetectionMode.rgb)
        self.assertFalse(first["switched"])
        second = evaluate_segment(
            DetectionMode.fusion, segment_states=states, has_rgb=True,
            has_ir=True, pending_mode=first["pending_mode"],
            pending_count=first["pending_count"], frames_since_switch=125,
        )
        self.assertTrue(second["switched"])
        self.assertEqual(second["mode"], DetectionMode.rgb)

    def test_fusion_mid_conf_keeps_fusion(self):
        out = evaluate_segment(
            DetectionMode.fusion, segment_states=[seg_state(0.5)], has_rgb=True,
            has_ir=True, frames_since_switch=100,
        )
        self.assertEqual(out["mode"], DetectionMode.fusion)
        self.assertFalse(out["switched"])

    def test_dark_segment_can_select_ir(self):
        states = [seg_state(0.8, rgb=(20, 10, 10), ir=(100, 45, 150))]
        out = evaluate_segment(
            DetectionMode.fusion, segment_states=states, has_rgb=True,
            has_ir=True, frames_since_switch=100,
        )
        self.assertEqual(out["candidate"], DetectionMode.ir)


if __name__ == "__main__":
    unittest.main()
