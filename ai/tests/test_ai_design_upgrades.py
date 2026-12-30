# -*- coding: utf-8 -*-
"""AI 辅助设计 M1/M2/M3 升级专项单元测试与回归验证。

覆盖：
1. MissionSpec v3（25 项自然语言航空工况：全单位归一化、否定语义、V 尾/主翼分域、多阶段任务、相对修改）；
2. Phase-0 LLM 结构化语义抽取与合并校验；
3. 任务驱动约束图（W/S - P/W）与跨构型权衡分化；
4. 粘性失速/部件阻力修正与 Re/Ma 敏感翼型选择；
5. 稳定性导数刚体重心平移、V 尾 cos²/sin² 投影、螺旋判据、过稳识别与硬约束契约；
6. tools 压缩修复与 4 项新增工程工具；
7. agent 的 task=modify 父设计继承、无效工具 JSON 错误回传、几何变更后陈旧指标自动重算；
8. GA 的 Deb 可行性优先、物理凸性极曲线防爆炸、RBF 代理预筛与帕累托前沿；
9. Word 报告严谨结论门控与新增表格。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from ai_design.aero_corrections import (
    compute_aero_corrections,
    estimate_airfoil_2d_aero,
    estimate_component_cd0,
    estimate_wing_clmax_3d,
)
from ai_design.agent import DesignAgent
from ai_design.airfoils import shortlist as shortlist_airfoils
from ai_design.config import AIConfig
from ai_design.contracts import (
    ConstraintResult,
    EvidenceRef,
    FEAS_INFEASIBLE,
    FEAS_UNKNOWN,
    REC_DIAGNOSTIC,
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_UNKNOWN,
    aggregate_constraints,
)
from ai_design.criteria import evaluate_design
from ai_design.designer import (
    DesignSpec,
    Designer,
    apply_modification_ops,
    parse_requirements,
    size_aircraft,
)
from ai_design.ga_optimizer import GAOptimizer, _fit_polar_rows
from ai_design.logging_util import Logger
from ai_design.mission_sizing import analyze_mission_envelope, compare_layouts
from ai_design.report import generate_report
from ai_design.requirements import (
    merge_llm_mission_extraction,
    parse_requirement_set,
)
from ai_design.stability_guard import adjustment_plan, assess_static_stability
from ai_design.tools import TOOL_NAMES, ToolExecutor
from ai_design.vsp_bridge import VSPBridge, standard_atmosphere

AI_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = AI_ROOT / "templates" / "design_report_template.docx"


# --------------------------------------------------------------------------- #
# 1. MissionSpec v3：25 项自然语言工况基准回归
# --------------------------------------------------------------------------- #
def test_nl_benchmark_25_cases_complete_accuracy():
    llm_example = json.loads(
        (AI_ROOT / "examples" / "llm_config.example.json").read_text(encoding="utf-8")
    )
    cases = [
        ("T-U1", "巡航速度 108 km/h，速度范围 72~162 公里/小时，海拔 3.5 km，最大起飞重量 40 公斤",
         {"speed_cruise_ms": 30.0, "speed_min_ms": 20.0, "speed_max_ms": 45.0, "altitude_m": 3500.0, "mtow_kg": 40.0}),
        ("T-U2", "海拔 5 KM，翼展不超过 3200 mm，巡航速度 0.45 Ma，失速速度不超过 35 kt，MTOW 150 kg",
         {"altitude_m": 5000.0, "max_span_m": 3.2, "speed_cruise_ms": 144.2, "stall_speed_max_ms": 18.0, "mtow_kg": 150.0}),
        ("T-U3", "海平面起降（海拔 0 m），速度 18～35 米/秒，起飞重量 12 kg，有效载荷 2.5 kg",
         {"altitude_m": 0.0, "speed_min_ms": 18.0, "speed_max_ms": 35.0, "mtow_kg": 12.0, "payload_kg": 2.5}),
        ("T-U4", "高空长航时太阳能无人机，工作高度 18 km，巡航速度 22 m/s，翼展不超过 16 m，MTOW 35 kg，展弦比 22",
         {"altitude_m": 18000.0, "speed_cruise_ms": 22.0, "max_span_m": 16.0, "mtow_kg": 35.0, "aspect_ratio": 22.0}),
        ("T-U5", "携带 8 kg 光电吊舱和 12 kg 电池，最大起飞重量 65 kg，巡航 30 m/s，高度 2500 m",
         {"mtow_kg": 65.0, "payload_kg": 8.0, "speed_cruise_ms": 30.0, "altitude_m": 2500.0}),
        ("T-U6", "Design a 45 kg electric UAV cruising at 32 m/s at 1500 m altitude, stall speed <= 14 m/s, wingspan <= 4.2 m, AR 11, static margin 12%, Clark Y airfoil.",
         {"mtow_kg": 45.0, "speed_cruise_ms": 32.0, "altitude_m": 1500.0, "stall_speed_max_ms": 14.0,
          "max_span_m": 4.2, "aspect_ratio": 11.0, "static_margin": 0.12, "airfoil_root": "Clark Y"}),
        ("T-D1", llm_example["prompt"],
         {"configuration": "vtail", "engine": "EJ115", "mtow_kg": 200.0, "altitude_m": 5000.0,
          "speed_min_ms": 30.0, "speed_max_ms": 110.0, "tail_dihedral_deg": 45.0, "dihedral_deg": 2.0,
          "airfoil_root": "NACA4415", "airfoil_locked": True}),
        ("T-D2", "机翼后掠角 -8 度，机翼上反角 -2 度，V 尾上反角 42 度，MTOW 30 kg，海拔 1000 m，巡航 26 m/s",
         {"configuration": "vtail", "sweep_deg": -8.0, "dihedral_deg": -2.0, "tail_dihedral_deg": 42.0,
          "mtow_kg": 30.0, "altitude_m": 1000.0}),
        ("T-D3", "最大起飞重量 25 kg，海拔 1000 m，巡航速度 28 m/s，最低任务速度 20 m/s，失速速度不超过 13 m/s",
         {"mtow_kg": 25.0, "altitude_m": 1000.0, "speed_cruise_ms": 28.0,
          "min_operating_speed_ms": 20.0, "stall_speed_max_ms": 13.0}),
        ("T-D4", "电动无人机，MTOW 20 kg，巡航 25 m/s，海拔 500 m，指定使用小写 naca2412 翼型",
         {"airfoil_root": "NACA2412", "airfoil_locked": True}),
        ("T-D5", "常规电动无人机，MTOW 30 kg，海拔 1000 m，巡航 28 m/s，翼展不超过 4.2 m，机翼面积 1.6 m²，展弦比 9~11",
         {"max_span_m": 4.2, "wing_area_m2": 1.6, "aspect_ratio_in": (9.0, 11.0), "expect_no_conflict": True}),
        ("T-M1", "电动侦察无人机，MTOW 40 kg，载荷 5 kg，海拔 2000 m，巡航 30 m/s，要求续航 6 小时、航程 600 km",
         {"mtow_kg": 40.0, "payload_kg": 5.0, "altitude_m": 2000.0, "speed_cruise_ms": 30.0,
          "mission": {"endurance_h": 6.0, "range_km": 600.0}}),
        ("T-M2", "MTOW 55 kg，巡航高度 3000 m，实用升限 6000 m，海平面爬升率不小于 4 m/s，巡航速度 35 m/s",
         {"mtow_kg": 55.0, "altitude_m": 3000.0, "speed_cruise_ms": 35.0,
          "mission": {"ceiling_m": 6000.0, "climb_rate_ms": 4.0}}),
        ("T-M3", "跑道起飞滑跑距离不超过 80 m，失速速度不超过 14 m/s，海平面起飞，巡航高度 2000 m，速度 25~50 m/s，MTOW 60 kg",
         {"mtow_kg": 60.0, "altitude_m": 2000.0, "stall_speed_max_ms": 14.0,
          "speed_min_ms": 25.0, "speed_max_ms": 50.0,
          "mission": {"takeoff_distance_m": 80.0, "takeoff_altitude_m": 0.0}}),
        ("T-M4", "要求 30° 坡度稳盘，抗 12 m/s 侧风，最大俯冲速度 65 m/s，巡航 32 m/s，海拔 1500 m，MTOW 30 kg",
         {"mtow_kg": 30.0, "altitude_m": 1500.0, "speed_cruise_ms": 32.0,
          "mission": {"bank_angle_deg": 30.0, "crosswind_ms": 12.0, "v_dive_ms": 65.0}}),
        ("T-M5", "设计一架 20 kg 级电动侦察无人机，巡航 28 m/s，海拔 1000 m，续航优先，请比较常规布局和飞翼布局并推荐最优构型",
         {"mtow_kg": 20.0, "speed_cruise_ms": 28.0, "altitude_m": 1000.0,
          "mission_keys": ["trade_study_layouts", "objective_priority"]}),
        ("T-L1", "不要飞翼，采用常规布局，非电动，使用涡桨发动机，MTOW 80 kg，海拔 4000 m，巡航 55 m/s",
         {"configuration": "conventional", "engine": "turboprop", "mtow_kg": 80.0, "altitude_m": 4000.0, "speed_cruise_ms": 55.0}),
        ("T-L2", "双尾撑双垂尾平尾布局，MTOW 60 kg，海拔 3000 m，巡航 35 m/s，载荷 10 kg",
         {"configuration": "conventional", "twin_vtail": True, "mtow_kg": 60.0, "altitude_m": 3000.0,
          "speed_cruise_ms": 35.0, "payload_kg": 10.0}),
        ("T-L3", "鸭翼布局高速无人机，MTOW 50 kg，巡航 80 m/s，海拔 5000 m，翼型采用 SD7062",
         {"configuration": "canard", "mtow_kg": 50.0, "speed_cruise_ms": 80.0, "altitude_m": 5000.0,
          "airfoil_root": "SD7062", "airfoil_locked": True}),
        ("T-L4", "常规电动无人机，MTOW 30 kg，海拔 1000 m，翼展不超过 3.0 m，机翼面积 2.5 m²，展弦比 10",
         {"expect_conflict": True}),
        ("T-L5", "使用 NACA 23012 翼型，静稳定裕度 0.08，机翼梢根比 0.45，MTOW 35 kg，海拔 1200 m，巡航 30 m/s",
         {"airfoil_root": "NACA23012", "airfoil_locked": True, "static_margin": 0.08, "taper_ratio": 0.45}),
        ("T-I1", "保持其他参数不变，把机翼展弦比增加 15%，翼展缩小到 3.8 m，平尾面积增大 20%",
         {"max_span_m": 3.8, "mod_ops": [("wing.aspect_ratio", 15.0), ("htail.area_m2", 20.0)]}),
        ("T-I2", "机身缩短 10%，机身直径减小到 0.20 m，机翼上反角改为 3 度",
         {"fuselage_length_scale": 0.90, "fuselage_diameter_m": 0.20, "dihedral_deg": 3.0}),
        ("T-I3", "巡航速度提高到 42 m/s，失速速度降低到 15 m/s 以下，其他保持当前方案",
         {"speed_cruise_ms": 42.0, "stall_speed_max_ms": 15.0}),
        ("T-I4", "前缘后掠角设为 12 度，梢根比改为 0.5，垂尾面积放大 15%",
         {"sweep_deg": 12.0, "taper_ratio": 0.5, "mod_ops": [("vtail.area_m2", 15.0)]}),
    ]

    for cid, prompt, expected in cases:
        spec = parse_requirements(prompt)
        req = parse_requirement_set(prompt)
        for key, exp in expected.items():
            if key == "expect_no_conflict":
                assert not req.conflicts, f"{cid}: unexpected conflict {req.conflicts}"
            elif key == "expect_conflict":
                assert req.conflicts, f"{cid}: expected geometry conflict"
            elif key == "aspect_ratio_in":
                assert spec.aspect_ratio is not None and exp[0] <= spec.aspect_ratio <= exp[1], (
                    f"{cid}: aspect_ratio={spec.aspect_ratio} not in {exp}"
                )
            elif key == "mission":
                for mk, mv in exp.items():
                    av = req.mission_profile.get(mk)
                    assert av is not None and abs(float(av) - mv) <= max(0.02 * abs(mv), 0.1), (
                        f"{cid}: mission.{mk} expected {mv}, got {av}"
                    )
            elif key == "mission_keys":
                for mk in exp:
                    assert req.mission_profile.get(mk), f"{cid}: missing mission.{mk}"
            elif key == "mod_ops":
                for tgt, delta in exp:
                    hits = [
                        op for op in req.modification_ops
                        if op.get("target") == tgt and abs(float(op.get("delta", 0)) - delta) < 1e-6
                    ]
                    assert hits, f"{cid}: missing mod_op ({tgt}, {delta}) in {req.modification_ops}"
            else:
                actual = getattr(spec, key, None)
                if isinstance(exp, float):
                    assert actual is not None and abs(float(actual) - exp) <= max(0.02 * abs(exp), 0.15), (
                        f"{cid}.{key}: expected {exp}, got {actual}"
                    )
                elif isinstance(exp, str):
                    assert str(actual or "").strip().lower() == exp.strip().lower(), (
                        f"{cid}.{key}: expected {exp!r}, got {actual!r}"
                    )
                else:
                    assert actual == exp, f"{cid}.{key}: expected {exp!r}, got {actual!r}"


def test_phase0_merge_llm_extraction():
    req = parse_requirement_set("做个巡逻小飞机，续航至少 5 小时，不要飞翼")
    notes = merge_llm_mission_extraction(req, {
        "mtow_kg": 35.0,
        "altitude_m": 2500.0,
        "speed_cruise_ms": 28.0,
        "stall_speed_max_ms": 13.5,
        "configuration": "vtail",
        "excluded_configurations": ["flying_wing"],
        "engine": "electric",
        "mission_profile": {"endurance_h": 5.0, "takeoff_distance_m": 75.0},
    })
    assert notes
    assert req.get("mtow").value_si == 35.0
    assert req.get("altitude").value_si == 2500.0
    assert req.get("cruise_speed").value_si == 28.0
    assert req.get("stall_speed_max").value_si == 13.5
    assert req.aircraft_preferences["configuration"] == "vtail"
    assert req.mission_profile["takeoff_distance_m"] == 75.0


# --------------------------------------------------------------------------- #
# 2. 18 km 平流层 ISA、任务约束图分化、跨构型权衡与粘性气动修正
# --------------------------------------------------------------------------- #
def test_standard_atmosphere_stratosphere_18km():
    atm = standard_atmosphere(18000.0)
    assert atm["temperature_k"] == pytest.approx(216.65, abs=0.2)
    assert atm["density_kgm3"] == pytest.approx(0.1216, rel=0.02)
    assert atm["sound_speed_ms"] == pytest.approx(295.07, abs=0.5)
    assert 1.35e-5 <= atm["viscosity_pas"] <= 1.50e-5


def test_mission_sizing_differentiates_endurance_vs_highspeed_vs_stol():
    s_end = parse_requirements("设计一架 50 kg 级电动长航时侦察无人机，海拔 2000 m，巡航速度 28 m/s，续航 8 小时")
    s_jet = parse_requirements("设计一架 50 kg 级高速涡喷靶机，海拔 2000 m，巡航速度 150 m/s，高速冲刺优先")
    s_stol = parse_requirements("设计一架 50 kg 级短距起降货运无人机，海拔 2000 m，巡航速度 32 m/s，失速速度不超过 11 m/s，起飞滑跑不超过 60 m")

    g_end = size_aircraft(s_end)
    g_jet = size_aircraft(s_jet)
    g_stol = size_aircraft(s_stol)

    # 长航时大展弦比 > STOL > 高速靶机
    assert g_end["sizing"]["aspect_ratio"] > g_stol["sizing"]["aspect_ratio"] > g_jet["sizing"]["aspect_ratio"]
    # STOL 机翼面积显著大于长航时与高速靶机
    assert g_stol["sizing"]["area_m2"] > g_end["sizing"]["area_m2"] > g_jet["sizing"]["area_m2"]
    # 高速靶机自动带后掠角
    assert g_jet["wing"]["sweep_deg"] > 5.0
    assert g_end["wing"]["sweep_deg"] == 0.0
    # 能量闭合结构完整
    env_end = analyze_mission_envelope(s_end)
    assert env_end["energy_closure"]["estimated_endurance_h"] > 0


def test_compare_layouts_respects_exclusions_and_ranks():
    spec = parse_requirements("设计一架 30 kg 级电动侦察无人机，巡航 28 m/s，海拔 1000 m，不要鸭翼，请比较常规、V 尾与飞翼布局")
    cmp_res = compare_layouts(spec)
    assert cmp_res["ok"] is True
    cfgs = [r["configuration"] for r in cmp_res["comparison"]]
    assert "canard" not in cfgs
    assert len(cfgs) >= 2
    assert cmp_res["recommended_layout"] == cfgs[0]


def test_airfoil_selection_sensitive_to_re_and_mach():
    lo = shortlist_airfoils(purpose="general", reynolds=80000.0, mach=0.05, count=5)
    hi = shortlist_airfoils(purpose="general", reynolds=2_500_000.0, mach=0.65, count=5)
    assert lo["candidates"][0]["name"] != hi["candidates"][0]["name"]


def test_viscous_aero_corrections_and_buildup():
    spec = parse_requirements("设计一架 120 kg 级 V 尾高速无人机，海拔 8000 m，巡航 180 m/s，EJ115 涡喷发动机")
    geom = size_aircraft(spec)
    atm = standard_atmosphere(8000.0)
    flow = {
        "velocity_ms": 180.0,
        "altitude_m": 8000.0,
        "density_kgm3": atm["density_kgm3"],
        "viscosity_pas": atm["viscosity_pas"],
        "mach": 180.0 / atm["sound_speed_ms"],
    }
    af2d = estimate_airfoil_2d_aero("NACA4412", reynolds=1.5e6, mach=0.58)
    assert 0.8 <= af2d["cl_max_2d"] <= 1.8
    cl3d = estimate_wing_clmax_3d(af2d["cl_max_2d"], aspect_ratio=7.0, sweep_deg=18.0)
    assert cl3d < af2d["cl_max_2d"]
    cd0 = estimate_component_cd0(geom, flow)
    assert cd0["compressibility_warning"] is True
    assert 0.008 < cd0["cd0_total"] < 0.10
    corr = compute_aero_corrections(spec, geom, flow, {"cl_max_in_scan": 1.65, "cl_max_at_scan_boundary": True})
    assert corr["cl_max_effective"] < 1.65
    assert corr["warnings"]


# --------------------------------------------------------------------------- #
# 3. 刚体导数重心平移、criteria / stability_guard / contracts
# --------------------------------------------------------------------------- #
def test_shift_stability_derivatives_exact_rigid_body():
    derivs = {
        "cl_alpha_per_rad": 5.0,
        "cm_alpha_per_rad": -1.0,
        "cl_q": 6.0,
        "cm_q": -12.0,
        "cy_beta_per_rad": -0.30,
        "cn_beta_per_rad": 0.10,
        "cn_r": -0.12,
    }
    # 将重心后移 Δx = +0.10 * cref（SM 从 20% 降为 10%）
    shifted = VSPBridge.shift_stability_derivatives(
        derivs, xcg_old_m=0.80, xcg_new_m=0.85, cref_m=0.50, bref_m=4.0
    )
    assert shifted["cm_alpha_per_rad"] == pytest.approx(-0.50, abs=1e-6)
    assert shifted["sm_from_derivatives"] == pytest.approx(0.10, abs=1e-6)
    assert shifted["cl_q"] == pytest.approx(6.0 - 2.0 * 5.0 * 0.10, abs=1e-6)
    assert shifted["cn_beta_per_rad"] == pytest.approx(0.10 + (-0.30) * (0.05 / 4.0), abs=1e-6)


def test_criteria_vtail_projection_spiral_and_unstable_trim():
    spec = parse_requirements("设计一架 50 kg V 尾无人机，海拔 1000 m，巡航 35 m/s，V 尾上反角 40 度，失速速度不超过 10 m/s")
    geom = size_aircraft(spec)
    metrics = {
        "design": {"static_margin": 0.10},
        "flow": {"velocity_ms": 35.0, "density_kgm3": 1.11},
        "cruise": {"cl_cruise": 0.45, "cd_cruise": 0.03},
        "aero": {"cl_max_in_scan": 1.8},
        "aero_corrections": {"cl_max_effective": 1.10},
        "stability": {
            "static_margin": -0.05,
            "derivatives": {
                "cl_alpha_per_rad": 4.5,
                "cm_alpha_per_rad": +0.20,  # 纵向静不稳定
                "cl_q": 5.0,
                "cm_q": -6.0,
                "cl_beta_per_rad": -0.08,
                "cy_beta_per_rad": -0.20,
                "cn_beta_per_rad": 0.06,
                "cn_r": -0.10,
                "cl_r": 0.08,
                "cl_p": -0.50,
            },
        },
    }
    res = evaluate_design(spec, geom, metrics)
    checks = {c["id"]: c for c in res["checks"]}
    # V 尾应同时产出投影后的 Vh 和 Vv
    assert "vtail_h" in checks and "vtail_v" in checks
    assert checks["vtail_v"]["value"] < 0.08  # 不再因未乘 sin² 虚高 2.4 倍
    # CMα > 0 绝不能通过 pitch_trim
    assert checks["pitch_trim"]["status"] != "pass"
    # 螺旋判据使用 Clβ·Cnr - Cnβ·Clr = (-0.08)*(-0.10) - 0.06*0.08 = +0.0032 > 0
    assert res["flying_qualities"]["dynamic"]["spiral"] == "稳定"
    assert res["flying_qualities"]["dynamic"]["spiral_index"] > 0


def test_stability_guard_overstable_and_unknown_do_not_blindly_enlarge():
    spec = DesignSpec(configuration="conventional", tail_volume_h=0.60, tail_volume_v=0.04)
    # 过稳 SM=45% 应判定 fail 并缩小平尾容量
    over_assess = assess_static_stability({
        "design": {"static_margin": 0.10},
        "stability": {"static_margin": 0.45, "derivatives": {"cm_alpha_per_rad": -2.0, "cn_beta_per_rad": 0.08}},
    })
    assert over_assess["pitch"]["status"] == "fail"
    assert over_assess["pitch"]["overstable"] is True
    plan_over = adjustment_plan(spec, over_assess)
    assert plan_over["changes"]["tail_volume_h"] < spec.tail_volume_h

    # unknown（缺少导数）不应盲改几何
    unk_assess = assess_static_stability({"design": {"static_margin": 0.10}, "stability": {}})
    assert unk_assess["unknown"] is True
    plan_unk = adjustment_plan(spec, unk_assess)
    assert plan_unk["changes"] == {}


def test_contracts_vacuous_truth_and_soft_unknown_fixed():
    # 仅有一条 unknown 软约束且无硬约束时，不得返回 model_feasible
    res = aggregate_constraints([
        ConstraintResult(constraint_id="soft1", quantity="advisory", status=STATUS_UNKNOWN, hard=False),
    ])
    assert res["feasibility_status"] == FEAS_UNKNOWN
    assert res["recommendation_status"] == REC_DIAGNOSTIC

    # 显式证据无效时强制降级诊断态
    res_inv = aggregate_constraints(
        [ConstraintResult(constraint_id="h1", quantity="span", status=STATUS_PASS, hard=True,
                          evidence=[EvidenceRef(metric_id="span", run_id="r1")])],
        evidence_status="invalid",
    )
    assert res_inv["feasibility_status"] == FEAS_UNKNOWN
    assert res_inv["recommendation_status"] == REC_DIAGNOSTIC


# --------------------------------------------------------------------------- #
# 4. Tools、Phase-0、task=modify、陈旧指标与 GA 升级
# --------------------------------------------------------------------------- #
def test_tools_new_capabilities_and_rules_compaction(tmp_path):
    for tool_name in (
        "openvsp_analyze_mission_envelope",
        "openvsp_compare_layouts",
        "openvsp_diagnose_design",
        "openvsp_run_ga_optimize",
    ):
        assert tool_name in TOOL_NAMES

    cfg = AIConfig(prompt="设计一架 40 kg 电动长航时无人机，海拔 2000 m，巡航 28 m/s，续航 6 小时",
                   output_dir=str(tmp_path / "out"), mode="offline", template=str(TEMPLATE))
    cfg._finalize()
    logger = Logger(log_file=tmp_path / "t.log", echo=False)
    designer = Designer(cfg, logger)
    executor = ToolExecutor(designer, logger, max_result_chars=1500)

    # list_design_rules 被压缩时必须保留 rules 摘要，不能变成空壳
    rules_raw = executor.execute("openvsp_list_design_rules", {})
    compacted = executor.compact_result(rules_raw)
    assert compacted["ok"] is True
    assert compacted.get("rules") and len(compacted["rules"]) >= 5

    # 新工具 analyze_mission_envelope 和 compare_layouts
    env = executor.execute("openvsp_analyze_mission_envelope", {})
    assert env["ok"] is True and env["recommended"]["wing_area_m2"] > 0
    cmp_res = executor.execute("openvsp_compare_layouts", {"layouts": ["conventional", "vtail"]})
    assert cmp_res["ok"] is True and len(cmp_res["comparison"]) == 2


def test_task_modify_hydrates_parent_and_applies_relative_ops(tmp_path):
    parent_res_path = tmp_path / "parent_result.json"
    parent_res_path.write_text(json.dumps({
        "ok": True,
        "metrics": {
            "design": {
                "mtow_kg": 40.0,
                "altitude_m": 2000.0,
                "speed_cruise_ms": 30.0,
                "speed_min_ms": 20.0,
                "speed_max_ms": 45.0,
                "configuration": "conventional",
                "engine": "electric",
                "wing_area_m2": 2.0,
                "aspect_ratio": 10.0,
                "fuselage_length_m": 3.0,
                "fuselage_diameter_m": 0.25,
                "tail_scale_h": 1.0,
                "tail_scale_v": 1.0,
            }
        }
    }, ensure_ascii=False), encoding="utf-8")

    cfg = AIConfig(
        task="modify",
        parent_result=str(parent_res_path),
        prompt="保持其他参数不变，把机翼展弦比增加 15%，机身缩短 10%，平尾面积增大 20%",
        output_dir=str(tmp_path / "mod_out"),
        mode="offline",
        template=str(TEMPLATE),
    )
    cfg._finalize()
    logger = Logger(log_file=tmp_path / "mod.log", echo=False)
    designer = Designer(cfg, logger)
    spec = designer.parse_requirements()

    # 未改动的参数来自 parent_result，相对增量作用在父值之上
    assert spec.mtow_kg == pytest.approx(40.0)
    assert spec.wing_area_m2 == pytest.approx(2.0)
    assert spec.aspect_ratio == pytest.approx(11.5, rel=1e-2)
    assert spec.fuselage_length_scale == pytest.approx(0.90, rel=1e-3)
    assert spec.tail_scale_h == pytest.approx(1.20, rel=1e-3)


def test_agent_phase0_and_invalid_tool_json_error_feedback(tmp_path):
    cfg = AIConfig(
        provider="deepseek", base_url="https://api.deepseek.com", api_key="sk-fake",
        model="deepseek-chat", mode="auto", max_iterations=3,
        prompt="做个巡逻小飞机，续航至少 5 小时",
        output_dir=str(tmp_path / "out"), template=str(TEMPLATE),
        design={"phase0_extract": True},
    )
    cfg._finalize()
    logger = Logger(log_file=tmp_path / "a.log", echo=False)
    import sys
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    from test_agent import FakeDesigner
    designer = FakeDesigner(cfg, logger)
    # 使用真实 DesignSpec 以便验证 Phase-0 抽取结果真正写入 designer.spec
    designer.parse_requirements = lambda prompt=None: setattr(designer, "spec", parse_requirements(prompt or cfg.prompt)) or designer.spec

    call_idx = {"n": 0}
    seen_tool_msgs: list[dict] = []

    def fake_chat(base_url, api_key, model, messages, tools=None, **kwargs):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            # Phase-0 extraction reply
            return {"content": '```json\n{"mtow_kg": 38, "altitude_m": 1800, "speed_cruise_ms": 27}\n```', "tool_calls": []}
        if call_idx["n"] == 2:
            # 返回非法工具参数 JSON
            return {"content": "", "tool_calls": [
                {"id": "bad1", "name": "openvsp_build_aircraft", "arguments": None,
                 "arguments_raw": "{bad json", "arguments_error": "Expecting property name"}
            ]}
        for m in messages:
            if m.get("role") == "tool":
                seen_tool_msgs.append(m)
        return {"content": "收到错误并完成。", "tool_calls": []}

    agent = DesignAgent(cfg, logger=logger, designer=designer, provider_chat=fake_chat)
    res = agent.run()
    assert res["ok"] is True
    assert call_idx["n"] == 3
    assert designer.spec.mtow_kg == pytest.approx(38.0)
    assert designer.spec.altitude_m == pytest.approx(1800.0)
    assert designer.spec.speed_cruise_ms == pytest.approx(27.0)
    assert seen_tool_msgs and "JSON 非法" in seen_tool_msgs[0]["content"]


def test_ga_convex_polar_deb_ranking_rbf_and_pareto(tmp_path):
    # 1) 非凸异常 polar 拟合绝不能产出 CD=1e-4 / L/D=5000 假象
    bad_rows = [
        {"AoA": 0.0, "CLtot": 0.2, "CDtot": 0.025, "Beta": 0.0},
        {"AoA": 2.0, "CLtot": 0.4, "CDtot": 0.030, "Beta": 0.0},
        {"AoA": 4.0, "CLtot": 0.6, "CDtot": 0.028, "Beta": 0.0},  # 向下弯曲非凸
    ]
    fitted = _fit_polar_rows(bad_rows)
    assert fitted["ok"] is True
    assert fitted["convex_quadratic"] is False
    assert fitted["cd_at"](1.2) >= 0.020

    # 2) Deb 可行性优先：低 L/D 可行解 优于 高 L/D 违规解
    cfg = AIConfig(
        prompt="设计一架 50 kg 电动无人机，海拔 2000 m，巡航 33 m/s，翼展不超过 4.2 m",
        output_dir=str(tmp_path / "ga"), mode="offline", task="ga", template=str(TEMPLATE),
        ga={"population": 6, "generations": 3, "max_evaluations": 18, "objective": "max_ld"},
    )
    cfg._finalize()
    spec = parse_requirements(cfg.prompt)
    logger = Logger(log_file=tmp_path / "ga.log", echo=False)

    def eval_fn(genome, index, eval_dir):
        area = float(genome["wing_area_m2"])
        ar = float(genome["aspect_ratio"])
        span = math.sqrt(area * ar)
        ld = 20.0 + 1.5 * ar
        return {
            "ok": True, "index": index, "genome": dict(genome),
            "area_m2": round(area, 4), "aspect_ratio": round(ar, 3), "span_m": round(span, 4),
            "mac_m": 0.45, "xcg_initial_m": 0.85, "x_wing_le_m": 0.75,
            "root_chord_m": 0.55, "fuselage_length_m": 2.8,
            "cl_cruise": 0.50, "cd_cruise": 0.50 / ld, "cruise_ld": round(ld, 3),
            "clmax": 1.3, "sm": 0.10, "elapsed_s": 0.01,
        }

    opt = GAOptimizer(cfg, spec, bridge=None, logger=logger, output_dir=tmp_path / "ga", evaluator=eval_fn)
    feas = opt._score({"ok": True, "cruise_ld": 22.0, "cl_cruise": 0.5, "span_m": 4.0, "sm": 0.10,
                       "mac_m": 0.45, "xcg_initial_m": 0.85, "x_wing_le_m": 0.75, "root_chord_m": 0.55, "fuselage_length_m": 2.8})
    infeas = opt._score({"ok": True, "cruise_ld": 60.0, "cl_cruise": 0.5, "span_m": 5.5, "sm": 0.10,
                         "mac_m": 0.45, "xcg_initial_m": 0.85, "x_wing_le_m": 0.75, "root_chord_m": 0.55, "fuselage_length_m": 2.8})
    assert feas["feasible"] is True and infeas["feasible"] is False
    assert opt._rank_key(feas) > opt._rank_key(infeas)

    ga_res = opt.optimize()
    assert ga_res["ok"] is True
    assert ga_res["pareto_front"]
    assert ga_res["best"]["feasible"] is True


def test_report_gates_conclusion_when_infeasible(tmp_path):
    from docx import Document

    metrics = {
        "design": {"name": "不可行验证机", "mtow_kg": 50.0, "configuration": "conventional", "configuration_label": "常规尾翼布局"},
        "geometry": {"wing": {"span_m": 5.0}, "sizing": {"area_m2": 2.0, "aspect_ratio": 12.5}},
        "aero": {"ld_max": 22.0},
        "design_decision": {
            "task_status": "completed",
            "feasibility_status": FEAS_INFEASIBLE,
            "evidence_status": "complete",
            "recommendation_status": REC_DIAGNOSTIC,
        },
        "mission_sizing": analyze_mission_envelope(parse_requirements("50 kg 电动无人机，海拔 2000 m，巡航 30 m/s")),
        "aero_corrections": {"cl_max_effective": 1.15, "cl_max_in_scan": 1.50, "cl_max_at_scan_boundary": True,
                             "cd0_buildup": {"cd0_total": 0.025, "re_wing": 450000, "mach": 0.09}, "warnings": []},
    }
    path = generate_report(output_dir=str(tmp_path), template=str(TEMPLATE), title="不可行门控报告", metrics=metrics)
    doc = Document(path)
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "存在显式硬约束未满足" in text
    assert "失速特性与升力线斜率结果合理" not in text


# --------------------------------------------------------------------------- #
# 5. 非规则布局专项回归：飞翼 / 鸭翼 / 串列翼 / V 尾 全链路验证
# --------------------------------------------------------------------------- #
def test_five_layout_mission_sizing_and_compare_layouts():
    # 默认 compare_layouts 应覆盖全部 5 种构型（含 tandem）
    spec_all = parse_requirements("设计一架 35 kg 级电动侦察无人机，巡航 30 m/s，海拔 1500 m，翼展不超过 3.5 m，失速速度不超过 13 m/s")
    cmp_res = compare_layouts(spec_all)
    assert cmp_res["ok"] is True
    cfgs = {r["configuration"] for r in cmp_res["comparison"]}
    assert {"conventional", "vtail", "flying_wing", "canard", "tandem"}.issubset(cfgs)

    # 限翼展 + 低失速工况下，串列翼应体现双升力面总面积倍增与可行性优势
    env_tandem = analyze_mission_envelope(spec_all, configuration="tandem")
    rec_t = env_tandem["recommended"]
    assert rec_t["lifting_area_multiplier"] == pytest.approx(1.85, rel=1e-2)
    assert rec_t["total_lifting_area_m2"] > rec_t["wing_area_m2"] * 1.7
    assert rec_t["tandem_decalage_deg"] is not None and rec_t["tandem_decalage_deg"] > 0.5
    assert env_tandem["feasible_ws_window"] is True

    env_fw = analyze_mission_envelope(spec_all, configuration="flying_wing")
    assert env_fw["recommended"]["winglet_recommended"] is True
    assert env_fw["recommended"]["twist_deg"] <= -3.0


def test_non_conventional_geometry_trim_and_criteria():
    # 1) 飞翼：默认 -4° 负扭转 + 对称翼梢小翼，不盲加中央垂尾
    s_fw = parse_requirements("设计一架 20 kg 飞翼布局电动无人机，巡航 28 m/s，海拔 2000 m，翼展不超过 3.2 m")
    g_fw = size_aircraft(s_fw)
    assert g_fw["wing"]["twist_deg"] == pytest.approx(-4.0, abs=0.2)
    assert g_fw.get("winglet") is not None
    assert g_fw["winglet"]["cant_deg"] == pytest.approx(82.0, abs=1.0)
    assert g_fw["sizing"]["winglet_volume_coeff"] > 0.0
    assert "vtail_conventional" not in g_fw

    # 2) 鸭翼：高置弯度前翼 + 正安装角差 + 低置主翼 + 合理 Vc
    s_can = parse_requirements("设计一架 40 kg 鸭翼布局无人机，巡航 38 m/s，海拔 2000 m，翼展不超过 4.2 m，失速速度不超过 15 m/s")
    g_can = size_aircraft(s_can)
    assert g_can["canard"]["airfoil"] == "NACA2412"
    assert g_can["canard"]["incidence_deg"] >= 3.0
    assert g_can["canard"]["z_m"] > 0.0 and g_can["wing"]["z_m"] < 0.0
    assert g_can["sizing"]["vertical_stagger_mac"] > 0.15
    assert g_can["sizing"]["effective_lifting_area_m2"] > g_can["sizing"]["area_m2"]
    ev_can = evaluate_design(s_can, g_can, {
        "design": s_can.to_dict(),
        "flow": {"velocity_ms": 38.0, "density_kgm3": 1.0065},
        "cruise": {"cl_cruise": 0.28, "cd_cruise": 0.025},
        "aero_corrections": {"cl_max_effective": 1.25},
        "stability": {"static_margin": 0.10, "derivatives": {"cm_alpha_per_rad": -0.5, "cn_beta_per_rad": 0.08}},
        "trim": {"available": True, "cm0": 0.015, "cm_at_cruise": -0.02, "self_trimmed": True},
    })
    can_checks = {c["id"]: c for c in ev_can["checks"]}
    assert can_checks["canard_vc"]["status"] == "pass"
    assert can_checks["canard_decalage"]["status"] == "pass"
    assert can_checks["cruise_trim_cm"]["status"] == "pass"

    # 3) 串列翼：低置正安装角前翼 + 高置同翼型后翼 + 双升力面总面积计入失速校核
    s_tan = parse_requirements("设计一架 35 kg 串列翼布局电动无人机，巡航 30 m/s，海拔 1500 m，翼展不超过 3.5 m，失速速度不超过 13 m/s")
    g_tan = size_aircraft(s_tan)
    assert g_tan["wing"]["z_m"] < 0.0 and g_tan["tandem_wing"]["z_m"] > 0.0
    assert g_tan["wing"]["incidence_deg"] > 1.0 and g_tan["tandem_wing"]["incidence_deg"] == 0.0
    assert g_tan["tandem_wing"]["airfoil"] == g_tan["wing"]["airfoil"]
    assert g_tan["sizing"]["vertical_stagger_mac"] > 0.20
    assert g_tan["sizing"]["effective_lifting_area_m2"] == pytest.approx(
        g_tan["sizing"]["area_m2"] + g_tan["tandem_wing"]["area_m2"], rel=1e-3
    )
    ev_tan = evaluate_design(s_tan, g_tan, {
        "design": s_tan.to_dict(),
        "flow": {"velocity_ms": 30.0, "density_kgm3": 1.058},
        "cruise": {"cl_cruise": 0.25, "cd_cruise": 0.024},
        "aero_corrections": {"cl_max_effective": 1.25},
        "stability": {"static_margin": 0.10, "derivatives": {"cm_alpha_per_rad": -0.3, "cn_beta_per_rad": 0.04}},
        "trim": {"available": True, "cm0": 0.05, "cm_at_cruise": 0.02, "self_trimmed": True},
    })
    tan_checks = {c["id"]: c for c in ev_tan["checks"]}
    assert tan_checks["tandem_decalage"]["status"] == "pass"
    # 使用总升力面积后失速速度不应被高估 1.36 倍
    assert tan_checks["stall_speed"]["value"] < 15.0

    # 4) V 尾：vtail_ar 应由 panel_span_m 正确计算（不再是 0.0 warn）
    s_vt = parse_requirements("设计一架 60 kg V 尾布局无人机，巡航 35 m/s，海拔 3000 m，V 尾上反角 40 度")
    g_vt = size_aircraft(s_vt)
    ev_vt = evaluate_design(s_vt, g_vt, {
        "design": s_vt.to_dict(),
        "flow": {"velocity_ms": 35.0, "density_kgm3": 0.909},
        "cruise": {"cl_cruise": 0.40, "cd_cruise": 0.025},
        "aero_corrections": {"cl_max_effective": 1.25},
        "stability": {"static_margin": 0.12, "derivatives": {"cm_alpha_per_rad": -0.7, "cn_beta_per_rad": 0.09}},
    })
    vt_checks = {c["id"]: c for c in ev_vt["checks"]}
    assert vt_checks["vtail_ar"]["status"] == "pass"
    assert vt_checks["vtail_ar"]["value"] == pytest.approx(2.8, abs=0.1)


def test_layout_adaptive_ga_gene_spaces(tmp_path):
    from ai_design.ga_optimizer import GENE_NAMES, gene_names_for_config, genome_to_optimization

    assert gene_names_for_config("conventional") == GENE_NAMES
    assert "twist_deg" in gene_names_for_config("flying_wing")
    assert "winglet_scale" in gene_names_for_config("flying_wing")
    assert "canard_area_scale" in gene_names_for_config("canard")
    assert "canard_incidence_deg" in gene_names_for_config("canard")
    assert "tandem_rear_scale" in gene_names_for_config("tandem")
    assert "tandem_decalage_deg" in gene_names_for_config("tandem")
    assert "tail_dihedral_deg" in gene_names_for_config("vtail")

    for layout, prompt in (
        ("flying_wing", "20 kg 飞翼布局电动无人机，巡航 28 m/s，海拔 2000 m，翼展不超过 3.5 m"),
        ("canard", "40 kg 鸭翼布局无人机，巡航 38 m/s，海拔 2000 m，翼展不超过 4.5 m"),
        ("tandem", "35 kg 串列翼布局电动无人机，巡航 30 m/s，海拔 1500 m，翼展不超过 3.8 m"),
        ("vtail", "50 kg V 尾布局无人机，巡航 35 m/s，海拔 2500 m，翼展不超过 5.0 m"),
    ):
        cfg = AIConfig(
            prompt=prompt, output_dir=str(tmp_path / f"ga_{layout}"),
            mode="offline", task="ga", template=str(TEMPLATE),
            ga={"population": 4, "generations": 2, "max_evaluations": 8},
        )
        cfg._finalize()
        spec = parse_requirements(prompt)
        logger = Logger(log_file=tmp_path / f"ga_{layout}.log", echo=False)

        def mock_eval(genome, index, eval_dir):
            area = float(genome["wing_area_m2"])
            ar = float(genome["aspect_ratio"])
            span = math.sqrt(area * ar)
            return {
                "ok": True, "index": index, "genome": dict(genome),
                "area_m2": round(area, 4), "aspect_ratio": round(ar, 3), "span_m": round(span, 4),
                "mac_m": 0.45, "xcg_initial_m": 0.85, "x_wing_le_m": 0.70,
                "root_chord_m": 0.55, "fuselage_length_m": 2.6,
                "cl_cruise": 0.35, "cd_cruise": 0.018, "cruise_ld": 19.4,
                "clmax": 1.2, "sm": 0.10, "elapsed_s": 0.01,
            }

        opt = GAOptimizer(cfg, spec, bridge=None, logger=logger, output_dir=tmp_path / f"ga_{layout}", evaluator=mock_eval)
        assert opt.gene_names == gene_names_for_config(layout)
        res = opt.optimize()
        assert res["ok"] is True
        assert res["best"]["genome"] is not None
        opt_params = genome_to_optimization(res["best"]["genome"])
        for gname in opt.gene_names:
            assert gname in opt_params


def test_stability_guard_vtail_dihedral_and_winglet_scaling():
    # V 尾：俯仰过稳 + 航向不足 → 自动增大 V 尾上反角 γ
    sp_vt = DesignSpec(configuration="vtail", tail_dihedral_deg=35.0, tail_volume_h=0.60, tail_volume_v=0.04)
    a_imbal1 = assess_static_stability({
        "design": {"static_margin": 0.10},
        "stability": {"static_margin": 0.38, "derivatives": {"cm_alpha_per_rad": -1.6, "cn_beta_per_rad": 0.010}},
    })
    p1 = adjustment_plan(sp_vt, a_imbal1)
    assert p1["changes"].get("tail_dihedral_deg", 0.0) > 35.0

    # V 尾：俯仰不足 + 航向充裕 → 自动减小 V 尾上反角 γ
    sp_vt2 = DesignSpec(configuration="vtail", tail_dihedral_deg=48.0, tail_volume_h=0.50, tail_volume_v=0.05)
    a_imbal2 = assess_static_stability({
        "design": {"static_margin": 0.10},
        "stability": {"static_margin": 0.01, "derivatives": {"cm_alpha_per_rad": -0.05, "cn_beta_per_rad": 0.12}},
    })
    p2 = adjustment_plan(sp_vt2, a_imbal2)
    assert p2["changes"].get("tail_dihedral_deg", 99.0) < 48.0

    # 飞翼启用小翼且航向不足 → 优先放大 winglet_scale，不强加中央垂尾
    sp_fw = DesignSpec(configuration="flying_wing", winglet_enabled=True, winglet_scale=1.0)
    a_fw = assess_static_stability({
        "design": {"static_margin": 0.08},
        "stability": {"static_margin": 0.08, "derivatives": {"cm_alpha_per_rad": -0.30, "cn_beta_per_rad": 0.006}},
    })
    p_fw = adjustment_plan(sp_fw, a_fw)
    assert p_fw["changes"].get("winglet_scale", 0.0) > 1.0
    assert "flying_wing_vertical_tail" not in p_fw["changes"]


def test_trim_evaluator_diagnose_design_and_report(tmp_path):
    from docx import Document
    from ai_design.designer import _evaluate_trim

    polar_rows = [
        {"AoA": 0.0, "Beta": 0.0, "CLtot": 0.10, "CMy": +0.020},
        {"AoA": 4.0, "Beta": 0.0, "CLtot": 0.40, "CMy": -0.010},
        {"AoA": 8.0, "Beta": 0.0, "CLtot": 0.70, "CMy": -0.040},
    ]
    trim = _evaluate_trim(polar_rows, cl_cruise=0.30)
    assert trim["available"] is True
    assert trim["cm0"] == pytest.approx(0.030, abs=1e-3)
    assert trim["cm_at_cruise"] == pytest.approx(0.0, abs=1e-3)
    assert trim["cl_trim"] == pytest.approx(0.30, abs=1e-2)
    assert trim["self_trimmed"] is True

    # diagnose_design 应针对不同非规则布局给出专属配平诊断建议
    cfg = AIConfig(
        prompt="设计一架 35 kg 串列翼布局电动无人机，巡航 30 m/s，海拔 1500 m",
        output_dir=str(tmp_path / "diag_out"), mode="offline", template=str(TEMPLATE),
    )
    cfg._finalize()
    logger = Logger(log_file=tmp_path / "diag.log", echo=False)
    designer = Designer(cfg, logger)
    designer.parse_requirements()
    designer.geometry = size_aircraft(designer.spec)
    designer.metrics = {
        "design": designer.spec.to_dict(),
        "geometry": designer.geometry,
        "cruise": {"cl_cruise": 0.25, "cd_cruise": 0.025, "ld_cruise": 10.0},
        "aero": {"ld_max": 16.0},
        "stability": {"static_margin": 0.10, "derivatives": {"cm_alpha_per_rad": -0.30, "cn_beta_per_rad": 0.04}},
        "trim": {"available": True, "cm0": 0.18, "cm_at_cruise": 0.13, "cl_trim": 0.65, "self_trimmed": False, "note": "偏抬头"},
    }
    executor = ToolExecutor(designer, logger)
    diag = executor.execute("openvsp_diagnose_design", {})
    assert diag["ok"] is True
    trim_findings = [f for f in diag["priority_actions"] if f.get("priority") == "P1-巡航配平"]
    assert trim_findings
    assert "tandem_decalage_deg" in trim_findings[0]["lever"]

    # 报告应能正常渲染飞翼小翼与配平段落
    s_fw = parse_requirements("设计一架 20 kg 飞翼布局电动无人机，巡航 28 m/s，海拔 2000 m")
    g_fw = size_aircraft(s_fw)
    report_path = generate_report(
        output_dir=str(tmp_path / "rep_fw"), template=str(TEMPLATE),
        title="飞翼非规则布局报告",
        metrics={
            "design": s_fw.to_dict(),
            "geometry": g_fw,
            "aero": {"ld_max": 24.9},
            "stability": {"static_margin": 0.08, "derivatives": {"cm_alpha_per_rad": -0.35, "cn_beta_per_rad": 0.038}},
            "trim": trim,
        },
    )
    doc = Document(report_path)
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "巡航零舵偏配平分析" in text


# ========================================================================= #
# 第 2 轮 P0/P1/P2 全项回归测试
# ========================================================================= #
def test_round2_p0_nl_mtow_takeoff_operators_and_nonconv_params():
    from ai_design.requirements import parse_requirement_set, merge_llm_mission_extraction

    def val(req, key):
        c = req.get(key)
        return None if c is None else c.value_si

    # 1. 自然中文/英文 MTOW（无“级”字）+ 避免载荷/电池误抓
    r_3kg = parse_requirement_set("设计一架 3 kg 微型手抛飞翼无人机，巡航 18 m/s，续航 40 分钟")
    assert val(r_3kg, "mtow") == pytest.approx(3.0)
    assert r_3kg.aircraft_preferences.get("configuration") == "flying_wing"

    r_20kg = parse_requirement_set("设计一架 20 kg 飞翼布局电动无人机，巡航 28 m/s")
    assert val(r_20kg, "mtow") == pytest.approx(20.0)

    r_120kg = parse_requirement_set("120 kg 高速鸭翼涡喷靶机，载荷 15 kg，巡航 90 m/s")
    assert val(r_120kg, "mtow") == pytest.approx(120.0)
    assert val(r_120kg, "payload_mass") == pytest.approx(15.0)
    assert r_120kg.aircraft_preferences.get("configuration") == "canard"

    # 2. takeoff_distance / altitude 均不得跨句误抓起落架高度 0.35 m
    r_docx_like = parse_requirement_set(
        "设计一架 50 kg 级电动侦察无人机，巡航 35 m/s。滑跑起降，起落架高度 0.35 m，翼展不超过 4.2 m，展弦比不小于 10。"
    )
    assert r_docx_like.mission_profile.get("takeoff_distance_m") is None
    assert r_docx_like.get("altitude") is None
    c_span = r_docx_like.get("span_max")
    assert c_span is not None and c_span.operator == "le" and c_span.value_si == pytest.approx(4.2)
    c_ar = r_docx_like.get("aspect_ratio")
    assert c_ar is not None and c_ar.operator == "ge" and c_ar.value_si == pytest.approx(10.0)

    r_to = parse_requirement_set("设计 50 kg 级无人机，起飞滑跑距离不超过 120 m")
    assert r_to.mission_profile.get("takeoff_distance_m") == pytest.approx(120.0)

    # 3. 11 项非规则布局绝对参数提取
    r_nc = parse_requirement_set(
        "设计一架 25 kg 飞翼无人机，不要翼梢小翼，加中央垂尾，带流线型中央机身，"
        "翼尖负扭转 5 度，翼根安装角 2.5 度，平尾尾容 0.55，垂尾尾容 0.045。"
    )
    ge = r_nc.geometry_extra
    assert ge.get("winglet_enabled") is False
    assert ge.get("flying_wing_vertical_tail") is True
    assert ge.get("fuselage_style") == "circular_profile"
    assert ge.get("twist_deg") == pytest.approx(-5.0)
    assert ge.get("wing_incidence_deg") == pytest.approx(2.5)
    assert ge.get("tail_volume_h") == pytest.approx(0.55)
    assert ge.get("tail_volume_v") == pytest.approx(0.045)

    r_canard = parse_requirement_set(
        "设计一架 40 kg 鸭翼布局无人机，鸭翼安装角 4 度，鸭翼翼型 NACA0010，主翼翼型 NACA2412"
    )
    assert r_canard.geometry_extra.get("canard_incidence_deg") == pytest.approx(4.0)
    assert r_canard.geometry_extra.get("canard_airfoil") == "NACA0010"
    assert r_canard.explicit_airfoil == "NACA2412"

    r_inv_vt = parse_requirement_set("设计一架 50 kg 倒 V 尾布局无人机，V 尾上反角 -35 度")
    assert r_inv_vt.aircraft_preferences.get("configuration") == "vtail"
    assert r_inv_vt.geometry_extra.get("tail_dihedral_deg") == pytest.approx(-35.0)

    r_tandem = parse_requirement_set("设计 35 kg 串列翼无人机，前后翼安装角差 2.5 度")
    assert r_tandem.geometry_extra.get("tandem_decalage_deg") == pytest.approx(2.5)

    # 4. 相对修改指令不再误撞 wing.area_m2 + 支持 delta_abs 角度修改
    r_mod = parse_requirement_set(
        "把鸭翼面积增大 15%，翼梢小翼增大 20%，鸭翼安装角增加 1.5 度，翼尖扭转减小 1 度"
    )
    op_map = {op["target"]: op for op in r_mod.modification_ops}
    assert "wing.area_m2" not in op_map
    assert op_map["canard.area_m2"]["delta"] == pytest.approx(15.0)
    assert op_map["winglet.scale"]["delta"] == pytest.approx(20.0)
    assert op_map["canard.incidence_deg"]["mode"] == "delta_abs"
    assert op_map["canard.incidence_deg"]["delta"] == pytest.approx(1.5)
    assert op_map["wing.twist_deg"]["mode"] == "delta_abs"
    assert op_map["wing.twist_deg"]["delta"] == pytest.approx(-1.0)

    # 5. Phase-0 LLM merge 支持全部非规则布局字段与倒 V 尾负角
    merged = merge_llm_mission_extraction(
        parse_requirement_set("设计 20 kg 飞翼无人机"),
        {
            "winglet_enabled": False,
            "flying_wing_vertical_tail": True,
            "fuselage_style": "circular_profile",
            "twist_deg": -5.5,
            "tail_dihedral_deg": -32.0,
            "canard_incidence_deg": 3.5,
            "tandem_decalage_deg": 2.2,
        },
    )
    assert merged.geometry_extra["winglet_enabled"] is False
    assert merged.geometry_extra["flying_wing_vertical_tail"] is True
    assert merged.geometry_extra["fuselage_style"] == "circular_profile"
    assert merged.geometry_extra["twist_deg"] == pytest.approx(-5.5)
    assert merged.geometry_extra["tail_dihedral_deg"] == pytest.approx(-32.0)


def test_round2_p0_modify_inheritance_and_no_case_lock(tmp_path):
    parent_json = tmp_path / "parent_result.json"
    parent_payload = {
        "ok": True,
        "metrics": {
            "design": {
                "name": "fw_parent",
                "configuration": "flying_wing",
                "mtow_kg": 18.0,
                "cruise_speed_ms": 26.0,
                "winglet_enabled": False,
                "flying_wing_vertical_tail": True,
                "fuselage_style": "blended_pod",
                "twist_deg": -6.0,
                "wing_incidence_deg": 1.5,
                "canard_area_ratio": 0.22,
                "canard_incidence_deg": 3.5,
                "canard_airfoil": "NACA0010",
                "tandem_area_ratio": 0.90,
                "tandem_decalage_deg": 2.5,
                "tandem_stagger_z_ratio": 0.14,
                "airfoil_root": "MH60",
                "airfoil_tip": "MH60",
                "airfoil_locked": True,
                "twin_vtail": True,
                "tail_dihedral_deg": -34.0,
                "case_model": "case_baseline",
            },
            "geometry": {
                "wing": {"area_m2": 1.65, "aspect_ratio": 6.8, "sweep_deg": 27.0, "dihedral_deg": 2.0, "taper_ratio": 0.45},
                "fuselage": {"length_m": 1.45, "max_diameter_m": 0.38},
            },
        },
    }
    parent_json.write_text(json.dumps(parent_payload, ensure_ascii=False), encoding="utf-8")

    cfg = AIConfig(
        prompt="把翼尖扭转减小 1 度",
        task="modify",
        parent_result=str(parent_json),
        output_dir=str(tmp_path / "mod_out"),
        mode="offline",
        template=str(TEMPLATE),
    )
    cfg._finalize()
    logger = Logger(log_file=tmp_path / "mod.log", echo=False)
    designer = Designer(cfg, logger)
    designer.parse_requirements()

    sp = designer.spec
    assert sp.configuration == "flying_wing"
    assert sp.winglet_enabled is False
    assert sp.flying_wing_vertical_tail is True
    assert sp.fuselage_style == "blended_pod"
    assert sp.twist_deg == pytest.approx(-7.0)  # -6.0 inherited - 1.0 delta_abs
    assert sp.wing_incidence_deg == pytest.approx(1.5)
    assert sp.canard_airfoil == "NACA0010"
    assert sp.airfoil_root == "MH60"
    assert sp.airfoil_locked is True
    assert sp.fuselage_diameter_m == pytest.approx(0.38)
    assert sp.tail_dihedral_deg == pytest.approx(-34.0)
    # 关键：继承 parent_result 后不得误锁 case_model（否则 refine 会被跳过）
    assert designer.case_model is None


def test_round2_p0_polar_extrapolation_sm_window_root_trim_and_tail_arm():
    from ai_design.designer import _interpolate_cd, _trim_root_panels
    from ai_design.criteria import evaluate_design
    from ai_design.mission_sizing import _LAYOUT_PROFILES

    # 1. _interpolate_cd 二次外推不得返回低于边界 CD 的值，杜绝 L/D 爆炸
    rows = [
        {"AoA": 0.0, "CLtot": 0.10, "CDtot": 0.015},
        {"AoA": 4.0, "CLtot": 0.45, "CDtot": 0.025},
        {"AoA": 8.0, "CLtot": 0.80, "CDtot": 0.055},
    ]
    cd_extrap = _interpolate_cd(rows, cl_target=1.20, aspect_ratio=8.0)
    assert cd_extrap is not None
    assert cd_extrap > 0.055 + 0.02

    # 2. 显式静态裕度要求（如 4% 或 22%）不应在 criteria 中触发虚假 HARD fail
    for target_sm in (0.04, 0.22):
        sp = parse_requirements(f"设计一架 40 kg 常规布局无人机，巡航 30 m/s，静稳定裕度 {int(target_sm * 100)}%")
        geom = size_aircraft(sp)
        crit = evaluate_design(
            sp, geom,
            {
                "aero": {"cl_max": 1.3, "ld_max": 16.0, "cd0_estimate": 0.028},
                "cruise": {"cl_cruise": 0.45, "ld_cruise": 14.0, "ld_cruise_viscous_est": 13.5},
                "stability": {
                    "static_margin": target_sm,
                    "derivatives": {"cl_alpha_per_rad": 4.8, "cm_alpha_per_rad": -0.5, "cn_beta_per_rad": 0.04},
                },
                "reference": {"sref_m2": geom["sizing"]["area_m2"], "cref_m": geom["sizing"]["mac_m"], "bref_m": geom["wing"]["span_m"]},
                "flow": {"velocity_ms": 30.0, "density_kgm3": 1.1},
            },
        )
        sm_checks = [c for c in crit["checks"] if c["id"] == "static_margin"]
        assert sm_checks and sm_checks[0]["status"] == "pass"

    # 3. _trim_root_panels 按 sqrt(R^2 - z^2) 贴壁：高翼贴壁偏移 < 中翼，|z|>=R 不修剪
    sp_trim = parse_requirements("设计一架 40 kg 常规布局无人机，巡航 30 m/s")
    fuse = {"length_m": 2.0, "max_diameter_m": 0.40, "width_ratio": 1.0, "x_m": 0.0}
    w_base = {"span_m": 3.0, "root_chord_m": 0.40, "tip_chord_m": 0.24, "x_le_m": 0.75, "z_m": 0.0, "sweep_deg": 5.0, "dihedral_deg": 2.0}
    g_mid = {"fuselage": dict(fuse), "wing": dict(w_base, z_m=0.0)}
    g_high = {"fuselage": dict(fuse), "wing": dict(w_base, z_m=0.14)}
    g_above = {"fuselage": dict(fuse), "wing": dict(w_base, z_m=0.25)}
    _trim_root_panels(g_mid, sp_trim)
    _trim_root_panels(g_high, sp_trim)
    _trim_root_panels(g_above, sp_trim)
    assert g_mid["wing"]["root_y_m"] > g_high["wing"]["root_y_m"] > 0.05
    assert g_above["wing"].get("root_y_m", 0.0) == 0.0

    # 4. 飞翼无 fuselage 时 z_m==0；带 blended_pod 机身时应修剪翼根
    sp_fw_clean = parse_requirements("设计一架 20 kg 飞翼无人机，巡航 28 m/s")
    g_fw_clean = size_aircraft(sp_fw_clean)
    assert g_fw_clean["fuselage"] is None
    assert g_fw_clean["wing"]["z_m"] == 0.0

    sp_fw_pod = parse_requirements("设计一架 20 kg 飞翼无人机，带中央机身，巡航 28 m/s")
    g_fw_pod = size_aircraft(sp_fw_pod)
    assert g_fw_pod["fuselage"] is not None
    assert g_fw_pod["wing"].get("root_y_m", 0.0) > 0.03

    # 5. V 尾 & 常规尾翼 2-pass 实际尾臂标定 + 倒 V 尾负上反角支持
    sp_vt = parse_requirements("设计一架 50 kg 倒 V 尾无人机，V 尾上反角 -35 度，巡航 35 m/s")
    g_vt = size_aircraft(sp_vt)
    assert g_vt["vtail"]["dihedral_deg"] == pytest.approx(-35.0)
    assert g_vt["vtail"]["z_m"] < 0.0  # 倒 V 尾挂在机身下脊
    mac = g_vt["sizing"]["mac_m"]
    sref = g_vt["sizing"]["area_m2"]
    span_vt = g_vt["wing"]["span_m"]
    x_w_ac = g_vt["wing"]["x_le_m"] + 0.25 * mac
    vt = g_vt["vtail"]
    vt_taper = vt["tip_chord_m"] / vt["root_chord_m"]
    vt_mac = (2.0 / 3.0) * vt["root_chord_m"] * ((1 + vt_taper + vt_taper ** 2) / (1 + vt_taper))
    lh_act = (vt["x_le_m"] + 0.25 * vt_mac) - x_w_ac
    s_h_eff = vt["area_m2"] * (math.cos(math.radians(abs(vt["dihedral_deg"]))) ** 2)
    s_v_eff = vt["area_m2"] * (math.sin(math.radians(abs(vt["dihedral_deg"]))) ** 2)
    vh_act = (s_h_eff * lh_act) / (sref * mac)
    vv_act = (s_v_eff * lh_act) / (sref * span_vt)
    # 35° V 尾下 Vv 与 Vh 同时满足且不大幅超标（受主导投影精确标定）
    assert vh_act >= sp_vt.tail_volume_h * 0.92
    assert vv_act >= sp_vt.tail_volume_v * 0.92
    assert max(vh_act / sp_vt.tail_volume_h, vv_act / sp_vt.tail_volume_v) <= 1.35

    sp_cv = parse_requirements("设计一架 50 kg 常规布局无人机，巡航 35 m/s")
    g_cv = size_aircraft(sp_cv)
    ht = g_cv["htail"]
    ht_taper = ht["tip_chord_m"] / ht["root_chord_m"]
    ht_mac = (2.0 / 3.0) * ht["root_chord_m"] * ((1 + ht_taper + ht_taper ** 2) / (1 + ht_taper))
    lh_cv = (ht["x_le_m"] + 0.25 * ht_mac) - (g_cv["wing"]["x_le_m"] + 0.25 * g_cv["sizing"]["mac_m"])
    vh_cv = (ht["full_area_m2"] * lh_cv) / (g_cv["sizing"]["area_m2"] * g_cv["sizing"]["mac_m"])
    assert vh_cv == pytest.approx(sp_cv.tail_volume_h, rel=0.06)

    # 6. 飞翼 mission_sizing 不再双扣 CLmax
    assert _LAYOUT_PROFILES["flying_wing"]["clmax_factor"] == pytest.approx(1.0)


def test_round2_ga_viscous_trim_yaw_and_report_hygiene(tmp_path):
    from docx import Document
    from ai_design.ga_optimizer import GAOptimizer, make_genome_bounds

    # 1. GA 变量边界：默认后掠角下限 >= 0；飞翼扭转上限 <= -1；倒 V 尾保持负上反
    sp_conv = parse_requirements("设计一架 50 kg 常规布局无人机，巡航 35 m/s")
    g_conv = size_aircraft(sp_conv)
    b_conv = make_genome_bounds(
        {"wing_area_m2": g_conv["sizing"]["area_m2"], "aspect_ratio": g_conv["sizing"]["aspect_ratio"],
         "taper_ratio": sp_conv.taper_ratio, "sweep_deg": g_conv["wing"]["sweep_deg"],
         "dihedral_deg": g_conv["wing"]["dihedral_deg"], "tail_scale": 1.0},
        sp_conv,
    )
    assert b_conv["sweep_deg"]["low"] >= 0.0

    sp_fw = parse_requirements("设计一架 20 kg 飞翼无人机，巡航 28 m/s")
    g_fw = size_aircraft(sp_fw)
    b_fw = make_genome_bounds(
        {"wing_area_m2": g_fw["sizing"]["area_m2"], "aspect_ratio": g_fw["sizing"]["aspect_ratio"],
         "taper_ratio": sp_fw.taper_ratio, "sweep_deg": g_fw["wing"]["sweep_deg"],
         "dihedral_deg": g_fw["wing"]["dihedral_deg"], "twist_deg": g_fw["wing"]["twist_deg"], "winglet_scale": 1.0},
        sp_fw,
    )
    assert b_fw["twist_deg"]["high"] <= -1.0

    sp_inv = parse_requirements("设计一架 50 kg 倒 V 尾无人机，V 尾上反角 -35 度，巡航 35 m/s")
    g_inv = size_aircraft(sp_inv)
    b_inv = make_genome_bounds(
        {"wing_area_m2": g_inv["sizing"]["area_m2"], "aspect_ratio": g_inv["sizing"]["aspect_ratio"],
         "taper_ratio": sp_inv.taper_ratio, "sweep_deg": g_inv["wing"]["sweep_deg"],
         "dihedral_deg": g_inv["wing"]["dihedral_deg"], "tail_scale": 1.0,
         "tail_dihedral_deg": sp_inv.tail_dihedral_deg},
        sp_inv,
    )
    assert b_inv["tail_dihedral_deg"]["high"] < 0.0

    # 2. GA _score 惩罚配平超限和航向尾容不足 + run() 同步 best_genome 到 spec
    ga_cfg = AIConfig(
        prompt="设计一架 20 kg 飞翼无人机，巡航 28 m/s",
        output_dir=str(tmp_path / "ga_mock"), mode="offline", template=str(TEMPLATE),
        ga={"population": 4, "generations": 2, "max_evaluations": 6},
    )
    ga_cfg._finalize()
    opt = GAOptimizer(
        ga_cfg, sp_fw, bridge=None,
        logger=Logger(log_file=tmp_path / "ga.log", echo=False),
        output_dir=tmp_path / "ga_mock",
    )
    good = {"ok": True, "cruise_ld": 18.0, "ld_max": 20.0, "cl_cruise": 0.40, "clmax": 1.10,
            "sm": sp_fw.static_margin, "cm_at_cruise": 0.01, "yaw_volume_coeff": 0.035,
            "area_m2": g_fw["sizing"]["area_m2"], "span_m": g_fw["wing"]["span_m"],
            "mac_m": g_fw["sizing"]["mac_m"], "xcg_initial_m": g_fw["sizing"]["xcg_initial_m"],
            "x_wing_le_m": g_fw["wing"]["x_le_m"], "root_chord_m": g_fw["wing"]["root_chord_m"],
            "sweep_deg": g_fw["wing"]["sweep_deg"],
            "genome": dict(opt.baseline_genome), "geometry": g_fw}
    bad_trim = dict(good, cm_at_cruise=0.20, yaw_volume_coeff=0.005)
    sc_good = opt._score(good)
    sc_bad = opt._score(bad_trim)
    assert sc_good["feasible"] is True
    assert sc_bad["fitness"] < sc_good["fitness"] - 2.0
    assert sc_bad["penalties"]["trim_excess"] > 0.0 and sc_bad["penalties"]["yaw_excess"] > 0.0

    # 3. 报告无重复“表 6-1”，稳定/迭代表使用表 10-1/10-2，含 payload/stall 需求行与飞翼专属说明
    from ai_design.mission_sizing import compare_layouts
    sp_rep = parse_requirements(
        "设计一架 20 kg 飞翼无人机，载荷 4 kg，巡航 28 m/s，失速速度不超过 14 m/s，续航 2 小时"
    )
    g_rep = size_aircraft(sp_rep)
    report_path = generate_report(
        output_dir=str(tmp_path / "rep_hygiene"),
        template=str(TEMPLATE),
        title="第 2 轮报告规范性测试",
        metrics={
            "design": sp_rep.to_dict(),
            "geometry": g_rep,
            "aero": {"ld_max": 22.0, "cl_max": 1.05, "cd0_estimate": 0.018},
            "cruise": {"cl_cruise": 0.35, "cd_cruise": 0.022, "ld_cruise": 15.9,
                       "ld_cruise_viscous_est": 14.2, "power_required_viscous_kw": 0.38},
            "stability": {"static_margin": 0.08, "derivatives": {"cm_alpha_per_rad": -0.35, "cn_beta_per_rad": 0.035}},
            "mission_sizing": g_rep["mission_sizing"],
            "layout_comparison": compare_layouts(sp_rep),
            "stability_iterations": [{"round": 1, "action": "初算", "sm": 0.08, "cm_alpha": -0.35, "cn_beta": 0.035, "status": "ok"}],
            "design_iterations": [{"round": 1, "area_m2": g_rep["sizing"]["area_m2"], "span_m": g_rep["wing"]["span_m"],
                                   "overall": "pass", "summary": {"pass": 10, "warn": 0, "fail": 0}}],
        },
    )
    doc = Document(report_path)
    full_text = "\n".join(p.text for p in doc.paragraphs)
    all_table_text = "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    assert full_text.count("表 6-1") <= 1
    assert "表 6-0" not in full_text
    assert "表 1-2" in full_text and "表 1-3" in full_text
    assert "表 10-1" in full_text and "表 10-2" in full_text
    assert "任务载荷质量" in all_table_text
    assert "最大允许失速速度" in all_table_text
    assert "已向机身壁修剪" not in all_table_text
    assert "无独立机身飞翼构型" in full_text


