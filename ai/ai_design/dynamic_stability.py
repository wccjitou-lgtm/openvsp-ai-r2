# -*- coding: utf-8 -*-
"""飞行器动稳定性、操纵性与受迫扰动时间响应分析模块（OpenVSP AI R2）。

支持两档计算并统一输出 schema：
1. **快速参数估算**：由几何/气动/尾容量/静稳定裕度在毫秒级完成 5 大模态与受迫扰动响应；
2. **高保真 VSPAERO `-stab` 求解**：直接融合 VSPAERO `.stab` 实测稳定性导数
   （CLα/CMα/CMq/CLq/CYβ/Clβ/Cnβ/Clp/Clr/Cnp/Cnr，且已同步平移至设计重心）与三轴转动惯量，
   构造纵向（短周期、长周期）与横航向（滚转衰减、螺旋、荷兰滚）特征根、模态参数、
   MIL-F-8785C 飞行品质等级与受迫扰动时间响应，并支持导出 CSV、Markdown 与 Word 报告插图。
"""
from __future__ import annotations

import csv
import json
import math
import time
from pathlib import Path
from typing import Any

G0_MPS2 = 9.80665
MAX_SAMPLES = 1200
DEFAULT_DT_S = 0.02

DISTURBANCE_TYPES: tuple[str, ...] = (
    "elevator_pulse",
    "aileron_pulse",
    "rudder_pulse",
    "gust_vertical",
    "gust_lateral",
)

DISTURBANCE_LABELS: dict[str, str] = {
    "elevator_pulse": "升降舵脉冲",
    "aileron_pulse": "副翼脉冲",
    "rudder_pulse": "方向舵脉冲",
    "gust_vertical": "纵向阵风（垂直）",
    "gust_lateral": "侧向阵风",
}

MODE_LABELS: dict[str, str] = {
    "short_period": "纵向短周期",
    "phugoid": "纵向长周期（浮沉）",
    "roll": "滚转衰减",
    "spiral": "螺旋",
    "dutch_roll": "荷兰滚",
}

MODE_KEYS: tuple[str, ...] = tuple(MODE_LABELS)

MODE_DIRECTIONS: dict[str, str] = {
    "short_period": "longitudinal",
    "phugoid": "longitudinal",
    "roll": "lateral",
    "spiral": "lateral",
    "dutch_roll": "lateral",
}

MODE_INDICES: dict[str, int] = {
    "short_period": 1,
    "phugoid": 2,
    "roll": 1,
    "spiral": 2,
    "dutch_roll": 3,
}

DEFAULT_DISTURBANCE: dict[str, Any] = {
    "type": "elevator_pulse",
    "amplitude": 5.0,
    "pulse_width_s": 0.35,
    "sim_time_s": 10.0,
}


def _num(value: Any, default: float) -> float:
    try:
        if value is None:
            return float(default)
        v = float(value)
    except (TypeError, ValueError):
        return float(default)
    return v if math.isfinite(v) else float(default)


def _opt_num(value: Any) -> float | None:
    try:
        if value is None:
            return None
        v = float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _safe(v: float, limit: float = 1e6) -> float:
    if not math.isfinite(v):
        return 0.0
    return _clamp(float(v), -limit, limit)


def _round(v: float, nd: int = 5) -> float:
    return round(float(v), nd)


def normalize_disturbance(disturbance: Any = None) -> tuple[dict[str, Any], list[str]]:
    """归一化扰动工况参数（类型/幅值/脉宽/仿真时长）。"""
    raw = dict(disturbance) if isinstance(disturbance, dict) else {}
    warnings: list[str] = []
    dtype = str(raw.get("type") or DEFAULT_DISTURBANCE["type"]).strip().lower()
    if dtype not in DISTURBANCE_TYPES:
        warnings.append(f"未知扰动类型 {dtype!r}，已回退 elevator_pulse")
        dtype = str(DEFAULT_DISTURBANCE["type"])
    amp = _clamp(_num(raw.get("amplitude"), 5.0), 0.1, 30.0)
    width = _clamp(_num(raw.get("pulse_width_s"), 0.35), 0.05, 3.0)
    sim_time = _clamp(_num(raw.get("sim_time_s"), 10.0), 1.0, 60.0)
    return {
        "type": dtype,
        "label": DISTURBANCE_LABELS[dtype],
        "amplitude": amp,
        "pulse_width_s": width,
        "sim_time_s": sim_time,
    }, warnings


def _mil_level_second_order(mode: str, omega: float, zeta: float, stable: bool) -> str:
    if not stable:
        return "不满足（发散）"
    if mode == "short_period":
        if 0.35 <= zeta <= 1.30 and 0.6 <= omega <= 18.0:
            return "Level 1（优良）"
        if 0.25 <= zeta <= 2.00:
            return "Level 2（可接受）"
        return "Level 3（偏弱）"
    if mode == "phugoid":
        if zeta >= 0.04:
            return "Level 1（优良）"
        if zeta >= 0.01:
            return "Level 2（可接受）"
        return "Level 3（偏弱）"
    if mode == "dutch_roll":
        if zeta >= 0.08 and zeta * omega >= 0.15 and omega >= 0.4:
            return "Level 1（优良）"
        if zeta >= 0.02 and omega >= 0.3:
            return "Level 2（可接受）"
        return "Level 3（偏弱）"
    return "Level 1"


def _mil_level_first_order(mode: str, tau: float, stable: bool, t2_s: float) -> str:
    if mode == "roll":
        if not stable:
            return "不满足（发散）"
        if tau <= 1.0:
            return "Level 1（优良）"
        if tau <= 1.4:
            return "Level 2（可接受）"
        return "Level 3（偏慢）"
    if mode == "spiral":
        if stable:
            return "Level 1（稳定）"
        if t2_s >= 20.0:
            return "Level 1（慢发散可控）"
        if t2_s >= 12.0:
            return "Level 2（可接受）"
        return "Level 3（较快发散）"
    return "Level 1"


def _second_order_mode(mode: str, omega: float, zeta: float, description: str,
                       source: str = "fast_empirical") -> dict[str, Any]:
    omega = max(1e-6, float(omega))
    zeta = float(zeta)
    stable = zeta > 0.01
    neutral = abs(zeta) <= 0.01
    if zeta < -0.01:
        damp_label = "不稳定（发散）"
    elif neutral:
        damp_label = "中性（等幅）"
    elif zeta < 1.0:
        damp_label = "稳定（欠阻尼）"
    elif abs(zeta - 1.0) <= 0.01:
        damp_label = "稳定（临界阻尼）"
    else:
        damp_label = "稳定（过阻尼）"

    freq_nat = omega / (2.0 * math.pi)
    if abs(zeta) < 1.0:
        wd = omega * math.sqrt(max(0.0, 1.0 - zeta * zeta))
        freq = wd / (2.0 * math.pi)
        sigma = -zeta * omega
        eigenvalues = [
            {"re": _round(sigma, 4), "im": _round(wd, 4)},
            {"re": _round(sigma, 4), "im": _round(-wd, 4)},
        ]
    else:
        freq = 0.0
        wd = 0.0
        disc = math.sqrt(max(0.0, zeta * zeta - 1.0))
        r1 = -omega * (zeta - disc)
        r2 = -omega * (zeta + disc)
        sigma = max(r1, r2)
        eigenvalues = [
            {"re": _round(r1, 4), "im": 0.0},
            {"re": _round(r2, 4), "im": 0.0},
        ]

    tau = None if neutral else (1.0 / (zeta * omega))
    time_to_half = None
    time_to_double = None
    if not neutral:
        if zeta > 1e-3:
            if zeta > 1.0 + 1e-6:
                slow = omega * (zeta - math.sqrt(zeta * zeta - 1.0))
                time_to_half = math.log(2.0) / max(slow, 1e-6)
            else:
                time_to_half = math.log(2.0) / (zeta * omega)
        elif zeta < -1e-3:
            time_to_double = math.log(2.0) / (-zeta * omega)
            time_to_half = -time_to_double
    t2 = None if neutral else (time_to_half if stable else time_to_double)
    period = (1.0 / freq) if freq > 1e-6 else None

    return {
        "mode": mode,
        "label": MODE_LABELS.get(mode, mode),
        "direction": MODE_DIRECTIONS.get(mode, "longitudinal"),
        "mode_index": MODE_INDICES.get(mode, 1),
        "omega_n": _round(omega, 4),
        "omega_d": _round(wd, 4),
        "sigma": _round(sigma, 4),
        "eigenvalues": eigenvalues,
        "frequency_hz": _round(freq, 4),
        "frequency_natural_hz": _round(freq_nat, 4),
        "frequency_damped_hz": _round(freq, 4),
        "period_s": (None if period is None else _round(period, 3)),
        "damping_ratio": _round(zeta, 4),
        "damping_label": damp_label,
        "time_constant_s": (None if tau is None else _round(tau, 3)),
        "time_to_half_s": (None if time_to_half is None else _round(time_to_half, 3)),
        "time_to_double_s": (None if time_to_double is None else _round(time_to_double, 3)),
        "t2_s": (None if t2 is None else _round(t2, 3)),
        "stable": bool(stable),
        "neutral": bool(neutral),
        "mil_level": _mil_level_second_order(mode, omega, zeta, stable),
        "source": source,
        "description": description,
    }


def _first_order_mode(mode: str, tau_s: float, stable: bool, description: str,
                      source: str = "fast_empirical") -> dict[str, Any]:
    tau = max(0.01, abs(float(tau_s)))
    half_or_double = math.log(2.0) * tau
    sigma = (-1.0 / tau) if stable else (1.0 / tau)
    return {
        "mode": mode,
        "label": MODE_LABELS.get(mode, mode),
        "direction": MODE_DIRECTIONS.get(mode, "lateral"),
        "mode_index": MODE_INDICES.get(mode, 1),
        "omega_n": _round(abs(sigma), 4),
        "omega_d": 0.0,
        "sigma": _round(sigma, 4),
        "eigenvalues": [{"re": _round(sigma, 4), "im": 0.0}],
        "frequency_hz": 0.0,
        "frequency_natural_hz": 0.0,
        "frequency_damped_hz": 0.0,
        "period_s": None,
        "damping_ratio": 1.0 if stable else -1.0,
        "damping_label": "稳定（一阶衰减）" if stable else "不稳定（一阶发散）",
        "time_constant_s": _round(tau, 3),
        "time_to_half_s": (_round(half_or_double, 3) if stable else None),
        "time_to_double_s": (None if stable else _round(half_or_double, 3)),
        "t2_s": _round(half_or_double, 3),
        "stable": bool(stable),
        "neutral": False,
        "mil_level": _mil_level_first_order(mode, tau, stable, half_or_double),
        "source": source,
        "description": description,
    }


def estimate_inertias(mass_kg: float, span_m: float, mac_m: float,
                      fuselage_len_m: float = 0.0,
                      override: dict[str, Any] | None = None) -> dict[str, Any]:
    """估算或读取三轴转动惯量 (kg·m²)。"""
    m = max(0.1, float(mass_kg))
    b = max(0.2, float(span_m))
    c = max(0.05, float(mac_m))
    L = max(float(fuselage_len_m or 0.0), 3.0 * c)
    ix = max(m * (0.18 * b) ** 2, 1e-3)
    iy = max(max(3.0 * m * (0.30 * c) ** 2, 0.16 * m * (0.5 * L) ** 2), 1e-3)
    iz = max(m * (0.22 * b) ** 2, 1e-3)
    source = "empirical_radii"
    if isinstance(override, dict):
        o_ix = _opt_num(override.get("ix") or override.get("ixx"))
        o_iy = _opt_num(override.get("iy") or override.get("iyy"))
        o_iz = _opt_num(override.get("iz") or override.get("izz"))
        if o_ix and o_ix > 0 and o_iy and o_iy > 0 and o_iz and o_iz > 0:
            ix, iy, iz = float(o_ix), float(o_iy), float(o_iz)
            source = "user_override"
    return {
        "ix": _round(ix, 4),
        "iy": _round(iy, 4),
        "iz": _round(iz, 4),
        "source": source,
    }


def _static_margin_label(sm_pct: float) -> str:
    if sm_pct > 5.0:
        return "稳定"
    if sm_pct >= 0.0:
        return "弱稳定/接近中性"
    if sm_pct >= -5.0:
        return "中性偏不稳定"
    return "不稳定"


def _compute_fast_modes(params: dict[str, Any], inertia: dict[str, Any]) -> dict[str, Any]:
    """参数化工程近似计算 5 大动稳定性模态（快速档 / 缺省导数回退基线）。"""
    rho = max(0.05, _num(params.get("rho_kgm3"), 1.225))
    v = max(2.0, _num(params.get("velocity_ms"), 25.0))
    span = max(0.2, _num(params.get("span_m"), 4.0))
    mac = max(0.05, _num(params.get("mac_m"), 0.5))
    area = max(0.05, _num(params.get("sref_m2"), span * mac))
    ar = max(1.0, span * span / area)
    dihedral = _num(params.get("dihedral_deg"), 3.0)
    sm_pct = _num(params.get("static_margin_percent"), 10.0)
    vh = max(0.0, _num(params.get("tail_volume_h"), 0.55))
    vv = max(0.0, _num(params.get("tail_volume_v"), 0.04))
    ld = max(2.0, _num(params.get("ld_cruise"), 10.0))
    arm = max(0.15, _num(params.get("tail_arm_m"), 0.55 * max(params.get("fuselage_length_m", 2.8), 2.5 * mac)))
    has_htail = bool(params.get("has_htail", True))
    has_vtail = bool(params.get("has_vtail", True))
    is_tandem = str(params.get("configuration") or "") == "tandem"
    q = 0.5 * rho * v * v
    ix, iy, iz = inertia["ix"], inertia["iy"], inertia["iz"]
    cl_alpha = max(0.5, 2.0 * math.pi * ar / (ar + 2.0))

    modes: dict[str, Any] = {}
    # 1. 短周期（使用 MAC 而非尾臂，量纲一致：ω_sp ≈ sqrt(q S c CLα (|SM|+0.06) / Iy)）
    omega_sp = _clamp(
        math.sqrt(max(0.02, q * area * mac * cl_alpha * max(abs(sm_pct) / 100.0 + 0.06, 0.04) / iy)),
        0.6, 22.0,
    )
    zeta_sp = 0.35 + 0.40 * min(vh, 1.2) + (0.05 if is_tandem else 0.0)
    if not has_htail:
        zeta_sp *= 0.60
    if sm_pct < 0.0:
        zeta_sp = _clamp(sm_pct / 60.0, -0.6, -0.05)
    zeta_sp = _clamp(zeta_sp, -0.6, 0.95)
    modes["short_period"] = _second_order_mode(
        "short_period", omega_sp, zeta_sp,
        "迎角/俯仰快速振荡，受平尾尾容量与静稳定裕度控制；ζ≈0.35~0.85 为优良。",
        source="fast_empirical",
    )

    # 2. 长周期（浮沉）
    omega_ph = _clamp(math.sqrt(2.0) * G0_MPS2 / v, 0.02, 2.0)
    zeta_ph = _clamp(1.0 / (math.sqrt(2.0) * ld) + 0.008, 0.01, 0.35)
    if sm_pct < -5.0:
        zeta_ph = max(0.005, zeta_ph * 0.5)
    modes["phugoid"] = _second_order_mode(
        "phugoid", omega_ph, zeta_ph,
        "动能与势能缓慢交换的长周期振荡，阻尼由巡航升阻比 L/D 主导。",
        source="fast_empirical",
    )

    # 3. 滚转衰减（一阶：τ_roll = -1/L_p = 2 V Ix / (q S b² |Cl_p|)，量纲为 s）
    clp_est = 0.45 * min(1.2, ar / (ar + 2.0))
    tau_roll = _clamp(2.0 * v * ix / max(1e-9, q * area * span * span * clp_est), 0.03, 2.0)
    modes["roll"] = _first_order_mode(
        "roll", tau_roll, True,
        "滚转角速度一阶快速衰减，取决于滚转惯量 Ix 与滚转阻尼导数 Clp。",
        source="fast_empirical",
    )

    # 4. 螺旋（一阶：经典无量纲比 × (g/V)⁻¹，量纲为 s；横向模态不混入纵向 SM 惩罚）
    spiral_index = 0.30 + 0.08 * dihedral + 0.45 * min(vv, 0.2)
    if not has_vtail:
        spiral_index -= 0.22
    spiral_stable = spiral_index > 0.0
    lam_sp_est = (G0_MPS2 / v) * max(abs(spiral_index), 0.05) * 0.08
    tau_spiral = _clamp(1.0 / max(lam_sp_est, 1.0 / 400.0), 1.5, 400.0)
    modes["spiral"] = _first_order_mode(
        "spiral", tau_spiral, spiral_stable,
        "航向/滚转缓慢收敛或发散模态；上反角与垂尾容量提升螺旋稳定性。",
        source="fast_empirical",
    )

    # 5. 荷兰滚（横向模态，不混入纵向静稳定裕度惩罚）
    cn_beta = 0.03 + 0.85 * min(vv, 0.20) + 0.003 * dihedral
    omega_dr = _clamp(math.sqrt(max(1e-6, q * area * span * cn_beta / iz)), 0.5, 12.0)
    zeta_dr = 0.10 + 2.2 * min(vv, 0.15) + 0.015 * dihedral
    if not has_vtail:
        zeta_dr -= 0.16
    zeta_dr = _clamp(zeta_dr, -0.4, 0.90)
    modes["dutch_roll"] = _second_order_mode(
        "dutch_roll", omega_dr, zeta_dr,
        "偏航/滚转耦合振荡，垂尾与上反角提供恢复力矩与偏航阻尼。",
        source="fast_empirical",
    )
    return modes


def _compute_vspaero_modes(
    params: dict[str, Any],
    vspaero_derivs: dict[str, Any],
    inertia: dict[str, Any],
    fast_modes: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    """用 VSPAERO `.stab` 实测稳定性导数重构 5 大模态（缺失项透明回退快速估算）。"""
    rho = max(0.05, _num(params.get("rho_kgm3"), 1.225))
    v = max(2.0, _num(params.get("velocity_ms"), 25.0))
    mass = max(0.1, _num(params.get("mass_kg"), 25.0))
    sref = max(0.05, _num(params.get("sref_m2"), 2.0))
    cref = max(0.05, _num(params.get("mac_m"), 0.5))
    bref = max(0.2, _num(params.get("span_m"), 4.0))
    qbar = 0.5 * rho * v * v
    ix, iy, iz = inertia["ix"], inertia["iy"], inertia["iz"]

    cla = _opt_num(vspaero_derivs.get("cl_alpha_per_rad"))
    cma = _opt_num(vspaero_derivs.get("cm_alpha_per_rad"))
    cmq = _opt_num(vspaero_derivs.get("cm_q"))
    cyb = _opt_num(vspaero_derivs.get("cy_beta_per_rad"))
    clb = _opt_num(vspaero_derivs.get("cl_beta_per_rad"))
    cnb = _opt_num(vspaero_derivs.get("cn_beta_per_rad"))
    clp = _opt_num(vspaero_derivs.get("cl_p"))
    clr = _opt_num(vspaero_derivs.get("cl_r"))
    cnp = _opt_num(vspaero_derivs.get("cn_p"))
    cnr = _opt_num(vspaero_derivs.get("cn_r"))

    modes: dict[str, Any] = {}

    # ---- 1. 短周期（VSPAERO CLα / CMα / CMq 二自由度线性化特征值） ----
    if cla is not None and cma is not None and abs(cla) > 0.2:
        if cmq is None:
            warnings.append("VSPAERO 未输出 CMq，短周期阻尼已采用经验值 -6.0 补全（不含 M_alphadot）")
        z_alpha = -qbar * sref * cla / max(mass * v, 1e-6)
        m_alpha = qbar * sref * cref * cma / max(iy, 1e-6)
        m_q = qbar * sref * cref * cref * (cmq if cmq is not None else -6.0) / max(2.0 * v * iy, 1e-6)
        a11, a12, a21, a22 = z_alpha, 1.0, m_alpha, m_q
        tr = a11 + a22
        det = a11 * a22 - a12 * a21
        if det > 1e-6:
            wn = _clamp(math.sqrt(det), 0.3, 30.0)
            zeta = _clamp(-tr / (2.0 * wn), -1.0, 2.0)
            modes["short_period"] = _second_order_mode(
                "short_period", wn, zeta,
                f"由 VSPAERO 实测导数（CLα={cla:.2f}, CMα={cma:.3f}, CMq={cmq or 0:.2f}）与 Iy={iy:.2f} 求解。",
                source="vspaero",
            )
        else:
            # det <= 0 意味着一正一负两个实根（静不稳定俯仰发散）
            disc = max(0.0, tr * tr - 4.0 * det)
            r1 = 0.5 * (tr + math.sqrt(disc))
            r2 = 0.5 * (tr - math.sqrt(disc))
            wn = _clamp(math.sqrt(max(abs(det), 0.04)), 0.3, 20.0)
            zeta = _clamp(-r1 / max(wn, 0.2), -1.0, -0.05) if r1 > 0 else 0.1
            sp_mode = _second_order_mode(
                "short_period", wn, zeta,
                f"由 VSPAERO 实测导数（CMα={cma:+.3f}）求解，存在俯仰静不稳定实特征根 λ=({r1:+.3f}, {r2:+.3f})。",
                source="vspaero",
            )
            sp_mode["eigenvalues"] = [
                {"re": _round(r1, 4), "im": 0.0},
                {"re": _round(r2, 4), "im": 0.0},
            ]
            sp_mode["omega_d"] = 0.0
            sp_mode["frequency_hz"] = 0.0
            sp_mode["frequency_damped_hz"] = 0.0
            sp_mode["period_s"] = None
            sp_mode["sigma"] = _round(r1, 4)
            sp_mode["stable"] = False
            sp_mode["damping_label"] = "不稳定（实根发散）"
            if r1 > 1e-6:
                sp_mode["time_to_double_s"] = _round(math.log(2.0) / r1, 3)
                sp_mode["t2_s"] = sp_mode["time_to_double_s"]
            modes["short_period"] = sp_mode
    else:
        modes["short_period"] = dict(fast_modes["short_period"])

    # ---- 2. 长周期（巡航实测 CL / CD 驱动） ----
    cl_cr = _opt_num(params.get("cl_cruise"))
    cd_cr = _opt_num(params.get("cd_cruise"))
    if cl_cr is not None and cd_cr is not None and cl_cr > 0.05 and cd_cr > 1e-4:
        wn_ph = _clamp(math.sqrt(2.0) * G0_MPS2 / v, 0.02, 2.0)
        zeta_ph = _clamp((cd_cr / cl_cr) / math.sqrt(2.0), 0.008, 0.45)
        modes["phugoid"] = _second_order_mode(
            "phugoid", wn_ph, zeta_ph,
            f"由 VSPAERO 巡航升阻特性（CL={cl_cr:.3f}, CD={cd_cr:.4f}, L/D={cl_cr/cd_cr:.1f}）求解。",
            source="vspaero",
        )
    else:
        modes["phugoid"] = dict(fast_modes["phugoid"])

    # ---- 3. 滚转衰减（VSPAERO Clp） ----
    if clp is not None and abs(clp) > 1e-4:
        l_p = qbar * sref * bref * bref * clp / max(2.0 * v * ix, 1e-6)
        tau_roll = _clamp(abs(1.0 / l_p), 0.02, 5.0)
        modes["roll"] = _first_order_mode(
            "roll", tau_roll, l_p < 0.0,
            f"由 VSPAERO 实测滚转阻尼导数 Clp={clp:.3f} 与 Ix={ix:.2f} 求解。",
            source="vspaero",
        )
    else:
        modes["roll"] = dict(fast_modes["roll"])

    # ---- 4. 荷兰滚（VSPAERO CYβ / Cnβ / Cnr） ----
    if cnb is not None and abs(cnb) > 1e-4:
        n_beta = qbar * sref * bref * cnb / max(iz, 1e-6)
        n_r = qbar * sref * bref * bref * (cnr if cnr is not None else -0.08) / max(2.0 * v * iz, 1e-6)
        y_beta = qbar * sref * (cyb if cyb is not None else -0.25) / max(mass * v, 1e-6)
        if n_beta > 1e-4:
            wn_dr = _clamp(math.sqrt(max(0.04, n_beta + y_beta * n_r)), 0.2, 15.0)
            zeta_dr = _clamp(-(y_beta + n_r) / (2.0 * wn_dr), -0.5, 0.95)
        else:
            wn_dr = _clamp(math.sqrt(max(abs(n_beta), 0.04)), 0.2, 10.0)
            zeta_dr = -0.25
        modes["dutch_roll"] = _second_order_mode(
            "dutch_roll", wn_dr, zeta_dr,
            f"由 VSPAERO 实测航向导数（Cnβ={cnb:+.4f}, Cnr={cnr or 0:+.4f}, CYβ={cyb or 0:+.3f}）求解。",
            source="vspaero",
        )
    else:
        modes["dutch_roll"] = dict(fast_modes["dutch_roll"])

    # ---- 5. 螺旋（VSPAERO Clβ·Cnr - Cnβ·Clr 经典判据 + 特征根估算） ----
    if clb is not None and cnb is not None and cnr is not None and clr is not None:
        spiral_crit = clb * cnr - cnb * clr
        spiral_stable = spiral_crit > 0.0
        clp_used = clp if clp is not None and abs(clp) > 1e-4 else -0.45
        if clp is None or abs(clp) <= 1e-4:
            warnings.append("VSPAERO 未输出有效 Clp，螺旋模态分母采用经验值 -0.45")
        denom = clp_used * cnb - clb * (cnp or 0.0)
        if abs(denom) > 1e-5:
            # 简化经典线性近似：λ_spiral ≈ (g/V) * (Clβ·Cnr - Cnβ·Clr) / (Clp·Cnβ - Clβ·Cnp)
            # 当 Clp<0, Cnβ>0 时 denom<0；spiral_crit>0 → λ_spiral < 0（稳定）
            lam_sp = (G0_MPS2 / v) * (spiral_crit / denom)
            tau_sp = _clamp(1.0 / max(abs(lam_sp), 1.0 / 350.0), 1.5, 350.0)
            spiral_stable = lam_sp < 0.0
        else:
            tau_sp = fast_modes["spiral"]["time_constant_s"]
        modes["spiral"] = _first_order_mode(
            "spiral", tau_sp, spiral_stable,
            f"由 VSPAERO 实测横向导数判据 Clβ·Cnr - Cnβ·Clr = {spiral_crit:+.5f} 求解。",
            source="vspaero",
        )
    else:
        modes["spiral"] = dict(fast_modes["spiral"])

    return modes


def _compute_control_efficiencies(params: dict[str, Any], inertia: dict[str, Any],
                                  warnings: list[str]) -> dict[str, Any]:
    rho = max(0.05, _num(params.get("rho_kgm3"), 1.225))
    v = max(2.0, _num(params.get("velocity_ms"), 25.0))
    sref = max(0.05, _num(params.get("sref_m2"), 2.0))
    span = max(0.2, _num(params.get("span_m"), 4.0))
    mac = max(0.05, _num(params.get("mac_m"), 0.5))
    ar = max(1.0, span * span / sref)
    arm = max(0.15, _num(params.get("tail_arm_m"), 1.5))
    htail_area = max(0.0, _num(params.get("htail_area_m2"), 0.22 * sref))
    vtail_area = max(0.0, _num(params.get("vtail_area_m2"), 0.08 * sref))
    cfg = str(params.get("configuration") or "conventional")
    q = 0.5 * rho * v * v
    ix, iy, iz = inertia["ix"], inertia["iy"], inertia["iz"]

    aileron_area = max(0.06 * sref, 0.02)
    # 滚转/偏航通道分别按稳态角速率增益 p_ss/δa = -L_δa / L_p = (2V/b) * (Cl_δa / |Cl_p|) 计算，量纲严格为 deg/s/deg
    clp_raw = _num(params.get("cl_p"), -0.45)
    roll_damping_unstable = clp_raw > 0.0
    if roll_damping_unstable:
        warnings.append(f"滚转阻尼导数 Clp={clp_raw:+.4f} > 0（滚转模态发散），副翼不存在有限稳态滚转角速率")
    clp_abs = max(0.15, abs(clp_raw))
    cnr_abs = max(0.04, abs(_num(params.get("cn_r"), -0.09)))
    if cfg == "flying_wing":
        # 飞翼用升降副翼（Elevon），仅在存在主动垂尾/方向舵面时才具备方向舵效率
        c_elevon = 0.14
        eff_e = _clamp(0.32 * c_elevon * (ar / (ar + 2.0)) * 2.5, 0.08, 1.5)
        cl_da = 0.25 * (aileron_area / sref) * 0.42 * 2.0 * math.pi * ar / (ar + 2.0)
        eff_a = _clamp((2.0 * v / span) * (cl_da / clp_abs), 0.15, 25.0)
        has_v = bool(params.get("has_vtail", False))
        cn_dr = 0.18 * (max(vtail_area, 0.04 * sref) / sref) * 0.35
        eff_r = _clamp((2.0 * v / span) * (cn_dr / cnr_abs), 0.05, 15.0) if has_v else 0.0
    else:
        eff_e = _clamp((max(htail_area, 0.12 * sref) / sref) * ((arm + 0.25 * mac) / mac) * 0.35, 0.05, 2.0)
        cl_da = 0.25 * (aileron_area / sref) * 0.45 * 2.0 * math.pi * ar / (ar + 2.0)
        eff_a = _clamp((2.0 * v / span) * (cl_da / clp_abs), 0.15, 25.0)
        cn_dr = 0.35 * (max(vtail_area, 0.05 * sref) / sref) * (arm / span)
        eff_r = _clamp((2.0 * v / span) * (cn_dr / cnr_abs), 0.05, 20.0)

    if eff_r <= 1e-6:
        warnings.append("方向舵/垂尾效率偏弱，偏航通道建议增设垂尾或开裂阻力舵")

    return {
        "elevator": {"available": eff_e > 0, "efficiency": _round(eff_e, 4), "unit": "deg/deg"},
        "aileron": {"available": eff_a > 0, "efficiency": _round(eff_a, 4), "unit": "deg/s/deg"},
        "rudder": {"available": eff_r > 0, "efficiency": _round(eff_r, 4), "unit": "deg/s/deg"},
        "elevator_efficiency": _round(eff_e, 4),
        "aileron_efficiency": _round(eff_a, 4),
        "rudder_efficiency": _round(eff_r, 4),
        "roll_damping_unstable": roll_damping_unstable,
        "inertia_kgm2": dict(inertia),
        "cl_alpha_est_per_rad": _round(2.0 * math.pi * ar / (ar + 2.0), 4),
    }


def simulate_forced_response(
    disturbance: dict[str, Any],
    modes: dict[str, Any],
    derivatives: dict[str, Any],
    params: dict[str, Any],
) -> dict[str, Any]:
    """按扰动工况生成全套时间历程响应（≤1200 采样点）。"""
    v = max(2.0, _num(params.get("velocity_ms"), 25.0))
    cl = max(0.05, _num(params.get("cl_cruise"), 0.45))
    span = max(0.2, _num(params.get("span_m"), 4.0))
    sref = max(0.05, _num(params.get("sref_m2"), 2.0))
    ar = max(1.0, span * span / sref)
    cl_alpha = max(0.5, _num(derivatives.get("cl_alpha_per_rad"), 2.0 * math.pi * ar / (ar + 2.0)))
    alpha_trim = _clamp(math.degrees(cl / cl_alpha), 0.0, 12.0)

    sp = modes["short_period"]
    ph = modes["phugoid"]
    dr = modes["dutch_roll"]
    omega_sp = max(0.2, _num(sp.get("omega_n"), 3.0))
    zeta_sp = _clamp(_num(sp.get("damping_ratio"), 0.5), -0.6, 1.5)
    omega_ph = max(0.02, _num(ph.get("omega_n"), 0.4))
    zeta_ph = _clamp(_num(ph.get("damping_ratio"), 0.06), 0.002, 1.0)
    omega_dr = max(0.2, _num(dr.get("omega_n"), 2.5))
    zeta_dr = _clamp(_num(dr.get("damping_ratio"), 0.25), -0.4, 1.2)
    roll_mode = modes.get("roll") or {}
    tau_roll = max(0.02, _num(roll_mode.get("time_constant_s"), 0.15))
    roll_stable = bool(roll_mode.get("stable", True))
    roll_sigma = _opt_num(roll_mode.get("sigma"))
    lam_roll = roll_sigma if roll_sigma is not None else ((-1.0 if roll_stable else 1.0) / tau_roll)
    roll_divergent = (not roll_stable) or (lam_roll > 0.0)
    tau_spiral = max(1.0, _num((modes.get("spiral") or {}).get("time_constant_s"), 20.0))
    spiral_stable = bool((modes.get("spiral") or {}).get("stable", True))

    sim_time = float(disturbance["sim_time_s"])
    width = float(disturbance["pulse_width_s"])
    amp = float(disturbance["amplitude"])
    dtype = str(disturbance["type"])

    dt = DEFAULT_DT_S
    n = int(round(sim_time / dt)) + 1
    if n > MAX_SAMPLES:
        n = MAX_SAMPLES
        dt = sim_time / (n - 1)
    dt = max(0.005, dt)

    gain_e_raw = _opt_num(derivatives.get("elevator_efficiency"))
    gain_a_raw = _opt_num(derivatives.get("aileron_efficiency"))
    gain_r_raw = _opt_num(derivatives.get("rudder_efficiency"))
    gain_e = max(gain_e_raw, 0.0) if gain_e_raw is not None else 0.35
    gain_a = max(gain_a_raw, 0.0) if gain_a_raw is not None else 1.20
    # 严格保留 rudder_efficiency == 0.0（无垂尾飞翼不得强行抬高至 0.30）
    gain_r = max(gain_r_raw, 0.0) if gain_r_raw is not None else 0.60

    def _rk4_step(state: tuple[float, ...], h: float, rhs) -> tuple[float, ...]:
        k1 = rhs(state)
        s2 = tuple(y + 0.5 * h * d for y, d in zip(state, k1))
        k2 = rhs(s2)
        s3 = tuple(y + 0.5 * h * d for y, d in zip(state, k2))
        k3 = rhs(s3)
        s4 = tuple(y + h * d for y, d in zip(state, k3))
        k4 = rhs(s4)
        return tuple(
            _safe(y + (h / 6.0) * (d1 + 2.0 * d2 + 2.0 * d3 + d4), 1e4)
            for y, d1, d2, d3, d4 in zip(state, k1, k2, k3, k4)
        )

    max_wn = max(omega_sp, omega_ph, omega_dr, 0.2)
    min_tau = max(0.01, min(tau_roll, tau_spiral))
    substeps = max(1, int(math.ceil(max(dt * max_wn / 0.2, dt / (0.2 * min_tau)))))
    substeps = min(substeps, 40)
    h_sub = dt / substeps

    times: list[float] = []
    elev_in: list[float] = []
    ail_in: list[float] = []
    rud_in: list[float] = []
    theta_r: list[float] = []
    q_r: list[float] = []
    phi_r: list[float] = []
    p_r: list[float] = []
    psi_r: list[float] = []
    r_r: list[float] = []
    alpha_r: list[float] = []
    beta_r: list[float] = []
    speed_r: list[float] = []

    a_sp = a_sp_d = 0.0
    th_ph = th_ph_d = 0.0
    p_state = phi_state = psi_state = psi_d = 0.0

    for i in range(n):
        t = i * dt
        u = amp if t < width else 0.0
        de = u if dtype == "elevator_pulse" else 0.0
        da = u if dtype == "aileron_pulse" else 0.0
        dr_in = u if dtype == "rudder_pulse" else 0.0
        times.append(_round(t, 4))
        elev_in.append(_round(de, 4))
        ail_in.append(_round(da, 4))
        rud_in.append(_round(dr_in, 4))

        if dtype == "elevator_pulse":
            alpha_cmd = de * gain_e * 2.0
            ph_cmd = de * gain_e * 1.1
        elif dtype == "gust_vertical":
            alpha_gust = math.degrees(math.atan2(amp, v)) if t < width else 0.0
            alpha_cmd = alpha_gust
            ph_cmd = alpha_gust * 0.65
        else:
            alpha_cmd = 0.0
            ph_cmd = 0.0

        def _lon_rhs(st: tuple[float, ...]) -> tuple[float, ...]:
            x_sp, v_sp, x_ph, v_ph = st
            acc_sp = -2.0 * zeta_sp * omega_sp * v_sp - omega_sp * omega_sp * (x_sp - alpha_cmd)
            acc_ph = -2.0 * zeta_ph * omega_ph * v_ph - omega_ph * omega_ph * x_ph + 0.30 * omega_ph * omega_ph * ph_cmd
            return (v_sp, acc_sp, v_ph, acc_ph)

        lon_state = (a_sp, a_sp_d, th_ph, th_ph_d)
        for _ in range(substeps):
            lon_state = _rk4_step(lon_state, h_sub, _lon_rhs)
        a_sp, a_sp_d, th_ph, th_ph_d = lon_state
        theta = a_sp * 0.85 + th_ph
        q_deg = a_sp_d * 0.85 + th_ph_d
        alpha = alpha_trim + a_sp
        speed = v * (1.0 - 0.55 * math.radians(th_ph))

        if dtype == "aileron_pulse":
            p_ss = gain_a * da
            tau_phi = _clamp(0.18 * tau_spiral, 1.8, 8.0)

            def _ail_rhs(st: tuple[float, ...]) -> tuple[float, ...]:
                ps, phis, psis = st
                # 与有符号滚转特征根 λ_roll 一致：稳定(λ<0)衰减至 p_ss，发散(λ>0)按正特征根指数发散。
                dp = lam_roll * ps + (p_ss / tau_roll)
                phi_decay = (-phis / tau_phi) if spiral_stable else (phis / max(tau_spiral, 6.0))
                dphi = ps + phi_decay
                dpsi = -0.08 * ps - psis / 2.5
                return (dp, dphi, dpsi)

            lat_state = (p_state, phi_state, psi_state)
            for _ in range(substeps):
                lat_state = _rk4_step(lat_state, h_sub, _ail_rhs)
            p_state, phi_state, psi_state = lat_state
            r_yaw = -0.08 * p_state - psi_state / 2.5
            beta_val = -0.20 * psi_state
            r_val = r_yaw
        elif dtype == "rudder_pulse":
            psi_cmd = gain_r * dr_in * 3.0

            def _rud_rhs(st: tuple[float, ...]) -> tuple[float, ...]:
                psis, psid = st
                dd = -2.0 * zeta_dr * omega_dr * psid - omega_dr * omega_dr * (psis - psi_cmd)
                return (psid, dd)

            lat_state = (psi_state, psi_d)
            for _ in range(substeps):
                lat_state = _rk4_step(lat_state, h_sub, _rud_rhs)
            psi_state, psi_d = lat_state
            phi_state = 0.18 * psi_state
            p_state = 0.18 * psi_d
            beta_val = -0.45 * psi_state
            r_val = psi_d
        elif dtype == "gust_lateral":
            beta_gust = math.degrees(math.atan2(amp, v)) if t < width else 0.0
            beta_cmd = beta_gust * 1.5

            def _gust_rhs(st: tuple[float, ...]) -> tuple[float, ...]:
                psis, psid = st
                dd = -2.0 * zeta_dr * omega_dr * psid - omega_dr * omega_dr * (psis - beta_cmd)
                return (psid, dd)

            lat_state = (psi_state, psi_d)
            for _ in range(substeps):
                lat_state = _rk4_step(lat_state, h_sub, _gust_rhs)
            psi_state, psi_d = lat_state
            phi_state = 0.22 * psi_state
            p_state = 0.22 * psi_d
            beta_val = beta_gust * (1.0 if t < width else math.exp(-(t - width) / 0.8)) - 0.35 * psi_state
            r_val = psi_d
        else:
            p_state = phi_state = psi_state = psi_d = beta_val = r_val = 0.0

        theta_r.append(_round(_safe(theta, 180.0), 4))
        q_r.append(_round(_safe(q_deg, 360.0), 3))
        phi_r.append(_round(_safe(phi_state, 180.0), 4))
        p_r.append(_round(_safe(p_state, 360.0), 3))
        psi_r.append(_round(_safe(psi_state, 180.0), 4))
        r_r.append(_round(_safe(r_val, 360.0), 3))
        alpha_r.append(_round(_safe(alpha, 60.0), 4))
        beta_r.append(_round(_safe(beta_val, 45.0), 4))
        speed_r.append(_round(_clamp(_safe(speed, 500.0), 0.2 * v, 2.0 * v), 3))

    return {
        "t": times,
        "elevator_deg": elev_in,
        "aileron_deg": ail_in,
        "rudder_deg": rud_in,
        "theta_deg": theta_r,
        "q_dps": q_r,
        "phi_deg": phi_r,
        "p_dps": p_r,
        "psi_deg": psi_r,
        "r_dps": r_r,
        "alpha_deg": alpha_r,
        "beta_deg": beta_r,
        "speed_ms": speed_r,
        "alpha_trim_deg": _round(alpha_trim, 2),
        "dt_s": _round(dt, 5),
        "samples": n,
        "duration_s": _round(sim_time, 3),
        "roll_divergent": bool(dtype == "aileron_pulse" and roll_divergent),
        "divergent": bool((dtype == "aileron_pulse" and (roll_divergent or not spiral_stable))
                          or (dtype == "rudder_pulse" and zeta_dr < 0.0)
                          or (dtype in ("elevator_pulse", "gust_vertical") and zeta_sp < 0.0)),
        "warnings": (["滚转模态不稳定（特征根为正），副翼脉冲时程按正特征根发散积分"]
                     if (dtype == "aileron_pulse" and roll_divergent) else []),
    }


def analyze_dynamic_stability(
    *,
    spec: Any = None,
    geometry: dict[str, Any] | None = None,
    metrics: dict[str, Any] | None = None,
    forward_params: dict[str, Any] | None = None,
    disturbance: dict[str, Any] | None = None,
    inertia_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一动稳定性求解入口：优先使用 VSPAERO `.stab` 导数，无 `.stab` 时使用快速参数模型。"""
    t0 = time.perf_counter()
    warnings: list[str] = []
    dist, dist_warns = normalize_disturbance(disturbance)
    warnings.extend(dist_warns)

    geom = dict(geometry or {})
    met = dict(metrics or {})
    fwd = dict(forward_params or {})
    wing = geom.get("wing") or {}
    sizing = geom.get("sizing") or {}
    htail = geom.get("htail") or {}
    vtail = geom.get("vtail") or geom.get("vtail_conventional") or {}
    fus = geom.get("fuselage") or {}
    flow = met.get("flow") or {}
    ref = met.get("reference") or {}
    cruise = met.get("cruise") or {}
    stab = met.get("stability") or {}
    vsp_derivs = dict(stab.get("derivatives") or {})

    cfg = str(
        (getattr(spec, "configuration", None) if spec is not None else None)
        or fwd.get("configuration")
        or (met.get("design") or {}).get("configuration")
        or "conventional"
    )
    mass_kg = _num(
        (getattr(spec, "mtow_kg", None) if spec is not None else None)
        or fwd.get("mtow_kg")
        or (met.get("design") or {}).get("mtow_kg"),
        25.0,
    )
    span_m = _num(ref.get("bref_m") or wing.get("span_m") or fwd.get("span_m"), 4.5)
    mac_m = _num(ref.get("cref_m") or sizing.get("mac_m") or fwd.get("chord_m"), 0.55)
    sref_m2 = _num(ref.get("sref_m2") or sizing.get("area_m2") or (span_m * mac_m), span_m * mac_m)
    vel_ms = _num(
        flow.get("velocity_ms")
        or (getattr(spec, "speed_cruise_ms", None) if spec is not None else None)
        or fwd.get("cruise_speed_ms"),
        25.0,
    )
    alt_m = _num(
        flow.get("altitude_m")
        if flow.get("altitude_m") is not None
        else (getattr(spec, "altitude_m", None) if spec is not None else fwd.get("altitude_m")),
        0.0,
    )
    rho_raw = _opt_num(flow.get("density_kgm3"))
    if rho_raw is not None and rho_raw > 0.0:
        rho_kgm3 = rho_raw
    else:
        from .vsp_bridge import standard_atmosphere
        rho_kgm3 = float(standard_atmosphere(alt_m)["density_kgm3"])
    dihedral_deg = _num(wing.get("dihedral_deg") if wing.get("dihedral_deg") is not None else fwd.get("dihedral_deg"), 3.0)
    if cfg == "flying_wing":
        fw_fuse_en = bool(fus) or bool(fwd.get("fuselage_enabled", False))
        fus_len_m = _num(
            fus.get("length_m") or (fwd.get("fuselage_length_m") if fw_fuse_en else None),
            1.2 * mac_m,
        )
    else:
        fus_len_m = _num(fus.get("length_m") or fwd.get("fuselage_length_m"), 2.8)
    vh = _num(
        (getattr(spec, "tail_volume_h", None) if spec is not None else None)
        or fwd.get("tail_volume_h"),
        0.55,
    )
    vv = _num(
        (getattr(spec, "tail_volume_v", None) if spec is not None else None)
        or fwd.get("tail_volume_v"),
        0.04,
    )
    sm_frac = _opt_num(stab.get("static_margin"))
    sm_pct = (sm_frac * 100.0) if sm_frac is not None else _num(fwd.get("static_margin_percent"), 10.0)

    cl_cr = _opt_num(cruise.get("cl_cruise"))
    cd_cr = _opt_num(cruise.get("cd_cruise_viscous_est") or cruise.get("cd_cruise"))
    ld_cr = _opt_num(cruise.get("ld_cruise_viscous_est") or cruise.get("ld_cruise"))
    if cl_cr is None:
        cl_cr = (mass_kg * G0_MPS2) / max(0.5 * rho_kgm3 * vel_ms * vel_ms * sref_m2, 1e-6)
    if ld_cr is None:
        ld_cr = 10.0

    htail_area = _num(htail.get("area_m2"), 0.0)
    vtail_area = _num(vtail.get("area_m2"), 0.0)
    tail_arm = max(0.25, 0.55 * fus_len_m)
    if htail.get("x_le_m") is not None and wing.get("x_le_m") is not None:
        tail_arm = max(0.2, float(htail["x_le_m"]) - float(wing["x_le_m"]))

    params = {
        "configuration": cfg,
        "mass_kg": mass_kg,
        "span_m": span_m,
        "mac_m": mac_m,
        "sref_m2": sref_m2,
        "velocity_ms": vel_ms,
        "rho_kgm3": rho_kgm3,
        "dihedral_deg": dihedral_deg,
        "fuselage_length_m": fus_len_m,
        "tail_volume_h": vh,
        "tail_volume_v": vv,
        "tail_arm_m": tail_arm,
        "htail_area_m2": htail_area,
        "vtail_area_m2": vtail_area,
        "has_htail": bool(htail) or cfg in ("conventional", "vtail", "canard", "tandem"),
        "has_vtail": bool(vtail) or cfg in ("conventional", "vtail", "canard", "tandem"),
        "winglet_enabled": bool(geom.get("winglet")) or bool(fwd.get("winglet_enabled", False)),
        "static_margin_percent": sm_pct,
        "cl_cruise": cl_cr,
        "cd_cruise": cd_cr,
        "ld_cruise": ld_cr,
    }

    inertia = estimate_inertias(mass_kg, span_m, mac_m, fus_len_m, override=inertia_override)
    fast_modes = _compute_fast_modes(params, inertia)

    has_vspaero = bool(
        _opt_num(vsp_derivs.get("cl_alpha_per_rad")) is not None
        and _opt_num(vsp_derivs.get("cm_alpha_per_rad")) is not None
    )
    if has_vspaero:
        modes = _compute_vspaero_modes(params, vsp_derivs, inertia, fast_modes, warnings)
        analysis_mode = "vspaero_high_fidelity"
        solver_label = "VSPAERO -stab 高保真动稳定性求解"
    else:
        modes = fast_modes
        analysis_mode = "fast_empirical"
        solver_label = "参数化工程近似（快速估算）"

    derivatives = _compute_control_efficiencies(params, inertia, warnings)
    derivatives["static_margin_percent"] = _round(sm_pct, 2)
    derivatives["static_margin_label"] = _static_margin_label(sm_pct)
    for k in (
        "cl_alpha_per_rad", "cm_alpha_per_rad", "cm_q", "cl_q",
        "cy_beta_per_rad", "cl_beta_per_rad", "cn_beta_per_rad",
        "cl_p", "cl_r", "cn_p", "cn_r",
    ):
        val = _opt_num(vsp_derivs.get(k))
        if val is not None:
            derivatives[k] = _round(val, 5)

    for m in modes.values():
        if not m["stable"] and m["mode"] != "spiral":
            warnings.append(f"{m['label']}不稳定（{m['damping_label']}，ζ={m['damping_ratio']:.3f}）")
        elif m["mode"] == "spiral" and not m["stable"] and (m.get("t2_s") or 999.0) < 12.0:
            warnings.append(f"螺旋模态发散偏快（倍幅时间 T2={m['t2_s']:.1f} s < 12 s），建议增大上反角或垂尾面积")

    response = simulate_forced_response(dist, modes, derivatives, params)
    unstable = [m["label"] for m in modes.values() if not m["stable"]]
    sp = modes["short_period"]
    dr = modes["dutch_roll"]
    summary = (
        f"{solver_label}：SM={sm_pct:.1f}%MAC（{_static_margin_label(sm_pct)}），"
        f"短周期 F1={sp['frequency_damped_hz']:.2f} Hz / ζ={sp['damping_ratio']:.2f}（{sp['mil_level']}），"
        f"荷兰滚 F1={dr['frequency_damped_hz']:.2f} Hz / ζ={dr['damping_ratio']:.2f}（{dr['mil_level']}），"
        f"滚转 τ={modes['roll']['time_constant_s']:.2f} s，"
        f"扰动={dist['label']}({dist['amplitude']:g})"
    )
    return {
        "ok": True,
        "analysis_mode": analysis_mode,
        "solver_label": solver_label,
        "summary": summary,
        "static_margin_percent": _round(sm_pct, 2),
        "static_margin_label": _static_margin_label(sm_pct),
        "inertia_kgm2": inertia,
        "params": params,
        "modes": modes,
        "derivatives": derivatives,
        "disturbance": dist,
        "response": response,
        "unstable_modes": unstable,
        "warnings": warnings,
        "elapsed_ms": _round((time.perf_counter() - t0) * 1000.0, 2),
    }


def write_dynamics_csv(result: dict[str, Any], path: str | Path) -> Path:
    """导出受迫扰动时间响应 CSV 文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    resp = result.get("response") or {}
    cols = (
        "t", "elevator_deg", "aileron_deg", "rudder_deg",
        "theta_deg", "q_dps", "phi_deg", "p_dps",
        "psi_deg", "r_dps", "alpha_deg", "beta_deg", "speed_ms",
    )
    n = len(resp.get("t") or [])
    with target.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(cols)
        for i in range(n):
            writer.writerow([resp.get(c, [""] * n)[i] for c in cols])
    return target


def write_dynamics_markdown(result: dict[str, Any], path: str | Path) -> Path:
    """导出中文动稳定性与操纵性分析 Markdown 报告。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    modes = result.get("modes") or {}
    deriv = result.get("derivatives") or {}
    inertia = result.get("inertia_kgm2") or {}
    dist = result.get("disturbance") or {}
    lines = [
        "# 飞行器动稳定性与操纵性分析报告",
        "",
        f"- **求解模式**：{result.get('solver_label', '—')}",
        f"- **综合摘要**：{result.get('summary', '—')}",
        f"- **静稳定裕度**：{result.get('static_margin_percent', '—')}% MAC（{result.get('static_margin_label', '—')}）",
        f"- **三轴转动惯量**：Ix = {inertia.get('ix', '—')} kg·m²，Iy = {inertia.get('iy', '—')} kg·m²，Iz = {inertia.get('iz', '—')} kg·m²（来源：{inertia.get('source', '—')}）",
        f"- **受迫扰动工况**：{dist.get('label', '—')}，幅值 = {dist.get('amplitude', '—')}，脉宽 = {dist.get('pulse_width_s', '—')} s，时长 = {dist.get('sim_time_s', '—')} s",
        "",
        "## 一、五大动稳定性模态",
        "",
        "| 方向 | 模态 | 频率 F1 (Hz) / τ (s) | 周期 (s) | 阻尼比 ζ | 半衰/倍幅 t2 (s) | 特征根 λ | 品质等级 | 来源 |",
        "|---|---|---:|---:|---:|---:|---|---|---|",
    ]
    for key in MODE_KEYS:
        m = modes.get(key) or {}
        dir_cn = "纵向" if m.get("direction") == "longitudinal" else "横航向"
        if m.get("frequency_damped_hz", 0) > 1e-5:
            ft = f"F1={m['frequency_damped_hz']:.3f} Hz"
        elif m.get("time_constant_s") is not None:
            ft = f"τ={m['time_constant_s']:.3f} s"
        else:
            ft = "—"
        eigs = m.get("eigenvalues") or []
        if len(eigs) == 2 and abs(eigs[0].get("im", 0.0)) > 1e-4:
            eig_str = f"{eigs[0]['re']:+.3f}±{abs(eigs[0]['im']):.3f}j"
        elif eigs:
            eig_str = f"{eigs[0]['re']:+.3f}"
        else:
            eig_str = "—"
        per = f"{m['period_s']:.2f}" if m.get("period_s") is not None else "—"
        t2 = f"{m['t2_s']:.2f}" if m.get("t2_s") is not None else "—"
        src = "VSPAERO" if m.get("source") == "vspaero" else "快速近似"
        lines.append(
            f"| {dir_cn} | {m.get('label', key)} | {ft} | {per} | {m.get('damping_ratio', 0):.3f} | "
            f"{t2} | {eig_str} | {m.get('mil_level', '—')} | {src} |"
        )
    lines.extend([
        "",
        "## 二、三轴操纵效率与气动稳定性导数",
        "",
        f"- 升降舵效率：`{deriv.get('elevator_efficiency', 0):.4f}` deg/deg",
        f"- 副翼滚转效率：`{deriv.get('aileron_efficiency', 0):.4f}` deg/s/deg",
        f"- 方向舵偏航效率：`{deriv.get('rudder_efficiency', 0):.4f}` deg/s/deg",
    ])
    for label, key in (
        ("CLα (1/rad)", "cl_alpha_per_rad"),
        ("CMα (1/rad)", "cm_alpha_per_rad"),
        ("CMq (1/rad)", "cm_q"),
        ("CYβ (1/rad)", "cy_beta_per_rad"),
        ("Clβ (1/rad)", "cl_beta_per_rad"),
        ("Cnβ (1/rad)", "cn_beta_per_rad"),
        ("Clp (1/rad)", "cl_p"),
        ("Clr (1/rad)", "cl_r"),
        ("Cnr (1/rad)", "cn_r"),
    ):
        if deriv.get(key) is not None:
            lines.append(f"- {label}：`{deriv[key]}`")
    warns = result.get("warnings") or []
    if warns:
        lines.extend(["", "## 三、工程关注与告警", ""])
        for w in warns:
            lines.append(f"- {w}")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def write_dynamics_ui_payload(result: dict[str, Any], path: str | Path) -> Path:
    """写出供原生 FLTK 界面快速读取的紧凑纯文本交换文件（零 JSON 解析依赖）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    modes = result.get("modes") or {}
    deriv = result.get("derivatives") or {}
    inertia = result.get("inertia_kgm2") or {}
    resp = result.get("response") or {}
    dist = result.get("disturbance") or {}

    lines = [
        f"analysis_mode={result.get('analysis_mode', 'fast_empirical')}",
        f"solver_label={result.get('solver_label', '')}",
        f"sm_pct={result.get('static_margin_percent', 0.0)}",
        f"sm_label={result.get('static_margin_label', '')}",
        f"ix={inertia.get('ix', 1.0)}",
        f"iy={inertia.get('iy', 1.0)}",
        f"iz={inertia.get('iz', 1.0)}",
        f"eff_e={deriv.get('elevator_efficiency', 0.0)}",
        f"eff_a={deriv.get('aileron_efficiency', 0.0)}",
        f"eff_r={deriv.get('rudder_efficiency', 0.0)}",
        f"dist_type={dist.get('type', 'elevator_pulse')}",
        f"dist_amp={dist.get('amplitude', 5.0)}",
        f"dist_width={dist.get('pulse_width_s', 0.35)}",
        f"dist_sim={dist.get('sim_time_s', 10.0)}",
        f"alpha_trim={resp.get('alpha_trim_deg', 0.0)}",
    ]
    for dk in (
        "cl_alpha_per_rad", "cm_alpha_per_rad", "cm_q",
        "cy_beta_per_rad", "cl_beta_per_rad", "cn_beta_per_rad",
        "cl_p", "cl_r", "cn_r",
    ):
        if deriv.get(dk) is not None:
            lines.append(f"deriv_{dk}={deriv[dk]}")
    for key in MODE_KEYS:
        m = modes.get(key) or {}
        # mode|omega_n|zeta|freq_d|period|tau|t2|sigma|omega_d|stable|source|mil_level
        lines.append(
            f"mode={key}|{m.get('omega_n', 0.0)}|{m.get('damping_ratio', 0.0)}|"
            f"{m.get('frequency_damped_hz', 0.0)}|{m.get('period_s') or 0.0}|"
            f"{m.get('time_constant_s') or 0.0}|{m.get('t2_s') or 0.0}|"
            f"{m.get('sigma', 0.0)}|{m.get('omega_d', 0.0)}|"
            f"{1 if m.get('stable') else 0}|{m.get('source', 'fast_empirical')}|"
            f"{m.get('mil_level', '')}"
        )
    # 采样点（最多下采样到 240 点以便 FLTK 即时渲染）
    t_arr = resp.get("t") or []
    n = len(t_arr)
    step = max(1, n // 240) if n > 240 else 1
    dtype = str(dist.get("type") or "elevator_pulse")
    d_amp = float(dist.get("amplitude", 5.0) or 5.0)
    d_width = float(dist.get("pulse_width_s", 0.35) or 0.35)
    for i in range(0, n, step):
        if dtype in ("gust_vertical", "gust_lateral"):
            u_in = d_amp if t_arr[i] < d_width else 0.0
        else:
            u_in = (resp.get("elevator_deg", [0]*n)[i]
                    + resp.get("aileron_deg", [0]*n)[i]
                    + resp.get("rudder_deg", [0]*n)[i])
        lines.append(
            f"pt={t_arr[i]:.4f}|{resp['theta_deg'][i]:.4f}|{resp['phi_deg'][i]:.4f}|"
            f"{resp['psi_deg'][i]:.4f}|{resp['alpha_deg'][i]:.4f}|{resp['beta_deg'][i]:.4f}|"
            f"{u_in:.4f}"
        )
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def generate_dynamics_figures(result: dict[str, Any], figures_dir: Path,
                              logger: Any = None) -> dict[str, str]:
    """生成 s 平面特征根分布图与受迫扰动时间响应图（用于 Word 报告）。"""
    figures: dict[str, str] = {}
    if not isinstance(result, dict) or not result.get("ok"):
        return figures
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:  # pragma: no cover
        if logger is not None:
            logger.warn(f"matplotlib 不可用，跳过动稳定性插图: {exc}")
        return figures

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    figures_dir.mkdir(parents=True, exist_ok=True)

    # 图 1：s 平面特征根极点图
    modes = result.get("modes") or {}
    fig, ax = plt.subplots(figsize=(6.0, 4.0))
    colors = {
        "short_period": "#1d4ed8",
        "phugoid": "#0ea5e9",
        "roll": "#15803d",
        "spiral": "#9333ea",
        "dutch_roll": "#dc2626",
    }
    max_re = 1.0
    max_pos_re = 0.0
    max_im = 2.0
    for key in MODE_KEYS:
        m = modes.get(key) or {}
        eigs = m.get("eigenvalues") or []
        xs = [e["re"] for e in eigs]
        ys = [e["im"] for e in eigs]
        for x in xs:
            max_re = max(max_re, abs(x) * 1.25)
            if x > max_pos_re:
                max_pos_re = x
        for y in ys:
            max_im = max(max_im, abs(y) * 1.25)
        if xs:
            ax.scatter(xs, ys, marker="x", s=70, linewidths=2.2,
                       color=colors.get(key, "#334155"), label=f"{m.get('label', key)} (ζ={m.get('damping_ratio', 0):.2f})")
    ax.axvline(0.0, color="#64748b", linewidth=1.2, linestyle="-")
    ax.axhline(0.0, color="#94a3b8", linewidth=0.9, linestyle="--")
    # 阻尼比参考射线 ζ=0.2, 0.5, 0.7
    r_lim = max(max_re, max_im)
    for z_ref in (0.2, 0.5, 0.7):
        th = math.acos(z_ref)
        xr = -r_lim * math.cos(th)
        yr = r_lim * math.sin(th)
        ax.plot([0.0, xr], [0.0, yr], color="#cbd5e1", linestyle=":", linewidth=0.9)
        ax.plot([0.0, xr], [0.0, -yr], color="#cbd5e1", linestyle=":", linewidth=0.9)
    ax.set_xlim(-max_re, max(0.8, max_pos_re * 1.25, 0.25 * max_re))
    ax.set_ylim(-max_im, max_im)
    ax.set_xlabel("实部 Re(λ) (1/s)  [左侧稳定 / 右侧发散]")
    ax.set_ylabel("虚部 Im(λ) (rad/s)")
    ax.set_title(f"飞行器动稳定性 s 平面特征根分布（{result.get('solver_label', '')}）")
    ax.grid(True, alpha=0.3)
    ax.legend(loc="upper left", fontsize=8, framealpha=0.88)
    pole_path = figures_dir / "fig_dyn_poles.png"
    try:
        fig.tight_layout()
        fig.savefig(pole_path, dpi=140)
        figures["fig_dyn_poles"] = str(pole_path)
    finally:
        plt.close(fig)

    # 图 2：受迫扰动时间响应曲线
    resp = result.get("response") or {}
    t = resp.get("t") or []
    dist = result.get("disturbance") or {}
    if t:
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(6.2, 4.6), sharex=True)
        dtype = str(dist.get("type") or "elevator_pulse")
        if dtype in ("elevator_pulse", "gust_vertical"):
            ax1.plot(t, resp["theta_deg"], color="#1d4ed8", linewidth=1.6, label="俯仰角 θ (°)")
            ax1.plot(t, [a - resp.get("alpha_trim_deg", 0.0) for a in resp["alpha_deg"]],
                     color="#ea580c", linewidth=1.3, linestyle="--", label="迎角增量 Δα (°)")
            ax1.set_ylabel("纵向角度 (°)")
            ax2.plot(t, resp["q_dps"], color="#0f766e", linewidth=1.4, label="俯仰角速率 q (°/s)")
            ax2.set_ylabel("角速率 (°/s)")
        else:
            ax1.plot(t, resp["phi_deg"], color="#ea580c", linewidth=1.6, label="滚转角 φ (°)")
            ax1.plot(t, resp["psi_deg"], color="#0d9488", linewidth=1.5, label="偏航角 ψ (°)")
            ax1.plot(t, resp["beta_deg"], color="#7c3aed", linewidth=1.2, linestyle="--", label="侧滑角 β (°)")
            ax1.set_ylabel("横航向角度 (°)")
            ax2.plot(t, resp["p_dps"], color="#ea580c", linewidth=1.3, label="滚转速率 p (°/s)")
            ax2.plot(t, resp["r_dps"], color="#0d9488", linewidth=1.3, label="偏航速率 r (°/s)")
            ax2.set_ylabel("角速率 (°/s)")
        ax1.set_title(f"受迫扰动时间响应：{dist.get('label', dtype)}（幅值 {dist.get('amplitude', 5.0)}，脉宽 {dist.get('pulse_width_s', 0.35)} s）")
        ax1.grid(True, alpha=0.35)
        ax1.legend(loc="upper right", fontsize=8)
        ax2.set_xlabel("时间 t (s)")
        ax2.grid(True, alpha=0.35)
        ax2.legend(loc="upper right", fontsize=8)
        resp_path = figures_dir / "fig_dyn_response.png"
        try:
            fig.tight_layout()
            fig.savefig(resp_path, dpi=140)
            figures["fig_dyn_response"] = str(resp_path)
        finally:
            plt.close(fig)

    return figures


def save_dynamics_artifacts(result: dict[str, Any], output_dir: str | Path) -> dict[str, str]:
    """写出 dynamics_result.json / dynamics_ui.txt / dynamics_response.csv / dynamics_report.md。"""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "dynamics_result.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    ui_path = write_dynamics_ui_payload(result, out / "dynamics_ui.txt")
    csv_path = write_dynamics_csv(result, out / "dynamics_response.csv")
    md_path = write_dynamics_markdown(result, out / "dynamics_report.md")
    return {
        "dynamics_json": str(json_path),
        "dynamics_ui": str(ui_path),
        "dynamics_csv": str(csv_path),
        "dynamics_md": str(md_path),
    }
