"""轻量轨迹/预测辅助层（feature/predictive-roi-tracking）。

只做三件事：
1. 把逐帧检测框关联成轨迹；
2. 用常数速度预测下一帧中心，给后续关联/轨迹显示用；
3. 给框打上 track_state / alert_allowed，禁止单帧 tentatives 触发告警。

刻意不依赖 numpy / scipy / torch：这里是纯状态机，CPU 开销可以忽略。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from math import hypot

from app.core.config import settings
from app.services.detector import Box


@dataclass
class Track:
    id: int
    box: Box
    state: str = "tentative"  # tentative / confirmed / static / lost
    hits: int = 1
    misses: int = 0
    age: int = 1
    # 速度
    vx: float = 0.0
    vy: float = 0.0
    last_ts_ms: int | None = None
    first_ts_ms: int | None = None
    last_score: float = 0.0
    motion_score: float = 0.0
    history: list[tuple[int, float, float]] = field(default_factory=list)

    @property
    def center(self) -> tuple[float, float]:
        return self.box.center

    @property
    def alert_allowed(self) -> bool:
        return self.state == "confirmed" and self.hits >= 2

    def predict_center(self, ts_ms: int) -> tuple[float, float]:
        """常数速度预测；时间戳缺失/倒退时退化为当前位置。"""
        cx, cy = self.center
        if self.last_ts_ms is None:
            return cx, cy
        dt = max(0.001, (ts_ms - self.last_ts_ms) / 1000.0)
        return cx + self.vx * dt, cy + self.vy * dt

    def predicted_box(self, ts_ms: int) -> Box:
        cx, cy = self.predict_center(ts_ms)
        w = self.box.x2 - self.box.x1
        h = self.box.y2 - self.box.y1
        return replace(
            self.box,
            x1=max(0.0, cx - w / 2),
            y1=max(0.0, cy - h / 2),
            x2=min(1.0, cx + w / 2),
            y2=min(1.0, cy + h / 2),
        )


class SimpleTracker:
    """贪心最近邻 + 常数速度的极简跟踪器。

    对 8–16px 小目标，IoU 经常为 0，因此关联主用中心距离，IoU 只做兜底。
    """

    def __init__(
        self,
        confirm_hits: int | None = None,
        max_misses: int | None = None,
        gate_min: float | None = None,
        min_motion: float | None = None,
        high_score_confirm: float | None = None,
        tentative_score_scale: float | None = None,
        static_score_scale: float | None = None,
        max_history: int = 30,
    ) -> None:
        self.confirm_hits = max(2, int(confirm_hits if confirm_hits is not None else settings.track_confirm_hits))
        self.max_misses = max(1, int(max_misses if max_misses is not None else settings.track_max_misses))
        self.gate_min = float(gate_min if gate_min is not None else settings.track_gate_min)
        self.min_motion = float(min_motion if min_motion is not None else settings.track_min_motion)
        self.high_score_confirm = float(
            high_score_confirm if high_score_confirm is not None else settings.track_high_score_confirm
        )
        self.tentative_score_scale = float(
            tentative_score_scale if tentative_score_scale is not None else settings.track_tentative_score_scale
        )
        self.static_score_scale = float(
            static_score_scale if static_score_scale is not None else settings.track_static_score_scale
        )
        self.max_history = max(2, max_history)
        self.tracks: list[Track] = []
        self._next_id = 1

    # ------------------------------------------------------------------
    def update(self, boxes: list[Box], ts_ms: int | None, frame_index: int) -> list[Box]:
        """更新轨迹并返回带轨迹字段的**实际检测框**。

        只返回本帧真实检测到的框；coast（预测但未检出）不返回，避免伪告警。
        """
        ts = int(ts_ms if ts_ms is not None else frame_index * 40)  # 兜底 25fps
        matches: dict[int, int] = {}  # track index -> box index

        # 1) 关联：中心距离优先，距离过大再用 IoU 兜底
        pairs: list[tuple[float, int, int]] = []
        for ti, tr in enumerate(self.tracks):
            # ti 是 self.tracks 的索引，tr 是 Track 对象
            if tr.state == "lost":
                continue
            pred_cx, pred_cy = tr.predict_center(ts)
            dt = max(0.001, (ts - tr.last_ts_ms) / 1000.0) if tr.last_ts_ms is not None else 0.04
            size = max(tr.box.x2 - tr.box.x1, tr.box.y2 - tr.box.y1)
            gate = max(
                self.gate_min,
                2.0 * size,
                1.5 * hypot(tr.vx, tr.vy) * dt,
                size * 1.5,
            )
            for bi, b in enumerate(boxes):
                cx, cy = b.center
                dist = hypot(cx - pred_cx, cy - pred_cy)
                iou_v = _iou(tr.box, b)
                if dist <= gate or iou_v >= 0.05:
                    # 距离优先；IoU 只作为同距离时的轻微加权
                    pairs.append((dist - 0.01 * iou_v, ti, bi))

        used_t, used_b = set(), set()
        for _, ti, bi in sorted(pairs):
            if ti in used_t or bi in used_b:
                continue
            matches[ti] = bi
            used_t.add(ti)
            used_b.add(bi)

        # 2) 更新已匹配轨迹；未匹配轨迹累计 misses，超限删除
        outputs: list[Box] = []
        active: list[Track] = []
        for ti, tr in enumerate(self.tracks):
            if ti in matches:
                b = boxes[matches[ti]]
                dt = max(0.001, (ts - tr.last_ts_ms) / 1000.0) if tr.last_ts_ms is not None else 0.04
                old_cx, old_cy = tr.center
                new_cx, new_cy = b.center
                raw_vx = (new_cx - old_cx) / dt
                raw_vy = (new_cy - old_cy) / dt
                if tr.hits <= 1:
                    tr.vx, tr.vy = raw_vx, raw_vy
                else:
                    # 平滑，降低单帧抖动对预测的影响
                    tr.vx = 0.5 * tr.vx + 0.5 * raw_vx
                    tr.vy = 0.5 * tr.vy + 0.5 * raw_vy

                tr.box = replace(b, source_modality=b.source_modality)
                tr.hits += 1
                tr.misses = 0
                tr.age += 1
                tr.last_ts_ms = ts
                tr.first_ts_ms = tr.first_ts_ms if tr.first_ts_ms is not None else ts
                tr.last_score = b.score
                tr.history.append((ts, new_cx, new_cy))
                tr.history = tr.history[-self.max_history :]
                tr.motion_score = _motion_score(tr.history)

                if tr.hits >= self.confirm_hits:
                    if tr.motion_score >= self.min_motion or tr.last_score >= self.high_score_confirm:
                        tr.state = "confirmed"
                    else:
                        tr.state = "static"
                else:
                    tr.state = "tentative"

                outputs.append(self._export(tr, b))
                active.append(tr)
            else:
                tr.misses += 1
                if tr.misses > self.max_misses:
                    tr.state = "lost"
                    continue
                # 保留在 active 里供下一帧预测；不输出 coast，避免伪告警
                active.append(tr)

        # 3) 未匹配检测：新建 tentative 轨迹
        for bi, b in enumerate(boxes):
            if bi in used_b:
                continue
            tr = Track(
                id=self._next_id,
                box=b,
                last_ts_ms=ts,
                first_ts_ms=ts,
                last_score=b.score,
                history=[(ts, *b.center)],
            )
            self._next_id += 1
            outputs.append(self._export(tr, b))
            active.append(tr)

        self.tracks = active
        return outputs

    # ------------------------------------------------------------------
    def snapshot(self) -> list[dict]:
        """给 WS/前端轨迹显示用的轻量快照。"""
        return [
            {
                "track_id": tr.id,
                "state": tr.state,
                "score": tr.last_score,
                "motion": round(tr.motion_score, 5),
                "box": {
                    "x1": tr.box.x1, "y1": tr.box.y1,
                    "x2": tr.box.x2, "y2": tr.box.y2,
                },
                "history": [
                    {"ts_ms": ts, "cx": round(cx, 5), "cy": round(cy, 5)}
                    for ts, cx, cy in tr.history
                ],
            }
            for tr in self.tracks
            if tr.state != "lost"
        ]

    def _export(self, tr: Track, b: Box) -> Box:
        if tr.state == "confirmed":
            scale = 1.0
        elif tr.state == "static":
            scale = self.static_score_scale
        else:
            scale = self.tentative_score_scale
        return replace(
            b,
            source_modality=b.source_modality,
            track_id=tr.id,
            track_state=tr.state,
            track_score=round(min(1.0, b.score * scale), 4),
            alert_allowed=tr.alert_allowed,
        )


def _iou(a: Box, b: Box) -> float:
    ix1, iy1 = max(a.x1, b.x1), max(a.y1, b.y1)
    ix2, iy2 = min(a.x2, b.x2), min(a.y2, b.y2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    union = a.area + b.area - inter
    return inter / union if union > 0 else 0.0


def _motion_score(history: list[tuple[int, float, float]]) -> float:
    if len(history) < 2:
        return 0.0
    ts0, x0, y0 = history[0]
    ts1, x1, y1 = history[-1]
    dt = max(0.001, (ts1 - ts0) / 1000.0)
    return hypot(x1 - x0, y1 - y0) / dt
