# -*- coding: utf-8 -*-
"""OpenVSP AI R2 三领域嵌入正向设计（整机 / 螺旋桨 / 翼型）后端端到端测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

AI_ROOT = Path(__file__).resolve().parent.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

import ai_design_agent
from ai_design.agent import DesignAgent
from ai_design.config import AIConfig
from ai_design.logging_util import Logger


def test_config_forward_allows_empty_prompt():
    cfg = AIConfig.from_dict({
        "task": "forward",
        "domain": "aircraft",
        "prompt": "",
        "forward_params": {"span_m": 4.2, "chord_m": 0.6},
    })
    cfg._finalize()
    assert cfg.task == "forward"
    assert cfg.domain == "aircraft"
    assert cfg.prompt  # auto-filled readable summary
    assert cfg.forward_params["span_m"] == 4.2


def test_aircraft_forward_quick_and_full_vspaero(tmp_path):
    # 1) 快速建模（含翼梢小翼 + 显式 UIUC 翼型 + 精确展弦比）
    quick_dir = tmp_path / "ac_quick"
    cfg_q = AIConfig.from_dict({
        "task": "forward",
        "domain": "aircraft",
        "output_dir": str(quick_dir),
        "mode": "offline",
        "forward_params": {
            "name": "正向测试固定翼",
            "configuration": "conventional",
            "engine": "electric",
            "span_m": 4.0,
            "chord_m": 0.5,
            "mtow_kg": 22.0,
            "payload_kg": 4.0,
            "cruise_speed_ms": 26.0,
            "altitude_m": 1000.0,
            "airfoil": "clarky",
            "taper_ratio": 0.55,
            "sweep_deg": 6.0,
            "dihedral_deg": 3.0,
            "twist_deg": -1.5,
            "fuselage_enabled": True,
            "fuselage_length_m": 2.6,
            "fuselage_diameter_m": 0.28,
            "winglet_enabled": True,
            "quick_model_only": True,
        },
    })
    cfg_q._finalize()
    res_q = DesignAgent(cfg_q, logger=Logger(log_file=quick_dir / "run.log", echo=False)).run()
    assert res_q["ok"] is True
    assert res_q["quick_model_only"] is True
    assert Path(res_q["model_path"]).is_file()
    geom = res_q["metrics"]["geometry"]
    assert abs(float(geom["wing"]["span_m"]) - 4.0) < 0.02
    assert abs(float(geom["sizing"]["area_m2"]) - 2.0) < 0.02
    assert geom.get("winglet") is not None

    # 2) 完整整机正向设计（OpenVSP + VSPAERO + Word 报告）
    full_dir = tmp_path / "ac_full"
    cfg_f = AIConfig.from_dict({
        "task": "forward",
        "domain": "aircraft",
        "output_dir": str(full_dir),
        "mode": "offline",
        "forward_params": {
            "configuration": "vtail",
            "engine": "electric",
            "span_m": 3.6,
            "chord_m": 0.45,
            "mtow_kg": 18.0,
            "payload_kg": 3.5,
            "cruise_speed_ms": 24.0,
            "altitude_m": 800.0,
            "airfoil": "NACA2412",
            "tail_volume_h": 0.55,
            "tail_volume_v": 0.04,
            "tail_dihedral_deg": 38.0,
            "static_margin_percent": 12.0,
            "aoa_start": -2.0,
            "aoa_end": 8.0,
            "aoa_npts": 5,
            "wake_iters": 2,
            "n_cpu": 4,
            "stability": True,
        },
    })
    cfg_f._finalize()
    res_f = DesignAgent(cfg_f, logger=Logger(log_file=full_dir / "run.log", echo=False)).run()
    assert res_f["ok"] is True
    assert res_f["task"] == "forward"
    assert Path(res_f["model_path"]).is_file()
    assert Path(res_f["report_path"]).is_file()
    assert res_f["metrics"]["aero"]["ld_max"] > 5.0


def test_propeller_forward_quick_and_full_with_shape(tmp_path):
    # 1) 快速建模（共轴 + 外形滑块）
    quick_dir = tmp_path / "prop_quick"
    cfg_q = AIConfig.from_dict({
        "task": "forward",
        "domain": "propeller",
        "output_dir": str(quick_dir),
        "mode": "offline",
        "forward_params": {
            "prop_type": "electric",
            "rotor_config": "coaxial",
            "coaxial_spacing_m": 0.12,
            "airfoil": "naca4412",
            "diameter_m": 0.508,
            "blade_count": 3,
            "pitch_m": 0.254,
            "altitude_m": 500.0,
            "rpm": 3600.0,
            "vinf_ms": 0.0,
            "shape": {"chord_mid": 1.15, "twist_tip": -2.0, "precone_deg": 2.0},
            "quick_model_only": True,
        },
    })
    cfg_q._finalize()
    res_q = DesignAgent(cfg_q, logger=Logger(log_file=quick_dir / "run.log", echo=False)).run()
    assert res_q["ok"] is True
    assert res_q["domain"] == "propeller"
    assert Path(res_q["model_path"]).is_file()
    assert res_q["metrics"]["propeller"]["bemt"]["thrust_n"] > 5.0

    # 2) CLI 端到端完整螺旋桨正向计算（OpenVSP + VSPAERO + Word 报告）
    full_dir = tmp_path / "prop_full"
    job_json = tmp_path / "prop_job.json"
    job_json.write_text(json.dumps({
        "task": "forward",
        "domain": "propeller",
        "output_dir": str(full_dir),
        "mode": "offline",
        "forward_params": {
            "prop_type": "electric",
            "rotor_config": "single",
            "airfoil": "clarky",
            "diameter_m": 0.40,
            "blade_count": 3,
            "pitch_m": 0.20,
            "altitude_m": 500.0,
            "rpm": 4000.0,
            "vinf_ms": 0.0,
            "advanced": {"revs": 1, "steps_per_rev": 16, "n_cpu": 4, "tess_u": 15, "tess_w": 21},
            "shape": {"chord_root": 1.0, "chord_mid": 1.08, "chord_tip": 0.95},
        },
    }, ensure_ascii=False), encoding="utf-8")
    rc = ai_design_agent.main(["--config", str(job_json), "--offline", "--forward"])
    assert rc == 0
    payload = json.loads((full_dir / "result.json").read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert Path(payload["model_path"]).is_file()
    assert Path(payload["report_path"]).is_file()
    assert float(payload["metrics"]["propeller"]["performance"]["thrust_n"]) > 5.0


def test_airfoil_forward_modify_and_xfoil(tmp_path):
    # 1) 快速建模（NACA4 + 后缘襟翼）
    quick_dir = tmp_path / "af_quick"
    cfg_q = AIConfig.from_dict({
        "task": "forward",
        "domain": "airfoil",
        "output_dir": str(quick_dir),
        "mode": "offline",
        "forward_params": {
            "source": "naca4",
            "naca_code": "2412",
            "airfoil_mode": "modify",
            "modify_params": {
                "camber_delta": 0.01,
                "te_flap_enabled": True,
                "te_flap_angle": 8.0,
                "te_hinge_x": 0.75,
            },
            "quick_model_only": True,
        },
    })
    cfg_q._finalize()
    res_q = DesignAgent(cfg_q, logger=Logger(log_file=quick_dir / "run.log", echo=False)).run()
    assert res_q["ok"] is True
    assert Path(res_q["airfoil_dat_path"]).is_file()
    assert Path(res_q["model_path"]).is_file()

    # 2) UIUC 库翼型 + 修型 + 真实 XFOIL 对比 + Word 报告
    full_dir = tmp_path / "af_full"
    cfg_f = AIConfig.from_dict({
        "task": "forward",
        "domain": "airfoil",
        "output_dir": str(full_dir),
        "mode": "offline",
        "forward_params": {
            "source": "library",
            "airfoil_name": "clarky",
            "airfoil_mode": "modify",
            "conditions": {
                "reynolds": 500000,
                "mach": 0.06,
                "ncrit": 9,
                "alpha_start": -2.0,
                "alpha_end": 10.0,
                "alpha_step": 2.0,
                "design_alpha": 4.0,
            },
            "modify_params": {
                "camber_delta": 0.008,
                "thickness_delta": -0.005,
            },
        },
    })
    cfg_f._finalize()
    res_f = DesignAgent(cfg_f, logger=Logger(log_file=full_dir / "run.log", echo=False)).run()
    assert res_f["ok"] is True
    assert res_f["domain"] == "airfoil"
    assert res_f["mode"] == "modify"
    assert Path(res_f["airfoil_dat_path"]).is_file()
    assert Path(res_f["model_path"]).is_file()
    assert Path(res_f["report_path"]).is_file()
    assert float(res_f["metrics"]["airfoil"]["aero"]["ld_max"]) > 40.0
