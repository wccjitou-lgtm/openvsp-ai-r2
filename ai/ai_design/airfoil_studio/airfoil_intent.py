"""翼型自然语言入口：只允许模型补齐受限的设计参数。"""
from __future__ import annotations

import json
import math
import re
from typing import Any

from ..studio_support import StudioLLMError, extract_json_object
from . import airfoil_core, airfoil_xfoil


_TARGETS = {"target_thickness": (0.04, 0.30), "target_camber": (-0.05, 0.12)}
_MODIFIERS = {
    "thickness_delta": (-0.15, 0.15), "camber_delta": (-0.1, 0.1),
    "thickness_x_delta": (-0.4, 0.4), "camber_x_delta": (-0.4, 0.4),
    "te_flap_angle": (-45, 45), "le_flap_angle": (-45, 45),
    "te_hinge_x": (0.5, 0.98), "le_hinge_x": (0.02, 0.5),
    "te_gap": (0, 0.05), "le_ratio": (0.5, 2),
}
_MODES = ("analyze", "modify", "optimize", "library_search")
_CONDITIONS = airfoil_xfoil.normalize_conditions().keys()
_CONDITION_HINTS = {
    "reynolds": r"雷诺|(?<![a-z])Re",
    "mach": r"马赫|音速|声速|(?<![a-z])Ma",
    "ncrit": r"Ncrit|转捩|湍流",
    "alpha_start": r"范围|扫描|扫角|起始|下限|最小迎角|alpha_start",
    "alpha_end": r"范围|扫描|扫角|终止|上限|最大迎角|alpha_end",
    "alpha_step": r"步长|间隔|步进|step",
    "design_alpha": r"设计迎角|巡航迎角|(?:迎角|攻角)(?!范围|扫描|步长)|alpha|AOA|α",
}
_GEOMETRY_HINTS = {
    "thickness": r"厚|thick",
    "camber": r"弯|拱|camber",
    "le": r"前缘|leading edge",
    "te": r"后缘|(?<!前缘)襟翼|trailing edge|flap",
}
_PROMPT = (
    "只提取用户本轮明确要求的翼型参数，返回单个 JSON 对象。不要猜测或补默认值，"
    "不输出路径、解释或未指定字段。可选字段：airfoil_name（UIUC 名或 NACA 四位），"
    "naca_code（四位字符串），mode（" + "/".join(_MODES) + "），"
    "conditions 对象（" + ", ".join(_CONDITIONS) + "），"
    "target_thickness、target_camber（绝对值），modify_params 对象（"
    + ", ".join(_MODIFIERS) + "）。百分数用小数，角度用度，雷诺数用实际数值。"
    "翼型库筛选用 mode=library_search，区间只写入 filter_params 对象，厚度用 "
    "thickness_min、thickness_max，弯度用 camber_min、camber_max，两端需成对提供。"
    "筛选时不填单值目标、翼型名或修型参数。"
)


def current_prompt(text: str) -> str:
    """主控为本地规则拼接的附件块不属于本轮对话。"""
    return text.partition("【上传技术文档解析内容】")[0].strip()


def _messages(prompt: str, previous: airfoil_core.Airfoil | None,
              inherited: dict[str, float]) -> list[dict[str, str]]:
    # 不转发配置、附件、完整 result、坐标或历史消息。路径可能直接出现在本轮输入。
    prompt = re.sub(
        r"""(?:[A-Za-z]:[\\/]|[\\/]{2}|(?<![A-Za-z0-9])[\\/]|(?:\.\.?|~)[\\/])[^，。；,;\n"'<>]*""",
        "[本地文件]", prompt, flags=re.MULTILINE,
    )
    if previous is not None:
        context = {"airfoil_name": previous.name, "conditions": inherited, "props": previous.properties()}
        prompt = (
            "上一轮最终翼型（仅作数值基线，不重复输出未修改项）："
            + json.dumps(context, ensure_ascii=False, allow_nan=False)
            + "\n本轮修改要求：" + prompt
        )
    return [{"role": "system", "content": _PROMPT}, {"role": "user", "content": prompt}]


def _number(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError
    return float(value)


def _check_conditions(conditions: dict[str, float]) -> None:
    normalized = airfoil_xfoil.normalize_conditions(conditions)
    if any(v != normalized[k] for k, v in conditions.items()):
        raise ValueError


def _identity(data: dict[str, Any]) -> tuple[str | None, str | None]:
    name = data.get("airfoil_name")
    code = data.get("naca_code")
    if "naca_code" in data and not re.fullmatch(r"[0-9]{4}", code):
        raise ValueError
    if "airfoil_name" in data:
        match = re.fullmatch(r"NACA[ -]*([0-9]{4})", name, re.I)
        if match and (code is None or code == match[1]):
            code = match[1]
        else:
            if code or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]{1,39}", name):
                raise ValueError
            entries = airfoil_core._ensure_library()["entries"]
            for key in (name.lower(), re.sub(r"[ _-]", "", name.lower())):
                if entries.get(key, {}).get("valid"):
                    return key, None
            raise ValueError
    if code:
        if code.endswith("00"):
            raise ValueError
        return f"NACA {code}", code
    return None, None


def _merge(data: dict[str, Any], req: dict[str, Any], inherited: dict[str, float],
           fixed_geometry: bool, prompt: str) -> list[str]:
    allowed = {"mode", "conditions", "airfoil_name", "naca_code", "modify_params", "filter_params"}
    if data.keys() - allowed - _TARGETS.keys() - _CONDITIONS:
        raise ValueError
    name, code = _identity(data)
    mode = data.get("mode")
    if "mode" in data and mode not in _MODES:
        raise ValueError
    conditions = data.get("conditions", {})
    mods = data.get("modify_params", {})
    if not isinstance(conditions, dict) or not isinstance(mods, dict):
        raise ValueError
    if conditions.keys() - _CONDITIONS or mods.keys() - _MODIFIERS.keys():
        raise ValueError
    conditions = dict(conditions)
    for key in data.keys() & _CONDITIONS:
        if key in conditions:
            raise ValueError
        conditions[key] = data[key]
    targets = {k: data[k] for k in _TARGETS if k in data}
    filters = data.get("filter_params", {})
    if not isinstance(filters, dict):
        raise ValueError
    filters = dict(filters)
    search = (req["mode"] or mode) == "library_search"
    if filters and not search:
        raise ValueError
    if search:
        # A range is not a modification to the midpoint of the interval.
        for field, (low, high) in _TARGETS.items():
            key = field.removeprefix("target_")
            start, end = key + "_min", key + "_max"
            pair = targets.pop(field, None)
            if pair is not None:
                if not isinstance(pair, list) or len(pair) != 2 or start in filters or end in filters:
                    raise ValueError
                filters[start], filters[end] = pair
            if start in filters or end in filters:
                if not low <= _number(filters.get(start)) <= _number(filters.get(end)) <= high:
                    raise ValueError
        if filters.keys() - {"thickness_min", "thickness_max", "camber_min", "camber_max"}:
            raise ValueError
    if not (name or mode or conditions or targets or mods or filters):
        raise ValueError
    for group, limits in ((targets, _TARGETS), (mods, _MODIFIERS)):
        for key, value in group.items():
            lo, hi = limits[key]
            if not lo <= _number(value) <= hi:
                raise ValueError
    conditions = {k: _number(v) for k, v in conditions.items()}
    _check_conditions({**inherited, **req["conditions"], **conditions})

    if inherited:
        # 模型可能复述整份工况。只应用本轮点名的字段，不让模型重置无关参数。
        conditions = {k: v for k, v in conditions.items() if re.search(_CONDITION_HINTS[k], prompt, re.I)}
        geometry = {k for k, pattern in _GEOMETRY_HINTS.items() if re.search(pattern, prompt, re.I)}
        targets = {k: v for k, v in targets.items() if k.removeprefix("target_") in geometry}
        mods = {k: v for k, v in mods.items() if k.split("_", 1)[0] in geometry}
        if not geometry:
            mode = None
    # 混合后的起止角也必须有效，不能让求解器隐式修正显式工况。
    _check_conditions({**inherited, **conditions, **req["conditions"]})

    fields = []
    for key, value in filters.items():
        if key not in req["filter_params"]:
            req["filter_params"][key] = value
            fields.append(f"filter_params.{key}")
    if name and not fixed_geometry and not req["airfoil_name"]:
        req["airfoil_name"], req["naca_code"] = name, code
        fields.append("naca_code" if code else "airfoil_name")
    if mode and not req["mode"] and not (mode == "library_search" and (fixed_geometry or req["airfoil_name"])):
        req["mode"] = mode
        fields.append("mode")
    for key, value in conditions.items():
        if key not in req["conditions"]:
            req["conditions"][key] = value
            fields.append(f"conditions.{key}")
    # 同一物理量的绝对值与增量互斥，不能用另一种表达覆盖规则。
    for key, value in targets.items():
        delta = key.removeprefix("target_") + "_delta"
        if req[key] is None and delta not in req["modify_params"]:
            req[key] = value
            fields.append(key)
    mp = req["modify_params"]
    for key, value in mods.items():
        if key in mp or req.get("target_" + key.removesuffix("_delta")) is not None:
            continue
        mp[key] = value
        fields.append(f"modify_params.{key}")
    for key, flag in (("te_gap", "te_gap"), ("le_ratio", "le_radius"),
                      ("le_flap_angle", "le_flap"), ("te_flap_angle", "te_flap")):
        if key in mp:
            mp[f"{flag}_enabled"] = True
    for edge in ("le", "te"):
        if f"{edge}_hinge_x" in mp and not mp.get(f"{edge}_flap_enabled"):
            raise ValueError
    return fields


def refine_request(config: Any, provider_chat: Any, req: dict[str, Any],
                   inherited: dict[str, float], previous: airfoil_core.Airfoil | None,
                   has_attachment: bool) -> list[str]:
    prompt = current_prompt(config.prompt or "")
    fixed_geometry = previous is not None or has_attachment
    try:
        response = provider_chat(
            base_url=config.base_url, api_key=config.effective_api_key, model=config.model,
            messages=_messages(prompt, previous, inherited),
            temperature=0.0, timeout=config.timeout,
        )
    except Exception:
        raise StudioLLMError("翼型模型调用失败") from None
    try:
        if not isinstance(response["content"], str) or response.get("tool_calls"):
            raise ValueError
        data = extract_json_object(response["content"])
        if previous is not None and data.get("airfoil_name") == previous.name:
            # 上轮成品名可能带 _mod/_opt 后缀，不用它重新检索库文件。
            data.pop("airfoil_name")
        return _merge(data, req, inherited, fixed_geometry, prompt)
    except Exception:
        raise StudioLLMError("翼型模型返回的参数无效或不在允许范围内") from None
