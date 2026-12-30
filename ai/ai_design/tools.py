"""OpenAI 工具 schema 与执行器。

工具名统一使用下划线前缀 ``openvsp_``（与 MCP / 各厂商 tool calling 兼容）；
同时接受不带前缀的旧名字作为别名（build_aircraft → openvsp_build_aircraft）。

执行器绑定 :class:`ai_design.designer.Designer`，所有异常都归一化为
``{"ok": false, "error": "..."}`` 返回给模型，让模型自行修正，不直接抛给用户。
"""

from __future__ import annotations

import json
import math
import re
from copy import copy, deepcopy
from functools import wraps
from pathlib import Path
from typing import Any, Callable

from .designer import ENGINE_LABELS, Designer
from .logging_util import Logger
from .vsp_bridge import VSP_API_LOCK, VSPBridge, VSPError

# --------------------------------------------------------------------------- #
# Schema
# --------------------------------------------------------------------------- #
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "openvsp_get_geometry",
            "description": "查看当前已建立的 OpenVSP 几何摘要（机翼/机身/尾翼参数、"
                           "参考量、模型文件路径）。在建模后用于确认几何。",
            "parameters": {"type": "object", "properties": {},
                           "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_list_fuselage_styles",
            "description": "列出机身规则。当前规则为十截面圆筒机身（首尾 0.5R、其余 R、圆形端盖）："
                           "长度按经验翼展比与尾臂确定，最大半径按质量/容积/长径比约束确定；"
                           "可在 openvsp_build_aircraft 中通过 fuselage_style=circular_profile 显式指定。",
            "parameters": {"type": "object", "properties": {},
                           "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_list_airfoils",
            "description": "从本机 Profili 翼型库（含 2200+ 翼型）或内置 NACA 翼型中，"
                           "按任务类型、雷诺数、马赫数、厚度范围筛选候选翼型；"
                           "返回名称、厚度、弯度、评分与选择理由。选择翼型前调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "purpose": {"type": "string",
                                "enum": ["general", "flying_wing", "high_speed",
                                         "low_re", "endurance"],
                                "description": "任务类型：常规/飞翼/高速/低Re/长航时"},
                    "reynolds": {"type": "number", "description": "设计雷诺数"},
                    "mach": {"type": "number", "description": "设计马赫数"},
                    "thickness_min": {"type": "number", "description": "最小相对厚度 %"},
                    "thickness_max": {"type": "number", "description": "最大相对厚度 %"},
                    "count": {"type": "integer", "description": "返回候选数量，默认 8"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_analyze_mission_envelope",
            "description": "基于多阶段任务约束图（W/S - T/W & P/W Matching Chart）与能量闭合模型，"
                           "计算失速/起飞滑跑/爬升/升限/巡航/续航/稳盘/高速约束下的最优翼载、"
                           "推荐机翼面积/展弦比/后掠角/梢根比/上反角、翼型选型方向及电池或燃油续航闭合校核。"
                           "建议在初次建模前调用以获得物理最优起点。",
            "parameters": {
                "type": "object",
                "properties": {
                    "configuration": {
                        "type": "string",
                        "enum": ["conventional", "vtail", "flying_wing", "canard", "tandem"],
                        "description": "可选：评估指定构型的任务包线；省略则采用当前需求构型",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_compare_layouts",
            "description": "在相同硬任务约束下定量对比常规尾翼 / V 尾 / 飞翼 / 鸭翼 / 串列翼等多种气动布局，"
                           "返回各构型的可行性、预估巡航 L/D、失速速度、续航、主导约束与综合排序推荐。"
                           "适合用户未指定布局或显式要求多构型权衡对比时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "layouts": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["conventional", "vtail", "flying_wing", "canard", "tandem"],
                        },
                        "description": "待对比布局列表，省略则按需求自动选择（自动排除用户否定的布局）",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_diagnose_design",
            "description": "对当前 VSPAERO 分析结果、设计决策契约、静稳定性导数与粘性失速/阻力修正进行根因诊断，"
                           "输出按优先级排序的具体工程修正建议（含目标参数与调整方向）。"
                           "在每轮 VSPAERO 分析后、决定是否修改参数或结束前调用。",
            "parameters": {"type": "object", "properties": {},
                           "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_run_ga_optimize",
            "description": "在当前设计点附近运行构型自适应 6 维遗传算法（GA）多参数优化：融入全机粘性寄生阻力 CD0、"
                           "失速/翼展/静稳定/配平/航向尾容约束与 RBF 代理预筛，并输出帕累托前沿。",
            "parameters": {
                "type": "object",
                "properties": {
                    "objective": {
                        "type": "string",
                        "enum": ["max_ld", "max_endurance", "max_climb", "max_cl", "min_cd"],
                        "description": "优化目标，默认 max_ld",
                    },
                    "max_evaluations": {
                        "type": "integer",
                        "description": "最大真实 VSPAERO 评估次数（建议 6~16，默认 8）",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_build_aircraft",
            "description": "根据设计要求建立/重建 OpenVSP 无人机模型：解析需求 → "
                           "任务驱动机翼/尾翼/机身参数 sizing → 生成 .vsp3。未提供的参数沿用"
                           "已解析的设计需求。",
            "parameters": {
                "type": "object",
                "properties": {
                    "mtow_kg": {"type": "number", "description": "最大起飞重量 kg"},
                    "payload_kg": {"type": "number", "description": "任务载荷质量 kg"},
                    "altitude_m": {"type": "number", "description": "设计飞行高度 m"},
                    "speed_min_ms": {"type": "number", "description": "最小飞行速度 m/s"},
                    "speed_max_ms": {"type": "number", "description": "最大飞行速度 m/s"},
                    "speed_cruise_ms": {"type": "number", "description": "巡航速度 m/s"},
                    "stall_speed_max_ms": {"type": "number", "description": "最大允许失速速度 m/s"},
                    "configuration": {
                        "type": "string",
                        "enum": ["conventional", "vtail", "flying_wing", "canard", "tandem"],
                        "description": "气动布局：常规尾翼 / V 尾 / 飞翼 / 鸭翼 / 串列翼",
                    },
                    "engine": {"type": "string",
                               "enum": list(ENGINE_LABELS),
                               "description": "动力形式，如 electric / EJ115 / TWP50 / turboprop / turbojet / piston / hybrid"},
                    "aspect_ratio": {"type": "number", "description": "机翼展弦比"},
                    "wing_area_m2": {"type": "number", "description": "机翼面积 m²"},
                    "max_span_m": {"type": "number", "description": "翼展上限 m"},
                    "airfoil": {"type": "string", "description": "翼型，如 NACA4412 / Clark Y / SD7062 / MH 60"},
                    "static_margin": {"type": "number",
                                      "description": "静稳定裕度（小数，0.10 表示 10%）"},
                    "taper_ratio": {"type": "number",
                                    "description": "机翼梢根比，常规 0.35~0.70"},
                    "sweep_deg": {"type": "number",
                                  "description": "机翼后掠角（度）"},
                    "dihedral_deg": {"type": "number",
                                     "description": "机翼上反角（度），低速无人机常用 0~5°"},
                    "twist_deg": {"type": "number",
                                  "description": "翼尖相对翼根几何扭转角（度，负值表示洗出/washout；飞翼常用 -3°~-6°）"},
                    "wing_incidence_deg": {"type": "number", "description": "主翼整翼安装角（度，正值抬头）"},
                    "winglet_enabled": {"type": "boolean", "description": "是否启用对称翼梢小翼（飞翼默认 true）"},
                    "winglet_scale": {"type": "number", "description": "翼梢小翼高度缩放系数（默认 1.0）"},
                    "flying_wing_vertical_tail": {"type": "boolean", "description": "飞翼是否加装中央垂尾（仅在无小翼或航向裕度不足时使用，默认 false）"},
                    "twin_vtail": {"type": "boolean", "description": "常规布局是否采用双垂尾（默认 false）"},
                    "canard_area_scale": {"type": "number", "description": "鸭翼面积比例系数（默认 1.0，按 Vc≈0.34 自动定面积）"},
                    "canard_incidence_deg": {"type": "number", "description": "鸭翼正安装角（度，默认 +3.5° 用于配平与先失速）"},
                    "canard_airfoil": {"type": "string", "description": "鸭翼翼型（默认 NACA2412 弯度翼型）"},
                    "tandem_rear_scale": {"type": "number", "description": "串列翼后翼面积比例系数（默认 1.0，对应 85% 前翼面积）"},
                    "tandem_decalage_deg": {"type": "number", "description": "串列翼前翼相对后翼正安装角差（度，默认 +1.3°）"},
                    "tandem_stagger_z_ratio": {"type": "number", "description": "串列翼前后翼垂向错位目标 Δz/MAC（默认 0.35）"},
                    "tail_dihedral_deg": {"type": "number", "description": "V 尾上反角（度，正 V 尾 20~65°，倒 V 尾 -65~-20°）"},
                    "tail_volume_h": {"type": "number",
                                      "description": "平尾容量系数 Vh，目标约 0.35~0.80"},
                    "tail_volume_v": {"type": "number",
                                      "description": "垂尾容量系数 Vv，目标约 0.03~0.05"},
                    "fuselage_length_m": {"type": "number", "description": "显式机身长度 m"},
                    "fuselage_diameter_m": {"type": "number", "description": "显式机身最大直径 m"},
                    "trim_roots_to_fuselage": {"type": "boolean",
                                               "description": "是否按机身宽度裁剪翼根/平尾根，默认 true"},
                    "fuselage_style": {
                        "type": "string",
                        "enum": ["circular_profile"],
                        "description": "机身规则：circular_profile（十截面圆筒，首尾半半径）",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_evaluate_design",
            "description": "按经验设计准则评估当前完成气动分析的设计：机翼参数、尾翼容量、"
                           "静稳定性、飞行品质（短周期/长周期/荷兰滚/滚转模态）与操纵性，"
                           "并返回通过/警告/失败项。用于迭代修改前判断。",
            "parameters": {"type": "object", "properties": {},
                           "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_modify_parameter",
            "description": "修改已建模型某个部件或总体 spec 参数并重建模型、重新分析。",
            "parameters": {
                "type": "object",
                "properties": {
                    "component": {
                        "type": "string",
                        "enum": ["wing", "winglet", "fuselage", "htail", "vtail", "vtail_right",
                                 "canard", "tandem_wing", "spec"],
                        "description": "部件名称（或 spec 表示总体参数如 static_margin / tail_volume_h / tail_volume_v / tail_dihedral_deg / twist_deg / winglet_scale / canard_incidence_deg / tandem_decalage_deg）",
                    },
                    "parameter": {
                        "type": "string",
                        "description": "参数名，例如 span_m / root_chord_m / tip_chord_m / "
                                       "sweep_deg / dihedral_deg / twist_deg / incidence_deg / cant_deg / panel_height_m / "
                                       "x_le_m / length_m / max_diameter_m / static_margin / tail_volume_h / tail_volume_v",
                    },
                    "value": {"type": "number", "description": "新数值（SI 单位）"},
                },
                "required": ["component", "parameter", "value"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_run_vspaero",
            "description": "运行 VSPAERO 气动分析（极曲线 polar + 稳定性导数 .stab），"
                           "返回 CLmax、(L/D)max、CD0、静稳定裕度等指标。",
            "parameters": {
                "type": "object",
                "properties": {
                    "aoa_start": {"type": "number", "description": "起始迎角 deg"},
                    "aoa_end": {"type": "number", "description": "终止迎角 deg"},
                    "aoa_npts": {"type": "integer", "description": "迎角点数"},
                    "betas": {"type": "array", "items": {"type": "number"},
                              "description": "侧滑角列表 deg"},
                    "velocity_ms": {"type": "number", "description": "来流速度 m/s"},
                    "stability": {"type": "boolean",
                                  "description": "是否计算稳定性导数（默认 true）"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_optimize",
            "description": "基于实测极曲线标定 CD0/Oswald 效率，在翼展与失速约束内"
                           "解析优化翼面积/展弦比，返回最优候选与预期改善。",
            "parameters": {
                "type": "object",
                "properties": {
                    "objective": {"type": "string",
                                  "enum": ["cruise_ld", "endurance", "climb"],
                                  "description": "优化目标，默认 cruise_ld"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_export",
            "description": "导出模型文件（.vsp3 / STL / DegenGeom CSV）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "formats": {"type": "array",
                                "items": {"type": "string",
                                          "enum": ["vsp3", "stl", "csv", "stp", "step", "iges", "obj"]},
                                "description": "导出格式列表，默认按配置导出 vsp3/stl/csv"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_generate_report",
            "description": "根据当前设计结果按内置模板生成中文 Word 气动设计报告（docx）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "报告标题"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_list_design_rules",
            "description": "列出内置气动公式与设计经验规则（仅作辅助，不是硬性规则）。"
                           "可按 category/level 查询，用于选择估算方法、检查适用域和权衡参数。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["mission", "wing", "drag", "tail", "stability",
                                 "performance", "mass", "aeroelastic", "uncertainty"],
                        "description": "规则类别；省略返回全部",
                    },
                    "level": {"type": "string", "enum": ["P0", "P1", "P2"],
                              "description": "优先级筛选"},
                    "query": {"type": "string", "description": "名称/公式关键词"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_design_propeller",
            "description": "使用 OpenVSP PROP + VSPAERO 非定常 + BEMT 反推设计螺旋桨（支持电动/油动/直升机、"
                           "单桨/共轴双桨、目标推力/功率反推、17+ 桨叶翼型及整机自动挂载）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "自然语言螺旋桨需求（如“需要 15 N 推力、直径 0.4 m、3 叶、4000 rpm 电动螺旋桨”）"},
                    "ga": {"type": "boolean", "description": "是否启用螺旋桨遗传算法优化，默认 false"},
                },
                "required": ["prompt"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_analyze_airfoil_xfoil",
            "description": "使用真实 XFOIL 6.99 计算二维翼型粘性气动极线（CL/CD/Cm/L/D、CLmax、LDmax），支持 UIUC 1,647 翼型库与 NACA 4 位。",
            "parameters": {
                "type": "object",
                "properties": {
                    "airfoil": {"type": "string", "description": "翼型名称（如 clarky、mh60、s1223、NACA 2412）"},
                    "reynolds": {"type": "number", "description": "雷诺数，默认 5e5"},
                    "mach": {"type": "number", "description": "马赫数，默认 0.0"},
                    "design_alpha": {"type": "number", "description": "设计迎角 (°)，默认 4.0"},
                },
                "required": ["airfoil"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "openvsp_design_airfoil",
            "description": "执行翼型 AI 选型、几何修型（弯度/厚度/前后缘刚性铰链襟翼）或 PARSEC-10 遗传算法优化，"
                           "产出 .dat、XFOIL 极线报告及 OpenVSP .vsp3。",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "翼型自然语言需求"},
                    "ga": {"type": "boolean", "description": "是否运行 PARSEC-10 遗传算法优化，默认 false"},
                },
                "required": ["prompt"],
                "additionalProperties": False,
            },
        },
    },
]

TOOL_NAMES = [item["function"]["name"] for item in TOOL_DEFINITIONS]

#: 兼容不带前缀的旧工具名
TOOL_ALIASES = {
    "build_aircraft": "openvsp_build_aircraft",
    "modify_parameter": "openvsp_modify_parameter",
    "run_vspaero": "openvsp_run_vspaero",
    "run_analysis": "openvsp_run_vspaero",
    "optimize": "openvsp_optimize",
    "export": "openvsp_export",
    "generate_report": "openvsp_generate_report",
    "get_geometry": "openvsp_get_geometry",
    "list_airfoils": "openvsp_list_airfoils",
    "list_fuselage_styles": "openvsp_list_fuselage_styles",
    "evaluate_design": "openvsp_evaluate_design",
    "list_design_rules": "openvsp_list_design_rules",
    "analyze_mission_envelope": "openvsp_analyze_mission_envelope",
    "compare_layouts": "openvsp_compare_layouts",
    "diagnose_design": "openvsp_diagnose_design",
    "run_ga_optimize": "openvsp_run_ga_optimize",
    "design_propeller": "openvsp_design_propeller",
    "analyze_airfoil_xfoil": "openvsp_analyze_airfoil_xfoil",
    "design_airfoil": "openvsp_design_airfoil",
}


def normalize_tool_name(name: str) -> str:
    value = str(name or "").strip()
    if value in TOOL_NAMES:
        return value
    return TOOL_ALIASES.get(value, value)


def tool_schemas() -> list[dict[str, Any]]:
    """返回可传给 chat/completions 的工具 schema 列表。"""
    return json.loads(json.dumps(TOOL_DEFINITIONS, ensure_ascii=False))


def _scalar_arguments(name: str, arguments: dict) -> dict:
    """只接受 schema 声明的 JSON 标量，不隐式转换布尔值或字符串。"""
    schema = next(t["function"]["parameters"] for t in TOOL_DEFINITIONS
                  if t["function"]["name"] == name)
    for key in schema.get("required", []):
        if key not in arguments:
            raise VSPError(f"缺少 {key} 参数")
    clean = {}
    for key, value in arguments.items():
        rule = schema["properties"].get(key)
        if not rule:
            raise VSPError(f"不支持参数 {key}")
        kind = rule["type"]
        if kind in ("number", "integer"):
            if type(value) not in (int, float) or (kind == "integer" and type(value) is not int):
                raise VSPError(f"{key} 必须为{'整数' if kind == 'integer' else '数值'}")
            try:
                if not math.isfinite(value):
                    raise VSPError(f"{key} 必须为有限数")
            except OverflowError:
                raise VSPError(f"{key} 超出数值范围") from None
            if kind == "number":
                value = float(value)
        elif kind == "boolean":
            if not isinstance(value, bool):
                raise VSPError(f"{key} 必须为布尔值")
        elif kind == "string":
            if not isinstance(value, str) or not value.strip():
                raise VSPError(f"{key} 必须为非空字符串")
            value = value.strip()
            if "enum" in rule and value not in rule["enum"]:
                raise VSPError(f"{key} 可选: {', '.join(rule['enum'])}")
        else:
            raise VSPError(f"{key} 不是标量参数")
        clean[key] = value
    return clean


# 只复制设计数据；桥接器、日志与配置等服务保持原实例。一次 deepcopy 保留 geometry / metrics 引用关系。
_MODEL_STATE = (
    "spec", "geometry", "analysis", "metrics", "model_path", "report_path", "exports",
    "optimization", "airfoil_locked", "airfoil_selection", "stability_iterations",
    "geometry_version", "_analysis_pass", "_analyzed_version", "_reported_version",
    "case_model", "case_parameters", "case_summary", "case_applied", "based_on_case",
    "parent_model", "parent_metrics_snapshot", "modification_applied",
)


def _model_files(designer: Designer) -> dict[Path, bytes | None]:
    if not getattr(designer, "output_dir", None):
        return {}
    root = Path(designer.output_dir).resolve()
    paths = {root / "design_model.vsp3"}
    current = getattr(designer, "model_path", None)
    if current:
        path = Path(current)
        if path.parent == root and path.suffix.lower() == ".vsp3":
            paths.add(path)
    files = {}
    for path in paths:
        if path.is_symlink() or path.resolve().parent != root:
            raise VSPError("拒绝通过链接写入模型")
        files[path] = path.read_bytes() if path.exists() else None
    return files


def _rollback_model(designer: Designer, files: dict, bridge_state: dict) -> None:
    from .run_store import RunStore

    bridge = getattr(designer, "bridge", None)
    reload_vsp = (isinstance(bridge, VSPBridge) and bridge._vsp is not None
                  and bridge.components is not bridge_state.get("components"))
    for key, value in bridge_state.items():
        setattr(bridge, key, value)
    for path, previous in files.items():
        if path.is_symlink():
            raise VSPError("模型回滚失败：输出路径已变为链接")
        if previous is None:
            if path.exists():
                _, failed = RunStore(path.parent).new_run("failed_model")
                path.rename(failed / path.name)
        elif not path.exists() or path.read_bytes() != previous:
            path.write_bytes(previous)
    if reload_vsp:
        # 导出直接使用进程中的 OpenVSP 模型，不能只恢复 Python 字段。
        vsp = bridge.vsp
        vsp.ClearVSPModel()
        previous_path = Path(designer.model_path) if designer.model_path else None
        if previous_path in files and files[previous_path] is not None:
            vsp.ReadVSPFile(str(previous_path))
            vsp.Update()


def _check_airfoils(designer: Designer) -> None:
    for key in ("airfoil_root", "airfoil_tip", "canard_airfoil"):
        value = getattr(designer.spec, key, None)
        if value and (not isinstance(value, str) or _is_unsafe_airfoil_arg(value, designer)):
            raise VSPError(f"拒绝读取非授权路径或 UNC 翼型文件: {key}")


_QUANTITIES = {
    "mtow": "mtow_kg", "altitude": "altitude_m", "cruise_speed": "speed_cruise_ms",
    "minimum_speed": "speed_min_ms", "maximum_speed": "speed_max_ms",
    "stall_speed_max": "stall_speed_max_ms", "span_max": "max_span_m",
    "payload_mass": "payload_kg", "wing_area": "wing_area_m2", "aspect_ratio": "aspect_ratio",
    "wing_sweep": "sweep_deg", "wing_dihedral": "dihedral_deg",
}


def _check_override(designer: Designer, key: str, value: Any) -> bool:
    """返回是否需保留用户来源。重复同值不能把显式约束降级成工具建议。"""
    spec = designer.spec
    req = getattr(spec, "requirement_set", None) or {}
    prefs = req.get("aircraft_preferences") or {}
    source = str((getattr(spec, "sources", None) or {}).get(key, ""))
    if (source == "parent_result" and designer.config.task == "modify"
            and re.search(r"仅(?:把|将|改|调整)|只(?:把|将|改|调整)|保持.{0,60}不变|其[他余它].{0,12}不变",
                          getattr(spec, "raw_prompt", "") or designer.config.prompt)):
        if value != getattr(spec, key, None):
            raise VSPError(f"{key} 是上一轮需保持的参数，请仅修改本轮指定项")
        return True
    locked = source.startswith(("匹配", "requirements/", "forward_ui", "modification_op",
                                "user", "explicit", "prompt", "locked", "用户"))
    if key in ("configuration", "engine"):
        excluded = "excluded_configurations" if key == "configuration" else "excluded_engines"
        if value in (prefs.get(excluded) or []):
            raise VSPError(f"{key} 已被用户排除: {value}")
        choices = (req.get("mission_profile") or {}).get("trade_study_layouts")
        if key == "configuration" and choices and value in choices:
            return True
        locked |= bool(prefs.get(key))
    if key == "airfoil_root":
        locked |= bool(req.get("explicit_airfoil") or (
            source != "llm_tool" and (getattr(spec, "airfoil_locked", False)
                                      or getattr(designer, "airfoil_locked", False))))
    if key in (req.get("geometry_extra") or {}) or (key == "twin_vtail" and prefs.get(key)):
        locked = True
    for item in req.get("constraints") or []:
        if _QUANTITIES.get(item.get("quantity")) != key:
            continue
        if not item.get("hard", True) or (item.get("source") or {}).get("kind") == "llm_extracted":
            if source.startswith("匹配"):
                locked = False
            continue
        locked = True
        # 展弦比/后掠角区间是设计自由度；任务上限参数本身则不能被重写。
        if item.get("operator") == "between" and item.get("value_si_upper") is not None:
            lo, hi = item["value_si"], item["value_si_upper"]
            if key == "sweep_deg":  # 解析器在 value_si 中存储区间中值
                lo = 2 * lo - hi
            if lo <= value <= hi:
                return True
        if key == "aspect_ratio" and item.get("operator") in ("le", "ge"):
            if (value <= item["value_si"] if item["operator"] == "le" else value >= item["value_si"]):
                return True
    if locked and value != getattr(spec, key, None):
        raise VSPError(f"{key} 与用户锁定约束冲突")
    return locked


def _apply_override(designer: Designer, key: str, value: Any, source: str) -> None:
    preserve = _check_override(designer, key, value)
    setattr(designer.spec, key, value)
    sources = getattr(designer.spec, "sources", None)
    if isinstance(sources, dict) and not preserve:
        sources[key] = source


def _model_tool(name: str):
    """仅在建模及其后续操作全部成功后保留候选状态，失败则恢复原对象及磁盘模型。"""

    def decorate(handler):
        @wraps(handler)
        def transactional(self, arguments):
            try:
                clean = _scalar_arguments(name, arguments)
                for key in ("airfoil", "canard_airfoil"):
                    if key in clean and _is_unsafe_airfoil_arg(clean[key], self.designer):
                        raise VSPError(f"拒绝读取非授权路径或 UNC 翼型文件: {key}")
            except VSPError as exc:
                return {"ok": False, "error": f"参数校验失败: {exc}"}

            d = self.designer
            with VSP_API_LOCK:
                original = {k: getattr(d, k) for k in _MODEL_STATE if hasattr(d, k)}
                bridge = getattr(d, "bridge", None)
                bridge_state = {k: getattr(bridge, k) for k in ("components", "vsp3_path")
                                if hasattr(bridge, k)}
                files = _model_files(d)
                committed = False
                try:
                    for key, value in deepcopy(original).items():
                        setattr(d, key, value)
                    if d.spec is None and name != "openvsp_modify_parameter":
                        d.parse_requirements()
                    if d.spec is not None:
                        _check_airfoils(d)
                        root = getattr(d.spec, "airfoil_root", None)
                        if root and _check_override(d, "airfoil_root", root):
                            d.airfoil_locked = d.spec.airfoil_locked = True
                        for key in ("configuration", "engine"):
                            if key not in clean and hasattr(d.spec, key):
                                _check_override(d, key, getattr(d.spec, key))
                    result = handler(self, clean)
                    if (name == "openvsp_run_ga_optimize" and result.get("ok")
                            and not result.get("applied")):
                        # GA 评估会替换原生模型；未采纳时只保留优化记录。
                        _rollback_model(d, files, bridge_state)
                    committed = result.get("ok", True) is True
                    return result
                finally:
                    if not committed:
                        for key in _MODEL_STATE:
                            if key in original:
                                setattr(d, key, original[key])
                            elif hasattr(d, key):
                                delattr(d, key)
                        _rollback_model(d, files, bridge_state)
        return transactional
    return decorate


# --------------------------------------------------------------------------- #
# 执行器
# --------------------------------------------------------------------------- #
class ToolExecutor:
    """把模型 tool_call 映射到 Designer 方法，返回 JSON 可序列化结果。"""

    def __init__(self, designer: Designer, logger: Logger,
                 max_result_chars: int = 8000):
        self.designer = designer
        self.logger = logger
        self.max_result_chars = max_result_chars
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "openvsp_get_geometry": self._get_geometry,
            "openvsp_list_airfoils": self._list_airfoils,
            "openvsp_list_fuselage_styles": self._list_fuselage_styles,
            "openvsp_analyze_mission_envelope": self._analyze_mission_envelope,
            "openvsp_compare_layouts": self._compare_layouts,
            "openvsp_diagnose_design": self._diagnose_design,
            "openvsp_run_ga_optimize": self._run_ga_optimize,
            "openvsp_evaluate_design": self._evaluate_design,
            "openvsp_list_design_rules": self._list_design_rules,
            "openvsp_build_aircraft": self._build_aircraft,
            "openvsp_modify_parameter": self._modify_parameter,
            "openvsp_run_vspaero": self._run_vspaero,
            "openvsp_optimize": self._optimize,
            "openvsp_export": self._export,
            "openvsp_generate_report": self._generate_report,
            "openvsp_design_propeller": self._design_propeller,
            "openvsp_analyze_airfoil_xfoil": self._analyze_airfoil_xfoil,
            "openvsp_design_airfoil": self._design_airfoil,
        }

    # ------------------------------------------------------------------ 入口
    def execute(self, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        tool_name = normalize_tool_name(name)
        handler = self._handlers.get(tool_name)
        if handler is None:
            self.logger.tool(f"{name}(?) -> 未知工具")
            return {"ok": False, "error": f"未知工具: {name!r}",
                    "available_tools": list(self._handlers)}
        if arguments is not None and not isinstance(arguments, dict):
            return {"ok": False, "error": "工具参数必须为 JSON 对象"}
        arguments = arguments or {}
        self.logger.tool(f"{tool_name}({_brief_args(arguments)})")
        try:
            result = handler(arguments)
        except VSPError as exc:
            self.logger.error(f"工具 {tool_name} 失败: {exc}")
            return {"ok": False, "tool": tool_name, "error": str(exc)}
        except Exception as exc:  # pragma: no cover - 工具容错
            self.logger.error(f"工具 {tool_name} 异常: {type(exc).__name__}: {exc}")
            return {"ok": False, "tool": tool_name,
                    "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(result, dict):
            result = {"ok": True, "result": result}
        if "ok" not in result:
            result["ok"] = True
        brief = _brief_result(result)
        self.logger.tool(f"{tool_name} -> {brief}")
        return result

    def compact_result(self, result: dict[str, Any]) -> dict[str, Any]:
        """压缩工具结果，避免超出模型上下文，同时保留关键决策字段与规则摘要。"""
        text = json.dumps(result, ensure_ascii=False, default=str)
        if len(text) <= self.max_result_chars:
            return result
        compact: dict[str, Any] = {"ok": result.get("ok", True),
                                   "compacted": True,
                                   "note": "结果较大已精简，关键指标/规则摘要已保留"}
        for key in (
            "model_path", "report_path", "error", "message", "mode",
            "recommended_layout", "recommended_label", "recommendation_reason",
            "recommended", "energy_closure", "wing_loading_n_m2",
            "dominant_constraint", "feasible_ws_window",
            "baseline", "best", "improvement_ratio", "rebuild",
            "diagnostics", "priority_actions", "design_decision",
            "comparison", "pareto_front",
        ):
            if result.get(key) is not None:
                compact[key] = result[key]
        if isinstance(result.get("rules"), list):
            compact["count"] = result.get("count", len(result["rules"]))
            compact["rules"] = [
                {
                    "id": r.get("id"),
                    "category": r.get("category"),
                    "name": r.get("name"),
                    "formula": r.get("formula"),
                    "limits": r.get("limits"),
                }
                for r in result["rules"][:25]
                if isinstance(r, dict)
            ]
        if isinstance(result.get("candidates"), list):
            compact["candidates"] = result["candidates"][:10]
        if isinstance(result.get("design_criteria"), dict):
            dc = result["design_criteria"]
            compact["design_criteria"] = {
                "overall": dc.get("overall"),
                "summary": dc.get("summary"),
                "failed_or_warn": [
                    {k: c.get(k) for k in ("id", "name", "value", "low", "high", "status", "note")}
                    for c in (dc.get("checks") or [])
                    if c.get("status") != "pass"
                ],
            }
        metrics = result.get("metrics")
        if isinstance(metrics, dict):
            compact["metrics"] = _compact_metrics(metrics)
        for key in ("geometry", "exports"):
            if result.get(key):
                compact[key] = result[key] if key == "exports" else _compact_geometry(
                    result[key] if isinstance(result[key], dict) else {}
                )
        # 严格执行 max_result_chars 上限裁剪（先缩列表，再兜底缩字段）
        if len(json.dumps(compact, ensure_ascii=False, default=str)) > self.max_result_chars:
            for list_key in ("comparison", "pareto_front", "rules", "candidates", "priority_actions"):
                if isinstance(compact.get(list_key), list):
                    compact[list_key] = compact[list_key][:5]
            if len(json.dumps(compact, ensure_ascii=False, default=str)) > self.max_result_chars:
                for drop_key in ("comparison", "pareto_front", "rules", "candidates", "geometry"):
                    compact.pop(drop_key, None)
                    if len(json.dumps(compact, ensure_ascii=False, default=str)) <= self.max_result_chars:
                        break
            if len(json.dumps(compact, ensure_ascii=False, default=str)) > self.max_result_chars:
                minimal: dict[str, Any] = {
                    "ok": bool(compact.get("ok", True)),
                    "compacted": True,
                    "truncated_hard": True,
                }
                for keep_key in ("model_path", "report_path", "error", "message", "mode"):
                    if compact.get(keep_key) is not None:
                        minimal[keep_key] = str(compact[keep_key])[:300]
                compact = minimal
        return compact

    # ------------------------------------------------------------------ 具体
    def _get_geometry(self, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.designer.get_geometry()
        if not result.get("ok"):
            return result
        geometry = result.get("geometry", {})
        totals = geometry.get("totals", {})
        return {
            "ok": True,
            "model_path": self.designer.model_path,
            "configuration": geometry.get("configuration"),
            "totals": totals,
            "wing": geometry.get("wing"),
            "winglet": geometry.get("winglet"),
            "fuselage": geometry.get("fuselage"),
            "vtail": geometry.get("vtail"),
            "htail": geometry.get("htail"),
            "canard": geometry.get("canard"),
            "tandem_wing": geometry.get("tandem_wing"),
            "vtail_conventional": geometry.get("vtail_conventional"),
            "vtail_right": geometry.get("vtail_right"),
            "control_surfaces": geometry.get("control_surfaces"),
            "sizing": geometry.get("sizing"),
        }

    def _analyze_mission_envelope(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .mission_sizing import analyze_mission_envelope
        designer = self.designer
        if designer.spec is None:
            designer.parse_requirements()
        cfg = arguments.get("configuration")
        res = analyze_mission_envelope(designer.spec, configuration=str(cfg) if cfg else None)
        designer._cached_mission_sizing = res
        if isinstance(designer.metrics, dict):
            designer.metrics["mission_sizing"] = res
        return res

    def _compare_layouts(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .mission_sizing import compare_layouts
        designer = self.designer
        if designer.spec is None:
            designer.parse_requirements()
        layouts = arguments.get("layouts")
        res = compare_layouts(designer.spec, layouts=list(layouts) if isinstance(layouts, list) else None)
        designer._cached_layout_comparison = res
        if isinstance(designer.metrics, dict):
            designer.metrics["layout_comparison"] = res
        return res

    def _diagnose_design(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .stability_guard import adjustment_plan, assess_static_stability
        designer = self.designer
        if designer.metrics is None:
            return {"ok": False, "error": "尚未完成 VSPAERO 分析，无法诊断设计"}
        metrics = designer.metrics
        spec = designer.spec
        decision = metrics.get("design_decision") or {}
        criteria = metrics.get("design_criteria") or {}
        stab_eval = assess_static_stability(metrics)
        stab_plan = adjustment_plan(spec, stab_eval) if spec is not None else {}
        aero_corr = metrics.get("aero_corrections") or {}
        cruise = metrics.get("cruise") or {}
        mission_env = metrics.get("mission_sizing") or {}

        actions: list[dict[str, Any]] = []
        # 1. 硬约束检查
        for item in decision.get("constraints") or []:
            if item.get("hard") and item.get("status") != "pass":
                cid = item.get("constraint_id")
                if cid == "stall_speed":
                    actions.append({
                        "priority": "P0-硬约束",
                        "issue": f"失速速度超限 ({item.get('value')} > {item.get('limit')} m/s)",
                        "lever": "增大 wing_area_m2 或选用更高 CLmax 翼型（若翼展已触限需适当降低展弦比）",
                    })
                elif cid == "span_max":
                    actions.append({
                        "priority": "P0-硬约束",
                        "issue": f"翼展超限 ({item.get('value')} > {item.get('limit')} m)",
                        "lever": "降低 aspect_ratio 或减小 wing_area_m2 以满足 max_span_m 硬限制",
                    })
                else:
                    actions.append({
                        "priority": "P0-硬约束",
                        "issue": f"硬约束 {item.get('quantity')} 未通过 ({item.get('status')}): {item.get('note')}",
                        "lever": "按对应物理杠杆修正总体参数后重算",
                    })
        # 2. 静稳定性诊断
        if not stab_eval.get("stable"):
            pitch = stab_eval.get("pitch") or {}
            yaw = stab_eval.get("yaw") or {}
            if pitch.get("status") == "fail":
                actions.append({
                    "priority": "P1-静稳定",
                    "issue": f"俯仰静稳定异常: {pitch.get('reason')}",
                    "lever": "；".join(stab_plan.get("notes") or []) or "调整 tail_volume_h / canard_area_scale / static_margin",
                    "suggested_changes": stab_plan.get("changes") or {},
                })
            if yaw.get("status") == "fail":
                actions.append({
                    "priority": "P1-静稳定",
                    "issue": f"航向静稳定异常: {yaw.get('reason')}",
                    "lever": "增大 tail_volume_v（或飞翼增设中央垂尾）",
                    "suggested_changes": stab_plan.get("changes") or {},
                })
        # 3. 巡航包线、自然配平与气动修正预警
        trim_info = metrics.get("trim") or {}
        if trim_info.get("available") and not trim_info.get("self_trimmed"):
            cfg = str(getattr(spec, "configuration", "conventional") or "conventional")
            cm_cr = trim_info.get("cm_at_cruise")
            if cfg == "flying_wing":
                trim_lever = "调整翼尖负扭转 twist_deg（更负抬头/更正低头）或改用更强反射翼型"
            elif cfg == "canard":
                trim_lever = "调整鸭翼安装角 canard_incidence_deg（增大抬头/减小低头）或调整 canard_area_scale"
            elif cfg == "tandem":
                trim_lever = "调整串列翼前翼相对后翼安装角差 tandem_decalage_deg"
            else:
                trim_lever = "微调平尾/V 尾安装角或重心位置"
            actions.append({
                "priority": "P1-巡航配平",
                "issue": f"巡航零舵偏俯仰力矩偏大 (CM_cruise={cm_cr}): {trim_info.get('note')}",
                "lever": trim_lever,
            })
        if cruise.get("out_of_polar_envelope"):
            actions.append({
                "priority": "P1-气动包线",
                "issue": f"巡航所需 CL={cruise.get('cl_cruise')} 超出当前极曲线迎角扫掠范围",
                "lever": "扩大 openvsp_run_vspaero 迎角范围或调整机翼面积使巡航 CL 处于 0.35~0.75 高效区",
            })
        for w in aero_corr.get("warnings") or []:
            actions.append({"priority": "P2-物理提示", "issue": w, "lever": "注意高马赫压缩性/低Re粘性影响"})
        ec = mission_env.get("energy_closure") or {}
        if ec.get("energy_closure_ok") is False:
            actions.append({
                "priority": "P1-能量闭合",
                "issue": f"预估续航 {ec.get('estimated_endurance_h')} h 不足，可用能源质量 {ec.get('available_energy_mass_kg')} kg",
                "lever": "提高展弦比/升阻比、减小翼载或复核起飞重量与载荷分配",
            })
        # 4. 其余经验准则 warn/fail 项
        advisory_issues = [
            {"id": c.get("id"), "name": c.get("name"), "value": c.get("value"),
             "range": f"{c.get('low')}~{c.get('high')}", "status": c.get("status"), "note": c.get("note")}
            for c in (criteria.get("checks") or [])
            if c.get("status") != "pass"
        ]
        feas_val = str(decision.get("feasibility_status") or "")
        ready_to_finalize = (
            not feas_val.startswith("infeasible")
            and stab_eval.get("stable") is True
            and not cruise.get("out_of_polar_envelope")
        )
        return {
            "ok": True,
            "ready_to_finalize": ready_to_finalize,
            "design_decision": {
                "feasibility_status": decision.get("feasibility_status"),
                "recommendation_status": decision.get("recommendation_status"),
                "evidence_status": decision.get("evidence_status"),
            },
            "stability_assessment": stab_eval,
            "priority_actions": actions,
            "advisory_issues": advisory_issues[:10],
            "aero_corrections_summary": {
                "cl_max_effective": aero_corr.get("cl_max_effective"),
                "cl_max_in_scan": aero_corr.get("cl_max_in_scan"),
                "cd0_total_buildup": (aero_corr.get("cd0_buildup") or {}).get("cd0_total"),
                "ld_cruise_raw": cruise.get("ld_cruise"),
                "ld_cruise_viscous_est": cruise.get("ld_cruise_viscous_est"),
            },
            "trim": trim_info,
        }

    @_model_tool("openvsp_run_ga_optimize")
    def _run_ga_optimize(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .ga_optimizer import GAOptimizer
        designer = self.designer
        objective = str(arguments.get("objective") or "max_ld")
        max_evals = max(4, min(int(arguments.get("max_evaluations") or 8), 24))
        orig_ga = designer.config.ga
        try:
            designer.config.ga = dict(orig_ga or {})
            designer.config.ga["objective"] = objective
            designer.config.ga["max_evaluations"] = max_evals
            designer.config.ga["population"] = min(int(designer.config.ga.get("population", 6) or 6), max(4, max_evals // 2))
            designer.config.ga["generations"] = max(1, min(int(designer.config.ga.get("generations", 3) or 3), 4))
            designer.config.ga["llm_bounds"] = False
            # GA 初始化可能按工况改写 spec、自动选翼型；只在采纳该候选时同步。
            candidate = copy(designer)
            candidate.spec = deepcopy(designer.spec)
            optimizer = GAOptimizer(
                config=designer.config,
                spec=candidate.spec,
                bridge=designer.bridge,
                logger=self.logger,
                output_dir=designer.output_dir / "ga_tool_run",
                designer=candidate,
            )
            for key in ("altitude_m", "speed_min_ms", "speed_max_ms", "speed_cruise_ms", "airfoil_root"):
                _check_override(designer, key, getattr(candidate.spec, key))
            _check_airfoils(candidate)
            ga_res = optimizer.optimize()
            if ga_res.get("ok") is False:
                return ga_res
            best = ga_res.get("best") or {}
            baseline = ga_res.get("baseline") or {}
            best_genome = best.get("genome") or {}
            base_fit = float(baseline.get("fitness")) if isinstance(baseline.get("fitness"), (int, float)) else None
            best_fit = float(best.get("fitness")) if isinstance(best.get("fitness"), (int, float)) else None
            should_apply = bool(best_genome) and bool(best.get("feasible", False))
            if should_apply and base_fit is not None and best_fit is not None:
                should_apply = best_fit >= base_fit - 1e-6
            if should_apply:
                designer.spec = candidate.spec
                designer.airfoil_locked = candidate.airfoil_locked
                designer.airfoil_selection = candidate.airfoil_selection
                for key in (
                    "wing_area_m2", "aspect_ratio", "taper_ratio", "sweep_deg",
                    "dihedral_deg", "twist_deg", "winglet_scale", "tail_dihedral_deg",
                    "canard_area_scale", "canard_incidence_deg",
                    "tandem_rear_scale", "tandem_decalage_deg",
                ):
                    if key in best_genome and best_genome[key] is not None:
                        _apply_override(designer, key, float(best_genome[key]), "ga")
                from .ga_optimizer import genome_to_optimization
                opt_rebuild = genome_to_optimization(best_genome)
                if best_genome.get("tail_scale") is not None:
                    ts = float(best_genome["tail_scale"])
                    for key in ("tail_scale_h", "tail_scale_v"):
                        base_ts = float(getattr(designer.spec, key, 1.0) or 1.0)
                        _apply_override(designer, key, base_ts * ts, "ga")
                    opt_rebuild.pop("tail_scale", None)
                built = designer.build_aircraft(optimization=opt_rebuild)
                if built.get("ok") is False:
                    return built
                analysis = designer.run_analysis()
                if analysis.get("ok") is False:
                    return analysis
            elif best_genome:
                self.logger.warn("GA 未找到优于基线的可行解，保持原 designer.spec 与几何不变")
            # 同步 GA 收敛与帕累托元数据至 designer.metrics，使 LLM 报告完整渲染 GA 表与图
            if isinstance(designer.metrics, dict):
                ga_meta = {
                    "history": ga_res.get("history", []),
                    "bounds": ga_res.get("bounds", {}),
                    "best_genome": best_genome,
                    "baseline_genome": optimizer.baseline_genome,
                    "population": optimizer.ga.population,
                    "generations": optimizer.ga.generations,
                    "generations_run": ga_res.get("generations_run"),
                    "evaluation_count": ga_res.get("evaluation_count"),
                    "elapsed_s": ga_res.get("elapsed_s"),
                    "objective": objective,
                    "objective_label": ga_res.get("objective_label"),
                    "pareto_front": ga_res.get("pareto_front", []),
                }
                designer.metrics["ga"] = ga_meta
                designer.metrics["optimization"] = {
                    "ok": True,
                    "method": "遗传算法 (GA)，真实 OpenVSP + VSPAERO 评估",
                    "objective": objective,
                    "baseline": ga_res.get("baseline"),
                    "best": best,
                    "improvement_ratio": ga_res.get("improvement_ratio"),
                    "rebuild": should_apply,
                    "ga": ga_meta,
                }
                designer.optimization = designer.metrics["optimization"]
            return {
                "ok": True,
                "applied": should_apply,
                "objective": objective,
                "evaluation_count": ga_res.get("evaluation_count"),
                "baseline": ga_res.get("baseline"),
                "best": best,
                "pareto_front": ga_res.get("pareto_front", [])[:6],
                "metrics": _compact_metrics(designer.metrics or {}),
            }
        finally:
            designer.config.ga = orig_ga

    def _list_airfoils(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .airfoils import shortlist, estimate_conditions
        designer = self.designer
        spec = designer.spec
        conditions = estimate_conditions(spec, designer.geometry) if spec else {}
        purpose = str(arguments.get("purpose") or "").strip() or None
        reynolds = arguments.get("reynolds")
        mach = arguments.get("mach")
        count = int(arguments.get("count") or 8)
        kwargs: dict[str, Any] = {"count": max(1, min(count, 20))}
        if purpose:
            kwargs["purpose"] = purpose
        if reynolds is not None:
            kwargs["reynolds"] = float(reynolds)
        else:
            kwargs["reynolds"] = round(float(conditions.get("reynolds", 250000.0)), 1)
        if mach is not None:
            kwargs["mach"] = float(mach)
        else:
            kwargs["mach"] = round(float(conditions.get("mach", 0.1)), 4)
        if arguments.get("thickness_min") is not None:
            kwargs["thickness_min"] = float(arguments["thickness_min"])
        if arguments.get("thickness_max") is not None:
            kwargs["thickness_max"] = float(arguments["thickness_max"])
        result = shortlist(**kwargs)
        result["note"] = ("选择后将 airfoil 名称传给 openvsp_build_aircraft；"
                          "若未传，后端会按同一规则自动选择。")
        return result

    def _design_propeller(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .propeller_studio import run_propeller_design

        prompt = str(arguments.get("prompt") or "").strip()
        if not prompt:
            return {"ok": False, "error": "缺少 prompt 参数"}
        sub_cfg = deepcopy(self.designer.config)
        sub_cfg.prompt = prompt
        sub_cfg.domain = "propeller"
        sub_cfg.task = "ga" if arguments.get("ga") else "design"
        sub_cfg.output_dir = str(Path(self.designer.output_dir) / "propeller_subtask")
        if self.designer.model_path and Path(self.designer.model_path).is_file():
            sub_cfg.case_model = str(self.designer.model_path)
        return run_propeller_design(sub_cfg, self.logger)

    def _analyze_airfoil_xfoil(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import re as _re
        from .airfoil_studio import Airfoil, analyze_airfoil, load_library_airfoil, naca4

        arguments = _scalar_arguments("openvsp_analyze_airfoil_xfoil", arguments)
        name = arguments["airfoil"]
        if _is_unsafe_airfoil_arg(name, self.designer):
            return {"ok": False, "error": f"拒绝读取非授权路径或 UNC 翼型文件: {name}"}
        reynolds = arguments.get("reynolds", 5e5)
        mach = arguments.get("mach", 0.0)
        design_alpha = arguments.get("design_alpha", 4.0)
        if not 1e3 <= reynolds <= 1e8:
            return {"ok": False, "error": f"reynolds ({reynolds}) 超出合理范围 [1e3, 1e8]"}
        if not 0.0 <= mach <= 0.95:
            return {"ok": False, "error": f"mach ({mach}) 超出合理范围 [0.0, 0.95]"}
        if not -20.0 <= design_alpha <= 25.0:
            return {"ok": False, "error": f"design_alpha ({design_alpha}) 超出合理范围 [-20, 25]"}
        m4 = _re.fullmatch(r"(?:naca)?\s*-?\s*(\d{4})", name, _re.IGNORECASE)
        if m4:
            af = naca4(m4.group(1), n_pts=141)
        elif Path(name).suffix.lower() in (".dat", ".af"):
            af = Airfoil.from_file(Path(name).resolve())
        else:
            af = load_library_airfoil(name.lower().replace(" ", "").replace("-", ""))
        cond = {
            "reynolds": reynolds,
            "mach": mach,
            "design_alpha": design_alpha,
        }
        res = analyze_airfoil(af, cond)
        return {
            "ok": bool(res.get("ok")),
            "airfoil": af.name,
            "props": af.properties(),
            "metrics": res.get("metrics") or {},
            "conditions": res.get("conditions") or cond,
            "warnings": res.get("warnings") or [],
        }

    def _design_airfoil(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .airfoil_studio import run_airfoil_design

        prompt = str(arguments.get("prompt") or "").strip()
        if not prompt:
            return {"ok": False, "error": "缺少 prompt 参数"}
        sub_cfg = deepcopy(self.designer.config)
        sub_cfg.prompt = prompt
        sub_cfg.domain = "airfoil"
        sub_cfg.task = "ga" if arguments.get("ga") else "design"
        sub_cfg.output_dir = str(Path(self.designer.output_dir) / "airfoil_subtask")
        if self.designer.model_path and Path(self.designer.model_path).is_file():
            sub_cfg.case_model = str(self.designer.model_path)
        return run_airfoil_design(sub_cfg, self.logger)

    def _list_fuselage_styles(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .fuselage_rules import list_styles
        return {"ok": True, "styles": list_styles(),
                "note": "机身固定 10 个圆截面、均匀分布；首尾截面半径 0.5R、其余 8 个为 R，首尾圆形端盖；长度按经验翼展比与机翼/尾翼/重心/焦点，"
                        "半径按工况自动确定。"}

    @_model_tool("openvsp_build_aircraft")
    def _build_aircraft(self, arguments: dict[str, Any]) -> dict[str, Any]:
        designer = self.designer
        spec = designer.spec
        assert spec is not None
        positive = {
            "mtow_kg", "speed_min_ms", "speed_max_ms", "speed_cruise_ms",
            "stall_speed_max_ms", "aspect_ratio", "wing_area_m2", "max_span_m",
            "taper_ratio", "winglet_scale", "canard_area_scale", "tandem_rear_scale",
            "tandem_stagger_z_ratio", "tail_volume_h", "tail_volume_v",
            "fuselage_length_m", "fuselage_diameter_m",
        }
        for key, value in arguments.items():
            if key in positive and value <= 0:
                return {"ok": False, "error": f"参数校验失败: {key} 必须大于 0"}
            if key in ("payload_kg", "static_margin") and value < 0:
                return {"ok": False, "error": f"参数校验失败: {key} 不能为负"}
        for key, value in arguments.items():
            _apply_override(designer, "airfoil_root" if key == "airfoil" else key, value, "llm_tool")
        if {"speed_min_ms", "speed_max_ms", "speed_cruise_ms"}.intersection(arguments):
            vmin, vmax = spec.speed_min_ms, spec.speed_max_ms
            if vmax <= vmin:
                raise VSPError("speed_max_ms 必须大于 speed_min_ms")
            if not vmin <= spec.speed_cruise_ms <= vmax:
                if "speed_cruise_ms" in arguments:
                    raise VSPError("speed_cruise_ms 必须在速度包线内")
                cruise = min(vmax, max(vmin, round(0.6 * vmin + 0.4 * vmax, 2)))
                _apply_override(designer, "speed_cruise_ms", cruise, "llm_tool")
        if "airfoil" in arguments:
            spec.airfoil_locked = True
            designer.airfoil_locked = True
        if arguments:
            designer.logger.status(f"按模型要求更新设计参数: {arguments}")
        result = designer.build_aircraft()
        if result.get("ok") is False:
            return result
        if "airfoil" in arguments:
            designer.airfoil_selection = None
        geo = designer.geometry or {}
        return {
            "ok": True,
            "model_path": result.get("model_path"),
            "applied_overrides": arguments,
            "wing": geo.get("wing"),
            "winglet": geo.get("winglet"),
            "canard": geo.get("canard"),
            "tandem_wing": geo.get("tandem_wing"),
            "fuselage": geo.get("fuselage"),
            "vtail": geo.get("vtail"),
            "htail": geo.get("htail"),
            "vtail_conventional": geo.get("vtail_conventional"),
            "vtail_right": geo.get("vtail_right"),
            "sizing": geo.get("sizing"),
            "control_surfaces": geo.get("control_surfaces"),
            "geometry": _compact_geometry(geo),
        }

    def _list_design_rules(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .aero_rules import list_rules
        return list_rules(
            category=arguments.get("category"),
            level=arguments.get("level"),
            query=arguments.get("query"),
        )

    def _evaluate_design(self, arguments: dict[str, Any]) -> dict[str, Any]:
        designer = self.designer
        if designer.metrics is None:
            return {"ok": False, "error": "尚未完成 VSPAERO 分析，无法评估设计准则"}
        criteria = (designer.metrics or {}).get("design_criteria")
        if not criteria:
            return {"ok": False, "error": "设计准则结果不可用"}
        return {"ok": True, "design_criteria": criteria,
                "geometry": _compact_geometry(designer.geometry or {})}

    @_model_tool("openvsp_modify_parameter")
    def _modify_parameter(self, arguments: dict[str, Any]) -> dict[str, Any]:
        designer = self.designer
        component, parameter, value = arguments["component"], arguments["parameter"].lower(), arguments["value"]
        if component == "spec":
            key = {"sm": "static_margin", "vh": "tail_volume_h", "vv": "tail_volume_v"}.get(parameter, parameter)
            if key in ("winglet_enabled", "flying_wing_vertical_tail", "twin_vtail") and value not in (0, 1):
                raise VSPError(f"{key} 只能取 0 或 1")
            if (key == "static_margin" and value < 0) or (key == "tandem_stagger_z_ratio" and value <= 0):
                raise VSPError(f"{key} 取值非法")
            preserve = _check_override(designer, key, value)
            sources = getattr(designer.spec, "sources", {}) or {}
            previous_source = sources.get(key)
        else:
            _check_geometry_change(designer, component, parameter, value)
        result = dict(designer.modify_parameter(component, parameter, value))
        if result.get("ok") is False:
            return result
        if component == "spec" and preserve and previous_source is not None:
            designer.spec.sources[key] = previous_source
        metrics = result.get("metrics")
        if metrics:
            result["metrics"] = _compact_metrics(metrics)
        return result

    def _run_vspaero(self, arguments: dict[str, Any]) -> dict[str, Any]:
        designer = self.designer
        if designer.geometry is None:
            return {"ok": False, "error": "尚未建立几何模型，请先调用 "
                                          "openvsp_build_aircraft"}
        params: dict[str, Any] = {}
        aoa_start = arguments.get("aoa_start")
        aoa_end = arguments.get("aoa_end")
        aoa_npts = arguments.get("aoa_npts")
        if aoa_start is not None or aoa_end is not None or aoa_npts is not None:
            start = float(aoa_start if aoa_start is not None
                          else designer.config.design.get("aoa_start", -4.0))
            end = float(aoa_end if aoa_end is not None
                        else designer.config.design.get("aoa_end", 10.0))
            if not (math.isfinite(start) and math.isfinite(end)):
                return {"ok": False, "error": "aoa_start / aoa_end 必须为有限数"}
            if not (-30.0 <= start <= 45.0 and -30.0 <= end <= 45.0):
                return {"ok": False, "error": f"迎角范围 [{start}, {end}] 超出合理区间 [-30, 45]°"}
            if end <= start:
                return {"ok": False, "error": f"aoa_end ({end}) 必须大于 aoa_start ({start})"}
            npts = int(aoa_npts if aoa_npts is not None
                       else designer.config.design.get("aoa_npts", 8))
            npts = max(3, min(npts, 30))
            params["aoa_list"] = [round(start + index * (end - start) / (npts - 1), 3)
                                  for index in range(npts)]
        if arguments.get("betas"):
            betas_clean: list[float] = []
            for value in arguments["betas"][:6]:
                bval = float(value)
                if not math.isfinite(bval) or not (-45.0 <= bval <= 45.0):
                    return {"ok": False, "error": f"侧滑角 beta ({value}) 超出合理区间 [-45, 45]°"}
                betas_clean.append(bval)
            params["betas"] = betas_clean
        if arguments.get("velocity_ms") is not None:
            vel = float(arguments["velocity_ms"])
            if not math.isfinite(vel) or vel <= 0 or vel > 500.0:
                return {"ok": False, "error": f"velocity_ms ({vel}) 必须为 (0, 500] 内的有限数"}
            params["velocity_ms"] = vel
        if arguments.get("stability") is not None:
            params["stability"] = bool(arguments["stability"])
        result = designer.run_analysis(params)
        metrics = result.get("metrics", {})
        return {"ok": True, "metrics": _compact_metrics(metrics)}

    def _optimize(self, arguments: dict[str, Any]) -> dict[str, Any]:
        designer = self.designer
        if designer.metrics is None:
            return {"ok": False, "error": "尚未运行 VSPAERO 分析，无法优化"}
        objective = str(arguments.get("objective") or "cruise_ld")
        result = designer.optimize(objective=objective)
        return result

    def _export(self, arguments: dict[str, Any]) -> dict[str, Any]:
        designer = self.designer
        if designer.geometry is None:
            return {"ok": False, "error": "尚未建立几何模型"}
        formats = arguments.get("formats")
        if isinstance(formats, list) and formats:
            try:
                result = designer.finalize(formats=[str(f) for f in formats])
            except TypeError:
                result = designer.finalize()
        else:
            result = designer.finalize()
        return {"ok": True, "exports": result.get("exports", {})}

    def _generate_report(self, arguments: dict[str, Any]) -> dict[str, Any]:
        designer = self.designer
        if designer.metrics is None:
            return {"ok": False, "error": "尚未完成气动分析，无法生成报告"}
        title = arguments.get("title")
        path = designer.generate_report(title=str(title) if title else None)
        return {"ok": True, "report_path": path}


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #
def _check_geometry_change(designer: Designer, component: str, parameter: str, value: float) -> None:
    # Designer 还接受任意已有字典键；工具只允许可编辑的数值尺寸和角度。
    units = ("span_m", "root_chord_m", "tip_chord_m", "sweep_deg", "dihedral_deg",
             "twist_deg", "incidence_deg", "cant_deg", "panel_height_m", "x_le_m",
             "z_m", "length_m", "max_diameter_m", "panel_span_m")
    aliases = {k.rsplit("_", 1)[0]: k for k in units}
    aliases.update({"展长": "span_m", "height": "panel_height_m"})
    key = aliases.get(parameter, parameter)
    if key not in units:
        raise VSPError(f"不支持修改参数 {parameter}")
    attr = {
        ("wing", "sweep_deg"): "sweep_deg", ("wing", "dihedral_deg"): "dihedral_deg",
        ("wing", "twist_deg"): "twist_deg", ("wing", "incidence_deg"): "wing_incidence_deg",
        ("fuselage", "length_m"): "fuselage_length_m",
        ("fuselage", "max_diameter_m"): "fuselage_diameter_m",
        ("canard", "incidence_deg"): "canard_incidence_deg",
        ("vtail", "dihedral_deg"): "tail_dihedral_deg",
    }.get((component, key))
    if attr:
        _check_override(designer, attr, value)
    if component == "wing" and key in ("span_m", "root_chord_m", "tip_chord_m"):
        wing = dict((designer.geometry or {}).get("wing") or {})
        wing[key] = value
        limit = getattr(designer.spec, "max_span_m", None)
        if limit and wing.get("span_m", 0) > limit:
            raise VSPError("翼展超过 max_span_m 约束")
        if all(wing.get(k, 0) > 0 for k in ("span_m", "root_chord_m", "tip_chord_m")):
            span, root, tip = wing["span_m"], wing["root_chord_m"], wing["tip_chord_m"]
            area = 0.5 * (root + tip) * span
            _check_override(designer, "wing_area_m2", round(area, 4))
            _check_override(designer, "aspect_ratio", round(span ** 2 / area, 3))
            _check_override(designer, "taper_ratio", round(tip / root, 3))


def _is_unsafe_airfoil_arg(name: str, designer: Designer) -> bool:
    """拒绝工具参数传入非授权本地文件路径或 UNC 网络路径的翼型文件。"""
    raw = (name or "").strip()
    if not raw:
        return False
    norm = raw.replace("/", "\\")
    if norm.startswith("\\\\") or "\0" in raw or ":" in raw[len(Path(raw).drive):]:
        return True
    looks_like_path = (
        ("\\" in raw)
        or ("/" in raw)
        or raw.lower().endswith((".dat", ".af"))
        or bool(Path(raw).drive)
    )
    if not looks_like_path:
        return False
    try:
        candidate = Path(raw).resolve()
    except (OSError, ValueError, RuntimeError):
        return True
    if str(candidate).replace("/", "\\").startswith("\\\\"):
        return True
    if Path(raw).suffix.lower() not in (".dat", ".af") or candidate.suffix.lower() not in (".dat", ".af"):
        return True
    allowed_roots: list[Path] = []
    out_dir = getattr(designer, "output_dir", None)
    if out_dir:
        allowed_roots.append(Path(out_dir))
    ai_root = Path(__file__).resolve().parent.parent
    allowed_roots.append(ai_root / "data")
    allowed_roots.append(ai_root / "assets" / "airfoils_uiuc")
    allowed_roots.append(ai_root / "ai_design" / "airfoil_studio")
    allowed_roots.append(ai_root / "ai_design" / "propeller_studio")
    for att in getattr(getattr(designer, "config", None), "attachments", None) or []:
        if str(att).replace("/", "\\").startswith("\\\\"):
            continue
        try:
            att_resolved = Path(str(att)).resolve()
            if candidate == att_resolved:
                return False
        except (OSError, ValueError, RuntimeError):
            continue
    for root in allowed_roots:
        try:
            root_res = root.resolve()
            if root_res in candidate.parents:
                return False
        except (OSError, ValueError, RuntimeError):
            continue
    return True


def _brief_args(arguments: dict[str, Any], limit: int = 160) -> str:
    try:
        text = json.dumps(arguments, ensure_ascii=False, default=str)
    except Exception:
        text = str(arguments)
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def _brief_result(result: dict[str, Any], limit: int = 200) -> str:
    ok = result.get("ok")
    for key in ("error", "report_path", "model_path", "message"):
        if result.get(key):
            return f"ok={ok} {key}={result[key]}"
    metrics = result.get("metrics")
    if isinstance(metrics, dict):
        aero = metrics.get("aero") or {}
        parts = [f"ok={ok}"]
        for name in ("cl_max", "ld_max", "cd_min"):
            if isinstance(aero.get(name), (int, float)):
                parts.append(f"{name}={aero[name]:.4g}")
        return " ".join(parts)
    try:
        text = json.dumps(result, ensure_ascii=False, default=str)
    except Exception:
        text = str(result)
    return text[:limit]


def _compact_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    """挑出报告/对话所需的关键指标，避免把整条极曲线塞给模型。"""
    if not isinstance(metrics, dict):
        return {}
    compact: dict[str, Any] = {}
    design = metrics.get("design") or {}
    compact["design"] = {key: design.get(key) for key in
                         ("name", "mtow_kg", "altitude_m", "speed_min_ms",
                          "speed_max_ms", "speed_cruise_ms", "configuration",
                          "engine", "configuration_label") if design.get(key) is not None}
    geometry = metrics.get("geometry") or {}
    wing = geometry.get("wing") or {}
    sizing = geometry.get("sizing") or {}
    compact["geometry"] = {
        "span_m": wing.get("span_m"), "area_m2": sizing.get("area_m2"),
        "effective_lifting_area_m2": sizing.get("effective_lifting_area_m2"),
        "aspect_ratio": sizing.get("aspect_ratio"), "mac_m": sizing.get("mac_m"),
        "twist_deg": wing.get("twist_deg"), "incidence_deg": wing.get("incidence_deg"),
        "has_winglet": bool(geometry.get("winglet")),
        "has_canard": bool(geometry.get("canard")),
        "has_tandem_wing": bool(geometry.get("tandem_wing")),
        "fuselage_length_m": (geometry.get("fuselage") or {}).get("length_m"),
    }
    aero = metrics.get("aero") or {}
    compact["aero"] = {key: aero.get(key) for key in
                       ("cl_max", "alpha_at_cl_max_deg", "cl_at_zero_deg",
                        "cl_alpha_per_rad", "cd_min", "cd0_estimate", "ld_max",
                        "alpha_at_ld_max_deg", "alpha_zero_lift_deg", "stable")
                       if aero.get(key) is not None}
    stability = metrics.get("stability") or {}
    compact["stability"] = {key: stability.get(key) for key in
                            ("static_margin", "static_margin_target",
                             "neutral_point_m", "xcg_m", "stable")
                            if stability.get(key) is not None}
    derivs = stability.get("derivatives") or {}
    if derivs:
        compact["stability"]["derivatives"] = {
            k: derivs.get(k) for k in (
                "cl_alpha_per_rad", "cm_alpha_per_rad", "cn_beta_per_rad",
                "cl_beta_per_rad", "cy_beta_per_rad",
            ) if derivs.get(k) is not None
        }
    aero_corr = metrics.get("aero_corrections") or {}
    if aero_corr:
        compact["aero_corrections"] = {
            "cl_max_effective": aero_corr.get("cl_max_effective"),
            "cl_max_in_scan": aero_corr.get("cl_max_in_scan"),
            "cd0_total_buildup": (aero_corr.get("cd0_buildup") or {}).get("cd0_total"),
            "warnings": (aero_corr.get("warnings") or [])[:3],
        }
    decision = metrics.get("design_decision") or {}
    if decision:
        compact["design_decision"] = {
            "feasibility_status": decision.get("feasibility_status"),
            "recommendation_status": decision.get("recommendation_status"),
            "evidence_status": decision.get("evidence_status"),
            "failed_hard": [
                c.get("constraint_id") for c in (decision.get("constraints") or [])
                if c.get("hard") and c.get("status") == "fail"
            ],
        }
    cruise = metrics.get("cruise") or {}
    compact["cruise"] = {key: cruise.get(key) for key in
                         ("velocity_ms", "cl_cruise", "cd_cruise", "ld_cruise",
                          "ld_cruise_viscous_est", "out_of_polar_envelope",
                          "power_required_kw") if cruise.get(key) is not None}
    trim_info = metrics.get("trim") or {}
    if trim_info.get("available"):
        compact["trim"] = {k: trim_info.get(k) for k in ("cm0", "cm_at_cruise", "cl_trim", "self_trimmed", "note") if trim_info.get(k) is not None}
    optimization = metrics.get("optimization") or {}
    if optimization:
        compact["optimization"] = {
            "improvement_ratio": optimization.get("improvement_ratio"),
            "best": optimization.get("best"),
            "rebuild": optimization.get("rebuild"),
        }
    vspaero = metrics.get("vspaero") or {}
    if vspaero:
        compact["vspaero"] = {"pass": vspaero.get("pass"),
                              "elapsed_s": vspaero.get("elapsed_s"),
                              "stab_available": bool(metrics.get("stability", {}).get("sm_method", "").startswith("VSPAERO"))}
    compact["files"] = {key: value for key, value in (metrics.get("files") or {}).items()
                        if value}
    compact["elapsed_s"] = metrics.get("elapsed_s")
    return compact


def _compact_geometry(geometry: dict[str, Any]) -> dict[str, Any]:
    wing = geometry.get("wing") or {}
    return {
        "configuration": geometry.get("configuration"),
        "wing_span_m": wing.get("span_m"),
        "wing_area_m2": (geometry.get("sizing") or {}).get("area_m2"),
        "aspect_ratio": (geometry.get("sizing") or {}).get("aspect_ratio"),
        "components": len(geometry.get("components") or []),
    }
