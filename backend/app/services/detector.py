"""推理适配层。

**这是整个后端里唯一知道"模型怎么跑"的地方。** 换模型、换框架、换成假的，
只改这一个文件，上层（pipeline/api）一行都不用动。

两种实现：
- `StubDetector`         —— 假检测器。模型还没训好时用它把系统跑通，
                             输出是**确定性的**（同一帧每次结果一样），方便测试和联调。
- `UltralyticsDetector` —— 真检测器，调用 `ml.infer.UAVDetector` 加载权重。

切换方式：环境变量 `DETECTOR_BACKEND=stub|ultralytics`（见 config.py）。
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Protocol

import numpy as np

from app.core.config import settings

logger = logging.getLogger(__name__)


@dataclass
class Box:
    """归一化检测框。与数据库 detections 表的坐标约定一致。"""

    x1: float
    y1: float
    x2: float
    y2: float
    score: float
    class_name: str = "uav"
    # 轨迹/来源字段：默认为空，开启 tracking 后由 SimpleTracker 填充。
    # 不落库前不会改变现有行为。
    source_modality: str = ""
    track_id: int | None = None
    track_state: str = ""
    track_score: float | None = None
    alert_allowed: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)


class Detector(Protocol):
    name: str

    def detect(
        self, image_bgr: np.ndarray, modality: str = "rgb", frame_index: int = 0
    ) -> list[Box]: ...


def _clip(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


class StubDetector:
    """假检测器：不加载任何权重，产出确定性的"像样"的框。

    设计目的是让系统**今天就能端到端跑通**。它刻意做出三种情况，
    好让"无目标 / 区域外目标 / 区域侵入"三种页面状态都能被验证到：

    - `frame_index % 7 == 0` 且 `frame_index != 0` → 该帧无目标
    - `frame_index % 5 == 0` → 该帧 2 个目标
    - 其它                  → 该帧 1 个目标

    注意 `frame_index != 0` 这个例外：单张图片的帧号恒为 0，
    如果 0 也返回空，图片场景就永远测不出目标了。

    位置由帧号推导，所以同一帧重跑结果完全一致——这对回归测试很重要。
    """

    name = "stub"

    def detect(
        self, image_bgr: np.ndarray, modality: str = "rgb", frame_index: int = 0
    ) -> list[Box]:
        if frame_index != 0 and frame_index % 7 == 0:
            return []

        count = 2 if frame_index % 5 == 0 else 1
        boxes: list[Box] = []
        shift = 100 if modality == "ir" else 0  # 红外给一点位移，模拟两路不完全重合

        for k in range(count):
            seed = (frame_index * 37 + k * 13 + shift) % 100
            cx = 0.15 + 0.70 * (seed / 100.0)
            cy = 0.20 + 0.60 * (((seed * 7) % 100) / 100.0)
            w = 0.10 + 0.02 * (seed % 5)
            h = w * 0.9
            score = 0.55 + 0.40 * (((seed * 3) % 100) / 100.0)

            x1, y1 = _clip(cx - w / 2), _clip(cy - h / 2)
            x2, y2 = _clip(cx + w / 2), _clip(cy + h / 2)
            if x2 - x1 <= 1e-6 or y2 - y1 <= 1e-6:
                continue
            boxes.append(
                Box(
                    x1=x1, y1=y1, x2=x2, y2=y2,
                    score=round(score, 4),
                    source_modality=modality,
                )
            )
        return boxes


class UltralyticsDetector:
    """真检测器。权重没准备好时会抛出明确的错误，而不是静默返回空。"""

    name = "ultralytics"

    def __init__(self, weights: str, imgsz: int | None = None) -> None:
        if not weights:
            from app.core.errors import ApiError

            raise ApiError(
                "MODEL_NOT_LOADED",
                "未配置模型权重（RGB_WEIGHTS / IR_WEIGHTS）",
                503,
            )
        from ml.infer import UAVDetector  # 延迟导入：没有 torch 时不影响其他接口

        self._det = UAVDetector(
            weights,
            imgsz=imgsz or settings.default_imgsz,
            # 候选阈值低于输出阈值；融合阶段会按 default_confidence 再过滤。
            conf=min(settings.default_confidence, settings.fusion_candidate_confidence),
            iou=settings.default_iou,
            device=settings.detect_device,  # 不再写死 "0"：容器里可能是 CPU
            half=settings.detect_half,      # CPU 上必须 False
        )

    def detect(
        self, image_bgr: np.ndarray, modality: str = "rgb", frame_index: int = 0
    ) -> list[Box]:
        raw = self._det.detect(image_bgr)
        return [
            Box(
                x1=b.x1, y1=b.y1, x2=b.x2, y2=b.y2,
                score=b.score, class_name=b.class_name,
                source_modality=modality,
            )
            for b in raw
        ]


_detectors: dict[str, Detector] = {}


def get_detector(modality: str = "rgb") -> Detector:
    """按配置返回检测器（进程内按模态缓存）。

    缓存很关键：`UAVDetector.__init__` 里有 2 次预热推理，
    每次重新构造要多花约 1 秒，不能每个任务都重建。
    """
    if settings.detector_backend == "stub":
        if "stub" not in _detectors:
            _detectors["stub"] = StubDetector()
        return _detectors["stub"]

    # 真实后端：RGB 和 IR 是两份权重，不能共用一个实例
    weights = settings.ir_weights if modality == "ir" else settings.rgb_weights
    if not weights:
        # 这个模态还没训模型：回落到假检测器，而不是让整个任务失败。
        # （比如现在只有热红外模型，可见光还没训）
        if "stub" not in _detectors:
            logger.warning("模态 %s 未配置权重，回落到 StubDetector", modality)
            _detectors["stub"] = StubDetector()
        return _detectors["stub"]

    if modality not in _detectors:
        # 分辨率必须跟训练时一致：热红外 640、可见光 960。
        # 用一个全局 imgsz 会有一个模态被拉到不匹配的尺度上，精度掉几个点。
        imgsz = settings.ir_imgsz if modality == "ir" else settings.rgb_imgsz
        _detectors[modality] = UltralyticsDetector(weights, imgsz=imgsz)
    return _detectors[modality]


def reset_detector() -> None:
    """测试用：清掉缓存，让配置变更生效。"""
    _detectors.clear()


def warmup_detectors() -> None:
    """启动时预热：把"第一次推理"的十几秒从首个任务里挪到服务启动阶段。

    为什么需要：`UAVDetector.__init__` 会加载权重并做 2 次预热推理，CUDA
    上下文初始化 + cuDNN autotune 首次可能耗时 10–20 秒。如果不在启动时做，
    用户提交的第一个任务会先卡这么久才开始出帧——实测首个 frame 延迟 23.7s，
    而任务本身只有 33s，体感极差。

    失败不影响启动：权重没配好/没有 GPU 时只打日志，任务运行期再回落到
    stub 或报 MODEL_NOT_LOADED。
    """
    import numpy as np

    for modality in ("rgb", "ir"):
        weights = settings.ir_weights if modality == "ir" else settings.rgb_weights
        if not weights:
            continue
        try:
            det = get_detector(modality)
            # 正式预热：走一次完整 detect，覆盖预处理 + 推理 + 后处理
            det.detect(np.zeros((256, 320, 3), dtype=np.uint8), modality, 0)
            logger.info("检测器 %s 预热完成", modality)
        except Exception:  # noqa: BLE001
            logger.exception("检测器 %s 预热失败（任务运行期会再试）", modality)


def _iou(a: Box, b: Box) -> float:
    ix1, iy1 = max(a.x1, b.x1), max(a.y1, b.y1)
    ix2, iy2 = min(a.x2, b.x2), min(a.y2, b.y2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    union = a.area + b.area - inter
    return inter / union if union > 0 else 0.0


def merge_boxes(
    boxes_rgb: list[Box], boxes_ir: list[Box], iou_threshold: float = 0.5
) -> list[Box]:
    """结果级融合的最小实现：两路框按 IoU 去重，保留分高的那个。

    注意：这只是"结果级融合"的草案（README §7.2 里最简单的路线），
    不是特征级融合。好处是**零训练成本**，单模态模型训好就能直接用。
    """
    merged = sorted(boxes_rgb + boxes_ir, key=lambda b: -b.score)
    kept: list[Box] = []
    for b in merged:
        if all(_iou(b, k) < iou_threshold for k in kept):
            kept.append(b)
    return kept
