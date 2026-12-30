"""遗传算法优化核心（T46）：对既有螺旋桨设计做 D/B/pitch/rpm 四变量进化优化。

用户需求：把正向设计 / AI 自动设计生成的案例（或上传案例）导入后，用遗传算法在
目标性能（功率/推力/FOM）上做优化。本模块只优化**几何/工况四变量**
``diameter_m / blade_count / pitch_m / rpm``（MVP：不优化翼型与外形滑块，其余字段沿用
base 案例），适应度由 VSPAero 黑盒评估（或注入评估器，单测用）。

目标（fitness 越小越好）::

    min_power_at_thrust : P + 1e4·max(0, |T-T*| - tol_T·T*)
    max_thrust_at_power : -T + 1e4·max(0, P-P*)
    max_fom             : -FOM + 1e4·max(0, 0.9·T_base - T)

评估复用 :func:`app.inverse_design.evaluate_design`：quick=True 快速口径（1 圈/tess 13×17，
约 0.8~1.5s/次，GA 内部使用）；最终 best 用 quick=False 校核口径（3 圈/tess 17×25）。

支持：
* 锦标赛选择 + 算术/均匀交叉 + 高斯变异 + 精英保留；
* 已评估基因组缓存（按四舍五入 key 去重），``max_evals`` 硬上限；
* 基线可由 ``options.baseline_performance`` 直接给，否则先评估 base 一次；
* ``check_cancel``（或 ``options.job.check_cancel``）取消；
* ``progress(stage, fraction)`` / ``log(level, msg)`` 回调（与自动设计一致）。
"""
from __future__ import annotations

import inspect
import math
import random
import time
from pathlib import Path
from typing import Any, Callable

#: 默认 GA 设置（可被 options 覆盖）。
DEFAULT_SETTINGS: dict[str, Any] = {
    "population_size": 8,
    "generations": 4,
    "max_evals": 40,
    "tournament_size": 3,
    "elite_count": 2,
    "mutation_sigma": 0.12,
    "seed": 42,
}

#: 基因组字段（MVP 只优化这四个变量）。
GENOME_FIELDS: tuple[str, ...] = ("diameter_m", "blade_count", "pitch_m", "rpm")

#: 全局合理范围（与 app.models.ForwardDesignRequest 字段约束一致）。
LIMITS: dict[str, tuple[float, float]] = {
    "diameter_m": (0.08, 3.0),
    "blade_count": (2, 12),
    "pitch_m": (0.02, 1.5),
    "rpm": (300.0, 25000.0),
}

#: 缺省搜索范围相对 base 的缩放（直径/桨距 ±35%，转速 ±30%，叶数 ±1）。
DEFAULT_REL_PADDING: dict[str, float] = {
    "diameter_m": 0.35,
    "pitch_m": 0.35,
    "rpm": 0.30,
}

VALID_OBJECTIVES: tuple[str, ...] = (
    "min_power_at_thrust",
    "max_thrust_at_power",
    "max_fom",
)

METHOD = "genetic-algorithm"
_OBJ_LABELS = {
    "min_power_at_thrust": "目标推力下最小功率",
    "max_thrust_at_power": "目标功率下最大推力",
    "max_fom": "最大 FOM（推力不低于基线 90%）",
}
_PENALTY = 1.0e4


# ================================================================ 工具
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


def _fnum(value: Any, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _opt_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    v = _fnum(value, float("nan"))
    return v if math.isfinite(v) else None


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _log(log: Callable[..., Any] | None, level: str, msg: str) -> None:
    """兼容日志回调：``log(msg)``、``log(message, level)`` 或 ``log(level, msg)``。"""
    if log is None:
        return
    names: list[str] = []
    try:
        names = [p.lower() for p in inspect.signature(log).parameters]
    except Exception:  # noqa: BLE001
        names = []
    try:
        if len(names) == 1:
            log(msg)
            return
        first = names[0] if names else ""
        if first in ("level", "lvl", "severity"):
            log(level, msg)
        else:
            log(msg, level)
        return
    except TypeError:
        pass
    except Exception:  # noqa: BLE001
        return
    for call in (lambda: log(msg), lambda: log(level, msg), lambda: log(msg, level)):
        try:
            call()
            return
        except Exception:  # noqa: BLE001
            continue


def _progress(progress: Callable[..., Any] | None, stage: str, fraction: float,
              message: str = "") -> None:
    """兼容进度回调：``progress(fraction, message)``（优化编排）或 ``progress(stage, fraction)``。"""
    if progress is None:
        return
    fraction = _clamp(float(fraction), 0.0, 1.0)
    names: list[str] = []
    try:
        names = [p.lower() for p in inspect.signature(progress).parameters]
    except Exception:  # noqa: BLE001
        names = []
    first = names[0] if names else ""
    if first in ("fraction", "frac", "progress", "ratio", "value"):
        attempts = (lambda: progress(fraction, message),
                    lambda: progress(fraction))
    elif first in ("stage",):
        attempts = (lambda: progress(stage, fraction),
                    lambda: progress(fraction, message),
                    lambda: progress(fraction))
    else:
        attempts = (lambda: progress(fraction, message),
                    lambda: progress(stage, fraction),
                    lambda: progress(fraction))
    for call in attempts:
        try:
            call()
            return
        except TypeError:
            continue
        except Exception:  # noqa: BLE001
            return


def _call_cancel(check_cancel: Any) -> bool:
    if check_cancel is None:
        return False
    try:
        return bool(check_cancel())
    except Exception:  # noqa: BLE001
        return False


def _resolve_cancel_cb(check_cancel: Any, options: dict[str, Any]) -> Any:
    if callable(check_cancel):
        return check_cancel
    opt_cb = options.get("check_cancel")
    if callable(opt_cb):
        return opt_cb
    job = options.get("job")
    fn = getattr(job, "check_cancel", None) if job is not None else None
    return fn if callable(fn) else None


# ================================================================ 基因组
def _genome_key(genome: dict[str, Any]) -> str:
    return (f"D{float(genome['diameter_m']):.4f}|B{int(genome['blade_count'])}|"
            f"P{float(genome['pitch_m']):.5f}|R{int(round(float(genome['rpm'])))}")


def _clamp_genome(genome: dict[str, Any],
                  bounds: dict[str, list[float]]) -> dict[str, Any]:
    d_lo, d_hi = bounds["diameter_m"]
    b_lo, b_hi = bounds["blade_count"]
    p_lo, p_hi = bounds["pitch_m"]
    r_lo, r_hi = bounds["rpm"]
    return {
        "diameter_m": round(_clamp(float(genome["diameter_m"]), d_lo, d_hi), 4),
        "blade_count": int(round(_clamp(float(genome["blade_count"]), b_lo, b_hi))),
        "pitch_m": round(_clamp(float(genome["pitch_m"]), p_lo, p_hi), 5),
        "rpm": int(round(_clamp(float(genome["rpm"]), r_lo, r_hi) / 10.0) * 10),
    }


def _genome_from_base(base: dict[str, Any],
                      bounds: dict[str, list[float]]) -> dict[str, Any]:
    raw = {
        "diameter_m": _fnum(base.get("diameter_m"), 0.4),
        "blade_count": _fnum(base.get("blade_count"), 3),
        "pitch_m": _fnum(base.get("pitch_m"), 0.2),
        "rpm": _fnum(base.get("rpm"), 4000.0),
    }
    return _clamp_genome(raw, bounds)


def _design_from_genome(base: dict[str, Any],
                        genome: dict[str, Any]) -> dict[str, Any]:
    """base 案例固定字段 + 基因组四变量 → 完整设计（供评估器）。"""
    design = dict(base)
    design.update({
        "diameter_m": float(genome["diameter_m"]),
        "blade_count": int(genome["blade_count"]),
        "pitch_m": float(genome["pitch_m"]),
        "rpm": float(genome["rpm"]),
    })
    design.setdefault("altitude_m", 500.0)
    design.setdefault("prop_type", "electric")
    design.setdefault("airfoil", "auto")
    # 沿用案例 advanced 中的 AF/CLi（GA 不优化它们，但评估需与案例一致）
    adv = _as_dict(base.get("advanced"))
    if design.get("af") is None and adv.get("af") is not None:
        design["af"] = adv.get("af")
    if design.get("cli") is None and adv.get("cli") is not None:
        design["cli"] = adv.get("cli")
    return design


def _random_genome(bounds: dict[str, list[float]],
                   rng: random.Random) -> dict[str, Any]:
    d_lo, d_hi = bounds["diameter_m"]
    b_lo, b_hi = bounds["blade_count"]
    p_lo, p_hi = bounds["pitch_m"]
    r_lo, r_hi = bounds["rpm"]
    return _clamp_genome({
        "diameter_m": rng.uniform(d_lo, d_hi),
        "blade_count": rng.randint(int(math.ceil(b_lo)), int(math.floor(b_hi))),
        "pitch_m": rng.uniform(p_lo, p_hi),
        "rpm": rng.uniform(r_lo, r_hi),
    }, bounds)


def _resolve_bounds(base: dict[str, Any], user_bounds: Any,
                    warnings: list[str]) -> dict[str, list[float]]:
    """生成/校验搜索范围（缺省 base±35%/±1 叶，clamp 到全局范围）。"""
    d_base = _fnum(base.get("diameter_m"), 0.4)
    b_base = _fnum(base.get("blade_count"), 3.0)
    p_base = _fnum(base.get("pitch_m"), 0.2)
    r_base = _fnum(base.get("rpm"), 4000.0)
    bounds: dict[str, list[float]] = {
        "diameter_m": [d_base * (1 - DEFAULT_REL_PADDING["diameter_m"]),
                       d_base * (1 + DEFAULT_REL_PADDING["diameter_m"])],
        "blade_count": [b_base - 1, b_base + 1],
        "pitch_m": [p_base * (1 - DEFAULT_REL_PADDING["pitch_m"]),
                    p_base * (1 + DEFAULT_REL_PADDING["pitch_m"])],
        "rpm": [r_base * (1 - DEFAULT_REL_PADDING["rpm"]),
                r_base * (1 + DEFAULT_REL_PADDING["rpm"])],
    }
    ub = _as_dict(user_bounds)
    for key, (g_lo, g_hi) in LIMITS.items():
        if key in ub and isinstance(ub[key], (list, tuple)) and len(ub[key]) >= 2:
            lo = _fnum(ub[key][0], bounds[key][0])
            hi = _fnum(ub[key][1], bounds[key][1])
            if lo > hi:
                lo, hi = hi, lo
                warnings.append(f"bounds[{key}] 下界大于上界，已自动交换")
            bounds[key] = [lo, hi]
    # clamp 全局范围（允许 lo == hi 的固定变量边界）
    for key, (g_lo, g_hi) in LIMITS.items():
        lo = _clamp(float(bounds[key][0]), g_lo, g_hi)
        hi = _clamp(float(bounds[key][1]), g_lo, g_hi)
        if key == "blade_count":
            lo = int(round(lo))
            hi = int(round(hi))
            if hi < lo:
                lo, hi = hi, lo
            bounds[key] = [float(lo), float(hi)]
        else:
            if hi < lo:
                lo, hi = hi, lo
            bounds[key] = [lo, hi]
    return bounds


# ================================================================ 适应度
def _fitness(objective: str, pred: dict[str, Any],
             target_t: float | None, target_p: float | None,
             tol_t: float, tol_p: float, baseline_t: float) -> float:
    """适应度（越小越好）；无效/失败预测返回 inf。"""
    t = _opt_float(pred.get("thrust_n"))
    p = _opt_float(pred.get("power_w"))
    if t is None or p is None:
        return float("inf")
    if objective == "min_power_at_thrust":
        allowed = tol_t * float(target_t or 0.0)
        return p + _PENALTY * max(0.0, abs(t - float(target_t or 0.0)) - allowed)
    if objective == "max_thrust_at_power":
        return -t + _PENALTY * max(0.0, p - float(target_p or 0.0))
    fom = _opt_float(pred.get("fom"))
    if fom is None:
        fom = 0.0
    return -fom + _PENALTY * max(0.0, 0.9 * float(baseline_t) - t)


# ================================================================ 评估调用
def _invoke_evaluator(evaluator: Callable[..., Any] | None,
                      design: dict[str, Any], work_root: Path, *,
                      quick: bool, eval_index: int,
                      advanced: dict[str, Any] | None = None) -> dict[str, Any]:
    """调用注入评估器或默认评估器，统一结果结构（不抛异常）。"""
    from .inverse_design import _normalize_eval_result, evaluate_design

    if evaluator is None:
        try:
            return _normalize_eval_result(
                evaluate_design(design, work_root, quick=quick,
                                eval_index=eval_index, advanced=advanced))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    # 注入评估器：优先带 quick/eval_index，再退回单参数调用
    try:
        raw = evaluator(design, quick=quick, eval_index=eval_index)
    except TypeError as exc:
        last_exc = exc
        try:
            raw = evaluator(design)
        except Exception as exc2:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc2).__name__}: {exc2}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        return _normalize_eval_result(raw)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ================================================================ 主入口
def optimize_design(base: dict[str, Any], options: dict[str, Any] | None = None, *,
                    work_root: str | Path,
                    evaluator: Callable[..., Any] | None = None,
                    progress: Callable[..., Any] | None = None,
                    log: Callable[..., Any] | None = None,
                    check_cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """遗传算法优化一个既有螺旋桨设计（D/B/pitch/rpm 四变量）。

    参数
    ----
    base : 案例/设计字段（diameter_m/blade_count/pitch_m/rpm/altitude_m/prop_type/airfoil/
        advanced/shape…；作为固定背景与缺省基线）。
    options : GA 设置与目标（见任务契约；objective/target_*/bounds/baseline_performance…）。
    work_root : 快速评估临时根目录（每次评估独立子目录，自动清理）。
    evaluator : 可注入评估器 ``evaluator(design, quick=..., eval_index=...) -> dict|tuple``
        （单测用；默认走 :func:`app.inverse_design.evaluate_design`）。
    progress / log : 进度/日志回调（自动设计同款）。
    check_cancel : 取消回调（每代前检查；也可由 options.check_cancel / options.job 提供）。

    返回 ``{ok, objective, targets, bounds, base:{design,baseline},
    settings, generations:[{gen,best_fitness,mean_fitness,best_design,best_prediction}],
    best:{design,prediction,full_prediction}, improvement:{power_pct,thrust_pct,fom_pct},
    evaluations, elapsed_s, method, warnings, eval_times}``。
    """
    t_start = time.perf_counter()
    warnings: list[str] = []
    eval_times: list[float] = []
    base_d = _as_dict(base)
    opts = _as_dict(options)
    work_root_p = Path(str(work_root))
    work_root_p.mkdir(parents=True, exist_ok=True)
    cancel_cb = _resolve_cancel_cb(check_cancel, opts)

    # ---- 1) 目标
    objective = str(opts.get("objective") or "").strip()
    if not objective:
        if _opt_float(opts.get("target_thrust_n")) or _opt_float(base_d.get("target_thrust_n")):
            objective = "min_power_at_thrust"
        elif _opt_float(opts.get("target_power_w")) or _opt_float(base_d.get("target_power_w")):
            objective = "max_thrust_at_power"
        else:
            objective = "max_fom"
    if objective not in VALID_OBJECTIVES:
        return {"ok": False, "error": f"未知优化目标: {objective!r}（可选 {list(VALID_OBJECTIVES)}）",
                "method": METHOD, "warnings": warnings,
                "elapsed_s": round(time.perf_counter() - t_start, 3)}
    target_t = (_opt_float(opts.get("target_thrust_n"))
                or _opt_float(base_d.get("target_thrust_n")))
    target_p = (_opt_float(opts.get("target_power_w"))
                or _opt_float(base_d.get("target_power_w")))
    if objective == "min_power_at_thrust" and (target_t is None or target_t <= 0):
        return {"ok": False, "error": "目标 min_power_at_thrust 需要 target_thrust_n > 0",
                "method": METHOD, "objective": objective, "warnings": warnings,
                "elapsed_s": round(time.perf_counter() - t_start, 3)}
    if objective == "max_thrust_at_power" and (target_p is None or target_p <= 0):
        return {"ok": False, "error": "目标 max_thrust_at_power 需要 target_power_w > 0",
                "method": METHOD, "objective": objective, "warnings": warnings,
                "elapsed_s": round(time.perf_counter() - t_start, 3)}
    tol_t = max(0.0, _fnum(opts.get("thrust_tolerance"), 0.08))
    tol_p = max(0.0, _fnum(opts.get("power_tolerance"), 0.02))

    # ---- 2) 设置与范围
    settings = dict(DEFAULT_SETTINGS)
    for key in DEFAULT_SETTINGS:
        if key in opts and opts[key] is not None:
            settings[key] = opts[key]
    pop_size = max(2, int(_fnum(settings.get("population_size"), 8)))
    generations_n = max(1, int(_fnum(settings.get("generations"), 4)))
    max_evals = max(1, int(_fnum(settings.get("max_evals"), 40)))
    tourney = max(2, int(_fnum(settings.get("tournament_size"), 3)))
    elite_count = max(0, min(pop_size - 1, int(_fnum(settings.get("elite_count"), 2))))
    sigma = max(0.0, _fnum(settings.get("mutation_sigma"), 0.12))
    seed = int(_fnum(settings.get("seed"), 42))
    rng = random.Random(seed)
    bounds = _resolve_bounds(base_d, opts.get("bounds"), warnings)

    # ---- 3) 评估器（缓存 + 预算）
    cache: dict[str, dict[str, Any]] = {}
    failures = 0
    state = {"evals": 0}

    # 尊重调用方传入的评估求解器配置（eval_revs / eval_steps_per_rev / n_cpu 等）
    eval_adv_override: dict[str, Any] = {}
    if opts.get("eval_revs") is not None:
        eval_adv_override["revs"] = max(1, int(_fnum(opts["eval_revs"], 1)))
    if opts.get("eval_steps_per_rev") is not None:
        eval_adv_override["steps_per_rev"] = max(4, int(_fnum(opts["eval_steps_per_rev"], 16)))
    if opts.get("n_cpu") is not None:
        eval_adv_override["n_cpu"] = max(1, min(64, int(_fnum(opts["n_cpu"], 4))))
    for k_opt in ("tess_u", "tess_w", "wake_iters", "wake_nodes"):
        if opts.get(k_opt) is not None:
            eval_adv_override[k_opt] = int(_fnum(opts[k_opt], 16))
    full_adv_override: dict[str, Any] = {}
    if opts.get("n_cpu") is not None:
        full_adv_override["n_cpu"] = eval_adv_override["n_cpu"]

    def _evaluate(genome: dict[str, Any], quick: bool = True) -> dict[str, Any] | None:
        nonlocal failures
        key = _genome_key(genome)
        if key in cache:
            return cache[key]
        if state["evals"] >= max_evals:
            return None
        state["evals"] += 1
        design = _design_from_genome(base_d, genome)
        t0 = time.perf_counter()
        res = _invoke_evaluator(
            evaluator, design, work_root_p,
            quick=quick, eval_index=state["evals"],
            advanced=(eval_adv_override or None) if quick else (full_adv_override or None),
        )
        eval_times.append(round(time.perf_counter() - t0, 3))
        if not res.get("ok"):
            failures += 1
        cache[key] = res
        return res

    def _eval_full(genome: dict[str, Any]) -> dict[str, Any] | None:
        """最终校核（quick=False；不占 GA 预算，单独记录 eval_times）。"""
        design = _design_from_genome(base_d, genome)
        t0 = time.perf_counter()
        res = _invoke_evaluator(
            evaluator, design, work_root_p,
            quick=False, eval_index=state["evals"] + 1,
            advanced=(full_adv_override or None),
        )
        eval_times.append(round(time.perf_counter() - t0, 3))
        return res if res.get("ok") else None

    def _fitness_of(genome: dict[str, Any], pred: dict[str, Any],
                    baseline_t: float) -> float:
        return _fitness(objective, pred, target_t, target_p, tol_t, tol_p, baseline_t)

    # ---- 4) 基线
    base_genome = _genome_from_base(base_d, bounds)
    provided_base = _as_dict(opts.get("baseline_performance"))
    baseline: dict[str, Any]
    baseline_t: float
    if all(_opt_float(provided_base.get(k)) is not None
           for k in ("thrust_n", "power_w")):
        baseline = {
            "thrust_n": _opt_float(provided_base.get("thrust_n")),
            "power_w": _opt_float(provided_base.get("power_w")),
            "fom": _opt_float(provided_base.get("fom")),
            "source": "provided",
        }
        if baseline.get("fom") is None:
            warnings.append("baseline_performance 缺少 fom，max_fom 目标将按 0 处理")
        baseline_t = float(baseline.get("thrust_n") or 0.0)
    else:
        _log(log, "info", "[GA] 评估基线设计…")
        base_res = _evaluate(base_genome, quick=True)
        if not base_res or not base_res.get("ok"):
            return {"ok": False,
                    "error": f"基线评估失败: {(base_res or {}).get('error') or '无结果'}",
                    "method": METHOD, "objective": objective,
                    "warnings": warnings,
                    "elapsed_s": round(time.perf_counter() - t_start, 3)}
        baseline = {
            "thrust_n": _opt_float(base_res.get("thrust_n")),
            "power_w": _opt_float(base_res.get("power_w")),
            "fom": _opt_float(base_res.get("fom")),
            "source": "evaluated",
        }
        baseline_t = float(baseline.get("thrust_n") or 0.0)
    if objective == "max_fom" and baseline_t <= 0:
        warnings.append("基线推力无效（<=0），max_fom 约束退化")
    # ---- 快速评估相对完整校核的缩放（仅当外部提供完整基线时）
    quick_scale = {"thrust": 1.0, "power": 1.0, "fom": 1.0}
    if all(_opt_float(provided_base.get(k)) is not None for k in ("thrust_n", "power_w")):
        _log(log, "info", "[GA] 评估基线快速口径用于校准…")
        base_quick = _evaluate(base_genome, quick=True)
        if base_quick and base_quick.get("ok"):
            qt = _opt_float(base_quick.get("thrust_n"))
            qp = _opt_float(base_quick.get("power_w"))
            qf = _opt_float(base_quick.get("fom"))
            ft = _opt_float(baseline.get("thrust_n"))
            fp = _opt_float(baseline.get("power_w"))
            ff = _opt_float(baseline.get("fom"))
            if qt and ft and (ft * qt > 0):
                quick_scale["thrust"] = _clamp(ft / qt, 0.5, 2.0)
            if qp and fp and (fp * qp > 0):
                quick_scale["power"] = _clamp(fp / qp, 0.5, 2.0)
            if qf and ff and (ff * qf > 0):
                quick_scale["fom"] = _clamp(ff / qf, 0.5, 2.0)
            warnings.append(
                "快速评估已按基线完整校核缩放：T×%.3f、P×%.3f（GA 排序用，最终仍做完整校核）"
                % (quick_scale["thrust"], quick_scale["power"]))
        else:
            warnings.append("基线快速评估失败，GA 排序使用未校准快速口径")

    def _calibrate(res: dict[str, Any] | None) -> dict[str, Any] | None:
        if not res or not res.get("ok"):
            return res
        out = dict(res)
        for key, scale_key in (("thrust_n", "thrust"), ("power_w", "power"),
                               ("fom", "fom"), ("torque_nm", "power")):
            val = _opt_float(out.get(key))
            if val is not None and quick_scale[scale_key] != 1.0:
                out[key] = val * quick_scale[scale_key]
        out["calibrated"] = True
        return out

    # ---- 5) 初代
    population: list[dict[str, Any]] = [base_genome]
    seen = {_genome_key(base_genome)}
    while len(population) < pop_size:
        g = _random_genome(bounds, rng)
        k = _genome_key(g)
        if k in seen:
            continue
        seen.add(k)
        population.append(g)
    scored: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    best_overall: tuple[float, dict[str, Any], dict[str, Any]] | None = None

    def _add_scored(genome: dict[str, Any], res: dict[str, Any] | None,
                    target: list[tuple[float, dict[str, Any], dict[str, Any]]] | None = None) -> None:
        nonlocal best_overall
        if not res or not res.get("ok"):
            return
        res = _calibrate(res)
        fit = _fitness_of(genome, res, baseline_t)
        if math.isfinite(fit):
            entry = (fit, genome, res)
            (scored if target is None else target).append(entry)
            if best_overall is None or fit < best_overall[0]:
                best_overall = entry

    _progress(progress, "optimize", 0.0, "开始评估基线/初代种群…")
    for g in population:
        res = _evaluate(g, quick=True)
        if res is None:
            break
        _add_scored(g, res)
    if not scored or best_overall is None:
        return {"ok": False, "error": "所有设计评估均失败，无法优化",
                "method": METHOD, "objective": objective,
                "warnings": warnings, "evaluations": state["evals"],
                "elapsed_s": round(time.perf_counter() - t_start, 3)}

    generations_records: list[dict[str, Any]] = []

    def _record(gen_idx: int) -> None:
        nonlocal best_overall
        scored.sort(key=lambda x: x[0])
        if scored and (best_overall is None or scored[0][0] < best_overall[0]):
            best_overall = scored[0]
        assert best_overall is not None
        best_fit, best_g, best_res = best_overall
        mean_fit = sum(x[0] for x in scored) / len(scored) if scored else best_fit
        generations_records.append({
            "gen": gen_idx,
            "best_fitness": round(float(best_fit), 6),
            "mean_fitness": round(float(mean_fit), 6),
            "best_design": _design_from_genome(base_d, best_g),
            # scored 中 best_res 在 _add_scored 时已完成 _calibrate，禁止二次叠加缩放
            "best_prediction": _public_pred(best_res),
            "evaluated": state["evals"],
        })

    _record(0)

    # ---- 6) 进化
    def _tournament() -> tuple[float, dict[str, Any], dict[str, Any]]:
        k = min(tourney, len(scored))
        return min(rng.sample(scored, k), key=lambda x: x[0])

    def _crossover(p1: dict[str, Any], p2: dict[str, Any]) -> dict[str, Any]:
        alpha = rng.random()
        child = {
            "diameter_m": alpha * p1["diameter_m"] + (1 - alpha) * p2["diameter_m"],
            "pitch_m": alpha * p1["pitch_m"] + (1 - alpha) * p2["pitch_m"],
            "rpm": alpha * p1["rpm"] + (1 - alpha) * p2["rpm"],
            "blade_count": p1["blade_count"] if rng.random() < 0.5 else p2["blade_count"],
        }
        return _clamp_genome(child, bounds)

    def _mutate(genome: dict[str, Any]) -> dict[str, Any]:
        g = dict(genome)
        if sigma <= 0 or rng.random() > 0.9:
            return _clamp_genome(g, bounds)
        for key in ("diameter_m", "pitch_m", "rpm"):
            lo, hi = bounds[key]
            if rng.random() < 0.8:
                g[key] = g[key] + rng.gauss(0.0, sigma * (hi - lo))
        b_lo, b_hi = bounds["blade_count"]
        if rng.random() < 0.5:
            g["blade_count"] = g["blade_count"] + rng.choice([-1, 0, 1])
        g["blade_count"] = int(_clamp(g["blade_count"], b_lo, b_hi))
        return _clamp_genome(g, bounds)

    for gen_idx in range(1, generations_n + 1):
        if _call_cancel(cancel_cb):
            warnings.append(f"优化在第 {gen_idx} 代被取消，返回当前最优设计")
            break
        if state["evals"] >= max_evals:
            warnings.append(f"评估次数用尽（max_evals={max_evals}），提前结束")
            break
        _progress(progress, "optimize", gen_idx / (generations_n + 1), f"第 {gen_idx} 代搜索…")
        scored.sort(key=lambda x: x[0])
        elites = scored[:elite_count]
        next_scored: list[tuple[float, dict[str, Any], dict[str, Any]]] = list(elites)
        new_population: list[dict[str, Any]] = [x[1] for x in elites]
        new_keys = {_genome_key(g) for g in new_population}
        attempts = 0
        while len(new_population) < pop_size and attempts < pop_size * 6:
            attempts += 1
            if state["evals"] >= max_evals:
                break
            _, p1, _ = _tournament()
            _, p2, _ = _tournament()
            child = _mutate(_crossover(p1, p2))
            key = _genome_key(child)
            if key in new_keys:
                continue
            res = _evaluate(child, quick=True)
            if res is None:
                break
            new_keys.add(key)
            new_population.append(child)
            _add_scored(child, res, target=next_scored)
        if next_scored:
            scored = sorted(next_scored, key=lambda x: x[0])[:pop_size]
        if not scored:
            break
        _record(gen_idx)
        if len(new_population) < 2:
            warnings.append("种群收缩过度，提前结束")
            break
        _log(log, "info",
             f"[GA] 第 {gen_idx} 代: best={generations_records[-1]['best_fitness']:.4f} "
             f"evals={state['evals']}")

    if not scored:
        return {"ok": False, "error": "所有设计评估均失败，无法优化",
                "method": METHOD, "objective": objective,
                "warnings": warnings, "evaluations": state["evals"],
                "elapsed_s": round(time.perf_counter() - t_start, 3)}

    # ---- 6b) 若未出现显著改进且预算有余：随机重启补充探索（P1）
    baseline_pred = {
        "thrust_n": baseline.get("thrust_n"),
        "power_w": baseline.get("power_w"),
        "fom": baseline.get("fom"),
    }
    baseline_fitness = _fitness_of(base_genome, baseline_pred, baseline_t)

    def _meaningful(best_fit: float, base_fit: float) -> bool:
        if not (math.isfinite(best_fit) and math.isfinite(base_fit)):
            return False
        return best_fit < base_fit - 0.01 * max(abs(base_fit), 1e-6)

    restarts = 0
    while (restarts < 2 and best_overall is not None and not _meaningful(best_overall[0], baseline_fitness)
           and state["evals"] < max_evals):
        if _call_cancel(cancel_cb):
            warnings.append("随机重启前任务被取消，返回当前最优设计")
            break
        restarts += 1
        _progress(progress, "optimize",
                  min(0.99, (generations_n + restarts) / (generations_n + 1)),
                  f"未显著改进，随机重启第 {restarts} 次…")
        _log(log, "info", f"[GA] 未显著改进，随机重启第 {restarts} 次（剩余预算 {max_evals - state['evals']}）")
        restart_scored: list[tuple[float, dict[str, Any], dict[str, Any]]] = [best_overall]
        restart_pop: list[dict[str, Any]] = [best_overall[1]]
        restart_seen = {_genome_key(best_overall[1])}
        while len(restart_pop) < pop_size and state["evals"] < max_evals:
            g = _random_genome(bounds, rng)
            k = _genome_key(g)
            if k in restart_seen:
                continue
            restart_seen.add(k)
            res = _evaluate(g, quick=True)
            if res is None:
                break
            restart_pop.append(g)
            _add_scored(g, res, target=restart_scored)
        if len(restart_pop) > 1:
            scored = sorted(restart_scored, key=lambda x: x[0])[:pop_size]
            _record(generations_n + restarts)
            _log(log, "info",
                 f"[GA] 重启 {restarts}: best={generations_records[-1]['best_fitness']:.4f} "
                 f"evals={state['evals']}")
        else:
            break

    assert best_overall is not None
    improved = _meaningful(best_overall[0], baseline_fitness)
    if not improved:
        warnings.append("GA 未找到相对基线显著改进的设计；建议增大种群/代数或放宽变量范围后重试")

    # ---- 7) 选最优 + 最终校核
    best_fit_final, best_genome, best_pred = best_overall
    best_design = _design_from_genome(base_d, best_genome)
    if "render_movie" in opts:
        best_design["render_movie"] = bool(opts.get("render_movie"))
    _log(log, "info", "[GA] 对最优设计做完整校核（quick=False）…")
    full_pred = _eval_full(best_genome)
    if full_pred is None:
        warnings.append("最优设计完整校核失败，改用快速评估结果")
    final_pred = full_pred or best_pred
    final_t = _opt_float(final_pred.get("thrust_n"))
    final_p = _opt_float(final_pred.get("power_w"))
    final_fom = _opt_float(final_pred.get("fom"))

    # ---- 8) 改进量与约束提示
    base_t = baseline_t
    base_p = _opt_float(baseline.get("power_w"))
    base_fom = _opt_float(baseline.get("fom"))
    improvement = {
        "power_pct": round((base_p - final_p) / base_p * 100.0, 3)
        if (base_p and final_p is not None and base_p > 0) else None,
        "thrust_pct": round((final_t - base_t) / base_t * 100.0, 3)
        if (base_t > 0 and final_t is not None) else None,
        "fom_pct": round((final_fom - base_fom) / base_fom * 100.0, 3)
        if (base_fom and final_fom is not None and base_fom > 0) else None,
    }
    if failures:
        warnings.append(f"{failures} 次设计评估失败（已跳过，不影响最优解选取）")
    if objective == "min_power_at_thrust" and final_t is not None and target_t:
        if abs(final_t - target_t) > tol_t * target_t:
            warnings.append(
                f"最优解推力 {final_t:.2f}N 未落入目标 {target_t:.2f}N 的 "
                f"±{tol_t * 100:.0f}% 容差（功率仍为当前最优）")
    elif objective == "max_thrust_at_power" and final_p is not None and target_p:
        if final_p > target_p * (1.0 + tol_p):
            warnings.append(
                f"最优解功率 {final_p:.1f}W 超过目标 {target_p:.1f}W 的 "
                f"+{tol_p * 100:.0f}% 容差（推力仍为当前最优）")
    elif objective == "max_fom" and final_t is not None and base_t > 0:
        if final_t < 0.9 * base_t:
            warnings.append(f"最优解推力 {final_t:.2f}N 低于基线 90%（{0.9 * base_t:.2f}N）")
    if all(v is None or v <= 0 for v in (improvement.get("power_pct"),
                                         improvement.get("thrust_pct"),
                                         improvement.get("fom_pct"))):
        warnings.append("未找到相对基线显著改进的设计（可能已接近约束边界）")

    _progress(progress, "optimize", 1.0, "优化完成")
    elapsed = round(time.perf_counter() - t_start, 3)
    _log(log, "info", f"[GA] 完成: 目标={objective} best_fitness={best_fit_final:.4f} "
                      f"评估={state['evals']} 次 耗时={elapsed}s")
    return {
        "ok": True,
        "objective": objective,
        "objective_label": _OBJ_LABELS.get(objective, objective),
        "targets": {"thrust_n": target_t, "power_w": target_p,
                    "thrust_tolerance": tol_t, "power_tolerance": tol_p},
        "bounds": bounds,
        "base": {
            "design": _design_from_genome(base_d, base_genome),
            "baseline": baseline,
        },
        "settings": {
            "population_size": pop_size,
            "generations": generations_n,
            "max_evals": max_evals,
            "tournament_size": tourney,
            "elite_count": elite_count,
            "mutation_sigma": sigma,
            "seed": seed,
        },
        "generations": generations_records,
        "best": {
            "design": best_design,
            # best_pred 已在 _add_scored 中经 _calibrate 标定，禁止再次缩放导致 quick_scale^2 失真
            "prediction": _public_pred(best_pred),
            "quick_prediction": _public_pred(best_pred),
            "full_prediction": _public_pred(full_pred) if full_pred else None,
            "fitness": round(float(best_fit_final), 6),
        },
        "improvement": improvement,
        "improved": bool(improved),
        "baseline_fitness": round(float(baseline_fitness), 6) if math.isfinite(baseline_fitness) else None,
        "restarts": restarts,
        "evaluations": state["evals"],
        "eval_times": eval_times,
        "elapsed_s": elapsed,
        "method": METHOD,
        "warnings": warnings,
    }


def _public_pred(pred: dict[str, Any] | None) -> dict[str, Any] | None:
    """评估结果对外精简结构。"""
    if not pred:
        return None
    return {
        "ok": bool(pred.get("ok")),
        "thrust_n": _opt_float(pred.get("thrust_n")),
        "power_w": _opt_float(pred.get("power_w")),
        "fom": _opt_float(pred.get("fom")),
        "ct": _opt_float(pred.get("ct")),
        "cp": _opt_float(pred.get("cp")),
        "torque_nm": _opt_float(pred.get("torque_nm")),
    }


__all__ = [
    "DEFAULT_SETTINGS",
    "GENOME_FIELDS",
    "LIMITS",
    "VALID_OBJECTIVES",
    "optimize_design",
]
