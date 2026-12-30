"""整机工具的事务、输入边界与显式需求保护（不调用 OpenVSP 或网络）。"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_design.config import AIConfig
from ai_design.designer import Designer, DesignSpec
from ai_design.logging_util import Logger
from ai_design.tools import ToolExecutor, _is_unsafe_airfoil_arg
from ai_design.vsp_bridge import VSPBridge, VSPError


class Bridge:
    def __init__(self):
        self.calls = 0
        self.components = ["old"]
        self.vsp3_path = None

    def build_geometry(self, geometry):
        self.calls += 1
        self.components = ["new"]
        return {"totals": {"component_count": 1}, "components": self.components}

    def save_vsp3(self, path):
        path.write_bytes(b"new")
        self.vsp3_path = str(path)
        return self.vsp3_path

    def version(self):
        return "test"


@pytest.fixture
def tool(tmp_path):
    cfg = AIConfig(output_dir=str(tmp_path / "out"), mode="offline")
    logger = Logger(log_file=tmp_path / "test.log", echo=False)
    d = Designer(cfg, logger, bridge=Bridge())
    d.spec = DesignSpec()
    d.geometry = {"wing": {"span_m": 3.0, "root_chord_m": 0.6, "tip_chord_m": 0.3,
                           "sweep_deg": 0.0, "airfoil": "NACA4412"}}
    d.metrics = {"geometry": d.geometry}
    d.analysis = {"pass": 3}
    d.geometry_version = d._analyzed_version = d._reported_version = 4
    d._analysis_pass = 3
    d.airfoil_selection = {"name": "old"}
    model = d.output_dir / "design_model.vsp3"
    model.write_bytes(b"old")
    d.model_path = d.bridge.vsp3_path = str(model)
    d.report_path = "report.docx"
    d.exports = {"vsp3": d.model_path}
    return ToolExecutor(d, logger)


def snapshot(d):
    state = {k: v for k, v in vars(d).items()
             if k not in ("config", "bridge", "logger") and not callable(v)}
    values = deepcopy(state)
    components = d.bridge.components

    def check():
        for k, original in state.items():
            assert getattr(d, k) is original, k
            assert original == values[k], k
        assert d.bridge.components is components
        assert d.bridge.vsp3_path == d.model_path
        if d.model_path:
            assert Path(d.model_path).read_bytes() == b"old"

    return check


def test_modify_keeps_full_wing_when_gui_also_passes_trimmed_case(tool, tmp_path):
    import json
    from ai_design.agent import DesignAgent

    d = tool.designer
    d.config.task = "modify"
    d.config.prompt = "仅把主翼上反角改为 5 度，保持其余参数不变"
    d.parent_model = d.case_model = d.model_path
    d.parent_result = str(tmp_path / "previous.json")
    Path(d.parent_result).write_text(json.dumps({"metrics": {"design": {
        "wing_area_m2": 1.5665, "aspect_ratio": 9, "dihedral_deg": 3,
        "mtow_kg": 25, "payload_kg": 5, "airfoil_root": "NACA4412",
    }}}), encoding="utf-8")
    d.geometry = d.spec = None
    d.parse_requirements()
    d.build_aircraft()
    assert d.case_summary is None and d.geometry["wing"]["dihedral_deg"] == 5
    assert d.geometry["wing"]["span_m"] == pytest.approx(3.7548, abs=0.0001)
    msg = DesignAgent(d.config, logger=d.logger, designer=d)._modify_prompt_block()
    assert "1.5665" in msg and "3.7548" in msg
    rejected = tool.execute("openvsp_build_aircraft", {"wing_area_m2": 1.3949, "aspect_ratio": 8.384})
    assert not rejected["ok"] and d.spec.wing_area_m2 == 1.5665


@pytest.mark.parametrize("args", [
    {"mtow_kg": 35, "aspect_ratio": -1},
    {"speed_min_ms": 40, "airfoil": "//server/share/bad.dat"},
    {"airfoil": "NACA0012", "canard_airfoil": "../bad.dat"},
    {"mtow_kg": True}, {"speed_min_ms": "32"}, {"sweep_deg": float("inf")},
    {"aspect_ratio": float("nan")}, {"payload_kg": None}, {"mtow_kg": 10**500},
    {"configuration": "unknown"}, {"engine": ["electric"]}, {"engine": "invalid"},
    {"fuselage_style": "unknown"}, {"winglet_enabled": "false"}, {"twin_vtail": 1},
    {"airfoil": {}}, {"canard_airfoil": "  "}, {"airfoil_root": "bad.dat"},
    {"speed_min_ms": 50, "speed_max_ms": 40}, {"speed_cruise_ms": 55},
])
def test_tool_rejected_atomic(tool, args, monkeypatch):
    d = tool.designer
    monkeypatch.setattr(d, "build_aircraft", lambda: pytest.fail("不应进入建模"))
    unchanged = snapshot(d)
    result = tool.execute("build_aircraft", args)
    assert result["ok"] is False and result["error"]
    unchanged()


@pytest.mark.parametrize("value", [True, False, "5", None, [], float("inf"), float("nan"), 10**500])
def test_modify_rejects_before_call(tool, value, monkeypatch):
    monkeypatch.setattr(tool.designer, "modify_parameter", lambda *a: pytest.fail("不应进入修改"))
    result = tool.execute("modify_parameter", {"component": "wing", "parameter": "sweep", "value": value})
    assert result["ok"] is False and "value" in result["error"]


def test_uiuc_and_exact_attachment_only(tool, tmp_path):
    d = tool.designer
    library = Path(__file__).resolve().parents[1] / "assets" / "airfoils_uiuc"
    attached = tmp_path / "attached.af"
    attached.write_text("test", encoding="ascii")
    d.config.attachments = [str(attached)]
    for name in ("Clark Y", str(library / "ag16.dat"), str(attached), str(d.output_dir / "local.dat")):
        assert not _is_unsafe_airfoil_arg(name, d)
    for name in (str(tmp_path / "sibling.dat"), str(library / ".." / "other.dat"),
                 str(d.output_dir / "file.txt"), str(d.output_dir / "a.txt:stream.dat"),
                 r"\\host\share\a.dat", "//host/share/a.dat", "bad\0name"):
        assert _is_unsafe_airfoil_arg(name, d)


def test_uiuc_path_reaches_xfoil(tool, monkeypatch):
    from ai_design import airfoil_studio

    path = Path(__file__).resolve().parents[1] / "assets" / "airfoils_uiuc" / "ag16.dat"
    monkeypatch.setattr(airfoil_studio, "analyze_airfoil", lambda af, cond: {"ok": True})
    result = tool.execute("analyze_airfoil_xfoil", {"airfoil": str(path)})
    assert result["ok"], result


@pytest.mark.parametrize("failure", ["exception", "status"])
def test_failed_build_restores_objects_and_model(tool, monkeypatch, failure):
    d = tool.designer
    unchanged = snapshot(d)
    reached = []

    def fail():
        reached.append(d.spec.mtow_kg)
        d.spec.sources["other"] = "mutated"
        d.geometry["wing"]["span_m"] = 99
        d.airfoil_selection.clear()
        d.metrics.clear()
        d.exports.clear()
        d._invalidate_downstream()
        d.geometry_version += 1
        d.bridge.build_geometry(d.geometry)
        d.bridge.save_vsp3(d.output_dir / "design_model.vsp3")
        if failure == "exception":
            raise VSPError("save failed")
        return {"ok": False, "error": "save failed"}

    monkeypatch.setattr(d, "build_aircraft", fail)
    result = tool.execute("build_aircraft", {"mtow_kg": 37, "airfoil": "NACA0012"})
    assert reached == [37]
    assert not result["ok"] and "save failed" in result["error"]
    unchanged()


def test_failed_first_build_rolls_back_parse_and_output(tool, monkeypatch):
    d = tool.designer
    d.spec = d.geometry = d.model_path = d.bridge.vsp3_path = None
    d.output_dir = d.output_dir / "first"
    d.output_dir.mkdir()
    unchanged = snapshot(d)

    def fail():
        d.bridge.save_vsp3(d.output_dir / "design_model.vsp3")
        raise VSPError("first build failed")

    monkeypatch.setattr(d, "build_aircraft", fail)
    result = tool.execute("build_aircraft", {"airfoil": "NACA0012"})
    assert not result["ok"] and "first build failed" in result["error"]
    unchanged()
    assert not (d.output_dir / "design_model.vsp3").exists()


def test_native_bridge_reloads_restored_model(tool, monkeypatch):
    d = tool.designer
    bridge = VSPBridge.__new__(VSPBridge)
    bridge.components = ["old"]
    bridge.vsp3_path = d.model_path
    events = []
    bridge._vsp = SimpleNamespace(
        ClearVSPModel=lambda: events.append("clear"),
        ReadVSPFile=lambda path: events.append(Path(path).read_bytes()),
        Update=lambda: events.append("update"),
    )
    d.bridge = bridge
    unchanged = snapshot(d)

    def fail():
        bridge.components = ["new"]
        Path(d.model_path).write_bytes(b"partial")
        raise RuntimeError("partial write")

    monkeypatch.setattr(d, "build_aircraft", fail)
    result = tool.execute("build_aircraft", {})
    assert not result["ok"] and "partial write" in result["error"]
    assert events == ["clear", b"old", "update"]
    unchanged()


def test_missing_save_result_is_failure(tool, monkeypatch):
    d = tool.designer
    unchanged = snapshot(d)

    def save(path):
        path.write_bytes(b"partial")

    monkeypatch.setattr(d.bridge, "save_vsp3", save)
    result = tool.execute("build_aircraft", {"airfoil": "NACA0012"})
    assert not result["ok"] and "VSP3" in result["error"]
    unchanged()


@pytest.mark.parametrize("component, parameter, value", [("wing", "sweep", 5), ("spec", "sm", 0.15)])
@pytest.mark.parametrize("failure", ["exception", "status"])
def test_modify_analysis_failure_after_save(tool, monkeypatch, component, parameter, value, failure):
    d = tool.designer
    d.airfoil_locked = True
    unchanged = snapshot(d)

    def fail():
        assert Path(d.model_path).read_bytes() == b"new"
        if failure == "exception":
            raise VSPError("analysis failed")
        return {"ok": False, "error": "analysis failed"}

    monkeypatch.setattr(d, "run_analysis", fail)
    result = tool.execute("modify_parameter", {"component": component, "parameter": parameter, "value": value})
    assert not result["ok"] and "analysis failed" in result["error"]
    assert d.bridge.calls == 1
    unchanged()


@pytest.mark.parametrize("args", [
    {"mtow_kg": 35}, {"configuration": "vtail"}, {"engine": "piston"},
    {"max_span_m": 6}, {"airfoil": "NACA0012"}, {"speed_min_ms": 26},
    {"speed_cruise_ms": 26}, {"altitude_m": 0},
])
def test_user_constraints(tool, args, monkeypatch):
    d = tool.designer
    d.parse_requirements("设计一架常规布局电动无人机，最大起飞重量 25 kg，海拔 1000 m，"
                         "巡航速度 25 m/s，翼展不超过 4.5 m，NACA 4412 翼型")
    monkeypatch.setattr(d, "build_aircraft", lambda: pytest.fail("不应覆盖用户约束"))
    unchanged = snapshot(d)
    result = tool.execute("build_aircraft", args)
    assert not result["ok"] and result["error"]
    unchanged()


@pytest.mark.parametrize("args", [{"configuration": "flying_wing"}, {"engine": "piston"}])
def test_excluded_preferences(tool, args, monkeypatch):
    d = tool.designer
    d.spec.requirement_set = {"aircraft_preferences": {
        "excluded_configurations": ["flying_wing"], "excluded_engines": ["piston"]}}
    monkeypatch.setattr(d, "build_aircraft", lambda: pytest.fail("不应使用排除项"))
    assert not tool.execute("build_aircraft", args)["ok"]


@pytest.mark.parametrize("component, parameter, value", [
    ("spec", "sm", 0.2), ("wing", "sweep", 10), ("wing", "span_m", 5),
    ("wing", "airfoil", 1), ("spec", "winglet_enabled", 2),
])
def test_modify_cannot_bypass_locks(tool, monkeypatch, component, parameter, value):
    d = tool.designer
    d.spec.max_span_m = 4
    d.spec.sources = {"max_span_m": "匹配「翼展」", "sweep_deg": "forward_ui",
                      "static_margin": "requirements/static_margin"}
    monkeypatch.setattr(d, "modify_parameter", lambda *a: pytest.fail("不应进入修改"))
    args = {"component": component, "parameter": parameter, "value": value}
    assert not tool.execute("modify_parameter", args)["ok"]


def test_build_commits_copy_preserves_sources_and_syncs_speed(tool):
    d = tool.designer
    old = d.spec
    old.sources = {"mtow_kg": "匹配「50 kg」", "configuration": "默认常规布局"}
    before = deepcopy(old)
    args = {"mtow_kg": 50, "dihedral_deg": 5, "configuration": "canard",
            "airfoil": "NACA0012", "speed_min_ms": 40, "winglet_enabled": False}
    result = tool.execute("openvsp_build_aircraft", args)
    assert result["ok"], result
    assert d.spec is not old and old == before
    assert d.spec.sources["mtow_kg"] == before.sources["mtow_kg"]
    assert d.spec.sources["dihedral_deg"] == "llm_tool"
    assert d.spec.speed_cruise_ms == 42 and d.spec.configuration == "canard"
    assert d.airfoil_locked and d.spec.airfoil_locked and d.spec.airfoil_root == "NACA0012"
    assert d.geometry_version == 5 and d.has_stale_analysis and d.has_stale_report
    assert Path(d.model_path).read_bytes() == b"new"


def test_modify_commits_copy_and_preserves_origin(tool, monkeypatch):
    d = tool.designer
    old_spec, old_geo = d.spec, d.geometry
    d.spec.sources["static_margin"] = "requirements/static_margin"
    d.airfoil_locked = True
    monkeypatch.setattr(d, "run_analysis", lambda: {"ok": True})
    result = tool.execute("modify_parameter", {"component": "wing", "parameter": "sweep", "value": 9})
    assert result["ok"], result
    assert old_spec.sweep_deg == old_geo["wing"]["sweep_deg"] == 0
    assert d.spec.sweep_deg == d.geometry["wing"]["sweep_deg"] == 9
    result = tool.execute("modify_parameter", {"component": "spec", "parameter": "sm", "value": 0.1})
    assert result["ok"], result
    assert d.spec.sources["static_margin"] == "requirements/static_margin"


@pytest.mark.parametrize("locked", [True, False])
def test_ga_respects_locks_and_rolls_back_failed_analysis(tool, monkeypatch, locked):
    from ai_design import ga_optimizer

    d = tool.designer
    d.airfoil_locked = d.spec.airfoil_locked = True
    if locked:
        d.spec.sources["sweep_deg"] = "forward_ui"
    unchanged = snapshot(d)
    original_ga = d.config.ga
    best = {"feasible": True, "genome": {"aspect_ratio": 8.5, "sweep_deg": 12}}
    monkeypatch.setattr(ga_optimizer, "GAOptimizer", lambda **kw: SimpleNamespace(
        optimize=lambda: {"ok": True, "best": best}))
    monkeypatch.setattr(d, "run_analysis", lambda: {"ok": False, "error": "analysis failed"})
    result = tool.execute("run_ga_optimize", {})
    assert not result["ok"]
    assert ("sweep_deg" if locked else "analysis failed") in result["error"]
    assert d.bridge.calls == (0 if locked else 1)
    assert d.config.ga is original_ga
    unchanged()


def test_ga_unselected_candidate_not_exported(tool, monkeypatch):
    from ai_design import ga_optimizer

    d = tool.designer
    before = deepcopy(d.spec)
    old_components = d.bridge.components

    def optimizer(**kwargs):
        kwargs["spec"].airfoil_root = "NACA0012"
        kwargs["designer"].airfoil_locked = True
        d.bridge.build_geometry({})
        d.bridge.vsp3_path = "trial.vsp3"
        return SimpleNamespace(
            optimize=lambda: {"best": {"feasible": False, "genome": {"sweep_deg": 20}}},
            baseline_genome={}, ga=SimpleNamespace(population=4, generations=2),
        )

    monkeypatch.setattr(ga_optimizer, "GAOptimizer", optimizer)
    result = tool.execute("run_ga_optimize", {})
    assert result["ok"] and not result["applied"]
    assert d.spec == before and not d.airfoil_locked
    assert d.bridge.components is old_components and d.bridge.vsp3_path == d.model_path
    assert d.metrics["optimization"]["rebuild"] is False
