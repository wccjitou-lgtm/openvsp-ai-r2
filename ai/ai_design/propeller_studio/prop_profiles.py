"""三类螺旋桨桨型默认分布（electric / fuel / helicopter）。

用户需求（T19/T20）
-------------------
正向设计下拉框选择「电动螺旋桨 / 油动螺旋桨 / 直升机螺旋桨」后，桨叶应使用
**该桨型典型的弦长/扭转/厚度/设计升力系数(CLi) 分布**，而不是 OpenVSP 新建 PROP
的默认"近似等弦"分布。

本模块只提供**数据与纯函数**（不依赖 OpenVSP），由 :func:`app.openvsp_core.build_propeller`
写入 OpenVSP 的 PCurve 参数族：

* ``Chord`` 组：``r_0..r_9`` = ``r_frac``；``crd_0..crd_9`` = ``chord_over_r``
  （OpenVSP 的 ``crd`` 是无量纲 c/R，BladeElement 导出的 ``Chord/R`` 与之对应）
* ``Twist`` 组：``r_0=0.2, r_1=0.75, r_2=1.0``；``tw_i = beta34 + twist 偏置``（度）
  （OpenVSP 的 ``Beta34`` 驱动会自动设置 Feather，使 0.75R 的**翼型安装角**回到 Beta34）
* ``Thick`` 组：``r_0..r_9``、``toc_0..toc_9`` = 相对厚度 t/c
* ``CLI`` 组：``r_0..r_9``、``cli_0..cli_9`` = 设计升力系数分布

数值来源：螺旋桨工程经验的典型分布（电动：中等实度、叶中偏后加载；油动：宽弦、
厚根、中等扭转；直升机：近似等弦、低扭转、低 CLi 的中弧）。这些值用于"无用户
自定义分布时的合理起点"，后续可严格由 AF/CLi/叶素理论反设计取代。

单位约定：``r_frac`` 为 r/R 无量纲；``chord_over_r`` 为 c/R 无量纲；
``twist`` 偏置与 ``toc``/``cli`` 均无量纲（twist 为 deg）。
"""
from __future__ import annotations

import copy
import math
from typing import Any, Iterable, Sequence

# --------------------------------------------------------------------------- 常量
PROP_TYPES: tuple[str, str, str] = ("electric", "fuel", "helicopter")

PROP_TYPE_LABELS: dict[str, str] = {
    "electric": "电动螺旋桨",
    "fuel": "油动螺旋桨",
    "helicopter": "直升机螺旋桨",
}

#: 各桨型沿展向的公共控制站位（r/R）。OpenVSP 新建 PROP 的根部 XSec 位于 r/R=0.2。
R_FRAC: list[float] = [0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 0.96, 1.00]

#: 扭转曲线的 3 个控制站位（r/R），与 OpenVSP Twist PCurve 默认点数一致。
TWIST_R_FRAC: tuple[float, float, float] = (0.20, 0.75, 1.00)

PROFILES: dict[str, dict[str, Any]] = {
    "electric": {
        "label": PROP_TYPE_LABELS["electric"],
        "r_frac": list(R_FRAC),
        # c/R：典型电动桨（中等实度、叶中偏后达到峰值、叶尖快速收窄）
        "chord_over_r": [0.050, 0.075, 0.095, 0.110, 0.115, 0.110, 0.098, 0.080, 0.060, 0.035],
        # 相对 Beta34 的扭转偏置（deg）
        "twist": {0.2: +22.0, 0.75: 0.0, 1.0: -7.0},
        # 相对厚度 t/c
        "toc": [0.32, 0.22, 0.16, 0.12, 0.10, 0.085, 0.07, 0.055, 0.042, 0.03],
        # 设计升力系数分布
        "cli": [0.20, 0.55, 0.60, 0.65, 0.65, 0.62, 0.58, 0.50, 0.40, 0.20],
        "cli_ref": 0.58,
        "af_default": 110.0,
        "notes": "中等实度电动桨；叶中后加载、根部快速增厚；适合无人机/轻型eVTOL",
    },
    "fuel": {
        "label": PROP_TYPE_LABELS["fuel"],
        "r_frac": list(R_FRAC),
        "chord_over_r": [0.070, 0.105, 0.135, 0.155, 0.160, 0.152, 0.135, 0.110, 0.080, 0.045],
        "twist": {0.2: +28.0, 0.75: +2.0, 1.0: -8.0},
        "toc": [0.50, 0.36, 0.28, 0.22, 0.175, 0.145, 0.115, 0.085, 0.060, 0.04],
        "cli": [0.20, 0.60, 0.68, 0.72, 0.72, 0.68, 0.62, 0.55, 0.42, 0.20],
        "cli_ref": 0.65,
        "af_default": 150.0,
        "notes": "宽弦厚根油动桨（高活动因子）；适合活塞/涡桨中低转速大拉力",
    },
    "helicopter": {
        "label": PROP_TYPE_LABELS["helicopter"],
        "r_frac": list(R_FRAC),
        # 直升机桨叶：近似等弦（0.08 c/R），仅叶尖收窄
        "chord_over_r": [0.080, 0.080, 0.080, 0.080, 0.080, 0.080, 0.080, 0.080, 0.078, 0.045],
        "twist": {0.2: +8.0, 0.75: 0.0, 1.0: -5.0},
        # 低厚度、近似等厚分布
        "toc": [0.15, 0.12, 0.12, 0.12, 0.12, 0.12, 0.12, 0.12, 0.11, 0.08],
        # 低 CLi（对称/小中弧翼型）
        "cli": [0.05, 0.10, 0.12, 0.12, 0.12, 0.12, 0.12, 0.12, 0.10, 0.05],
        "cli_ref": 0.12,
        "af_default": 80.0,
        "notes": "近似等弦低扭转旋翼桨叶；低 CLi、低厚度；适合直升机/多旋翼悬停",
    },
}

DEFAULT_PROP_TYPE = "electric"

#: 旧版全局 advanced 默认值：UI 尚未按桨型同步时，把这两个值视为"未显式覆盖"。
#: （见 :func:`app.openvsp_core._resolve_design_targets`）
LEGACY_DEFAULT_AF = 115.0
LEGACY_DEFAULT_CLI = 0.54

#: 输入别名 → 标准桨型。支持 UI 中文标签、常见英文/缩写。
_PROP_TYPE_ALIASES: dict[str, str] = {
    "electric": "electric", "e": "electric", "elec": "electric",
    "motor": "electric", "electrical": "electric", "eprop": "electric",
    "电动": "electric", "电动螺旋桨": "electric", "电": "electric",
    "fuel": "fuel", "f": "fuel", "gas": "fuel", "piston": "fuel",
    "ice": "fuel", "engine": "fuel", "油动": "fuel", "油动螺旋桨": "fuel",
    "燃油": "fuel", "油": "fuel",
    "helicopter": "helicopter", "heli": "helicopter", "rotor": "helicopter",
    "chopper": "helicopter", "直升机": "helicopter", "直升机螺旋桨": "helicopter",
    "旋翼": "helicopter", "直升": "helicopter",
}

_TPL = tuple[str, ...]


# --------------------------------------------------------------------------- 校验
def _validate_profiles() -> None:
    """导入期自检：保证数据契约（长度/单调/取值范围）不被破坏。"""
    if tuple(PROFILES.keys()) != PROP_TYPES:
        raise ValueError(f"PROFILES 键顺序必须为 {PROP_TYPES}，实际 {tuple(PROFILES.keys())}")
    for ptype in PROP_TYPES:
        prof = PROFILES[ptype]
        if prof.get("label") != PROP_TYPE_LABELS[ptype]:
            raise ValueError(f"{ptype}: label 与 PROP_TYPE_LABELS 不一致")
        r = prof["r_frac"]
        if len(r) != 10:
            raise ValueError(f"{ptype}: r_frac 必须 10 点，实际 {len(r)}")
        if any(r[i] >= r[i + 1] for i in range(len(r) - 1)):
            raise ValueError(f"{ptype}: r_frac 必须严格递增")
        if r[0] < 0.0 or r[-1] > 1.0000001:
            raise ValueError(f"{ptype}: r_frac 必须位于 [0,1]")
        for key in ("chord_over_r", "toc", "cli"):
            vals = prof[key]
            if len(vals) != 10:
                raise ValueError(f"{ptype}.{key} 必须 10 点，实际 {len(vals)}")
            if any(not math.isfinite(v) or v < 0 for v in vals):
                raise ValueError(f"{ptype}.{key} 必须为非负有限数")
        if not (0.0 < prof["chord_over_r"][0] and max(prof["chord_over_r"]) < 1.0):
            raise ValueError(f"{ptype}: chord_over_r 超出合理范围 (0,1)")
        if max(prof["toc"]) >= 1.0 or max(prof["toc"]) <= 0.0:
            raise ValueError(f"{ptype}: toc 超出合理范围 (0,1)")
        tw = prof["twist"]
        if set(round(float(k), 6) for k in tw) != set(TWIST_R_FRAC):
            raise ValueError(f"{ptype}: twist 站位必须为 {TWIST_R_FRAC}")
        if not (0.0 < prof["cli_ref"] < 1.5):
            raise ValueError(f"{ptype}: cli_ref 超出合理范围")
        if not (0.0 < prof["af_default"] < 1000.0):
            raise ValueError(f"{ptype}: af_default 超出合理范围")


_validate_profiles()


# --------------------------------------------------------------------------- 查询
def normalize_prop_type(value: Any) -> str:
    """把任意输入（None/空/中文标签/别名/大小写）归一化为标准桨型。

    未知值回退 ``"electric"``（与旧调用兼容）。
    """
    if value is None:
        return DEFAULT_PROP_TYPE
    try:
        key = str(value).strip().lower()
    except Exception:  # noqa: BLE001
        return DEFAULT_PROP_TYPE
    if not key:
        return DEFAULT_PROP_TYPE
    if key in _PROP_TYPE_ALIASES:
        return _PROP_TYPE_ALIASES[key]
    # 去掉 "propeller"/"螺旋桨" 等后缀再试
    for suffix in (" propeller", " prop", "螺旋桨"):
        if key.endswith(suffix):
            trimmed = key[: -len(suffix)].strip()
            if trimmed in _PROP_TYPE_ALIASES:
                return _PROP_TYPE_ALIASES[trimmed]
    return DEFAULT_PROP_TYPE


def get_profile(prop_type: Any) -> dict[str, Any]:
    """返回桨型分布字典（深拷贝，调用方可安全修改）。未知类型回退 electric。"""
    ptype = normalize_prop_type(prop_type)
    return copy.deepcopy(PROFILES[ptype])


def interp_value(points_r: Sequence[float], values: Sequence[float], r: float) -> float:
    """分段线性插值（points_r 单调递增，超出区间取端点值）。"""
    if not points_r or not values:
        raise ValueError("interp_value 需要非空 points_r/values")
    n = min(len(points_r), len(values))
    r = float(r)
    if r <= points_r[0]:
        return float(values[0])
    if r >= points_r[n - 1]:
        return float(values[n - 1])
    for i in range(1, n):
        x0, x1 = float(points_r[i - 1]), float(points_r[i])
        if x0 <= r <= x1:
            if x1 == x0:
                return float(values[i - 1])
            f = (r - x0) / (x1 - x0)
            return float(values[i - 1]) + f * (float(values[i]) - float(values[i - 1]))
    return float(values[n - 1])


def _profile_curve(prop_type: Any, key: str) -> list[tuple[float, float]]:
    prof = PROFILES[normalize_prop_type(prop_type)]
    return [(float(r), float(v)) for r, v in zip(prof["r_frac"], prof[key])]


def chord_curve(prop_type: Any, radius_m: float) -> list[tuple[float, float]]:
    """弦长分布 ``[(r/R, chord_m), ...]``（10 点，弦长 = (c/R)·R）。"""
    R = float(radius_m)
    if not math.isfinite(R) or R <= 0:
        raise ValueError(f"radius_m 必须 > 0（收到 {radius_m}）")
    prof = PROFILES[normalize_prop_type(prop_type)]
    return [(float(r), float(cr) * R) for r, cr in zip(prof["r_frac"], prof["chord_over_r"])]


def twist_curve(prop_type: Any, beta34_deg: float) -> list[tuple[float, float]]:
    """扭转曲线 ``[(r/R, twist_deg), ...]``（3 点：0.2/0.75/1.0）。

    ``twist_deg = beta34_deg + 该站位偏置``（写入 OpenVSP ``Twist.tw_i`` 的值；
    实际安装角 = 该值 + Feather，Feather 由 OpenVSP Beta34 驱动自动设置，
    保证 0.75R 安装角回到 Beta34）。
    """
    b = float(beta34_deg)
    if not math.isfinite(b):
        raise ValueError(f"beta34_deg 非法: {beta34_deg}")
    prof = PROFILES[normalize_prop_type(prop_type)]
    offsets = prof["twist"]
    return [(float(r), b + float(offsets[float(r)])) for r in TWIST_R_FRAC]


def toc_curve(prop_type: Any) -> list[tuple[float, float]]:
    """相对厚度分布 ``[(r/R, t/c), ...]``（10 点）。"""
    return _profile_curve(prop_type, "toc")


def cli_curve(prop_type: Any) -> list[tuple[float, float]]:
    """设计升力系数分布 ``[(r/R, CLi), ...]``（10 点，未缩放）。"""
    return _profile_curve(prop_type, "cli")


def af_default(prop_type: Any) -> float:
    """该桨型推荐的活动因子 AF。"""
    return float(PROFILES[normalize_prop_type(prop_type)]["af_default"])


def cli_ref(prop_type: Any) -> float:
    """该桨型的参考积分设计升力系数（CLI 分布的缩放基准）。"""
    return float(PROFILES[normalize_prop_type(prop_type)]["cli_ref"])


def chord_over_r_at(prop_type: Any, r_frac: float) -> float:
    """在给定 r/R 处插值得到 c/R。"""
    prof = PROFILES[normalize_prop_type(prop_type)]
    return interp_value(prof["r_frac"], prof["chord_over_r"], r_frac)


def twist_at(prop_type: Any, beta34_deg: float, r_frac: float) -> float:
    """在给定 r/R 处插值得到扭转曲线值（deg，未含 Feather）。"""
    pts = twist_curve(prop_type, beta34_deg)
    return interp_value([p[0] for p in pts], [p[1] for p in pts], r_frac)


def solidity_estimate(prop_type: Any, blade_count: int) -> float:
    """由弦长分布数值积分估算实度（与 OpenVSP 派生 ``Design.Solidity`` 同定义）。

    标准实度定义：``σ = B·c̄/(πR)``，其中 ``c̄`` 是桨叶**展向平均弦长**。本实现用
    曲线首末站位 (r/R=0.2~1.0) 的数值积分::

        I  = ∫(c/R) d(r/R)  ≈  Σ (c/R)_i · Δ(r/R)
        σ  = B · I / (π · (1 - r/R_root))

    注：契约文字中的 ``σ=B∫c dr/(πR²)`` 是以"弦长从 r=0 起积分"为前提的写法；本桨型
    曲线根部从 r/R=0.2 开始，若直接用 ``B·I/π`` 会低估约 20%，且与 OpenVSP 的
    ``Solidity=(B/π)·Chord``（Chord 为展向平均 c/R）不一致，故按标准定义实现。
    """
    prof = PROFILES[normalize_prop_type(prop_type)]
    B = float(blade_count)
    if not math.isfinite(B) or B <= 0:
        raise ValueError(f"blade_count 必须 > 0（收到 {blade_count}）")
    r = prof["r_frac"]
    c = prof["chord_over_r"]
    integral = 0.0
    for i in range(1, len(r)):
        integral += 0.5 * (c[i] + c[i - 1]) * (r[i] - r[i - 1])
    span = max(1e-9, float(r[-1]) - float(r[0]))
    return B * integral / (math.pi * span)


def profile_summary(prop_type: Any) -> dict[str, Any]:
    """桨型摘要（UI/报告可用的纯数据，不含 OpenVSP 依赖）。"""
    ptype = normalize_prop_type(prop_type)
    prof = PROFILES[ptype]
    return {
        "prop_type": ptype,
        "label": prof["label"],
        "af_default": float(prof["af_default"]),
        "cli_ref": float(prof["cli_ref"]),
        "r_frac": list(prof["r_frac"]),
        "chord_over_r": list(prof["chord_over_r"]),
        "chord_max_over_r": max(prof["chord_over_r"]),
        "chord_at_75_over_r": chord_over_r_at(ptype, 0.75),
        "twist_offsets": {str(k): float(v) for k, v in prof["twist"].items()},
        "toc_max": max(prof["toc"]),
        "cli_max": max(prof["cli"]),
        "notes": prof.get("notes", ""),
    }


def available_types() -> list[dict[str, str]]:
    """返回给 UI 的桨型列表 ``[{"value","label"}, ...]``。"""
    return [{"value": t, "label": PROP_TYPE_LABELS[t]} for t in PROP_TYPES]


__all__ = [
    "PROP_TYPES",
    "PROP_TYPE_LABELS",
    "PROFILES",
    "R_FRAC",
    "TWIST_R_FRAC",
    "DEFAULT_PROP_TYPE",
    "LEGACY_DEFAULT_AF",
    "LEGACY_DEFAULT_CLI",
    "normalize_prop_type",
    "get_profile",
    "interp_value",
    "chord_curve",
    "twist_curve",
    "toc_curve",
    "cli_curve",
    "af_default",
    "cli_ref",
    "chord_over_r_at",
    "twist_at",
    "solidity_estimate",
    "profile_summary",
    "available_types",
]
