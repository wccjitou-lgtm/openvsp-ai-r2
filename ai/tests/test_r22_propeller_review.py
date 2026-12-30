"""R2.2 螺旋桨入口：不连接模型服务，不启动外部求解器。"""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ai_design import providers
from ai_design.propeller_studio import parse_propeller_nl, prop_animation, prop_designer as studio
from ai_design.propeller_studio.models import ForwardDesignRequest
from ai_design.studio_support import StudioLLMError


LOCAL = {"base_url": "http://127.0.0.1:11434/v1", "model": "test"}


def response(**values):
    data = {"constraints": {k: {"value": v} for k, v in values.items()}}
    return {"content": json.dumps(data)}


@pytest.mark.parametrize(("device", "expected"), [
    ("电动螺旋桨", "electric"), ("油动螺旋桨", "fuel"),
    ("直升机旋翼", "helicopter"), ("尾桨", "helicopter"),
])
def test_device_precedes_solver_description(device, expected):
    ir = parse_propeller_nl(
        f"设计一个{device}，目标推力 15 N，直径 0.4 m，3 叶，转速 4000 rpm，海拔 500 m，"
        "采用 NACA 4412 翼型；自动反推几何桨距，完成 OpenVSP PROP 建模、"
        "VSPAERO 非定常旋翼气动计算与 BEMT 校核，并生成螺旋桨设计报告。"
    )
    assert ir["intent"] == "inverse"
    assert ir["constraints"]["prop_type"]["value"] == expected
    assert ir["constraints"]["airfoil"]["value"] == "naca4412"
    assert "prop_type" not in parse_propeller_nl("用旋翼求解器做旋翼气动分析")["constraints"]


def test_direct_loopback_keyless_and_rule_priority(monkeypatch):
    chat = Mock(return_value=response(diameter_m=0.7, rpm=4100))
    monkeypatch.setattr(providers, "chat", chat)
    ir = parse_propeller_nl("直径 400 mm", llm_config=LOCAL, use_llm=True)
    assert chat.call_count == 1 and chat.call_args.kwargs["api_key"] == ""
    assert ir["llm_enhanced"] and ir["llm_fields"] == ["rpm"]
    assert ir["constraints"]["diameter_m"]["value"] == pytest.approx(0.4)
    assert ir["constraints"]["rpm"]["source"] == "llm"
    remote = {**LOCAL, "base_url": "https://example.invalid/v1"}
    assert parse_propeller_nl("设计", llm_config=remote, use_llm=True)["llm_error"]
    assert chat.call_count == 1


def test_kimi_coding_plain_json_still_checks_schema():
    settings = {"base_url": "https://api.kimi.com/coding/v1/", "model": "k3.1-pro", "api_key": "test"}
    chat = Mock(side_effect=[response(rpm=4000), {"content": '{"},{":{}}'}])
    first = parse_propeller_nl("每分钟四千转", llm_config=settings, use_llm=True, provider_chat=chat)
    assert first["constraints"]["rpm"]["value"] == 4000
    bad = parse_propeller_nl("每分钟四千转", llm_config=settings, use_llm=True, provider_chat=chat)
    assert bad["llm_error"] and not bad["llm_enhanced"]
    assert chat.call_count == 2
    assert all("response_format" not in call.kwargs for call in chat.call_args_list)


@pytest.mark.parametrize("error", [
    providers.ProviderError("response_format is not supported", status_code=400),
    providers.ProviderError("invalid request", status_code=422, body="unknown field: response_format"),
    TypeError("chat() got an unexpected keyword argument 'response_format'"),
])
def test_response_format_compatibility_retry_keeps_explicit_bounds(error):
    chat = Mock(side_effect=[error, response(rpm=6000, diameter_m=0.6, pitch_m=0.23)])
    ir = parse_propeller_nl("转速不超过 4500 rpm，直径 0.4 m", llm_config=LOCAL,
                           use_llm=True, provider_chat=chat)
    assert chat.call_count == 2
    first, second = (call.kwargs for call in chat.call_args_list)
    assert first == {**second, "response_format": {"type": "json_object"}}
    assert "response_format" not in second
    assert ir["llm_fields"] == ["pitch_m"]
    assert ir["constraints"]["rpm"]["max"] == 4500
    assert ir["constraints"]["diameter_m"]["value"] == pytest.approx(0.4)


@pytest.mark.parametrize("error", [
    providers.ProviderError("response_format unsupported", status_code=401),
    providers.ProviderError("unsupported model", status_code=400),
    providers.ProviderError("response_format: malformed", status_code=422),
    TypeError("unexpected keyword argument 'tools'"), TimeoutError(),
])
def test_other_failures_do_not_retry(error):
    chat = Mock(side_effect=error)
    ir = parse_propeller_nl("测试", llm_config=LOCAL, use_llm=True, provider_chat=chat)
    assert chat.call_count == 1 and ir["llm_error"] and not ir["llm_enhanced"]


@pytest.mark.parametrize("data", [
    {}, {"constraints": []}, {"constraints": {"rpm": {"value": True}}},
    {"constraints": {"rpm": {"value": 4000, "max": False}}},
    {"constraints": {"rpm": {"value": 4000, "min": float("nan")}}},
    {"constraints": {"pitch_m": {"value": float("inf")}}},
    {"constraints": {"diameter_m": {"value": "0.4"}}},
    {"constraints": {"blade_count": {"value": 2.5}}},
    {"constraints": {"rpm": {"value": 4000, "min": 4100}}},
    {"constraints": {"airfoil": {"value": "../other.dat"}}},
    {"shape": {"chord_tip": True}}, {"shape": {"skew_tip": 999}},
])
def test_invalid_output_rejected_atomically(data):
    chat = Mock(return_value={"content": json.dumps(data)})
    ir = parse_propeller_nl("3叶", llm_config=LOCAL, use_llm=True, provider_chat=chat)
    assert ir["llm_error"] and not ir["llm_enhanced"]
    assert list(ir["constraints"]) == ["blade_count"] and not ir["shape"]


@pytest.fixture
def config(tmp_path):
    return SimpleNamespace(**LOCAL, effective_api_key="", timeout=13, output_dir=tmp_path,
                           task="design", prompt="设计电动螺旋桨，直径 0.4 m")


@pytest.mark.parametrize("failures", [
    [RuntimeError("sensitive detail")], [{"content": "sensitive detail"}],
    [providers.ProviderError("response_format unsupported", status_code=400), TimeoutError("sensitive detail")],
])
def test_model_failure_before_solver(config, monkeypatch, failures):
    chat = Mock(side_effect=failures)
    solver = Mock()
    monkeypatch.setattr(studio.openvsp_core, "full_forward", solver)
    with pytest.raises(StudioLLMError) as error:
        studio.run_propeller_design(config, Mock(), provider_chat=chat)
    assert "sensitive" not in str(error.value)
    assert chat.call_count == len(failures) and not solver.called
    assert not (config.output_dir / "result.json").exists()


@pytest.fixture
def forward(monkeypatch, tmp_path):
    source = tmp_path / "current.vsp3"
    source.write_bytes(b"model")
    fwd = {"paths": {"vsp3": str(source)}, "performance": {"thrust_n": 12.0, "power_w": 180.0},
           "vspaero": {"ok": True}, "convergence": {"revs": 2, "periodic_ok": True}}
    monkeypatch.setattr(studio.cfg, "ascii_temp_root", lambda name: tmp_path)
    monkeypatch.setattr(studio.openvsp_core, "full_forward", Mock(return_value=fwd))
    monkeypatch.setattr(studio.openvsp_core, "_load_vsp", Mock())
    monkeypatch.setattr(prop_animation, "render_propeller_animation", Mock(return_value={}))
    monkeypatch.setattr(studio, "generate_propeller_figures", Mock(return_value={}))
    monkeypatch.setattr(studio, "generate_propeller_report", Mock())
    monkeypatch.setattr(studio, "run_inverse_design", Mock(return_value={
        "ok": True, "design": {"diameter_m": 0.4}, "achieved_target": True,
    }))
    return fwd


def test_solver_error_does_not_trigger_model_fallback(config, forward):
    studio.openvsp_core.full_forward.side_effect = RuntimeError("solver stopped")
    with pytest.raises(RuntimeError, match="solver stopped"):
        studio.run_propeller_design(config, Mock(), provider_chat=Mock(return_value=response(rpm=3900)))


def test_injected_model_supplies_inverse_fields(config, forward):
    chat = Mock(return_value=response(target_thrust_n=12, rpm=3900, prop_type="fuel"))
    result = studio.run_propeller_design(config, Mock(), provider_chat=chat)
    assert result["mode"] == "inverse" and result["target_met"] is True
    assert result["llm_fields"] == ["target_thrust_n", "rpm"]
    assert chat.call_args.kwargs["timeout"] == 13
    parsed = studio.run_inverse_design.call_args.args[0]
    assert parsed["found"]["rpm"] == "explicit" and parsed["prop_type"] == "electric"
    options = studio.run_inverse_design.call_args.args[1]
    final = studio.openvsp_core.full_forward.call_args.args[0]["advanced"]
    assert options["revs"] >= 3
    assert all(options[k] == final[k] for k in ("revs", "steps_per_rev", "tess_u", "tess_w"))


@pytest.mark.parametrize("task", ["ga", "design"])
def test_final_candidate_cannot_relax_explicit_constraints(config, forward, monkeypatch, task):
    config.task = task
    config.prompt = "直径 0.4 m，桨距 0.2 m，转速不超过 4500 rpm，目标推力 12 N"
    candidate = {"diameter_m": 0.6, "pitch_m": 0.3, "rpm": 5000, "blade_count": 5}
    if task == "ga":
        monkeypatch.setattr(studio.bemt_presizer, "presize_propeller", Mock(return_value={}))
        monkeypatch.setattr(studio.genetic_optimizer, "optimize_design", Mock(return_value={
            "ok": True, "best": {"design": candidate},
        }))
    else:
        studio.run_inverse_design.return_value = {"ok": True, "design": candidate}
    result = studio.run_propeller_design(config, Mock(), provider_chat=Mock(return_value=response(rpm=6000)))
    spec = studio.openvsp_core.full_forward.call_args.args[0]
    assert (spec["diameter_m"], spec["pitch_m"], spec["rpm"], spec["blade_count"]) == (0.4, 0.2, 4500, 5)
    assert result["degraded"] and "显式约束" in result["summary"]


@pytest.mark.parametrize("with_model", [False, True])
def test_modify_preserves_parent_and_only_changes_rpm(config, forward, with_model):
    config.task = "modify"
    config.prompt = "只把转速改为 4500 rpm，直径不变，保留之前的桨距和翼型，其他参数保持不变"
    spec = ForwardDesignRequest(
        diameter_m=0.4, blade_count=4, pitch_m=0.2, rpm=4000, altitude_m=0,
        prop_type="fuel", airfoil="clarky", rotor_config="coaxial", coaxial_spacing_m=0.09,
        shape={"twist_tip": 3.0, "chord_tip": 0.82}, name="previous",
        advanced={"vinf_ms": 17.0, "revs": 3, "steps_per_rev": 25, "wake_nodes": 24},
    ).model_dump()
    parent = {"metrics": {"propeller": {"spec": spec, "inverse": {"targets": {"thrust_n": 22}}}},
              "config": {"private": "not-for-model"}}
    original = deepcopy(parent)
    chat = Mock(return_value=response(rpm=3100, diameter_m=0.7, blade_count=2, prop_type="electric",
                                      target_thrust_n=22, pitch_m=0.45, airfoil="naca4412"))
    result = studio.run_propeller_design(config, Mock(), provider_chat=chat if with_model else None, parent=parent)
    assert parent == original
    assert result["metrics"]["propeller"]["spec"] == {**spec, "rpm": 4500}
    assert result["changes"] == {"rpm": {"before": 4000, "after": 4500}}
    assert not result["llm_fields"] and not studio.run_inverse_design.called
    if with_model:
        payload = chat.call_args.kwargs["messages"][1]["content"]
        assert "not-for-model" not in payload
        assert json.loads(payload)["previous_design"]["rpm"] == 4000
    config.prompt = "桨距调整到 0.23 m，前飞速度改为 9 m/s"
    updated = studio.run_propeller_design(config, Mock(), parent=result)
    assert updated["changes"] == {"pitch_m": {"before": 0.2, "after": 0.23},
                                  "vinf_ms": {"before": 17, "after": 9}}


@pytest.mark.parametrize(("prompt", "key", "expected"), [
    ("直径从 0.4 m 改为 0.5 m", "diameter_m", 0.5),
    ("把桨距改为 12 英寸桨", "pitch_m", 0.3048),
    ("调整共轴间距到 12 cm", "coaxial_spacing_m", 0.12),
    ("让桨叶数变成四片", "blade_count", 4),
])
def test_modify_only_named_constraint(prompt, key, expected):
    ir = parse_propeller_nl(prompt, previous_design={"rpm": 4000})
    assert list(ir["constraints"]) == [key]
    assert ir["constraints"][key]["value"] == pytest.approx(expected)


def test_model_only_adopts_named_change(config, forward):
    parent = {"metrics": {"propeller": {"spec": ForwardDesignRequest().model_dump()}}}
    config.prompt = "只把转速提高一成，直径保持不变"
    chat = Mock(return_value=response(rpm=4400, diameter_m=0.6, blade_count=5))
    result = studio.run_propeller_design(config, Mock(), parent=parent, provider_chat=chat)
    assert result["llm_fields"] == ["rpm"]
    assert result["changes"] == {"rpm": {"before": 4000, "after": 4400}}


@pytest.mark.parametrize("parent", [None, {}, {"metrics": {"propeller": {"spec": {"rpm": 4000}}}}])
def test_modify_requires_baseline(config, parent, forward):
    config.task = "modify"
    with pytest.raises(ValueError, match="上一轮"):
        studio.run_propeller_design(config, Mock(), parent=parent)
    assert not studio.openvsp_core.full_forward.called


@pytest.mark.parametrize(("prompt", "met"), [
    ("推力 15 N，功率上限 200 W", False), ("推力 12 N，功率上限 200 W", True),
    ("推力至少 8 N，功率不超过 150 W", False), ("推力至少 8 N，功率上限 400 W", True),
])
def test_final_performance_overrides_inverse_prediction(config, forward, prompt, met):
    config.prompt = prompt
    result = studio.run_propeller_design(config, Mock())
    assert result["solver_ok"] and result["ok"] and result["target_met"] is met
    assert result["target_checks"]["power_w"]["tolerance_pct"] == 2
    assert "偏差" in result["summary"] and "容差" in result["summary"]
    assert ("未达标" in result["summary"]) is (not met)
    assert json.loads((config.output_dir / "result.json").read_text(encoding="utf-8"))["target_met"] is met


@pytest.mark.parametrize("periodic", [None, False, True])
def test_real_periodic_flag_separate_from_completion(config, forward, periodic):
    forward["convergence"] = {"revs": 1 if periodic is None else 2, "periodic_ok": periodic}
    result = studio.run_propeller_design(config, Mock())
    assert result["ok"] and result["target_met"] is None
    assert result["solver_ok"] is (periodic is True)
    assert result["degraded"] is (periodic is not True)
    assert isinstance(result["degraded_reason"], str)


def test_stale_artifact_and_invalid_solver_not_success(config, forward):
    (config.output_dir / "propeller_model.vsp3").write_bytes(b"old")
    forward["paths"] = {}
    result = studio.run_propeller_design(config, Mock())
    assert not result["ok"] and result["degraded"] and result["model_path"] is None
    assert result["exports"]["vsp3"] is None
    forward["paths"] = {"vsp3": str(config.output_dir / "current.vsp3")}
    forward["performance"]["power_w"] = float("nan")
    result = studio.run_propeller_design(config, Mock())
    assert not result["ok"] and not result["solver_ok"] and result["degraded"]


def test_unconverged_inverse_is_not_evidence_of_success(config, forward):
    config.prompt = "目标推力 12 N"
    forward["convergence"]["periodic_ok"] = False
    result = studio.run_propeller_design(config, Mock())
    assert result["target_met"] is None and not result["solver_ok"]
    assert "未达到周期收敛" in result["summary"] and "无法判定" in result["summary"]


def test_report_uses_final_result_over_inverse_prediction(config, forward):
    from docx import Document
    from ai_design.propeller_studio.prop_report import generate_propeller_report

    config.prompt = "目标推力 15 N"
    result = studio.run_propeller_design(config, Mock())
    assert not result["target_met"]
    args = studio.generate_propeller_report.call_args
    report = generate_propeller_report(*args.args, **args.kwargs)
    text = "\n".join(p.text for p in Document(report).paragraphs)
    assert "最终复算" in text and "未达标" in text and "达标状态=达标" not in text


def test_inverse_fallback_is_visible(config, forward):
    config.prompt = "目标推力 15 N，直径 0.4 m"
    studio.run_inverse_design.return_value = {"ok": False, "design": {"diameter_m": 1.0}}
    result = studio.run_propeller_design(config, Mock())
    assert result["metrics"]["propeller"]["spec"]["diameter_m"] == 0.4
    assert result["target_met"] is False and result["degraded"]
    assert "反推失败" in result["degraded_reason"]


def test_failed_ga_reports_fallback(config, forward, monkeypatch):
    config.task = "ga"
    monkeypatch.setattr(studio.genetic_optimizer, "optimize_design", Mock(return_value={"ok": False}))
    result = studio.run_propeller_design(config, Mock())
    assert result["mode"] == "ga" and result["solver_ok"] and result["degraded"]
    assert "回退" in result["degraded_reason"] and "回退" in result["summary"]
