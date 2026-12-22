"""自适应模态选择。

当前是**规则式**选择器：依据可见光/红外的多帧质量统计 + 模态可用性。
后续要升级成学习式选择器时，只需要替换 `decide_mode`，调用方不变。

选择优先级：
    模态缺失 → 退到唯一可用模态
    低照度   → 红外（但先确认 IR 质量可用，否则退化到 fusion）
    质量差   → 双模态协同
    否则     → 可见光
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import settings
from app.models.enums import DetectionMode
from app.services.imaging import ImageStats


@dataclass
class ModeDecision:
    mode: DetectionMode
    reason: str
    # 便于落库/前端展示的判定依据
    evidence: dict

    def as_dict(self) -> dict:
        return {
            "mode": self.mode.value,
            "reason": self.reason,
            "evidence": self.evidence,
        }


def decide_mode(
    *,
    has_rgb: bool,
    has_ir: bool,
    stats_rgb: ImageStats | None = None,
    stats_ir: ImageStats | None = None,
    sample_count: int = 1,
) -> ModeDecision:
    """按规则选择一个检测模式，并给出人能读懂的理由。

    只衡量可见光质量来决定是否切换；但进入 IR 前会用 IR 自身的对比度/清晰度
    做可用性门控，避免「RGB 很暗 + IR 也糊」时盲切 IR。
    """
    ev: dict = {
        "has_rgb": has_rgb,
        "has_ir": has_ir,
        "sample_count": max(1, int(sample_count)),
    }
    if stats_rgb is not None:
        ev["stats_rgb"] = stats_rgb.as_dict()
    if stats_ir is not None:
        ev["stats_ir"] = stats_ir.as_dict()

    # ---- 1. 模态可用性优先：缺哪个就不能用哪个 ----
    if not has_rgb and not has_ir:
        # 调用方应提前拦掉；这里作为最后防线，退到 rgb 让上层报错。
        return ModeDecision(DetectionMode.rgb, "无可用模态", ev)

    if not has_ir:
        return ModeDecision(DetectionMode.rgb, "红外通道缺失，使用可见光", ev)

    if not has_rgb:
        return ModeDecision(DetectionMode.ir, "可见光通道缺失，使用热红外", ev)

    # ---- 2. 亮度：低照度优先热红外 ----
    if stats_rgb is None:
        return ModeDecision(DetectionMode.rgb, "无法读取可见光统计量，默认可见光", ev)

    dark = settings.selector_dark_threshold
    contrast_th = settings.selector_contrast_threshold
    sharp_th = settings.selector_sharpness_threshold
    ir_contrast_th = settings.selector_ir_min_contrast
    ir_sharp_th = settings.selector_ir_min_sharpness

    ev["thresholds"] = {
        "dark": dark,
        "contrast": contrast_th,
        "sharpness": sharp_th,
        "ir_min_contrast": ir_contrast_th,
        "ir_min_sharpness": ir_sharp_th,
    }

    # IR 质量门控：只有能拿到 IR 统计时才判断；拿不到时不阻断旧行为。
    if stats_ir is not None:
        ir_contrast_ok = stats_ir.contrast >= ir_contrast_th
        ir_sharp_ok = stats_ir.sharpness >= ir_sharp_th
        ev["ir_quality"] = {
            "contrast_ok": ir_contrast_ok,
            "sharpness_ok": ir_sharp_ok,
            "usable": ir_contrast_ok and ir_sharp_ok,
        }

    if stats_rgb.brightness < dark:
        if stats_ir is not None and not ev["ir_quality"]["usable"]:
            return ModeDecision(
                DetectionMode.fusion,
                f"低照度（亮度均值 {stats_rgb.brightness:.1f} < {dark:.0f}），"
                f"但红外质量不足（对比度 {stats_ir.contrast:.1f}、"
                f"清晰度 {stats_ir.sharpness:.1f}），使用双模态协同",
                ev,
            )
        label = "红外可用" if stats_ir is not None else "红外未做质量评估"
        return ModeDecision(
            DetectionMode.ir,
            f"低照度（亮度均值 {stats_rgb.brightness:.1f} < {dark:.0f}），{label}，切换热红外",
            ev,
        )

    # ---- 3. 图像质量：模糊/低对比时用两路互补 ----
    bad_contrast = stats_rgb.contrast < contrast_th
    bad_sharp = stats_rgb.sharpness < sharp_th
    if bad_contrast or bad_sharp:
        bits = []
        if bad_contrast:
            bits.append(f"对比度低({stats_rgb.contrast:.1f} < {contrast_th:.0f})")
        if bad_sharp:
            bits.append(f"清晰度低({stats_rgb.sharpness:.0f} < {sharp_th:.0f})")
        return ModeDecision(
            DetectionMode.fusion,
            "图像质量差（" + "、".join(bits) + "），启用双模态协同",
            ev,
        )

    # ---- 4. 正常情况 ----
    return ModeDecision(
        DetectionMode.rgb,
        f"光照与质量正常（亮度={stats_rgb.brightness:.1f}，"
        f"对比度={stats_rgb.contrast:.1f}，清晰度={stats_rgb.sharpness:.0f}），使用可见光",
        ev,
    )


def validate_manual_mode(
    requested: DetectionMode, *, has_rgb: bool, has_ir: bool
) -> None:
    """手动模式要校验输入是否匹配（需求 FR-05：不匹配就提示原因，不能硬跑）。"""
    from app.core.errors import ApiError

    if requested == DetectionMode.ir and not has_ir:
        raise ApiError(
            "MODE_INPUT_MISMATCH",
            "请求热红外模式，但该媒体没有红外通道",
            422,
            {"has_ir": has_ir},
        )
    if requested == DetectionMode.fusion and not (has_rgb and has_ir):
        raise ApiError(
            "MODE_INPUT_MISMATCH",
            "请求双模态模式，但可见光与红外没有同时提供",
            422,
            {"has_rgb": has_rgb, "has_ir": has_ir},
        )
    if requested == DetectionMode.rgb and not has_rgb:
        raise ApiError("MODE_INPUT_MISMATCH", "请求可见光模式，但没有可见光", 422)
