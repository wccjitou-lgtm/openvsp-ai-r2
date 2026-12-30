# -*- coding: utf-8 -*-
"""任务驱动约束图（W/S - T/W & P/W Matching Chart）、能量闭合与跨构型权衡引擎。

解决旧版 ``size_aircraft()`` 对巡航速度、动力类型、续航、起飞滑跑、载荷等任务工况
不敏感的问题：
1. 构造完整多阶段约束曲线（失速、起飞滑跑、爬升率、升限、巡航、续航、稳盘、高速）；
2. 按任务目标优先级（endurance / speed / stol / payload / balanced）在可行翼载区间内
   选取物理最优设计点 (W/S*, P/W*, AR*, sweep*, taper*)；
3. 计算电动电池质量分数 / 燃油 Breguet 质量分数闭合校核，尊重显式载荷质量；
4. 提供同硬约束下的跨构型权衡（常规 / V 尾 / 飞翼 / 鸭翼）推荐表。
"""
from __future__ import annotations

import math
from typing import Any

from .aero_corrections import estimate_airfoil_2d_aero, estimate_wing_clmax_3d
from .vsp_bridge import GRAVITY, standard_atmosphere

_LAYOUT_PROFILES: dict[str, dict[str, Any]] = {
    "conventional": {
        "label": "常规尾翼布局",
        "cd0_base": 0.022,
        "oswald": 0.82,
        "clmax_factor": 1.00,
        "lifting_area_mult": 1.00,
        "struct_mass_frac": 0.34,
        "control_complexity": "低（三轴独立舵面，配平与失速恢复最成熟）",
        "stability_maturity": 0.95,
        "compactness": 0.72,
    },
    "vtail": {
        "label": "V 尾布局",
        "cd0_base": 0.0205,
        "oswald": 0.83,
        "clmax_factor": 0.99,
        "lifting_area_mult": 1.00,
        "struct_mass_frac": 0.33,
        "control_complexity": "中（升降方向舵混控，高速减阻收益明显）",
        "stability_maturity": 0.88,
        "compactness": 0.80,
    },
    "flying_wing": {
        "label": "飞翼布局",
        "cd0_base": 0.0155,
        "oswald": 0.81,
        "clmax_factor": 1.00,  # estimate_wing_clmax_3d(is_flying_wing=True) 已内置 0.90 配平折扣，不重复扣减
        "lifting_area_mult": 1.00,
        "struct_mass_frac": 0.29,
        "control_complexity": "高（升降副翼混控、需反射翼型+翼尖负扭转自配平与翼梢小翼航向增稳）",
        "stability_maturity": 0.72,
        "compactness": 0.96,
    },
    "canard": {
        "label": "鸭翼布局",
        "cd0_base": 0.0215,
        "oswald": 0.80,
        "clmax_factor": 0.97,
        "lifting_area_mult": 1.15,  # 鸭翼分担约 15% 正配平升力
        "struct_mass_frac": 0.35,
        "control_complexity": "中高（前翼正安装角差实现配平与前翼先失速保护，需合理垂直错位减干扰）",
        "stability_maturity": 0.78,
        "compactness": 0.82,
    },
    "tandem": {
        "label": "串列翼布局",
        "cd0_base": 0.0235,
        "oswald": 0.78,
        "clmax_factor": 1.02,
        "lifting_area_mult": 1.85,  # 前翼 + 0.85 后翼共同产生升力
        "struct_mass_frac": 0.35,
        "control_complexity": "中（双升力面高低错位+正安装角差，限翼展下有效翼面积与低失速优势显著）",
        "stability_maturity": 0.84,
        "compactness": 0.94,
    },
}


def _mission_dict(spec: Any) -> dict[str, Any]:
    req = getattr(spec, "requirement_set", None)
    if isinstance(req, dict):
        return dict(req.get("mission_profile") or {})
    return {}


def _is_jet(engine: str) -> bool:
    return str(engine or "").lower() in ("ej115", "turbojet")


def _prop_efficiency(engine: str) -> float:
    e = str(engine or "electric").lower()
    if e == "electric":
        return 0.72
    if e in ("turboprop", "twp50"):
        return 0.76
    if e in ("piston", "hybrid"):
        return 0.74
    return 0.80


def analyze_mission_envelope(
    spec: Any,
    configuration: str | None = None,
) -> dict[str, Any]:
    """构建多阶段任务约束图并给出推荐总体气动参数与能量闭合校核。"""
    cfg = configuration or str(getattr(spec, "configuration", "conventional") or "conventional")
    profile = _LAYOUT_PROFILES.get(cfg, _LAYOUT_PROFILES["conventional"])
    mission = _mission_dict(spec)
    engine = str(getattr(spec, "engine", "electric") or "electric")
    is_jet = _is_jet(engine)

    mtow = max(float(getattr(spec, "mtow_kg", 50.0) or 50.0), 0.5)
    weight_n = mtow * GRAVITY
    alt_cruise = float(getattr(spec, "altitude_m", 2000.0) or 0.0)
    alt_to = float(mission.get("takeoff_altitude_m") if mission.get("takeoff_altitude_m") is not None else min(alt_cruise, 500.0))
    atm_cr = standard_atmosphere(alt_cruise)
    atm_to = standard_atmosphere(alt_to)
    rho_cr = atm_cr["density_kgm3"]
    rho_to = atm_to["density_kgm3"]
    a_cr = atm_cr["sound_speed_ms"]

    v_cruise = max(float(getattr(spec, "speed_cruise_ms", 33.0) or 33.0), 8.0)
    mach_cr = v_cruise / max(a_cr, 1.0)
    q_cr = 0.5 * rho_cr * v_cruise * v_cruise
    v_max = max(float(getattr(spec, "speed_max_ms", v_cruise * 1.25) or v_cruise * 1.25), v_cruise)
    q_max = 0.5 * rho_cr * v_max * v_max

    priority = str(mission.get("objective_priority") or "balanced")
    if is_jet and priority == "balanced" and v_cruise >= 75.0:
        priority = "speed"

    # 1) 任务驱动展弦比、后掠角、梢根比与构型专属配平参数推荐（未显式锁定时生效）
    explicit_ar = getattr(spec, "aspect_ratio", None)
    max_ar = float(getattr(spec, "max_ar", 16.0) or 16.0)
    lifting_area_mult = float(profile.get("lifting_area_mult", 1.0))
    if explicit_ar:
        ar = max(3.5, min(float(explicit_ar), max(max_ar, float(explicit_ar))))
    else:
        if cfg == "flying_wing":
            ar = 7.5 if priority != "speed" else 5.8
        elif cfg == "tandem":
            ar = 8.5 if priority != "endurance" else 10.5
        elif cfg == "canard":
            ar = 8.5 if priority != "speed" else 6.5
        elif priority == "endurance":
            ar = 13.5 if alt_cruise >= 4000.0 else 11.5
        elif priority == "speed" or is_jet or mach_cr >= 0.35:
            ar = 6.2 if mach_cr >= 0.45 else 7.2
        elif priority == "stol":
            ar = 8.0
        elif priority == "payload":
            ar = 9.5
        else:
            ar = 9.0
        ar = min(ar, max_ar)

    # 后掠角推荐（高速马赫驱动 + 飞翼配平后掠 + 鸭翼适度后掠助重心后移）
    if cfg == "flying_wing":
        rec_sweep = 24.0 if mach_cr < 0.45 else 28.0
    elif mach_cr >= 0.55:
        rec_sweep = 18.0
    elif mach_cr >= 0.35:
        rec_sweep = 10.0
    elif priority == "speed" or v_cruise >= 80.0:
        rec_sweep = 8.0
    elif cfg == "canard":
        rec_sweep = 6.0
    else:
        rec_sweep = 0.0

    rec_taper = 0.45 if (priority == "speed" or cfg == "flying_wing") else (0.55 if priority == "endurance" else 0.60)
    rec_dihedral = 1.5 if cfg == "flying_wing" else (1.0 if priority == "speed" else 3.0)
    rec_twist = -4.0 if cfg == "flying_wing" else (-1.5 if cfg == "canard" else 0.0)

    # 2) 估算有效三维最大升力系数 CLmax_eff（结合翼型、雷诺数、马赫数与后掠）
    af_name = str(getattr(spec, "airfoil_root", "NACA4412") or "NACA4412")
    approx_area = max(weight_n / max(q_cr * 0.45, 50.0), 0.15) / lifting_area_mult
    approx_chord = max(0.15, math.sqrt(approx_area / ar))
    re_est = rho_cr * v_cruise * approx_chord / max(atm_cr["viscosity_pas"], 1e-12)
    af_2d = estimate_airfoil_2d_aero(af_name, reynolds=re_est, mach=mach_cr)
    clmax_eff = estimate_wing_clmax_3d(
        af_2d["cl_max_2d"], aspect_ratio=ar, sweep_deg=rec_sweep,
        taper_ratio=rec_taper, is_flying_wing=(cfg == "flying_wing"),
    ) * profile["clmax_factor"]
    if priority == "stol":
        # STOL 任务允许轻型襟翼增升余量（显式标注假设）
        clmax_to = min(1.85, clmax_eff * 1.20)
    else:
        clmax_to = clmax_eff

    # 3) 有效失速速度上限（优先显式 stall_speed_max_ms；否则结合任务类型与速度包线合理设定）
    explicit_stall = getattr(spec, "stall_speed_max_ms", None)
    stall_margin = float(getattr(spec, "stall_margin", 1.15) or 1.15)
    sources = getattr(spec, "sources", None) or {}
    if explicit_stall:
        v_stall_limit = float(explicit_stall)
        stall_source = "explicit_stall_speed_max"
    elif "speed_range" in sources or "speed_min_ms" in sources:
        v_stall_limit = float(getattr(spec, "speed_min_ms", 25.0)) / max(stall_margin, 1.05)
        stall_source = "derived_from_speed_min"
    else:
        # 仅给巡航速度时按任务类别合理确定失速上限（高速机不再锁死在 21.7 m/s！）
        if priority == "speed" or v_cruise >= 75.0:
            v_stall_limit = min(45.0, max(24.0, v_cruise * 0.38))
        elif priority == "stol":
            v_stall_limit = min(14.0, max(9.5, v_cruise * 0.48))
        else:
            v_stall_limit = max(11.0, min(26.0, v_cruise * 0.58))
        stall_source = "inferred_from_mission"

    # 4) 各阶段翼载约束计算（单位：N/m²）
    cd0 = profile["cd0_base"] * (0.90 if (is_jet or mach_cr >= 0.4) else 1.0)
    oswald = profile["oswald"]
    k_ind = 1.0 / max(math.pi * ar * oswald, 1e-6)
    ld_max_est = 1.0 / max(2.0 * math.sqrt(cd0 * k_ind), 1e-6)

    # 4a 失速翼载上限（在起降密度下评估，兼顾巡航海拔）
    rho_stall = rho_to if mission.get("takeoff_altitude_m") is not None else rho_cr
    ws_stall_max = 0.5 * rho_stall * (v_stall_limit ** 2) * clmax_to

    # 4b 巡航最优翼载（最小阻力点 CL_opt = sqrt(CD0/k)）与长航时最优翼载（CL_end = sqrt(3*CD0/k)）
    cl_opt_ld = math.sqrt(cd0 / k_ind)
    cl_opt_end = math.sqrt(3.0 * cd0 / k_ind)
    ws_opt_cruise = q_cr * min(cl_opt_ld, clmax_eff * 0.72)
    ws_opt_endurance = q_cr * min(cl_opt_end, clmax_eff * 0.78)

    # 4c 稳盘过载翼载上限
    bank_deg = float(mission.get("bank_angle_deg") or 0.0)
    ws_turn_max: float | None = None
    if bank_deg > 1.0:
        load_n = 1.0 / max(math.cos(math.radians(bank_deg)), 0.15)
        ws_turn_max = q_cr * (clmax_eff * 0.85) / load_n

    # 4d 起飞滑跑距离约束（给定合理典型推重比 T/W_to ≈ 0.35~0.50 反推允许最大翼载）
    s_to = mission.get("takeoff_distance_m")
    ws_takeoff_max: float | None = None
    if s_to and float(s_to) > 0:
        tw_ref = 0.45 if priority == "stol" else 0.35
        mu_roll = 0.04
        # S_g ≈ 1.21 * (W/S) / (g * rho_to * CL_to * (T/W - mu))
        ws_takeoff_max = float(s_to) * GRAVITY * rho_to * (clmax_to * 0.80) * max(tw_ref - mu_roll, 0.15) / 1.21

    # 4e 翼展硬上限对应的最小翼载（计入串列翼/鸭翼双升力面总升力面积；未锁 AR 时自动回调 AR 兼顾失速）
    upper_candidates = [("stall", ws_stall_max)]
    if ws_turn_max is not None:
        upper_candidates.append(("banked_turn", ws_turn_max))
    if ws_takeoff_max is not None:
        upper_candidates.append(("takeoff_roll", ws_takeoff_max))
    dominant_upper_name, ws_upper = min(upper_candidates, key=lambda x: x[1])

    max_span = getattr(spec, "max_span_m", None)
    ws_span_min = 0.0
    if max_span and float(max_span) > 0:
        s_wing_max = (float(max_span) ** 2) / ar
        s_total_max = s_wing_max * lifting_area_mult
        ws_span_min = weight_n / max(s_total_max, 1e-6)
        if not explicit_ar and ws_span_min > ws_upper:
            # 未显式锁定展弦比时，自动调低主翼 AR 以在翼展硬上限内腾出足够机翼面积满足失速/起飞
            s_total_needed = weight_n / max(ws_upper, 1e-6)
            s_wing_needed = s_total_needed / lifting_area_mult
            ar_adj = (float(max_span) ** 2) / max(s_wing_needed, 1e-6)
            ar_min_floor = 4.2 if cfg != "flying_wing" else 4.5
            if ar_adj < ar:
                ar = round(max(ar_min_floor, ar_adj), 3)
                k_ind = 1.0 / max(math.pi * ar * oswald, 1e-6)
                ld_max_est = 1.0 / max(2.0 * math.sqrt(cd0 * k_ind), 1e-6)
                cl_opt_ld = math.sqrt(cd0 / k_ind)
                cl_opt_end = math.sqrt(3.0 * cd0 / k_ind)
                ws_opt_cruise = q_cr * min(cl_opt_ld, clmax_eff * 0.72)
                ws_opt_endurance = q_cr * min(cl_opt_end, clmax_eff * 0.78)
                s_wing_max = (float(max_span) ** 2) / ar
                ws_span_min = weight_n / max(s_wing_max * lifting_area_mult, 1e-6)

    # 5) 合成可行翼载区间并按目标选点
    if priority == "endurance":
        ws_target = ws_opt_endurance
        target_reason = "最大化巡航/留空航时因子 CL^1.5/CD"
    elif priority == "speed":
        # 高速构型在失速允许内尽量逼近巡航最小阻力翼载（避免巡航 CL 过低导致阻大）
        ws_target = min(ws_opt_cruise, q_cr * 0.40)
        target_reason = "高速低阻设计点（巡航 CL≈0.25~0.40）"
    elif priority == "stol":
        ws_target = 0.82 * ws_upper
        target_reason = "短距起降安全裕度优先（低翼载）"
    else:
        ws_target = 0.55 * ws_opt_cruise + 0.45 * ws_upper
        target_reason = "巡航效率与低速安全均衡"

    # 限制在硬约束区间内
    ws_feasible = ws_span_min <= ws_upper * 1.02
    if ws_feasible:
        ws_chosen = max(ws_span_min, min(ws_target, ws_upper))
        dominant_constraint = (
            dominant_upper_name if abs(ws_chosen - ws_upper) / max(ws_upper, 1.0) < 0.03
            else ("max_span" if ws_span_min > 0 and abs(ws_chosen - ws_span_min) / max(ws_span_min, 1.0) < 0.03
                  else f"optimal_{priority}")
        )
    else:
        # 存在翼展与失速/起飞冲突：折中并显式报告不可行风险
        ws_chosen = ws_span_min
        dominant_constraint = f"CONFLICT(max_span vs {dominant_upper_name})"

    ws_chosen = max(25.0, min(ws_chosen, 3500.0))
    rec_total_area = weight_n / ws_chosen
    rec_area = rec_total_area / lifting_area_mult
    rec_span = math.sqrt(rec_area * ar)

    # 若未锁 AR 但触碰 max_span，可小幅回调 AR 保持面积满足失速，并重算 k_ind/ld_max_est
    if max_span and not explicit_ar and rec_span > float(max_span):
        ar_adj = (float(max_span) ** 2) / max(rec_area, 1e-6)
        if ar_adj >= 4.0:
            ar = round(ar_adj, 3)
            rec_span = float(max_span)
            k_ind = 1.0 / max(math.pi * ar * oswald, 1e-6)
            ld_max_est = 1.0 / max(2.0 * math.sqrt(cd0 * k_ind), 1e-6)

    # 6) 选定翼载下的各阶段推重比 T/W 与功重比 P/W 计算
    cl_cr = ws_chosen / max(q_cr, 1.0)
    cd_cr = cd0 + k_ind * (cl_cr ** 2)
    ld_cr_est = cl_cr / max(cd_cr, 1e-6)
    tw_cruise = cd_cr / max(cl_cr, 1e-4)
    tw_max_speed = (q_max * cd0) / ws_chosen + (k_ind / max(q_max, 1.0)) * ws_chosen
    roc = float(mission.get("climb_rate_ms") or (3.0 if not is_jet else 10.0))
    v_climb = max(v_stall_limit * 1.25, v_cruise * 0.72)
    tw_climb = roc / max(v_climb, 1.0) + 1.0 / max(ld_max_est, 1.0)
    tw_required = max(tw_cruise * 1.25, tw_max_speed, tw_climb)

    eta_p = _prop_efficiency(engine)
    p_cruise_w = weight_n * tw_cruise * v_cruise / max(eta_p, 0.3)
    p_max_w = max(
        weight_n * tw_climb * v_climb / max(eta_p, 0.3),
        weight_n * tw_max_speed * v_max / max(eta_p, 0.3),
    )

    # 7) 任务能量与质量分数闭合估算（尊重显式载荷，允许 0.0 kg 空载）
    raw_payload = getattr(spec, "payload_kg", None)
    payload_kg = float(raw_payload) if raw_payload is not None else (mtow * 0.15)
    struct_kg = mtow * profile["struct_mass_frac"]
    prop_sys_kg = mtow * (0.14 if is_jet else 0.10)
    avail_energy_mass_kg = max(0.0, mtow - payload_kg - struct_kg - prop_sys_kg)

    endurance_req_h = mission.get("endurance_h")
    range_req_km = mission.get("range_km")
    if range_req_km and not endurance_req_h:
        endurance_req_h = (float(range_req_km) * 1000.0) / max(v_cruise * 3600.0, 1.0)

    energy_closure: dict[str, Any] = {
        "payload_kg": round(payload_kg, 2),
        "structure_est_kg": round(struct_kg, 2),
        "propulsion_est_kg": round(prop_sys_kg, 2),
        "available_energy_mass_kg": round(avail_energy_mass_kg, 2),
        "cruise_power_elec_kw": round(p_cruise_w / 1000.0, 3),
        "peak_power_kw": round(p_max_w / 1000.0, 3),
        "tw_required": round(tw_required, 4),
    }
    if s_to and float(s_to) > 0:
        tw_ref_used = 0.45 if priority == "stol" else 0.35
        energy_closure["tw_takeoff_assumed"] = tw_ref_used
        energy_closure["tw_margin_ok"] = tw_required <= tw_ref_used * 1.25
    if engine == "electric":
        # 典型航空锂电可用比能 180 Wh/kg（含 85% 放电深度）
        spec_energy_wh_kg = 180.0
        est_endurance_h = (avail_energy_mass_kg * spec_energy_wh_kg) / max(p_cruise_w, 1.0)
        est_range_km = est_endurance_h * v_cruise * 3.6
        energy_closure["estimated_endurance_h"] = round(est_endurance_h, 2)
        energy_closure["estimated_range_km"] = round(est_range_km, 1)
        if endurance_req_h:
            req_bat_kg = (float(endurance_req_h) * p_cruise_w) / spec_energy_wh_kg
            energy_closure["required_energy_mass_kg"] = round(req_bat_kg, 2)
            energy_closure["energy_closure_ok"] = req_bat_kg <= avail_energy_mass_kg * 1.05
    else:
        # 喷气/涡桨/活塞 Breguet 续航近似（统一使用 _prop_efficiency(engine)）
        if is_jet:
            tsfc_mass = 2.5e-5  # kg/(N·s)
        else:
            bsfc_kg_ws = 0.28 / 3.6e6  # kg/(W·s)
            tsfc_mass = bsfc_kg_ws * max(v_cruise, 10.0) / max(eta_p, 0.3)
        w_end = max(mtow - avail_energy_mass_kg, mtow * 0.45)
        est_endurance_h = (ld_cr_est / (tsfc_mass * GRAVITY)) * math.log(mtow / w_end) / 3600.0
        est_range_km = est_endurance_h * v_cruise * 3.6
        energy_closure["estimated_endurance_h"] = round(est_endurance_h, 2)
        energy_closure["estimated_range_km"] = round(est_range_km, 1)
        if endurance_req_h:
            energy_closure["energy_closure_ok"] = est_endurance_h >= float(endurance_req_h) * 0.95

    airfoil_purpose = (
        "flying_wing" if cfg == "flying_wing"
        else ("high_speed" if (priority == "speed" or mach_cr >= 0.38)
              else ("low_re" if re_est < 180000.0
                    else ("endurance" if priority == "endurance" else "general")))
    )

    return {
        "ok": True,
        "configuration": cfg,
        "configuration_label": profile["label"],
        "objective_priority": priority,
        "feasible_ws_window": ws_feasible,
        "dominant_constraint": dominant_constraint,
        "design_point_rationale": target_reason,
        "atmosphere": {
            "cruise_altitude_m": alt_cruise,
            "cruise_rho_kgm3": round(rho_cr, 5),
            "cruise_mach": round(mach_cr, 4),
            "takeoff_altitude_m": alt_to,
            "takeoff_rho_kgm3": round(rho_to, 5),
        },
        "wing_loading_n_m2": {
            "chosen": round(ws_chosen, 2),
            "stall_max": round(ws_stall_max, 2),
            "takeoff_max": round(ws_takeoff_max, 2) if ws_takeoff_max is not None else None,
            "turn_max": round(ws_turn_max, 2) if ws_turn_max is not None else None,
            "span_min": round(ws_span_min, 2) if ws_span_min > 0 else None,
            "opt_cruise": round(ws_opt_cruise, 2),
            "opt_endurance": round(ws_opt_endurance, 2),
        },
        "recommended": {
            "wing_area_m2": round(rec_area, 4),
            "total_lifting_area_m2": round(rec_total_area, 4),
            "lifting_area_multiplier": round(lifting_area_mult, 3),
            "span_m": round(rec_span, 4),
            "aspect_ratio": round(ar, 3),
            "sweep_deg": round(rec_sweep, 2),
            "taper_ratio": round(rec_taper, 3),
            "dihedral_deg": round(rec_dihedral, 2),
            "twist_deg": round(rec_twist, 2),
            "winglet_recommended": (cfg == "flying_wing"),
            "canard_incidence_deg": 3.5 if cfg == "canard" else None,
            "tandem_decalage_deg": 1.3 if cfg == "tandem" else None,
            "cl_cruise_est": round(cl_cr, 4),
            "ld_cruise_est": round(ld_cr_est, 2),
            "ld_max_est": round(ld_max_est, 2),
            "clmax_effective": round(clmax_eff, 4),
            "v_stall_limit_ms": round(v_stall_limit, 2),
            "v_stall_est_ms": round(math.sqrt(2.0 * ws_chosen / max(rho_stall * clmax_to, 1e-6)), 2),
            "stall_limit_source": stall_source,
            "airfoil_purpose": airfoil_purpose,
        },
        "energy_closure": energy_closure,
    }


def compare_layouts(
    spec: Any,
    layouts: list[str] | None = None,
) -> dict[str, Any]:
    """在相同硬任务约束下对多种布局进行约束图级定量权衡对比，输出排序推荐。"""
    prefs = (getattr(spec, "requirement_set", None) or {}).get("aircraft_preferences") or {}
    excluded = set(prefs.get("excluded_configurations") or [])
    mission = _mission_dict(spec)
    if not layouts:
        layouts = list(mission.get("trade_study_layouts") or ["conventional", "vtail", "flying_wing", "canard", "tandem"])
    candidates = [c for c in layouts if c in _LAYOUT_PROFILES and c not in excluded]
    if not candidates:
        candidates = ["conventional", "vtail"]

    rows: list[dict[str, Any]] = []
    for cfg in candidates:
        env = analyze_mission_envelope(spec, configuration=cfg)
        rec = env["recommended"]
        ec = env["energy_closure"]
        prof = _LAYOUT_PROFILES[cfg]
        prio = env["objective_priority"]

        # 综合工程评分（可行性优先，其次按任务权重评估气动效率、航时、稳定成熟度与紧凑性）
        feas_bonus = 40.0 if env["feasible_ws_window"] else -40.0
        energy_ok = ec.get("energy_closure_ok")
        energy_bonus = 10.0 if energy_ok is True else (-15.0 if energy_ok is False else 0.0)
        if prio == "endurance":
            perf_score = 1.6 * rec["ld_cruise_est"] + 4.0 * min(ec.get("estimated_endurance_h", 0.0), 15.0) + 12.0 * prof["stability_maturity"]
        elif prio == "speed":
            perf_score = 2.0 * rec["ld_cruise_est"] + 15.0 * prof["compactness"] + 12.0 * prof["stability_maturity"]
        elif prio == "stol":
            perf_score = 1.2 * rec["ld_cruise_est"] + 25.0 * prof["clmax_factor"] + 18.0 * prof["stability_maturity"]
        else:
            perf_score = 1.6 * rec["ld_cruise_est"] + 18.0 * prof["stability_maturity"] + 10.0 * prof["compactness"]

        total_score = round(feas_bonus + energy_bonus + perf_score, 1)
        rows.append({
            "configuration": cfg,
            "label": prof["label"],
            "feasible": env["feasible_ws_window"],
            "score": total_score,
            "wing_area_m2": rec["wing_area_m2"],
            "span_m": rec["span_m"],
            "aspect_ratio": rec["aspect_ratio"],
            "sweep_deg": rec["sweep_deg"],
            "cl_cruise_est": rec["cl_cruise_est"],
            "ld_cruise_est": rec["ld_cruise_est"],
            "v_stall_est_ms": rec["v_stall_est_ms"],
            "estimated_endurance_h": ec.get("estimated_endurance_h"),
            "energy_closure_ok": energy_ok,
            "dominant_constraint": env["dominant_constraint"],
            "control_complexity": prof["control_complexity"],
        })

    rows.sort(key=lambda r: (1 if r["feasible"] else 0, r["score"]), reverse=True)
    best = rows[0]
    effective_prio = analyze_mission_envelope(spec, configuration=best["configuration"])["objective_priority"]
    return {
        "ok": True,
        "objective_priority": effective_prio,
        "recommended_layout": best["configuration"],
        "recommended_label": best["label"],
        "recommendation_reason": (
            f"在相同硬约束下，{best['label']} 综合得分最高（{best['score']}），"
            f"预估巡航 L/D={best['ld_cruise_est']}、失速 {best['v_stall_est_ms']} m/s、"
            f"主导约束为 {best['dominant_constraint']}；{best['control_complexity']}。"
        ),
        "comparison": rows,
    }


__all__ = ["analyze_mission_envelope", "compare_layouts"]
