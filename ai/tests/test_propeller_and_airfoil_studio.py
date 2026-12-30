# -*- coding: utf-8 -*-
"""OpenVSP-R2 螺旋桨与翼型 AI 设计工作室端到端测试（真实 OpenVSP 3.51.3 + VSPAERO + XFOIL 6.99）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

AI_ROOT = Path(__file__).resolve().parent.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from ai_design.agent import DesignAgent
from ai_design.config import AIConfig
from ai_design.domain_router import resolve_domain
from ai_design.logging_util import Logger


def test_domain_router_accuracy():
    # 1. 显式领域覆盖优先
    assert resolve_domain("任意文本", "propeller")[0] == "propeller"
    assert resolve_domain("任意文本", "airfoil")[0] == "airfoil"
    assert resolve_domain("设计一个螺旋桨", "aircraft")[0] == "aircraft"

    # 2. 提及“电动螺旋桨”或“翼型 NACA2412”的整机设计需求绝不误判离 aircraft
    for ac_prompt in (
        "设计一架 50 kg 常规布局电动螺旋桨无人机，采用 NACA 2412 翼型，巡航 35 m/s",
        "设计一架 20 kg 飞翼无人机，反射翼型 MH 60，巡航 28 m/s",
        "设计一架 35 kg 串列翼电动无人机，巡航 30 m/s，静稳定裕度 10%",
    ):
        dom, _ = resolve_domain(ac_prompt, "auto")
        assert dom == "aircraft", f"误路由: {ac_prompt} -> {dom}"

    # 3. 螺旋桨任务准确识别
    for prop_prompt in (
        "设计一个直径 0.4 m、3 叶、桨距 0.2 m、转速 4000 rpm 的电动螺旋桨",
        "需要 15 N 推力，直径 0.4 m、3 叶、4000 rpm，设计一个电动螺旋桨",
        "设计一副共轴双桨，直径 0.5 m，间距 100 mm，转速 3800 rpm",
        "为这架无人机匹配并挂载一具后置推进螺旋桨，目标推力 20 N",
    ):
        dom, _ = resolve_domain(prop_prompt, "auto")
        assert dom == "propeller", f"误路由: {prop_prompt} -> {dom}"

    # 4. 翼型任务准确识别
    for af_prompt in (
        "使用 XFOIL 分析 Clark Y 翼型，雷诺数 50 万，迎角 -4 到 14 度",
        "基于 NACA 2412 翼型，弯度增加 1.5%，后缘襟翼下偏 8 度，输出极线报告",
        "对 MH 60 翼型执行 PARSEC 遗传算法优化，提高升阻比",
        "从 UIUC 翼型库筛选厚度 10%~14%、弯度 2%~4% 的高升阻比翼型",
    ):
        dom, _ = resolve_domain(af_prompt, "auto")
        assert dom == "airfoil", f"误路由: {af_prompt} -> {dom}"

    # 5. 上传 .dat 文件且无整机关键词 -> airfoil
    assert resolve_domain("请帮我分析一下这个文件", "auto", attachments=["C:/tmp/myfoil.dat"])[0] == "airfoil"


def test_airfoil_studio_core_xfoil_parsec_and_vsp3_injection(tmp_path):
    from ai_design.airfoil_studio import (
        analyze_airfoil,
        fit_parsec,
        list_library,
        load_library_airfoil,
        modify_airfoil,
        naca4,
        optimize_airfoil,
        xfoil_status,
    )
    from ai_design.designer import parse_requirements, size_aircraft
    from ai_design.vsp_bridge import VSPBridge

    # 1. XFOIL 与 1647 UIUC 库状态
    st = xfoil_status()
    assert st["ok"] is True
    assert st["library_count"] >= 1600
    lib = list_library(thickness_min=0.10, thickness_max=0.14, limit=10)
    assert lib["filtered"] > 50

    # 2. NACA4 + UIUC + 几何修型（弯度 + 前后缘刚性铰链襟翼）
    af_naca = naca4("2412", n_pts=141)
    assert abs(af_naca.props.max_thickness - 0.12) < 0.005
    af_cy = load_library_airfoil("clarky")
    mod = modify_airfoil(
        af_cy,
        {
            "camber_delta": 0.01,
            "thickness_delta": -0.005,
            "le_flap_enabled": True,
            "le_flap_angle": 6.0,
            "le_hinge_x": 0.15,
            "te_flap_enabled": True,
            "te_flap_angle": 10.0,
            "te_hinge_x": 0.75,
        },
    )
    assert mod.props.max_camber > af_cy.props.max_camber

    # 3. 纯 NumPy LM PARSEC 拟合精度 < 0.003
    params, rec_af, rms = fit_parsec(af_cy, max_nfev=220)
    assert rms < 0.003
    assert abs(rec_af.props.max_thickness - af_cy.props.max_thickness) < 0.01

    # 4. 真实 XFOIL 极线 + 小规模 PARSEC GA 优化
    cond = {"reynolds": 5e5, "mach": 0.0, "alpha_start": 0.0, "alpha_end": 10.0, "alpha_step": 2.0, "design_alpha": 4.0}
    xr = analyze_airfoil(af_cy, cond)
    assert xr["ok"] is True
    assert xr["metrics"]["ld_max"] > 50.0
    assert xr["metrics"]["cl_max"] > 1.0

    ga_opt = optimize_airfoil(af_cy, cond, {"population_size": 4, "generations": 1, "seed": 7, "timeout_s": 40.0})
    assert ga_opt["ok"] is True
    assert ga_opt["best"]["coords"]

    # 5. 通过 DesignAgent 端到端运行：把修型翼型写入真实参考飞机 .vsp3
    ac_dir = tmp_path / "base_ac"
    ac_dir.mkdir()
    sp = parse_requirements("设计一架 25 kg 常规布局无人机，巡航 25 m/s")
    geom = size_aircraft(sp)
    bridge = VSPBridge(logger=Logger(echo=False))
    bridge.build_geometry(geom)
    base_vsp3 = ac_dir / "base_uav.vsp3"
    bridge.save_vsp3(base_vsp3)

    out_dir = tmp_path / "airfoil_agent_run"
    cfg = AIConfig(
        prompt="基于 Clark Y 翼型，弯度增加 1%，雷诺数 50 万，设计迎角 4 度，并替换参考模型主翼翼型",
        output_dir=str(out_dir),
        mode="offline",
        domain="auto",
        case_model=str(base_vsp3),
    )
    cfg._finalize()
    agent = DesignAgent(cfg, logger=Logger(log_file=out_dir / "run.log", echo=False))
    res = agent.run()
    assert res["ok"] is True
    assert res["domain"] == "airfoil"
    assert Path(res["airfoil_dat_path"]).is_file()
    assert Path(res["model_path"]).is_file()
    assert Path(res["report_path"]).is_file()
    assert "base_uav" in Path(res["model_path"]).name


def test_propeller_studio_bemt_vspaero_inverse_coaxial_and_aircraft_mount(tmp_path):
    from ai_design.designer import parse_requirements, size_aircraft
    from ai_design.propeller_studio import evaluate_bemt, parse_propeller_nl, presize_propeller
    from ai_design.vsp_bridge import VSPBridge

    # 1. BEMT 悬停 / 前飞 / 共轴一致性检查
    b_single = evaluate_bemt(0.4, 3, 0.2, 4000.0, altitude_m=500.0, prop_type="electric", rotor_config="single")
    b_coax = evaluate_bemt(0.4, 3, 0.2, 4000.0, altitude_m=500.0, prop_type="electric", rotor_config="coaxial", coaxial_spacing_m=0.08)
    b_cruise = evaluate_bemt(0.4, 3, 0.28, 5000.0, altitude_m=500.0, vinf_ms=18.0, prop_type="electric")
    assert b_single["ok"] and b_single["thrust_n"] > 8.0
    assert b_coax["num_rotors"] == 2 and b_coax["thrust_n"] > b_single["thrust_n"] * 1.5
    assert b_cruise["eta"] > 0.40

    # 2. 自然语言目标反推 + BEMT 预估
    nl = parse_propeller_nl("需要 12 N 推力，直径 0.4 m、3 叶、4000 rpm，设计一个电动螺旋桨")
    assert nl["intent"] == "inverse"
    pre = presize_propeller(nl["constraints"])
    assert pre.get("feasible") is True and pre["design"]["diameter_m"] > 0

    # 3. 通过 DesignAgent 自动路由运行真实 OpenVSP+VSPAERO 目标推力反推 + 整机挂载
    ac_dir = tmp_path / "mount_ac"
    ac_dir.mkdir()
    sp = parse_requirements("设计一架 20 kg 常规布局无人机，巡航 25 m/s")
    bridge = VSPBridge(logger=Logger(echo=False))
    bridge.build_geometry(size_aircraft(sp))
    ac_vsp3 = ac_dir / "uav_for_prop.vsp3"
    bridge.save_vsp3(ac_vsp3)

    out_inv = tmp_path / "prop_inverse_mount"
    cfg = AIConfig(
        prompt="需要 12 N 推力，直径 0.4 m、3 叶、4000 rpm、海拔 500 m，设计一个电动螺旋桨并挂载到参考飞机机头",
        output_dir=str(out_inv),
        mode="offline",
        domain="auto",
        case_model=str(ac_vsp3),
        vsp={"n_cpu": 4},
    )
    cfg._finalize()
    agent = DesignAgent(cfg, logger=Logger(log_file=out_inv / "run.log", echo=False))
    res = agent.run()
    assert res["ok"] is True
    assert res["domain"] == "propeller"
    assert res["mode"] == "inverse"
    perf = res["metrics"]["propeller"]["performance"]
    assert 9.0 <= float(perf["thrust_n"]) <= 15.5
    assert Path(res["report_path"]).is_file()
    assert Path(res["model_path"]).is_file()
    assert "with_prop" in Path(res["model_path"]).name
    # 校验合并模型里同时存在 Wing 和 Propeller 几何
    vsp = bridge.vsp
    vsp.ClearVSPModel()
    vsp.ReadVSPFile(str(res["model_path"]))
    types = {vsp.GetGeomTypeName(g) for g in vsp.FindGeoms()}
    assert "Wing" in types and ("Propeller" in types or "Prop" in types)

    # 4. 共轴双桨真实 OpenVSP 建模 + 遗传算法优化核心（快速预算）
    from ai_design.propeller_studio import build_propeller, optimize_design

    coax_dir = tmp_path / "coaxial_build"
    coax_dir.mkdir()
    built_coax = build_propeller(
        {
            "prop_type": "electric",
            "rotor_config": "coaxial",
            "coaxial_spacing_m": 0.12,
            "diameter_m": 0.45,
            "blade_count": 2,
            "pitch_m": 0.22,
            "rpm": 4200.0,
            "altitude_m": 0.0,
            "airfoil": "auto",
            "advanced": {"vinf_ms": 0.0, "revs": 1, "steps_per_rev": 16, "n_cpu": 4},
        },
        str(coax_dir),
    )
    assert Path(built_coax["vsp3"]).is_file()
    vsp.ClearVSPModel()
    vsp.ReadVSPFile(str(built_coax["vsp3"]))
    prop_geoms = [g for g in vsp.FindGeoms() if vsp.GetGeomTypeName(g) in ("Propeller", "Prop")]
    assert len(prop_geoms) >= 2

    ga_work = tmp_path / "prop_ga"
    ga_work.mkdir()
    ga_res = optimize_design(
        {
            "diameter_m": 0.40,
            "blade_count": 3,
            "pitch_m": 0.20,
            "rpm": 4000.0,
            "altitude_m": 500.0,
            "prop_type": "electric",
            "rotor_config": "single",
            "airfoil": "auto",
        },
        {
            "objective": "max_fom",
            "population_size": 3,
            "generations": 1,
            "max_evals": 3,
            "n_cpu": 4,
        },
        work_root=ga_work,
    )
    assert ga_res.get("ok") is True
    best = ga_res.get("best") or {}
    assert best.get("design") and best.get("prediction")
    assert float(best["prediction"]["thrust_n"]) > 0.0

    # 5. 验证翼型可直接注入螺旋桨 .vsp3（OpenVSP Propeller 类型）
    from ai_design.airfoil_studio import build_airfoil_vsp3, naca4

    af_prop_dir = tmp_path / "af_on_prop"
    af_prop_dir.mkdir()
    af_test = naca4("2412")
    af_dat = af_prop_dir / "naca2412.dat"
    af_test.save(af_dat)
    vsp3_prop_af, note_prop_af = build_airfoil_vsp3(
        af_test, af_dat, af_prop_dir, case_vsp3=Path(built_coax["vsp3"])
    )
    assert vsp3_prop_af and Path(vsp3_prop_af).is_file()
    assert "Propeller" in note_prop_af


def test_tools_airfoil_xfoil_executor(tmp_path):
    from ai_design.designer import Designer
    from ai_design.tools import ToolExecutor

    cfg = AIConfig(prompt="设计一架 25 kg 无人机", output_dir=str(tmp_path / "t"), mode="offline")
    cfg._finalize()
    logger = Logger(echo=False)
    executor = ToolExecutor(Designer(cfg, logger), logger)
    res = executor.execute("openvsp_analyze_airfoil_xfoil", {"airfoil": "NACA 2412", "reynolds": 5e5})
    assert res["ok"] is True
    assert res["metrics"]["ld_max"] > 40.0
