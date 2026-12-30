"""Three-domain result contract, model boundary and rollback regressions."""

import json
from pathlib import Path

import pytest

from ai_design import PRODUCT_VERSION, __version__, providers
from ai_design.agent import DesignAgent
from ai_design.config import AIConfig, ConfigError
from ai_design.designer import parse_requirements
from ai_design.logging_util import Logger
from ai_design.studio_support import StudioLLMError, extract_json_object
from ai_design_agent import main, write_result
from test_agent import FakeDesigner


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENVSP_AI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-localhost")
    return AIConfig.from_dict({
        "provider": "custom", "model": "test", "base_url": "http://127.0.0.1:9/v1",
        "prompt": "设计一架 25 kg 电动飞机", "mode": "llm", "domain": "aircraft",
        "output_dir": str(tmp_path / "out"), "design": {"phase0_extract": True},
    })


def make_agent(cfg, chat):
    logger = Logger(echo=False)
    designer = FakeDesigner(cfg, logger)

    def parse(prompt=None):
        designer.spec = parse_requirements(prompt or cfg.prompt)
        return designer.spec

    designer.parse_requirements = parse
    return DesignAgent(cfg, designer=designer, logger=logger, provider_chat=chat)


@pytest.mark.parametrize("url", ["localhost:11434/v1", "http://[::1]:8080/v1", "127.0.0.1:8000"])
def test_loopback_only_without_key(cfg, url, monkeypatch):
    cfg.base_url = url
    assert cfg.can_use_llm and not cfg.effective_api_key
    cfg.validate()
    for name in ("OPENAI_API_KEY", "AERO_AI_API_KEY", "AI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    cfg.base_url = "https://localhost.example.org/v1"
    assert not cfg.can_use_llm
    with pytest.raises(ConfigError):
        cfg.validate()


@pytest.mark.parametrize("text", ['{"rpm":NaN}', '{"rpm":1e400}', '{"rpm":-Infinity}', '[]'])
def test_invalid_structured_response(text):
    with pytest.raises(StudioLLMError):
        extract_json_object(text)


def test_phase0_fusion_failure_does_not_mutate_rules(cfg, monkeypatch):
    cfg.mode = "auto"
    agent = make_agent(cfg, lambda *a, **kw: {"content": '{"altitude_m":1500}'})
    d = agent.designer
    original = d.parse_requirements()
    d.parent_result = "parent"
    d.case_applied = {"unchanged": 1}

    def fail(candidate):
        candidate.mtow_kg = 900
        candidate.sources.clear()
        d.case_applied.clear()
        raise ValueError("failed to merge")

    monkeypatch.setattr(d, "load_parent_design", fail, raising=False)
    agent._run_phase0_extraction(cfg.prompt)
    assert d.spec is original and d.spec.mtow_kg == 25 and d.spec.sources
    assert d.case_applied == {"unchanged": 1}
    assert agent.llm_calls == 1 and agent.degradation


def test_model_notes_never_override_contract(cfg, tmp_path):
    def reply(*args, **kw):
        assert not args[1]
        return {"content": "全部硬约束满足" if kw["tools"] else "{}"}

    agent = make_agent(cfg, reply)
    analyze = agent.designer.run_analysis

    def infeasible():
        result = analyze()
        agent.designer.metrics["design_decision"] = {
            "feasibility_status": "infeasible_for_evaluated_constraints",
            "constraints": [{"quantity": "span_max", "status": "fail", "hard": True},
                            {"quantity": "payload", "status": "unknown", "hard": True}],
        }
        return result

    agent.designer.run_analysis = infeasible
    result = agent.run()
    assert result["ok"] and result["solver_ok"] and result["target_met"] is False
    assert result["llm_calls"] == 2 and result["tool_calls"] == 0
    assert result["llm_summary"] == "全部硬约束满足"
    assert result["llm_summary"] not in result["summary"]
    assert all(k in result["summary"] for k in ("未满足", "span_max", "payload"))
    stored = json.loads(write_result(tmp_path, result).read_text(encoding="utf-8"))
    assert stored["target_met"] is False and stored["llm_calls"] == 2
    assert "not-for-localhost" not in json.dumps(stored)


@pytest.mark.parametrize("domain", ["aircraft", "propeller", "airfoil"])
def test_strict_failure_no_offline_retry(cfg, domain):
    cfg.domain = domain
    cfg.prompt = {"airfoil": "请分析NACA 4415翼型", "propeller": "设计一副电动螺旋桨"}.get(domain, cfg.prompt)

    def fail(*args, **kwargs):
        raise providers.ProviderError("offline", kind="network")

    agent = make_agent(cfg, fail)
    result = agent.run()
    assert not result["ok"] and result["error"] and not result["degraded"]
    assert result["llm_called"] and result["llm_calls"] == 1
    assert result["requested_mode"] == result["effective_mode"] == "llm"
    assert not agent.designer.last_offline_prompt
    assert not list(Path(cfg.output_dir).glob("*.vsp3"))


@pytest.mark.parametrize("domain", ["propeller", "airfoil"])
@pytest.mark.parametrize("mode", ["auto", "offline", "llm"])
def test_studio_dispatch_parent_and_mode(cfg, monkeypatch, tmp_path, domain, mode):
    cfg.mode = mode
    cfg.domain = "auto"
    cfg.task = "modify"
    cfg.prompt = "只调整工况"
    path = tmp_path / "result.json"
    path.write_text(json.dumps({"metrics": {domain: {"name": "base"}}}), encoding="utf-8")
    cfg.parent_result = str(path)
    expected = "llm" if mode == "llm" else "offline"

    def studio(config, logger, *, provider_chat, parent):
        assert config.prompt == "只调整工况" and parent["domain"] == domain
        if provider_chat:
            provider_chat()
        return {"ok": True, "mode": "modify", "quick_model_only": True,
                "changes": {"sample": {"before": 1, "after": 2}}}

    def chat():
        if mode == "auto":
            raise StudioLLMError("bad response")
        assert mode != "offline"

    monkeypatch.setattr(f"ai_design.{domain}_studio.run_{domain}_design", studio)
    result = make_agent(cfg, chat).run()
    disk = json.loads((Path(cfg.output_dir) / "result.json").read_text(encoding="utf-8"))
    for name in ("config", "changes", "parent_result", "modify", "degraded", "llm_calls",
                 "effective_mode", "requested_mode", "solver_ok", "target_met"):
        assert disk[name] == result[name]
    assert disk["ok"] and disk["domain"] == domain and disk["effective_mode"] == expected
    assert disk["llm_calls"] == int(mode != "offline")
    assert disk["degraded"] == bool(disk["degraded_reason"]) == (mode == "auto")


@pytest.mark.parametrize("parent", [None, "{}", "not json", '{"ok":false}', '{"metrics":{"airfoil":{"name":"a"}}}'])
def test_invalid_or_wrong_domain_parent_fails_before_call(cfg, tmp_path, parent):
    cfg.task = "modify"
    cfg.domain = "propeller"
    if parent is not None:
        path = tmp_path / "parent.json"
        path.write_text(parent, encoding="utf-8")
        cfg.parent_result = str(path)
    result = make_agent(cfg, lambda: pytest.fail("must not call provider")).run()
    assert not result["ok"] and not result["llm_called"] and result["error"]


def test_cli_rejected_configuration_keeps_domain_and_mode(tmp_path, monkeypatch):
    for name in AIConfig(provider="deepseek").api_key_env_names:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("ai_design_agent._cleanup_old_temp_dirs", lambda: None)
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"provider": "deepseek", "domain": "airfoil", "mode": "llm",
                               "prompt": "分析 NACA 4415 翼型", "output_dir": str(tmp_path)}),
                   encoding="utf-8")
    assert main(["--config", str(job)]) == 1
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert not result["ok"] and not result["llm_called"] and not result["degraded"]
    assert result["domain"] == "airfoil" and result["requested_mode"] == "llm"
    assert result["solver_ok"] is None and result["target_met"] is None
    assert "api_key" in result["error"]


def test_product_version_is_distinct_from_backend_version(cfg, tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    text = capsys.readouterr().out
    assert PRODUCT_VERSION == "V3.1" and PRODUCT_VERSION in text and __version__ in text
    cfg.mode = "offline"
    result = make_agent(cfg, lambda: pytest.fail("offline")).run()
    stored = json.loads(write_result(tmp_path, result).read_text(encoding="utf-8"))
    assert stored["product_version"] == result["product_version"] == PRODUCT_VERSION
    assert stored["version"] == __version__
