"""螺旋桨外形参数（滑块调形）后端：默认曲线叠加 → 实时预览数据 / OpenVSP 曲线。

用户需求（T28/T29）
-------------------
正向设计页「外形参数 · 滑块调形」用 14 个滑块控制螺旋桨外形，并且**实时预览**
（不启动 OpenVSP）。本模块提供纯参数化计算：

* :func:`shape_digest` —— 归一化/限幅滑块参数（报告/结果 JSON 用）
* :func:`apply_shape` —— 在桨型默认曲线（:mod:`app.prop_profiles`）上叠加滑块，
  输出弦长/扭转/厚度/Rake/Sweep/Skew/预锥曲线（供 :mod:`app.openvsp_core` 写 OpenVSP）
* :func:`preview_payload` —— 给 ``POST /api/shape/preview`` 的实时预览数据
  （平面形状 / 侧视 / 曲线数组，纯 Python，<20ms）

滑块语义（默认值 = 不改变桨型默认几何）
--------------------------------------
* ``chord_root/mid/tip``：弦长乘子，控制点 r/R = 0.2 / 0.6 / 1.0，区间线性插值
* ``twist_root/twist_tip``：扭转角端点偏置（deg，叠加在桨型扭转曲线 r=0.2/1.0 上）
* ``thickness_root/tip``：t/c 曲线乘子（r=0.2→1.0 线性）
* ``rake_root/tip``：OpenVSP Rake 曲线（R 的倍数，r=0.2/1.0，2 点线性）
* ``sweep_root/tip``：OpenVSP Sweep 曲线（R 的倍数）
* ``skew_root/tip``：OpenVSP Skew 曲线（deg）
* ``precone_deg``：OpenVSP Design Precone（deg，整叶预锥）

坐标/单位约定：r/R 无量纲；弦长/厚度比无量纲；滑块逻辑语义中 Rake/Sweep 为 R 的倍数、
Skew/预锥为度（写入 OpenVSP 时的实际曲线映射见下方 note）。

.. note::
   **OpenVSP 曲线单位实测校正（T28）**：OpenVSP 3.51 的曲线语义与常见命名不同——
   ``Rake``/``Axial`` 是沿轴位移（R 倍数）、``Skew``/``Tangential`` 是桨盘平面内位移
   （R 倍数）、``Sweep`` 是平面内**扫掠角（deg）**。因此 :mod:`app.openvsp_core` 写几何时：
   ``rake(R) → Rake``、``sweep(R，平面内位移) → Tangential``、``skew(deg，角向) → Sweep``。
   本模块输出的 ``rake_curve/sweep_curve/skew_curve`` 仍保持滑块逻辑单位（R/R/deg），
   预览（:func:`preview_payload`）也使用该逻辑语义。
"""
from __future__ import annotations

import math
import time
from typing import Any, Sequence

from . import prop_profiles as profiles

# --------------------------------------------------------------------------- 契约常量
#: 滑块字段默认值（与 app.models.ShapeOptions 一致；全部默认 = 不改变几何）。
DEFAULT_SHAPE: dict[str, float] = {
    "chord_root": 1.0,
    "chord_mid": 1.0,
    "chord_tip": 1.0,
    "twist_root": 0.0,
    "twist_tip": 0.0,
    "thickness_root": 1.0,
    "thickness_tip": 1.0,
    "rake_root": 0.0,
    "rake_tip": 0.0,
    "sweep_root": 0.0,
    "sweep_tip": 0.0,
    "skew_root": 0.0,
    "skew_tip": 0.0,
    "precone_deg": 0.0,
}

#: 各字段合法范围（超出时 clamp，避免滑块/API 传入非法值破坏几何）。
SHAPE_RANGES: dict[str, tuple[float, float]] = {
    "chord_root": (0.4, 1.8),
    "chord_mid": (0.4, 1.8),
    "chord_tip": (0.4, 1.8),
    "twist_root": (-15.0, 15.0),
    "twist_tip": (-15.0, 15.0),
    "thickness_root": (0.5, 1.8),
    "thickness_tip": (0.5, 1.8),
    "rake_root": (-0.15, 0.15),
    "rake_tip": (-0.15, 0.15),
    "sweep_root": (-0.15, 0.15),
    "sweep_tip": (-0.15, 0.15),
    "skew_root": (-15.0, 15.0),
    "skew_tip": (-15.0, 15.0),
    "precone_deg": (-15.0, 15.0),
}

#: 弦长乘子控制点（r/R）与对应字段。
CHORD_CONTROL_POINTS: tuple[float, float, float] = (0.20, 0.60, 1.00)
CHORD_CONTROL_FIELDS: tuple[str, str, str] = ("chord_root", "chord_mid", "chord_tip")

#: t/c 乘子端点（r/R）。
TOC_ENDS: tuple[float, float] = (0.20, 1.00)

#: 预览网格（r/R，从叶根 0.2 到叶尖 1.0）。
PREVIEW_POINTS = 21

#: 数值容差：小于该值的 shape 视为默认（避免浮点噪声触发几何修改）。
_EPS = 1e-9


# --------------------------------------------------------------------------- 工具
def _as_dict(obj: Any) -> dict[str, Any]:
    """把 Pydantic 模型 / dataclass / dict 统一成 dict。"""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return dict(obj)
    for attr in ("model_dump", "dict"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                out = fn()
                if isinstance(out, dict):
                    return out
            except Exception:  # noqa: BLE001
                pass
    try:
        return dict(vars(obj))
    except Exception:  # noqa: BLE001
        return {}


def _num(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * _clamp(t, 0.0, 1.0)


def _interp(points: Sequence[tuple[float, float]], x: float) -> float:
    """分段线性插值（points 按 x 升序；区间外取端点）。"""
    if not points:
        return 0.0
    if x <= points[0][0]:
        return float(points[0][1])
    if x >= points[-1][0]:
        return float(points[-1][1])
    for i in range(1, len(points)):
        x0, y0 = points[i - 1]
        x1, y1 = points[i]
        if x0 <= x <= x1:
            if x1 == x0:
                return float(y0)
            return float(y0) + (float(y1) - float(y0)) * (x - x0) / (x1 - x0)
    return float(points[-1][1])


def _pchip_slopes(xs: Sequence[float], ys: Sequence[float]) -> tuple[list[float], list[float], list[float]]:
    """Fritsch-Carlson 单调三次 Hermite（PCHIP）节点斜率计算。

    与 OpenVSP ``SetPCurve(..., PCHIP)`` 使用同一类算法：节点处**精确穿过**控制点、
    区间内保持单调（不过冲）；端点斜率用 PCHIP 的单侧三点公式。
    """
    n = len(xs)
    h = [float(xs[i + 1] - xs[i]) for i in range(n - 1)]
    delta = [(float(ys[i + 1]) - float(ys[i])) / h[i] if h[i] else 0.0 for i in range(n - 1)]
    d = [0.0] * n
    if n <= 1:
        return h, delta, d
    if n == 2:
        d[0] = d[1] = delta[0]
        return h, delta, d
    for k in range(1, n - 1):
        dk0, dk1 = delta[k - 1], delta[k]
        if dk0 * dk1 <= 0.0:
            d[k] = 0.0   # 局部极值 → 保持单调（不过冲）
        else:
            w1 = 2.0 * h[k] + h[k - 1]
            w2 = h[k] + 2.0 * h[k - 1]
            d[k] = (w1 + w2) / (w1 / dk0 + w2 / dk1)

    def _edge(h0: float, h1: float, d0: float, d1: float) -> float:
        slope = ((2.0 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
        if slope * d0 <= 0.0:
            return 0.0
        if d0 * d1 < 0.0 and abs(slope) > 3.0 * abs(d0):
            return 3.0 * d0
        return slope

    d[0] = _edge(h[0], h[1], delta[0], delta[1])
    d[-1] = _edge(h[-1], h[-2], delta[-1], delta[-2])
    return h, delta, d


def make_pchip_evaluator(points: Sequence[tuple[float, float]]):
    """预计算 Fritsch-Carlson 斜率，返回可高频复用的单变量 PCHIP 求值函数。"""
    if not points:
        return lambda _x: 0.0
    pts = sorted((float(a), float(b)) for a, b in points)
    xs: list[float] = []
    ys: list[float] = []
    for a, b in pts:
        if xs and abs(a - xs[-1]) < 1e-12:
            ys[-1] = b
        else:
            xs.append(a)
            ys.append(b)
    if len(xs) == 1:
        y0 = float(ys[0])
        return lambda _x: y0
    h, _delta, d = _pchip_slopes(xs, ys)
    x0, x_last = xs[0], xs[-1]
    y0, y_last = float(ys[0]), float(ys[-1])
    n_seg = len(xs) - 1

    def _eval(x: float) -> float:
        xf = float(x)
        if xf <= x0:
            return y0
        if xf >= x_last:
            return y_last
        lo, hi = 0, n_seg
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if xs[mid] <= xf:
                lo = mid
            else:
                hi = mid
        i = lo
        hi_len = h[i]
        if hi_len == 0.0:
            return float(ys[i])
        t = (xf - xs[i]) / hi_len
        t2 = t * t
        t3 = t2 * t
        h00 = 2.0 * t3 - 3.0 * t2 + 1.0
        h10 = t3 - 2.0 * t2 + t
        h01 = -2.0 * t3 + 3.0 * t2
        h11 = t3 - t2
        return (h00 * ys[i] + h10 * hi_len * d[i]
                + h01 * ys[i + 1] + h11 * hi_len * d[i + 1])

    return _eval


def pchip_interp(points: Sequence[tuple[float, float]], x: float) -> float:
    """单调三次 Hermite（PCHIP）插值（points 按 x 升序；区间外取端点值）。

    控制点处精确通过（误差≈0），区间内与 OpenVSP 的 PCHIP 曲线一致/近似；
    2 点时退化为线性插值。
    """
    return make_pchip_evaluator(points)(x)


def _end_lerp(a_root: float, a_tip: float, r_frac: float) -> float:
    """r/R=0.2（root）→1.0（tip）线性插值。"""
    return _lerp(a_root, a_tip, (r_frac - TOC_ENDS[0]) / (TOC_ENDS[1] - TOC_ENDS[0]))


# --------------------------------------------------------------------------- 归一化
def shape_digest(shape: Any = None) -> dict[str, Any]:
    """归一化/限幅外形参数，返回可直接写入 result.json 的 dict。

    返回 14 个数值字段 + ``changed``（是否偏离默认几何）+ ``is_default``。
    """
    raw = _as_dict(shape)
    out: dict[str, Any] = {}
    for key, default in DEFAULT_SHAPE.items():
        lo, hi = SHAPE_RANGES[key]
        out[key] = round(_clamp(_num(raw.get(key), default), lo, hi), 6)
    changed = any(abs(float(out[k]) - float(DEFAULT_SHAPE[k])) > _EPS for k in DEFAULT_SHAPE)
    out["changed"] = bool(changed)
    out["is_default"] = not changed
    return out


def is_default_shape(shape: Any = None) -> bool:
    """是否等价于"不改变几何"的默认外形。"""
    return not shape_digest(shape)["changed"]


# --------------------------------------------------------------------------- 曲线叠加
def _chord_factor(s: dict[str, Any], r_frac: float) -> float:
    """弦长乘子：3 控制点 (0.2/0.6/1.0) 分段线性。"""
    r0, r1, r2 = CHORD_CONTROL_POINTS
    f0 = float(s["chord_root"])
    f1 = float(s["chord_mid"])
    f2 = float(s["chord_tip"])
    if r_frac <= r0:
        return f0
    if r_frac <= r1:
        return _lerp(f0, f1, (r_frac - r0) / (r1 - r0))
    return _lerp(f1, f2, (r_frac - r1) / (r2 - r1))


def apply_shape(prop_type: str, shape: Any = None) -> dict[str, Any]:
    """在桨型默认分布上叠加滑块，返回 OpenVSP 可用的曲线与摘要。

    返回::

        {
          "ok": True, "prop_type": "electric", "r_frac": [...],
          "chord_over_r": [...], "chord_curve": [(r, c/R)...],
          "twist_offsets": {"0.2":..,"0.75":..,"1.0":..},
          "twist_curve": [(r, deg_offset)...],   # 相对 Beta34 的偏置（不含 Beta34）
          "toc_curve": [(r, toc)...],
          "rake_curve": [(0.2, R), (1.0, R)], "sweep_curve": [...], "skew_curve": [...],
          "precone_deg": float,
          "shape": {...digest...}, "changed": bool, "is_default": bool,
        }
    """
    ptype = profiles.normalize_prop_type(prop_type)
    prof = profiles.get_profile(ptype)
    s = shape_digest(shape)
    r_frac = [float(x) for x in prof["r_frac"]]

    # ---- 弦长：桨型 c/R × 乘子（clamp 保证可建模）
    chord_over_r: list[float] = []
    for r, c in zip(r_frac, prof["chord_over_r"]):
        v = float(c) * _chord_factor(s, r)
        chord_over_r.append(round(_clamp(v, 0.005, 0.6), 8))
    chord_curve = [(r, c) for r, c in zip(r_frac, chord_over_r)]

    # ---- 扭转：桨型偏置（相对 Beta34） + 滑块端点偏置（r=0.2/1.0 线性）
    base_off = {0.2: float(prof["twist"][0.2]),
                0.75: float(prof["twist"][0.75]),
                1.0: float(prof["twist"][1.0])}
    twist_offsets: dict[str, float] = {}
    twist_curve: list[tuple[float, float]] = []
    for anchor in (0.2, 0.75, 1.0):
        off = base_off[anchor] + _end_lerp(float(s["twist_root"]), float(s["twist_tip"]), anchor)
        twist_offsets[str(anchor)] = round(off, 6)
        twist_curve.append((anchor, round(off, 6)))

    # ---- 厚度：桨型 t/c × 乘子（root→tip 线性）
    toc_curve = [
        (r, round(_clamp(float(tc) * _end_lerp(float(s["thickness_root"]),
                                               float(s["thickness_tip"]), r), 0.01, 0.9), 8))
        for r, tc in zip(r_frac, prof["toc"])
    ]

    rake_curve = [(0.2, float(s["rake_root"])), (1.0, float(s["rake_tip"]))]
    sweep_curve = [(0.2, float(s["sweep_root"])), (1.0, float(s["sweep_tip"]))]
    skew_curve = [(0.2, float(s["skew_root"])), (1.0, float(s["skew_tip"]))]

    return {
        "ok": True,
        "prop_type": ptype,
        "r_frac": r_frac,
        "chord_over_r": chord_over_r,
        "chord_curve": chord_curve,
        "twist_offsets": twist_offsets,
        "twist_curve": twist_curve,
        "toc_curve": toc_curve,
        "rake_curve": rake_curve,
        "sweep_curve": sweep_curve,
        "skew_curve": skew_curve,
        "precone_deg": float(s["precone_deg"]),
        "shape": s,
        "changed": bool(s["changed"]),
        "is_default": bool(s["is_default"]),
    }


# --------------------------------------------------------------------------- 预览
def beta34_from_pitch(pitch_m: float, diameter_m: float) -> float:
    """3/4R 几何桨距 → 桨距角（deg），与 openvsp_core 同公式。"""
    R = max(_num(diameter_m, 0.0), 1e-9) / 2.0
    p = max(_num(pitch_m, 0.0), 0.0)
    return math.degrees(math.atan(p / (2.0 * math.pi * 0.75 * R))) if p > 0 else 0.0


def preview_payload(
    prop_type: str = "electric",
    diameter_m: float = 0.508,
    blade_count: int = 4,
    pitch_m: float = 0.3048,
    shape: Any = None,
) -> dict[str, Any]:
    """实时外形预览数据（纯参数化，不启动 OpenVSP，目标 <20ms）。

    返回字段（与 ``POST /api/shape/preview`` / 前端滑块预览契约一致）::

        ok, prop_type, diameter_m, radius_m, blade_count, pitch_m, beta34_deg,
        r_frac[], chord_m[], chord_over_r[], chord_proj_m[], twist_deg[], toc[],
        rake_m[], sweep_m[], skew_deg[], precone_deg,
        planform[{r, le, te, chord, chord_proj, twist_deg}],
        side[{r, x, chord, x_le, x_te}],
        blades_2d[{azimuth_deg, outline:[{x,y}]}],
        curves{...}, shape{...}, elapsed_ms

    几何约定（T31 修正）：

    * ``chord/twist/toc`` 用 **PCHIP**（Fritsch-Carlson 单调三次 Hermite）采样，
      与 OpenVSP ``SetPCurve(..., PCHIP)`` 一致；rake/sweep/skew 为 2 点线性。
    * **平面形状（俯视）**：r 处几何桨距角 β = ``twist_deg``，弦线在"切向-轴向"
      平面内倾斜 → 盘面内投影弦宽 ``c·cosβ``；``le = sweep_m + 0.5c·cosβ``、
      ``te = sweep_m - 0.5c·cosβ``（切向坐标，m）。
    * **侧视**：轴向投影 ``x_le = rake_m + 0.5c·sinβ``、``x_te = rake_m - 0.5c·sinβ``。
    * ``blades_2d``：把单叶平面形状按 360°/B 旋转得到的俯视多边形（m，可选绘制全桨）。
    """
    t_start = time.perf_counter()
    ptype = profiles.normalize_prop_type(prop_type)
    D = max(_num(diameter_m, 0.508), 1e-6)
    R = D / 2.0
    B = max(int(_num(blade_count, 4)), 2)
    pitch = max(_num(pitch_m, 0.0), 0.0)
    beta34 = beta34_from_pitch(pitch, D)

    applied = apply_shape(ptype, shape)
    s = applied["shape"]

    # 预览网格：r/R 从 0.2（叶根）到 1.0（叶尖）
    n = PREVIEW_POINTS
    r_grid = [round(0.2 + 0.8 * i / (n - 1), 6) for i in range(n)]

    # ---- PCHIP 采样：chord/twist/toc 与 OpenVSP `SetPCurve(..., PCHIP)` 一致
    #      （控制点精确通过；中间点不再用线性插值）
    chord_curve = list(applied["chord_curve"])
    twist_curve = list(applied["twist_curve"])
    toc_curve = list(applied["toc_curve"])
    chord_over_r = [round(pchip_interp(chord_curve, r), 8) for r in r_grid]
    twist_off = [round(pchip_interp(twist_curve, r), 6) for r in r_grid]
    twist_deg = [round(beta34 + off, 6) for off in twist_off]
    toc = [round(pchip_interp(toc_curve, r), 8) for r in r_grid]
    # rake/sweep/skew 是 2 点曲线（线性）
    rake = [round(_end_lerp(float(s["rake_root"]), float(s["rake_tip"]), r), 8) for r in r_grid]
    sweep = [round(_end_lerp(float(s["sweep_root"]), float(s["sweep_tip"]), r), 8) for r in r_grid]
    skew = [round(_end_lerp(float(s["skew_root"]), float(s["skew_tip"]), r), 6) for r in r_grid]

    chord_m = [round(c * R, 8) for c in chord_over_r]
    rake_m = [round(x * R, 8) for x in rake]
    sweep_m = [round(x * R, 8) for x in sweep]

    # ---- 平面形状（俯视）：弦线在"切向-轴向"平面内按几何桨距角 β 倾斜，
    #      盘面内投影弦宽 = c·cosβ（根部高桨距 → 窄），轴向投影 = c·sinβ。
    #      旧字段 r/le/te 保留；新增 chord/chord_proj/twist_deg。
    planform: list[dict[str, Any]] = []
    side: list[dict[str, Any]] = []
    chord_proj: list[float] = []
    for i, r in enumerate(r_grid):
        c = chord_m[i]
        beta = math.radians(twist_deg[i])
        cos_b = math.cos(beta)
        sin_b = math.sin(beta)
        half_tang = 0.5 * c * cos_b          # 盘面内（俯视）半弦
        half_axial = 0.5 * c * sin_b         # 轴向半弦
        le = sweep_m[i] + half_tang
        te = sweep_m[i] - half_tang
        c_proj = c * cos_b
        chord_proj.append(round(c_proj, 8))
        planform.append({
            "r": r,
            "le": round(le, 8),
            "te": round(te, 8),
            "chord": round(c, 8),
            "chord_proj": round(c_proj, 8),
            "twist_deg": twist_deg[i],
            "sweep_m": round(sweep_m[i], 8),
        })
        side.append({
            "r": r,
            "x": round(rake_m[i], 8),
            "chord": round(c, 8),
            "x_le": round(rake_m[i] + half_axial, 8),
            "x_te": round(rake_m[i] - half_axial, 8),
        })

    # ---- 多叶复制（俯视 2D 多边形，单位 m；UI 可选绘制全桨）
    blades_2d: list[dict[str, Any]] = []
    for k in range(B):
        theta = 2.0 * math.pi * k / B
        cos_t = math.cos(theta)
        sin_t = math.sin(theta)
        outline: list[dict[str, float]] = []
        for i in range(n):                       # LE：根部 → 尖部
            rad = r_grid[i] * R
            v = planform[i]["le"]
            outline.append({"x": round(rad * cos_t - v * sin_t, 8),
                            "y": round(rad * sin_t + v * cos_t, 8)})
        for i in range(n - 1, -1, -1):           # TE：尖部 → 根部（闭合）
            rad = r_grid[i] * R
            v = planform[i]["te"]
            outline.append({"x": round(rad * cos_t - v * sin_t, 8),
                            "y": round(rad * sin_t + v * cos_t, 8)})
        blades_2d.append({"azimuth_deg": round(360.0 * k / B, 4), "outline": outline})

    # 曲线集合（前端可选用；字段名与滑块语义一致）
    curves = {
        "beta34_deg": round(beta34, 6),
        "chord_over_r": chord_over_r,
        "twist_deg": twist_deg,
        "twist_offset_deg": twist_off,
        "toc": toc,
        "rake": rake,
        "sweep": sweep,
        "skew_deg": skew,
        "precone_deg": float(s["precone_deg"]),
        "interpolation": "pchip",
    }

    elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 3)
    return {
        "ok": True,
        "prop_type": ptype,
        "diameter_m": round(D, 6),
        "radius_m": round(R, 6),
        "blade_count": B,
        "pitch_m": round(pitch, 6),
        "beta34_deg": round(beta34, 4),
        "r_frac": r_grid,
        "chord_m": chord_m,
        "chord_over_r": chord_over_r,
        "chord_proj_m": chord_proj,
        "twist_deg": twist_deg,
        "toc": toc,
        "rake_m": rake_m,
        "sweep_m": sweep_m,
        "skew_deg": skew,
        "precone_deg": float(s["precone_deg"]),
        "planform": planform,
        "side": side,
        "blades_2d": blades_2d,
        "curves": curves,
        "shape": s,
        "shape_applied": bool(applied["changed"]),
        "elapsed_ms": elapsed_ms,
    }


__all__ = [
    "DEFAULT_SHAPE",
    "SHAPE_RANGES",
    "CHORD_CONTROL_POINTS",
    "PREVIEW_POINTS",
    "shape_digest",
    "is_default_shape",
    "apply_shape",
    "pchip_interp",
    "make_pchip_evaluator",
    "preview_payload",
    "beta34_from_pitch",
]
