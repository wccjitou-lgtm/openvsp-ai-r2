# -*- coding: utf-8 -*-
"""小型 PARSEC 参数化 + 遗传算法翼型优化（以 XFOIL 为评估器）。

目标（最大化）：``w_ld * LD_design + w_clmax * CL_max - w_cm * |CM_design|``，
厚度约束 ``target_thickness ± 0.02``。规模受限（pop<=8/gen<=4），
超时或评估失败回退基线并给 warning，不崩溃；XFOIL 不可用时返回 ok=False。
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
from .num_utils import bounded_least_squares as least_squares

from . import airfoil_core, airfoil_xfoil
from .airfoil_core import Airfoil

#: PARSEC-10 参数范围（与经典范围一致）
LB = np.array([0.15, 0.005, -2.50, -30.0, 0.15, -0.22, 0.02, -5.0, -0.005, -0.025])
UB = np.array([0.75, 0.220, -0.02, 5.0, 0.75, 0.06, 2.50, 30.0, 0.025, 0.005])
PARAM_NAMES = ["xup", "yup", "yxxup", "alphaup",
               "xlo", "ylo", "yxxlo", "alphalo", "yteu", "ytel"]

DEFAULT_WEIGHTS = {"w_ld": 6.0, "w_clmax": 3.0, "w_cm": 1.0}
DEFAULT_POP = 6
DEFAULT_GEN = 2
MAX_POP = 8
MAX_GEN = 4
DEFAULT_TIMEOUT_S = 75.0


@dataclass
class ParsecParams:
    xup: float = 0.30
    yup: float = 0.06
    yxxup: float = -0.35
    alphaup: float = -8.0
    xlo: float = 0.30
    ylo: float = -0.06
    yxxlo: float = 0.35
    alphalo: float = 8.0
    yteu: float = 0.005
    ytel: float = -0.005

    def to_vector(self) -> np.ndarray:
        return np.array([self.xup, self.yup, self.yxxup, self.alphaup,
                         self.xlo, self.ylo, self.yxxlo, self.alphalo,
                         self.yteu, self.ytel], dtype=float)

    @staticmethod
    def from_vector(v: Any) -> "ParsecParams":
        return ParsecParams(*[float(x) for x in np.asarray(v, float)])

    def as_dict(self) -> dict[str, float]:
        return {k: round(float(v), 6) for k, v in zip(PARAM_NAMES, self.to_vector())}


def _solve_surface_coeffs(X: float, Y: float, Yxx: float, yte: float,
                          alpha_deg: float) -> np.ndarray:
    X = float(np.clip(X, 0.02, 0.98))
    t = math.radians(alpha_deg)
    M = np.array([
        [math.sqrt(X), X, X ** 2, X ** 3, X ** 4],
        [0.5 / math.sqrt(X), 1.0, 2 * X, 3 * X ** 2, 4 * X ** 3],
        [-0.25 / X ** 1.5, 0.0, 2.0, 6 * X, 12 * X ** 2],
        [1.0, 1.0, 1.0, 1.0, 1.0],
        [0.5, 1.0, 2.0, 3.0, 4.0],
    ])
    b = np.array([Y, 0.0, Yxx, yte, math.tan(t)])
    try:
        return np.linalg.solve(M, b)
    except np.linalg.LinAlgError:
        return np.full(5, np.nan)


def _eval_surface(a: np.ndarray, xq: np.ndarray) -> np.ndarray:
    x = xq[None, :]
    A = np.vstack([np.sqrt(x), x, x ** 2, x ** 3, x ** 4])
    return a @ A


def _cosine_x(n_pts: int) -> np.ndarray:
    return 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, max(20, int(n_pts))))


def parsec_geometry(p: ParsecParams, n_pts: int = 121) -> Airfoil:
    """由 PARSEC 参数生成 Selig 顺序闭合翼型。"""
    xq = _cosine_x(n_pts)
    au = _solve_surface_coeffs(p.xup, p.yup, p.yxxup, p.yteu, p.alphaup)
    al = _solve_surface_coeffs(p.xlo, p.ylo, p.yxxlo, p.ytel, p.alphalo)
    if np.any(~np.isfinite(au)) or np.any(~np.isfinite(al)):
        raise ValueError("PARSEC 参数退化")
    yu, yl = _eval_surface(au, xq), _eval_surface(al, xq)
    x_loop = np.concatenate([xq[::-1], xq[1:]])
    y_loop = np.concatenate([yu[::-1], yl[1:]])
    return Airfoil(x_loop, y_loop, name="PARSEC")


def parsec_r_le(p: ParsecParams) -> float:
    au = _solve_surface_coeffs(p.xup, p.yup, p.yxxup, p.yteu, p.alphaup)
    al = _solve_surface_coeffs(p.xlo, p.ylo, p.yxxlo, p.ytel, p.alphalo)
    if not np.isfinite(au).all() or not np.isfinite(al).all():
        return 0.0
    # y(x) = a0*sqrt(x) + ... 的前缘曲率半径 R = a0^2 / 2，上下均值 = (au0^2 + al0^2) / 4
    return float(0.25 * (au[0] ** 2 + al[0] ** 2))


def fit_parsec(af: Airfoil, max_nfev: int = 300) -> tuple[ParsecParams, Airfoil, float]:
    """最小二乘拟合翼型为 PARSEC 参数，返回 (参数, 重构翼型, RMS)。"""
    xq, yu_t, yl_t = af.surface_interp(121)
    props = af.props
    xt = float(np.clip(props.max_thickness_x, 0.1, 0.7))
    xt_i = int(np.clip(round(xt * 120), 0, 120))
    y_up_pk = float(yu_t[xt_i]) if 0 < xt_i < 120 else 0.05
    y_lo_pk = float(yl_t[xt_i]) if 0 < xt_i < 120 else -0.05
    alpha_up = float(np.degrees(np.arctan2(yu_t[-1] - yu_t[-2], xq[-1] - xq[-2])))
    alpha_lo = float(np.degrees(np.arctan2(yl_t[-1] - yl_t[-2], xq[-1] - xq[-2])))
    p0 = ParsecParams(xup=xt, yup=y_up_pk, yxxup=-0.35, alphaup=alpha_up,
                      xlo=xt, ylo=y_lo_pk, yxxlo=0.35, alphalo=alpha_lo,
                      yteu=float(yu_t[-1]), ytel=float(yl_t[-1]))
    x0 = np.clip(p0.to_vector(), LB, UB)

    def residual(v):
        p = ParsecParams.from_vector(v)
        try:
            au = _solve_surface_coeffs(p.xup, p.yup, p.yxxup, p.yteu, p.alphaup)
            al = _solve_surface_coeffs(p.xlo, p.ylo, p.yxxlo, p.ytel, p.alphalo)
            if np.any(~np.isfinite(au)) or np.any(~np.isfinite(al)):
                return np.full(2 * len(xq), 1.0)
            ru = _eval_surface(au, xq) - yu_t
            rl = _eval_surface(al, xq) - yl_t
            w = 1.0 / (1.0 + 3.0 * np.exp(-30.0 * xq))
            return np.concatenate([ru * w, rl * w])
        except Exception:  # noqa: BLE001
            return np.full(2 * len(xq), 1.0)

    sol = least_squares(residual, x0, bounds=(LB, UB), max_nfev=max_nfev)
    p = ParsecParams.from_vector(sol.x)
    au = _solve_surface_coeffs(p.xup, p.yup, p.yxxup, p.yteu, p.alphaup)
    al = _solve_surface_coeffs(p.xlo, p.ylo, p.yxxlo, p.ytel, p.alphalo)
    rms = float(np.sqrt(np.mean(np.concatenate(
        [_eval_surface(au, xq) - yu_t, _eval_surface(al, xq) - yl_t]) ** 2)))
    return p, parsec_geometry(p, 141), rms


# --------------------------------------------------------------------- 工具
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


def _num(value: Any, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float(default)
    return v if math.isfinite(v) else float(default)


def _coerce_airfoil(obj: Any) -> Airfoil:
    if isinstance(obj, Airfoil):
        return obj
    if isinstance(obj, (list, tuple)):
        return airfoil_core.from_coords(obj)
    if isinstance(obj, dict):
        if obj.get("dat") or obj.get("text"):
            return airfoil_core.parse_dat_text(str(obj.get("dat") or obj.get("text")),
                                               name=str(obj.get("name") or "airfoil"))
        coords = obj.get("coords") or obj.get("points")
        if isinstance(coords, list) and len(coords) >= 10:
            arr = np.asarray(coords, float)
            return Airfoil(arr[:, 0], arr[:, 1], name=str(obj.get("name") or "airfoil"))
        if obj.get("name"):
            return airfoil_core.load_library_airfoil(str(obj["name"]))
    if isinstance(obj, str):
        return airfoil_core.load_library_airfoil(obj)
    raise TypeError("无法识别的翼型输入（需要 Airfoil / dat 文本 / name）")


def _fitness(metrics: dict[str, Any], weights: dict[str, float],
             expected_alpha: float | None = None) -> float:
    if metrics.get("design_point_available") is False:
        return -1.0e6
    ld = metrics.get("ld_design")
    cm = metrics.get("cm_design")
    if ld is None or cm is None:
        return -1.0e6
    d_eff = metrics.get("design_alpha_effective")
    if expected_alpha is not None and d_eff is not None and abs(float(d_eff) - float(expected_alpha)) > 1e-3:
        return -1.0e6
    return (weights["w_ld"] * _num(ld, 0.0)
            + weights["w_clmax"] * _num(metrics.get("cl_max"), 0.0)
            - weights["w_cm"] * abs(_num(cm, 0.0)))


def _baseline_output(af: Airfoil, metrics: dict[str, Any],
                     warnings: list[str], elapsed_ms: float,
                     weights: dict[str, float] | None = None) -> dict[str, Any]:
    w = weights or DEFAULT_WEIGHTS
    return {
        "ok": True,
        "best": {"coords": af.to_points(), "selig": af.to_selig_text(),
                 "props": af.properties(), "metrics": dict(metrics or {}),
                 "fitness": round(_fitness(metrics or {}, w), 6),
                 "source": "baseline_fallback"},
        "baseline": {"coords": af.to_points(), "props": af.properties(),
                     "metrics": dict(metrics or {})},
        "history": [], "evaluations": 0, "xfoil_evaluations": 0,
        "elapsed_ms": round(elapsed_ms, 2), "warnings": warnings,
    }


def optimize_airfoil(airfoil: Any, conditions: Any = None,
                     options: Any = None) -> dict[str, Any]:
    """PARSEC + 小型 GA 翼型优化（XFOIL 评估）。

    Args:
        airfoil: Airfoil / {"dat"|"text"} / {"coords"} / 库名（str）。
        conditions: AirfoilConditions 或 dict（Reynolds/Mach/Ncrit/迎角范围/设计迎角）。
        options: dict，支持 population_size(≤8)、generations(≤4)、target_thickness、
            thickness_tol(默认0.02)、w_ld/w_clmax/w_cm、seed、timeout_s、search_range。

    Returns:
        ``{ok, best:{coords,props,metrics,fitness,params}, baseline, history,
        evaluations, elapsed_ms, warnings, conditions, options}``。
    """
    t0 = time.perf_counter()
    warnings: list[str] = []
    # 兼容直接传 AirfoilOptimizeRequest.model_dump() 的调用方式：
    # {name, coords, conditions, population_size, generations, seed, w_*, target_thickness}
    request_raw = _as_dict(airfoil) if not isinstance(airfoil, Airfoil) else {}
    if conditions is None and request_raw.get("conditions") is not None:
        conditions = request_raw.get("conditions")
    if options is None and request_raw:
        opt_keys = ("population_size", "generations", "seed", "target_thickness",
                    "thickness_tol", "w_ld", "w_clmax", "w_cm", "timeout_s",
                    "eval_timeout_s", "search_range")
        options = {k: request_raw[k] for k in opt_keys if k in request_raw}
    opts = dict(options or {}) if isinstance(options, dict) else {}
    pop = max(2, min(MAX_POP, int(_num(opts.get("population_size"), DEFAULT_POP))))
    gens = max(1, min(MAX_GEN, int(_num(opts.get("generations"), DEFAULT_GEN))))
    seed = int(_num(opts.get("seed"), random.randint(0, 999999)))
    rng = random.Random(seed)
    weights = {k: max(0.0, _num(opts.get(k), v)) for k, v in DEFAULT_WEIGHTS.items()}
    timeout_s = max(5.0, min(600.0, _num(opts.get("timeout_s"), DEFAULT_TIMEOUT_S)))
    search_range = max(0.10, min(0.80, _num(opts.get("search_range"), 0.40)))

    status = airfoil_xfoil.status()
    if not status.get("ok"):
        return {"ok": False, "best": {}, "baseline": {}, "history": [],
                "evaluations": 0, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "warnings": [f"XFOIL 不可用: {status.get('message')}"],
                "conditions": airfoil_xfoil.normalize_conditions(conditions),
                "status": status}
    try:
        base_af = _coerce_airfoil(airfoil)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "best": {}, "baseline": {}, "history": [],
                "evaluations": 0, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "warnings": [f"翼型输入无效: {exc}"],
                "conditions": airfoil_xfoil.normalize_conditions(conditions),
                "status": status}
    cond = airfoil_xfoil.normalize_conditions(conditions)
    base_props = base_af.properties()
    target_thickness = _num(opts.get("target_thickness"), base_props["max_thickness"])
    target_thickness = float(np.clip(target_thickness, 0.04, 0.30))
    tol = max(0.005, min(0.05, _num(opts.get("thickness_tol"), 0.02)))
    per_eval_timeout = max(4.0, min(20.0, _num(opts.get("eval_timeout_s"), 6.0)))

    # 基线评估（必须成功）
    base_res = airfoil_xfoil.analyze_airfoil(base_af, cond, timeout_s=per_eval_timeout)
    if not base_res.get("ok"):
        return {"ok": False, "best": {}, "baseline": {},
                "history": [],
                "evaluations": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "warnings": ["基线翼型 XFOIL 评估失败: " +
                             "; ".join(base_res.get("warnings") or [])],
                "conditions": cond, "status": status}
    base_metrics = dict(base_res.get("metrics") or {})
    base_cond = dict(base_res.get("conditions") or cond)
    base_fitness = _fitness(base_metrics, weights, expected_alpha=cond["design_alpha"])

    # PARSEC 拟合基线
    try:
        base_params, _, fit_rms = fit_parsec(base_af, max_nfev=260)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"PARSEC 拟合失败，回退基线: {exc}")
        out = _baseline_output(base_af, base_metrics, warnings,
                               (time.perf_counter() - t0) * 1000.0)
        out["baseline"] = {"coords": base_af.to_points(), "props": base_props,
                           "metrics": base_metrics, "fitness": round(base_fitness, 6)}
        return out
    center = base_params.to_vector()
    width = search_range * np.abs(center) + 0.25 * (UB - LB) * 0.15 + 0.01
    lb = np.maximum(LB, center - width)
    ub = np.minimum(UB, center + width)
    for i in range(len(lb)):
        if ub[i] <= lb[i]:
            ub[i] = min(UB[i], lb[i] + 1e-4)

    eval_cache: dict[tuple, dict[str, Any]] = {}
    evaluations = 0
    xfoil_evals = 0
    history: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    stopped = False

    def vector_key(v: np.ndarray) -> tuple:
        return tuple(round(float(x), 5) for x in v)

    def evaluate(vec: np.ndarray) -> dict[str, Any] | None:
        nonlocal evaluations, xfoil_evals, best, stopped
        key = vector_key(vec)
        if key in eval_cache:
            return eval_cache[key]
        if time.perf_counter() - t0 > timeout_s:
            stopped = True
            return None
        evaluations += 1
        p_vec = ParsecParams.from_vector(vec)
        if p_vec.yteu < p_vec.ytel:
            rec = {"ok": False, "reason": "te_crossover", "thickness": 0.0,
                   "fitness": -1.0e9, "metrics": {}}
            eval_cache[key] = rec
            return rec
        try:
            af = parsec_geometry(p_vec, 141)
        except Exception:  # noqa: BLE001
            eval_cache[key] = {"ok": False, "reason": "几何生成失败", "fitness": -1.0e9}
            return eval_cache[key]
        props = af.properties()
        thick = float(props["max_thickness"])
        if abs(thick - target_thickness) > tol:
            rec = {"ok": False, "reason": "thickness", "thickness": thick,
                   "fitness": -1.0e9 - abs(thick - target_thickness) * 1.0e6}
            eval_cache[key] = rec
            return rec
        # 几何预筛：明显病态的 PARSEC 外形不送入 XFOIL（避免求解超时拖慢 GA）
        camber = float(props["max_camber"])
        le_r = float(props["le_radius"])
        if abs(camber) > 0.16 or le_r > 0.12 or le_r < 0.002 \
                or not (0.05 <= props["max_thickness_x"] <= 0.92):
            rec = {"ok": False, "reason": "geometry", "thickness": thick,
                   "fitness": -1.0e9, "metrics": {}}
            eval_cache[key] = rec
            return rec
        res = airfoil_xfoil.analyze_airfoil(af, base_cond, timeout_s=per_eval_timeout)
        if not res.get("ok"):
            rec = {"ok": False, "reason": "xfoil", "thickness": thick,
                   "fitness": -1.0e9, "metrics": {}}
            eval_cache[key] = rec
            return rec
        xfoil_evals += 1
        metrics = dict(res.get("metrics") or {})
        rec = {"ok": True, "airfoil": af, "props": props, "metrics": metrics,
               "conditions": dict(res.get("conditions") or base_cond),
               "thickness": thick, "fitness": _fitness(metrics, weights, expected_alpha=cond["design_alpha"]),
               "params": p_vec.as_dict()}
        eval_cache[key] = rec
        if best is None or rec["fitness"] > best["fitness"]:
            best = rec
        return rec

    def random_vector() -> np.ndarray:
        return np.asarray([rng.uniform(lb[i], ub[i]) for i in range(len(lb))])

    def clamp(vec: np.ndarray) -> np.ndarray:
        return np.minimum(np.maximum(vec, lb), ub)

    # 初代：基线参数 + 随机个体 + 少量定向扰动
    population = [clamp(center)]
    tries = 0
    while len(population) < pop and tries < pop * 8:
        tries += 1
        population.append(random_vector())
    for i in range(1, len(population)):
        evaluate(population[i])
    # 基线 PARSEC 重构也评估（保证解不劣于基线形态）
    evaluate(population[0])
    history.append({
        "gen": 0,
        "best_fitness": round(float(best["fitness"]), 6) if best else None,
        "best_thickness": round(float(best["thickness"]), 5) if best else None,
        "best_metrics": dict(best["metrics"]) if best else {},
        "evaluations": evaluations,
    })

    def tournament() -> np.ndarray:
        k = min(3, len(population))
        idxs = rng.sample(range(len(population)), k)
        scored = []
        for i in idxs:
            rec = eval_cache.get(vector_key(population[i]))
            fit = rec.get("fitness", -1.0e9) if isinstance(rec, dict) else -1.0e9
            scored.append((fit, i))
        return population[max(scored)[1]]

    for gen in range(1, gens + 1):
        if stopped or time.perf_counter() - t0 > timeout_s:
            warnings.append(f"优化超时（>{timeout_s:.0f}s），返回当前最优")
            stopped = True
            break
        scored_pop = []
        for vec in population:
            rec = evaluate(vec)
            fit = rec.get("fitness", -1.0e9) if isinstance(rec, dict) else -1.0e9
            scored_pop.append((fit, vec))
        scored_pop.sort(key=lambda x: -x[0])
        new_pop = [scored_pop[0][1], scored_pop[min(1, len(scored_pop) - 1)][1]]
        while len(new_pop) < pop:
            p1, p2 = tournament(), tournament()
            alpha = rng.random()
            child = clamp(alpha * p1 + (1 - alpha) * p2)
            for i in range(len(child)):
                if rng.random() < 0.35:
                    child[i] = clamp_vec_val(child[i] + rng.gauss(0, 0.12 * (ub[i] - lb[i])),
                                             lb[i], ub[i])
            new_pop.append(child)
        population = new_pop
        # 评估本代全部新子代（前 2 个精英已在缓存中）
        for vec in population[2:]:
            if evaluate(vec) is None:
                break
        history.append({
            "gen": gen,
            "best_fitness": round(float(best["fitness"]), 6) if best else None,
            "best_thickness": round(float(best["thickness"]), 5) if best else None,
            "best_metrics": dict(best["metrics"]) if best else {},
            "evaluations": evaluations,
        })

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if best is None or (base_metrics and float(best["fitness"]) < float(base_fitness)):
        if best is None:
            warnings.append("GA 未找到满足厚度约束且 XFOIL 评估成功的设计，回退基线")
        else:
            warnings.append(
                f"GA 候选最优适应度 ({best['fitness']:.4f}) 未超过基准翼型 ({base_fitness:.4f})，保留基准翼型"
            )
        out = _baseline_output(base_af, base_metrics, warnings, elapsed_ms, weights=weights)
        out["baseline"] = {"coords": base_af.to_points(), "props": base_props,
                           "metrics": base_metrics,
                           "fitness": round(base_fitness, 6)}
        out["history"] = history
        out["evaluations"] = evaluations
        out["xfoil_evaluations"] = xfoil_evals
        out["conditions"] = base_cond
        out["stopped_by_timeout"] = bool(stopped)
        out["options"] = {"population_size": pop, "generations": gens,
                          "seed": seed, "target_thickness": round(target_thickness, 5),
                          "thickness_tol": round(tol, 5), "weights": weights,
                          "timeout_s": timeout_s, "search_range": search_range}
        return out
    best_af = best["airfoil"]
    return {
        "ok": True,
        "best": {
            "coords": best_af.to_points(),
            "selig": best_af.to_selig_text(),
            "props": dict(best["props"]),
            "metrics": dict(best["metrics"]),
            "fitness": round(float(best["fitness"]), 6),
            "params": dict(best["params"]),
            "source": "parsec_ga",
        },
        "baseline": {"coords": base_af.to_points(), "props": base_props,
                     "metrics": base_metrics, "fitness": round(base_fitness, 6),
                     "params": base_params.as_dict(), "fit_rms": round(float(fit_rms), 6)},
        "history": history,
        "evaluations": evaluations,
        "xfoil_evaluations": xfoil_evals,
        "elapsed_ms": round(elapsed_ms, 2),
        "warnings": warnings,
        "conditions": cond,
        "options": {"population_size": pop, "generations": gens, "seed": seed,
                    "target_thickness": round(target_thickness, 5),
                    "thickness_tol": round(tol, 5), "weights": weights,
                    "timeout_s": timeout_s, "search_range": search_range},
        "improvement": {
            "fitness_delta": round(float(best["fitness"] - base_fitness), 5),
            "ld_pct": (
                _pct(best["metrics"].get("ld_design"), base_metrics.get("ld_design"))
                if (best["metrics"].get("design_point_available", True) is not False
                    and base_metrics.get("design_point_available", True) is not False
                    and best["metrics"].get("design_alpha_effective") == base_metrics.get("design_alpha_effective"))
                else None
            ),
            "clmax_pct": _pct(best["metrics"].get("cl_max"),
                              base_metrics.get("cl_max")),
        },
        "stopped_by_timeout": bool(stopped),
    }


def clamp_vec_val(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _pct(new: Any, old: Any) -> float | None:
    try:
        new, old = float(new), float(old)
    except (TypeError, ValueError):
        return None
    if abs(old) < 1e-12:
        return None
    return round((new - old) / old * 100.0, 3)


def optimize(airfoil: Any, conditions: Any = None, options: Any = None) -> dict[str, Any]:
    """`optimize_airfoil` 的简写别名。"""
    return optimize_airfoil(airfoil, conditions, options)


__all__ = [
    "LB", "UB", "PARAM_NAMES", "optimize",
    "ParsecParams", "parsec_geometry", "parsec_r_le", "fit_parsec",
    "optimize_airfoil",
]
