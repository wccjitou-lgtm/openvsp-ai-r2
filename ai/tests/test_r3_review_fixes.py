"""Regression tests covering all R2.3 review defects fixed in R3 (B01-B04, H01-H04, C04)."""
from __future__ import annotations

import math
import numpy as np
import pytest

from ai_design.airfoil_studio import airfoil_core, airfoil_optimizer, airfoil_xfoil
from ai_design.designer import DesignSpec, Designer, parse_requirements, size_aircraft
from ai_design.dynamic_stability import analyze_dynamic_stability
from ai_design.ga_optimizer import genome_to_optimization
from ai_design.propeller_studio import nl_parser, prop_designer
from ai_design.config import AIConfig
from ai_design.logging_util import Logger


def _seg_strict_intersections(pts: list[list[float]]) -> list[tuple[int, int]]:
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    hits = []
    n_seg = len(pts) - 1
    for i in range(n_seg):
        for j in range(i + 2, n_seg):
            if i == 0 and j == n_seg - 1:
                continue  # closed TE vertex meets within floating-point tolerance
            p1, p2, p3, p4 = pts[i], pts[i + 1], pts[j], pts[j + 1]
            c1, c2 = cross(p1, p2, p3), cross(p1, p2, p4)
            c3, c4 = cross(p3, p4, p1), cross(p3, p4, p2)
            if (c1 * c2 < 0) and (c3 * c4 < 0):
                hits.append((i, j))
    return hits


@pytest.mark.parametrize("text,expected_op", [
    ("推力不小于 100 N", "ge"),
    ("推力不要小于 100 N", "ge"),
    ("推力至少 100 N", "ge"),
    ("推力不低于 100 N", "ge"),
    ("推力不大于 100 N", "le"),
    ("推力不超过 100 N", "le"),
    ("推力小于 100 N", "le"),
    ("推力大于 100 N", "ge"),
])
def test_b01_propeller_inequality_parsing(text: str, expected_op: str):
    res = nl_parser.parse_propeller_nl(text, use_llm=False)
    item = res["constraints"]["target_thrust_n"]
    assert item["op"] == expected_op
    assert item["value"] == pytest.approx(100.0)


def test_b01_target_checks_ge_fails_when_below():
    checks, _ = prop_designer._target_checks(
        {"target_thrust_n": 100.0},
        {"target_thrust_n": {"op": "ge", "value": 100.0}},
        {"thrust_n": 15.76235, "power_w": 122.6},
        solver_ok=True,
        ga=None,
    )
    assert checks["thrust_n"]["op"] == "ge"
    assert checks["thrust_n"]["met"] is False


def test_b02_span_operator_preserved_and_conflicts_fail():
    spec_eq = parse_requirements("设计一架常规布局电动固定翼飞机，起飞重量 25 kg，巡航速度 25 m/s，翼展为 5 m，机翼面积 2 m²，采用 NACA 4412。")
    assert spec_eq.span_operator == "eq"
    assert spec_eq.max_span_m == pytest.approx(5.0)

    spec_conflict = parse_requirements("设计一架常规布局电动固定翼飞机，起飞重量 25 kg，海拔 1000 m，巡航速度 25 m/s，翼展不超过 3 m，机翼面积 2 m²，展弦比至少 8，主翼采用 NACA 4412。")
    assert spec_conflict.span_operator == "le"
    assert spec_conflict.requirement_set["conflicts"]


def test_b03_metrics_from_polar_does_not_clip_out_of_range():
    alpha = np.array([0.0, 1.0, 2.0, 3.0, 4.0])
    cl = np.array([0.2, 0.35, 0.5, 0.62, 0.75])
    cd = np.array([0.006, 0.0065, 0.007, 0.0078, 0.0085])
    cm = np.array([-0.05, -0.055, -0.06, -0.062, -0.064])
    res = airfoil_xfoil.metrics_from_polar(
        alpha, cl, cd, cm,
        {"reynolds": 5e5, "alpha_start": 0, "alpha_end": 4, "alpha_step": 1, "design_alpha": 8.0},
        already_sanitized=True,
    )
    assert res["ok"] is True
    m = res["metrics"]
    assert m["design_point_available"] is False
    assert m["design_alpha_requested"] == pytest.approx(8.0)
    assert m["design_alpha_effective"] is None
    assert m["cl_design"] is None and m["ld_design"] is None and m["cm_design"] is None
    # Optimizer fitness rejects missing/mismatched design points.
    assert airfoil_optimizer._fitness(m, airfoil_optimizer.DEFAULT_WEIGHTS, expected_alpha=8.0) < -1e5


def test_b04_divergent_roll_mode_diverges_in_time_domain():
    base_kwargs = dict(
        spec=DesignSpec(mtow_kg=25.0, speed_cruise_ms=25.0, altitude_m=1000.0, static_margin=0.10),
        geometry={"configuration": "conventional", "wing": {"span_m": 3.5, "area_m2": 1.8}, "sizing": {"span_m": 3.5, "area_m2": 1.8, "mac_m": 0.52}},
        disturbance={"type": "aileron_pulse", "amplitude": 5.0, "pulse_width_s": 1.0, "sim_time_s": 5.0},
    )
    m_stable = {"stability": {"derivatives": {"cl_alpha_per_rad": 5.0, "cm_alpha_per_rad": -0.5, "cm_q": -6.0, "cl_p": -0.12}}}
    m_unstable = {"stability": {"derivatives": {"cl_alpha_per_rad": 5.0, "cm_alpha_per_rad": -0.5, "cm_q": -6.0, "cl_p": 0.12}}}

    r_s = analyze_dynamic_stability(metrics=m_stable, **base_kwargs)
    r_u = analyze_dynamic_stability(metrics=m_unstable, **base_kwargs)

    assert r_s["modes"]["roll"]["stable"] is True
    assert r_u["modes"]["roll"]["stable"] is False
    assert r_u["modes"]["roll"]["sigma"] > 0
    assert r_u["response"]["roll_divergent"] is True
    assert r_s["response"]["roll_divergent"] is False
    assert r_s["response"]["p_dps"] != r_u["response"]["p_dps"]
    assert abs(r_u["response"]["p_dps"][-1]) > abs(r_s["response"]["p_dps"][-1])


def test_h01_ga_tail_scale_applied_once():
    spec = DesignSpec(mtow_kg=25.0, wing_area_m2=2.0, aspect_ratio=8.0, configuration="conventional", tail_scale_h=1.0, tail_scale_v=1.0)
    genome = {"wing_area_m2": 2.0, "aspect_ratio": 8.0, "taper_ratio": 0.6, "sweep_deg": 0.0, "dihedral_deg": 3.0, "tail_scale": 1.4}
    eval_geo = size_aircraft(spec, optimization=genome_to_optimization(genome))

    # Simulate rebuild step after popping tail_scale and multiplying spec.tail_scale_h/v.
    spec_rebuild = DesignSpec(mtow_kg=25.0, wing_area_m2=2.0, aspect_ratio=8.0, configuration="conventional", tail_scale_h=1.0, tail_scale_v=1.0)
    opt = genome_to_optimization(genome)
    ts = opt.pop("tail_scale")
    spec_rebuild.tail_scale_h *= ts
    spec_rebuild.tail_scale_v *= ts
    rebuild_geo = size_aircraft(spec_rebuild, optimization=opt)

    assert rebuild_geo["htail"]["span_m"] == pytest.approx(eval_geo["htail"]["span_m"])
    assert rebuild_geo["vtail_conventional"]["span_m"] == pytest.approx(eval_geo["vtail_conventional"]["span_m"])


def test_h02_modify_parameter_syncs_wing_incidence_and_fuselage_length(tmp_path):
    cfg = AIConfig(output_dir=str(tmp_path), offline=True, mode="offline")
    designer = Designer(cfg, Logger())
    designer.spec = DesignSpec(mtow_kg=25.0, wing_area_m2=2.0, aspect_ratio=8.0)

    class FakeBridge:
        def build_geometry(self, geometry):
            return {"ok": True, "totals": {"component_count": 4}, "components": []}
        def save_vsp3(self, path):
            return str(path)

    designer.bridge = FakeBridge()
    designer.geometry = size_aircraft(designer.spec)
    designer.run_analysis = lambda: {"ok": True}
    designer.build_aircraft = lambda: (setattr(designer, "geometry", size_aircraft(designer.spec)) or {"ok": True})

    designer.modify_parameter("wing", "incidence", 5.0)
    designer.modify_parameter("fuselage", "length", 3.5)
    designer.modify_parameter("spec", "sm", 0.12)

    assert designer.spec.wing_incidence_deg == pytest.approx(5.0)
    assert designer.spec.fuselage_length_m == pytest.approx(3.5)
    assert designer.geometry["wing"]["incidence_deg"] == pytest.approx(5.0)
    assert designer.geometry["fuselage"]["length_m"] == pytest.approx(3.5)


def test_h03_propeller_mach_inherits_previous_altitude():
    r_prev = nl_parser.parse_propeller_nl(
        "只把来流速度改为0.3马赫",
        use_llm=False,
        previous_design={"altitude_m": 10000.0, "diameter_m": 0.4, "blade_count": 3, "pitch_m": 0.2, "rpm": 4000.0},
    )
    r_explicit = nl_parser.parse_propeller_nl("海拔10000 m，来流速度0.3马赫", use_llm=False)
    assert r_prev["constraints"]["vinf_ms"]["value"] == pytest.approx(r_explicit["constraints"]["vinf_ms"]["value"], rel=1e-4)
    assert r_prev["constraints"]["vinf_ms"]["value"] == pytest.approx(89.83895, abs=0.2)


@pytest.mark.parametrize("te_angle,le_angle", [(20.0, 0.0), (-20.0, 0.0), (0.0, 15.0), (15.0, -10.0)])
def test_h04_flaps_have_no_self_intersection(te_angle: float, le_angle: float):
    base = airfoil_core.naca4("0012", n_pts=141)
    params = {}
    if te_angle:
        params.update({"te_flap_enabled": True, "te_hinge_x": 0.75, "te_flap_angle": te_angle})
    if le_angle:
        params.update({"le_flap_enabled": True, "le_hinge_x": 0.20, "le_flap_angle": le_angle})
    mod = airfoil_core.modify_airfoil(base, params, n_pts=201)
    assert mod.has_flap is True
    pts = mod.to_points(digits=15, smooth=False)
    assert _seg_strict_intersections(pts) == []


def test_c04_vsp_bridge_rejects_unsupported_stlb(tmp_path):
    from ai_design.vsp_bridge import VSPBridge, VSPError
    class DummyVSP:
        SET_ALL = 0
        EXPORT_STL = 1
        @staticmethod
        def ExportFile(*args):
            raise AssertionError("should not be called")
    bridge = VSPBridge.__new__(VSPBridge)
    bridge._vsp = DummyVSP()
    bridge._log = lambda *a, **k: None
    with pytest.raises(VSPError, match="不支持的导出格式"):
        bridge.export(tmp_path / "out.stlb", fmt="stlb")
