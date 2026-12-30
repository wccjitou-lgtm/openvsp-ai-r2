"""动稳定性与操纵性模块端到端测试（快速估算 + 真实 OpenVSP/VSPAERO -stab + Word 报告 + UI 数据交换）。"""

from __future__ import annotations

import json
from pathlib import Path

from ai_design.agent import DesignAgent
from ai_design.config import AIConfig
from ai_design.dynamic_stability import (
    DISTURBANCE_TYPES,
    MODE_KEYS,
    analyze_dynamic_stability,
    generate_dynamics_figures,
    save_dynamics_artifacts,
)
from ai_design.logging_util import Logger


def test_fast_dynamic_stability_all_disturbances(tmp_path: Path):
    """验证快速参数估算对 5 种扰动类型与手动惯量覆盖均能给出合理五模态与时域响应。"""
    fwd = {
        "configuration": "conventional",
        "span_m": 4.5,
        "chord_m": 0.55,
        "mtow_kg": 25.0,
        "cruise_speed_ms": 25.0,
        "altitude_m": 1000.0,
        "dihedral_deg": 3.0,
        "fuselage_length_m": 2.8,
        "tail_volume_h": 0.55,
        "tail_volume_v": 0.04,
        "static_margin_percent": 10.0,
    }
    for dtype in DISTURBANCE_TYPES:
        res = analyze_dynamic_stability(
            forward_params=fwd,
            disturbance={"type": dtype, "amplitude": 5.0, "pulse_width_s": 0.35, "sim_time_s": 8.0},
            inertia_override={"ix": 18.0, "iy": 9.0, "iz": 26.0},
        )
        assert res["ok"] is True
        assert res["analysis_mode"] == "fast_empirical"
        assert res["inertia_kgm2"]["source"] == "user_override"
        assert abs(res["inertia_kgm2"]["ix"] - 18.0) < 1e-6
        assert set(res["modes"].keys()) == set(MODE_KEYS)
        assert res["modes"]["short_period"]["stable"] is True
        assert res["modes"]["roll"]["time_constant_s"] > 0.0
        resp = res["response"]
        assert len(resp["t"]) >= 100
        assert resp["duration_s"] == 8.0

    # 验证导出 CSV / MD / UI 文本与 matplotlib 报告插图
    artifacts = save_dynamics_artifacts(res, tmp_path)
    for k in ("dynamics_json", "dynamics_ui", "dynamics_csv", "dynamics_md"):
        assert Path(artifacts[k]).is_file(), f"missing artifact: {k}"
    ui_text = Path(artifacts["dynamics_ui"]).read_text(encoding="utf-8")
    assert "mode=short_period|" in ui_text
    assert "mode=dutch_roll|" in ui_text
    assert "pt=0.0000|" in ui_text
    figs = generate_dynamics_figures(res, tmp_path / "figures")
    assert Path(figs["fig_dyn_poles"]).is_file()
    assert Path(figs["fig_dyn_response"]).is_file()


def test_real_vspaero_high_fidelity_dynamics_task(tmp_path: Path):
    """端到端运行 task='dynamics'：真实 OpenVSP 建模 → VSPAERO -stab → 五模态 + UI 文件 + Word 报告。"""
    cfg = AIConfig.from_dict({
        "task": "dynamics",
        "domain": "aircraft",
        "offline": True,
        "output_dir": str(tmp_path / "dyn_run"),
        "forward_params": {
            "name": "高保真动稳验证常规机",
            "configuration": "conventional",
            "engine": "electric",
            "span_m": 4.2,
            "chord_m": 0.50,
            "mtow_kg": 25.0,
            "payload_kg": 5.0,
            "cruise_speed_ms": 26.0,
            "altitude_m": 1000.0,
            "stall_speed_max_ms": 12.0,
            "airfoil": "NACA2412",
            "cg_mode": "static_margin",
            "static_margin_percent": 11.0,
            "tail_volume_h": 0.58,
            "tail_volume_v": 0.045,
            "fuselage_enabled": True,
            "taper_ratio": 0.60,
            "sweep_deg": 3.0,
            "dihedral_deg": 3.5,
            "aoa_start": -2.0,
            "aoa_end": 8.0,
            "aoa_npts": 4,
            "wake_iters": 2,
            "n_cpu": 4,
            "stability": True,
        },
        "dynamics_params": {
            "disturbance": {
                "type": "elevator_pulse",
                "amplitude": 5.0,
                "pulse_width_s": 0.35,
                "sim_time_s": 10.0,
            },
            "manual_inertia": False,
        },
    })
    cfg._finalize()
    assert cfg.task == "dynamics"
    assert cfg.prompt

    logger = Logger(log_file=tmp_path / "dyn_run" / "test.log")
    result = DesignAgent(cfg, logger=logger).run()

    assert result["ok"] is True, f"dynamics run failed: {result.get('error')}"
    assert result["task"] == "dynamics"
    assert Path(result["model_path"]).is_file()
    assert Path(result["report_path"]).is_file()
    assert Path(result["dynamics_ui_path"]).is_file()
    assert Path(result["dynamics_csv_path"]).is_file()
    assert Path(result["dynamics_md_path"]).is_file()

    dyn = result["metrics"]["dynamic_stability"]
    assert dyn["ok"] is True
    assert dyn["analysis_mode"] == "vspaero_high_fidelity"
    # 核心模态应来自真实 VSPAERO .stab 导数
    assert dyn["modes"]["short_period"]["source"] == "vspaero"
    assert dyn["modes"]["roll"]["source"] == "vspaero"
    assert dyn["modes"]["dutch_roll"]["source"] == "vspaero"
    assert dyn["modes"]["short_period"]["stable"] is True
    assert dyn["modes"]["roll"]["stable"] is True
    assert dyn["modes"]["dutch_roll"]["stable"] is True

    # 验证 UI 交换文件与 Word 报告确实包含动稳定性表格与插图
    ui_content = Path(result["dynamics_ui_path"]).read_text(encoding="utf-8")
    assert "analysis_mode=vspaero_high_fidelity" in ui_content
    assert "|vspaero|" in ui_content

    from docx import Document
    doc = Document(result["report_path"])
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "动稳定性五模态分析" in full_text
    assert "s 平面特征根分布图" in full_text
    assert "受迫扰动时间响应曲线" in full_text
    assert (Path(result["report_path"]).parent / "figures" / "fig_dyn_poles.png").is_file()
    assert (Path(result["report_path"]).parent / "figures" / "fig_dyn_response.png").is_file()
