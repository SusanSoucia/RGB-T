"""双模态结果级融合（弱对齐感知）。

不是特征融合：两个单模态检测器独立推理，本模块只做框级 late fusion。

流程：
1. 两路候选框按 IoU + 中心距离 + 尺寸比做贪心一对一匹配；
2. 匹配对：几何坐标优先取 RGB（AVID RGB/IR 弱对齐，直接平均会偏移），
   置信度用独立证据 OR 融合：1-(1-rgb)(1-ir)；
3. 未匹配框保留（可通过配置单独降权）；
4. 跨模态/同模态重复框做 IoU-NMS；
5. 按输出阈值过滤。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from app.services.detector import Box


@dataclass
class FusionConfig:
    min_iou: float = 0.10
    max_dist: float = 0.60
    max_size_ratio: float = 2.5
    dist_weight: float = 0.5
    score_mode: str = "or"
    geometry: str = "rgb"
    boost: float = 0.10
    post_nms: float = 0.50
    output_conf: float = 0.25
    rgb_unmatched_scale: float = 1.0
    ir_unmatched_scale: float = 1.0


def _iou(a: Box, b: Box) -> float:
    ix1, iy1 = max(a.x1, b.x1), max(a.y1, b.y1)
    ix2, iy2 = min(a.x2, b.x2), min(a.y2, b.y2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = a.area + b.area - inter
    return inter / union if union > 0 else 0.0


def _pair_cost(r: Box, b: Box, cfg: FusionConfig):
    rc = r.center
    bc = b.center
    rd = math.hypot(r.x2 - r.x1, r.y2 - r.y1) or 1e-6
    bd = math.hypot(b.x2 - b.x1, b.y2 - b.y1) or 1e-6
    io = _iou(r, b)
    dist = math.hypot(rc[0] - bc[0], rc[1] - bc[1]) / max(rd, bd)
    wr = (r.x2 - r.x1) / max(1e-6, b.x2 - b.x1)
    hr = (r.y2 - r.y1) / max(1e-6, b.y2 - b.y1)
    size_ratio = max(wr, 1.0 / max(wr, 1e-6)) * max(hr, 1.0 / max(hr, 1e-6))
    ok = (io >= cfg.min_iou or dist <= cfg.max_dist) and size_ratio <= cfg.max_size_ratio
    if not ok:
        return None, io, dist
    cost = (1.0 - io) + cfg.dist_weight * min(dist, 2.0) + 0.1 * math.log(max(1.0, size_ratio))
    return cost, io, dist


@dataclass
class _Pair:
    cost: float
    i: int
    j: int
    iou: float
    dist: float


def match_boxes(rgb: list[Box], ir: list[Box], cfg: FusionConfig) -> list[_Pair]:
    pairs: list[_Pair] = []
    for i, r in enumerate(rgb):
        for j, b in enumerate(ir):
            cost, io, dist = _pair_cost(r, b, cfg)
            if cost is not None:
                pairs.append(_Pair(cost, i, j, io, dist))
    pairs.sort(key=lambda p: p.cost)
    used_r, used_i = set(), set()
    out: list[_Pair] = []
    for p in pairs:
        if p.i in used_r or p.j in used_i:
            continue
        used_r.add(p.i)
        used_i.add(p.j)
        out.append(p)
    return out


def _score(sr: float, si: float, cfg: FusionConfig) -> float:
    if cfg.score_mode == "or":
        return 1.0 - (1.0 - sr) * (1.0 - si)
    if cfg.score_mode == "max":
        return max(sr, si)
    if cfg.score_mode == "avg":
        return 0.5 * (sr + si)
    if cfg.score_mode == "boost":
        return max(sr, si) + cfg.boost * min(sr, si)
    return max(sr, si)


def _fuse_pair(r: Box, b: Box, cfg: FusionConfig) -> Box:
    high = r if r.score >= b.score else b
    if cfg.geometry == "wbf":
        wsum = max(1e-9, r.score + b.score)
        wr = r.score / wsum
        wi = b.score / wsum
        box = [r.x1 * wr + b.x1 * wi, r.y1 * wr + b.y1 * wi,
               r.x2 * wr + b.x2 * wi, r.y2 * wr + b.y2 * wi]
    else:
        # 弱对齐：几何以 RGB 为准，IR 只提供置信度/证据。
        box = [r.x1, r.y1, r.x2, r.y2]
    score = min(1.0, _score(r.score, b.score, cfg))
    return Box(
        x1=box[0], y1=box[1], x2=box[2], y2=box[3],
        score=score, class_name=high.class_name,
        source_modality="fusion",
    )


def fuse_boxes(rgb: list[Box], ir: list[Box], cfg: FusionConfig | None = None) -> list[Box]:
    cfg = cfg or FusionConfig()
    pairs = match_boxes(rgb, ir, cfg)
    used_r = {p.i for p in pairs}
    used_i = {p.j for p in pairs}
    out: list[Box] = []
    for p in pairs:
        out.append(_fuse_pair(rgb[p.i], ir[p.j], cfg))
    for i, r in enumerate(rgb):
        if i not in used_r:
            s = min(1.0, r.score * cfg.rgb_unmatched_scale)
            if s >= cfg.output_conf:
                out.append(Box(r.x1, r.y1, r.x2, r.y2, s, r.class_name, r.source_modality))
    for j, b in enumerate(ir):
        if j not in used_i:
            s = min(1.0, b.score * cfg.ir_unmatched_scale)
            if s >= cfg.output_conf:
                out.append(Box(b.x1, b.y1, b.x2, b.y2, s, b.class_name, b.source_modality))
    if cfg.post_nms > 0:
        merged = sorted(out, key=lambda b: -b.score)
        kept: list[Box] = []
        for b in merged:
            if all(_iou(b, k) < cfg.post_nms for k in kept):
                kept.append(b)
        out = kept
    else:
        out.sort(key=lambda b: -b.score)
    # final output gate: no low-confidence box reaches tracker/UI/alerts
    return [b for b in out if b.score >= cfg.output_conf]
