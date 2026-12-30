# -*- coding: utf-8 -*-
"""静稳定性检查与多轮优化建议（首轮后使用）。

只判断俯仰/航向静稳定性并给出总体参数调整，不直接计算气动。
"""
from __future__ import annotations

import math
from typing import Any


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _num(value: Any) -> float | None:
    try:
        if value is None:
            return None
        val = float(value)
        return val if math.isfinite(val) else None
    except (TypeError, ValueError):
        return None


def assess_static_stability(metrics: dict[str, Any]) -> dict[str, Any]:
    """返回俯仰/航向静稳定状态：pass/fail/unknown。"""
    metrics = _as_dict(metrics)
    stability = _as_dict(metrics.get("stability"))
    design = _as_dict(metrics.get("design"))
    derivatives = _as_dict(stability.get("derivatives"))
    sm = _num(stability.get("static_margin"))
    target = _num(design.get("static_margin"))
    if target is None:
        target = 0.10
    cma = _num(derivatives.get("cm_alpha_per_rad"))
    cnb = _num(derivatives.get("cn_beta_per_rad"))
    cyb = _num(derivatives.get("cy_beta_per_rad"))

    pitch_reasons = []
    pitch_status = "unknown"
    overstable = False
    sm_low = (target - 0.04) if target < 0.02 else max(0.02, target - 0.04)
    sm_high = max(0.28, target + 0.14)
    if sm is not None and cma is not None:
        pitch_reasons.append(f"SM={sm*100:.2f}% MAC；CMα={cma:.4f}/rad")
        if sm_low <= sm <= sm_high and cma < 0.0:
            pitch_status = "pass"
        else:
            pitch_status = "fail"
            if sm < sm_low:
                pitch_reasons.append(f"静稳定裕度不足（<{sm_low*100:.1f}% MAC）")
            if sm > sm_high:
                overstable = True
                pitch_reasons.append(f"静稳定裕度过大（>{sm_high*100:.1f}% MAC，配平阻力/操纵力矩偏大）")
            if cma >= 0.0:
                pitch_reasons.append("CMα≥0，俯仰静不稳定")
    elif sm is not None or cma is not None:
        pitch_reasons.append("缺少 SM 或 CMα，无法判定俯仰静稳定")

    yaw_reasons = []
    yaw_status = "unknown"
    if cnb is not None:
        yaw_reasons.append(f"Cnβ={cnb:.4f}/rad" + (f"；Cyβ={cyb:.4f}/rad" if cyb is not None else ""))
        if cnb >= 0.02 and (cyb is None or cyb < 0.0):
            yaw_status = "pass"
        else:
            yaw_status = "fail"
            if cnb < 0.02:
                yaw_reasons.append("Cnβ 不足，航向静不稳定/接近中性")
            if cyb is not None and cyb >= 0.0:
                yaw_reasons.append("Cyβ 符号异常")
    elif cyb is not None:
        yaw_reasons.append("缺少 Cnβ，无法判定航向静稳定")

    return {
        "pitch": {"status": pitch_status, "reason": "；".join(pitch_reasons),
                  "sm": sm, "target_sm": target, "cma": cma, "overstable": overstable},
        "yaw": {"status": yaw_status, "reason": "；".join(yaw_reasons),
                "cnb": cnb, "cyb": cyb},
        "stable": pitch_status == "pass" and yaw_status == "pass",
        "unknown": pitch_status == "unknown" or yaw_status == "unknown",
    }


def adjustment_plan(spec: Any, assessment: dict[str, Any]) -> dict[str, Any]:
    """根据布局选择保守的下一步参数调整（仅对明确的 fail 调整，不对 unknown 盲改）。"""
    changes: dict[str, Any] = {}
    notes: list[str] = []
    pitch = _as_dict(assessment.get("pitch"))
    yaw = _as_dict(assessment.get("yaw"))
    pitch_bad = pitch.get("status") == "fail"
    yaw_bad = yaw.get("status") == "fail"
    overstable = bool(pitch.get("overstable"))
    config = str(getattr(spec, "configuration", "conventional") or "conventional")

    sources = getattr(spec, "sources", None) or {}
    sm_locked = str(sources.get("static_margin") or "") in ("prompt", "forward_ui", "user")

    def _adjust_vtail_gamma(old_gamma: float, delta: float) -> float:
        sign = -1.0 if old_gamma < 0.0 else 1.0
        return sign * max(28.0, min(55.0, abs(old_gamma) + delta))

    if pitch_bad:
        if overstable:
            if config == "canard":
                old = float(getattr(spec, "canard_area_scale", 1.0) or 1.0)
                changes["canard_area_scale"] = min(1.5, old * 1.18)
                notes.append("鸭翼布局过稳：适度增大鸭翼面积以减小过大静稳定裕度")
            elif config == "flying_wing":
                if not sm_locked:
                    old = float(getattr(spec, "static_margin", 0.10) if getattr(spec, "static_margin", None) is not None else 0.10)
                    changes["static_margin"] = max(0.05, old - 0.02)
                    notes.append("飞翼过稳：适度减小静稳定目标，允许重心后移")
                else:
                    notes.append("飞翼过稳，但 static_margin 由用户锁定，已跳过自动调整")
            elif config == "tandem":
                old = float(getattr(spec, "tandem_rear_scale", 1.0) or 1.0)
                changes["tandem_rear_scale"] = max(0.65, old * 0.88)
                notes.append("串列翼过稳：适度缩小后翼面积以降低过大静稳定裕度")
            elif config == "vtail" and yaw_bad:
                # V 尾俯仰过稳且航向不足时，增大 |γ| 将水平投影转给垂向投影（保留正/倒 V 尾符号）
                old_gamma = float(getattr(spec, "tail_dihedral_deg", 40.0) if getattr(spec, "tail_dihedral_deg", None) is not None else 40.0)
                changes["tail_dihedral_deg"] = _adjust_vtail_gamma(old_gamma, 5.0)
                notes.append("V 尾俯仰过稳且航向不足：增大 V 尾上反角 |γ| 平衡俯仰与航向尾容")
            else:
                old = float(getattr(spec, "tail_volume_h", 0.50) or 0.50)
                changes["tail_volume_h"] = max(0.30, old * 0.82)
                notes.append("常规/V 尾过稳：适度减小平尾容量，降低过大的静稳定裕度")
        else:
            if config == "canard":
                old = float(getattr(spec, "canard_area_scale", 1.0) or 1.0)
                changes["canard_area_scale"] = max(0.45, old * 0.82)
                notes.append("鸭翼布局：缩小鸭翼面积，降低前翼对焦点的前移")
            elif config == "flying_wing":
                if not sm_locked:
                    old = float(getattr(spec, "static_margin", 0.10) if getattr(spec, "static_margin", None) is not None else 0.10)
                    changes["static_margin"] = min(0.20, old + 0.03)
                    notes.append("飞翼：提高静稳定目标，使重心前移；仍不保证真实气动稳定")
                else:
                    notes.append("飞翼静稳定不足，但 static_margin 由用户锁定，已跳过自动调整")
            elif config == "tandem":
                old = float(getattr(spec, "tandem_rear_scale", 1.0) or 1.0)
                changes["tandem_rear_scale"] = min(1.30, old * 1.12)
                notes.append("串列翼：增大后翼面积比例，使焦点后移增强俯仰静稳定")
            elif config == "vtail" and (not yaw_bad) and (_num(yaw.get("cnb")) or 0.0) > 0.05:
                old_gamma = float(getattr(spec, "tail_dihedral_deg", 40.0) if getattr(spec, "tail_dihedral_deg", None) is not None else 40.0)
                changes["tail_dihedral_deg"] = _adjust_vtail_gamma(old_gamma, -5.0)
                notes.append("V 尾俯仰偏弱但航向裕度充足：减小 V 尾上反角 |γ| 增强俯仰恢复")
            else:
                old = float(getattr(spec, "tail_volume_h", 0.50) or 0.50)
                changes["tail_volume_h"] = min(1.20, old * 1.25)
                notes.append("常规/V 尾：增大平尾容量，增强俯仰恢复")

    if yaw_bad:
        if config == "flying_wing":
            wl_explicit = getattr(spec, "winglet_enabled", None)
            wl_scale = float(getattr(spec, "winglet_scale", 1.0) or 1.0)
            if wl_explicit is True and wl_scale < 1.8:
                changes["winglet_scale"] = round(min(1.85, wl_scale * 1.30), 3)
                notes.append("飞翼纯小翼模式：增大对称翼梢小翼高度与面积，增强航向静稳定")
            elif not bool(getattr(spec, "flying_wing_vertical_tail", False)):
                changes["flying_wing_vertical_tail"] = True
                if wl_scale < 1.4:
                    changes["winglet_scale"] = round(min(1.5, wl_scale * 1.20), 3)
                notes.append("飞翼航向静稳定不足：增设中央垂尾并适度增大翼梢小翼")
            else:
                old = float(getattr(spec, "tail_volume_v", 0.035) or 0.035)
                changes["tail_volume_v"] = min(0.100, old * 1.30)
                notes.append("飞翼：增大垂尾容量修复航向静稳定")
        elif config == "vtail" and "tail_dihedral_deg" not in changes:
            old = float(getattr(spec, "tail_volume_v", 0.035) or 0.035)
            changes["tail_volume_v"] = min(0.100, old * 1.30)
            notes.append("V 尾：增大等效垂尾容量修复航向静稳定")
        elif "tail_dihedral_deg" not in changes:
            old = float(getattr(spec, "tail_volume_v", 0.035) or 0.035)
            changes["tail_volume_v"] = min(0.100, old * 1.30)
            notes.append("增大垂尾容量，修复航向静稳定")

    return {"changes": changes, "notes": notes,
            "pitch_bad": pitch_bad, "yaw_bad": yaw_bad}


def apply_changes(spec: Any, plan: dict[str, Any]) -> list[str]:
    applied = []
    sources = getattr(spec, "sources", None)
    for key, value in _as_dict(plan.get("changes")).items():
        old = getattr(spec, key, None)
        setattr(spec, key, value)
        if isinstance(sources, dict):
            sources[key] = "stability_guard"
        applied.append(f"{key}: {old} → {value}")
    return applied


__all__ = ["assess_static_stability", "adjustment_plan", "apply_changes"]
