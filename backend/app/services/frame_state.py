"""逐帧状态快照构造（纯函数，便于单测与复用）。

state 是一个小 JSON：

    {
      "version": 1,
      "mode": "fusion",
      "image": {"rgb": {...亮度/对比度/清晰度...}, "ir": {...}},
      "detection": {
          "output": {"count": 1, "max": 0.76, "top3_mean": 0.76},
          "rgb_raw": {...}, "ir_raw": {...}
      },
      "tracker": {"confirmed": 1, "tentative": 0, "static": 0, "alert_allowed": 1},
      "intrusion": {"hit": true, "region_ids": [41]}
    }
"""

from __future__ import annotations

from app.models.enums import DetectionMode
from app.services.imaging import ImageStats


def _image_stats(stats: ImageStats | None) -> dict | None:
    if stats is None:
        return None
    return {
        "brightness": round(stats.brightness, 3),
        "contrast": round(stats.contrast, 3),
        "sharpness": round(stats.sharpness, 3),
    }


def _score_summary(boxes) -> dict:
    scores = sorted(
        (float(getattr(b, "score", 0.0) or 0.0) for b in boxes),
        reverse=True,
    )
    if not scores:
        return {"count": 0, "max": None, "top3_mean": None}
    top = scores[:3]
    return {
        "count": len(scores),
        "max": round(scores[0], 4),
        "top3_mean": round(sum(top) / len(top), 4),
    }


def build_frame_state(
    *,
    mode: DetectionMode,
    mode_value: str | None = None,
    image_rgb: ImageStats | None = None,
    image_ir: ImageStats | None = None,
    output_boxes=(),
    rgb_raw_boxes=(),
    ir_raw_boxes=(),
    hits: dict | None = None,
    frame_index: int | None = None,
    image_source_frame: int | None = None,
    image_reused: bool = False,
    segment_index: int | None = None,
) -> dict:
    """构造一帧的 state JSON。

    output_boxes 是已过输出阈值/融合/tracker 的最终框；
    rgb_raw_boxes / ir_raw_boxes 是各模态检测器原始候选（用于看单模态置信度）。
    hits 是区域入侵命中的 mapping（key=region_id）。
    """
    hit_map = hits or {}
    states: dict[str, int] = {"confirmed": 0, "tentative": 0, "static": 0, "unknown": 0}
    allowed = 0
    for b in output_boxes:
        st = str(getattr(b, "track_state", "") or "unknown")
        if st not in states:
            st = "unknown"
        states[st] += 1
        if bool(getattr(b, "alert_allowed", False)):
            allowed += 1

    return {
        "version": 1,
        "frame_index": frame_index,
        "segment_index": segment_index,
        "image_source_frame": image_source_frame,
        "image_reused": bool(image_reused),
        "mode": mode_value or mode.value,
        "image": {
            "rgb": _image_stats(image_rgb),
            "ir": _image_stats(image_ir),
        },
        "detection": {
            "output": _score_summary(output_boxes),
            "rgb_raw": _score_summary(rgb_raw_boxes),
            "ir_raw": _score_summary(ir_raw_boxes),
        },
        "tracker": {
            "confirmed": states["confirmed"],
            "tentative": states["tentative"],
            "static": states["static"],
            "unknown": states["unknown"],
            "alert_allowed": allowed,
        },
        "intrusion": {
            "hit": bool(hit_map),
            "region_ids": sorted(int(k) for k in hit_map.keys()),
        },
    }
