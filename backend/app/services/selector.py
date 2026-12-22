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

import copy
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


def probe_confidence(probe_states: list[dict]) -> dict:
    """从逐帧 state 汇总前 N 帧的检测置信度。

    只看最终 output 的每帧最高分；没有框记为 0 分。
    """
    scores: list[float] = []
    box_frames = 0
    for st in probe_states or []:
        out = ((st or {}).get("detection") or {}).get("output") or {}
        mx = out.get("max")
        if mx is None:
            scores.append(0.0)
            continue
        value = float(mx)
        scores.append(value)
        if value > 0:
            box_frames += 1
    mean = sum(scores) / len(scores) if scores else 0.0
    return {
        "frames": len(scores),
        "mean_max_score": round(mean, 4),
        "max_score": round(max(scores), 4) if scores else None,
        "box_frames": box_frames,
    }


def _segment_image_stats(segment_states: list[dict], key: str) -> ImageStats | None:
    """从逐帧 state 的 image 字段恢复并取中位统计。"""
    vals: list[ImageStats] = []
    for st in segment_states or []:
        raw = ((st or {}).get("image") or {}).get(key) or {}
        try:
            vals.append(
                ImageStats(
                    brightness=float(raw["brightness"]),
                    contrast=float(raw["contrast"]),
                    sharpness=float(raw["sharpness"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return ImageStats.median(vals)


def _ir_usable(stats_ir: ImageStats | None) -> bool:
    if stats_ir is None:
        return True  # 未知时不阻断旧行为
    return (
        stats_ir.contrast >= settings.selector_ir_min_contrast
        and stats_ir.sharpness >= settings.selector_ir_min_sharpness
    )


def evaluate_segment(
    current_mode: DetectionMode,
    *,
    segment_states: list[dict],
    has_rgb: bool,
    has_ir: bool,
    pending_mode: DetectionMode | None = None,
    pending_count: int = 0,
    frames_since_switch: int = 0,
    segment_index: int = 0,
    min_dwell_frames: int | None = None,
    patience: int | None = None,
    low_conf: float | None = None,
    high_conf: float | None = None,
) -> dict:
    """分段边界做一次模式评估，带双阈值 + 连续段确认 + 最短保持。

    返回 dict：
      mode / switched / candidate / pending_mode / pending_count / evidence

    规则：
      * 图像条件给出 base candidate（暗→IR、质量差→fusion、否则 RGB）；
      * 当前单模态且本段低置信度 → 候选 fusion；
      * 当前 fusion 且图像条件支持单模态、本段高置信度 → 才允许降级；
      * 候选变化需连续 patience 个段且满足最短保持，才真正切换。
    """
    seg_len = len(segment_states or [])
    stats_rgb = _segment_image_stats(segment_states, "rgb")
    stats_ir = _segment_image_stats(segment_states, "ir")
    base_decision = decide_mode(
        has_rgb=has_rgb,
        has_ir=has_ir,
        stats_rgb=stats_rgb,
        stats_ir=stats_ir,
        sample_count=seg_len,
    )
    base = base_decision.mode
    conf = probe_confidence(segment_states)
    low = settings.selector_conf_threshold if low_conf is None else low_conf
    high = settings.selector_conf_high if high_conf is None else high_conf
    patience_n = max(1, settings.selector_conf_patience if patience is None else patience)
    dwell_n = max(0, settings.selector_min_dwell_frames if min_dwell_frames is None else min_dwell_frames)
    ir_ok = _ir_usable(stats_ir)

    # 1) 图像条件 + 置信度 → 候选
    if current_mode == DetectionMode.fusion:
        if base == DetectionMode.rgb and conf["mean_max_score"] >= high:
            candidate = DetectionMode.rgb
        elif base == DetectionMode.ir and conf["mean_max_score"] >= high and ir_ok:
            candidate = DetectionMode.ir
        else:
            candidate = DetectionMode.fusion
    else:
        candidate = base
        if (
            candidate in (DetectionMode.rgb, DetectionMode.ir)
            and conf["mean_max_score"] < low
            and has_rgb
            and has_ir
            and ir_ok
        ):
            candidate = DetectionMode.fusion

    # 2) 连续段确认 + 最短保持
    if candidate == current_mode:
        new_mode = current_mode
        new_pending = None
        new_pending_count = 0
        switched = False
    else:
        new_pending_count = (
            pending_count + 1 if pending_mode == candidate else 1
        )
        ready = new_pending_count >= patience_n and frames_since_switch >= dwell_n
        if ready:
            new_mode = candidate
            new_pending = None
            new_pending_count = 0
            switched = True
        else:
            new_mode = current_mode
            new_pending = candidate
            switched = False

    reason = ""
    if switched:
        reason = (
            f"分段反馈：{current_mode.value} → {new_mode.value} "
            f"（本段平均最高检测分 {conf['mean_max_score']:.3f}，"
            f"连续 {patience_n} 段确认）"
        )

    evidence = {
        "segment_index": segment_index,
        "frames": seg_len,
        "current": current_mode.value,
        "base_candidate": base.value,
        "candidate": candidate.value,
        "mode": new_mode.value,
        "switched": switched,
        "mean_max_score": conf["mean_max_score"],
        "max_score": conf["max_score"],
        "box_frames": conf["box_frames"],
        "low_conf": low,
        "high_conf": high,
        "patience": patience_n,
        "min_dwell_frames": dwell_n,
        "frames_since_switch": frames_since_switch,
        "pending": new_pending.value if new_pending else None,
        "pending_count": new_pending_count,
        "ir_usable": ir_ok,
        "stats_rgb": stats_rgb.as_dict() if stats_rgb else None,
        "stats_ir": stats_ir.as_dict() if stats_ir else None,
    }
    return {
        "mode": new_mode,
        "switched": switched,
        "candidate": candidate,
        "pending_mode": new_pending,
        "pending_count": new_pending_count,
        "reason": reason,
        "evidence": evidence,
    }


def refine_mode(
    decision: ModeDecision,
    *,
    probe_states: list[dict],
    has_rgb: bool,
    has_ir: bool,
    stats_ir: ImageStats | None = None,
    threshold: float | None = None,
) -> ModeDecision:
    """用前 N 帧的检测置信度做一次视频级反馈。

    只允许「单模态 → fusion」升级，不逐帧抖动：
      * 初始 rgb / ir 的平均最高检测分 < 阈值，且 RGB/IR 都存在 → fusion；
      * 初始 rgb 但 IR 质量不足 → 保持 rgb；
      * 初始已经是 fusion → 保持；
      * 手动模式由调用方跳过本函数。
    """
    conf_th = settings.selector_conf_threshold if threshold is None else threshold
    conf = probe_confidence(probe_states)
    feedback: dict = {**conf, "threshold": conf_th, "switched": False}

    if decision.mode == DetectionMode.fusion:
        feedback["note"] = "初始已是 fusion，保持"
        ev = copy.deepcopy(decision.evidence)
        ev["confidence_feedback"] = feedback
        return ModeDecision(decision.mode, decision.reason, ev)

    if not (has_rgb and has_ir):
        feedback["note"] = "缺少双模态输入，无法升级 fusion"
        ev = copy.deepcopy(decision.evidence)
        ev["confidence_feedback"] = feedback
        return ModeDecision(decision.mode, decision.reason, ev)

    if conf["frames"] == 0 or conf["mean_max_score"] >= conf_th:
        feedback["note"] = "前 N 帧置信度足够，保持初始模式"
        ev = copy.deepcopy(decision.evidence)
        ev["confidence_feedback"] = feedback
        return ModeDecision(decision.mode, decision.reason, ev)

    # rgb → fusion：IR 必须可用（拿不到 IR 统计时保留旧行为，不阻断）。
    if decision.mode == DetectionMode.rgb and stats_ir is not None:
        ir_ok = (
            stats_ir.contrast >= settings.selector_ir_min_contrast
            and stats_ir.sharpness >= settings.selector_ir_min_sharpness
        )
        if not ir_ok:
            feedback["note"] = "RGB 置信度低，但 IR 对比度/清晰度不足，保持 RGB"
            ev = copy.deepcopy(decision.evidence)
            ev["confidence_feedback"] = feedback
            return ModeDecision(decision.mode, decision.reason, ev)

    feedback["switched"] = True
    feedback["from"] = decision.mode.value
    feedback["to"] = DetectionMode.fusion.value
    feedback["note"] = (
        f"前 {conf['frames']} 帧平均最高检测分 {conf['mean_max_score']:.3f} "
        f"< {conf_th:.2f}，单模态置信度不足，升级 fusion"
    )
    ev = copy.deepcopy(decision.evidence)
    ev["confidence_feedback"] = feedback
    return ModeDecision(
        DetectionMode.fusion,
        f"前 {conf['frames']} 帧平均最高检测分 {conf['mean_max_score']:.3f} "
        f"< {conf_th:.2f}，自动升级为双模态协同",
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
