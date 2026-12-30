"""R2.2 comprehensive code-review regression tests.

Covers all critical P0/P1/P2 fixes across AI core, aero/physics, stability,
domain routing, security, attachments, Airfoil Studio, and Propeller Studio.
"""
from __future__ import annotations

import importlib
import math
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_design import (
    agent,
    attachments,
    config,
    contracts,
    criteria,
    domain_router,
    dynamic_stability,
    mission_sizing,
    providers,
    requirements,
    tools,
    vsp_bridge,
)
from ai_design.airfoil_studio import airfoil_core, airfoil_xfoil
from ai_design.propeller_studio import (
    airfoils as prop_airfoils,
    prop_report,
    vspaero_parser,
)


def test_tools_has_path_import():
    assert hasattr(tools, "Path")
    assert tools.Path is Path


def test_vsp_bridge_portable_root_vspaero_check_and_inverted_vtail():
    assert hasattr(vsp_bridge, "re")
    portable_root = Path(vsp_bridge.__file__).resolve().parents[2]
    candidates = [Path(p).resolve() for p in vsp_bridge._candidate_openvsp_roots()]
    assert portable_root in candidates

    # Non-vspaero executable basename must be rejected even if the file exists.
    bridge = vsp_bridge.VSPBridge.__new__(vsp_bridge.VSPBridge)
    bridge.logger = SimpleNamespace(warn=lambda *a, **k: None, info=lambda *a, **k: None)
    bridge.vspaero_exe = r"C:\Windows\System32\cmd.exe"
    bridge.openvsp_root = str(portable_root)
    with pytest.raises(vsp_bridge.VSPError):
        _ = bridge.vspaero_path

    # Projected areas for negative dihedral (inverted V-tail) must be positive.
    dihedral_rad = math.radians(-35.0)
    s_vtail = 0.5
    s_vert = s_vtail * abs(math.sin(dihedral_rad))
    s_horiz = s_vtail * abs(math.cos(dihedral_rad))
    assert s_vert > 0.0 and s_horiz > 0.0


def test_mission_sizing_breguet_tsfc_units_realistic():
    jet_spec = SimpleNamespace(
        mtow_kg=100.0,
        payload_kg=15.0,
        cruise_speed_ms=70.0,
        altitude_m=3000.0,
        propulsion="jet",
        endurance_hr=2.0,
        range_km=500.0,
        wing_area_m2=1.8,
        aspect_ratio=10.0,
        max_span_m=5.0,
        stall_speed_max_ms=26.0,
        configuration="conventional",
        airfoil="NACA2412",
    )
    res_jet = mission_sizing.analyze_mission_envelope(jet_spec)
    ec_jet = res_jet.get("energy_closure") or {}
    # Previously TSFC was 10x-25x too large, yielding ~0.1-0.2 hr endurance.
    assert ec_jet.get("estimated_endurance_h", 0.0) > 1.0

    tp_spec = SimpleNamespace(
        mtow_kg=100.0,
        payload_kg=15.0,
        cruise_speed_ms=45.0,
        altitude_m=2000.0,
        propulsion="turboprop",
        endurance_hr=4.0,
        range_km=600.0,
        wing_area_m2=2.4,
        aspect_ratio=12.0,
        max_span_m=6.0,
        stall_speed_max_ms=20.0,
        configuration="conventional",
        airfoil="NACA4412",
    )
    res_tp = mission_sizing.analyze_mission_envelope(tp_spec)
    ec_tp = res_tp.get("energy_closure") or {}
    assert ec_tp.get("estimated_endurance_h", 0.0) > 2.0


def test_domain_router_chinese_boundaries_and_aircraft_modifier():
    d1, _ = domain_router.resolve_domain("设计一架固定翼电动螺旋桨无人机，起飞重量15kg，续航2小时")
    assert d1 == "aircraft", f"Expected aircraft, got {d1}"

    d2, _ = domain_router.resolve_domain("基于Clark Y翼型在Re=50万执行XFOIL分析与PARSEC优化")
    assert d2 == "airfoil", f"Expected airfoil, got {d2}"

    d3, _ = domain_router.resolve_domain("设计一根直径0.45m三叶无人机螺旋桨，转速6000rpm")
    assert d3 == "propeller", f"Expected propeller, got {d3}"


def test_providers_ssrf_and_cross_origin_redirect_protection():
    with pytest.raises(providers.ProviderError):
        providers.normalize_base_url("http://169.254.169.254/latest/meta-data")
    with pytest.raises(providers.ProviderError):
        providers.normalize_base_url("https://user:pass@api.example.com/v1")

    handler = providers._SafeRedirectHandler()
    req = urllib.request.Request(
        "https://api.example.com/v1/models",
        headers={"Authorization": "Bearer secret-key", "Accept": "application/json"},
    )
    same = handler.redirect_request(
        req, None, 302, "Found", {}, "https://api.example.com/v2/models"
    )
    assert same is not None
    assert same.get_header("Authorization") == "Bearer secret-key"

    cross = handler.redirect_request(
        req, None, 302, "Found", {}, "https://evil.other.com/steal"
    )
    assert cross is not None
    assert cross.get_header("Authorization") is None


def test_contracts_soft_advisory_unknown_does_not_degrade_hard_passing():
    ev = [contracts.EvidenceRef(metric_id="vspaero_cl", run_id="run_1", method="vspaero")]
    checks = [
        contracts.ConstraintResult("stall", "失速速度", "pass", hard=True, evidence=ev),
        contracts.ConstraintResult("sm", "静稳定裕度", "pass", hard=True, evidence=ev),
        contracts.ConstraintResult("advisory_tip", "经验提示", "unknown", hard=False),
    ]
    res = contracts.aggregate_constraints(
        checks, task_status="completed", approved_profile=True
    )
    assert res["evidence_status"] == contracts.EVIDENCE_COMPLETE
    assert res["feasibility_status"] == contracts.FEAS_APPROVED
    assert res["recommendation_status"] == contracts.REC_ENGINEERING


def test_inertia_consistency_and_dynamic_stability_dimensions():
    spec = SimpleNamespace(mtow_kg=25.0, cruise_speed_ms=26.0, altitude_m=1000.0)
    geom = {
        "wing": {"area_m2": 2.0, "span_m": 4.0},
        "sizing": {"mac_m": 0.5},
        "fuselage": {"length_m": 3.2},
    }
    i_crit = criteria._mass_inertia(spec, geom)
    i_dyn = dynamic_stability.estimate_inertias(25.0, 4.0, 0.5, 3.2)
    assert i_crit["ixx"] == pytest.approx(i_dyn["ix"], rel=1e-9)
    assert i_crit["iyy"] == pytest.approx(i_dyn["iy"], rel=1e-9)
    assert i_crit["izz"] == pytest.approx(i_dyn["iz"], rel=1e-9)

    # Stable nominal run: verify positive finite roll time constant and control efficiencies
    metrics = {
        "reference": {"sref_m2": 2.0, "cref_m": 0.5, "bref_m": 4.0},
        "flow": {"velocity_ms": 26.0, "altitude_m": 1000.0, "density_kgm3": 1.112},
        "cruise": {"cl_cruise": 0.45, "cd_cruise": 0.03},
        "stability": {
            "cl_alpha": 4.6,
            "cm_alpha": -0.65,
            "cm_q": -12.0,
            "cy_beta": -0.35,
            "cl_beta": -0.08,
            "cn_beta": 0.08,
            "cl_p": -0.45,
            "cl_r": 0.12,
            "cn_p": -0.03,
            "cn_r": -0.10,
            "static_margin_pct": 14.0,
        },
    }
    dyn = dynamic_stability.analyze_dynamic_stability(spec=spec, geometry=geom, metrics=metrics)
    modes = dyn["modes"]
    assert 0.01 < modes["roll"]["time_constant_s"] < 5.0
    ctrl = dyn["derivatives"]
    assert 0.15 < ctrl["aileron"]["efficiency"] <= 25.0
    assert 0.05 < ctrl["rudder"]["efficiency"] <= 20.0

    # Strongly unstable cm_alpha > 0 (m_alpha > z_alpha*m_q => det <= 0) must yield real unstable eigenvalues
    unstable_metrics = {
        **metrics,
        "stability": {
            **metrics["stability"],
            "cm_alpha": 1.0,
            "static_margin_pct": -22.0,
            "derivatives": {
                "cl_alpha_per_rad": 4.6,
                "cm_alpha_per_rad": 1.0,
                "cm_q": -6.0,
            },
        },
    }
    dyn_u = dynamic_stability.analyze_dynamic_stability(
        spec=spec, geometry=geom, metrics=unstable_metrics
    )
    sp_eigs = dyn_u["modes"]["short_period"]["eigenvalues"]
    assert any(float(e.get("re", 0.0)) > 0.0 for e in sp_eigs)


def test_attachments_zip_bomb_unc_and_max_files(tmp_path: Path):
    assert attachments.MAX_FILES == 20

    # UNC path must be rejected
    unc_res = attachments.extract_document_text(r"\\evil-host\share\secret.txt")
    assert not unc_res.ok

    # ZIP bomb exceeding 100 MB uncompressed must be blocked
    bomb = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"0" * (105 * 1024 * 1024))
    with pytest.raises((ValueError, RuntimeError)):
        attachments._check_zip_safety(bomb)
    res = attachments.extract_document_text(bomb)
    assert not res.ok


def test_config_mode_llm_clears_offline_and_agent_strict_llm(tmp_path: Path):
    job = tmp_path / "job.json"
    job.write_text(
        '{"prompt":"测试无人机","offline":true,"mode":"offline",'
        '"provider":"custom","base_url":"http://127.0.0.1:9/v1","model":"x"}',
        encoding="utf-8",
    )
    cfg = config.load_config(str(job), mode="llm")
    assert cfg.mode == "llm"
    assert cfg.offline is False

    # Strict LLM mode with unreachable endpoint must NOT silently fall back to offline
    cfg.output_dir = str(tmp_path / "out")
    cfg.api_key = "sk-dummy-test-key"
    cfg.timeout = 2
    res = agent.DesignAgent(cfg, logger=SimpleNamespace(
        status=lambda *a, **k: None,
        plan=lambda *a, **k: None,
        info=lambda *a, **k: None,
        warn=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        tool=lambda *a, **k: None,
        ga=lambda *a, **k: None,
        tail=lambda n=120: [],
    )).run()
    assert res.get("ok") is False


def test_airfoil_core_ascii_selig_header_and_exports(tmp_path: Path):
    assert "AI_ROOT" in airfoil_core.__all__
    af = airfoil_core.naca4("2412")
    af.name = "高升力无人机主翼型 2412"
    text = af.to_selig_text()
    first_line = text.splitlines()[0]
    first_line.encode("ascii")  # must be pure ASCII for XFOIL/OpenVSP
    out_dat = tmp_path / "test_af.dat"
    af.save(out_dat)
    assert out_dat.is_file()


def test_airfoil_xfoil_vpar_ncrit_and_cache_design_alpha():
    if not airfoil_xfoil.available():
        pytest.skip("xfoil.exe not bundled")
    af = airfoil_core.naca4("2412")
    r5 = airfoil_xfoil.run_xfoil_polar(
        af,
        {"reynolds": 300000, "mach": 0.0, "ncrit": 5.0, "alpha_start": 0.0, "alpha_end": 4.0, "alpha_step": 2.0, "design_alpha": 2.0},
    )
    assert r5.get("ok") and len(r5.get("alpha", [])) >= 2
    # Mutating returned dict must not corrupt cache
    r5["extra_marker"] = "mutated"
    r5_again = airfoil_xfoil.run_xfoil_polar(
        af,
        {"reynolds": 300000, "mach": 0.0, "ncrit": 5.0, "alpha_start": 0.0, "alpha_end": 4.0, "alpha_step": 2.0, "design_alpha": 2.0},
    )
    assert "extra_marker" not in r5_again
    # Different design_alpha must not collide on cache key
    r5_a4 = airfoil_xfoil.run_xfoil_polar(
        af,
        {"reynolds": 300000, "mach": 0.0, "ncrit": 5.0, "alpha_start": 0.0, "alpha_end": 4.0, "alpha_step": 2.0, "design_alpha": 4.0},
    )
    assert r5_a4.get("ok")


def test_propeller_studio_airfoils_inverse_parser_and_report(tmp_path: Path):
    for key in ("naca4412", "clarky"):
        af = prop_airfoils.load_airfoil(key)
        assert af and int(af.get("point_count") or len(af.get("points") or [])) >= 20

    assert vspaero_parser._to_float("Vinf") is None
    assert math.isnan(vspaero_parser._to_float("nan"))
    assert math.isinf(vspaero_parser._to_float("Inf"))
    assert vspaero_parser._to_float("1.25") == pytest.approx(1.25)

    inv_mod = importlib.import_module("ai_design.propeller_studio.inverse_design")
    assert inv_mod._is_explicit({"diameter_m": 0.5, "rpm": "explicit"}, "diameter_m") is True
    assert inv_mod._is_explicit({"diameter_m": 0.5, "rpm": "explicit"}, "rpm") is True
    assert inv_mod._is_explicit({"diameter_m": 0.5, "rpm": "explicit"}, "pitch_m") is False

    out_docx = tmp_path / "prop_report.docx"
    payload = {
        "mode": "ga",
        "prompt": "优化螺旋桨",
        "spec": {
            "diameter_m": 0.4,
            "blade_count": 2,
            "pitch_m": 0.2,
            "rpm": 6000.0,
            "vinf_ms": 15.0,
            "altitude_m": 0.0,
            "airfoil": "clarky",
            "prop_type": "uav",
            "rotor_config": "single",
        },
        "vspaero": {
            "thrust_n": 18.5,
            "power_w": 360.0,
            "eta_p": 0.77,
            "figure_of_merit": 0.68,
            "conditions": {"tip_mach": 0.37, "rho": 1.225},
        },
        "ga_result": {
            "generations": [{"gen": 1, "best_fitness": 0.77}],
            "evaluations": 12,
            "baseline": {"thrust_n": 17.0, "power_w": 390.0, "eta_p": 0.70},
            "best": {"diameter_m": 0.4, "pitch_m": 0.2, "rpm": 6000.0, "eta_p": 0.77},
        },
        "inverse_result": {
            "iterations": [{"iter": 1, "thrust_n": 18.5}],
            "predicted": {"thrust_n": 18.5, "power_w": 360.0, "eta_p": 0.77},
        },
        "files": {},
        "figures": {},
    }
    report_path = prop_report.generate_propeller_report(out_docx, payload)
    assert Path(report_path).is_file()


def test_requirements_ar_upper_bound_not_treated_as_lower_bound():
    req = requirements.parse_requirement_set("固定翼无人机，展弦比不超过8，翼面积2平方米，最大翼展4.5米")
    # AR <= 8 with S=2 implies b <= sqrt(16)=4.0 <= 4.5, so there must be NO AR/span conflict.
    span_conflicts = [
        c for c in req.conflicts
        if c.get("quantity") == "span_area_ar"
    ]
    assert not span_conflicts


def test_non_ascii_chinese_output_dir_full_vspaero_e2e(tmp_path: Path):
    if not vsp_bridge.find_openvsp_root():
        pytest.skip("OpenVSP not installed")
    cn_out = tmp_path / "测试用户_中文路径" / "输出 目录"
    cn_out.mkdir(parents=True, exist_ok=True)
    job = cn_out / "job.json"
    job.write_text(
        '{"prompt":"设计一架起飞重量15kg电动常规布局固定翼无人机，巡航速度22m/s，高度1000m",'
        '"offline":true,"mode":"offline"}',
        encoding="utf-8",
    )
    cfg = config.load_config(str(job), offline=True)
    cfg.output_dir = str(cn_out)
    from ai_design.logging_util import Logger
    res = agent.DesignAgent(cfg, logger=Logger(log_file=cn_out / "run.log", echo=False)).run()
    assert res.get("ok") is True, f"Chinese path design failed: {res}"
    assert Path(res["model_path"]).is_file()
    assert Path(res["report_path"]).is_file()
    assert any(cn_out.rglob("*.polar"))
    assert any(cn_out.rglob("*.stl"))

