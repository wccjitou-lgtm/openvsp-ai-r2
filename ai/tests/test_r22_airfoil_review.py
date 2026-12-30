"""docs/25 翼型回归：真实几何，离线替身隔离模型、求解器和报告。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ai_design.airfoil_studio import airfoil_designer as studio
from ai_design.studio_support import StudioLLMError


@pytest.fixture
def run(tmp_path, monkeypatch):
    def analyze(af, conditions, **kwargs):
        return {"ok": True, "conditions": dict(conditions), "metrics": {"ld_design": 60}}

    def build(af, dat_file, output_dir, **kwargs):
        model = output_dir / "model.vsp3"
        model.write_text("<Vsp_Geometry/>", encoding="ascii")
        return str(model), "本地测试模型"

    solver = Mock(side_effect=analyze)
    monkeypatch.setattr(studio.airfoil_xfoil, "analyze_airfoil", solver)
    monkeypatch.setattr(studio.airfoil_optimizer, "optimize_airfoil",
                        lambda *args: pytest.fail("意外调用优化器"))
    monkeypatch.setattr(studio, "build_airfoil_vsp3", build)
    monkeypatch.setattr(studio, "generate_airfoil_figures", lambda *a, **kw: {})
    monkeypatch.setattr(studio, "generate_airfoil_report", lambda *a, **kw: None)

    def execute(prompt="", *, chat=None, parent=None, **options):
        out = tmp_path / f"run_{solver.call_count}"
        cfg = SimpleNamespace(prompt=prompt, output_dir=out, base_url="http://localhost",
                              model="stub", effective_api_key="", timeout=7, **options)
        result = studio.run_airfoil_design(cfg, Mock(), provider_chat=chat, parent=parent)
        assert json.loads((out / "result.json").read_text(encoding="utf-8")) == result
        return result

    execute.solver = solver
    return execute


def reply(**data):
    return Mock(return_value={"content": json.dumps(data)})


@pytest.mark.parametrize(("text", "name"), [
    ("请分析NACA 4415翼型", "NACA 4415"), ("分析NACA-0012翼型", "NACA 0012"),
    ("请分析goe492翼型", "goe492"), ("请分析r1082翼型", "r1082"),
    ("请分析ag24翼型", "ag24"), ("xNACA4415z", None), ("xgoe492z", None),
])
def test_chinese_boundaries(text, name):
    assert studio.parse_airfoil_request(text)["airfoil_name"] == name


@pytest.mark.parametrize("verb", ["提高到", "增大到", "加大到", "降低到", "调为", "设为"])
def test_targets_and_deltas(verb):
    req = studio.parse_airfoil_request(f"把最大弯度{verb}3%，相对厚度保持约 12%")
    assert (req["target_camber"], req["target_thickness"], req["mode"]) == (0.03, 0.12, "modify")
    assert not req["modify_params"]
    delta = studio.parse_airfoil_request("弯度提高1%，厚度降低2%")
    assert delta["modify_params"] == {"camber_delta": 0.01, "thickness_delta": -0.02}
    assert delta["target_camber"] is delta["target_thickness"] is None


@pytest.mark.parametrize("verb", ["改为", "改到", "调到", "调为", "设为"])
def test_design_angle_and_sweep(verb):
    req = studio.parse_airfoil_request(f"设计迎角{verb}6度，迎角范围-4到14度，步长0.5度")
    cond = req["conditions"]
    assert (cond["design_alpha"], cond["alpha_start"], cond["alpha_end"], cond["alpha_step"]) == (6, -4, 14, 0.5)


@pytest.mark.parametrize("reverse", [True, False])
def test_flaps_and_hinges(reverse):
    parts = ["前缘襟翼偏转10度，铰链位置15%", "后缘襟翼偏转15度，铰链位置75%"]
    req = studio.parse_airfoil_request("且".join(reversed(parts) if reverse else parts))
    assert req["modify_params"] == {
        "le_flap_enabled": True, "le_flap_angle": 10, "le_hinge_x": 0.15,
        "te_flap_enabled": True, "te_flap_angle": 15, "te_hinge_x": 0.75,
    }


def test_model_only_supplements_rules(run):
    chat = reply(mode="optimize", airfoil_name="clarky", target_thickness=0.19,
                 conditions={"design_alpha": 9, "mach": 0.12, "reynolds": 7e5},
                 modify_params={"thickness_delta": -0.02})
    result = run("NACA4415翼型，厚度改为12%，设计迎角4度，Re=5e5，来流为音速的百分之十二", chat=chat)
    assert chat.call_count == 1
    args = chat.call_args.kwargs
    assert (args["model"], args["base_url"], args["timeout"], args["api_key"]) == ("stub", "http://localhost", 7, "")
    assert result["mode"] == "modify"
    assert result["llm_fields"] == ["conditions.mach"]
    info = result["metrics"]["airfoil"]
    assert info["name"] == "NACA4415_mod"
    assert info["conditions"]["design_alpha"] == 4
    assert info["conditions"]["reynolds"] == 5e5
    assert info["conditions"]["mach"] == 0.12
    assert result["target_checks"]["thickness"]["target"] == 0.12
    assert result["target_met"] is True
    assert result["degraded"] is False and result["degraded_reason"] == ""


@pytest.mark.parametrize("prompt", ["分析NACA 441翼型", "分析NACA0000", "厚度设为35%", "弯度改到20%"])
def test_invalid_explicit_values_require_confirmation(run, prompt):
    with pytest.raises(ValueError, match="确认"):
        run(prompt)
    run.solver.assert_not_called()


def test_unrecognized_edit_does_not_repeat_baseline(run):
    first = run("分析NACA4415翼型")
    with pytest.raises(ValueError, match="未识别"):
        run("改成刚才说的参数", task="modify", parent=first)


def test_model_can_supply_geometry_and_conditions(run):
    result = run("四位数翼型，前两位各为四，末尾十五；攻角六度",
                 chat=reply(naca_code="4415", design_alpha=6))
    info = result["metrics"]["airfoil"]
    assert info["name"] == "NACA4415" and info["conditions"]["design_alpha"] == 6
    assert result["target_met"] is None


@pytest.mark.parametrize("content", [
    "not json", "{}", None, [], '{"conditions":{"mach":NaN}}', '{"design_alpha":1e500}',
    '{"design_alpha":true}', '{"conditions":{"mach":1.5}}', '{"mode":"forward"}',
    '{"target_thickness":12}', '{"naca_code":"0000"}', '{"airfoil_name":"../example.dat"}',
    '{"conditions":{"reynolds":300000,"dat_path":"private-marker"}}',
    '{"dat_path":"private-marker","design_alpha":6}', '{"modify_params":{"te_flap_angle":999}}',
    '{"conditions":{"alpha_start":12,"alpha_end":10}}',
])
def test_unsafe_model_fails_before_solver(run, content, tmp_path):
    with pytest.raises(StudioLLMError) as exc:
        run("分析NACA4415", chat=Mock(return_value={"content": content}))
    assert "private-marker" not in str(exc.value)
    run.solver.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_provider_failure_is_sanitized(run):
    with pytest.raises(StudioLLMError) as exc:
        run("分析NACA4415", chat=Mock(side_effect=RuntimeError("private-marker")))
    assert "private-marker" not in str(exc.value)
    run.solver.assert_not_called()


def test_three_turns_keep_final_geometry_and_explicit_defaults(run):
    first = run("NACA4415翼型，厚度改为14%，雷诺数40万，Mach=0.13，Ncrit=7，迎角-3到11度，步长2度，设计迎角3度")
    first["airfoil_dat_path"] = "../ignored.dat"
    second = run("仅把设计迎角改为 6 度，其他保持不变", task="modify", parent=first,
                 chat=reply(airfoil_name="clarky", mode="optimize", conditions={
                     "mach": 0.4, "alpha_start": -4, "alpha_end": 14, "alpha_step": 1, "design_alpha": 4,
                 }))
    third = run("迎角改为4度，雷诺数调到50万，马赫数设为0", task="modify", parent=second)
    for result in (second, third):
        assert result["metrics"]["airfoil"]["coords"] == first["metrics"]["airfoil"]["coords"]
        assert result["metrics"]["airfoil"]["name"] == "NACA4415_mod"
    assert second["changes"] == {"design_alpha": {"before": 3, "after": 6}}
    assert third["changes"] == {
        "design_alpha": {"before": 6, "after": 4}, "reynolds": {"before": 4e5, "after": 5e5},
        "mach": {"before": 0.13, "after": 0},
    }
    assert third["metrics"]["airfoil"]["conditions"] == {
        "alpha_start": -3, "alpha_end": 11, "alpha_step": 2, "ncrit": 7,
        "design_alpha": 4, "mach": 0, "reynolds": 5e5,
    }


def test_followup_thickness_does_not_reset_camber_or_design_angle(run):
    first = run("NACA4415，设计迎角3度")
    second = run("只把厚度改为13%，其他保持不变", task="modify", parent=first,
                 chat=reply(target_camber=0.09, design_alpha=4, modify_params={"thickness_delta": 0.01}))
    assert second["llm_fields"] == []
    assert second["metrics"]["airfoil"]["conditions"]["design_alpha"] == 3
    assert second["metrics"]["airfoil"]["props"]["max_camber"] == first["metrics"]["airfoil"]["props"]["max_camber"]
    assert second["target_checks"]["thickness"]["met"]


def test_legacy_local_dat_and_geometry_edit(run):
    first = run("NACA4415翼型，雷诺数40万，厚度改为13%")
    first["metrics"]["airfoil"].pop("coords")
    path = Path(first["airfoil_dat_path"]).with_name("result.json")
    second = run("最大弯度改到3%", task="modify", parent=first, parent_result=path)
    assert second["mode"] == "modify"
    assert second["changes"]["max_camber"]["after"] == pytest.approx(0.03, abs=0.001)
    assert second["metrics"]["airfoil"]["props"]["max_thickness"] == pytest.approx(0.13, abs=0.001)


@pytest.mark.parametrize("quick", [True, False])
def test_model_context_is_numeric_snapshot_not_parent_or_attachments(run, quick):
    if quick:
        first = run(task="forward", forward_params={
            "quick_model_only": True, "source": "naca4", "naca_code": "4415",
            "conditions": {"reynolds": 4e5, "design_alpha": 3},
        })
    else:
        first = run("NACA4415翼型，雷诺数40万，设计迎角3度，厚度改为13%")
    first.update(summary="private-marker", messages=["private-marker"], log_tail="private-marker")
    info = first["metrics"]["airfoil"]
    info["props"]["untrusted"] = "private-marker"
    info["conditions"]["untrusted"] = "private-marker"
    chat = reply(airfoil_name=info["name"], conditions={"design_alpha": 6, "reynolds": 5e5},
                 mode="optimize", target_camber=0.085)
    second = run("攻角调成六度，结果留在 C:\\private-marker\\output\n\n"
                 "【上传技术文档解析内容】\nprivate-marker NACA0012 雷诺数100万",
                 task="modify", parent=first, chat=chat, attachments=["private-marker.txt"])
    messages = chat.call_args.kwargs["messages"]
    text = json.dumps(messages, ensure_ascii=False)
    assert "private-marker" not in text and "coords" not in text
    assert "攻角调成六度" in text and info["name"] in text
    assert "400000" in text and "design_alpha" in text
    assert "max_thickness" in text and "max_camber" in text
    assert second["changes"] == {"design_alpha": {"before": 3, "after": 6}}
    third = run("马赫数调为0.1", task="modify", parent=second)
    assert third["metrics"]["airfoil"]["coords"] == info["coords"]
    assert third["metrics"]["airfoil"]["conditions"]["design_alpha"] == 6


def test_legacy_path_is_not_authority(run, tmp_path, monkeypatch):
    first = run("NACA4415翼型")
    first["metrics"]["airfoil"].pop("coords")
    anchor = Path(first["airfoil_dat_path"]).with_name("result.json")
    outside = tmp_path / "NACA4415.dat"
    outside.write_text("not authorized", encoding="ascii")
    reader = Mock(side_effect=AssertionError("不应读取未授权文件"))
    monkeypatch.setattr(studio.Airfoil, "from_file", reader)
    for raw in (str(outside), "../NACA4415.dat", "other.dat", r"\\host\share\NACA4415.dat",
                "//host/share/NACA4415.dat", "a.dat:b.dat"):
        first["airfoil_dat_path"] = raw
        with pytest.raises(ValueError, match="上一轮"):
            run("设计迎角改到6度", parent=first, parent_result=anchor)
    reader.assert_not_called()
    with pytest.raises(ValueError, match="缺少"):
        run("设计迎角改到6度", task="modify")
    assert run.solver.call_count == 1


@pytest.mark.parametrize("outcome", ["fallback", "failure", "exception"])
def test_ga_fallback_and_thickness_option(run, monkeypatch, outcome):
    def optimize(af, conditions, options):
        assert options["target_thickness"] == 0.12
        if outcome == "exception":
            raise RuntimeError
        return {"ok": outcome == "fallback", "best": {"source": "baseline_fallback", "coords": af.to_points()}}

    optimizer = Mock(side_effect=optimize)
    monkeypatch.setattr(studio.airfoil_optimizer, "optimize_airfoil", optimizer)
    result = run("基于 Clark Y 翼型，优化高升阻比，相对厚度保持约 12%")
    assert optimizer.call_args.args[2]["target_thickness"] == 0.12
    assert result["mode"] == "optimize" and result["solver_ok"] is True
    assert result["degraded"] is True and result["target_met"] is False
    assert result["degraded_reason"] in result["summary"] and "回退基准" in result["summary"]
    assert result["target_checks"]["thickness"]["tolerance"] == 0.02


def test_library_fallback_does_not_claim_selection(run, monkeypatch):
    monkeypatch.setattr(studio.airfoil_core, "list_library", lambda **kw: {"items": [{"name": "clarky"}]})
    run.solver.side_effect = [{"ok": False}, {"ok": True, "metrics": {"ld_max": 70}}]
    result = run("推荐一款翼型")
    assert result["mode"] == "library_search"
    assert result["solver_ok"] and result["degraded"] and result["target_met"] is False
    assert "回退" in result["summary"]
    assert "优选" not in result["metrics"]["airfoil"]["source"]


def test_library_bounds_are_not_point_targets(run, monkeypatch):
    library = Mock(return_value={"items": [{"name": "clarky"}]})
    monkeypatch.setattr(studio.airfoil_core, "list_library", library)
    result = run("筛选相对厚度 10%~14% 的翼型，弯度百分之二至百分之四",
                 chat=reply(mode="library_search", target_thickness=[0.09, 0.16],
                            filter_params={"camber_min": 0.02, "camber_max": 0.04}))
    assert library.call_args.kwargs["thickness_min"] == 0.1
    assert library.call_args.kwargs["thickness_max"] == 0.14
    assert library.call_args.kwargs["camber_max"] == 0.04
    assert result["target_checks"]["camber"]["min"] == 0.02
    assert result["target_met"] is True


@pytest.mark.parametrize("limits", [{"camber_min": 0.02}, {"thickness_min": 0.15, "thickness_max": 0.1},
                                    {"camber_min": False, "camber_max": 0.03}, {"other": 0.12}])
def test_library_bounds_require_valid_pairs(run, limits):
    with pytest.raises(StudioLLMError):
        run("筛选翼型", chat=reply(mode="library_search", filter_params=limits))
    run.solver.assert_not_called()


def test_followup_uses_optimized_geometry_not_seed(run, monkeypatch):
    optimized = studio.airfoil_core.naca4("4415")
    best = {"source": "parsec_ga", "coords": optimized.to_points(smooth=False)}
    monkeypatch.setattr(studio.airfoil_optimizer, "optimize_airfoil",
                        lambda *args: {"ok": True, "best": best})
    first = run("优化NACA2412翼型，厚度保持约15%，雷诺数45万")
    assert first["target_met"] and not first["degraded"]
    second = run("攻角调到六度", task="modify", parent=first, chat=reply(design_alpha=6))
    info = second["metrics"]["airfoil"]
    assert info["name"] == "NACA2412_opt"
    assert info["props"]["max_thickness"] == pytest.approx(0.15, abs=0.001)
    assert second["changes"] == {"design_alpha": {"before": 4, "after": 6}}


def test_real_flap_deflection_misses_target(run):
    result = run("NACA2412翼型，最大弯度改为3%，后缘襟翼偏转20度")
    check = result["target_checks"]["camber"]
    assert check["actual"] == result["metrics"]["airfoil"]["props"]["max_camber"]
    assert abs(check["deviation"]) > check["tolerance"]
    assert result["target_met"] is False and "未达标" in result["summary"]


@pytest.mark.parametrize("model", [None, "missing", "empty"])
def test_quick_requires_real_model(run, monkeypatch, tmp_path, model):
    path = tmp_path / "expected.vsp3"
    if model == "empty":
        path.touch()
    monkeypatch.setattr(studio, "build_airfoil_vsp3", lambda *a, **kw: (str(path) if model else None, "失败"))
    result = run(task="forward", forward_params={"source": "naca4", "quick_model_only": True})
    assert not result["ok"] and result["model_path"] is None
    assert result["solver_ok"] is None and result["degraded"]
    assert "失败" in result["summary"] and "已生成" not in result["summary"]
    run.solver.assert_not_called()


def test_quick_parent_and_failed_solver(run):
    first = run(task="forward", forward_params={
        "quick_model_only": True, "source": "naca4", "naca_code": "4415",
        "airfoil_mode": "modify", "modify_params": {"camber_delta": -0.01},
        "opt_params": {"target_thickness": 0.12}, "conditions": {"reynolds": 4e5},
    })
    assert first["ok"] and first["solver_ok"] is None
    assert first["metrics"]["airfoil"]["props"]["max_thickness"] == pytest.approx(0.15, abs=0.001)
    run.solver.side_effect = [{"ok": False, "message": "未收敛"}]
    second = run("设计迎角改到6度", parent=first)
    assert second["solver_ok"] is False and second["ok"] is False
    assert second["metrics"]["airfoil"]["conditions"]["reynolds"] == 4e5
    assert "未收敛" in second["summary"]
