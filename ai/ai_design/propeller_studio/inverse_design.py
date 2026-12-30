"""目标推力/功率反推螺旋桨设计（VSPAero 黑盒求解，T37）。

用户需求：AI 设计对话不仅能"给参数 → 算性能"，也能"给目标推力/功率 → 反推设计"。

实现思路（MVP）
---------------
* **固定 D/B/rpm/海拔/桨型/翼型，以桨距 pitch 为设计变量**，用 VSPAero 非定常计算做
  黑盒评估（每次评估 build + run + parse，独立临时目录，约 2~4s）；
* 目标推力优先：对 T(pitch)（单调增）做 secant + 区间夹逼，初值 0.10D/0.22D，
  最多 4 次评估，目标 |ΔT|/T* < 8%；
* 只有目标功率：同理对 P(pitch) 求解；
* 双目标：先解推力；若功率偏差 >25% 且评估预算还够，按
  ``D *= (P*/P)^(1/5)`` 调整一次直径后重解 pitch（总评估 ≤ ``max_evals``，默认 6）；
* 未显式给定的约束用工程启发式（盘载荷 600Pa 定直径 / 叶尖 Mach 0.45 定转速 /
  目标推力定叶数）；``found`` 中显式指定的约束固定不动；
* 输出含 design/final/errors/evaluations/achieved_target，供 AI 对话与前端展示，
  最终 design 可直接交给正向设计流水线复核。

只写本模块（不改 forward_design/openvsp_core/ai_agent）。
"""
from __future__ import annotations

import math
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import config as cfg

# ================================================================ 常量/启发式
DISK_LOADING_PA = 600.0          # 悬停盘载荷（N/m²），用于估算直径
TIP_MACH_TARGET = 0.45           # 叶尖马赫数目标，用于估算转速
D_MIN_M, D_MAX_M = 0.08, 3.0     # 直径合理范围（覆盖 5 寸穿越机至大型 eVTOL）
LEGACY_D_MIN_M, LEGACY_D_MAX_M = 0.2, 1.2
RPM_MIN, RPM_MAX = 400.0, 35000.0
LEGACY_RPM_MIN, LEGACY_RPM_MAX = 1200.0, 10000.0
PITCH_MIN_RATIO, PITCH_MAX_RATIO = 0.04, 1.15   # pitch/D 可用范围（前飞巡航允许更高螺距比）
PITCH_TOL = 0.08                 # 求解阶段目标相对误差（8%）
ACHIEVE_TOL = 0.10               # 判定达标的相对误差（10%）
DUAL_POWER_WARN_TOL = 0.25       # 双目标时功率偏差告警阈值（25%）
MAX_PITCH_EVALS = 4              # pitch 求解最多评估次数
METHOD = "secant-blackbox"

#: 反推评估参数：与自动设计最终正向校核保持一致（3 圈 20 步、wake16、tess 17×25），
#: 避免“反推预测达标、最终正向不达标”的口径差；单次约 3~6s。
EVAL_ADVANCED: dict[str, Any] = {
    "revs": 3,
    "steps_per_rev": 20,
    "wake_iters": 1,
    "wake_nodes": 16,
    "n_cpu": 16,
    "tess_u": 17,
    "tess_w": 25,
    "render_movie": False,
    "make_gif": False,
}

#: 快速评估参数（遗传算法/参数扫描用）：1 圈 20 步、wake8、tess 13×17，单次约 0.8~1.5s。
QUICK_EVAL_ADVANCED: dict[str, Any] = {
    "revs": 1,
    "steps_per_rev": 20,
    "wake_iters": 1,
    "wake_nodes": 8,
    "n_cpu": 8,
    "tess_u": 13,
    "tess_w": 17,
    "render_movie": False,
    "make_gif": False,
}

#: 默认设计字段（与 app.models.ForwardDesignRequest 对齐）。
_DESIGN_DEFAULTS: dict[str, Any] = {
    "diameter_m": 0.4,
    "blade_count": 3,
    "pitch_m": 0.2,
    "altitude_m": 500.0,
    "rpm": 4000.0,
    "prop_type": "electric",
    "airfoil": "auto",
    "af": None,
    "cli": None,
}


# ================================================================ 小工具
def _as_dict(obj: Any) -> dict[str, Any]:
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


def _opt_float(value: Any, default: float | None = None) -> float | None:
    """可空浮点：None/空串/非数 → default。"""
    if value is None or value == "":
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _num(value: Any, default: float) -> float:
    v = _opt_float(value)
    return default if v is None else v


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _rel_err(value: float | None, target: float | None) -> float | None:
    """相对误差（0.10 = 10%）；value/target 无效时返回 None。"""
    if value is None or target is None or target <= 0:
        return None
    try:
        return abs(float(value) - float(target)) / float(target)
    except (TypeError, ValueError):
        return None


def _round(x: float, nd: int = 4) -> float:
    return round(float(x), nd)


def _is_explicit(found: dict[str, Any], key: str) -> bool:
    """found[key] 是否为显式指定的约束（支持 'explicit'、True 或显式非空数值）。"""
    if key not in found:
        return False
    mark = found.get(key)
    if mark is None or mark is False:
        return False
    if mark is True:
        return True
    if isinstance(mark, (int, float)):
        return math.isfinite(float(mark))
    text = str(mark).strip().lower()
    return text not in ("", "false", "0", "none", "inferred", "default", "auto")


# ================================================================ 启发式约束
def _heuristic_diameter(target_thrust_n: float | None) -> float:
    """按悬停盘载荷 ~600Pa 估算直径 D=sqrt(4T/(π·600))，clamp 0.2~1.2m。"""
    if not target_thrust_n or target_thrust_n <= 0:
        return 0.4
    d = math.sqrt(4.0 * float(target_thrust_n) / (math.pi * DISK_LOADING_PA))
    return float(_clamp(d, LEGACY_D_MIN_M, LEGACY_D_MAX_M))


def _heuristic_rpm(diameter_m: float, altitude_m: float) -> float:
    """按叶尖 Mach≈0.45 反算转速，clamp 1200~10000 并圆整到 100。"""
    from . import air

    atm = air.atmosphere(float(altitude_m))
    a = float(atm["sound_speed_ms"])
    R = max(float(diameter_m), 1e-6) / 2.0
    omega = TIP_MACH_TARGET * a / R
    rpm = omega * 60.0 / (2.0 * math.pi)
    rpm = _clamp(rpm, LEGACY_RPM_MIN, LEGACY_RPM_MAX)
    return float(round(rpm / 100.0) * 100)


def _heuristic_blade_count(target_thrust_n: float | None) -> int:
    """目标推力 >30N 用 4 叶，否则 3 叶（悬停小桨 3 叶效率高、大拉力需更多叶面积）。"""
    if target_thrust_n and float(target_thrust_n) > 30.0:
        return 4
    return 3


# ================================================================ 评估器
def _normalize_eval_result(result: Any) -> dict[str, Any]:
    """把评估器返回值统一成 {ok, thrust_n, power_w, fom, ct, cp, torque_nm}。"""
    if isinstance(result, dict):
        if result.get("ok") is False:
            return {"ok": False, "error": str(result.get("error") or "评估器返回失败")}
        out = {"ok": True}
        for key in ("thrust_n", "power_w", "fom", "ct", "cp", "torque_nm"):
            if key in result:
                out[key] = _opt_float(result.get(key))
        if out.get("thrust_n") is None and "T" in result:
            out["thrust_n"] = _opt_float(result.get("T"))
        if out.get("power_w") is None and "P" in result:
            out["power_w"] = _opt_float(result.get("P"))
        if out.get("thrust_n") is None or out.get("power_w") is None:
            return {"ok": False, "error": f"评估器结果缺少推力/功率: {result!r}"}
        out["raw"] = result
        return out
    if isinstance(result, (tuple, list)) and len(result) >= 2:
        t, p = _opt_float(result[0]), _opt_float(result[1])
        if t is None or p is None:
            return {"ok": False, "error": f"评估器返回无法解析: {result!r}"}
        return {"ok": True, "thrust_n": t, "power_w": p}
    return {"ok": False, "error": f"评估器返回类型不支持: {type(result).__name__}"}


def _derive(req: Any) -> dict[str, Any]:
    """派生 ISA、Beta34、叶尖速度/Mach、雷诺数等（不依赖已移除的 forward_design 模块）。"""
    from . import air

    atm = air.atmosphere(req.altitude_m)
    R = req.diameter_m / 2.0
    beta34 = math.degrees(math.atan(req.pitch_m / (2 * math.pi * 0.75 * R))) if R > 0 else 0.0
    omega = req.rpm * 2.0 * math.pi / 60.0
    tip_speed = omega * R
    area = math.pi * R * R
    tip_mach = tip_speed / atm["sound_speed_ms"]
    prop_type = str(getattr(req, "prop_type", "electric") or "electric")
    prop_type_label = "电动螺旋桨"
    c_ref = R / 6.0
    try:
        from . import prop_profiles as _pp

        prop_type = _pp.normalize_prop_type(prop_type)
        prop_type_label = _pp.PROP_TYPE_LABELS.get(prop_type, prop_type)
        prof = _pp.get_profile(prop_type)
        rs = prof["r_frac"]
        cs = prof["chord_over_r"]
        c_over_r = cs[-1]
        for i in range(1, len(rs)):
            if rs[i] >= 0.75:
                f = (0.75 - rs[i - 1]) / max(1e-9, rs[i] - rs[i - 1])
                c_over_r = cs[i - 1] + f * (cs[i] - cs[i - 1])
                break
        c_ref = max(1e-5, c_over_r * R)
    except Exception:  # noqa: BLE001
        pass
    re75 = atm["rho"] * (omega * 0.75 * R) * c_ref / atm["mu"]
    return {
        "prop_type": prop_type,
        "prop_type_label": prop_type_label,
        "airfoil": str(getattr(req, "airfoil", "auto") or "auto"),
        "radius_m": R,
        "beta34_deg": beta34,
        "omega_rad_s": omega,
        "tip_speed_ms": tip_speed,
        "tip_mach": tip_mach,
        "area_m2": area,
        "c_ref_m": c_ref,
        "reynolds_75r": re75,
        "vinf_ms": float(req.advanced.vinf_ms),
        "rho_kgm3": atm["rho"],
        "sound_speed_ms": atm["sound_speed_ms"],
        "temperature_k": atm["temperature_k"],
        "pressure_pa": atm["pressure_pa"],
        "mu": atm["mu"],
    }


def _evaluate_design(design: dict[str, Any], work_root: Path,
                     eval_index: int = 0,
                     *, advanced: dict[str, Any] | None = None) -> dict[str, Any]:
    """默认评估器：build_propeller → run_vspaero → parse_results（独立临时目录）。

    ``advanced`` 可覆盖评估参数（缺省 ``EVAL_ADVANCED`` 3 圈校核口径）。
    返回 ``{ok, thrust_n, power_w, fom, ct, cp, torque_nm, elapsed_s, ...}``；
    异常一律转成 ``{ok: False, error}``。
    """
    t0 = time.perf_counter()
    workdir: Path | None = None
    try:
        from . import openvsp_core as core
        from .models import AdvancedOptions, ForwardDesignRequest

        req_kwargs = {
            "diameter_m": float(design["diameter_m"]),
            "blade_count": int(design["blade_count"]),
            "pitch_m": float(design["pitch_m"]),
            "altitude_m": float(design["altitude_m"]) if design.get("altitude_m") is not None else 0.0,
            "rpm": float(design["rpm"]),
            "prop_type": str(design.get("prop_type") or "electric"),
            "rotor_config": str(design.get("rotor_config") or "single"),
            "coaxial_spacing_m": float(design["coaxial_spacing_m"]) if design.get("coaxial_spacing_m") is not None else 0.15,
            "airfoil": str(design.get("airfoil") or "auto"),
            "shape": dict(design.get("shape") or {}),
        }
        adv_kwargs = dict(advanced if advanced else EVAL_ADVANCED)
        vinf_v = _opt_float(design.get("vinf_ms"))
        if vinf_v is None and isinstance(design.get("advanced"), dict):
            vinf_v = _opt_float(design["advanced"].get("vinf_ms"))
        if vinf_v is not None and vinf_v >= 0.0:
            adv_kwargs["vinf_ms"] = float(vinf_v)
        af = _opt_float(design.get("af"))
        cli = _opt_float(design.get("cli"))
        if af is not None:
            adv_kwargs["af"] = af
        if cli is not None:
            adv_kwargs["cli"] = cli
        req = ForwardDesignRequest(**req_kwargs, advanced=AdvancedOptions(**adv_kwargs))
        derived = _derive(req)
        adv = req.advanced.model_dump()

        from . import air

        conditions = air.derive_conditions(
            altitude_m=req.altitude_m,
            rpm=req.rpm,
            diameter_m=req.diameter_m,
            vinf_ms=derived["vinf_ms"],
        )

        workdir = Path(work_root) / f"inverse_eval_{eval_index:02d}"
        workdir.mkdir(parents=True, exist_ok=True)
        spec = dict(req_kwargs, advanced=adv, name="inverse_design")
        shape_in = design.get("shape")
        if isinstance(shape_in, dict) and shape_in:
            spec["shape"] = dict(shape_in)   # GA/参数扫描可固定案例外形（反推路径无 shape → 行为不变）
        built = core.build_propeller(spec, str(workdir))
        geometry = dict(built.get("geometry") or {})
        base = built["base"]

        run_opts = {
            "geometry": geometry,
            "conditions": conditions,
            "altitude_m": req.altitude_m,
            "rpm": req.rpm,
            "diameter_m": req.diameter_m,
            "blade_count": req.blade_count,
            "pitch_m": req.pitch_m,
            "beta34_deg": derived["beta34_deg"],
            "vinf_ms": derived["vinf_ms"],
            "vref": max(derived["tip_speed_ms"], 1.0),
            "mref": max(derived["tip_speed_ms"], 1.0) / max(derived["sound_speed_ms"], 1e-9),
            "rec_ref": derived["reynolds_75r"],
            "advanced": adv,
        }
        run = core.run_vspaero(base, run_opts)
        if not run.get("ok"):
            return {"ok": False, "error": f"VSPAero 求解失败: {run.get('error') or run.get('returncode')}",
                    "elapsed_s": _round(time.perf_counter() - t0, 3)}
        parsed = core.parse_results(base, conditions=conditions,
                                    blade_count=int(req.blade_count), geometry=geometry)
        perf = dict(parsed.get("performance") or {})
        torque = _opt_float(perf.get("torque_nm"))
        if torque is None:
            p_w = _opt_float(perf.get("power_w"))
            omega = req.rpm * 2.0 * math.pi / 60.0
            if p_w is not None and omega > 0:
                torque = p_w / omega          # 兜底：M = P/ω
        return {
            "ok": True,
            "thrust_n": _opt_float(perf.get("thrust_n")),
            "power_w": _opt_float(perf.get("power_w")),
            "fom": _opt_float(perf.get("fom")),
            "ct": _opt_float(perf.get("ct")),
            "cp": _opt_float(perf.get("cp")),
            "torque_nm": torque,
            "beta34_deg": _round(derived["beta34_deg"], 4),
            "elapsed_s": _round(time.perf_counter() - t0, 3),
        }
    except Exception as exc:  # noqa: BLE001 - 单次评估失败不中断求解
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "elapsed_s": _round(time.perf_counter() - t0, 3)}
    finally:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)


# ================================================================ pitch 求解
def evaluate_design(design: dict[str, Any], work_root: str | Path, *,
                    quick: bool = False, eval_index: int = 0,
                    advanced: dict[str, Any] | None = None) -> dict[str, Any]:
    """公开评估接口：对单个设计做一次气动求解，返回性能（供遗传算法/参数扫描复用）。

    参数
    ----
    design : 设计字段（diameter_m/blade_count/pitch_m/rpm/altitude_m/prop_type/airfoil/af/cli）。
    work_root : 临时评估根目录（内部 ``inverse_eval_<index>`` 子目录，评估后自动清理）。
    quick : ``True`` → 快速参数（1 圈、wake8、tess 13×17，约 0.8~1.5s，适合 GA/扫描）；
            ``False`` → 校核参数（``EVAL_ADVANCED``：3 圈、wake16、tess 17×25，约 3~6s）。
    eval_index : 评估序号（用于临时目录命名）。
    advanced : 可选，覆盖部分求解器参数（revs/steps_per_rev/n_cpu/tess_u/tess_w 等）。

    返回 ``{ok, thrust_n, power_w, fom, ct, cp, torque_nm, elapsed_s}``；失败时
    ``{ok: False, error}``。实现复用 :func:`_evaluate_design`，不改变反推逻辑。
    """
    work_root_p = Path(str(work_root))
    work_root_p.mkdir(parents=True, exist_ok=True)
    adv = dict(QUICK_EVAL_ADVANCED if quick else EVAL_ADVANCED)
    if isinstance(advanced, dict):
        adv.update({k: v for k, v in advanced.items() if v is not None})
    return _evaluate_design(
        _as_dict(design), work_root_p, int(eval_index),
        advanced=adv,
    )


def _pitch_limits(diameter_m: float) -> tuple[float, float]:
    d = max(float(diameter_m), 1e-6)
    return PITCH_MIN_RATIO * d, PITCH_MAX_RATIO * d


def _update_bracket(lo: float, hi: float, pitch: float,
                    value: float | None, target: float) -> tuple[float, float]:
    """按单调增假设收紧 pitch 区间（value<target → 下界抬升）。"""
    if value is None:
        return lo, hi
    if value < target:
        lo = max(lo, pitch)
    else:
        hi = min(hi, pitch)
    return lo, hi


def _solve_pitch(
    design: dict[str, Any],
    solve_for: str,                     # "thrust_n" 或 "power_w"
    target: float,
    evaluate: Callable[[float], dict[str, Any]],
    remaining: int,
    *,
    initial_pitch: float | None = None,
) -> int:
    """对 pitch 做 secant + 区间夹逼；支持 BEMT 热启动初值，返回剩余评估预算。"""
    lo, hi = _pitch_limits(design["diameter_m"])
    used = 0
    cand: list[tuple[float, dict[str, Any]]] = []

    if initial_pitch is not None and initial_pitch > 0:
        # BEMT 热启动：先评估热启动点，若已达标则 1 次即收敛；否则按实际偏差自适应生成第 2 点
        p0 = _clamp(float(initial_pitch), lo, hi)
        res0 = evaluate(p0)
        used += 1
        cand.append((p0, res0))
        err0 = _rel_err(res0.get(solve_for), target)
        if res0.get("ok") and err0 is not None and err0 < PITCH_TOL:
            return remaining - used
        lo, hi = _update_bracket(lo, hi, p0, res0.get(solve_for), target)
        if remaining - used > 0 and res0.get("ok") and res0.get(solve_for):
            v0 = float(res0[solve_for])
            # 阻尼幂律步进（防止一次外推过猛撞上限）
            exp_est = 1.6 if solve_for == "thrust_n" else 2.2
            ratio = _clamp((target / max(v0, 1e-6)) ** (1.0 / exp_est), 0.55, 1.65)
            p1 = _clamp(p0 * ratio, lo, hi)
            if abs(p1 - p0) < 1e-5:
                p1 = _clamp(p0 * (1.18 if v0 < target else 0.82), lo, hi)
            if abs(p1 - p0) >= 1e-5:
                res1 = evaluate(p1)
                used += 1
                cand.append((p1, res1))
                err1 = _rel_err(res1.get(solve_for), target)
                if res1.get("ok") and err1 is not None and err1 < PITCH_TOL:
                    return remaining - used
                lo, hi = _update_bracket(lo, hi, p1, res1.get(solve_for), target)
    else:
        # 传统初值：0.10D 与 0.22D（兼容旧版单测契约）
        guesses = [0.10 * design["diameter_m"], 0.22 * design["diameter_m"]]
        for g in guesses:
            if remaining - used <= 0 or len(cand) >= 2:
                break
            p = _clamp(float(g), lo, hi)
            if any(abs(p - cp) < 1e-6 for cp, _ in cand):
                continue
            res = evaluate(p)
            used += 1
            cand.append((p, res))
            err = _rel_err(res.get(solve_for), target)
            if res.get("ok") and err is not None and err < PITCH_TOL:
                return remaining - used
            lo, hi = _update_bracket(lo, hi, p, res.get(solve_for), target)

    while len(cand) < MAX_PITCH_EVALS and remaining - used > 0:
        valid = [(p, r) for p, r in cand if r.get("ok") and r.get(solve_for) is not None]
        if len(valid) >= 2:
            (pa, ra), (pb, rb) = valid[-2], valid[-1]
            va, vb = float(ra[solve_for]), float(rb[solve_for])
            if va > 0 and vb > 0 and pa > 0 and pb > 0 and abs(math.log(vb / va)) > 1e-9 and abs(pb - pa) > 1e-9:
                exponent = math.log(vb / va) / math.log(pb / pa)
                if abs(exponent) > 0.25:
                    p_new = pb * (target / vb) ** (1.0 / exponent)
                elif abs(vb - va) > 1e-9:
                    p_new = pb - (vb - target) * (pb - pa) / (vb - va)
                else:
                    p_new = 0.5 * (lo + hi)
            elif abs(vb - va) > 1e-9 and abs(pb - pa) > 1e-9:
                p_new = pb - (vb - target) * (pb - pa) / (vb - va)
            else:
                p_new = 0.5 * (lo + hi)
        elif len(valid) == 1:
            p0, r0 = valid[0]
            v0 = float(r0[solve_for])
            if v0 > 0 and target > 0:
                p_new = p0 * (target / v0) ** (1.0 / 2.0)
            else:
                p_new = p0 * 1.35 if v0 < target else p0 * 0.75
        else:
            p_new = 0.5 * (lo + hi)
        # 若区间已经夹住根，防止 secant 越界并回退二分
        if hi > lo and (p_new <= lo + 1e-6 or p_new >= hi - 1e-6):
            p_new = 0.5 * (lo + hi)
        p_new = _clamp(p_new, lo, hi)
        if any(abs(p_new - p) < 1e-6 for p, _ in cand):
            p_new = _clamp(0.5 * (p_new + hi) if p_new <= 0.5 * (lo + hi) else 0.5 * (p_new + lo),
                           lo, hi)
            if any(abs(p_new - p) < 1e-6 for p, _ in cand):
                break
        res = evaluate(p_new)
        used += 1
        cand.append((p_new, res))
        err = _rel_err(res.get(solve_for), target)
        if res.get("ok") and err is not None and err < PITCH_TOL:
            break
        lo, hi = _update_bracket(lo, hi, p_new, res.get(solve_for), target)
    return remaining - used


# ================================================================ 主入口
def inverse_design(
    parsed: dict[str, Any] | None,
    options: dict[str, Any] | None = None,
    *,
    work_root: str | Path | None = None,
    evaluator: Callable[[dict[str, Any]], Any] | None = None,
    max_evals: int = 6,
    use_bemt: bool | None = None,
) -> dict[str, Any]:
    """按目标推力/功率反推螺旋桨设计（BEMT 物理热启动 + VSPAero 精修闭环）。"""
    t_start = time.perf_counter()
    warnings: list[str] = []
    parsed_d = _as_dict(parsed)
    opts_d = _as_dict(options)
    found = _as_dict(parsed_d.get("found"))
    ir = _as_dict(parsed_d.get("ir"))
    ir_c = _as_dict(ir.get("constraints"))
    max_evals = max(2, int(_num(max_evals, 6)))

    # 默认：真实 VSPAero 求解一律开启 BEMT 热启动；注入 mock evaluator 时默认沿用旧启发式以兼容单测
    if use_bemt is None:
        if "use_bemt" in opts_d:
            use_bemt = bool(opts_d["use_bemt"])
        else:
            use_bemt = evaluator is None

    def _pick(key: str, default: Any = None) -> Any:
        if key in opts_d and opts_d.get(key) is not None:
            return opts_d.get(key)
        if key in parsed_d and parsed_d.get(key) is not None:
            return parsed_d.get(key)
        return default

    # ---- 1) 目标与约束语义（区分功率上限 `le` 与精确等式 `eq`）
    target_t = _opt_float(_pick("target_thrust_n"))
    target_p = _opt_float(_pick("target_power_w"))
    power_op = str(
        opts_d.get("power_op")
        or parsed_d.get("power_op")
        or (_as_dict(ir_c.get("target_power_w")).get("op") if ir_c else "")
        or "eq"
    ).lower()
    if (target_t is None or target_t <= 0) and (target_p is None or target_p <= 0):
        return {
            "ok": False,
            "mode": "forward",
            "error": "无目标推力/功率，走正向设计",
            "targets": {"thrust_n": target_t, "power_w": target_p, "power_op": power_op},
            "warnings": warnings,
            "elapsed_s": _round(time.perf_counter() - t_start, 3),
        }
    target_t = target_t if (target_t is not None and target_t > 0) else None
    target_p = target_p if (target_p is not None and target_p > 0) else None

    # ---- 2) 基础工况与约束：前飞 / 共轴 / 外形 / 边界
    design: dict[str, Any] = dict(_DESIGN_DEFAULTS)
    design["altitude_m"] = _num(_pick("altitude_m"), 500.0)
    design["vinf_ms"] = _num(
        _pick("vinf_ms", _as_dict(parsed_d.get("advanced")).get("vinf_ms")),
        0.0,
    )
    design["rotor_config"] = str(opts_d.get("rotor_config") or parsed_d.get("rotor_config") or "single")
    design["coaxial_spacing_m"] = _num(_pick("coaxial_spacing_m"), 0.15)
    design["prop_type"] = str(opts_d.get("prop_type") or parsed_d.get("prop_type") or "electric")
    design["airfoil"] = str(opts_d.get("airfoil") or parsed_d.get("airfoil") or "auto")
    design["af"] = _opt_float(_pick("af"))
    design["cli"] = _opt_float(_pick("cli"))
    shape_in = opts_d.get("shape") or parsed_d.get("shape")
    if isinstance(shape_in, dict) and shape_in:
        design["shape"] = dict(shape_in)

    # 尊重调用方传入的求解器设置（revs/steps_per_rev/n_cpu/tess_u/tess_w/wake_*）
    eval_adv: dict[str, Any] = dict(EVAL_ADVANCED)
    for k_adv in ("revs", "steps_per_rev", "wake_iters", "wake_nodes", "n_cpu", "tess_u", "tess_w", "timeout_s"):
        if opts_d.get(k_adv) is not None:
            eval_adv[k_adv] = opts_d[k_adv]

    d_max_bound = _opt_float(opts_d.get("diameter_max_m"))
    if d_max_bound is None and isinstance(ir_c.get("diameter_m"), dict):
        d_item = ir_c["diameter_m"]
        if d_item.get("max") is not None:
            d_max_bound = _opt_float(d_item.get("max"))
        elif d_item.get("op") == "le":
            d_max_bound = _opt_float(d_item.get("value"))

    d_is_fixed = _is_explicit(found, "diameter_m") or _opt_float(opts_d.get("diameter_m")) is not None
    # 若 diameter 在 IR 中只是上限约束 (op=="le")，则不是固定值
    if isinstance(ir_c.get("diameter_m"), dict) and ir_c["diameter_m"].get("op") == "le" and _opt_float(opts_d.get("diameter_m")) is None:
        d_is_fixed = False
    b_is_fixed = _is_explicit(found, "blade_count") or _opt_float(opts_d.get("blade_count")) is not None
    rpm_is_fixed = _is_explicit(found, "rpm") or _opt_float(opts_d.get("rpm")) is not None
    if isinstance(ir_c.get("rpm"), dict) and ir_c["rpm"].get("op") == "le" and _opt_float(opts_d.get("rpm")) is None:
        rpm_is_fixed = False

    fixed: dict[str, bool] = {
        "diameter_m": d_is_fixed,
        "blade_count": b_is_fixed,
        "rpm": rpm_is_fixed,
    }
    bemt_pitch_init: float | None = None
    bemt_info: dict[str, Any] | None = None

    if use_bemt:
        from . import bemt_presizer

        bemt_c: dict[str, Any] = dict(ir_c)
        if target_t is not None:
            bemt_c["target_thrust_n"] = {"value": target_t, "op": "eq"}
        if target_p is not None:
            bemt_c["target_power_w"] = {"value": target_p, "op": power_op,
                                        "max": target_p if power_op == "le" else None}
        bemt_c["altitude_m"] = {"value": design["altitude_m"], "op": "eq"}
        bemt_c["vinf_ms"] = {"value": design["vinf_ms"], "op": "eq"}
        bemt_c["prop_type"] = {"value": design["prop_type"], "op": "eq"}
        bemt_c["rotor_config"] = {"value": design["rotor_config"], "op": "eq"}
        bemt_c["coaxial_spacing_m"] = {"value": design["coaxial_spacing_m"], "op": "eq"}
        if d_is_fixed:
            bemt_c["diameter_m"] = {"value": _num(_pick("diameter_m"), 0.4), "op": "eq"}
        elif d_max_bound is not None:
            bemt_c["diameter_m"] = {"value": d_max_bound, "op": "le", "max": d_max_bound}
        if b_is_fixed:
            bemt_c["blade_count"] = {"value": int(_num(_pick("blade_count"), 3)), "op": "eq"}
        if rpm_is_fixed:
            bemt_c["rpm"] = {"value": _num(_pick("rpm"), 4000.0), "op": "eq"}

        bemt_info = bemt_presizer.presize_propeller(bemt_c)
        bd = bemt_info["design"]
        design["diameter_m"] = float(bd["diameter_m"])
        design["blade_count"] = int(bd["blade_count"])
        design["rpm"] = float(bd["rpm"])
        bemt_pitch_init = float(bd["pitch_m"])
        for n in bemt_info.get("notes") or []:
            warnings.append(n)
    else:
        if d_is_fixed:
            design["diameter_m"] = _num(_pick("diameter_m"), 0.4)
        else:
            design["diameter_m"] = _heuristic_diameter(target_t)
            if d_max_bound is not None:
                design["diameter_m"] = min(design["diameter_m"], d_max_bound)
            warnings.append(f"未指定直径：按悬停盘载荷 {DISK_LOADING_PA:.0f}Pa 估算 "
                            f"D={design['diameter_m']:.3f}m")
        if b_is_fixed:
            design["blade_count"] = int(_num(_pick("blade_count"), 3))
        else:
            design["blade_count"] = _heuristic_blade_count(target_t)
            warnings.append(f"未指定叶数：按目标推力选用 {design['blade_count']} 叶")
        if rpm_is_fixed:
            design["rpm"] = _num(_pick("rpm"), 4000.0)
        else:
            design["rpm"] = _heuristic_rpm(design["diameter_m"], design["altitude_m"])
            warnings.append(f"未指定转速：按叶尖 Mach≈{TIP_MACH_TARGET:.2f} 反算 rpm={design['rpm']:.0f}")

    if not _is_explicit(found, "altitude_m") and _opt_float(opts_d.get("altitude_m")) is None:
        warnings.append(f"未指定海拔：沿用默认 {design['altitude_m']:.0f}m")

    # ---- 3) 评估器与临时目录
    work_root_p: Path | None = None
    created_root = False
    if evaluator is None or work_root is not None:
        if work_root is not None:
            work_root_p = Path(work_root)
        else:
            base = getattr(cfg, "RUNTIME_BASE", None) or cfg.ascii_temp_root("OpenVSP_R2_prop_runtime")
            work_root_p = Path(base) / "inverse_designs" / f"inv_{uuid.uuid4().hex[:10]}"
            created_root = True
        work_root_p.mkdir(parents=True, exist_ok=True)

    evaluations: list[dict[str, Any]] = []
    _eval_counter = {"n": 0}

    def _run_eval(pitch_m: float) -> dict[str, Any]:
        _eval_counter["n"] += 1
        design_eval = dict(design, pitch_m=float(pitch_m))
        if evaluator is not None:
            try:
                res = _normalize_eval_result(evaluator(design_eval))
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        else:
            assert work_root_p is not None
            res = _evaluate_design(design_eval, work_root_p, _eval_counter["n"], advanced=eval_adv)
        # 记录当次评估对应的完整 diameter_m，彻底杜绝跨直径评估的状态错配 Bug！
        entry = {
            "diameter_m": _round(design_eval["diameter_m"], 5),
            "pitch_m": _round(pitch_m, 5),
            "rpm": _round(design_eval["rpm"], 2),
            "blade_count": int(design_eval["blade_count"]),
            "thrust_n": _round(res["thrust_n"], 4) if res.get("thrust_n") is not None else None,
            "power_w": _round(res["power_w"], 4) if res.get("power_w") is not None else None,
            "ct": _round(res["ct"], 5) if res.get("ct") is not None else None,
            "cp": _round(res["cp"], 5) if res.get("cp") is not None else None,
            "fom": _round(res["fom"], 5) if res.get("fom") is not None else None,
            "ok": bool(res.get("ok")),
        }
        if not res.get("ok"):
            entry["error"] = res.get("error")
            warnings.append(f"第 {_eval_counter['n']} 次评估失败: {res.get('error')}")
        evaluations.append(entry)
        return res

    # ---- 4) 求解 pitch & 选最优（确保异常退出也清理 created_root）
    budget = max_evals
    try:
        if target_t is not None:
            budget = _solve_pitch(
                design, "thrust_n", target_t, _run_eval, budget,
                initial_pitch=bemt_pitch_init if use_bemt else None,
            )
            valid = [e for e in evaluations if e["ok"]]
            best_t = min(
                valid,
                key=lambda e: (lambda err: 9e9 if err is None else err)(_rel_err(e["thrust_n"], target_t)),
            ) if valid else None

            need_d_adjust = False
            p_err: float | None = None
            if target_p is not None and best_t is not None and budget > 0:
                p_ach = _opt_float(best_t["power_w"])
                if p_ach is not None and p_ach > 0:
                    if power_op == "le":
                        if p_ach > target_p * 1.02:
                            need_d_adjust = True
                            p_err = (p_ach - target_p) / target_p
                    else:
                        p_err = _rel_err(p_ach, target_p)
                        if p_err is not None and p_err > DUAL_POWER_WARN_TOL:
                            need_d_adjust = True

            if need_d_adjust and best_t is not None and p_err is not None:
                if fixed.get("diameter_m"):
                    warnings.append(
                        f"功率偏差 {p_err * 100:.0f}% > 25%，但直径由用户显式指定，未自动调整")
                else:
                    old_d = float(design["diameter_m"])
                    p_ach = float(best_t["power_w"])
                    d_hi_cap = min(D_MAX_M if use_bemt else LEGACY_D_MAX_M, d_max_bound or D_MAX_M)
                    d_lo_cap = D_MIN_M if use_bemt else LEGACY_D_MIN_M
                    # 防止调大直径导致叶尖马赫越界
                    try:
                        from . import air as _air
                        a_snd = float(_air.atmosphere(float(design["altitude_m"]))["sound_speed_ms"])
                        tm_lim = _opt_float(opts_d.get("tip_mach_max")) or 0.72
                        d_mach_cap = (tm_lim * a_snd * 60.0) / (math.pi * max(float(design["rpm"]), 1.0))
                        d_hi_cap = min(d_hi_cap, max(old_d, d_mach_cap))
                    except Exception:
                        pass
                    if use_bemt and p_ach > target_p:
                        d_new = _clamp(old_d * (p_ach / target_p) ** 0.55, d_lo_cap, d_hi_cap)
                        reason = f"功率超限 ({p_ach:.1f}W > {target_p:.1f}W)，增大直径降盘载荷"
                    elif use_bemt and (best_t["thrust_n"] or 0.0) < target_t * 0.85:
                        d_new = _clamp(old_d * (target_t / max(float(best_t["thrust_n"]), 1e-3)) ** 0.28,
                                       d_lo_cap, d_hi_cap)
                        reason = f"推力不足 ({best_t['thrust_n']:.1f}N < {target_t:.1f}N)，增大直径"
                    else:
                        d_new = _clamp(old_d * (target_p / p_ach) ** 0.2, d_lo_cap, d_hi_cap)
                        reason = f"功率偏差 {p_err * 100:.0f}% > 25%，按 D*=(P*/P)^(1/5) 调整直径"
                    if abs(d_new - old_d) > 0.005 and budget >= 1:
                        design["diameter_m"] = _round(d_new, 4)
                        warnings.append(f"{reason} {old_d:.3f}→{d_new:.3f}m 后重解桨距")
                        p_init2 = None
                        if use_bemt:
                            from . import bemt_presizer
                            p_init2, _ = bemt_presizer._solve_pitch_bemt(
                                design["diameter_m"], int(design["blade_count"]), float(design["rpm"]),
                                target_t=target_t, target_p=None,
                                altitude_m=float(design["altitude_m"]), vinf_ms=float(design["vinf_ms"]),
                                prop_type=str(design["prop_type"]), rotor_config=str(design["rotor_config"]),
                                coaxial_spacing_m=float(design["coaxial_spacing_m"]),
                            )
                        budget = _solve_pitch(design, "thrust_n", target_t, _run_eval, budget,
                                              initial_pitch=p_init2)
                    else:
                        warnings.append(
                            f"目标功率与目标推力难以同时满足（功率偏差 {p_err * 100:.0f}%），返回推力最优设计")
        else:
            assert target_p is not None
            budget = _solve_pitch(
                design, "power_w", target_p, _run_eval, budget,
                initial_pitch=bemt_pitch_init if use_bemt else None,
            )

        # ---- 5) 选最优 & 汇总（恢复 best 自身的 diameter_m，确保几何与性能严格一致！）
        valid = [e for e in evaluations if e["ok"]]
        elapsed = _round(time.perf_counter() - t_start, 3)
        if not valid:
            return {
                "ok": False,
                "mode": "inverse",
                "error": f"所有 {len(evaluations)} 次评估均失败，无法反推设计",
                "targets": {"thrust_n": target_t, "power_w": target_p, "power_op": power_op},
                "constraints": dict(design),
                "evaluations": evaluations,
                "iterations": len(evaluations),
                "elapsed_s": elapsed,
                "method": "bemt-vspaero" if use_bemt else METHOD,
                "warnings": warnings,
                "achieved_target": False,
            }

        def _power_violation(e: dict[str, Any]) -> float:
            if target_p is None or e.get("power_w") is None:
                return 0.0
            pw = float(e["power_w"])
            if power_op == "le":
                return max(0.0, (pw - target_p) / max(target_p, 1e-6))
            return abs(pw - target_p) / max(target_p, 1e-6)

        def _score_indexed(idx_e: tuple[int, dict[str, Any]]) -> tuple[float, float, int]:
            idx, e = idx_e
            t_err = _rel_err(e["thrust_n"], target_t) if target_t is not None else None
            p_err = _power_violation(e) if target_p is not None else None
            if target_t is not None:
                over_pen = (p_err * 2.0) if (power_op == "le" and p_err and p_err > 0) else 0.0
                primary = round((t_err if t_err is not None else 9e9) + over_pen, 6)
                secondary = round(
                    float(e["power_w"]) if (power_op == "le" and e.get("power_w") is not None)
                    else (p_err if p_err is not None else 9e9), 6
                )
                return (primary, secondary, -idx)
            return (round(p_err if p_err is not None else 9e9, 6), 0.0, -idx)

        _, best = min(enumerate(valid), key=_score_indexed)
        best_pitch = float(best["pitch_m"])
        design["diameter_m"] = float(best.get("diameter_m") or design["diameter_m"])
        design["pitch_m"] = best_pitch
        thrust_err = _rel_err(best["thrust_n"], target_t) if target_t is not None else None
        if target_p is not None and best.get("power_w") is not None:
            power_err = _power_violation(best)
        else:
            power_err = None
        torque_nm = None
        if best.get("power_w") is not None and design.get("rpm"):
            omega = float(design["rpm"]) * 2.0 * math.pi / 60.0
            if omega > 0:
                torque_nm = float(best["power_w"]) / omega
        if target_t is not None:
            if target_p is None:
                power_ok = True
            elif power_op == "le":
                p_val = _opt_float(best.get("power_w"))
                power_ok = p_val is not None and p_val <= target_p * 1.02
            else:
                power_ok = power_err is not None and power_err <= ACHIEVE_TOL
            achieved = (thrust_err is not None and thrust_err <= ACHIEVE_TOL) and power_ok
        else:
            achieved = power_err is not None and power_err <= ACHIEVE_TOL
        if not achieved:
            if thrust_err is not None and thrust_err > ACHIEVE_TOL:
                warnings.append(f"未完全达成目标：推力误差 {thrust_err * 100:.1f}%")
            else:
                warnings.append(f"未完全达成目标：功率误差 {(power_err or 0) * 100:.1f}%")
    finally:
        if created_root and work_root_p is not None:
            shutil.rmtree(work_root_p, ignore_errors=True)

    constraints = {
        "diameter_m": _round(design["diameter_m"], 5),
        "blade_count": int(design["blade_count"]),
        "rpm": _round(design["rpm"], 3),
        "altitude_m": _round(design["altitude_m"], 3),
        "vinf_ms": _round(design["vinf_ms"], 3),
        "rotor_config": design["rotor_config"],
        "coaxial_spacing_m": _round(design["coaxial_spacing_m"], 4),
        "prop_type": design["prop_type"],
        "airfoil": design["airfoil"],
        "af": design["af"],
        "cli": design["cli"],
        "fixed": dict(fixed),
    }
    return {
        "ok": True,
        "mode": "inverse",
        "targets": {"thrust_n": target_t, "power_w": target_p, "power_op": power_op},
        "constraints": constraints,
        "design": {
            "diameter_m": _round(design["diameter_m"], 6),
            "blade_count": int(design["blade_count"]),
            "pitch_m": _round(best_pitch, 6),
            "rpm": _round(design["rpm"], 3),
            "altitude_m": _round(design["altitude_m"], 3),
            "vinf_ms": _round(design["vinf_ms"], 3),
            "rotor_config": design["rotor_config"],
            "coaxial_spacing_m": _round(design["coaxial_spacing_m"], 4),
            "prop_type": design["prop_type"],
            "airfoil": design["airfoil"],
            "af": design["af"],
            "cli": design["cli"],
            **({"shape": dict(design["shape"])} if design.get("shape") else {}),
        },
        "final": {
            "thrust_n": _round(best["thrust_n"], 4) if best["thrust_n"] is not None else None,
            "power_w": _round(best["power_w"], 4) if best["power_w"] is not None else None,
            "fom": best.get("fom"),
            "ct": best.get("ct"),
            "cp": best.get("cp"),
            "torque_nm": _round(torque_nm, 5) if torque_nm is not None else None,
        },
        "errors": {
            "thrust_pct": _round(thrust_err * 100.0, 3) if thrust_err is not None else None,
            "power_pct": _round(power_err * 100.0, 3) if power_err is not None else None,
        },
        "evaluations": evaluations,
        "pareto_candidates": (bemt_info or {}).get("pareto_candidates") or [],
        "iterations": len(evaluations),
        "elapsed_s": elapsed,
        "method": "bemt-vspaero" if use_bemt else METHOD,
        "warnings": warnings,
        "achieved_target": bool(achieved),
        "max_evals": max_evals,
        "evaluator": "injected" if evaluator is not None else "openvsp-vspaero",
    }


__all__ = [
    "DISK_LOADING_PA",
    "TIP_MACH_TARGET",
    "EVAL_ADVANCED",
    "QUICK_EVAL_ADVANCED",
    "evaluate_design",
    "inverse_design",
]
