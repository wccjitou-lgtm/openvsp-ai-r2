# -*- coding: utf-8 -*-
"""Regression tests for R2.2 full audit fixes (physics, security, parsing, robustness)."""
from __future__ import annotations

import io
import math
import zipfile
from pathlib import Path

import pytest

from ai_design import attachments, domain_router, dynamic_stability, providers, stability_guard
from ai_design.airfoil_studio import airfoil_designer
from ai_design.propeller_studio import bemt_presizer, prop_animation, vspaero_parser


def test_bemt_coaxial_obeys_momentum_lower_bound():
    single = bemt_presizer.evaluate_bemt(
        diameter_m=0.508, blade_count=4, pitch_m=0.3048, rpm=3500.0,
        altitude_m=0.0, vinf_ms=0.0, prop_type="electric", rotor_config="single",
    )
    coax = bemt_presizer.evaluate_bemt(
        diameter_m=0.508, blade_count=4, pitch_m=0.3048, rpm=3500.0,
        altitude_m=0.0, vinf_ms=0.0, prop_type="electric", rotor_config="coaxial",
        coaxial_spacing_m=0.12,
    )
    assert single["ok"] and coax["ok"]
    assert coax["thrust_n"] > single["thrust_n"]
    assert coax["power_w"] > single["power_w"]
    assert coax["fom"] < single["fom"]
    area = math.pi * (0.5 * 0.508) ** 2
    p_ideal = (coax["thrust_n"] ** 1.5) / math.sqrt(2.0 * 1.225 * area)
    assert coax["power_w"] >= p_ideal


def test_stability_guard_preserves_inverted_vtail_sign():
    class _Spec:
        configuration = "vtail"
        tail_dihedral_deg = -35.0
        tail_volume_h = 0.55
        tail_volume_v = 0.04
        static_margin = 0.10
        sources = {}

    sp = _Spec()
    # 过稳且航向不足：增大 |γ|（-35 -> -40）
    plan_over = stability_guard.adjustment_plan(
        sp, {
            "pitch": {"status": "fail", "overstable": True},
            "yaw": {"status": "fail", "cnb": 0.02},
        }
    )
    assert plan_over["changes"]["tail_dihedral_deg"] == pytest.approx(-40.0)

    # 俯仰偏弱且航向充足：减小 |γ|（-35 -> -30），不得翻转为正 +28
    plan_weak = stability_guard.adjustment_plan(
        sp, {
            "pitch": {"status": "fail", "overstable": False},
            "yaw": {"status": "pass", "cnb": 0.12},
        }
    )
    assert plan_weak["changes"]["tail_dihedral_deg"] == pytest.approx(-30.0)


def test_providers_ssrf_and_http_policy():
    for bad in (
        "http://metadata.google.internal./v1",
        "http://[::ffff:169.254.169.254]/v1",
        "http://100.100.100.200/latest",
        "http://2852039166/latest",
    ):
        with pytest.raises(providers.ProviderError):
            providers.normalize_base_url(bad)

    # 本地/私有无协议头默认 http://
    assert providers.normalize_base_url("localhost:11434/v1") == "http://localhost:11434/v1"
    assert providers.normalize_base_url("127.0.0.1:8000/v1") == "http://127.0.0.1:8000/v1"
    assert providers.normalize_base_url("https://api.openai.com/v1/models?x=1#frag") == "https://api.openai.com/v1"

    # 公网明文 HTTP 携带非空 API Key 必须拒绝
    with pytest.raises(providers.ProviderError):
        providers._request_json("GET", "http://example.com/v1/models", "sk-test-secret", max_attempts=1)


def test_domain_router_keeps_prop_equipped_aircraft_in_aircraft():
    domain, _reason = domain_router.resolve_domain("设计一架采用螺旋桨的无人机，巡航 25 m/s，航时 2 小时")
    assert domain == "aircraft"


def test_airfoil_designer_alpha_range_and_explicit_analyze_mode():
    req = airfoil_designer.parse_airfoil_request("使用 XFOIL 分析 Clark Y 翼型，雷诺数 50 万，迎角 -4 到 14 度")
    assert req["conditions"]["alpha_start"] == pytest.approx(-4.0)
    assert req["conditions"]["alpha_end"] == pytest.approx(14.0)
    assert req["conditions"]["design_alpha"] == pytest.approx(4.0)

    fwd = airfoil_designer._build_request_from_forward_params({
        "source": "naca",
        "naca_code": "2412",
        "airfoil_mode": "analyze",
        "modify_params": {"camber_delta": 0.02},
    })
    assert fwd["mode"] == "analyze"


def test_vspaero_parser_coaxial_groups_and_negative_angle():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        gp = Path(td) / "model.groups"
        gp.write_text(
            "2\n# Rotor 1\nGroupName = FrontRotor\nOVec = 0.0 0.0 0.0\nOmega = 300.0\n1\n\n"
            "# Rotor 2\nGroupName = RearRotor\nOVec = 0.12 0.0 0.0\nOmega = -300.0\n2\n",
            encoding="utf-8",
        )
        parsed = vspaero_parser.parse_groups(gp)
        assert len(parsed["groups"]) == 2
        assert parsed["groups"][0]["GroupName"] == "FrontRotor"
        assert parsed["groups"][1]["GroupName"] == "RearRotor"
        assert parsed["groups"][1]["Omega"] == pytest.approx(-300.0)

    # 反转后桨负方位角也应按圈切分，而不是全部坍缩到第 1 圈
    hist = [{"Angle": -36.0 * (i + 1), "Thrust": 10.0, "Power": 100.0, "Moment": 0.5,
             "CT": 0.1, "CP": 0.05, "FOM": 0.7} for i in range(20)]
    per_rev = vspaero_parser._per_rev_means(hist)
    assert len(per_rev) == 2

    coeffs = vspaero_parser.compute_coefficients(
        thrust_n=10.0, power_w=100.0, torque_nm=0.5,
        rho=1.225, diameter_m=0.5, omega_rads=-300.0, vinf_ms=0.0,
    )
    assert coeffs["cp"] > 0 and coeffs["fom"] > 0


def test_prop_animation_bem_feather_and_continuous_load_metric(tmp_path):
    (tmp_path / "model.bem").write_text(
        "Num_Stations: 2\n"
        "Feather (deg): -5.0\n"
        "Radius/R, Chord/R, Twist (deg), Rake/R, Skew/R, Sweep, t/c, CLi, Axial, Tangential\n"
        "0.25, 0.14, 30.0, 0, 0, 0, 0.16, 0.4, 0, 0\n"
        "0.75, 0.12, 18.0, 0, 0, 0, 0.11, 0.4, 0, 0\n",
        encoding="utf-8",
    )
    (tmp_path / "model.lod").write_text(
        "Time VortexSheet TrailVort Xavg Yavg Zavg Chord Cl Cxi Cyi Czi IsARotor\n"
        "0.001 1 1 0.00 0.06 0.00 0.02 0.10 -0.001 0.05 0.01 1\n"
        "0.001 1 2 0.00 0.18 0.00 0.02 -0.10 0.001 0.05 0.01 1\n",
        encoding="utf-8",
    )
    steps, sections, load_label, _groups = prop_animation._parse_lod_steps(tmp_path, 0.5)
    assert len(sections) == 2
    assert load_label
    assert sections[0][1] == pytest.approx(25.0)
    assert sections[1][1] == pytest.approx(13.0)
    # 过零 Cxi 时无符号 |CFi| 不再产生 +0.051 -> -0.051 的跳变
    p0, p1 = steps[0]["blades"][0]
    assert p0["cl"] == pytest.approx(p1["cl"], rel=1e-6)


def test_dynamic_stability_rk4_bounded_at_stiff_fast_modes():
    res = dynamic_stability.analyze_dynamic_stability(
        forward_params={
            "configuration": "conventional",
            "span_m": 2.4, "chord_m": 0.28, "wing_area_m2": 0.672,
            "mtow_kg": 4.0, "cruise_speed_ms": 28.0, "altitude_m": 500.0,
            "tail_volume_h": 0.55, "tail_volume_v": 0.04,
        },
        disturbance={"type": "roll_pulse", "amplitude": 10.0, "pulse_width_s": 0.3, "sim_time_s": 60.0},
    )
    phis = res["response"]["phi_deg"]
    assert all(math.isfinite(x) and abs(x) < 180.0 for x in phis)


def test_attachments_stream_zip_safety(tmp_path):
    # 正常小 ZIP 应通过校验
    zp = tmp_path / "ok.docx"
    with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w:document/>")
    attachments._check_zip_safety(zp)
    # 超过 100 MB 解压上限的伪装压缩文档应触发异常
    bad_zp = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bad_zp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sheet1.xml", b"0" * (101 * 1024 * 1024))
    with pytest.raises((RuntimeError, ValueError)):
        attachments._check_zip_safety(bad_zp)
