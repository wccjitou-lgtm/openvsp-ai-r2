# -*- coding: utf-8 -*-
"""粘性翼型特性、三维失速修正与部件阻力积累（CD0 Buildup）。

用途：
1. 将无粘 VLM 扫掠端点 ``cl_max_in_scan`` 与可信的三维粘性有效最大升力系数
   ``cl_max_effective`` 分离，杜绝用迎角扫掠上限误判失速性能；
2. 基于 Raymer / Hoerner 部件阻力积累计算含机身/尾翼/干扰/杂项的 ``CD0``，
   补偿 VSPAERO 薄面 VLM 忽略机身寄生阻力的偏差；
3. 若本机可选安装了 ``neuralfoil``，自动用其计算毫秒级 2D 粘性翼型极曲线；
   否则使用零新增依赖的 DATCOM / Abbott-von Doenhoff 半经验物理模型。
"""
from __future__ import annotations

import math
from typing import Any

from .airfoils import find_airfoil
from .vsp_bridge import standard_atmosphere


def _flat_plate_cf(reynolds: float, mach: float = 0.0, laminar_frac: float = 0.20) -> float:
    """混合层流/湍流平板摩阻系数（Hoerner / Raymer 压缩性修正，低 Re 安全）。"""
    re = max(float(reynolds), 2.0e4)
    lam = max(0.0, min(float(laminar_frac), 1.0))
    cf_lam = 1.328 / math.sqrt(re)
    cf_turb = 0.455 / ((math.log10(re) ** 2.58) * ((1.0 + 0.144 * mach * mach) ** 0.65))
    return lam * cf_lam + (1.0 - lam) * cf_turb


def _wing_form_factor(tc: float, xc_max: float = 0.30, mach: float = 0.0, sweep_deg: float = 0.0) -> float:
    """Raymer 机翼/尾翼形状因子 FF。"""
    tc = max(0.04, min(float(tc), 0.30))
    xc = max(0.20, min(float(xc_max), 0.50))
    sweep_rad = math.radians(abs(float(sweep_deg)))
    base = 1.0 + (0.6 / xc) * tc + 100.0 * (tc ** 4)
    if mach > 0.0:
        comp = 1.34 * (mach ** 0.18) * (max(math.cos(sweep_rad), 0.3) ** 0.28)
        return base * max(1.0, comp)
    return base


def _fuselage_form_factor(fineness_ratio: float) -> float:
    """Raymer 机身形状因子 FF = 1 + 60/f^3 + f/400。"""
    f = max(2.5, min(float(fineness_ratio), 30.0))
    return 1.0 + 60.0 / (f ** 3) + f / 400.0


def _try_neuralfoil_2d(airfoil_item: dict[str, Any], reynolds: float, mach: float) -> dict[str, Any] | None:
    """可选使用 neuralfoil 计算 2D 粘性翼型极曲线（未安装时静默返回 None）。"""
    try:
        import numpy as np
        import neuralfoil as nf  # type: ignore
    except Exception:
        return None
    try:
        upper = list(airfoil_item.get("upper") or [])
        lower = list(airfoil_item.get("lower") or [])
        if len(upper) < 8 or len(lower) < 8:
            return None
        if upper[0][0] > upper[-1][0]:
            upper = list(reversed(upper))
        if lower[0][0] > lower[-1][0]:
            lower = list(reversed(lower))
        coords = list(reversed(upper)) + lower[1:]
        arr = np.asarray(coords, dtype=float)
        alphas = np.linspace(-4.0, 18.0, 23)
        res = nf.get_aero_from_coordinates(arr, alpha=alphas, Re=float(reynolds), model_size="small")
        cl = np.asarray(res["CL"], dtype=float)
        cd = np.asarray(res["CD"], dtype=float)
        cm = np.asarray(res["CM"], dtype=float)
        idx_max = int(np.argmax(cl))
        idx_zero = int(np.argmin(np.abs(alphas)))
        return {
            "cl_max_2d": float(cl[idx_max]),
            "alpha_stall_2d_deg": float(alphas[idx_max]),
            "cd0_2d": float(np.min(cd)),
            "cm0_2d": float(cm[idx_zero]),
            "source": "neuralfoil",
        }
    except Exception:
        return None


def estimate_airfoil_2d_aero(
    airfoil_name: str,
    reynolds: float,
    mach: float = 0.1,
    thickness_pct: float | None = None,
    camber_pct: float | None = None,
) -> dict[str, Any]:
    """估算指定雷诺数与马赫数下 2D 翼型的粘性最大升力、最小型阻与零升力矩。"""
    item = find_airfoil(airfoil_name)
    re = max(3.0e4, float(reynolds or 250000.0))
    ma = max(0.0, min(float(mach or 0.0), 0.90))

    if item is not None:
        nf_res = _try_neuralfoil_2d(item, re, ma)
        if nf_res is not None:
            nf_res["airfoil"] = item["name"]
            nf_res["thickness_pct"] = float(item.get("thickness_pct") or 12.0)
            nf_res["camber_pct"] = float(item.get("camber_pct") or 2.0)
            return nf_res
        if thickness_pct is None:
            thickness_pct = float(item.get("thickness_pct") or 12.0)
        if camber_pct is None:
            camber_pct = float(item.get("camber_pct") or 2.0)

    t_pct = float(thickness_pct if thickness_pct is not None else 12.0)
    c_pct = float(camber_pct if camber_pct is not None else 2.0)
    is_reflex = bool(item and item.get("reflex")) or any(
        k in (airfoil_name or "").lower()
        for k in ("reflex", "mh 45", "mh45", "mh 60", "mh60", "mh 61", "mh 62", "mh 78", "s5010", "zagi", "eh ")
    )

    # Abbott & von Doenhoff / DATCOM 2D Cl_max 半经验估算（含厚度、弯度、Re、Ma 效应）
    # 基准对称 12% 翼型在 Re=1e6 下 Cl_max ≈ 1.25；最优厚度区 11~14%
    thick_factor = 1.0 - 0.018 * abs(t_pct - 12.5)
    if t_pct < 8.0:
        thick_factor -= 0.035 * (8.0 - t_pct)
    camber_gain = 0.095 * min(c_pct, 6.0) * (0.65 if is_reflex else 1.0)
    # 雷诺数缩放：Re=1e5 约降 18%，Re=3e6 约升 8%
    re_factor = 1.0 + 0.105 * (math.log10(re) - 6.0)
    re_factor = max(0.68, min(re_factor, 1.12))
    # 压缩性对最大升力的抑制（Ma > 0.25）
    ma_factor = 1.0 - max(0.0, ma - 0.25) * 0.45
    ma_factor = max(0.65, min(ma_factor, 1.0))

    cl_max_2d = (1.22 * max(0.65, thick_factor) + camber_gain) * re_factor * ma_factor
    cl_max_2d = max(0.75, min(cl_max_2d, 1.95))

    cf = _flat_plate_cf(re, ma, laminar_frac=0.35 if re < 5e5 else 0.25)
    ff = _wing_form_factor(t_pct / 100.0, xc_max=0.32, mach=ma)
    cd0_2d = 2.0 * cf * ff
    # 反射翼型零升俯仰力矩近似为 0 ~ +0.02；常规正弯翼型约为 -0.025 * camber_pct
    cm0_2d = 0.01 if is_reflex else (-0.024 * c_pct)

    return {
        "airfoil": item["name"] if item else str(airfoil_name or "NACA4412"),
        "thickness_pct": round(t_pct, 2),
        "camber_pct": round(c_pct, 2),
        "cl_max_2d": round(cl_max_2d, 4),
        "alpha_stall_2d_deg": round(11.5 + 0.35 * min(t_pct, 15.0) - 0.25 * max(0.0, 5.5 - math.log10(re)), 1),
        "cd0_2d": round(cd0_2d, 5),
        "cm0_2d": round(cm0_2d, 4),
        "reynolds": round(re, 1),
        "mach": round(ma, 4),
        "source": "datcom-viscous-empirical",
    }


def estimate_wing_clmax_3d(
    cl_max_2d: float,
    aspect_ratio: float = 9.0,
    sweep_deg: float = 0.0,
    taper_ratio: float = 0.6,
    *,
    is_flying_wing: bool = False,
) -> float:
    """DATCOM / Raymer 三维有限翼最大升力系数：CL_max = 0.90 * Cl_max_2d * cos(Lambda_c4) * k_taper。"""
    sweep_rad = math.radians(abs(float(sweep_deg or 0.0)))
    # 合理梢根比 0.45~0.65 接近最优升力分布，极小或极大梢根比略有损失
    taper = max(0.2, min(float(taper_ratio or 0.6), 1.0))
    taper_factor = 1.0 - 0.06 * abs(taper - 0.50)
    ar = max(2.5, float(aspect_ratio or 9.0))
    ar_factor = 1.0 if ar >= 5.0 else (0.92 + 0.016 * ar)
    trim_penalty = 0.90 if is_flying_wing else 0.96
    cl_max_3d = 0.90 * float(cl_max_2d) * max(math.cos(sweep_rad), 0.5) * taper_factor * ar_factor * trim_penalty
    return round(max(0.60, min(cl_max_3d, 1.75)), 4)


def estimate_component_cd0(geometry: dict[str, Any], flow: dict[str, Any]) -> dict[str, Any]:
    """Raymer / Hoerner 部件零升寄生阻力积累（含机翼、机身、尾翼/鸭翼、杂项）。"""
    sizing = geometry.get("sizing") or {}
    wing = geometry.get("wing") or {}
    cfg = str(geometry.get("configuration") or "")
    if cfg == "tandem" and sizing.get("effective_lifting_area_m2"):
        sref = float(sizing["effective_lifting_area_m2"])
    else:
        sref = float(sizing.get("area_m2") or wing.get("full_area_m2") or wing.get("area_m2") or 1.0)
    sref = max(sref, 1e-4)

    rho_raw = flow.get("density_kgm3")
    mu_raw = flow.get("viscosity_pas")
    alt_m = float(flow.get("altitude_m") or 0.0)
    if rho_raw is None or mu_raw is None:
        atm = standard_atmosphere(alt_m)
        rho = float(rho_raw) if rho_raw is not None else float(atm["density_kgm3"])
        mu = float(mu_raw) if mu_raw is not None else float(atm["viscosity_pas"])
    else:
        rho = float(rho_raw)
        mu = float(mu_raw)
    vel = max(float(flow.get("velocity_ms") or 30.0), 1.0)
    mach = float(flow.get("mach") or (vel / max(float(flow.get("sound_speed_ms") or 340.0), 1.0)))

    breakdown: dict[str, float] = {}

    # 1) 主翼（串列翼未提供单独 wing.area_m2 时不误把双翼总面积 sref 当作单前翼面积）
    mac = max(float(sizing.get("mac_m") or wing.get("root_chord_m") or 0.35), 0.05)
    wing_area = float(wing.get("exposed_area_m2") or wing.get("area_m2") or sizing.get("area_m2") or sref)
    tc_wing = 0.12
    af_name = str(wing.get("airfoil") or wing.get("airfoil_root") or "NACA4412")
    af_item = find_airfoil(af_name)
    if af_item and af_item.get("thickness_pct"):
        tc_wing = max(0.05, min(float(af_item["thickness_pct"]) / 100.0, 0.25))
    swet_wing = 2.0 * wing_area * (1.0 + 0.25 * tc_wing)
    re_wing = rho * vel * mac / max(mu, 1e-12)
    cf_wing = _flat_plate_cf(re_wing, mach, laminar_frac=0.30 if re_wing < 1e6 else 0.20)
    ff_wing = _wing_form_factor(tc_wing, 0.30, mach, float(wing.get("sweep_deg") or 0.0))
    breakdown["wing"] = cf_wing * ff_wing * 1.02 * swet_wing / sref

    # 2) 机身（VSPAERO_THIN 薄面模式不包含机身阻力，这是最关键的增量项）
    fuse = geometry.get("fuselage")
    if isinstance(fuse, dict) and fuse.get("length_m"):
        length = max(float(fuse["length_m"]), 0.2)
        diam = max(float(fuse.get("max_diameter_m") or (0.12 * length)), 0.04)
        fineness = length / diam
        # 圆柱+端盖近似湿面积（比理想流线体略大，取 0.85 * pi * D * L）
        swet_fuse = 0.85 * math.pi * diam * length
        re_fuse = rho * vel * length / max(mu, 1e-12)
        cf_fuse = _flat_plate_cf(re_fuse, mach, laminar_frac=0.10)
        ff_fuse = _fuselage_form_factor(fineness)
        breakdown["fuselage"] = cf_fuse * ff_fuse * 1.05 * swet_fuse / sref
    else:
        breakdown["fuselage"] = 0.0

    # 3) 尾翼 / 翼梢小翼 / 鸭翼 / 串列后翼
    tail_cd0 = 0.0
    for key in ("htail", "vtail_conventional", "vtail_right", "vtail", "winglet", "canard", "tandem_wing"):
        comp = geometry.get(key)
        if not isinstance(comp, dict):
            continue
        area = comp.get("exposed_area_m2") or comp.get("area_m2") or comp.get("full_area_m2")
        if area is None and comp.get("panel_span_m"):
            area = 2.0 * float(comp["panel_span_m"]) * 0.5 * (
                float(comp.get("root_chord_m") or 0.2) + float(comp.get("tip_chord_m") or 0.15)
            )
        if not area or float(area) <= 0:
            continue
        chord = max(0.5 * (float(comp.get("root_chord_m") or 0.25) + float(comp.get("tip_chord_m") or 0.15)), 0.04)
        swet_t = 2.0 * float(area) * 1.025
        re_t = rho * vel * chord / max(mu, 1e-12)
        cf_t = _flat_plate_cf(re_t, mach, laminar_frac=0.20)
        comp_af = str(comp.get("airfoil") or "NACA0012")
        comp_item = find_airfoil(comp_af)
        tc_t = max(float((comp_item or {}).get("thickness_pct") or 10.0) / 100.0, 0.06)
        ff_t = _wing_form_factor(tc_t, 0.30, mach, float(comp.get("sweep_deg") or 0.0))
        tail_cd0 += cf_t * ff_t * 1.05 * swet_t / sref
    breakdown["empennage"] = tail_cd0

    # 4) 杂项与泄漏/天线/缝隙阻力（约 8% 寄生阻力 + 固定小量）
    sub_total = sum(breakdown.values())
    breakdown["misc_excrescence"] = 0.08 * sub_total + 0.0012

    # 5) 高亚音速波阻增量（Ma > 0.65，Korn 近似提示）
    m_crit = max(0.55, 0.87 / max(math.cos(math.radians(abs(float(wing.get("sweep_deg") or 0.0)))), 0.7) - tc_wing - 0.05)
    cd_wave = 0.0
    if mach > m_crit:
        cd_wave = min(0.08, 20.0 * ((mach - m_crit) ** 4))
    breakdown["compressibility_wave"] = cd_wave

    cd0_total = sum(breakdown.values())
    return {
        "cd0_total": round(cd0_total, 5),
        "cd0_fuselage_and_misc": round(breakdown["fuselage"] + breakdown["misc_excrescence"] + cd_wave, 5),
        "breakdown": {k: round(v, 5) for k, v in breakdown.items()},
        "re_wing": round(re_wing, 1),
        "mach": round(mach, 4),
        "m_crit_est": round(m_crit, 3),
        "compressibility_warning": mach > 0.35,
        "method": "Raymer/Hoerner component buildup",
    }


def compute_aero_corrections(
    spec: Any,
    geometry: dict[str, Any],
    flow: dict[str, Any],
    vspaero_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """综合粘性失速与部件寄生阻力校正，给出清晰的可信有效域说明。"""
    sizing = geometry.get("sizing") or {}
    wing = geometry.get("wing") or {}
    ar = float(sizing.get("aspect_ratio") or getattr(spec, "aspect_ratio", None) or 9.0)
    sweep = float(wing.get("sweep_deg") if wing.get("sweep_deg") is not None else getattr(spec, "sweep_deg", 0.0))
    taper = float(wing.get("taper_ratio") or getattr(spec, "taper_ratio", 0.6))
    af_name = str(wing.get("airfoil") or wing.get("airfoil_root") or getattr(spec, "airfoil_root", "NACA4412"))
    is_fw = str(getattr(spec, "configuration", "") or "") == "flying_wing"

    cd0_info = estimate_component_cd0(geometry, flow)
    af_2d = estimate_airfoil_2d_aero(af_name, reynolds=cd0_info["re_wing"], mach=cd0_info["mach"])
    cl_max_3d = estimate_wing_clmax_3d(
        af_2d["cl_max_2d"], aspect_ratio=ar, sweep_deg=sweep, taper_ratio=taper, is_flying_wing=is_fw
    )

    scan_cl = (vspaero_summary or {}).get("cl_max_in_scan", (vspaero_summary or {}).get("cl_max"))
    scan_at_boundary = bool((vspaero_summary or {}).get("cl_max_at_scan_boundary", False))
    warnings: list[str] = []
    if scan_at_boundary and scan_cl is not None:
        warnings.append(
            f"VSPAERO 扫掠最大 CL ({float(scan_cl):.3f}) 位于迎角扫描边界，仅表示无粘线性区扫描值，"
            f"失速校核已采用三维粘性估算 CLmax_eff={cl_max_3d:.3f}（来源: {af_2d['source']}）。"
        )
    if cd0_info["compressibility_warning"]:
        warnings.append(
            f"巡航马赫数 Ma={cd0_info['mach']:.3f} > 0.35（估算临界马赫数 {cd0_info['m_crit_est']:.2f}），"
            "VSPAERO VLM 无粘不可压结果偏乐观，建议结合压缩性阻力增量评估。"
        )
    if cd0_info["re_wing"] < 1.2e5:
        warnings.append(
            f"主翼雷诺数 Re={cd0_info['re_wing']:.0f} 偏低（<1.2e5），层流分离泡风险显著，低速阻力可能偏高。"
        )

    return {
        "airfoil_2d": af_2d,
        "cl_max_effective": cl_max_3d,
        "cl_max_in_scan": round(float(scan_cl), 4) if scan_cl is not None else None,
        "cl_max_at_scan_boundary": scan_at_boundary,
        "cd0_buildup": cd0_info,
        "warnings": warnings,
    }


__all__ = [
    "estimate_airfoil_2d_aero",
    "estimate_wing_clmax_3d",
    "estimate_component_cd0",
    "compute_aero_corrections",
]
