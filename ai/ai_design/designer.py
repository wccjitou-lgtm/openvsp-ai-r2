"""设计引擎：自然语言需求 → 结构化 spec → 参数 sizing → 几何 → VSPAERO → 指标 → 优化。

offline 模式必须完全离线可运行：使用规则解析需求 + 解析 sizing + OpenVSP/VSPAERO，
不依赖任何网络服务。
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import vsp_bridge
from .config import AIConfig
from .logging_util import Logger
from .vsp_bridge import (
    GRAVITY,
    VSPBridge,
    VSPError,
    derive_stability_derivatives,
    standard_atmosphere,
    summarize_case_parameters,
    summarize_polar,
)

# --------------------------------------------------------------------------- #
# 设计需求
# --------------------------------------------------------------------------- #
_TWIN_VTAIL_KEYWORDS = (
    "双垂尾", "双垂直尾翼", "双立尾", "两片垂尾", "双垂",
    "twin vertical tail", "twin vtail", "two vertical tails",
)
_ENGINE_KEYWORDS = (
    ("electric", ("电动", "电机", "锂电池", "electric", "e-vtol", "电池")),
    ("EJ115", ("ej115",)),
    ("TWP50", ("twp50",)),
    ("turboprop", ("涡桨", "turboprop")),
    ("turbojet", ("涡喷", "turbojet")),
)


@dataclass
class DesignSpec:
    """结构化设计需求（可由规则解析或 LLM 辅助填充）。"""

    name: str = "AI 设计的无人机"
    mtow_kg: float = 50.0
    altitude_m: float = 2000.0
    speed_min_ms: float = 25.0
    speed_max_ms: float = 45.0
    speed_cruise_ms: float = 35.0
    payload_kg: float | None = None
    configuration: str = "conventional"       # conventional | vtail | flying_wing
    engine: str = "electric"
    wing_area_m2: float | None = None
    aspect_ratio: float | None = None
    taper_ratio: float = 0.60
    sweep_deg: float = 0.0
    dihedral_deg: float = 2.0
    airfoil_root: str = "NACA4412"
    airfoil_tip: str | None = None
    clmax: float = 1.30
    static_margin: float = 0.10
    stall_margin: float = 1.15               # 最小速度/失速速度
    stall_speed_max_ms: float | None = None  # 显式失速上限，独立于最小速度
    min_operating_speed_ms: float | None = None
    airfoil_locked: bool = False
    requirement_set: dict[str, Any] | None = None
    tail_dihedral_deg: float = 40.0
    tail_volume_h: float = 0.50
    tail_volume_v: float = 0.035
    max_span_m: float | None = None
    span_operator: str = "le"
    fuselage_length_m: float | None = None
    fuselage_diameter_m: float | None = None
    #: 机身规则显式覆盖（None=按构型/工况自动选择）
    fuselage_style: str | None = None
    #: 案例基线：机身长度缩放（parse 到“机身加长 X%”时设置）
    fuselage_length_scale: float = 1.0
    #: 按机身局部宽度外移机翼/平尾根部，并裁剪埋入部分（仅气动分析面）
    trim_roots_to_fuselage: bool = True
    #: 静稳定多轮优化与非常规构型专属气动配平参数
    twist_deg: float | None = None            # None=按构型自动（飞翼默认 -4.0° 翼尖洗出）
    wing_incidence_deg: float = 0.0
    winglet_enabled: bool | None = None       # None=飞翼默认启用对称翼梢小翼
    winglet_scale: float = 1.0
    canard_area_scale: float = 1.0
    canard_incidence_deg: float = 3.5         # 鸭翼正安装角差（配平 + 前翼先失速）
    canard_airfoil: str = "NACA2412"
    tandem_rear_scale: float = 1.0
    tandem_decalage_deg: float = 1.3          # 串列翼前翼相对后翼的正安装角差
    tandem_stagger_z_ratio: float = 0.35      # 串列翼高低错位目标（Δz/MAC）
    flying_wing_vertical_tail: bool = False
    #: 案例基线：尾翼面积缩放（apply_case_baseline 按案例尾翼/机翼面积比设置）
    tail_scale_h: float = 1.0
    tail_scale_v: float = 1.0
    twin_vtail: bool = False
    max_ar: float = 16.0
    assumptions: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    raw_prompt: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = {
            "name": self.name,
            "mtow_kg": round(self.mtow_kg, 3),
            "altitude_m": round(self.altitude_m, 1),
            "speed_min_ms": round(self.speed_min_ms, 2),
            "speed_max_ms": round(self.speed_max_ms, 2),
            "speed_cruise_ms": round(self.speed_cruise_ms, 2),
            "payload_kg": self.payload_kg,
            "configuration": self.configuration,
            "configuration_label": CONFIG_LABELS.get(self.configuration, self.configuration),
            "engine": self.engine,
            "wing_area_m2": self.wing_area_m2,
            "aspect_ratio": self.aspect_ratio,
            "taper_ratio": self.taper_ratio,
            "sweep_deg": self.sweep_deg,
            "dihedral_deg": self.dihedral_deg,
            "twist_deg": self.twist_deg,
            "wing_incidence_deg": self.wing_incidence_deg,
            "winglet_enabled": self.winglet_enabled,
            "winglet_scale": self.winglet_scale,
            "airfoil_root": self.airfoil_root,
            "clmax": self.clmax,
            "static_margin": self.static_margin,
            "tail_dihedral_deg": self.tail_dihedral_deg,
            "tail_volume_h": self.tail_volume_h,
            "tail_volume_v": self.tail_volume_v,
            "tail_scale_h": self.tail_scale_h,
            "tail_scale_v": self.tail_scale_v,
            "twin_vtail": self.twin_vtail,
            "max_span_m": self.max_span_m,
            "span_operator": self.span_operator,
            "fuselage_length_m": self.fuselage_length_m,
            "fuselage_diameter_m": self.fuselage_diameter_m,
            "fuselage_length_scale": self.fuselage_length_scale,
            "fuselage_style": self.fuselage_style,
            "stall_speed_max_ms": self.stall_speed_max_ms,
            "min_operating_speed_ms": self.min_operating_speed_ms,
            "airfoil_locked": self.airfoil_locked,
            "trim_roots_to_fuselage": self.trim_roots_to_fuselage,
            "canard_area_scale": self.canard_area_scale,
            "canard_incidence_deg": self.canard_incidence_deg,
            "canard_airfoil": self.canard_airfoil,
            "tandem_rear_scale": self.tandem_rear_scale,
            "tandem_decalage_deg": self.tandem_decalage_deg,
            "tandem_stagger_z_ratio": self.tandem_stagger_z_ratio,
            "flying_wing_vertical_tail": self.flying_wing_vertical_tail,
            "requirement_set": self.requirement_set,
            "assumptions": list(self.assumptions),
            "raw_prompt": self.raw_prompt,
        }
        return data


CONFIG_LABELS = {
    "conventional": "常规尾翼布局",
    "canard": "鸭翼布局",
    "tandem": "串列翼布局",
    "vtail": "V 尾布局",
    "flying_wing": "飞翼布局",
}
ENGINE_LABELS = {
    "electric": "电动（锂电池 + 螺旋桨）",
    "EJ115": "EJ115 涡喷发动机",
    "TWP50": "TWP50 涡桨发动机",
    "turboprop": "涡桨发动机",
    "turbojet": "涡喷发动机",
    "piston": "活塞/油动发动机",
    "hybrid": "油电混合动力",
}


def _find_first(pattern: str, text: str, flags: int = re.IGNORECASE) -> re.Match | None:
    return re.search(pattern, text, flags)


def _float(text: str) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def apply_requirement_set(spec: DesignSpec, reqset: Any) -> DesignSpec:
    """将 MissionSpec v3 (RequirementSet) 同步到 DesignSpec，完整写入 sources 防止被基线覆盖。"""
    found = dict(spec.sources or {})

    def set_value(attr: str, value: Any, source: str) -> None:
        setattr(spec, attr, value)
        found[attr] = source

    spec.requirement_set = reqset.to_dict()

    # 1) 构型、双垂尾与动力偏好（已带否定消歧）
    prefs = dict(getattr(reqset, "aircraft_preferences", None) or {})
    if prefs.get("configuration"):
        set_value("configuration", str(prefs["configuration"]), "requirements/layout")
    else:
        found.setdefault("configuration", "默认常规布局")
    if prefs.get("twin_vtail"):
        set_value("twin_vtail", True, "requirements/twin_vtail")
        note = "识别到双垂尾需求，将生成左右两片垂直尾翼"
        if note not in spec.assumptions:
            spec.assumptions.append(note)
    if prefs.get("engine"):
        set_value("engine", str(prefs["engine"]), "requirements/engine")
    else:
        found.setdefault("engine", "默认电动动力")

    # 2) 数值约束映射（含完整单位归一化与区间中值）
    for item in getattr(reqset, "constraints", []) or []:
        q = item.quantity
        v = item.value_si
        quote = item.source_quote or q
        if q == "mtow":
            set_value("mtow_kg", float(v), f"匹配「{quote}」")
        elif q == "altitude":
            set_value("altitude_m", float(v), f"匹配「{quote}」")  # 0.0 是合法输入
        elif q == "cruise_speed":
            set_value("speed_cruise_ms", float(v), f"匹配「{quote}」")
        elif q == "minimum_speed":
            set_value("speed_min_ms", float(v), f"匹配「{quote}」")
        elif q == "minimum_operating_speed":
            set_value("min_operating_speed_ms", float(v), f"匹配「{quote}」")
        elif q == "maximum_speed":
            set_value("speed_max_ms", float(v), f"匹配「{quote}」")
        elif q == "stall_speed_max":
            set_value("stall_speed_max_ms", float(v), f"匹配「{quote}」")
        elif q == "payload_mass":
            set_value("payload_kg", float(v), f"匹配「{quote}」")
        elif q == "span_max":
            set_value("max_span_m", float(v), f"匹配「{quote}」")
            set_value("span_operator", str(item.operator or "le"), f"requirements/span_operator")
        elif q == "wing_area":
            set_value("wing_area_m2", float(v), f"匹配「{quote}」")
        elif q == "aspect_ratio":
            ar_val = float(v)
            if item.operator == "between" and item.value_si_upper is not None:
                ar_hi = float(item.value_si_upper)
                ar_val = round(0.5 * (ar_val + ar_hi), 3)
                spec.max_ar = max(spec.max_ar, ar_hi)
            elif item.operator == "ge":
                spec.max_ar = max(spec.max_ar, ar_val + 4.0)
            set_value("aspect_ratio", ar_val, f"匹配「{quote}」")
        elif q == "wing_sweep":
            set_value("sweep_deg", float(v), f"匹配「{quote}」")
        elif q == "wing_dihedral":
            set_value("dihedral_deg", float(v), f"匹配「{quote}」")

    # 3) 扩展几何参数（V 尾上反角、非规则布局专属参数、梢根比、静稳定裕度、机身长径等）
    extra = dict(getattr(reqset, "geometry_extra", None) or {})
    for gkey, attr, cast in (
        ("tail_dihedral_deg", "tail_dihedral_deg", float),
        ("taper_ratio", "taper_ratio", float),
        ("static_margin", "static_margin", float),
        ("fuselage_length_m", "fuselage_length_m", float),
        ("fuselage_length_scale", "fuselage_length_scale", float),
        ("fuselage_diameter_m", "fuselage_diameter_m", float),
        ("twist_deg", "twist_deg", float),
        ("wing_incidence_deg", "wing_incidence_deg", float),
        ("winglet_scale", "winglet_scale", float),
        ("canard_incidence_deg", "canard_incidence_deg", float),
        ("canard_area_scale", "canard_area_scale", float),
        ("tandem_decalage_deg", "tandem_decalage_deg", float),
        ("tandem_rear_scale", "tandem_rear_scale", float),
        ("tail_volume_h", "tail_volume_h", float),
        ("tail_volume_v", "tail_volume_v", float),
        ("canard_airfoil", "canard_airfoil", str),
        ("fuselage_style", "fuselage_style", str),
    ):
        if extra.get(gkey) is not None:
            set_value(attr, cast(extra[gkey]), f"requirements/{gkey}")
    for bkey in ("winglet_enabled", "flying_wing_vertical_tail"):
        if isinstance(extra.get(bkey), bool):
            set_value(bkey, bool(extra[bkey]), f"requirements/{bkey}")

    # 4) 显式翼型识别与锁定
    if getattr(reqset, "explicit_airfoil", None):
        set_value("airfoil_root", str(reqset.explicit_airfoil), "requirements/airfoil")
        spec.airfoil_locked = True

    # 5) 速度包线自洽推导（避免巡航速度高于默认 45 m/s 或低于默认 25 m/s 时包线倒挂）
    has_cruise = "speed_cruise_ms" in found
    has_vmin = "speed_min_ms" in found
    has_vmax = "speed_max_ms" in found
    if has_cruise and not has_vmin:
        if spec.min_operating_speed_ms:
            spec.speed_min_ms = round(min(float(spec.min_operating_speed_ms), 0.92 * spec.speed_cruise_ms), 2)
        elif spec.stall_speed_max_ms:
            spec.speed_min_ms = round(min(float(spec.stall_speed_max_ms) * spec.stall_margin, 0.90 * spec.speed_cruise_ms), 2)
        else:
            spec.speed_min_ms = round(max(8.0, 0.70 * spec.speed_cruise_ms), 2)
    if has_cruise and not has_vmax:
        spec.speed_max_ms = round(max(spec.speed_cruise_ms * 1.30, spec.speed_cruise_ms + 8.0), 2)
    if has_vmin and has_vmax and not has_cruise:
        spec.speed_cruise_ms = round(0.6 * spec.speed_min_ms + 0.4 * spec.speed_max_ms, 2)
    elif has_vmin and not has_cruise and not has_vmax:
        spec.speed_cruise_ms = round(spec.speed_min_ms * 1.30, 2)
        spec.speed_max_ms = round(spec.speed_min_ms * 1.65, 2)
    elif not has_cruise and not has_vmin and not has_vmax:
        if spec.stall_speed_max_ms:
            spec.speed_min_ms = round(spec.stall_speed_max_ms * spec.stall_margin, 2)
            spec.speed_cruise_ms = round(max(spec.speed_min_ms * 1.45, 20.0), 2)
            spec.speed_max_ms = round(spec.speed_cruise_ms * 1.35, 2)
        else:
            spec.speed_cruise_ms = 0.6 * spec.speed_min_ms + 0.4 * spec.speed_max_ms

    # 6) 冲突、缺失与澄清记录
    for msg in getattr(reqset, "assumptions", []) or []:
        if msg not in spec.assumptions:
            spec.assumptions.append(msg)
    if getattr(reqset, "conflicts", None):
        conflict_msg = "需求一致性冲突: " + "; ".join(
            str(c.get("message", c)) for c in reqset.conflicts)
        if conflict_msg not in spec.assumptions:
            spec.assumptions.append(conflict_msg)
    for item in getattr(reqset, "missing_required_data", []) or []:
        miss_msg = f"缺少必要输入: {item}"
        if miss_msg not in spec.assumptions:
            spec.assumptions.append(miss_msg)

    # 7) 名称更新
    if spec.configuration == "vtail" and spec.mtow_kg >= 100:
        spec.name = f"{spec.mtow_kg:.0f} kg 级 V 尾无人机"
    elif spec.engine == "electric":
        spec.name = f"{spec.mtow_kg:.0f} kg 级电动无人机"
    else:
        spec.name = f"{spec.mtow_kg:.0f} kg 级无人机"

    found["requirement_schema"] = f"requirements.py/schema-{getattr(reqset, 'schema_version', '3.0')}"
    spec.sources = found
    return spec


def apply_modification_ops(spec: DesignSpec, ops: list[dict[str, Any]] | None) -> list[str]:
    """把相对增量修改操作（常规/非规则布局百分比缩放与角度绝对增减）作用到已加载基线的 spec 上。"""
    if not ops:
        return []
    applied: list[str] = []
    for op in ops:
        target = str(op.get("target") or "")
        op_type = str(op.get("mode") or op.get("op") or "relative_pct")
        try:
            delta = float(op.get("delta", 0.0))
        except (TypeError, ValueError):
            continue
        if abs(delta) < 1e-9:
            continue
        if op_type == "delta_abs":
            if target == "canard.incidence_deg":
                base = float(getattr(spec, "canard_incidence_deg", 3.5))
                new_val = round(_clamp(base + delta, -4.0, 10.0), 2)
                spec.canard_incidence_deg = new_val
                spec.sources["canard_incidence_deg"] = f"modification_op({delta:+.1f}°)"
                applied.append(f"鸭翼安装角 {base:+.1f}° → {new_val:+.1f}°")
            elif target == "tandem_wing.decalage_deg":
                base = float(getattr(spec, "tandem_decalage_deg", 1.3))
                new_val = round(_clamp(base + delta, -2.0, 8.0), 2)
                spec.tandem_decalage_deg = new_val
                spec.sources["tandem_decalage_deg"] = f"modification_op({delta:+.1f}°)"
                applied.append(f"串列翼安装角差 {base:+.1f}° → {new_val:+.1f}°")
            elif target == "vtail.dihedral_deg":
                base = float(getattr(spec, "tail_dihedral_deg", 40.0))
                new_val = round(_clamp(base + delta, -70.0, 70.0), 2)
                spec.tail_dihedral_deg = new_val
                spec.sources["tail_dihedral_deg"] = f"modification_op({delta:+.1f}°)"
                applied.append(f"V 尾上反角 {base:+.1f}° → {new_val:+.1f}°")
            elif target == "wing.twist_deg":
                base = float(spec.twist_deg if spec.twist_deg is not None else (-4.0 if spec.configuration == "flying_wing" else 0.0))
                new_val = round(_clamp(base + delta, -12.0, 6.0), 2)
                spec.twist_deg = new_val
                spec.sources["twist_deg"] = f"modification_op({delta:+.1f}°)"
                applied.append(f"翼尖扭转 {base:+.1f}° → {new_val:+.1f}°")
            elif target == "wing.incidence_deg":
                base = float(getattr(spec, "wing_incidence_deg", 0.0))
                new_val = round(_clamp(base + delta, -5.0, 10.0), 2)
                spec.wing_incidence_deg = new_val
                spec.sources["wing_incidence_deg"] = f"modification_op({delta:+.1f}°)"
                applied.append(f"主翼安装角 {base:+.1f}° → {new_val:+.1f}°")
            continue
        if op_type not in ("relative_pct", "pct_delta"):
            continue
        factor = max(0.30, min(2.50, 1.0 + delta / 100.0))
        if target == "wing.aspect_ratio":
            base = float(spec.aspect_ratio or (7.5 if spec.configuration == "flying_wing" else 9.0))
            new_val = round(_clamp(base * factor, 3.0, max(spec.max_ar, base * factor)), 3)
            spec.aspect_ratio = new_val
            spec.sources["aspect_ratio"] = f"modification_op({delta:+.1f}%)"
            applied.append(f"展弦比 {base:.2f} → {new_val:.2f} ({delta:+.1f}%)")
        elif target == "wing.area_m2":
            if spec.wing_area_m2:
                base = float(spec.wing_area_m2)
                new_val = round(_clamp(base * factor, 0.25, 200.0), 4)
                spec.wing_area_m2 = new_val
                spec.sources["wing_area_m2"] = f"modification_op({delta:+.1f}%)"
                applied.append(f"机翼面积 {base:.3f} → {new_val:.3f} m² ({delta:+.1f}%)")
        elif target == "wing.span_m":
            if spec.max_span_m:
                base = float(spec.max_span_m)
                new_val = round(base * factor, 4)
                spec.max_span_m = new_val
                spec.sources["max_span_m"] = f"modification_op({delta:+.1f}%)"
                applied.append(f"翼展上限 {base:.3f} → {new_val:.3f} m ({delta:+.1f}%)")
        elif target == "fuselage.length_m":
            # 机身长度缩放统一经 fuselage_length_scale 生效，避免与 fuselage_length_m 双重叠加
            spec.fuselage_length_scale = round(factor, 4)
            spec.sources["fuselage_length_scale"] = f"modification_op({delta:+.1f}%)"
            applied.append(f"机身长度比例 ×{factor:.3f} ({delta:+.1f}%)")
        elif target == "fuselage.diameter_m":
            if spec.fuselage_diameter_m:
                base = float(spec.fuselage_diameter_m)
                new_val = round(_clamp(base * factor, 0.08, 4.0), 4)
                spec.fuselage_diameter_m = new_val
                spec.sources["fuselage_diameter_m"] = f"modification_op({delta:+.1f}%)"
                applied.append(f"机身直径 {base:.3f} → {new_val:.3f} m ({delta:+.1f}%)")
        elif target == "htail.area_m2":
            base = float(spec.tail_scale_h or 1.0)
            spec.tail_scale_h = round(_clamp(base * factor, 0.4, 2.5), 4)
            spec.sources["tail_scale_h"] = f"modification_op({delta:+.1f}%)"
            applied.append(f"平尾面积比例 {base:.2f} → {spec.tail_scale_h:.2f} ({delta:+.1f}%)")
        elif target == "vtail.area_m2":
            base = float(spec.tail_scale_v or 1.0)
            spec.tail_scale_v = round(_clamp(base * factor, 0.4, 2.5), 4)
            spec.sources["tail_scale_v"] = f"modification_op({delta:+.1f}%)"
            applied.append(f"垂尾面积比例 {base:.2f} → {spec.tail_scale_v:.2f} ({delta:+.1f}%)")
        elif target == "canard.area_m2":
            base = float(getattr(spec, "canard_area_scale", 1.0) or 1.0)
            spec.canard_area_scale = round(_clamp(base * factor, 0.4, 2.0), 4)
            spec.sources["canard_area_scale"] = f"modification_op({delta:+.1f}%)"
            applied.append(f"鸭翼面积比例 {base:.2f} → {spec.canard_area_scale:.2f} ({delta:+.1f}%)")
        elif target == "tandem_wing.area_m2":
            base = float(getattr(spec, "tandem_rear_scale", 1.0) or 1.0)
            spec.tandem_rear_scale = round(_clamp(base * factor, 0.5, 1.5), 4)
            spec.sources["tandem_rear_scale"] = f"modification_op({delta:+.1f}%)"
            applied.append(f"串列后翼比例 {base:.2f} → {spec.tandem_rear_scale:.2f} ({delta:+.1f}%)")
        elif target == "winglet.scale":
            base = float(getattr(spec, "winglet_scale", 1.0) or 1.0)
            spec.winglet_scale = round(_clamp(base * factor, 0.5, 2.2), 4)
            spec.sources["winglet_scale"] = f"modification_op({delta:+.1f}%)"
            applied.append(f"翼梢小翼比例 {base:.2f} → {spec.winglet_scale:.2f} ({delta:+.1f}%)")
    if applied:
        spec.assumptions.append("应用相对修改操作: " + "；".join(applied))
    return applied


def parse_requirements(prompt: str) -> DesignSpec:
    """规则解析自然语言设计需求（MissionSpec v3：中英文全单位 + 语义消歧 + 多阶段任务）。"""
    text = (prompt or "").strip()
    spec = DesignSpec(raw_prompt=text)
    try:
        from .requirements import parse_requirement_set
        reqset = parse_requirement_set(text)
        apply_requirement_set(spec, reqset)
        if "mtow_kg" not in spec.sources:
            spec.assumptions.append("未识别起飞重量，按 50 kg 级电动无人机估算")
        if "altitude_m" not in spec.sources:
            spec.assumptions.append("未识别飞行高度，按 2000 m 估算")
        if "engine" not in spec.sources or spec.sources.get("engine") == "默认电动动力":
            spec.assumptions.append("未明确动力形式，按电动无人机估算")
        if "airfoil_root" not in spec.sources:
            spec.assumptions.append("未指定翼型，默认采用 NACA 4412（或由翼型库自动匹配）")
        return spec
    except Exception as exc:
        spec.assumptions.append(f"类型化需求解析异常，回退保底默认值: {exc}")
        return spec


# --------------------------------------------------------------------------- #
# 参数 sizing（解析法）
# --------------------------------------------------------------------------- #
def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _tail_area(component: dict[str, Any] | None) -> float:
    if not component:
        return 0.0
    area = component.get("area_m2")
    if isinstance(area, (int, float)) and area > 0:
        return float(area)
    root = float(component.get("root_chord_m", 0.0) or 0.0)
    tip = float(component.get("tip_chord_m", 0.0) or 0.0)
    span = float(component.get("span_m", 0.0) or 0.0)
    return 0.5 * (root + tip) * span


def _vtail_area_total(geometry: dict[str, Any]) -> float:
    """平尾+单/双垂尾：返回全部垂尾面积（V 尾按总面积字段）。"""
    total = _tail_area(geometry.get("vtail"))
    total += _tail_area(geometry.get("vtail_conventional"))
    total += _tail_area(geometry.get("vtail_right"))
    return total


def _trim_root_panels(geometry: dict[str, Any], spec: Any,
                      clearance_m: float = 0.002) -> None:
    """按机身截面在高度 z 处的真实弦向半宽把机翼/平尾/鸭翼/后翼根部贴合机身壁面，并记录暴露面积。

    完整几何参数（span/root_chord/area）保持不变，只增加 exposed_* 字段；
    OpenVSP 建模和 VSPAERO 使用暴露后的根位置与根弦。
    """
    fuselage = geometry.get("fuselage")
    if not fuselage or not getattr(spec, "trim_roots_to_fuselage", True):
        return
    try:
        from .fuselage_rules import radius_at_x
    except Exception:
        return

    fuse_z = float(fuselage.get("z_m", 0.0) or 0.0)
    width_ratio = max(float(fuselage.get("width_ratio", 1.0) or 1.0), 0.25)

    def trim_one(component: dict[str, Any] | None, label: str) -> None:
        if not component:
            return
        span = float(component.get("span_m", 0.0))
        half = span / 2.0
        root_chord = float(component.get("root_chord_m", 0.0))
        tip_chord = float(component.get("tip_chord_m", 0.0))
        x_le = float(component.get("x_le_m", 0.0))
        z = float(component.get("z_m", 0.0))
        if span <= 0 or root_chord <= 0 or half <= 0:
            return
        radius = float(radius_at_x(fuselage, x_le + 0.25 * root_chord))
        if radius <= 1e-4:
            return
        z_rel = z - fuse_z
        # 若翼面位于机身上方/下方之外（伞翼等），不截断翼根
        if abs(z_rel) >= radius:
            for k in ("root_y_m", "exposed_root_chord_m", "exposed_x_le_m", "exposed_z_m",
                      "exposed_span_m", "exposed_area_m2", "trimmed_to_fuselage"):
                component.pop(k, None)
            return
        # 椭圆/圆截面在高度 z 处的真实壁面半宽：y_wall = R * width_ratio * sqrt(1 - (z/R)^2)
        y_wall = radius * width_ratio * math.sqrt(max(0.0, 1.0 - (z_rel / radius) ** 2))
        root_y = min(y_wall + clearance_m, 0.75 * half)
        if root_y <= 0.01:
            return
        exposed_half = max(half - root_y, 0.02)
        exposed_root = root_chord - (root_chord - tip_chord) * (root_y / half)
        exposed_area = 0.5 * (exposed_root + tip_chord) * (2.0 * exposed_half)
        full_area = 0.5 * (root_chord + tip_chord) * span
        sweep = math.radians(float(component.get("sweep_deg", 0.0) or 0.0))
        dihedral = math.radians(float(component.get("dihedral_deg", 0.0) or 0.0))
        # OpenVSP 默认按 1/4 弦线定义后掠角：x_LE(y) = x_LE0 + y*tan(Λ_c/4) + 0.25*(c_r - c(y))
        exposed_x = x_le + math.tan(sweep) * root_y + 0.25 * (root_chord - exposed_root)
        exposed_z = z + math.sin(dihedral) * root_y
        component.update({
            "root_y_m": round(root_y, 5),
            "exposed_root_chord_m": round(exposed_root, 5),
            "exposed_x_le_m": round(exposed_x, 5),
            "exposed_z_m": round(exposed_z, 5),
            "exposed_span_m": round(2.0 * exposed_half, 5),
            "exposed_area_m2": round(exposed_area, 5),
            "full_area_m2": round(full_area, 5),
            "full_aspect_ratio": round(span * span / full_area, 4) if full_area else None,
            "exposed_aspect_ratio": (round((2.0 * exposed_half) ** 2 / exposed_area, 4)
                                     if exposed_area else None),
            "trimmed_to_fuselage": True,
        })
        geometry.setdefault("component_trim", {})[label] = {
            "root_y_m": round(root_y, 5),
            "exposed_root_chord_m": round(exposed_root, 5),
            "full_area_m2": round(full_area, 5),
            "exposed_area_m2": round(exposed_area, 5),
            "full_span_m": round(span, 5),
            "exposed_span_m": round(2.0 * exposed_half, 5),
        }

    trim_one(geometry.get("wing"), "wing")
    trim_one(geometry.get("htail"), "htail")
    trim_one(geometry.get("canard"), "canard")
    trim_one(geometry.get("tandem_wing"), "tandem_wing")
    sizing = geometry.setdefault("sizing", {})
    wing = geometry.get("wing") or {}
    htail = geometry.get("htail") or {}
    if wing.get("trimmed_to_fuselage"):
        sizing["exposed_wing_area_m2"] = wing["exposed_area_m2"]
        sizing["exposed_wing_span_m"] = wing["exposed_span_m"]
        sizing["exposed_wing_root_chord_m"] = wing["exposed_root_chord_m"]
        sizing["full_wing_area_m2"] = wing["full_area_m2"]
    if htail.get("trimmed_to_fuselage"):
        sizing["exposed_htail_area_m2"] = htail["exposed_area_m2"]
        sizing["full_htail_area_m2"] = htail["full_area_m2"]
    canard = geometry.get("canard") or {}
    tandem = geometry.get("tandem_wing") or {}
    if canard.get("trimmed_to_fuselage"):
        sizing["exposed_canard_area_m2"] = canard["exposed_area_m2"]
        sizing["full_canard_area_m2"] = canard["full_area_m2"]
    if tandem.get("trimmed_to_fuselage"):
        sizing["exposed_tandem_area_m2"] = tandem["exposed_area_m2"]
        sizing["full_tandem_area_m2"] = tandem["full_area_m2"]
    if wing.get("trimmed_to_fuselage") or htail.get("trimmed_to_fuselage"):
        sizing["trim_roots_to_fuselage"] = True


def size_aircraft(spec: DesignSpec, optimization: dict[str, Any] | None = None) -> dict[str, Any]:
    """由需求解析出全机几何参数（SI），结合任务驱动约束图（W/S - P/W），返回可直接交给 VSPBridge 的几何字典。

    ``optimization`` 可覆盖 aspect_ratio / wing_area_m2 / taper_ratio / sweep_deg / dihedral_deg / tail_scale。
    """
    atmosphere = standard_atmosphere(spec.altitude_m)
    rho = atmosphere["density_kgm3"]
    weight = spec.mtow_kg * GRAVITY
    optimization = optimization or {}
    sources = spec.sources or {}

    # ---- 任务驱动约束图（W/S - T/W & P/W） ------------------------------
    mission_env: dict[str, Any] | None = None
    use_mission = optimization.get("_use_mission_sizing", not bool(sources.get("forward_exact")))
    if use_mission:
        try:
            from .mission_sizing import analyze_mission_envelope
            mission_env = analyze_mission_envelope(spec)
        except Exception:
            mission_env = None
    rec = (mission_env or {}).get("recommended") or {}

    # ---- 机翼面积：优先显式锁定 / 优化覆盖；否则取任务约束图推荐最优翼载 ----
    clmax_eff = float(rec.get("clmax_effective") or max(spec.clmax * 0.92, 0.7))
    explicit_stall = getattr(spec, "stall_speed_max_ms", None)
    v_stall = (float(explicit_stall) if explicit_stall else
               spec.speed_min_ms / max(spec.stall_margin, 1.0))
    area_required = 2.0 * weight / max(rho * v_stall ** 2 * clmax_eff, 1e-6)
    if optimization.get("wing_area_m2"):
        area = float(optimization["wing_area_m2"])
    elif spec.wing_area_m2:
        area = float(spec.wing_area_m2)
    elif rec.get("wing_area_m2"):
        area = float(rec["wing_area_m2"])
    else:
        area = area_required
    area = _clamp(area, 0.25, 200.0)

    # ---- 展弦比 ----------------------------------------------------------
    if optimization.get("aspect_ratio"):
        ar = float(optimization["aspect_ratio"])
    elif spec.aspect_ratio:
        ar = float(spec.aspect_ratio)
    elif rec.get("aspect_ratio"):
        ar = float(rec["aspect_ratio"])
    else:
        ar_default = 9.0 if spec.mtow_kg < 100 else 11.0
        if spec.configuration == "flying_wing":
            ar_default = 7.0
        ar = ar_default
    span = math.sqrt(max(ar, 1.0) * area)
    span_clamped = False
    # 用户显式“翼展 = X m / 翼展增加到 X m”（eq）或“翼展不小于 X m”（ge）时，翼展本身是硬目标：
    # 以目标翼展重算展弦比（或在仅显式给出展弦比时反推面积），而不是只在超限时截断。
    span_op = str(getattr(spec, "span_operator", "le") or "le").lower()
    target_span = float(spec.max_span_m) if spec.max_span_m else None
    if (target_span and span_op in ("eq", "ge")
            and not optimization.get("aspect_ratio") and not optimization.get("wing_area_m2")):
        need_fix = ((span_op == "eq" and abs(span - target_span) > 0.005 * target_span)
                    or (span_op == "ge" and span < target_span))
        if need_fix:
            def _user_explicit(key: str) -> bool:
                src = str(sources.get(key, "") or "")
                return src.startswith("匹配") or src.startswith("modification_op") or src == "forward_exact"
            span = target_span
            if _user_explicit("aspect_ratio") and not _user_explicit("wing_area_m2"):
                area = _clamp(span ** 2 / max(float(ar), 1.0), 0.25, 200.0)
            span_clamped = True
    if spec.max_span_m and span > float(spec.max_span_m):
        span = float(spec.max_span_m)
        span_clamped = True
    ar = span ** 2 / area
    ar_clamped = _clamp(ar, 3.0, max(spec.max_ar, 3.0))
    if abs(ar_clamped - ar) > 1e-6 and not span_clamped:
        ar = ar_clamped
        span = math.sqrt(ar * area)
        if spec.max_span_m and span > float(spec.max_span_m):
            span = float(spec.max_span_m)
            ar = span ** 2 / area
    else:
        # 保持代数恒等式 AR == span^2 / area
        ar = span ** 2 / area

    # ---- 梢根比 / 后掠角 / 上反角（显式或基线锁定优先，否则采纳任务约束图推荐）
    if optimization.get("taper_ratio") is not None:
        taper = float(optimization["taper_ratio"])
    elif "taper_ratio" in sources or abs(float(spec.taper_ratio) - 0.60) > 1e-6:
        taper = float(spec.taper_ratio)
    elif rec.get("taper_ratio") is not None:
        taper = float(rec["taper_ratio"])
    else:
        taper = float(spec.taper_ratio)
    taper = _clamp(taper, 0.25, 0.9)

    if "sweep_deg" in optimization and optimization["sweep_deg"] is not None:
        sweep_deg = float(optimization["sweep_deg"])
    elif "sweep_deg" in sources or abs(float(spec.sweep_deg)) > 1e-6:
        sweep_deg = float(spec.sweep_deg)
    elif rec.get("sweep_deg") is not None:
        sweep_deg = float(rec["sweep_deg"])
    else:
        sweep_deg = float(spec.sweep_deg)

    if "dihedral_deg" in optimization and optimization["dihedral_deg"] is not None:
        dihedral_deg = float(optimization["dihedral_deg"])
    elif "dihedral_deg" in sources or abs(float(spec.dihedral_deg) - 2.0) > 1e-6:
        dihedral_deg = float(spec.dihedral_deg)
    elif rec.get("dihedral_deg") is not None:
        dihedral_deg = float(rec["dihedral_deg"])
    else:
        dihedral_deg = float(spec.dihedral_deg)
    tail_scale = _clamp(float(optimization.get("tail_scale", 1.0) or 1.0), 0.3, 2.5)
    root_chord = 2.0 * area / (span * (1.0 + taper))
    tip_chord = root_chord * taper
    mac = (2.0 / 3.0) * root_chord * (1 + taper + taper ** 2) / (1 + taper)

    # ---- 机身 ------------------------------------------------------------
    from .fuselage_rules import build_fuselage_rules, radius_at_x
    fuselage_rules = build_fuselage_rules(spec, span, mac, root_chord, tip_chord)
    fuselage_length = float(fuselage_rules["length_m"])
    fuselage_diameter = float(fuselage_rules["max_diameter_m"])

    # ---- 纵向与垂向错位（鸭翼低主翼+高鸭翼；串列翼低前翼+高后翼） -------
    fuselage_radius = 0.5 * fuselage_diameter
    x_min_le = 0.02 if spec.configuration == "flying_wing" else 0.10
    x_wing_le = _clamp(float(fuselage_rules.get("wing_x_le_m", 0.28 * fuselage_length)),
                       x_min_le, max(x_min_le, fuselage_length - root_chord))
    wing_incidence = float(getattr(spec, "wing_incidence_deg", 0.0) or 0.0)
    if optimization.get("twist_deg") is not None:
        wing_twist = float(optimization["twist_deg"])
    elif getattr(spec, "twist_deg", None) is not None:
        wing_twist = float(spec.twist_deg)
    elif rec.get("twist_deg") is not None:
        wing_twist = float(rec["twist_deg"])
    else:
        wing_twist = -4.0 if spec.configuration == "flying_wing" else 0.0
    wing_twist = _clamp(wing_twist, -10.0, 4.0)

    z_wing = -0.02 * fuselage_diameter
    if spec.configuration == "canard":
        # 鸭翼在前高置、主翼在后低置，拉开垂向间距避开前翼尾涡下洗
        x_wing_le = _clamp(0.54 * fuselage_length, 0.20,
                           max(0.20, fuselage_length - root_chord - 0.06 * fuselage_length))
        z_wing = -0.35 * fuselage_radius
    elif spec.configuration == "tandem":
        # 串列翼：前翼低置靠前并带正安装角差（Decalage），后翼高置尾段
        x_wing_le = _clamp(0.22 * fuselage_length, 0.10,
                           max(0.10, fuselage_length - root_chord))
        z_wing = -0.38 * fuselage_radius
        tandem_dec = float(
            optimization.get("tandem_decalage_deg")
            if optimization.get("tandem_decalage_deg") is not None
            else getattr(spec, "tandem_decalage_deg", 1.3)
        )
        wing_incidence = _clamp(tandem_dec, 0.0, 6.0)
    tail_arm_guess = _clamp(float(fuselage_rules.get("tail_arm_m", 0.48 * fuselage_length + 0.25 * mac)),
                            0.55 * mac + 0.35, fuselage_length)
    x_tail_guess = x_wing_le + tail_arm_guess

    wing = {
        "name": "MainWing",
        "span_m": round(span, 4),
        "root_chord_m": round(root_chord, 4),
        "tip_chord_m": round(tip_chord, 4),
        "sweep_deg": float(sweep_deg),
        "dihedral_deg": float(dihedral_deg),
        "twist_deg": round(wing_twist, 2),
        "incidence_deg": round(wing_incidence, 2),
        "x_le_m": round(x_wing_le, 4),
        "z_m": round(z_wing, 4),
        "airfoil": spec.airfoil_root,
        "symmetry": True,
    }

    geometry: dict[str, Any] = {
        "configuration": spec.configuration,
        "fuselage": {
            "name": "Fuselage",
            "length_m": round(fuselage_length, 4),
            "max_diameter_m": round(fuselage_diameter, 4),
            "x_m": 0.0,
            "z_m": 0.0,
            "width_ratio": fuselage_rules["width_ratio"],
            "style": fuselage_rules["style"],
            "style_label": fuselage_rules["style_label"],
            "rationale": fuselage_rules["rationale"],
            "radius_m": fuselage_rules.get("radius_m"),
            "length_diameter_ratio": fuselage_rules["length_diameter_ratio"],
            "tail_arm_m": fuselage_rules.get("tail_arm_m"),
            "nose_m": fuselage_rules.get("nose_m"),
            "wing_x_le_m": fuselage_rules.get("wing_x_le_m"),
            "xcg_m": fuselage_rules.get("xcg_m"),
            "np_target_m": fuselage_rules.get("np_target_m"),
            "section": fuselage_rules.get("section", "ellipse"),
            "section_exponent": fuselage_rules.get("section_exponent", 2.0),
            "stations": fuselage_rules["stations"],
        },
        "wing": wing,
        "control_surfaces": [],
        "sizing": {
            "atmosphere": {key: round(value, 6) for key, value in atmosphere.items()},
            "weight_n": round(weight, 3),
            "area_m2": round(area, 4),
            "span_m": round(span, 4),
            "aspect_ratio": round(ar, 3),
            "mac_m": round(mac, 4),
            "wing_loading_kgm2": round(spec.mtow_kg / area, 3),
            "area_required_m2": round(area_required, 4),
            "clmax_effective": round(clmax_eff, 4),
            "stall_speed_ms": round(math.sqrt(2.0 * weight / (rho * area * clmax_eff)), 3),
            "tail_arm_guess_m": round(tail_arm_guess, 4),
        },
        "mission_sizing": mission_env,
    }

    # 飞翼默认无独立机身；只有显式 fuselage_style 时才生成中央体。
    if spec.configuration == "flying_wing" and not getattr(spec, "fuselage_style", None):
        geometry["fuselage"] = None
        geometry["wing"]["x_le_m"] = 0.02
        geometry["wing"]["z_m"] = 0.0
        geometry["sizing"]["fuselage_note"] = "飞翼构型无独立机身（翼身融合）"

    if spec.configuration == "flying_wing":
        # 若显式带中央体机身，先完成主翼根部裁剪再计算翼梢小翼安装坐标
        if geometry.get("fuselage") is not None:
            _trim_root_panels(geometry, spec)
        # OpenVSP 对称机翼自动镜像控制面，u_start/u_end 必须在 [0, 1] 内
        geometry["control_surfaces"] = [
            {"component": "wing", "name": "Elevon", "u_start": 0.45, "u_end": 0.95,
             "chord_fraction": 0.22},
        ]
        fw_x_le = float(geometry["wing"]["x_le_m"])
        fw_z = float(geometry["wing"].get("z_m", 0.0))
        half_span = 0.5 * span
        # 后掠飞翼的焦点位于后掠气动中心之后，初估重心计入后掠偏移
        sweep_rad = math.radians(max(sweep_deg, 0.0))
        xcg_fw = fw_x_le + 0.25 * mac + 0.18 * half_span * math.tan(sweep_rad)
        geometry["sizing"]["tail_note"] = "飞翼布局无独立水平尾翼（反射翼型 + 翼尖负扭转自配平）"
        geometry["sizing"]["aspect_ratio"] = round(ar, 3)
        geometry["sizing"]["effective_lifting_area_m2"] = round(area, 4)
        geometry["sizing"]["xcg_initial_m"] = round(xcg_fw, 4)

        # 默认配备对称翼梢小翼（Tip Winglets）提供航向静稳定并抑制翼尖涡诱导阻力
        wl_flag = getattr(spec, "winglet_enabled", None)
        use_winglet = True if wl_flag is None else bool(wl_flag)
        if use_winglet:
            wl_scale = _clamp(
                float(optimization.get("winglet_scale")
                      if optimization.get("winglet_scale") is not None
                      else getattr(spec, "winglet_scale", 1.0) or 1.0),
                0.5, 2.2,
            )
            wl_height = _clamp(0.11 * span * wl_scale, 0.12, 0.85)
            wl_root = max(tip_chord, 0.08)
            wl_tip = max(0.55 * wl_root, 0.05)
            wl_cant = 82.0
            # OpenVSP 翼段按面板上反角旋转：展向偏移按 cos/sin(dihedral) 精确贴合翼尖 1/4 弦
            dih_rad = math.radians(dihedral_deg)
            y_root_w = float(geometry["wing"].get("root_y_m") or 0.0)
            exp_half = max(half_span - y_root_w, 0.05)
            x_base = float(geometry["wing"].get("exposed_x_le_m") if geometry["wing"].get("trimmed_to_fuselage") else fw_x_le)
            z_base = float(geometry["wing"].get("exposed_z_m") if geometry["wing"].get("trimmed_to_fuselage") else fw_z)
            rc_base = float(geometry["wing"].get("exposed_root_chord_m") if geometry["wing"].get("trimmed_to_fuselage") else root_chord)
            y_tip = y_root_w + exp_half * math.cos(dih_rad)
            x_tip_le = x_base + exp_half * math.tan(math.radians(sweep_deg)) + 0.25 * (rc_base - tip_chord)
            z_tip = z_base + exp_half * math.sin(dih_rad)
            wl_panel_area = 0.5 * (wl_root + wl_tip) * wl_height
            wl_total_area = 2.0 * wl_panel_area
            wl_proj_v = wl_total_area * math.sin(math.radians(wl_cant))
            lv_wl = max((x_tip_le + 0.25 * wl_root) - xcg_fw, 0.10)
            geometry["winglet"] = {
                "name": "Winglet",
                "panel_height_m": round(wl_height, 4),
                "root_chord_m": round(wl_root, 4),
                "tip_chord_m": round(wl_tip, 4),
                "area_m2": round(wl_total_area, 5),
                "projected_vertical_m2": round(wl_proj_v, 5),
                "cant_deg": wl_cant,
                "sweep_deg": 35.0,
                "x_le_m": round(x_tip_le, 4),
                "y_m": round(y_tip, 4),
                "z_m": round(z_tip, 4),
                "airfoil": "NACA0012",
            }
            geometry["sizing"]["winglet_area_m2"] = round(wl_total_area, 5)
            geometry["sizing"]["winglet_volume_coeff"] = round(wl_proj_v * lv_wl / max(area * span, 1e-9), 5)
            geometry["sizing"]["tail_note"] = "飞翼布局：反射翼型 + 翼尖负扭转自配平 + 对称翼梢小翼航向增稳"

        if bool(getattr(spec, "flying_wing_vertical_tail", False)):
            vv = float(getattr(spec, "tail_volume_v", 0.035) or 0.035)
            has_fuse = geometry.get("fuselage") is not None
            tail_arm = max(0.55 * fuselage_length, 0.8 * mac) if has_fuse else max(0.65 * root_chord, 0.55 * mac)
            sv = max(vv * area * span / max(tail_arm, 0.1), 0.005)
            v_span = math.sqrt(2.2 * sv)
            v_taper = 0.40
            v_root = 2.0 * sv / (v_span * (1.0 + v_taper))
            v_tip = v_root * v_taper
            if has_fuse:
                x_v = min(
                    max(x_wing_le + 0.55 * fuselage_length,
                        fuselage_length - v_root - 0.03 * fuselage_length),
                    fuselage_length - v_root - 0.01 * fuselage_length,
                )
                z_v = round(radius_at_x(geometry["fuselage"], x_v + 0.35 * v_root) + 0.002, 4)
            else:
                # 无机身飞翼：将中央垂尾贴合在主翼中心段后缘区域，避免悬空
                x_v = max(fw_x_le + 0.45 * root_chord, fw_x_le + root_chord - v_root)
                z_v = round(fw_z + 0.02 * root_chord, 4)
            geometry["vtail_conventional"] = {
                "name": "WingFin",
                "span_m": round(v_span, 4),
                "root_chord_m": round(v_root, 4),
                "tip_chord_m": round(v_tip, 4),
                "area_m2": round(sv, 5),
                "x_le_m": round(x_v, 4),
                "z_m": z_v,
                "sweep_deg": 25.0,
                "airfoil": "NACA0012",
            }
            geometry["control_surfaces"].append(
                {"component": "vtail", "name": "Rudder", "u_start": 0.0,
                 "u_end": 1.0, "chord_fraction": 0.30})
            geometry["sizing"]["vtail_volume_target"] = round(vv, 5)
        return geometry

    # ---- 尾容量 → 尾翼尺寸 ----------------------------------------------
    tail_arm = _clamp(tail_arm_guess, 0.3 * fuselage_length, 0.95 * fuselage_length)
    vh = spec.tail_volume_h
    vv = spec.tail_volume_v
    htail_equivalent_area = vh * area * mac / tail_arm * tail_scale * spec.tail_scale_h
    vtail_equivalent_area = vv * area * span / tail_arm * tail_scale * spec.tail_scale_v
    tail_x_le_max = fuselage_length * 0.985

    if spec.configuration == "vtail":
        # Purser-Campbell / Raymer V 尾投影关系：S_h = S_vtail * cos^2(γ), S_v = S_vtail * sin^2(γ)
        # 同时支持正 V 尾（+20°~+65°）与倒 V 尾（-65°~-20°），并按实际气动尾臂二次校准避免 Vh 虚高过稳
        tail_dih = float(
            optimization.get("tail_dihedral_deg")
            if optimization.get("tail_dihedral_deg") is not None
            else spec.tail_dihedral_deg
        )
        sign_dih = -1.0 if tail_dih < 0.0 else 1.0
        abs_dih = _clamp(abs(tail_dih), 20.0, 65.0)
        gamma = math.radians(sign_dih * abs_dih)
        panel_ar = 2.8
        panel_taper = 0.50
        lh_est = tail_arm
        for _ in range(2):
            sh_req = vh * area * mac / max(lh_est, 0.20) * tail_scale * spec.tail_scale_h
            sv_req = vv * area * span / max(lh_est, 0.20) * tail_scale * spec.tail_scale_v
            panel_area = max(
                sh_req / (2.0 * max(math.cos(gamma) ** 2, 0.15)),
                sv_req / (2.0 * max(math.sin(gamma) ** 2, 0.15)),
            )
            panel_span = math.sqrt(panel_ar * panel_area)
            panel_root = 2.0 * panel_area / (panel_span * (1.0 + panel_taper))
            panel_tip = panel_root * panel_taper
            x_tail_le = max(x_wing_le + 0.45 * fuselage_length,
                            fuselage_length - panel_root - 0.015 * fuselage_length)
            x_tail_le = min(x_tail_le, tail_x_le_max - panel_root)
            x_tail_le = max(x_tail_le, x_wing_le + mac)
            lh_est = max((x_tail_le + 0.25 * panel_root) - (x_wing_le + 0.25 * mac), 0.20)
        r_tail_spine = radius_at_x(geometry["fuselage"], x_tail_le + 0.35 * panel_root)
        z_vtail = round(sign_dih * (r_tail_spine + 0.002), 4)
        geometry["vtail"] = {
            "name": "VTail",
            "panel_span_m": round(panel_span, 4),
            "root_chord_m": round(panel_root, 4),
            "tip_chord_m": round(panel_tip, 4),
            "area_m2": round(2.0 * panel_area, 5),
            "dihedral_deg": round(math.degrees(gamma), 2),
            "sweep_deg": 20.0,
            "x_le_m": round(x_tail_le, 4),
            "z_m": z_vtail,
            "airfoil": "NACA0012",
        }
        geometry["control_surfaces"] = [
            {"component": "wing", "name": "Aileron", "u_start": 0.55, "u_end": 0.95,
             "chord_fraction": 0.22},
            {"component": "vtail", "name": "Ruddervator", "u_start": 0.05, "u_end": 0.95,
             "chord_fraction": 0.30},
        ]
        tail_area_total = 2.0 * panel_area
        tail_arm = lh_est
    else:
        htail_ar = 4.0
        htail_taper = 0.45
        lh_est = tail_arm
        for _ in range(2):
            htail_area_eff = vh * area * mac / max(lh_est, 0.20) * tail_scale * spec.tail_scale_h
            htail_span = math.sqrt(htail_ar * htail_area_eff)
            htail_root = 2.0 * htail_area_eff / (htail_span * (1.0 + htail_taper))
            htail_tip = htail_root * htail_taper
            x_htail_le = min(max(x_wing_le + 0.55 * fuselage_length,
                                 fuselage_length - htail_root - 0.02 * fuselage_length),
                             tail_x_le_max - htail_root)
            lh_est = max((x_htail_le + 0.25 * htail_root) - (x_wing_le + 0.25 * mac), 0.20)
        htail_equivalent_area = htail_area_eff
        vtail_ar = 2.2
        twin_vtail = bool(getattr(spec, "twin_vtail", False))
        vtail_area_each = vtail_equivalent_area / (2.0 if twin_vtail else 1.0)
        vtail_span = math.sqrt(vtail_ar * vtail_area_each)
        vtail_taper = 0.40
        vtail_root = 2.0 * vtail_area_each / (vtail_span * (1.0 + vtail_taper))
        vtail_tip = vtail_root * vtail_taper
        x_vtail_le = min(max(x_wing_le + 0.60 * fuselage_length,
                             fuselage_length - vtail_root - 0.02 * fuselage_length),
                         tail_x_le_max - vtail_root)
        geometry["htail"] = {
            "name": "HTail",
            "span_m": round(htail_span, 4),
            "root_chord_m": round(htail_root, 4),
            "tip_chord_m": round(htail_tip, 4),
            "x_le_m": round(x_htail_le, 4),
            "z_m": 0.0,
            "sweep_deg": 12.0,
            "airfoil": "NACA0012",
        }
        vtail_z = round(radius_at_x(geometry["fuselage"], x_vtail_le + 0.35 * vtail_root) + 0.002, 4)
        vtail_name = "VTailL" if twin_vtail else "VTail"
        vtail_left_y = 0.0
        if twin_vtail:
            # 双垂尾装在平尾两端，左右各一片；每片面积为目标垂尾总面积的一半。
            vtail_left_y = -0.5 * htail_span
            vtail_z = 0.0
        geometry["vtail_conventional"] = {
            "name": vtail_name,
            "span_m": round(vtail_span, 4),
            "root_chord_m": round(vtail_root, 4),
            "tip_chord_m": round(vtail_tip, 4),
            "x_le_m": round(x_vtail_le, 4),
            "z_m": vtail_z,
            "y_offset_m": round(vtail_left_y, 4),
            "sweep_deg": 30.0,
            "airfoil": "NACA0012",
        }
        if twin_vtail:
            geometry["vtail_right"] = {
                "name": "VTailR",
                "span_m": round(vtail_span, 4),
                "root_chord_m": round(vtail_root, 4),
                "tip_chord_m": round(vtail_tip, 4),
                "x_le_m": round(x_vtail_le, 4),
                "z_m": vtail_z,
                "y_offset_m": round(0.5 * htail_span, 4),
                "sweep_deg": 30.0,
                "airfoil": "NACA0012",
            }
        # ---- 垂尾容量校核：按实际尾臂投影 Vv 修正到目标值并防止后缘探出机尾 ----
        vtc = geometry.get("vtail_conventional")
        if vtc:
            vt_right = geometry.get("vtail_right")
            vtail_parts = [vtc] + ([vt_right] if vt_right else [])
            area_v_each = 0.5 * (float(vtc["root_chord_m"]) + float(vtc["tip_chord_m"])) * float(vtc["span_m"])
            for part in vtail_parts:
                part["area_m2"] = round(0.5 * (float(part["root_chord_m"]) + float(part["tip_chord_m"])) * float(part["span_m"]), 5)
            lv = max((float(vtc["x_le_m"]) + 0.25 * float(vtc["root_chord_m"])) -
                     (x_wing_le + 0.25 * mac), 0.05)
            actual_vv = area_v_each * len(vtail_parts) * lv / max(area * span, 1e-9)
            target_vv = vv * tail_scale * spec.tail_scale_v
            if actual_vv > 0 and target_vv > 0 and (actual_vv / target_vv > 1.08 or actual_vv / target_vv < 0.92):
                scale = _clamp(math.sqrt(target_vv / actual_vv), 0.75, 1.25)
                for part in vtail_parts:
                    part["span_m"] = round(float(part["span_m"]) * scale, 4)
                    part["root_chord_m"] = round(float(part["root_chord_m"]) * scale, 4)
                    part["tip_chord_m"] = round(float(part["tip_chord_m"]) * scale, 4)
                    part["area_m2"] = round(0.5 * (float(part["root_chord_m"]) + float(part["tip_chord_m"])) * float(part["span_m"]), 5)
                    # 缩放后同步钳位 x_le_m，防止垂尾后缘探出机尾端盖
                    part["x_le_m"] = round(min(float(part["x_le_m"]), tail_x_le_max - float(part["root_chord_m"])), 4)
                    part["z_m"] = round(
                        radius_at_x(geometry["fuselage"], float(part["x_le_m"]) + 0.35 * float(part["root_chord_m"])) + 0.002,
                        4,
                    ) if not twin_vtail else 0.0
                area_v_each = float(vtc.get("area_m2", area_v_each))
            total_area_v = area_v_each * len(vtail_parts)
            total_volume_coeff = total_area_v * lv / max(area * span, 1e-9)
            for part in vtail_parts:
                part["single_volume_coeff"] = round(area_v_each * lv / max(area * span, 1e-9), 5)
                part["volume_coeff"] = round(total_volume_coeff, 5)
                part["volume_target"] = round(target_vv, 5)
            geometry["sizing"]["vtail_volume_coeff"] = round(total_volume_coeff, 5)
            geometry["sizing"]["vtail_volume_target"] = round(target_vv, 5)
            geometry["sizing"]["vtail_total_area_m2"] = round(total_area_v, 5)
            geometry["sizing"]["twin_vtail"] = twin_vtail

        geometry["control_surfaces"] = [
            {"component": "wing", "name": "Aileron", "u_start": 0.55, "u_end": 0.95,
             "chord_fraction": 0.22},
            {"component": "htail", "name": "Elevator", "u_start": 0.0, "u_end": 1.0,
             "chord_fraction": 0.30},
        ]
        if twin_vtail:
            geometry["control_surfaces"].extend([
                {"component": "VTailL", "name": "RudderL", "u_start": 0.0, "u_end": 1.0,
                 "chord_fraction": 0.30},
                {"component": "VTailR", "name": "RudderR", "u_start": 0.0, "u_end": 1.0,
                 "chord_fraction": 0.30},
            ])
        else:
            geometry["control_surfaces"].append(
                {"component": "vtail", "name": "Rudder", "u_start": 0.0, "u_end": 1.0,
                 "chord_fraction": 0.30})
        tail_area_total = htail_equivalent_area + vtail_equivalent_area

    # ---- 鸭翼 / 串列翼布局转换 -------------------------------------------------
    effective_lifting_area = area
    xcg_initial = x_wing_le + 0.25 * mac
    if spec.configuration == "canard":
        canard_scale = _clamp(
            float(optimization.get("canard_area_scale")
                  if optimization.get("canard_area_scale") is not None
                  else getattr(spec, "canard_area_scale", 1.0) or 1.0),
            0.40, 1.80,
        )
        canard_inc = _clamp(
            float(optimization.get("canard_incidence_deg")
                  if optimization.get("canard_incidence_deg") is not None
                  else getattr(spec, "canard_incidence_deg", 3.5)),
            -2.0, 8.0,
        )
        # 按目标鸭翼容积系数 Vc≈0.34（工程典型 0.15~0.45）定面积，兼顾抬头配平与前翼先失速
        canard_taper = 0.55
        canard_ar = 4.6
        l_canard_est = max((x_wing_le + 0.25 * mac) - 0.12 * fuselage_length, 0.25 * fuselage_length)
        vc_target = 0.34
        canard_area_base = _clamp(vc_target * area * mac / max(l_canard_est, 0.15), 0.11 * area, 0.22 * area)
        canard_area = _clamp(canard_area_base * canard_scale, 0.05, 0.34 * area)
        canard_span = math.sqrt(canard_ar * canard_area)
        canard_root = 2.0 * canard_area / (canard_span * (1.0 + canard_taper))
        canard_tip = canard_root * canard_taper
        canard_le = _clamp(0.06 * fuselage_length, 0.03 * fuselage_length,
                           max(0.04 * fuselage_length, x_wing_le - canard_root - 0.12 * fuselage_length))
        # 高置鸭翼（机身上肩），与低置主翼拉开垂直错位避开尾涡干扰
        canard_z = round(0.42 * fuselage_radius, 4)
        l_canard = max((x_wing_le + 0.25 * mac) - (canard_le + 0.25 * canard_root), 0.10)
        vc_actual = canard_area * l_canard / max(area * mac, 1e-9)
        canard_af = str(getattr(spec, "canard_airfoil", "NACA2412") or "NACA2412")
        geometry["canard"] = {
            "name": "Canard",
            "span_m": round(canard_span, 4),
            "root_chord_m": round(canard_root, 4),
            "tip_chord_m": round(canard_tip, 4),
            "area_m2": round(canard_area, 5),
            "sweep_deg": 8.0,
            "dihedral_deg": 0.0,
            "twist_deg": 0.0,
            "incidence_deg": round(canard_inc, 2),
            "x_le_m": round(canard_le, 4),
            "z_m": canard_z,
            "airfoil": canard_af,
            "symmetry": True,
            "volume_coeff": round(vc_actual, 4),
        }
        geometry.pop("htail", None)
        geometry["control_surfaces"] = [
            {"component": "wing", "name": "Aileron", "u_start": 0.55, "u_end": 0.95,
             "chord_fraction": 0.22},
            {"component": "canard", "name": "Elevator", "u_start": 0.0, "u_end": 1.0,
             "chord_fraction": 0.30},
            {"component": "vtail", "name": "Rudder", "u_start": 0.0, "u_end": 1.0,
             "chord_fraction": 0.30},
        ]
        vtail_area = _vtail_area_total(geometry)
        tail_area_total = canard_area + vtail_area
        effective_lifting_area = area + 0.85 * canard_area
        xcg_initial = max(canard_le + canard_root + 0.05, x_wing_le + 0.08 * mac)
        geometry["sizing"].update({
            "canard_area_m2": round(canard_area, 4),
            "canard_volume_coeff": round(vc_actual, 4),
            "canard_volume_target": 0.28,
            "canard_decalage_deg": round(canard_inc - wing_incidence, 2),
            "vertical_stagger_m": round(canard_z - z_wing, 4),
            "vertical_stagger_mac": round((canard_z - z_wing) / max(mac, 1e-6), 3),
            "effective_lifting_area_m2": round(effective_lifting_area, 4),
            "stall_speed_ms": round(math.sqrt(2.0 * weight / max(rho * effective_lifting_area * clmax_eff, 1e-9)), 3),
            "tail_area_total_m2": round(tail_area_total, 4),
            "layout_note": f"高置弯度鸭翼（安装角 {canard_inc:+.1f}°）+ 低置主翼 + 垂尾（配平与前翼先失速）",
        })
    elif spec.configuration == "tandem":
        # 后翼作为第二主升力翼：高置机身上肩 + 弯度升力翼型，与低置正安装角前翼构成高低错位串列翼
        rear_scale = _clamp(
            float(optimization.get("tandem_rear_scale")
                  if optimization.get("tandem_rear_scale") is not None
                  else getattr(spec, "tandem_rear_scale", 1.0) or 1.0),
            0.60, 1.40,
        )
        rear_area = 0.85 * area * rear_scale
        rear_span = 0.96 * span * math.sqrt(rear_scale)
        if spec.max_span_m:
            rear_span = min(rear_span, float(spec.max_span_m))
        rear_taper = 0.55
        rear_root = 2.0 * rear_area / (rear_span * (1.0 + rear_taper))
        rear_tip = rear_root * rear_taper
        x_rear = _clamp(max(x_wing_le + 0.44 * fuselage_length, 0.62 * fuselage_length),
                        0.38 * fuselage_length,
                        max(0.38 * fuselage_length, fuselage_length - rear_root - 0.04 * fuselage_length))
        z_rear = round(0.42 * fuselage_radius, 4)
        geometry["tandem_wing"] = {
            "name": "TandemWing",
            "span_m": round(rear_span, 4),
            "root_chord_m": round(rear_root, 4),
            "tip_chord_m": round(rear_tip, 4),
            "area_m2": round(rear_area, 5),
            "sweep_deg": 4.0,
            "dihedral_deg": 2.0,
            "twist_deg": 0.0,
            "incidence_deg": 0.0,
            "x_le_m": round(x_rear, 4),
            "z_m": z_rear,
            "airfoil": spec.airfoil_root,
            "symmetry": True,
        }
        geometry.pop("htail", None)
        geometry["control_surfaces"] = [
            {"component": "wing", "name": "Aileron", "u_start": 0.55, "u_end": 0.95,
             "chord_fraction": 0.22},
            {"component": "tandem_wing", "name": "Elevator", "u_start": 0.0, "u_end": 1.0,
             "chord_fraction": 0.30},
            {"component": "vtail", "name": "Rudder", "u_start": 0.0, "u_end": 1.0,
             "chord_fraction": 0.30},
        ]
        vtail_area = _vtail_area_total(geometry)
        tail_area_total = rear_area + vtail_area
        effective_lifting_area = area + rear_area
        xcg_initial = x_wing_le + 0.42 * (x_rear - x_wing_le)
        geometry["sizing"].update({
            "front_wing_area_m2": round(area, 4),
            "tandem_area_m2": round(rear_area, 4),
            "tandem_total_area_m2": round(effective_lifting_area, 4),
            "effective_lifting_area_m2": round(effective_lifting_area, 4),
            "tandem_decalage_deg": round(wing_incidence, 2),
            "vertical_stagger_m": round(z_rear - z_wing, 4),
            "vertical_stagger_mac": round((z_rear - z_wing) / max(mac, 1e-6), 3),
            "wing_loading_kgm2": round(spec.mtow_kg / max(effective_lifting_area, 1e-6), 3),
            "stall_speed_ms": round(math.sqrt(2.0 * weight / max(rho * effective_lifting_area * clmax_eff, 1e-9)), 3),
            "tail_area_total_m2": round(tail_area_total, 4),
            "layout_note": f"低置前翼（安装角 {wing_incidence:+.1f}°）+ 高置弯度后翼（双升力面总面积 {effective_lifting_area:.2f} m²）",
        })

    if sources.get("fuselage_disabled"):
        geometry["fuselage"] = None
        geometry["sizing"]["fuselage_note"] = "正向设计已取消机身部件"
    else:
        _trim_root_panels(geometry, spec)

    # 非飞翼布局若显式启用翼梢小翼，则在主翼翼尖挂载对称翼梢小翼
    if getattr(spec, "winglet_enabled", None) is True and "winglet" not in geometry:
        wl_scale = _clamp(
            float(optimization.get("winglet_scale")
                  if optimization.get("winglet_scale") is not None
                  else getattr(spec, "winglet_scale", 1.0) or 1.0),
            0.3, 2.2,
        )
        wl_height = _clamp(0.10 * span * wl_scale, 0.10, 0.90)
        wl_root = max(tip_chord, 0.08)
        wl_tip = max(0.55 * wl_root, 0.05)
        wl_cant = 80.0
        half_span = 0.5 * span
        dih_rad = math.radians(dihedral_deg)
        y_root_w = float(geometry["wing"].get("root_y_m") or 0.0)
        exp_half = max(half_span - y_root_w, 0.05)
        x_base = float(geometry["wing"].get("exposed_x_le_m") if geometry["wing"].get("trimmed_to_fuselage") else geometry["wing"]["x_le_m"])
        z_base = float(geometry["wing"].get("exposed_z_m") if geometry["wing"].get("trimmed_to_fuselage") else geometry["wing"]["z_m"])
        rc_base = float(geometry["wing"].get("exposed_root_chord_m") if geometry["wing"].get("trimmed_to_fuselage") else root_chord)
        y_tip = y_root_w + exp_half * math.cos(dih_rad)
        x_tip_le = x_base + exp_half * math.tan(math.radians(sweep_deg)) + 0.25 * (rc_base - tip_chord)
        z_tip = z_base + exp_half * math.sin(dih_rad)
        wl_panel_area = 0.5 * (wl_root + wl_tip) * wl_height
        geometry["winglet"] = {
            "name": "Winglet",
            "panel_height_m": round(wl_height, 4),
            "root_chord_m": round(wl_root, 4),
            "tip_chord_m": round(wl_tip, 4),
            "area_m2": round(2.0 * wl_panel_area, 5),
            "projected_vertical_m2": round(2.0 * wl_panel_area * math.sin(math.radians(wl_cant)), 5),
            "cant_deg": wl_cant,
            "sweep_deg": 35.0,
            "x_le_m": round(x_tip_le, 4),
            "y_m": round(y_tip, 4),
            "z_m": round(z_tip, 4),
            "airfoil": "NACA0012",
        }
        geometry["sizing"]["winglet_area_m2"] = round(2.0 * wl_panel_area, 5)

    if sources.get("cg_percent_mac") is not None:
        try:
            cg_pct = _clamp(float(sources["cg_percent_mac"]), 5.0, 65.0)
            xcg_initial = x_wing_le + (cg_pct / 100.0) * mac
        except (TypeError, ValueError):
            pass

    geometry["sizing"].update({
        "tail_arm_m": round(tail_arm, 4),
        "tail_area_total_m2": round(tail_area_total, 4),
        "htail_equivalent_area_m2": round(htail_equivalent_area, 4),
        "vtail_equivalent_area_m2": round(vtail_equivalent_area, 4),
        "effective_lifting_area_m2": round(effective_lifting_area, 4),
        "xcg_initial_m": round(xcg_initial, 4),
        "mac_m": round(mac, 4),
        "area_m2": round(area, 4),
        "aspect_ratio": round(ar, 3),
    })
    return geometry


# --------------------------------------------------------------------------- #
# 案例基线（上传 .vsp3 作为设计/优化基线）
# --------------------------------------------------------------------------- #
def _case_tail_area_ratio(case_parameters: dict[str, Any]) -> float | None:
    """案例尾翼总面积 / 主翼面积（用于保持案例尾翼规模比例）。"""
    wings = case_parameters.get("wings")
    if not isinstance(wings, list) or not wings:
        return None
    main = case_parameters.get("wing") if isinstance(case_parameters.get("wing"),
                                                     dict) else {}
    main_area = float(main.get("area_m2") or 0.0)
    if main_area <= 0:
        return None
    tail_total = 0.0
    for item in wings:
        if not isinstance(item, dict):
            continue
        area = float(item.get("area_m2") or 0.0)
        if abs(area - main_area) > 1e-9:
            tail_total += area
    return tail_total / main_area if tail_total > 0 else None


def apply_case_baseline(spec: DesignSpec, case_parameters: dict[str, Any],
                        span_allowance: float = 1.15) -> dict[str, Any]:
    """把已有 .vsp3 案例参数并入 spec 作为设计基线（案例优先于文本 sizing 默认值）。

    规则：
    - prompt/附件中**显式给出**的参数优先（``spec.sources`` 记录来源）；
    - 未显式修改的参数采用案例值（主翼 S/AR/taper/sweep/dihedral、机身长/径）；
    - 翼展：prompt 未给出时给案例翼展 ``span_allowance`` 倍余量作为约束上限；
    - 尾翼：按案例“尾翼/机翼面积比”对整体尾翼面积做缩放。

    返回实际采用的参数字典（供日志与 result.json 记录）。
    """
    if not isinstance(case_parameters, dict) or not case_parameters.get("ok"):
        return {}
    wing = case_parameters.get("wing") if isinstance(case_parameters.get("wing"),
                                                    dict) else {}
    fuselage = (case_parameters.get("fuselage")
                if isinstance(case_parameters.get("fuselage"), dict) else {})
    sources = spec.sources or {}
    applied: dict[str, Any] = {}

    def prompt_has(field: str) -> bool:
        return field in sources

    def use(field: str, value: Any, transform=None) -> None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return
        if not math.isfinite(number):
            return
        if transform is not None:
            number = transform(number)
        if not math.isfinite(number):
            return
        setattr(spec, field, number)
        applied[field] = round(number, 4)

    if wing.get("area_m2") is not None and not prompt_has("wing_area_m2"):
        use("wing_area_m2", wing["area_m2"])
    if wing.get("aspect_ratio") is not None and not prompt_has("aspect_ratio"):
        use("aspect_ratio", wing["aspect_ratio"])
    if wing.get("taper_ratio") is not None and not prompt_has("taper_ratio"):
        use("taper_ratio", wing["taper_ratio"],
            transform=lambda value: _clamp(value, 0.25, 0.9))
    if wing.get("sweep_deg") is not None and not prompt_has("sweep_deg"):
        use("sweep_deg", wing["sweep_deg"])
    if wing.get("dihedral_deg") is not None and not prompt_has("dihedral_deg"):
        use("dihedral_deg", wing["dihedral_deg"])
    if fuselage.get("length_m") is not None and not prompt_has("fuselage_length_m"):
        use("fuselage_length_m", fuselage["length_m"])
    if (fuselage.get("max_diameter_m") is not None
            and not prompt_has("fuselage_diameter_m")):
        use("fuselage_diameter_m", fuselage["max_diameter_m"])
    if wing.get("span_m") is not None and not prompt_has("max_span_m"):
        case_span = float(wing["span_m"])
        existing = float(spec.max_span_m) if spec.max_span_m else 0.0
        spec.max_span_m = max(existing, case_span * float(span_allowance))
        applied["max_span_m"] = round(spec.max_span_m, 4)
    tail_ratio = _case_tail_area_ratio(case_parameters)
    if tail_ratio and not (prompt_has("tail_scale_h") or prompt_has("tail_scale_v")):
        try:
            baseline_geometry = size_aircraft(spec)
            sizing = baseline_geometry.get("sizing") or {}
            base_area = float(sizing.get("area_m2") or 0.0)
            base_tail = float(sizing.get("tail_area_total_m2") or 0.0)
            if base_area > 0 and base_tail > 0:
                scale = _clamp(tail_ratio * base_area / base_tail, 0.5, 2.0)
                if not prompt_has("tail_scale_h"):
                    spec.tail_scale_h = scale
                if not prompt_has("tail_scale_v"):
                    spec.tail_scale_v = scale
                applied["tail_area_scale"] = round(scale, 4)
        except Exception:  # pragma: no cover - 尾翼比例仅近似
            pass
    for field_name in applied:
        spec.sources[field_name] = "case_model"
    return applied


# --------------------------------------------------------------------------- #
# 设计引擎（状态机 + offline 流程）
# --------------------------------------------------------------------------- #
class Designer:
    """串联需求 → 几何 → 分析 → 优化 → 导出 → 报告。"""

    def __init__(self, config: AIConfig, logger: Logger, bridge: VSPBridge | None = None):
        self.config = config
        self.logger = logger
        self.bridge = bridge or VSPBridge(
            openvsp_root=config.vsp.get("openvsp_root"),
            vspaero_exe=config.vsp.get("vspaero_exe"),
            logger=logger,
            timeout_s=float(config.vsp.get("timeout_s", 300)),
        )
        self.output_dir = config.ensure_output_dir()
        self.spec: DesignSpec | None = None
        self.geometry: dict[str, Any] | None = None
        self.analysis: dict[str, Any] | None = None
        self.metrics: dict[str, Any] | None = None
        self.model_path: str | None = None
        self.report_path: str | None = None
        self.exports: dict[str, str] = {}
        self.optimization: dict[str, Any] = {}
        # 上传案例 .vsp3（作为设计/优化基线）
        self.case_model: str | None = (
            str(getattr(config, "case_model", "") or "").strip() or None)
        self.case_parameters: dict[str, Any] | None = None
        self.case_summary: dict[str, Any] | None = None
        self.case_applied: dict[str, Any] = {}
        self.based_on_case: bool = False
        self.parent_model: str | None = (
            str(getattr(config, "parent_model", "") or "").strip() or None)
        self.parent_result: str | None = (
            str(getattr(config, "parent_result", "") or "").strip() or None)
        self.parent_metrics_snapshot: dict[str, Any] | None = None
        self.modification_applied: list[str] = []
        self._analysis_pass = 0
        self.geometry_version = 0
        self._analyzed_version = -1
        self._reported_version = -1
        self._started = time.time()
        # 翼型是否由用户/LLM 明确指定；否则按任务/Re/Ma 从翼型库自动选择。
        self.airfoil_locked = False
        self.airfoil_selection: dict[str, Any] | None = None
        self.stability_iterations: list[dict[str, Any]] = []

    @property
    def has_stale_analysis(self) -> bool:
        return self.geometry is not None and (
            self.metrics is None or self._analyzed_version != self.geometry_version
        )

    @property
    def has_stale_report(self) -> bool:
        return self.report_path is None or self._reported_version != self.geometry_version

    # ------------------------------------------------------------------ 需求
    def _apply_case_baseline(self, spec: DesignSpec) -> dict[str, Any]:
        """读取上传案例并作为基线并入 spec（失败仅 warning，不致命）。"""
        # The GUI also passes the previous export as case_model. Its wing is
        # already trimmed at the fuselage, unlike the full-span design record.
        if (self.config.task == "modify" and self.parent_metrics_snapshot
                and self.parent_model and self.case_model
                and Path(self.case_model) == Path(self.parent_model)
                and spec.wing_area_m2 and spec.aspect_ratio):
            self.case_parameters = self.case_summary = None
            self.case_applied = {}
            self.based_on_case = False
            return {}
        if not self.case_model:
            self.based_on_case = False
            return {}
        if self.case_parameters is None:
            try:
                params = self.bridge.read_model_parameters(self.case_model)
            except Exception as exc:  # pragma: no cover - 环境异常兜底
                self.logger.warn(f"读取案例 .vsp3 失败（按需求重新设计）: {exc}")
                return {}
            if not params.get("ok"):
                self.logger.warn(
                    f"读取案例 .vsp3 失败（按需求重新设计）: {params.get('error')}")
                return {}
            self.case_parameters = params
            self.case_summary = summarize_case_parameters(params)
            wing = params.get("wing") if isinstance(params.get("wing"), dict) else {}
            fuselage = (params.get("fuselage")
                        if isinstance(params.get("fuselage"), dict) else {})
            self.logger.plan(f"读取上传案例作为设计基线: {self.case_model}")
            self.logger.status(
                f"案例参数: {Path(self.case_model).name} | "
                f"部件 {params.get('component_count')} | "
                f"主翼 S={wing.get('area_m2')} m², AR={wing.get('aspect_ratio')}, "
                f"λ={wing.get('taper_ratio')}, 后掠={wing.get('sweep_deg')}°, "
                f"上反={wing.get('dihedral_deg')}° | "
                f"机身 L={fuselage.get('length_m')} m, D={fuselage.get('max_diameter_m')} m")
        applied = apply_case_baseline(spec, self.case_parameters)
        self.case_applied = applied
        self.based_on_case = bool(applied)
        if applied:
            note_msg = (
                f"基于上传案例 {Path(self.case_model).name} 修改设计（采用 "
                f"{len(applied)} 项案例参数；需求中显式修改的参数优先）"
            )
            if note_msg not in spec.assumptions:
                spec.assumptions.append(note_msg)
            self.logger.status(
                f"基于案例修改: 采用 {len(applied)} 项案例参数 "
                f"({', '.join(sorted(applied))})，其余按需求修改")
        return applied

    def get_case_info(self) -> dict[str, Any]:
        """案例相关信息（供 result.json / 日志）。"""
        return {
            "case_model": self.case_model,
            "based_on_case": self.based_on_case,
            "case_parameters": self.case_summary,
            "case_applied": self.case_applied,
        }

    @staticmethod
    def _drop_inherited_assumptions(spec: DesignSpec, inherited: dict[str, Any]) -> None:
        """继承父设计后，移除已被父设计填补的“缺少输入/默认估算”假设，并同步方案名称。"""
        stale_by_key = {
            "mtow_kg": ("缺少必要输入: mtow", "未识别起飞重量"),
            "altitude_m": ("缺少必要输入: altitude", "未识别飞行高度"),
            "engine": ("未明确动力形式",),
            "stall_speed_max_ms": ("缺少必要输入: stall_speed_max",),
            "payload_kg": ("缺少必要输入: payload_mass", "缺少必要输入: payload"),
            "airfoil_root": ("未指定翼型",),
            "speed_cruise_ms": ("缺少必要输入: cruise_speed", "缺少必要输入: speed"),
        }
        prefixes = tuple(p for key in inherited for p in stale_by_key.get(key, ()))
        if prefixes:
            spec.assumptions = [a for a in spec.assumptions if not str(a).startswith(prefixes)]
        if "mtow_kg" in inherited or "engine" in inherited or "configuration" in inherited:
            if spec.configuration == "vtail" and spec.mtow_kg >= 100:
                spec.name = f"{spec.mtow_kg:.0f} kg 级 V 尾无人机"
            elif spec.engine == "electric":
                spec.name = f"{spec.mtow_kg:.0f} kg 级电动无人机"
            else:
                spec.name = f"{spec.mtow_kg:.0f} kg 级无人机"

    def load_parent_design(
        self,
        spec: DesignSpec,
        parent_model: str | None = None,
        parent_result: str | None = None,
    ) -> dict[str, Any]:
        """在 modify 模式下从上一轮 result.json 和/或 .vsp3 继承未显式修改的工况与几何参数。"""
        p_result = str(parent_result or self.parent_result or "").strip()
        p_model = str(parent_model or self.parent_model or "").strip()
        inherited: dict[str, Any] = {}
        sources = spec.sources or {}

        if p_result and Path(p_result).is_file():
            try:
                raw = json.loads(Path(p_result).read_text(encoding="utf-8"))
                p_metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
                p_design = p_metrics.get("design") if isinstance(p_metrics.get("design"), dict) else {}
                if not p_model and isinstance(raw.get("model_path"), str) and Path(raw["model_path"]).is_file():
                    p_model = raw["model_path"]
                    self.parent_model = p_model
                if p_metrics:
                    self.parent_metrics_snapshot = {
                        "aero": p_metrics.get("aero"),
                        "stability": p_metrics.get("stability"),
                        "cruise": p_metrics.get("cruise"),
                        "design": {
                            k: p_design.get(k) for k in (
                                "mtow_kg", "altitude_m", "speed_cruise_ms",
                                "configuration", "wing_area_m2", "aspect_ratio",
                                "actual_wing_area_m2", "actual_aspect_ratio",
                                "actual_span_m", "sweep_deg", "dihedral_deg",
                            ) if k in p_design
                        },
                    }
                # 将上一轮未在本次 prompt 中显式覆写的字段（含全部非规则布局参数）继承到 spec
                p_geom = p_metrics.get("geometry") if isinstance(p_metrics.get("geometry"), dict) else {}
                p_fuse = p_geom.get("fuselage") if isinstance(p_geom.get("fuselage"), dict) else {}
                inherit_keys = (
                    "mtow_kg", "altitude_m", "speed_min_ms", "speed_max_ms",
                    "speed_cruise_ms", "payload_kg", "configuration", "engine",
                    "wing_area_m2", "aspect_ratio", "taper_ratio", "sweep_deg",
                    "dihedral_deg", "twist_deg", "wing_incidence_deg",
                    "winglet_enabled", "winglet_scale",
                    "canard_area_scale", "canard_incidence_deg", "canard_airfoil",
                    "tandem_rear_scale", "tandem_decalage_deg", "tandem_stagger_z_ratio",
                    "flying_wing_vertical_tail",
                    "airfoil_root", "static_margin",
                    "tail_dihedral_deg", "tail_volume_h", "tail_volume_v",
                    "tail_scale_h", "tail_scale_v", "twin_vtail", "max_span_m",
                    "fuselage_length_m", "fuselage_diameter_m",
                    "fuselage_length_scale", "fuselage_style", "trim_roots_to_fuselage",
                    "stall_speed_max_ms", "min_operating_speed_ms",
                )
                for key in inherit_keys:
                    src = str(sources.get(key, ""))
                    # 默认占位来源允许被父设计覆盖；显式用户输入不可覆盖
                    is_explicit = bool(src) and not src.startswith("默认")
                    if is_explicit:
                        continue
                    val = p_design.get(key)
                    if val is None and key == "wing_area_m2":
                        val = p_design.get("actual_wing_area_m2")
                    elif val is None and key == "aspect_ratio":
                        val = p_design.get("actual_aspect_ratio")
                    elif val is None and key == "fuselage_length_m":
                        val = p_fuse.get("length_m")
                    elif val is None and key == "fuselage_diameter_m":
                        val = p_fuse.get("max_diameter_m")
                    if val is not None:
                        setattr(spec, key, val)
                        spec.sources[key] = "parent_result"
                        inherited[key] = val
                # 继承父设计的翼型后默认锁定，避免自动翼型库意外替换用户上一轮翼型
                if "airfoil_root" in inherited and not getattr(spec, "airfoil_locked", False):
                    spec.airfoil_locked = True
                if inherited:
                    self._drop_inherited_assumptions(spec, inherited)
                    self.logger.status(
                        f"已从上一轮设计结果继承 {len(inherited)} 项参数 "
                        f"({Path(p_result).name})"
                    )
            except Exception as exc:
                self.logger.warn(f"读取 parent_result 失败（继续使用当前需求）: {exc}")

        # 仅当未能从 parent_result 继承结构化参数时，才降级用 parent_model 作为几何案例基线；
        # 否则保留 based_on_case=False，使 modify 后仍可执行完整静稳定与准则闭环优化！
        if not inherited and p_model and Path(p_model).is_file() and not self.case_model:
            self.case_model = p_model
            self.logger.plan(f"使用上一轮模型作为修改基线: {p_model}")

        return inherited

    def parse_requirements(self, prompt: str | None = None) -> DesignSpec:
        prompt = prompt if prompt is not None else self.config.prompt
        self.logger.plan("解析自然语言需求 → 结构化设计 spec")
        spec = parse_requirements(prompt)
        self.spec = spec
        if self.config.task == "modify" or self.parent_result or self.parent_model:
            self.load_parent_design(spec)
        self._apply_case_baseline(spec)
        # 在加载完父设计 / 案例基线后再施加相对增量修改（如展弦比+15%、机身缩短10%）
        req_dict = spec.requirement_set if isinstance(spec.requirement_set, dict) else {}
        mod_ops = req_dict.get("modification_ops") or []
        if mod_ops:
            self.modification_applied = apply_modification_ops(spec, mod_ops)
            if self.modification_applied:
                self.logger.status("已应用相对修改: " + "；".join(self.modification_applied))
        if spec.airfoil_locked:
            self.airfoil_locked = True
        self.logger.status(
            f"需求解析完成: {spec.name} | MTOW {spec.mtow_kg:.0f} kg | "
            f"高度 {spec.altitude_m:.0f} m | 速度 {spec.speed_min_ms:.0f}~"
            f"{spec.speed_max_ms:.0f} m/s（巡航 {spec.speed_cruise_ms:.1f} m/s）| "
            f"{CONFIG_LABELS.get(spec.configuration, spec.configuration)} | "
            f"{ENGINE_LABELS.get(spec.engine, spec.engine)}"
            + (f" | 基于案例: {Path(self.case_model).name}"
               if self.based_on_case and self.case_model else ""))
        for item in spec.assumptions:
            self.logger.warn(f"需求假设: {item}")
        return spec

    # ------------------------------------------------------------------ 失效
    def _invalidate_downstream(self) -> None:
        """任何几何/参数变更前使旧分析、指标、导出和报告失效。"""
        self.metrics = None
        self.analysis = None
        self.report_path = None
        self.exports = {}
        self.model_path = None
        self._analysis_pass = 0

    # ------------------------------------------------------------------ 几何
    def _geometry_summary(self) -> dict[str, Any]:
        geometry = self.geometry or {}
        wing = geometry.get("wing", {})
        summary = {
            "configuration": geometry.get("configuration"),
            "wing": wing,
            "winglet": geometry.get("winglet"),
            "fuselage": geometry.get("fuselage", {}),
            "canard": geometry.get("canard"),
            "tandem_wing": geometry.get("tandem_wing"),
            "vtail": geometry.get("vtail"),
            "htail": geometry.get("htail"),
            "vtail_conventional": geometry.get("vtail_conventional"),
            "vtail_right": geometry.get("vtail_right"),
            "sizing": geometry.get("sizing", {}),
            "control_surfaces": geometry.get("control_surfaces", []),
            "model_path": self.model_path,
            "openvsp_version": self.bridge.version(),
        }
        return summary

    def size_aircraft(self, optimization: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.spec is None:
            raise VSPError("尚未解析设计需求")
        self.logger.plan("按需求进行机翼/尾翼/机身参数 sizing")
        geometry = size_aircraft(self.spec, optimization)
        self.geometry = geometry
        if not self.airfoil_locked and self.spec is not None and not getattr(
                self.spec, "airfoil_locked", False):
            try:
                from .airfoils import select_airfoil
                selection = select_airfoil(self.spec, geometry, self.logger)
                if selection:
                    self.airfoil_selection = selection
                    self.spec.airfoil_root = selection["name"]
                    geometry.setdefault("wing", {})["airfoil"] = selection["name"]
                    # 串列翼后翼同步采用匹配的弯度升力翼型
                    if isinstance(geometry.get("tandem_wing"), dict):
                        geometry["tandem_wing"]["airfoil"] = selection["name"]
            except Exception as exc:
                self.logger.warn(f"自动翼型选择失败，保留 {self.spec.airfoil_root}: {exc}")
        wing = geometry["wing"]
        sizing = geometry["sizing"]
        fuse = geometry.get("fuselage")
        fuse_len_text = f"机身长 {fuse['length_m']:.2f} m" if fuse else "无独立机身"
        self.logger.status(
            f"参数 sizing: S={sizing.get('area_m2', 0):.3f} m², "
            f"b={wing['span_m']:.2f} m, AR={sizing.get('aspect_ratio', 0):.2f}, "
            f"Cr={wing['root_chord_m']:.3f} m, MAC={sizing.get('mac_m', 0):.3f} m, "
            f"{fuse_len_text}")
        return geometry

    def build_aircraft(self, optimization: dict[str, Any] | None = None,
                       model_name: str = "design_model") -> dict[str, Any]:
        self._invalidate_downstream()
        self.logger.plan("调用 OpenVSP Python API 建立三维几何")
        geometry = self.size_aircraft(optimization)
        built = self.bridge.build_geometry(geometry)
        if built.get("ok") is False:
            raise VSPError(built.get("error") or "OpenVSP 建模失败")
        self.logger.status(f"OpenVSP 建模完成: {built['totals']['component_count']} 个部件, "
                           f"全机展长 {built['totals'].get('span_m', 0):.2f} m")
        model_path = self.output_dir / f"{model_name}.vsp3"
        self.model_path = self.bridge.save_vsp3(model_path)
        if not isinstance(self.model_path, (str, Path)) or not self.model_path:
            raise VSPError("保存 VSP3 模型失败：未返回模型路径")
        geometry["component_count"] = built["totals"]["component_count"]
        geometry["components"] = built["components"]
        self._analysis_pass = 0
        self.geometry_version += 1
        return {"ok": True, "geometry": self._geometry_summary(),
                "model_path": self.model_path}

    # ------------------------------------------------------------------ 分析
    def _reference(self) -> dict[str, float]:
        geometry = self.geometry or {}
        wing = geometry.get("wing", {})
        sizing = geometry.get("sizing", {})
        cref = float(sizing.get("mac_m") or wing.get("root_chord_m", 0.2))
        xcg = float(sizing.get("xcg_initial_m", 0.0))
        # 串列翼按双升力面总面积作为参考面积 Sref（符合串列翼/双翼气动工程规范）
        cfg = str(geometry.get("configuration") or getattr(self.spec, "configuration", "conventional"))
        if cfg == "tandem" and sizing.get("effective_lifting_area_m2"):
            sref = float(sizing["effective_lifting_area_m2"])
        else:
            sref = float(sizing.get("area_m2") or 0.0)
        return {
            "sref_m2": sref,
            "cref_m": cref,
            "bref_m": float(wing.get("span_m", 1.0)),
            "xcg_m": xcg,
            "y_m": 0.0,
            "z_m": 0.0,
        }

    def _flow(self, velocity_override: float | None = None) -> dict[str, Any]:
        spec = self.spec
        if spec is None:
            raise VSPError("尚未解析设计需求")
        atmosphere = standard_atmosphere(spec.altitude_m)
        velocity = float(
            velocity_override
            if velocity_override is not None and float(velocity_override) > 0
            else (self.config.design.get("velocity_ms") or spec.speed_cruise_ms)
        )
        density = float(atmosphere["density_kgm3"])
        mach = velocity / max(atmosphere["sound_speed_ms"], 1e-6)
        return {
            "velocity_ms": velocity,
            "altitude_m": spec.altitude_m,
            "density_kgm3": density,
            "sound_speed_ms": atmosphere["sound_speed_ms"],
            "temperature_k": atmosphere["temperature_k"],
            "viscosity_pas": atmosphere["viscosity_pas"],
            "mach": mach,
        }

    def _aoa_list(self) -> list[float]:
        start = float(self.config.design.get("aoa_start", -4.0))
        end = float(self.config.design.get("aoa_end", 10.0))
        npts = max(3, int(self.config.design.get("aoa_npts", 8)))
        if end <= start:
            end = start + 10.0
        return [round(start + index * (end - start) / (npts - 1), 3)
                for index in range(npts)]

    def run_analysis(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.model_path is None:
            raise VSPError("尚未建立几何模型，无法运行分析")
        params = params or {}
        spec = self.spec
        assert spec is not None
        self._analysis_pass += 1
        self.logger.plan(f"运行 VSPAERO 气动分析（第 {self._analysis_pass} 轮）")
        from .run_store import RunStore, fingerprint, sha256_file
        run_store = RunStore(self.output_dir)
        run_id, run_dir = run_store.new_run("vspaero")
        ref = self._reference()
        flow = self._flow(velocity_override=params.get("velocity_ms"))
        aoa_list = params.get("aoa_list") or self._aoa_list()
        betas = [float(b) for b in (params.get("betas")
                                    or self.config.design.get("beta_list") or [0.0])]
        stability = bool(params.get("stability",
                                    self.config.design.get("stability", True)))
        stability_alpha = params.get("stability_alpha_deg")
        if stability_alpha is None:
            stability_alpha = float(self.config.design.get("stability_alpha_deg", 2.0))
        wake_iters = int(params.get("wake_iters", self.config.design.get("wake_iters", 3)))
        n_cpu = int(params.get("n_cpu", self.config.design.get("n_cpu", 4)))
        input_payload = {
            "run_id": run_id,
            "model_path": str(self.model_path),
            "model_sha256": sha256_file(self.model_path) if self.model_path else None,
            "ref": ref,
            "flow": flow,
            "aoa_list": aoa_list,
            "betas": betas,
            "stability": stability,
            "geometry": self.geometry or {},
            "analysis_pass": self._analysis_pass,
        }
        input_fingerprint = fingerprint(input_payload)
        run_store.write_json(run_dir, "input.json", input_payload)
        run_store.write_json(run_dir, "fingerprint.json", {
            "input_fingerprint": input_fingerprint,
            "method": "VSPAERO_THIN",
            "openvsp_version": self.bridge.version(),
        })
        self.logger.status(
            f"VSPAERO 设置: Sref={ref['sref_m2']:.3f} m², Cref={ref['cref_m']:.3f} m, "
            f"Bref={ref['bref_m']:.2f} m, Xcg={ref['xcg_m']:.3f} m, "
            f"V={flow['velocity_ms']:.1f} m/s, Mach={flow['mach']:.3f}, "
            f"AoA={aoa_list[0]:.1f}~{aoa_list[-1]:.1f}°")
        try:
            analysis = self.bridge.run_vspaero(
                self.model_path, run_dir, ref, flow,
                aoa_list=aoa_list, betas=betas, stability=stability,
                stability_alpha_deg=stability_alpha,
                wake_iters=wake_iters, n_cpu=n_cpu)
        except VSPError as exc:
            self.logger.error(f"VSPAERO 分析失败: {exc}")
            run_store.write_manifest(run_dir, {
                "run_id": run_id, "status": "failed", "kind": "vspaero",
                "input_fingerprint": input_fingerprint,
                "error": str(exc), "ref": ref, "flow": flow,
                "files": run_store.file_records([]),
            })
            raise
        analysis["ref"] = ref
        analysis["flow"] = flow
        analysis["aoa_list"] = aoa_list
        analysis["betas"] = betas
        analysis["pass"] = self._analysis_pass
        analysis["run_id"] = run_id
        analysis["run_dir"] = str(run_dir)
        analysis["input_fingerprint"] = input_fingerprint
        output_files = [analysis.get("polar_path"), analysis.get("stab_path")]
        run_store.write_manifest(run_dir, {
            "run_id": run_id, "status": "completed", "kind": "vspaero",
            "input_fingerprint": input_fingerprint,
            "model_path": str(self.model_path),
            "model_sha256": sha256_file(self.model_path) if self.model_path else None,
            "ref": ref, "flow": flow, "aoa_list": aoa_list, "betas": betas,
            "method": "VSPAERO_THIN",
            "openvsp_version": self.bridge.version(),
            "files": run_store.file_records([p for p in output_files if p]),
        })
        self.analysis = analysis
        polar = analysis.get("polar") or {}
        rows = polar.get("rows") or []
        valid = [row for row in rows
                 if (row.get("Beta") is None or abs(float(row.get("Beta"))) < 1e-6)
                 and not math.isnan(float(row.get("CLtot", 0.0)))]
        self.logger.status(
            f"VSPAERO 完成: {len(rows)} 个算例（β=0 有效 {len(valid)} 个），"
            f"耗时 {analysis.get('total_elapsed_s', 0):.1f} s"
            + ("，含稳定性导数" if analysis.get("stab") else "，稳定性导数缺失"))
        summary = summarize_polar(polar)
        if summary.get("ok"):
            self.logger.status(
                f"气动初步结果: CLmax={summary.get('cl_max', float('nan')):.3f} "
                f"@α={summary.get('alpha_at_cl_max_deg', float('nan')):.1f}°, "
                f"CLα={summary.get('cl_alpha_per_rad', float('nan')):.2f}/rad, "
                f"(L/D)max={summary.get('ld_max', float('nan')):.2f} "
                f"@α={summary.get('alpha_at_ld_max_deg', float('nan')):.1f}°")
        self.metrics = self._compute_metrics()
        self._analyzed_version = self.geometry_version
        return {"ok": True, "metrics": self.metrics}

    # ------------------------------------------------------------------ 指标
    def _x_np_m(self) -> float | None:
        stab = (self.analysis or {}).get("stab") or {}
        x_np_ft = stab.get("x_np")
        if x_np_ft is None:
            return None
        try:
            val = float(x_np_ft)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(val) or val == 0.0:
            return None
        return val * vsp_bridge.FT_TO_M

    def _compute_metrics(self) -> dict[str, Any]:
        spec = self.spec
        geometry = self.geometry or {}
        analysis = self.analysis or {}
        assert spec is not None
        ref = analysis.get("ref") or self._reference()
        flow = analysis.get("flow") or self._flow()
        polar = analysis.get("polar") or {}
        stab = analysis.get("stab") or {}

        # 只取 β=0 的纵向算例（兼容 Beta=None）
        rows = [row for row in (polar.get("rows") or [])
                if row.get("Beta") is None or abs(float(row.get("Beta"))) < 1e-6]
        polar_zero = dict(polar)
        polar_zero["rows"] = rows
        xcg_initial = float(ref.get("xcg_m", 0.0))
        cref = float(ref.get("cref_m", 0.2))

        # 目标静稳定裕度 → 设计重心位置（优先 .stab 的 X_np，缺失时用极曲线斜率降级）
        x_np = self._x_np_m()
        sm_raw = stab.get("sm")
        summary_initial = summarize_polar(polar_zero)
        # .stab 导数一致性校验：VSPAERO -stab 的微扰动差分偶尔数值发散（如 CLα 远小于极曲线斜率、
        # 对称机 CL_β≠0），此时 X_np/SM 会得到 -1000% 量级的非物理结果，改用极曲线斜率法。
        stab_trusted = bool(stab)
        stab_rejected = False
        if x_np is not None:
            try:
                cla_stab = float(((stab.get("derivatives") or {}).get("CL") or {}).get("alpha"))
            except (TypeError, ValueError):
                cla_stab = float("nan")
            try:
                cla_polar = float(summary_initial.get("cl_alpha_per_rad"))
            except (TypeError, ValueError):
                cla_polar = float("nan")
            if (math.isfinite(cla_stab) and math.isfinite(cla_polar) and cla_polar > 0.5
                    and not (0.6 <= cla_stab / cla_polar <= 1.6)):
                self.logger.warn(
                    f"VSPAERO .stab 导数与极曲线不一致（CLα_stab={cla_stab:.2f}/rad vs "
                    f"CLα_polar={cla_polar:.2f}/rad），判定 .stab 结果数值发散，"
                    f"静稳定裕度改用极曲线 CM-CL 斜率法")
                x_np = None
                sm_raw = None
                stab_trusted = False
                stab_rejected = True
        if x_np is None:
            sm_polar = summary_initial.get("sm_polar")
            if sm_polar is not None and not math.isnan(float(sm_polar)):
                x_np = xcg_initial + float(sm_polar) * cref
                if sm_raw is None:
                    sm_raw = float(sm_polar)
                stab_trusted = False
        if x_np is not None:
            cg_locked = "cg_percent_mac" in (spec.sources or {})
            if cg_locked:
                # 用户在正向设计面板显式锁定了重心 %MAC，保持 xcg_initial 不被静稳定目标覆盖
                xcg_final = xcg_initial
                sm_final = (x_np - xcg_final) / max(cref, 1e-9)
            else:
                xcg_target = x_np - spec.static_margin * cref
                wing = geometry.get("wing", {})
                x_wing_le = float(wing.get("x_le_m", 0.0))
                wing_chord = float(wing.get("root_chord_m", cref))
                wing_span = float(wing.get("span_m", 0.0) or 0.0)
                wing_sweep = float(wing.get("sweep_deg", 0.0) or 0.0)
                sweep_shift = 0.22 * wing_span * math.tan(math.radians(max(wing_sweep, 0.0)))
                fuselage = geometry.get("fuselage") or {}
                chord_fraction = 0.95 if spec.configuration == "flying_wing" else 0.65
                if fuselage:
                    fuselage_length = float(fuselage.get("length_m", 99.0))
                    if spec.configuration == "canard":
                        # 鸭翼布局的重心可以在主翼之前，范围向前放宽
                        xcg_low = max(0.06 * fuselage_length,
                                      x_wing_le - 0.75 * fuselage_length)
                        xcg_high = min(x_wing_le + 0.55 * wing_chord + sweep_shift,
                                       0.95 * fuselage_length)
                    elif spec.configuration == "tandem":
                        # 串列翼的重心可在前后翼之间移动，范围向后放宽
                        xcg_low = max(x_wing_le + 0.02 * wing_chord,
                                      0.04 * fuselage_length)
                        xcg_high = min(x_wing_le + 0.72 * fuselage_length,
                                       0.95 * fuselage_length)
                    else:
                        xcg_low = max(x_wing_le + 0.05 * wing_chord, 0.02 * fuselage_length)
                        xcg_high = min(x_wing_le + chord_fraction * wing_chord + sweep_shift,
                                       0.95 * fuselage_length)
                else:
                    # 飞翼无独立机身时，后掠机翼的几何重心包线需计入后掠后移 sweep_shift（与 ga_optimizer 保持一致）
                    xcg_low = x_wing_le + 0.05 * wing_chord
                    xcg_high = x_wing_le + chord_fraction * wing_chord + sweep_shift
                xcg_final = _clamp(xcg_target, xcg_low, xcg_high)
                if abs(xcg_final - xcg_target) > 1e-6:
                    self.logger.warn(
                        f"重心限位: 目标 Xcg={xcg_target:.3f} m 超出几何可用范围 "
                        f"[{xcg_low:.3f}, {xcg_high:.3f}] m，实际采用 {xcg_final:.3f} m；"
                        f"静稳定裕度将偏离目标 {spec.static_margin*100:.0f}% MAC")
                sm_final = (x_np - xcg_final) / max(cref, 1e-9)
        else:
            xcg_final = xcg_initial
            sm_final = None

        # 力矩参考点平移到设计重心
        polar_final = VSPBridge.shift_moments(polar_zero, xcg_initial, xcg_final, cref)
        summary = summarize_polar(polar_final)
        summary["sm_from_stab"] = sm_raw
        summary["sm_design"] = sm_final
        summary["x_np_m"] = x_np
        summary["xcg_initial_m"] = xcg_initial
        summary["xcg_design_m"] = xcg_final
        summary["static_margin_target"] = spec.static_margin
        summary["static_margin_error"] = (sm_final - spec.static_margin
                                          if sm_final is not None else None)
        summary["stable"] = (sm_final > 0.02) if sm_final is not None else None

        # 稳定性导数（同步刚体平移至设计重心 xcg_final，消除 SM 与 CMα 口径割裂）
        derivatives = derive_stability_derivatives(stab) if stab else {}
        if stab_rejected and derivatives:
            # .stab 已判定为发散：不再把其导数作为设计判据，仅保留原始值供排查
            derivatives = {"stab_rejected": True,
                           "raw_cl_alpha_per_rad": derivatives.get("cl_alpha_per_rad"),
                           "raw_cm_alpha_per_rad": derivatives.get("cm_alpha_per_rad")}
        if derivatives and not derivatives.get("stab_rejected") and abs(xcg_final - xcg_initial) > 1e-6:
            derivatives = VSPBridge.shift_stability_derivatives(
                derivatives,
                xcg_initial,
                xcg_final,
                cref,
                bref_m=float(ref.get("bref_m") or 0.0) or None,
            )
            derivatives["sm_stab_initial"] = sm_raw
        else:
            derivatives["sm_stab"] = sm_raw

        # ---- 粘性失速与部件寄生阻力校正 ----------------------------------
        aero_corrections: dict[str, Any] = {}
        try:
            from .aero_corrections import compute_aero_corrections
            aero_corrections = compute_aero_corrections(spec, geometry, flow, summary)
        except Exception as exc:
            self.logger.warn(f"粘性气动修正计算失败（忽略）: {exc}")

        # ---- 巡航性能 ----------------------------------------------------
        rho = float(flow.get("density_kgm3", 1.0))
        velocity = float(flow.get("velocity_ms", 30.0))
        weight = spec.mtow_kg * GRAVITY
        area = float(ref.get("sref_m2", 1.0))
        cl_cruise = weight / max(0.5 * rho * velocity ** 2 * area, 1e-9)
        polar_rows = polar_final.get("rows", [])
        polar_cls = [
            float(r.get("CLtot", r.get("CL")))
            for r in polar_rows
            if r.get("CLtot", r.get("CL")) is not None
            and math.isfinite(float(r.get("CLtot", r.get("CL"))))
        ]
        out_of_polar_envelope = bool(
            polar_cls and (cl_cruise < min(polar_cls) - 0.02 or cl_cruise > max(polar_cls) + 0.02)
        )
        sizing_ref = geometry.get("sizing") or {}
        wing_ref = geometry.get("wing") or {}
        if spec.configuration == "tandem":
            sref_ext = max(float(area), float(sizing_ref.get("effective_lifting_area_m2") or area), 1e-6)
            bref_ext = float(ref.get("bref_m") or wing_ref.get("span_m") or 1.0)
            ar_for_ext = (bref_ext ** 2) / sref_ext
        else:
            ar_for_ext = float(sizing_ref.get("aspect_ratio") or 8.0)
        oswald_est = _clamp(_estimate_oswald(polar_rows, ar_for_ext), 0.55, 0.95)
        cd_cruise = _interpolate_cd(polar_rows, cl_cruise, aspect_ratio=ar_for_ext, oswald=oswald_est)
        if cd_cruise is None:
            cd_cruise = summary.get("cd_min")
        ld_cruise = (cl_cruise / cd_cruise) if cd_cruise else None
        power_required = (weight * velocity / ld_cruise) if ld_cruise else None
        cruise: dict[str, Any] = {
            "velocity_ms": round(velocity, 2),
            "cl_cruise": round(cl_cruise, 4),
            "cd_cruise": round(cd_cruise, 5) if cd_cruise else None,
            "ld_cruise": round(ld_cruise, 2) if ld_cruise else None,
            "power_required_w": round(power_required, 1) if power_required else None,
            "power_required_kw": round(power_required / 1000.0, 2) if power_required else None,
            "out_of_polar_envelope": out_of_polar_envelope,
        }
        # 附加部件寄生阻力补偿后的全机粘性估算（保留原始 VSPAERO 口径不变；杜绝包线外虚假高 L/D）
        cd0_buildup = aero_corrections.get("cd0_buildup") or {}
        cd0_extra = cd0_buildup.get("cd0_fuselage_and_misc")
        cd0_total = cd0_buildup.get("cd0_total")
        clmax_eff_chk = aero_corrections.get("cl_max_effective")
        unflyable = bool(isinstance(clmax_eff_chk, (int, float)) and clmax_eff_chk > 0 and cl_cruise > float(clmax_eff_chk) * 1.15)
        if unflyable:
            cruise["unflyable_above_clmax"] = True
        if cd_cruise is not None and (isinstance(cd0_extra, (int, float)) or isinstance(cd0_total, (int, float))):
            cd_i_est = (cl_cruise ** 2) / (math.pi * max(ar_for_ext, 3.0) * oswald_est)
            cd_visc = max(
                float(cd_cruise) + float(cd0_extra or 0.0),
                float(cd0_total or 0.0) + cd_i_est,
            )
            cruise["cd_cruise_viscous_est"] = round(cd_visc, 5)
            if not unflyable and cd_visc > 0:
                ld_visc = cl_cruise / cd_visc
                cruise["ld_cruise_viscous_est"] = round(ld_visc, 2)
                p_visc_w = weight * velocity / max(ld_visc, 1e-6)
                cruise["power_required_viscous_kw"] = round(p_visc_w / 1000.0, 2)
                if spec.engine == "electric":
                    cruise["electric_power_viscous_kw"] = round(p_visc_w / 0.72 / 1000.0, 2)
            else:
                cruise["ld_cruise_viscous_est"] = None
        if spec.engine == "electric" and power_required:
            cruise["electric_power_kw"] = round(power_required / 0.72 / 1000.0, 2)
            cruise["propulsion_efficiency"] = 0.72

        # ---- 巡航零舵偏配平分析（飞翼/鸭翼/串列翼/常规按构型定制） --------
        trim = _evaluate_trim(polar_rows, cl_cruise, configuration=spec.configuration)

        # ---- 质量 / 配平估算 --------------------------------------------
        mass = _mass_breakdown(spec)
        design_public = spec.to_dict()
        wing_geom = geometry.get("wing", {})
        sizing_geom = geometry.get("sizing", {})
        actual_area = float(sizing_geom.get("area_m2") or 0.0)
        actual_span = float(wing_geom.get("span_m") or 0.0)
        actual_ar = (actual_span ** 2 / actual_area) if actual_area > 0 else None
        design_public["actual_wing_area_m2"] = round(actual_area, 4)
        design_public["actual_span_m"] = round(actual_span, 4)
        design_public["actual_aspect_ratio"] = round(actual_ar, 3) if actual_ar else None
        if self.airfoil_selection:
            design_public["airfoil_selection"] = self.airfoil_selection
        design_public.setdefault("warnings", [])
        if (spec.aspect_ratio and actual_ar
                and abs(actual_ar - spec.aspect_ratio) / spec.aspect_ratio > 0.05):
            warning = (f"需求展弦比 {spec.aspect_ratio:.2f} 与实际几何 "
                       f"{actual_ar:.2f} 不一致（受翼展/面积约束），请检查需求冲突")
            design_public["warnings"].append(warning)
            self.logger.warn(warning)
        mission_sizing = geometry.get("mission_sizing")
        if mission_sizing is None:
            try:
                from .mission_sizing import analyze_mission_envelope
                mission_sizing = analyze_mission_envelope(spec)
            except Exception:
                mission_sizing = None
        layout_comparison = None
        req_dict = spec.requirement_set if isinstance(spec.requirement_set, dict) else {}
        if self.config.design.get("trade_study") or req_dict.get("intent_type") == "trade_study":
            try:
                from .mission_sizing import compare_layouts
                layout_comparison = compare_layouts(spec)
            except Exception as exc:
                self.logger.warn(f"跨构型权衡计算失败（忽略）: {exc}")

        metrics = {
            "design": design_public,
            "geometry": self._geometry_summary(),
            "reference": {key: round(float(value), 5) for key, value in ref.items()},
            "flow": {key: round(float(value), 5) for key, value in flow.items()},
            "aero": summary,
            "aero_corrections": aero_corrections,
            "mission_sizing": mission_sizing,
            "layout_comparison": layout_comparison,
            "parent_comparison": self.parent_metrics_snapshot,
            "stability": {
                "static_margin": round(sm_final, 4) if sm_final is not None else None,
                "static_margin_target": spec.static_margin,
                "neutral_point_m": round(x_np, 4) if x_np is not None else None,
                "xcg_m": round(xcg_final, 4),
                "xcg_initial_m": round(xcg_initial, 4),
                "stable": summary.get("stable"),
                "derivatives": {key: (round(value, 6) if isinstance(value, float) else value)
                                for key, value in derivatives.items()},
                "sm_method": "VSPAERO .stab（SM/X_np，导数已同步平移至设计重心）" if stab_trusted
                             else "polar CM-CL 斜率降级估计",
                "stab_trusted": stab_trusted,
            },
            "cruise": cruise,
            "trim": trim,
            "mass": mass,
            "polar": {
                "columns": polar_final.get("columns", []),
                "rows": [_round_row(row) for row in polar_final.get("rows", [])],
                "beta_rows_count": len(polar.get("rows", [])),
            },
            "vspaero": {
                "pass": analysis.get("pass", self._analysis_pass),
                "run_id": analysis.get("run_id"),
                "run_dir": analysis.get("run_dir"),
                "input_fingerprint": analysis.get("input_fingerprint"),
                "elapsed_s": analysis.get("total_elapsed_s"),
                "runs": [{key: run.get(key) for key in
                          ("kind", "returncode", "elapsed_s", "base")}
                         for run in analysis.get("runs", [])],
                "polar_path": analysis.get("polar_path"),
                "stab_path": analysis.get("stab_path"),
            },
            "analysis_passes": self._analysis_pass,
            "assumptions": list(spec.assumptions),
        }
        if not stab:
            self.logger.warn("未获得 .stab 稳定性结果，静稳定裕度使用 polar 斜率法估计")
        try:
            from .criteria import evaluate_design
            metrics["design_criteria"] = evaluate_design(spec, geometry, metrics)
            from .contracts import ConstraintResult, EvidenceRef, aggregate_constraints
            run_id_str = str(analysis.get("run_id") or "")
            polar_file_str = str(analysis.get("polar_path") or "")
            stab_file_str = str(analysis.get("stab_path") or "")
            model_file_str = str(self.model_path or "")
            constraints = []
            # 只有用户明确给出的技术硬约束才进入 hard 集合；其余经验准则为 advisory。
            hard_ids = set()
            if getattr(spec, "stall_speed_max_ms", None):
                hard_ids.add("stall_speed")
            if "static_margin" in (spec.sources or {}):
                hard_ids.add("static_margin")
            for item in (metrics["design_criteria"].get("checks") or []):
                raw_status = str(item.get("status") or "unknown")
                cid = str(item.get("id") or "criterion")
                is_hard = cid in hard_ids
                if raw_status == "pass":
                    status = "pass"
                elif raw_status == "fail" or (is_hard and raw_status == "warn"):
                    status = "fail"
                else:
                    status = "unknown"
                ev_list: list[EvidenceRef] = []
                if run_id_str:
                    ev_file = stab_file_str if cid in ("static_margin", "cma", "cnb", "cyb", "clb") and stab_file_str else (polar_file_str or model_file_str)
                    if ev_file:
                        ev_list.append(EvidenceRef(metric_id=cid, run_id=run_id_str, file=ev_file))
                constraints.append(ConstraintResult(
                    constraint_id=cid,
                    quantity=str(item.get("name") or cid),
                    status=status,
                    value=item.get("value") if isinstance(item.get("value"), (int, float)) else None,
                    limit=(item.get("high") if isinstance(item.get("high"), (int, float)) else None),
                    unit=str(item.get("unit") or ""),
                    hard=is_hard,
                    evidence=ev_list,
                    reason_code=(None if status == "pass" else
                                 ("HARD_TECHNICAL_CONSTRAINT" if is_hard else "ADVISORY_RULE")),
                    note=str(item.get("note") or ""),
                ))
            # 逐条映射用户显式硬约束、运算符、容差、实际值与证据；已知冲突必须判 fail。
            def _eval_op(actual: float | None, op: str, limit: float | None,
                         upper: float | None = None, *, eq_rel_tol: float = 0.01) -> str:
                if actual is None or limit is None or not math.isfinite(actual) or not math.isfinite(limit):
                    return "unknown"
                op_norm = str(op or "eq").lower()
                if op_norm == "le":
                    return "pass" if actual <= limit * (1.0 + 1e-4) + 1e-6 else "fail"
                if op_norm == "ge":
                    return "pass" if actual >= limit * (1.0 - 1e-4) - 1e-6 else "fail"
                if op_norm == "between":
                    if upper is None or not math.isfinite(upper):
                        return "unknown"
                    lo, hi = min(limit, upper), max(limit, upper)
                    return "pass" if (actual >= lo * (1.0 - 1e-4) - 1e-6 and actual <= hi * (1.0 + 1e-4) + 1e-6) else "fail"
                tol = max(abs(limit) * eq_rel_tol, 1e-4)
                return "pass" if abs(actual - limit) <= tol else "fail"

            def _as_float(val: Any) -> float | None:
                try:
                    f = float(val)
                    return f if math.isfinite(f) else None
                except (TypeError, ValueError):
                    return None

            design_block = metrics.get("design") or {}
            flow_block = metrics.get("flow") or {}
            req_dict = getattr(spec, "requirement_set", None)
            if not isinstance(req_dict, dict):
                req_dict = design_block.get("requirement_set") if isinstance(design_block.get("requirement_set"), dict) else {}
            req_constraints = list(req_dict.get("constraints") or [])
            req_conflicts = list(req_dict.get("conflicts") or [])
            handled_span = False
            op_sym_map = {"le": "≤", "ge": "≥", "eq": "=", "between": "∈"}

            for rc in req_constraints:
                if not isinstance(rc, dict) or not rc.get("hard", True):
                    continue
                qty = str(rc.get("quantity") or "")
                op = str(rc.get("operator") or "eq").lower()
                lim = _as_float(rc.get("value_si"))
                lim_hi = _as_float(rc.get("value_si_upper"))
                unit = str(rc.get("unit_si") or "")
                src = rc.get("source") if isinstance(rc.get("source"), dict) else {}
                quote = str(src.get("quote") or qty)
                op_sym = op_sym_map.get(op, op)
                cid = str(rc.get("id") or f"req_{qty}")
                if qty == "span_max":
                    handled_span = True
                    actual_span = _as_float(design_block.get("actual_span_m"))
                    st = _eval_op(actual_span, op, lim, lim_hi, eq_rel_tol=0.01)
                    ev = ([EvidenceRef(metric_id="span_max", run_id=run_id_str or "geometry", file=model_file_str)]
                          if model_file_str else [])
                    constraints.append(ConstraintResult(
                        constraint_id="span_max",
                        quantity={"le": "翼展上限", "ge": "翼展下限", "eq": "翼展要求", "between": "翼展范围"}.get(op, "翼展约束"),
                        status=st,
                        value=actual_span,
                        limit=lim,
                        unit="m",
                        hard=True,
                        evidence=ev,
                        reason_code=None if st == "pass" else "HARD_TECHNICAL_CONSTRAINT",
                        note=f"用户要求「{quote}」（{op_sym} {lim} m）",
                    ))
                elif qty == "wing_area":
                    actual_area = _as_float(design_block.get("actual_wing_area_m2"))
                    st = _eval_op(actual_area, op, lim, lim_hi, eq_rel_tol=0.01)
                    ev = ([EvidenceRef(metric_id="wing_area", run_id=run_id_str or "geometry", file=model_file_str)]
                          if model_file_str else [])
                    constraints.append(ConstraintResult(
                        constraint_id=cid,
                        quantity="机翼面积",
                        status=st,
                        value=actual_area,
                        limit=lim,
                        unit="m²",
                        hard=True,
                        evidence=ev,
                        reason_code=None if st == "pass" else "HARD_TECHNICAL_CONSTRAINT",
                        note=f"用户要求「{quote}」（{op_sym} {lim} m²）",
                    ))
                elif qty == "aspect_ratio":
                    actual_ar = _as_float(design_block.get("actual_aspect_ratio"))
                    st = _eval_op(actual_ar, op, lim, lim_hi, eq_rel_tol=0.01)
                    ev = ([EvidenceRef(metric_id="aspect_ratio", run_id=run_id_str or "geometry", file=model_file_str)]
                          if model_file_str else [])
                    lim_note = f"{lim}~{lim_hi}" if (op == "between" and lim_hi is not None) else f"{op_sym} {lim}"
                    constraints.append(ConstraintResult(
                        constraint_id=cid,
                        quantity="展弦比",
                        status=st,
                        value=actual_ar,
                        limit=lim,
                        unit="1",
                        hard=True,
                        evidence=ev,
                        reason_code=None if st == "pass" else "HARD_TECHNICAL_CONSTRAINT",
                        note=f"用户要求「{quote}」（{lim_note}）",
                    ))
                elif qty == "airfoil":
                    want_af = re.sub(r"[^a-z0-9]", "", str(req_dict.get("explicit_airfoil") or spec.airfoil_root or "").lower())
                    got_af_raw = str((geometry.get("wing") or {}).get("airfoil") or "")
                    got_af = re.sub(r"[^a-z0-9]", "", got_af_raw.lower())
                    st = "unknown" if not want_af or not got_af else ("pass" if want_af == got_af else "fail")
                    ev = ([EvidenceRef(metric_id="airfoil", run_id=run_id_str or "geometry", file=model_file_str)]
                          if model_file_str else [])
                    constraints.append(ConstraintResult(
                        constraint_id=cid,
                        quantity="主翼翼型",
                        status=st,
                        value=None,
                        limit=None,
                        unit="name",
                        hard=True,
                        evidence=ev,
                        reason_code=None if st == "pass" else "HARD_TECHNICAL_CONSTRAINT",
                        note=f"用户要求「{quote}」，实际建模翼型={got_af_raw or '未知'}",
                    ))
                elif qty == "mtow":
                    actual_mtow = _as_float(design_block.get("mtow_kg", getattr(spec, "mtow_kg", None)))
                    st = _eval_op(actual_mtow, op, lim, lim_hi, eq_rel_tol=0.01)
                    ev = ([EvidenceRef(metric_id="mtow", run_id=run_id_str or "input", file=polar_file_str or model_file_str)]
                          if (polar_file_str or model_file_str) else [])
                    constraints.append(ConstraintResult(
                        constraint_id=cid,
                        quantity="最大起飞重量",
                        status=st,
                        value=actual_mtow,
                        limit=lim,
                        unit="kg",
                        hard=True,
                        evidence=ev,
                        reason_code=None if st == "pass" else "HARD_TECHNICAL_CONSTRAINT",
                        note=f"用户要求「{quote}」（{op_sym} {lim} kg）",
                    ))
                elif qty == "altitude":
                    actual_alt = _as_float(flow_block.get("altitude_m"))
                    st = _eval_op(actual_alt, op, lim, lim_hi, eq_rel_tol=0.01)
                    ev = ([EvidenceRef(metric_id="altitude", run_id=run_id_str or "flow", file=polar_file_str or model_file_str)]
                          if (polar_file_str or model_file_str) else [])
                    constraints.append(ConstraintResult(
                        constraint_id=cid,
                        quantity="设计高度",
                        status=st,
                        value=actual_alt,
                        limit=lim,
                        unit="m",
                        hard=True,
                        evidence=ev,
                        reason_code=None if st == "pass" else "HARD_TECHNICAL_CONSTRAINT",
                        note=f"用户要求「{quote}」（{op_sym} {lim} m）",
                    ))
                elif qty == "cruise_speed":
                    actual_vc = _as_float(flow_block.get("velocity_ms"))
                    st = _eval_op(actual_vc, op, lim, lim_hi, eq_rel_tol=0.01)
                    ev = ([EvidenceRef(metric_id="cruise_speed", run_id=run_id_str or "flow", file=polar_file_str or model_file_str)]
                          if (polar_file_str or model_file_str) else [])
                    constraints.append(ConstraintResult(
                        constraint_id=cid,
                        quantity="巡航速度",
                        status=st,
                        value=actual_vc,
                        limit=lim,
                        unit="m/s",
                        hard=True,
                        evidence=ev,
                        reason_code=None if st == "pass" else "HARD_TECHNICAL_CONSTRAINT",
                        note=f"用户要求「{quote}」（{op_sym} {lim} m/s）",
                    ))

            # 兼容直接构造 DesignSpec.max_span_m 且无 requirement_set 的调用路径。
            max_span = getattr(spec, "max_span_m", None)
            if max_span and not handled_span:
                span_op = str(getattr(spec, "span_operator", "le") or "le").lower()
                actual_span = _as_float(design_block.get("actual_span_m"))
                span_status = _eval_op(actual_span, span_op, float(max_span), eq_rel_tol=0.01)
                span_ev = ([EvidenceRef(metric_id="span_max", run_id=run_id_str or "geometry", file=model_file_str)]
                           if model_file_str else [])
                constraints.append(ConstraintResult(
                    constraint_id="span_max",
                    quantity={"le": "翼展上限", "ge": "翼展下限", "eq": "翼展要求"}.get(span_op, "翼展约束"),
                    status=span_status,
                    value=actual_span,
                    limit=float(max_span),
                    unit="m",
                    hard=True,
                    evidence=span_ev,
                    reason_code=None if span_status == "pass" else "HARD_TECHNICAL_CONSTRAINT",
                    note=f"用户显式翼展约束（{op_sym_map.get(span_op, span_op)} {float(max_span):.4g} m）",
                ))

            # 已知需求冲突不得判通过。
            for idx, conflict in enumerate(req_conflicts):
                c_qty = str((conflict or {}).get("quantity") or f"conflict_{idx}")
                c_msg = str((conflict or {}).get("message") or conflict)
                constraints.append(ConstraintResult(
                    constraint_id=f"req_conflict_{c_qty}",
                    quantity=f"需求冲突({c_qty})",
                    status="fail",
                    value=_as_float((conflict or {}).get("implied_ar")),
                    limit=_as_float((conflict or {}).get("stated_ar")),
                    unit="",
                    hard=True,
                    evidence=[EvidenceRef(metric_id=f"req_conflict_{c_qty}", run_id="requirements", file=model_file_str or "requirements")],
                    reason_code="REQUIREMENT_CONFLICT",
                    note=c_msg,
                ))
            criteria = metrics["design_criteria"]
            metrics["design_advisories"] = {
                "authority": "advisory",
                "overall": criteria.get("overall"),
                "summary": criteria.get("summary"),
                "note": "经验准则仅辅助技术输入和 LLM/设计者决策，不是硬性合格判据。",
            }
            metrics["design_decision"] = aggregate_constraints(
                constraints, task_status="completed", approved_profile=False)
        except Exception as exc:
            self.logger.warn(f"设计准则评估失败（忽略）: {exc}")
        # ---- 动稳定性与受迫扰动响应（优先基于实测 VSPAERO .stab 导数） ----
        try:
            from .dynamic_stability import analyze_dynamic_stability, save_dynamics_artifacts

            dyn_cfg = dict(getattr(self.config, "dynamics_params", None) or {})
            dyn_dist = dyn_cfg.get("disturbance") if isinstance(dyn_cfg.get("disturbance"), dict) else None
            if dyn_dist is None and any(k in dyn_cfg for k in ("type", "amplitude", "pulse_width_s", "sim_time_s")):
                dyn_dist = {k: dyn_cfg[k] for k in ("type", "amplitude", "pulse_width_s", "sim_time_s") if k in dyn_cfg}
            dyn_inertia = dyn_cfg.get("inertia_override") if isinstance(dyn_cfg.get("inertia_override"), dict) else None
            if dyn_inertia is None and dyn_cfg.get("manual_inertia"):
                dyn_inertia = {k: dyn_cfg.get(k) for k in ("ix", "iy", "iz")}
            dyn_res = analyze_dynamic_stability(
                spec=spec,
                geometry=geometry,
                metrics=metrics,
                forward_params=getattr(self.config, "forward_params", None),
                disturbance=dyn_dist,
                inertia_override=dyn_inertia,
            )
            metrics["dynamic_stability"] = dyn_res
            artifacts = save_dynamics_artifacts(dyn_res, self.output_dir)
            metrics["dynamics_artifacts"] = artifacts
        except Exception as exc:
            self.logger.warn(f"动稳定性分析计算失败（忽略）: {exc}")
        return metrics

    # ------------------------------------------------------------------ 优化
    def optimize(self, objective: str = "cruise_ld", rebuild_threshold: float = 0.02,
                 max_span_m: float | None = None) -> dict[str, Any]:
        """基于实测极曲线的解析优化（翼面积 / 展弦比 / 尾容量）。

        用第一轮 VSPAERO 结果标定 CD0 与 Oswald 效率，再在约束内网格搜索展弦比，
        若改善超过阈值则给出重建几何的候选参数（由 offline 流程决定是否再算一轮）。
        """
        if self.spec is None or self.metrics is None:
            raise VSPError("优化前需要先完成需求解析与气动分析")
        spec = self.spec
        aero = self.metrics.get("aero", {})
        geometry = self.geometry or {}
        sizing = geometry.get("sizing", {})
        area0 = float(sizing.get("area_m2") or 1.0)
        eff_area0 = float(sizing.get("effective_lifting_area_m2") or area0)
        eff_ratio = max(eff_area0 / max(area0, 1e-6), 1.0)
        ar0 = float(sizing.get("aspect_ratio") or 8.0)
        span0 = float(geometry.get("wing", {}).get("span_m") or 1.0)
        ar_ref0 = ((span0 ** 2) / max(eff_area0, 1e-6)) if spec.configuration == "tandem" else ar0
        cd_min = aero.get("cd_min")
        if cd_min is None or not isinstance(cd_min, float) or math.isnan(cd_min):
            return {"ok": False, "message": "缺少可用 CDmin，跳过优化"}
        rho = float(self.metrics.get("flow", {}).get("density_kgm3", 1.2))
        velocity = float(self.metrics.get("flow", {}).get("velocity_ms", 30.0))
        weight = spec.mtow_kg * GRAVITY
        span_limit = float(max_span_m or spec.max_span_m or 1e9)
        # Oswald 效率：用极曲线中 CDo/CDi 差分标定
        oswald = _estimate_oswald(self.metrics.get("polar", {}).get("rows", []), ar_ref0)
        oswald = _clamp(oswald, 0.55, 0.98)
        aero_corr = self.metrics.get("aero_corrections") or {}
        clmax_eff = float(aero_corr.get("cl_max_effective") or max(spec.clmax * 0.92, 0.7))
        explicit_stall = getattr(spec, "stall_speed_max_ms", None)
        v_stall = (float(explicit_stall) if explicit_stall
                   else spec.speed_min_ms / max(spec.stall_margin, 1.0))
        ar_max_limit = max(float(getattr(spec, "max_ar", 16.0) or 16.0), ar0)
        obj_key = str(objective or "cruise_ld").strip().lower()

        def ld_at(area: float, ar: float) -> dict[str, float]:
            """代理模型：由实测 CDmin / Oswald 效率估算巡航升阻比与续航/爬升指标（兼容双升力面面积）。"""
            span = math.sqrt(area * ar)
            eff_a = area * eff_ratio
            ar_ref = ((span ** 2) / max(eff_a, 1e-6)) if spec.configuration == "tandem" else ar
            cl_cruise = weight / max(0.5 * rho * velocity ** 2 * eff_a, 1e-9)
            cd0_eff = cd_min * (0.65 + 0.35 * (area0 / max(area, 1e-6)))
            cd = cd0_eff + cl_cruise ** 2 / (math.pi * max(ar_ref, 1.0) * oswald)
            ld = cl_cruise / cd if cd > 0 else 0.0
            endurance_param = (max(cl_cruise, 0.0) ** 1.5) / cd if cd > 0 else 0.0
            climb_metric = endurance_param * ((area / max(area0, 1e-6)) ** 0.12)
            return {"area_m2": round(area, 4), "aspect_ratio": round(ar, 3),
                    "span_m": round(span, 3), "cl_cruise": round(cl_cruise, 4),
                    "cd_cruise": round(cd, 5), "ld_cruise": round(ld, 2),
                    "endurance_param": round(endurance_param, 2),
                    "climb_metric": round(climb_metric, 2)}

        def objective_score(item: dict[str, float]) -> float:
            if obj_key == "endurance":
                return item["endurance_param"]
            if obj_key == "climb":
                return item["climb_metric"]
            return item["ld_cruise"]

        def evaluate(area: float, ar: float) -> dict[str, float] | None:
            if ar < 4.0 or ar > ar_max_limit + 1e-6:
                return None
            span = math.sqrt(area * ar)
            if span > span_limit * 1.001:
                return None
            if 0.5 * rho * v_stall ** 2 * (area * eff_ratio) * clmax_eff < weight * 0.998:
                return None
            candidate = ld_at(area, ar)
            if candidate["cl_cruise"] > clmax_eff:
                return None
            return candidate

        candidates: list[dict[str, float]] = []
        for area_factor in (0.90, 0.94, 0.97, 1.0, 1.03, 1.08):
            area = area0 * area_factor
            for ar in [ar0 * factor for factor in
                       (0.75, 0.9, 1.0, 1.1, 1.2, 1.35)]:
                candidate = evaluate(area, ar)
                if candidate:
                    candidates.append(candidate)
        if not candidates:
            return {"ok": False, "message": "无满足约束的候选方案"}
        baseline = ld_at(area0, ar0)
        candidates.sort(key=objective_score, reverse=True)
        best = candidates[0]
        base_score = objective_score(baseline)
        best_score = objective_score(best)
        improvement = (best_score - base_score) / max(abs(base_score), 1e-6)
        rebuild = improvement > rebuild_threshold
        result = {
            "ok": True,
            "objective": objective,
            "method": "基于第一轮 VSPAERO 极曲线标定 CD0 / Oswald 效率的解析网格搜索",
            "oswald_efficiency": round(oswald, 4),
            "cd_min": round(cd_min, 5),
            "baseline": {**{key: round(value, 4) for key, value in baseline.items()},
                         "area_m2": round(area0, 4), "aspect_ratio": round(ar0, 3),
                         "span_m": round(span0, 3)},
            "candidates_evaluated": len(candidates),
            "top_candidates": candidates[:5],
            "best": best,
            "improvement_ratio": round(improvement, 4),
            "rebuild": bool(rebuild),
            "rebuilt": False,
            "rebuild_performed": False,
            "warnings": [],
        }
        if span_limit < 1e8 and best["span_m"] > span_limit * 0.999:
            result["warnings"].append("最优方案受翼展上限约束")
        self.optimization = result
        if rebuild:
            self.logger.status(
                f"解析优化: AR {ar0:.1f}→{best['aspect_ratio']:.1f}, "
                f"巡航 L/D {baseline['ld_cruise']:.2f}→{best['ld_cruise']:.2f} "
                f"(+{improvement * 100:.1f}%)；若启用 rebuild_on_optimize 将重建几何复算")
        else:
            self.logger.status(
                f"解析优化: 当前方案已接近最优（候选 {len(candidates)} 个，"
                f"提升 {improvement * 100:.1f}% < {rebuild_threshold * 100:.0f}%），保留原几何")
        return result

    # ------------------------------------------------------------------ 收尾
    def finalize(self, formats: list[str] | None = None) -> dict[str, Any]:
        """按要求格式导出几何文件（vsp3 / stl / csv / stp / iges / obj / tri），并汇总最终指标。"""
        import os

        self.logger.plan("导出几何文件并汇总最终设计指标")
        req_formats = formats or self.config.vsp.get("export_formats") or ["vsp3", "stl", "csv"]
        norm_formats = [str(f).strip().lower() for f in req_formats if str(f).strip()]
        if not norm_formats:
            norm_formats = ["vsp3", "stl", "csv"]
        exports: dict[str, str] = {}
        if "vsp3" in norm_formats and self.model_path:
            exports["vsp3"] = self.model_path
        ext_map = {"stl": "stl", "stp": "stp", "step": "stp", "iges": "igs", "igs": "igs",
                   "obj": "obj", "tri": "tri"}
        for fmt in norm_formats:
            if fmt in ("vsp3", "csv"):
                continue
            ext = ext_map.get(fmt)
            if not ext:
                continue
            try:
                out_path = self.output_dir / f"design_model.{ext}"
                self.bridge.export(out_path, fmt)
                if out_path.is_file():
                    exports[fmt] = str(out_path)
                    self.logger.status(
                        f"导出 {fmt.upper()}: {out_path.name} "
                        f"({out_path.stat().st_size / 1024:.0f} KB)")
            except Exception as exc:
                self.logger.warn(f"{fmt.upper()} 导出失败（忽略）: {exc}")
        if "csv" in norm_formats:
            try:
                csv_path = self.output_dir / "design_model_degen.csv"
                result = self.bridge.compute_degen_geometry(csv_path)
                exports["csv"] = str(result.get("csv_path") or "")
                if exports.get("csv"):
                    self.logger.status(f"导出 DegenGeom CSV: {Path(exports['csv']).name}")
            except Exception as exc:
                self.logger.warn(f"DegenGeom CSV 导出失败（忽略）: {exc}")
        self.exports = {key: value for key, value in exports.items() if value}
        if self.metrics is not None:
            self.metrics["files"] = dict(self.exports)
            self.metrics["files"]["polar"] = (self.analysis or {}).get("polar_path")
            self.metrics["files"]["stab"] = (self.analysis or {}).get("stab_path")
            self.metrics["elapsed_s"] = round(time.time() - self._started, 1)
        return {"ok": True, "exports": self.exports}

    def generate_report(self, title: str | None = None) -> str:
        from .report import generate_report as _generate_report
        if self.metrics is None:
            raise VSPError("生成报告前需要先完成气动分析")
        self.logger.plan("按内置模板生成中文 Word 设计报告")
        path = _generate_report(
            output_dir=self.output_dir,
            template=self.config.template,
            title=title or self.config.design_title,
            spec=self.spec,
            metrics=self.metrics,
            geometry=self.geometry,
            logger=self.logger,
            bridge=self.bridge,
        )
        self.report_path = path
        self._reported_version = self.geometry_version
        self.logger.status(f"设计报告已生成: {path}")
        return path

    # ------------------------------------------------------------------ 离线
    def _refine_static_stability(self, max_rounds: int = 3,
                                 min_rounds: int = 1) -> list[dict[str, Any]]:
        """首轮后按静稳定性做多轮优化。

        每轮读取 VSPAERO 稳定性导数；若俯仰或航向静不稳定（或过稳），调整参数并
        真实重建/复算。若首轮已全部满足静稳定且 min_rounds<=1，不浪费重复相同算例。
        """
        from .stability_guard import (adjustment_plan, apply_changes,
                                      assess_static_stability)
        history: list[dict[str, Any]] = []
        if not self.spec or not self.metrics:
            return history
        for round_index in range(max_rounds):
            assessment = assess_static_stability(self.metrics)
            pitch = assessment.get("pitch", {})
            yaw = assessment.get("yaw", {})
            history.append({
                "round": round_index + 1,
                "pitch": pitch.get("status"),
                "yaw": yaw.get("status"),
                "sm": pitch.get("sm"),
                "cma": pitch.get("cma"),
                "cnb": yaw.get("cnb"),
                "note": "；".join(x for x in (pitch.get("reason"), yaw.get("reason")) if x),
                "changes": [],
            })
            self.logger.status(
                f"静稳定检查第 {round_index + 1} 轮: 俯仰={pitch.get('status')}，"
                f"航向={yaw.get('status')}；SM={pitch.get('sm')}，"
                f"Cnβ={yaw.get('cnb')}")
            if round_index + 1 >= max_rounds:
                break
            if assessment.get("stable") and round_index + 1 >= min_rounds:
                break
            if assessment.get("stable") and round_index == 0:
                self.logger.plan("稳定性已通过，执行第二轮独立校核")
                self.run_analysis()
                continue
            plan = adjustment_plan(self.spec, assessment)
            applied = apply_changes(self.spec, plan)
            if not applied:
                self.logger.warn("静稳定未通过或状态未知，且无安全可调参数；保留诊断状态")
                break
            history[-1]["changes"] = applied
            self.logger.plan("静稳定优化: " + "；".join(plan.get("notes") or applied))
            self.build_aircraft()
            self.run_analysis()
        self.stability_iterations = history
        self.metrics["stability_iterations"] = history
        return history

    def _refine_design_criteria(self, max_rounds: int = 2) -> list[dict[str, Any]]:
        """按准则检查结果调整总体参数，并真实重算 VSPAERO 若干轮。"""
        history: list[dict[str, Any]] = []
        if not self.spec or not self.metrics:
            return history
        for round_index in range(max_rounds + 1):
            criteria = self.metrics.get("design_criteria") or {}
            checks = {c.get("id"): c for c in criteria.get("checks", [])}
            history.append({
                "round": round_index,
                "overall": criteria.get("overall"),
                "summary": criteria.get("summary"),
                "area_m2": (self.geometry or {}).get("sizing", {}).get("area_m2"),
                "span_m": (self.geometry or {}).get("wing", {}).get("span_m"),
            })
            if round_index >= max_rounds or criteria.get("overall") == "pass":
                break
            changed: list[str] = []
            stall = checks.get("stall_speed") or {}
            if stall.get("status") in ("warn", "fail"):
                limit = float(stall.get("high") or 0.0)
                value = float(stall.get("value") or 0.0)
                if limit > 0 and value > limit:
                    old_area = float((self.geometry or {}).get("sizing", {}).get("area_m2") or 0.0)
                    if old_area > 0:
                        scale = min(max((value / limit) ** 2 * 1.03, 1.0), 2.2)
                        new_area = old_area * scale
                        ar = float((self.geometry or {}).get("sizing", {}).get("aspect_ratio") or 8.0)
                        max_span = float(self.spec.max_span_m or 1e9)
                        sources = getattr(self.spec, "sources", None) or {}
                        explicit_ar = "aspect_ratio" in sources
                        if math.sqrt(new_area * ar) > max_span * 0.99:
                            if not explicit_ar:
                                ar_floor = 4.2 if self.spec.configuration in ("flying_wing", "tandem") else 4.5
                                new_ar = _clamp((max_span * 0.99) ** 2 / max(new_area, 1e-6), ar_floor, ar)
                                if new_ar < ar - 0.05:
                                    self.spec.aspect_ratio = round(new_ar, 3)
                                    ar = new_ar
                                    changed.append(f"限翼展下回调展弦比至 {ar:.2f} 以容纳更大升力面积")
                            new_area = min(new_area, (max_span * 0.99) ** 2 / max(ar, 1e-6))
                        if new_area > old_area * 1.005:
                            self.spec.wing_area_m2 = new_area
                            changed.append(f"增大机翼面积至 {new_area:.3f} m²（失速约束）")
            trim_chk = checks.get("cruise_trim_cm") or {}
            if trim_chk.get("status") in ("warn", "fail") and trim_chk.get("value") is not None:
                cm_val = float(trim_chk["value"])
                if self.spec.configuration == "tandem":
                    cur_dec = float(getattr(self.spec, "tandem_decalage_deg", 1.3))
                    delta = -0.35 if cm_val > 0.06 else 0.35
                    new_dec = round(_clamp(cur_dec + delta, 1.0, 4.5), 2)
                    if abs(new_dec - cur_dec) >= 0.08:
                        self.spec.tandem_decalage_deg = new_dec
                        changed.append(f"调整串列翼安装角差至 {new_dec:+.2f}°（巡航配平）")
                elif self.spec.configuration == "canard":
                    cur_ci = float(getattr(self.spec, "canard_incidence_deg", 3.5))
                    delta = -0.6 if cm_val > 0.06 else 0.6
                    new_ci = round(_clamp(cur_ci + delta, 1.0, 6.5), 2)
                    if abs(new_ci - cur_ci) >= 0.1:
                        self.spec.canard_incidence_deg = new_ci
                        changed.append(f"调整鸭翼安装角至 {new_ci:+.1f}°（巡航配平）")
                elif self.spec.configuration == "flying_wing":
                    cur_tw = float(getattr(self.spec, "twist_deg", None) if getattr(self.spec, "twist_deg", None) is not None else -4.0)
                    delta = 1.0 if cm_val > 0.06 else -1.0
                    new_tw = round(_clamp(cur_tw + delta, -8.0, 0.0), 2)
                    if abs(new_tw - cur_tw) >= 0.2:
                        self.spec.twist_deg = new_tw
                        changed.append(f"调整飞翼翼尖扭转至 {new_tw:+.1f}°（巡航配平）")
            for ident, attr, lo_b, hi_b in (
                ("vtail_h", "tail_volume_h", 0.30, 1.20),
                ("vtail_v", "tail_volume_v", 0.020, 0.080),
            ):
                item = checks.get(ident) or {}
                if item.get("status") in ("warn", "fail"):
                    value = float(item.get("value") or 0.0)
                    target = float(getattr(self.spec, attr) or 0.0)
                    if value > 1e-9 and target > 1e-9:
                        new_value = _clamp(target * (target / value), lo_b, hi_b)
                        if abs(new_value - target) / target > 0.02:
                            setattr(self.spec, attr, new_value)
                            changed.append(f"调整 {attr}={new_value:.4f}")
            dihedral_check = checks.get("wing_dihedral") or {}
            if dihedral_check.get("status") != "pass" and dihedral_check.get("value") is not None:
                current = float(self.spec.dihedral_deg)
                self.spec.dihedral_deg = _clamp(current + (2.5 if current < 2.5 else -1.0), 0.0, 5.0)
                changed.append(f"调整上反角至 {self.spec.dihedral_deg:.2f}°")
            if not changed:
                self.logger.warn("准则检查存在警告，但没有可自动调整的总体参数")
                break
            self.logger.plan("准则迭代第 " + str(round_index + 1) + " 轮：" + "；".join(changed))
            self.build_aircraft()
            self.run_analysis()
        self.metrics["design_iterations"] = history
        if len(history) > 1:
            self.logger.status(f"准则迭代完成，共 {len(history)} 轮；最终 {history[-1].get('overall')}")
        return history

    def apply_forward_params(self, params: dict[str, Any]) -> DesignSpec:
        """由嵌入式正向设计面板传入的结构化参数直接构建精确 DesignSpec（不走自然语言正则猜测）。"""
        p = dict(params or {})
        spec = DesignSpec()
        sources: dict[str, str] = {"forward_exact": "forward_ui"}

        raw_cfg = str(p.get("configuration") or "conventional").strip().lower()
        cfg_aliases = {
            "conventional": "conventional",
            "normal": "conventional",
            "standard": "conventional",
            "vtail": "vtail",
            "v_tail": "vtail",
            "v-tail": "vtail",
            "flying_wing": "flying_wing",
            "flying-wing": "flying_wing",
            "flyingwing": "flying_wing",
            "tailless": "flying_wing",
            "canard": "canard",
            "tandem": "tandem",
            "tandem_wing": "tandem",
            "tandem-wing": "tandem",
        }
        cfg = cfg_aliases.get(raw_cfg)
        if cfg is None:
            self.logger.warn(f"未识别构型 {raw_cfg!r}，已回退为常规尾翼布局 (conventional)")
            cfg = "conventional"
        spec.configuration = cfg
        sources["configuration"] = "forward_ui"

        eng = str(p.get("engine") or "electric").strip()
        spec.engine = eng or "electric"
        sources["engine"] = "forward_ui"

        mtow = _float(p.get("mtow_kg"))
        payload = _float(p.get("payload_kg"))
        if mtow is not None and mtow > 0:
            spec.mtow_kg = _clamp(mtow, 0.5, 50000.0)
            sources["mtow_kg"] = "forward_ui"
        elif payload is not None and payload > 0:
            spec.mtow_kg = _clamp(payload / 0.32, 1.0, 50000.0)
            sources["mtow_kg"] = "forward_ui/payload_ratio"
        if payload is not None and payload >= 0:
            spec.payload_kg = round(payload, 3)
            sources["payload_kg"] = "forward_ui"

        alt = _float(p.get("altitude_m"))
        if alt is not None:
            spec.altitude_m = _clamp(alt, -500.0, 25000.0)
            sources["altitude_m"] = "forward_ui"

        vc = _float(p.get("cruise_speed_ms"))
        if vc is not None and vc > 1.0:
            spec.speed_cruise_ms = _clamp(vc, 5.0, 300.0)
            sources["speed_cruise_ms"] = "forward_ui"

        vs = _float(p.get("stall_speed_max_ms"))
        if vs is not None and vs > 1.0:
            spec.stall_speed_max_ms = _clamp(vs, 3.0, 150.0)
            spec.speed_min_ms = round(min(spec.stall_speed_max_ms * 1.15, spec.speed_cruise_ms * 0.92), 2)
            sources["stall_speed_max_ms"] = "forward_ui"
        else:
            spec.speed_min_ms = round(max(8.0, 0.70 * spec.speed_cruise_ms), 2)
        spec.speed_max_ms = round(max(spec.speed_cruise_ms * 1.35, spec.speed_cruise_ms + 8.0), 2)

        span_m = _float(p.get("span_m"))
        chord_m = _float(p.get("chord_m"))
        area_m2 = _float(p.get("wing_area_m2"))
        ar_val = _float(p.get("aspect_ratio"))
        if span_m is not None and span_m > 0.2 and chord_m is not None and chord_m > 0.03:
            area_val = span_m * chord_m
            ar_calc = span_m / chord_m
            spec.wing_area_m2 = round(_clamp(area_val, 0.10, 200.0), 5)
            spec.aspect_ratio = round(_clamp(ar_calc, 2.0, 30.0), 4)
            spec.max_ar = max(spec.max_ar, spec.aspect_ratio + 2.0)
            sources["wing_area_m2"] = "forward_ui"
            sources["aspect_ratio"] = "forward_ui"
        elif area_m2 is not None and area_m2 > 0.1:
            spec.wing_area_m2 = round(_clamp(area_m2, 0.10, 200.0), 5)
            sources["wing_area_m2"] = "forward_ui"
            if ar_val is not None and ar_val > 1.0:
                spec.aspect_ratio = round(_clamp(ar_val, 2.0, 30.0), 4)
                spec.max_ar = max(spec.max_ar, spec.aspect_ratio + 2.0)
                sources["aspect_ratio"] = "forward_ui"

        for key, attr, lo, hi in (
            ("taper_ratio", "taper_ratio", 0.25, 1.0),
            ("sweep_deg", "sweep_deg", -15.0, 45.0),
            ("dihedral_deg", "dihedral_deg", -10.0, 15.0),
            ("twist_deg", "twist_deg", -10.0, 8.0),
            ("wing_incidence_deg", "wing_incidence_deg", -5.0, 8.0),
            ("tail_volume_h", "tail_volume_h", 0.10, 2.0),
            ("tail_volume_v", "tail_volume_v", 0.01, 0.25),
            ("tail_dihedral_deg", "tail_dihedral_deg", -65.0, 65.0),
            ("winglet_scale", "winglet_scale", 0.3, 2.2),
            ("canard_area_scale", "canard_area_scale", 0.4, 1.8),
            ("canard_incidence_deg", "canard_incidence_deg", -2.0, 8.0),
            ("tandem_rear_scale", "tandem_rear_scale", 0.6, 1.4),
            ("tandem_decalage_deg", "tandem_decalage_deg", 0.0, 6.0),
        ):
            val = _float(p.get(key))
            if val is not None:
                setattr(spec, attr, _clamp(val, lo, hi))
                sources[attr] = "forward_ui"

        cg_mode = str(p.get("cg_mode") or "static_margin").strip().lower()
        sm_pct = _float(p.get("static_margin_percent"))
        cg_pct = _float(p.get("cg_percent_mac"))
        if cg_mode == "cg" and cg_pct is not None:
            sources["cg_percent_mac"] = str(_clamp(cg_pct, 5.0, 65.0))
        elif sm_pct is not None:
            spec.static_margin = _clamp(sm_pct / 100.0, -0.05, 0.35)
            sources["static_margin"] = "forward_ui"

        fuse_en = p.get("fuselage_enabled")
        if fuse_en is False:
            sources["fuselage_disabled"] = "1"
        elif fuse_en is True and spec.configuration == "flying_wing":
            spec.fuselage_style = "circular_profile"
            sources["fuselage_style"] = "forward_ui"

        fl = _float(p.get("fuselage_length_m"))
        if fl is not None and fl > 0.3:
            spec.fuselage_length_m = _clamp(fl, 0.4 if spec.configuration == "flying_wing" else 0.5, 20.0)
            sources["fuselage_length_m"] = "forward_ui"
        fd = _float(p.get("fuselage_diameter_m"))
        if fd is not None and fd > 0.04:
            spec.fuselage_diameter_m = _clamp(fd, 0.05, 4.0)
            sources["fuselage_diameter_m"] = "forward_ui"

        if "twin_vtail" in p:
            spec.twin_vtail = bool(p["twin_vtail"])
            sources["twin_vtail"] = "forward_ui"
        if "winglet_enabled" in p and p["winglet_enabled"] is not None:
            spec.winglet_enabled = bool(p["winglet_enabled"])
            sources["winglet_enabled"] = "forward_ui"
        if "flying_wing_vertical_tail" in p:
            spec.flying_wing_vertical_tail = bool(p["flying_wing_vertical_tail"])
            sources["flying_wing_vertical_tail"] = "forward_ui"

        # 翼型（支持上传 .dat 附件优先，或界面下拉指定，auto 则按工况自动选型）
        dat_att = None
        for att in list(getattr(self.config, "attachments", None) or []):
            ap = Path(str(att))
            if ap.is_file() and ap.suffix.lower() in (".dat", ".af"):
                dat_att = str(ap)
                break
        af_choice = str(p.get("airfoil") or "auto").strip()
        if dat_att:
            spec.airfoil_root = dat_att
            spec.airfoil_locked = True
            self.airfoil_locked = True
            sources["airfoil_root"] = "forward_ui/attachment"
        elif af_choice and af_choice.lower() not in ("auto", "自动", "默认"):
            spec.airfoil_root = af_choice
            spec.airfoil_locked = True
            self.airfoil_locked = True
            sources["airfoil_root"] = "forward_ui"
        else:
            spec.airfoil_locked = False
            self.airfoil_locked = False

        # VSPAERO 求解参数覆写
        for dkey, cast in (
            ("aoa_start", float),
            ("aoa_end", float),
            ("aoa_npts", int),
            ("wake_iters", int),
            ("n_cpu", int),
            ("stability", bool),
            ("stability_refine", bool),
        ):
            if dkey in p and p[dkey] is not None:
                try:
                    self.config.design[dkey] = cast(p[dkey])
                except (TypeError, ValueError):
                    pass

        name = str(p.get("name") or "").strip()
        if name:
            spec.name = name
        else:
            spec.name = f"正向设计 {CONFIG_LABELS.get(spec.configuration, spec.configuration)} ({spec.mtow_kg:.0f} kg)"
        spec.raw_prompt = (
            f"参数化正向设计：{spec.name}，构型={CONFIG_LABELS.get(spec.configuration, spec.configuration)}，"
            f"MTOW={spec.mtow_kg:.1f} kg，海拔={spec.altitude_m:.0f} m，巡航={spec.speed_cruise_ms:.1f} m/s，"
            f"展长={span_m if span_m else 'auto'} m，弦长={chord_m if chord_m else 'auto'} m，"
            f"翼型={af_choice or 'auto'}。"
        )
        spec.sources = sources
        self.spec = spec
        self.logger.status(
            f"已载入正向设计参数: {spec.name} | 构型={CONFIG_LABELS.get(spec.configuration, spec.configuration)} | "
            f"MTOW={spec.mtow_kg:.1f} kg | S={spec.wing_area_m2 or 'auto'} m² | AR={spec.aspect_ratio or 'auto'} | "
            f"巡航={spec.speed_cruise_ms:.1f} m/s @ {spec.altitude_m:.0f} m | 翼型={spec.airfoil_root if spec.airfoil_locked else '自动推荐'}"
        )
        return spec

    def run_forward(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """整机参数化正向设计全流程（支持快速建模导入或完整 VSPAERO 求解 + Word 报告）。"""
        self._started = time.time()
        p = dict(params or {})
        quick_only = bool(p.get("quick_model_only", False))
        spec = self.apply_forward_params(p)
        if quick_only:
            self.logger.plan("整机正向快速建模: 参数 sizing → OpenVSP 三维建模 → 保存 .vsp3")
            self.build_aircraft(model_name="forward_aircraft")
            elapsed = round(time.time() - self._started, 1)
            wing = (self.geometry or {}).get("wing") or {}
            sizing = (self.geometry or {}).get("sizing") or {}
            summary = (
                f"整机正向建模完成（{CONFIG_LABELS.get(spec.configuration, spec.configuration)}）："
                f"翼展 b={wing.get('span_m', 0):.2f} m，翼面积 S={sizing.get('area_m2', 0):.2f} m²，"
                f"AR={sizing.get('aspect_ratio', 0):.2f}，翼型={wing.get('airfoil', spec.airfoil_root)}；"
                f"可直接点击“导入OpenVSP”三维查看与编辑。"
            )
            self.logger.status(summary)
            return {
                "ok": True,
                "mode": "forward",
                "quick_model_only": True,
                "report_path": None,
                "model_path": self.model_path,
                "metrics": {"geometry": self._geometry_summary(), "design": spec.to_dict()},
                "exports": {"vsp3": self.model_path},
                "summary": summary,
                "elapsed_s": elapsed,
            }

        self.logger.plan("整机正向设计流程: 参数化 OpenVSP 建模 → VSPAERO 极曲线与稳定性分析 → 导出 → Word 报告")
        self.build_aircraft(model_name="forward_aircraft")
        self.run_analysis()
        # 正向设计默认保持用户精确几何；仅当用户显式勾选 stability_refine=True 时微调静稳定性
        if bool(p.get("stability_refine", False)):
            self._refine_static_stability(max_rounds=2, min_rounds=1)
        self.optimize()
        if isinstance(self.optimization, dict):
            self.optimization["rebuilt"] = False
            self.optimization["rebuild_performed"] = False
        self.metrics["optimization"] = self.optimization
        self.metrics["forward_design"] = True
        self.metrics["offline"] = True
        self.finalize()
        report_path = self.generate_report()
        elapsed = round(time.time() - self._started, 1)
        self.logger.status(f"整机正向设计完成，总耗时 {elapsed:.1f} s")
        return {
            "ok": True,
            "mode": "forward",
            "report_path": report_path,
            "model_path": self.model_path,
            "metrics": self.metrics,
            "exports": self.exports,
            "dynamics_ui_path": (self.metrics.get("dynamics_artifacts") or {}).get("dynamics_ui"),
            "dynamics_csv_path": (self.metrics.get("dynamics_artifacts") or {}).get("dynamics_csv"),
            "dynamics_md_path": (self.metrics.get("dynamics_artifacts") or {}).get("dynamics_md"),
            "dynamics_json_path": (self.metrics.get("dynamics_artifacts") or {}).get("dynamics_json"),
            "elapsed_s": elapsed,
        }

    def run_dynamics(self, forward_params: dict[str, Any] | None = None,
                     dynamics_params: dict[str, Any] | None = None) -> dict[str, Any]:
        """高保真整机 VSPAERO -stab 动稳定性与操纵性分析全流程。"""
        self._started = time.time()
        fwd = dict(forward_params or {})
        dyn = dict(dynamics_params or {})
        if dyn:
            self.config.dynamics_params = dyn
        if fwd:
            self.apply_forward_params(fwd)
        elif self.spec is None:
            self.parse_requirements()
        # 强制启用 VSPAERO -stab，并用紧凑极曲线点位以缩短高保真动稳求解时间
        self.config.design["stability"] = True
        if not fwd.get("aoa_npts"):
            self.config.design["aoa_npts"] = min(int(self.config.design.get("aoa_npts", 5) or 5), 5)
        if not fwd.get("wake_iters"):
            self.config.design["wake_iters"] = min(int(self.config.design.get("wake_iters", 3) or 3), 3)

        self.logger.plan("动稳定性高保真流程: OpenVSP 三维建模 → VSPAERO 极曲线 + -stab 稳定性导数 → 五模态特征根与时域仿真 → 报告")
        self.build_aircraft(model_name="dynamics_aircraft")
        self.run_analysis()
        self.metrics["offline"] = True
        self.metrics["dynamics_task"] = True
        self.finalize()
        report_path = self.generate_report(title="无人机动稳定性与操纵性分析报告")
        dyn_res = (self.metrics or {}).get("dynamic_stability") or {}
        artifacts = (self.metrics or {}).get("dynamics_artifacts") or {}
        elapsed = round(time.time() - self._started, 1)
        summary = str(dyn_res.get("summary") or f"高保真动稳定性求解完成（耗时 {elapsed:.1f} s）")
        self.logger.status(f"动稳定性高保真分析完成，总耗时 {elapsed:.1f} s | {summary}")
        return {
            "ok": True,
            "mode": "dynamics",
            "report_path": report_path,
            "model_path": self.model_path,
            "metrics": self.metrics,
            "exports": self.exports,
            "summary": summary,
            "dynamics_ui_path": artifacts.get("dynamics_ui"),
            "dynamics_csv_path": artifacts.get("dynamics_csv"),
            "dynamics_md_path": artifacts.get("dynamics_md"),
            "dynamics_json_path": artifacts.get("dynamics_json"),
            "elapsed_s": elapsed,
        }

    def run_offline(self, prompt: str | None = None) -> dict[str, Any]:
        """确定性离线流程：无网络、无 LLM 亦可完成完整设计 + 分析 + 报告。

        默认只做一轮 VSPAERO 实算（扫掠 polar + 稳定性 .stab），随后用标定后的
        极曲线做解析优化建议；``config.design.rebuild_on_optimize=true`` 时若解析
        优化改善超过阈值则重建几何复算一轮（耗时约翻倍）。
        """
        self._started = time.time()
        self.logger.plan("离线确定性流程: 需求解析 → sizing → OpenVSP 建模 → "
                         "VSPAERO 分析 → 解析优化 → 导出 → 报告")
        spec = self.parse_requirements(prompt)
        rebuild_enabled = bool(self.config.design.get("rebuild_on_optimize", False))
        max_passes = 2 if rebuild_enabled else 1
        optimization_params: dict[str, Any] | None = None
        first_metrics: dict[str, Any] | None = None
        rebuilds = 0
        for attempt in range(max_passes):
            self.build_aircraft(optimization_params)
            self.run_analysis()
            if attempt == 0 and not self.based_on_case and bool(
                    self.config.design.get("stability_refine", True)):
                self._refine_static_stability(max_rounds=3, min_rounds=1)
            if attempt == 0 and not self.based_on_case and bool(
                    self.config.design.get("criteria_refine", True)):
                self._refine_design_criteria(max_rounds=2)
            if self.stability_iterations and self.metrics:
                # 准则迭代可能再次改变几何；对最终几何做一次静稳定复核。
                from .stability_guard import assess_static_stability
                final_assessment = assess_static_stability(self.metrics)
                final_pitch = final_assessment.get("pitch", {})
                final_yaw = final_assessment.get("yaw", {})
                self.stability_iterations.append({
                    "round": "final",
                    "pitch": final_pitch.get("status"),
                    "yaw": final_yaw.get("status"),
                    "sm": final_pitch.get("sm"),
                    "cma": final_pitch.get("cma"),
                    "cnb": final_yaw.get("cnb"),
                    "note": "最终几何复核：" + "；".join(
                        x for x in (final_pitch.get("reason"), final_yaw.get("reason")) if x),
                    "changes": [],
                })
                self.metrics["stability_iterations"] = self.stability_iterations
                if not final_assessment.get("stable"):
                    self.logger.warn("最终几何静稳定仍未全部通过；报告保留诊断状态")
            if first_metrics is None:
                first_metrics = json.loads(json.dumps(self.metrics, default=str))
            opt = self.optimize()
            if attempt == 0 and rebuild_enabled and opt.get("rebuild"):
                best = opt["best"]
                optimization_params = {
                    "aspect_ratio": best["aspect_ratio"],
                    "wing_area_m2": best["area_m2"],
                }
                # 机翼面积变化时同步更新 spec（报告口径一致）
                spec.wing_area_m2 = best["area_m2"]
                spec.aspect_ratio = best["aspect_ratio"]
                rebuilds += 1
                continue
            break

        if isinstance(self.optimization, dict):
            self.optimization["rebuilt"] = bool(rebuilds > 0)
            self.optimization["rebuild_performed"] = bool(rebuilds > 0)
        self.metrics["optimization"] = self.optimization
        self.metrics["baseline_metrics"] = {
            "aero": (first_metrics or {}).get("aero"),
            "stability": (first_metrics or {}).get("stability"),
            "cruise": (first_metrics or {}).get("cruise"),
        }
        self.metrics["rebuilds"] = rebuilds
        self.metrics["offline"] = True
        self.finalize()
        report_path = self.generate_report()
        elapsed = round(time.time() - self._started, 1)
        self.logger.status(f"离线流程完成，总耗时 {elapsed:.1f} s")
        return {
            "ok": True,
            "mode": "offline",
            "report_path": report_path,
            "model_path": self.model_path,
            "metrics": self.metrics,
            "exports": self.exports,
            "elapsed_s": elapsed,
        }

    # ------------------------------------------------------------------ 工具用
    def get_geometry(self) -> dict[str, Any]:
        if self.geometry is None:
            return {"ok": False, "error": "尚未建立几何模型"}
        return {"ok": True, "geometry": self._geometry_summary()}

    def modify_parameter(self, component: str, parameter: str, value: float) -> dict[str, Any]:
        """修改几何或总体参数并重建模型（工具 modify_parameter 的后端）。"""
        if self.geometry is None:
            raise VSPError("尚未建立几何模型")
        geometry = self.geometry
        component_key = str(component).strip().lower()
        parameter = str(parameter).strip()
        value = float(value)
        if not math.isfinite(value):
            raise VSPError(f"参数值非法: {value}")

        # 支持直接调整总体 spec 参数（如 static_margin / tail_volume_h / tail_volume_v）
        if component_key in ("spec", "design", "overall", "总体"):
            if self.spec is None:
                raise VSPError("尚未解析设计需求")
            spec_aliases = {
                "static_margin": "static_margin", "sm": "static_margin",
                "tail_volume_h": "tail_volume_h", "vh": "tail_volume_h",
                "tail_volume_v": "tail_volume_v", "vv": "tail_volume_v",
                "tail_dihedral_deg": "tail_dihedral_deg",
                "twist_deg": "twist_deg",
                "wing_incidence_deg": "wing_incidence_deg",
                "winglet_enabled": "winglet_enabled",
                "winglet_scale": "winglet_scale",
                "canard_area_scale": "canard_area_scale",
                "canard_incidence_deg": "canard_incidence_deg",
                "tandem_rear_scale": "tandem_rear_scale",
                "tandem_decalage_deg": "tandem_decalage_deg",
                "tandem_stagger_z_ratio": "tandem_stagger_z_ratio",
                "flying_wing_vertical_tail": "flying_wing_vertical_tail",
                "twin_vtail": "twin_vtail",
                "tail_scale_h": "tail_scale_h",
                "tail_scale_v": "tail_scale_v",
            }
            skey = spec_aliases.get(parameter.lower())
            if not skey or not hasattr(self.spec, skey):
                raise VSPError(f"spec 不支持参数 {parameter}；可选: {', '.join(sorted(set(spec_aliases.values())))}")
            if skey in ("tail_volume_h", "tail_volume_v", "winglet_scale",
                        "canard_area_scale", "tandem_rear_scale", "tail_scale_h",
                        "tail_scale_v") and value <= 0.0:
                raise VSPError(f"总体参数 {skey} 必须大于 0（收到 {value}）")
            old_value = getattr(self.spec, skey)
            new_val: Any = bool(value != 0.0) if skey in (
                "winglet_enabled", "flying_wing_vertical_tail", "twin_vtail"
            ) else value
            setattr(self.spec, skey, new_val)
            self.spec.sources[skey] = "modify_parameter"
            self.logger.status(f"总体参数修改: spec.{skey} {old_value} → {new_val}，重建 OpenVSP 模型")
            built = self.build_aircraft()
            if built.get("ok") is False:
                return built
            analysis = self.run_analysis()
            if analysis.get("ok") is False:
                return analysis
            return {"ok": True, "component": "spec", "parameter": skey,
                    "old_value": old_value, "value": new_val,
                    "model_path": self.model_path, "metrics": self.metrics}

        target: dict[str, Any] | None = None
        role = ""
        if component_key in ("wing", "mainwing", "机翼"):
            target, role = geometry.get("wing"), "wing"
        elif component_key in ("fuselage", "机身"):
            target, role = geometry.get("fuselage"), "fuselage"
        elif component_key in ("vtail", "v尾", "v-tail", "垂尾"):
            target = geometry.get("vtail")
            role = "vtail"
            if target is None:
                target, role = geometry.get("vtail_conventional"), "vtail"
        elif component_key in ("vtail_right", "右垂尾"):
            target, role = geometry.get("vtail_right"), "vtail_right"
        elif component_key in ("htail", "平尾", "水平尾翼"):
            target, role = geometry.get("htail"), "htail"
        elif component_key in ("canard", "鸭翼"):
            target, role = geometry.get("canard"), "canard"
        elif component_key in ("tandem_wing", "tandem", "后翼"):
            target, role = geometry.get("tandem_wing"), "tandem_wing"
        elif component_key in ("winglet", "翼梢小翼", "小翼"):
            target, role = geometry.get("winglet"), "winglet"
        if target is None:
            raise VSPError(f"未找到部件: {component}")

        alias = {
            "span": "span_m", "span_m": "span_m", "展长": "span_m",
            "root_chord": "root_chord_m", "root_chord_m": "root_chord_m",
            "tip_chord": "tip_chord_m", "tip_chord_m": "tip_chord_m",
            "sweep": "sweep_deg", "sweep_deg": "sweep_deg",
            "dihedral": "dihedral_deg", "dihedral_deg": "dihedral_deg",
            "twist": "twist_deg", "twist_deg": "twist_deg",
            "incidence": "incidence_deg", "incidence_deg": "incidence_deg",
            "cant": "cant_deg", "cant_deg": "cant_deg",
            "height": "panel_height_m", "panel_height_m": "panel_height_m",
            "x_le": "x_le_m", "x_le_m": "x_le_m", "z": "z_m", "z_m": "z_m",
            "length": "length_m", "length_m": "length_m",
            "max_diameter": "max_diameter_m", "max_diameter_m": "max_diameter_m",
            "panel_span": "panel_span_m", "panel_span_m": "panel_span_m",
        }
        key = alias.get(parameter.lower(), parameter)
        if key not in target:
            raise VSPError(f"部件 {component} 不支持参数 {parameter}；可选: "
                           f"{', '.join(sorted(target.keys()))}")
        old_value = target[key]
        if key in ("span_m", "root_chord_m", "tip_chord_m", "length_m", "max_diameter_m",
                   "panel_span_m", "panel_height_m") and value <= 0.0:
            raise VSPError(f"部件 {component} 参数 {key} 必须大于 0（收到 {value}）")
        target[key] = value
        # 双垂尾对称联动：修改 vtail 时同步更新 vtail_right
        if role == "vtail" and geometry.get("vtail_right") and key in (
            "span_m", "root_chord_m", "tip_chord_m", "sweep_deg", "x_le_m", "z_m"
        ):
            geometry["vtail_right"][key] = value
            for part in (target, geometry["vtail_right"]):
                part["area_m2"] = round(
                    0.5 * (float(part.get("root_chord_m", 0.0)) + float(part.get("tip_chord_m", 0.0)))
                    * float(part.get("span_m", 0.0)), 5
                )
        elif role == "vtail" and key in ("span_m", "panel_span_m", "root_chord_m", "tip_chord_m"):
            s_val = float(target.get("span_m") or target.get("panel_span_m") or 0.0)
            mult = 2.0 if target.get("panel_span_m") else 1.0
            target["area_m2"] = round(
                0.5 * (float(target.get("root_chord_m", 0.0)) + float(target.get("tip_chord_m", 0.0)))
                * s_val * mult, 5
            )
        elif role == "fuselage" and key == "max_diameter_m":
            target["radius_m"] = round(0.5 * value, 4)
            f_len = float(target.get("length_m") or 0.0)
            if f_len > 0:
                target["length_diameter_ratio"] = round(f_len / max(value, 1e-6), 2)
            if self.spec is not None:
                self.spec.fuselage_diameter_m = float(value)
                self.spec.sources["fuselage_diameter_m"] = "modify_parameter"
        elif role == "fuselage" and key == "length_m":
            f_diam = float(target.get("max_diameter_m") or 0.0)
            if f_diam > 0:
                target["length_diameter_ratio"] = round(value / max(f_diam, 1e-6), 2)
            if self.spec is not None:
                self.spec.fuselage_length_m = float(value)
                self.spec.sources["fuselage_length_m"] = "modify_parameter"
        # 机翼面积/展弦比联动 + 同步 spec 与串列翼/鸭翼有效升力面积
        if role == "wing" and key in ("span_m", "root_chord_m", "tip_chord_m"):
            span = max(float(target["span_m"]), 0.05)
            root = max(float(target["root_chord_m"]), 0.02)
            tip = max(float(target["tip_chord_m"]), 0.01)
            target["span_m"], target["root_chord_m"], target["tip_chord_m"] = span, root, tip
            area = 0.5 * (root + tip) * span
            target["area_m2"] = area
            target["taper_ratio"] = tip / root if root else 0.0
            target["aspect_ratio"] = span ** 2 / area if area else 0.0
            sizing = geometry.setdefault("sizing", {})
            sizing["area_m2"] = round(area, 4)
            sizing["span_m"] = round(span, 4)
            sizing["aspect_ratio"] = round(target["aspect_ratio"], 3)
            if isinstance(geometry.get("tandem_wing"), dict):
                tw_a = float(geometry["tandem_wing"].get("area_m2") or 0.0)
                sizing["tandem_total_area_m2"] = round(area + tw_a, 4)
                sizing["effective_lifting_area_m2"] = round(area + tw_a, 4)
            elif isinstance(geometry.get("canard"), dict):
                cn_a = float(geometry["canard"].get("area_m2") or 0.0)
                sizing["effective_lifting_area_m2"] = round(area + 0.85 * cn_a, 4)
            else:
                sizing["effective_lifting_area_m2"] = round(area, 4)
            if span:
                sizing["mac_m"] = round(
                    (2.0 / 3.0) * root
                    * (1 + target["taper_ratio"] + target["taper_ratio"] ** 2)
                    / (1 + target["taper_ratio"]), 4)
            if self.spec is not None:
                self.spec.wing_area_m2 = round(area, 4)
                self.spec.aspect_ratio = round(target["aspect_ratio"], 3)
                self.spec.taper_ratio = round(target["taper_ratio"], 3)
        elif role == "wing" and self.spec is not None:
            if key == "sweep_deg":
                self.spec.sweep_deg = float(value)
                self.spec.sources["sweep_deg"] = "modify_parameter"
            elif key == "dihedral_deg":
                self.spec.dihedral_deg = float(value)
                self.spec.sources["dihedral_deg"] = "modify_parameter"
            elif key == "twist_deg":
                self.spec.twist_deg = float(value)
                self.spec.sources["twist_deg"] = "modify_parameter"
            elif key == "incidence_deg":
                self.spec.wing_incidence_deg = float(value)
                self.spec.sources["wing_incidence_deg"] = "modify_parameter"
        elif role == "canard" and key == "incidence_deg" and self.spec is not None:
            self.spec.canard_incidence_deg = float(value)
            self.spec.sources["canard_incidence_deg"] = "modify_parameter"
        elif role == "vtail" and key == "dihedral_deg" and self.spec is not None and geometry.get("vtail") is not None:
            self.spec.tail_dihedral_deg = float(value)
            self.spec.sources["tail_dihedral_deg"] = "modify_parameter"
        elif role == "htail" and key == "span_m":
            half_ht = max(0.5 * float(target["span_m"]), 0.05)
            for vt_role, sign in (("vtail_conventional", -1.0), ("vtail_right", 1.0)):
                vt = geometry.get(vt_role)
                if isinstance(vt, dict) and vt.get("y_offset_m") is not None and abs(float(vt["y_offset_m"])) > 1e-4:
                    vt["y_offset_m"] = round(sign * half_ht, 4)
        # 重新计算根部裁剪，避免旧 exposed_* 参数残留导致建模与修改后几何不同步
        if role in ("wing", "htail", "canard", "tandem_wing", "fuselage"):
            _trim_root_panels(geometry, self.spec)

        # 同步联动衍生面积、容积系数与飞翼翼梢小翼附着坐标
        sizing = geometry.setdefault("sizing", {})
        if role in ("canard", "tandem_wing") and key in ("span_m", "root_chord_m", "tip_chord_m", "incidence_deg"):
            c_area = 0.5 * (float(target.get("root_chord_m", 0.0)) + float(target.get("tip_chord_m", 0.0))) * float(target.get("span_m", 0.0))
            target["area_m2"] = round(c_area, 5)
            w_area = float(sizing.get("area_m2") or (geometry.get("wing") or {}).get("area_m2") or 1.0)
            w_mac = float(sizing.get("mac_m") or 0.5)
            w_xle = float((geometry.get("wing") or {}).get("x_le_m") or 0.0)
            if role == "canard":
                l_c = max((w_xle + 0.25 * w_mac) - (float(target.get("x_le_m", 0.0)) + 0.25 * float(target.get("root_chord_m", 0.0))), 0.1)
                vc_new = round(c_area * l_c / max(w_area * w_mac, 1e-9), 4)
                target["volume_coeff"] = vc_new
                sizing["canard_area_m2"] = round(c_area, 4)
                sizing["canard_volume_coeff"] = vc_new
                sizing["canard_decalage_deg"] = round(float(target.get("incidence_deg", 0.0)) - float((geometry.get("wing") or {}).get("incidence_deg", 0.0)), 2)
                sizing["effective_lifting_area_m2"] = round(w_area + 0.85 * c_area, 4)
            else:
                sizing["tandem_area_m2"] = round(c_area, 4)
                sizing["tandem_total_area_m2"] = round(w_area + c_area, 4)
                sizing["effective_lifting_area_m2"] = round(w_area + c_area, 4)
        if role == "winglet" and key in ("panel_height_m", "root_chord_m", "tip_chord_m", "cant_deg"):
            wl_h = float(target.get("panel_height_m", 0.2))
            wl_rc = float(target.get("root_chord_m", 0.2))
            wl_tc = float(target.get("tip_chord_m", 0.12))
            wl_cant = float(target.get("cant_deg", 82.0))
            wl_a = 2.0 * 0.5 * (wl_rc + wl_tc) * wl_h
            wl_pv = wl_a * math.sin(math.radians(abs(wl_cant)))
            target["area_m2"] = round(wl_a, 5)
            target["projected_vertical_m2"] = round(wl_pv, 5)
            sizing["winglet_area_m2"] = round(wl_a, 5)
        if role == "wing" and isinstance(geometry.get("winglet"), dict):
            w = geometry["wing"]
            wl = geometry["winglet"]
            half_s = 0.5 * float(w.get("span_m", 2.0))
            y_root_w = float(w.get("root_y_m") or 0.0)
            exp_h = max(half_s - y_root_w, 0.05)
            dih_r = math.radians(float(w.get("dihedral_deg", 0.0) or 0.0))
            sw_r = math.radians(float(w.get("sweep_deg", 0.0) or 0.0))
            x_b = float(w.get("exposed_x_le_m") if w.get("trimmed_to_fuselage") else w.get("x_le_m", 0.0))
            z_b = float(w.get("exposed_z_m") if w.get("trimmed_to_fuselage") else w.get("z_m", 0.0))
            rc_b = float(w.get("exposed_root_chord_m") if w.get("trimmed_to_fuselage") else w.get("root_chord_m", 0.3))
            tc_w = float(w.get("tip_chord_m", 0.2))
            wl["x_le_m"] = round(x_b + exp_h * math.tan(sw_r) + 0.25 * (rc_b - tc_w), 4)
            wl["y_m"] = round(y_root_w + exp_h * math.cos(dih_r), 4)
            wl["z_m"] = round(z_b + exp_h * math.sin(dih_r), 4)
            wl["root_chord_m"] = round(max(tc_w, 0.08), 4)

        self._invalidate_downstream()
        self.logger.status(f"参数修改: {role}.{key} {old_value} → {value}，重建 OpenVSP 模型")
        # 直接使用修改后的 geometry 重建，避免 build_aircraft()/size_aircraft()
        # 用 spec 重新 sizing 覆盖用户修改（历史上导致后掠角等修改不生效）。
        built = self.bridge.build_geometry(geometry)
        if built.get("ok") is False:
            raise VSPError(built.get("error") or "OpenVSP 建模失败")
        model_path = self.output_dir / "design_model.vsp3"
        self.model_path = self.bridge.save_vsp3(model_path)
        if not isinstance(self.model_path, (str, Path)) or not self.model_path:
            raise VSPError("保存 VSP3 模型失败：未返回模型路径")
        geometry["component_count"] = built["totals"]["component_count"]
        geometry["components"] = built["components"]
        self.geometry = geometry
        self._analysis_pass = 0
        self.geometry_version += 1
        analysis = self.run_analysis()
        if analysis.get("ok") is False:
            return analysis
        return {"ok": True, "component": role, "parameter": key,
                "old_value": old_value, "value": value,
                "model_path": self.model_path, "metrics": self.metrics}


# --------------------------------------------------------------------------- #
# 数值辅助
# --------------------------------------------------------------------------- #
def _evaluate_trim(
    rows: list[dict[str, Any]],
    cl_cruise: float,
    configuration: str = "conventional",
) -> dict[str, Any]:
    """根据设计重心处的极曲线评估零舵偏自然配平状态（CM0、巡航 CM、配平 CL/α），按构型输出精准调参建议。"""
    pts: list[tuple[float, float, float]] = []
    for row in rows:
        aoa = row.get("AoA")
        cl = row.get("CLtot", row.get("CL"))
        cm = row.get("CMytot", row.get("CMy"))
        if aoa is None or cl is None or cm is None:
            continue
        try:
            a_f, cl_f, cm_f = float(aoa), float(cl), float(cm)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(a_f) and math.isfinite(cl_f) and math.isfinite(cm_f)):
            continue
        pts.append((cl_f, cm_f, a_f))
    if len(pts) < 2:
        return {"available": False, "note": "极曲线点不足，无法评估巡航配平"}
    pts.sort(key=lambda item: item[0])

    def _interp_y(x_target: float, idx_y: int) -> float:
        if x_target <= pts[0][0]:
            x0, y0 = pts[0][0], pts[0][idx_y]
            x1, y1 = pts[1][0], pts[1][idx_y]
            if abs(x1 - x0) > 1e-9:
                return y0 + (y1 - y0) * (x_target - x0) / (x1 - x0)
            return y0
        if x_target >= pts[-1][0]:
            x0, y0 = pts[-2][0], pts[-2][idx_y]
            x1, y1 = pts[-1][0], pts[-1][idx_y]
            if abs(x1 - x0) > 1e-9:
                return y1 + (y1 - y0) * (x_target - x1) / (x1 - x0)
            return y1
        for p0, p1 in zip(pts, pts[1:]):
            if p0[0] <= x_target <= p1[0] and abs(p1[0] - p0[0]) > 1e-9:
                t = (x_target - p0[0]) / (p1[0] - p0[0])
                return p0[idx_y] + t * (p1[idx_y] - p0[idx_y])
        return pts[-1][idx_y]

    cm0 = _interp_y(0.0, 1)
    cm_cruise = _interp_y(cl_cruise, 1)
    cl_trim = None
    alpha_trim = None
    for (cl0, cm_a, a0), (cl1, cm_b, a1) in zip(pts, pts[1:]):
        if (cm_a >= 0.0 >= cm_b) or (cm_a <= 0.0 <= cm_b):
            if abs(cm_b - cm_a) > 1e-9:
                t = -cm_a / (cm_b - cm_a)
                cl_trim = cl0 + t * (cl1 - cl0)
                alpha_trim = a0 + t * (a1 - a0)
                break
    if cl_trim is None:
        dcl = pts[-1][0] - pts[0][0]
        dcm = pts[-1][1] - pts[0][1]
        if abs(dcm) > 1e-6 and abs(dcl) > 1e-6:
            slope = dcm / dcl
            if slope < -1e-4:
                cl_trim = -cm0 / slope

    cfg = str(configuration or "conventional")
    nose_up_hint = {
        "flying_wing": "加大翼尖负扭转（洗出）或选用反射弯度更大的翼型",
        "canard": "增大鸭翼正安装角（canard_incidence_deg）或适度放大鸭翼面积",
        "tandem": "增大前翼相对后翼安装角差（tandem_decalage_deg）",
        "vtail": "微调 V 尾负安装角或巡航升降方向舵少量上偏配平",
    }.get(cfg, "微调平尾负安装角或巡航升降舵少量上偏配平")
    nose_down_hint = {
        "flying_wing": "适当减小翼尖负扭转幅值",
        "canard": "适当减小鸭翼安装角（canard_incidence_deg）",
        "tandem": "适当减小前后翼安装角差（tandem_decalage_deg）",
        "vtail": "微调 V 尾安装角或适度前移重心",
    }.get(cfg, "微调平尾安装角或适度前移重心")

    self_trimmed = abs(cm_cruise) <= 0.06
    if self_trimmed:
        note = f"巡航点零舵偏俯仰力矩 |CM|={abs(cm_cruise):.4f}≤0.06，配平阻力小"
    elif cm_cruise < -0.06:
        note = f"巡航点偏低头（CM={cm_cruise:+.4f}），需抬头配平（建议：{nose_up_hint}）"
    else:
        note = f"巡航点偏抬头（CM={cm_cruise:+.4f}），需低头配平（建议：{nose_down_hint}）"
    return {
        "available": True,
        "cm0": round(cm0, 4),
        "cm_at_cruise": round(cm_cruise, 4),
        "cl_cruise": round(cl_cruise, 4),
        "cl_trim": round(cl_trim, 4) if cl_trim is not None else None,
        "alpha_trim_deg": round(alpha_trim, 2) if alpha_trim is not None else None,
        "self_trimmed": self_trimmed,
        "note": note,
    }


def _interpolate_cd(
    rows: list[dict[str, Any]],
    cl_target: float,
    aspect_ratio: float | None = None,
    oswald: float = 0.82,
) -> float | None:
    """在极曲线中按 CL 线性插值 CD；超出扫掠边界时按二次诱导阻力物理外推（杜绝常数截断导致 L/D 虚高）。"""
    points: list[tuple[float, float]] = []
    for row in rows:
        cl = row.get("CLtot", row.get("CL"))
        cd = row.get("CDtot", row.get("CD"))
        if cl is None or cd is None:
            continue
        try:
            clf, cdf = float(cl), float(cd)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(clf) and math.isfinite(cdf)):
            continue
        points.append((clf, cdf))
    if not points:
        return None
    points.sort(key=lambda item: item[0])
    k_ind = 1.0 / (math.pi * max(float(aspect_ratio or 8.0), 3.0) * max(float(oswald or 0.82), 0.55))
    if cl_target <= points[0][0]:
        cl_b, cd_b = points[0]
        return max(cd_b + k_ind * max(cl_target ** 2 - cl_b ** 2, 0.0), 1e-4)
    if cl_target >= points[-1][0]:
        cl_b, cd_b = points[-1]
        return max(cd_b + k_ind * max(cl_target ** 2 - cl_b ** 2, 0.0), 1e-4)
    for (cl_a, cd_a), (cl_b, cd_b) in zip(points, points[1:]):
        if cl_a <= cl_target <= cl_b and abs(cl_b - cl_a) > 1e-9:
            ratio = (cl_target - cl_a) / (cl_b - cl_a)
            return cd_a + ratio * (cd_b - cd_a)
    return points[-1][1]


def _estimate_oswald(rows: list[dict[str, Any]], aspect_ratio: float) -> float:
    """由极曲线 CDo/CDi 列估计 Oswald 效率。"""
    samples: list[float] = []
    for row in rows:
        cl = row.get("CLtot", row.get("CL"))
        cdi = row.get("CDi")
        if cl is None or cdi is None:
            continue
        try:
            clf, cdif = float(cl), float(cdi)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(clf) and math.isfinite(cdif)) or cdif <= 1e-7:
            continue
        if abs(clf) < 0.05:
            continue
        efficiency = clf ** 2 / (math.pi * max(aspect_ratio, 1e-6) * cdif)
        if math.isfinite(efficiency) and 0.3 <= efficiency <= 1.2:
            samples.append(efficiency)
    if not samples:
        return 0.85
    samples.sort()
    return samples[len(samples) // 2]


def _mass_breakdown(spec: DesignSpec) -> dict[str, Any]:
    """按经验比例给出质量分解（尊重显式任务载荷，明确标注为概念估算）。"""
    mtow = max(float(spec.mtow_kg or 50.0), 0.1)
    base_non_payload = {
        "机翼结构": 0.16,
        "机身结构": 0.20,
        "尾翼结构": 0.06 if spec.configuration != "flying_wing" else 0.0,
        "动力/能源": 0.20 if spec.engine == "electric" else 0.16,
        "航电与系统": 0.10,
        "电池/燃油": 0.14 if spec.engine == "electric" else 0.28,
    }
    explicit_payload = getattr(spec, "payload_kg", None)
    if explicit_payload is not None and float(explicit_payload) >= 0.0:
        payload_kg = min(float(explicit_payload), mtow * 0.70)
        rem_mass = max(mtow - payload_kg, 0.0)
        rem_sum = sum(base_non_payload.values()) or 1.0
        items = []
        for name, frac in base_non_payload.items():
            mass = rem_mass * frac / rem_sum
            items.append({"item": name, "mass_kg": round(mass, 2),
                          "fraction": round(mass / mtow, 4)})
        items.insert(5, {"item": "任务载荷（显式输入）", "mass_kg": round(payload_kg, 2),
                         "fraction": round(payload_kg / mtow, 4)})
        note = "任务载荷采用用户显式输入，其余分项按同类无人机经验比例分配，非结构分析结果"
    else:
        fractions = dict(base_non_payload)
        fractions["任务载荷"] = 0.14
        total_fraction = sum(fractions.values()) or 1.0
        items = []
        for name, fraction in fractions.items():
            mass = mtow * fraction / total_fraction
            items.append({"item": name, "mass_kg": round(mass, 2),
                          "fraction": round(mass / mtow, 4)})
        note = "按同类无人机经验比例估算，仅用于报告质量分配，非结构分析结果"
    return {
        "mtow_kg": spec.mtow_kg,
        "items": items,
        "note": note,
    }


def _round_row(row: dict[str, Any], digits: int = 6) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, float):
            result[key] = None if not math.isfinite(value) else round(value, digits)
        else:
            result[key] = value
    return result
