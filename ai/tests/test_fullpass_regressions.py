"""Regression tests for fixes found during the 2026-12-30/31 full-feature & portability pass."""

from __future__ import annotations

import math

from ai_design.aero_corrections import compute_aero_corrections
from ai_design.airfoil_studio.airfoil_designer import parse_airfoil_request
from ai_design.airfoils import publish_cached_file
from ai_design.config import AIConfig
from ai_design.designer import Designer, parse_requirements, size_aircraft
from ai_design.logging_util import Logger
from ai_design.requirements import _parse_modification_ops
from ai_design.vsp_bridge import GRAVITY, standard_atmosphere


def test_span_equals_target_is_honoured_in_sizing():
    spec = parse_requirements("设计一架常规布局电动无人机，最大起飞重量 25 kg，巡航 25 m/s，海拔 1000 m，翼展 5 米")
    assert spec.span_operator == "eq"
    geometry = size_aircraft(spec)
    assert abs(float(geometry["wing"]["span_m"]) - 5.0) < 0.02


def test_modify_increase_words_are_parsed():
    ops = _parse_modification_ops("平尾面积加大 10%，垂尾面积调小 5%")
    targets = {op["target"]: op["delta"] for op in ops}
    assert targets.get("htail.area_m2") == 10.0
    assert targets.get("vtail.area_m2") == -5.0


def test_publish_cached_file_reuses_identical_content(tmp_path):
    target = tmp_path / "foil.dat"
    publish_cached_file(target, b"abc\n")
    mtime = target.stat().st_mtime_ns
    publish_cached_file(target, b"abc\n")
    assert target.stat().st_mtime_ns == mtime
    publish_cached_file(target, b"xyz\n")
    assert target.read_bytes() == b"xyz\n"


def test_default_gui_aircraft_prompt_has_no_stall_conflict():
    prompt = (
        "设计一架常规布局电动长航时无人机，最大起飞重量 25 kg，海拔 1000 m，"
        "巡航速度 25 m/s，失速速度不超过 13.5 m/s，有效载荷 5 kg；"
        "翼展不超过 4.8 m，展弦比不小于 9；采用常规尾翼（水平尾翼 + 垂直尾翼）"
        "和电动动力，翼型根据巡航工况从翼型库自动选择。请生成 OpenVSP 模型，"
        "完成 VSPAERO 气动计算、CLmax、巡航升阻比、静稳定裕度、功率需求与续航估算，"
        "并生成设计报告。"
    )
    spec = parse_requirements(prompt)
    req_set = spec.requirement_set if isinstance(spec.requirement_set, dict) else {}
    assert not (req_set.get("conflicts") or [])
    geom = size_aircraft(spec)
    assert float(geom["wing"]["span_m"]) <= 4.8 + 1e-3
    assert float(geom["sizing"]["aspect_ratio"]) >= 9.0 - 1e-3
    atm = standard_atmosphere(spec.altitude_m)
    flow = {
        "velocity_ms": spec.speed_cruise_ms,
        "altitude_m": spec.altitude_m,
        "density_kgm3": atm["density_kgm3"],
        "viscosity_pas": atm["viscosity_pas"],
        "mach": spec.speed_cruise_ms / atm["sound_speed_ms"],
    }
    ac = compute_aero_corrections(spec, geom, flow, {"cl_max": 1.3})
    clmax_eff = float(ac["cl_max_effective"])
    area = float(geom["sizing"]["area_m2"])
    v_stall = math.sqrt(2.0 * spec.mtow_kg * GRAVITY / (atm["density_kgm3"] * area * clmax_eff))
    assert v_stall <= float(spec.stall_speed_max_ms)


def test_all_five_forward_presets_meet_stall_limits():
    presets = [
        dict(configuration="conventional", span_m=4.5, chord_m=0.55, mtow_kg=25.0, cruise_speed_ms=25.0, altitude_m=1000.0, stall_speed_max_ms=13.0, airfoil="NACA2412"),
        dict(configuration="vtail", span_m=4.6, chord_m=0.52, mtow_kg=25.0, cruise_speed_ms=28.0, altitude_m=1500.0, stall_speed_max_ms=13.8, airfoil="NACA2412"),
        dict(configuration="flying_wing", fuselage_enabled=False, winglet_enabled=True, span_m=3.4, chord_m=0.60, mtow_kg=18.0, cruise_speed_ms=28.0, altitude_m=1000.0, stall_speed_max_ms=14.0, airfoil="MH45", sweep_deg=24.0, taper_ratio=0.52),
        dict(configuration="canard", span_m=4.0, chord_m=0.50, mtow_kg=25.0, cruise_speed_ms=28.0, altitude_m=1000.0, stall_speed_max_ms=13.5, airfoil="NACA4412", sweep_deg=8.0),
        dict(configuration="tandem", span_m=3.6, chord_m=0.42, mtow_kg=30.0, cruise_speed_ms=26.0, altitude_m=1000.0, stall_speed_max_ms=13.0, airfoil="NACA4412"),
    ]
    for p in presets:
        cfg = AIConfig.from_dict({"task": "forward", "domain": "aircraft", "mode": "offline", "output_dir": "tmp", "forward_params": p})
        d = Designer(cfg, logger=Logger(echo=False))
        spec = d.apply_forward_params(p)
        geom = size_aircraft(spec, {"_use_mission_sizing": False})
        atm = standard_atmosphere(spec.altitude_m)
        flow = {
            "velocity_ms": spec.speed_cruise_ms,
            "altitude_m": spec.altitude_m,
            "density_kgm3": atm["density_kgm3"],
            "viscosity_pas": atm["viscosity_pas"],
            "mach": spec.speed_cruise_ms / atm["sound_speed_ms"],
        }
        ac = compute_aero_corrections(spec, geom, flow, {"cl_max": 1.3})
        sref = float(geom["sizing"].get("effective_lifting_area_m2") or geom["sizing"]["area_m2"]) if spec.configuration == "tandem" else float(geom["sizing"]["area_m2"])
        v_stall = math.sqrt(2.0 * spec.mtow_kg * GRAVITY / (atm["density_kgm3"] * sref * float(ac["cl_max_effective"])))
        assert v_stall <= float(spec.stall_speed_max_ms), f"{p['configuration']}: {v_stall:.2f} > {spec.stall_speed_max_ms}"


def test_nl_airfoil_design_goal_routes_to_optimize():
    req = parse_airfoil_request("为 Re=300000 的长航时滑翔机设计一个高升阻比翼型，并用 XFOIL 分析")
    assert req["mode"] == "optimize"


def test_forward_configuration_aliases_and_unknown_warning():
    cfg = AIConfig.from_dict({"task": "forward", "domain": "aircraft", "mode": "offline", "output_dir": "tmp"})
    logger = Logger(echo=False)
    d = Designer(cfg, logger=logger)
    assert d.apply_forward_params({"configuration": "v_tail"}).configuration == "vtail"
    assert d.apply_forward_params({"configuration": "flying-wing"}).configuration == "flying_wing"
    assert d.apply_forward_params({"configuration": "tandem_wing"}).configuration == "tandem"
    assert d.apply_forward_params({"configuration": "mystery_box"}).configuration == "conventional"
    assert any("未识别构型" in line for line in logger.tail(20))
