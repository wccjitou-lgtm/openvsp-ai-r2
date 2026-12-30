# -*- coding: utf-8 -*-
"""OpenVSP-R2 螺旋桨 AI 设计、目标反推与遗传算法优化主控引擎。

支持：
1. 自然语言解析（直径/叶数/桨距/转速/海拔/前飞速度/三类桨型/17+ 翼型/共轴双桨/14 项外形调形/目标推力与功率）；
2. 正向建模（OpenVSP 原生 PROP PCHIP 曲线 + ReadFileAirfoil）与 VSPAERO 非定常求解（纯 ASCII 临时目录，彻底避开中文路径失效）；
3. 目标推力/功率反推（BEMT 热启动 + VSPAERO 割线闭环）；
4. 遗传算法优化（可由 GUI 的“遗传算法优化”按钮或自然语言触发）；
5. 若用户附带了整机 `.vsp3` 参考案例，可将优化完成的螺旋桨直接挂载到飞机机头或机尾并输出组合 `.vsp3`。
"""
from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

try:
    from ..vsp_bridge import VSP_API_LOCK
except Exception:
    VSP_API_LOCK = threading.RLock()

from ..studio_support import StudioLLMError
from . import airfoils as prop_airfoils
from . import bemt_presizer, config as cfg, genetic_optimizer, nl_parser, openvsp_core
from .inverse_design import ACHIEVE_TOL, EVAL_ADVANCED, inverse_design as run_inverse_design
from .models import AdvancedOptions, ForwardDesignRequest, ShapeOptions
from .prop_report import generate_propeller_figures, generate_propeller_report


def _safe_float(val: Any, default: float) -> float:
    if isinstance(val, bool):
        return default
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_int(val: Any, default: int) -> int:
    return int(round(_safe_float(val, default)))


def _sanitize_json(obj: Any) -> Any:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    return obj


def _extend_unique(target: list[str], items: Any) -> None:
    if not items:
        return
    for it in items:
        s = str(it)
        if s and s not in target:
            target.append(s)


def _find_attachment_by_ext(config: Any, exts: tuple[str, ...]) -> Path | None:
    for item in list(getattr(config, "attachments", None) or []):
        p = Path(str(item))
        if p.is_file() and p.suffix.lower() in exts:
            return p
    for key in ("case_model", "seed_model", "parent_model"):
        val = getattr(config, key, None)
        if val:
            p = Path(str(val))
            if p.is_file() and p.suffix.lower() in exts:
                return p
    return None


def _ir_to_flat(nl_res: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """把 parse_propeller_nl 返回的 Constraint IR 提取为扁平参数字典与 found 字典。"""
    constraints = dict(nl_res.get("constraints") or {})
    flat: dict[str, Any] = {}
    found: dict[str, Any] = {}
    for k, item in constraints.items():
        if isinstance(item, dict):
            val = item.get("value")
            if val is not None:
                flat[k] = val
                if item.get("source") in ("explicit", "llm"):
                    found[k] = val
        elif item is not None:
            flat[k] = item
            found[k] = item
    shape = dict(nl_res.get("shape") or {})
    if shape:
        flat["shape"] = shape
    return flat, found


_SPEC_KEYS = ("diameter_m", "blade_count", "pitch_m", "rpm", "altitude_m", "prop_type",
              "rotor_config", "coaxial_spacing_m", "airfoil")


def _parent_spec(parent: dict[str, Any]) -> dict[str, Any]:
    try:
        raw = parent["metrics"]["propeller"]["spec"]
        spec = {k: raw[k] for k in _SPEC_KEYS if k in raw}
        for key in ("diameter_m", "blade_count", "pitch_m", "rpm"):
            if not nl_parser._finite_number(spec[key]) or spec[key] <= 0:
                raise ValueError
        for key, cls in (("shape", ShapeOptions), ("advanced", AdvancedOptions)):
            values = raw.get(key) or {}
            spec[key] = {k: v for k, v in values.items() if k in cls.__dataclass_fields__}
        if "vinf_ms" in raw:
            spec["advanced"].setdefault("vinf_ms", raw["vinf_ms"])
        return ForwardDesignRequest(**spec, name=raw.get("name", "")).model_dump()
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        raise ValueError("上一轮螺旋桨结果缺少有效的几何与工况基线。") from None


def _spec_changes(previous: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    def fields(s: dict[str, Any]) -> dict[str, Any]:
        return {**{k: s[k] for k in _SPEC_KEYS}, **s["advanced"],
                **{f"shape.{k}": v for k, v in s["shape"].items()}}

    before = fields(previous)
    return {k: {"before": before[k], "after": v} for k, v in fields(spec).items() if before[k] != v}


def _apply_candidate(spec: dict[str, Any], candidate: dict[str, Any], ir: dict[str, Any],
                     reasons: list[str]) -> None:
    # 反推只固定部分参数，GA 也可能移动显式工作点；最终复算仍以用户约束为准。
    blocked = []
    for key in (*_SPEC_KEYS, "vinf_ms"):
        value = candidate.get(key)
        if value is None:
            continue
        dest = spec["advanced"] if key == "vinf_ms" else spec
        item = ir["constraints"].get(key)
        if item and item.get("source") == "explicit":
            op = item["op"]
            if op == "eq":
                if value != dest[key] and not (nl_parser._finite_number(value)
                                               and math.isclose(value, dest[key], abs_tol=1e-6)):
                    blocked.append(key)
                continue
            lo = item.get("min", item["value"] if op == "ge" else -math.inf)
            hi = item.get("max", item["value"] if op == "le" else math.inf)
            if not lo <= value <= hi:
                blocked.append(key)
                continue
        dest[key] = value
    for key, value in (candidate.get("shape") or {}).items():
        if key in spec["shape"] and key not in ir.get("shape", {}):
            spec["shape"][key] = value
    if blocked:
        reasons.append(f"候选方案与显式约束冲突，已保留指定值并复算：{', '.join(blocked)}")


def _copy_model(source: Path, destination: Path) -> str | None:
    if not source.is_file() or not source.stat().st_size:
        return None
    shutil.copy2(source, destination)
    return str(destination) if destination.is_file() else None


def _target_checks(flat: dict[str, Any], constraints: dict[str, Any], performance: dict[str, Any],
                   solver_ok: bool, ga: dict[str, Any] | None) -> tuple[dict[str, Any], str]:
    checks = {}
    notes = []
    for key, label, unit in (("thrust_n", "推力", "N"), ("power_w", "功率", "W")):
        field = f"target_{key}"
        target = flat.get(field)
        if target is None:
            continue
        item = constraints.get(field, {})
        op = item.get("op", "eq")
        if key == "power_w" and ga and ga.get("objective") == "max_thrust_at_power":
            op = "le"
        tol = 0.02 if key == "power_w" and op == "le" else ACHIEVE_TOL
        if ga:
            tol = (ga.get("targets") or {}).get("thrust_tolerance" if key == "thrust_n" else "power_tolerance", tol)
        actual = performance.get(key)
        delta = None
        met = None
        if nl_parser._finite_number(actual) and nl_parser._finite_number(target) and target > 0:
            delta = (actual - target) / target
            if solver_ok:
                if op == "range":
                    met = item["min"] <= actual <= item["max"]
                    tol = 0.0
                elif op == "le":
                    met = actual <= target * (1 + tol)
                elif op == "ge":
                    met = actual >= target * (1 - tol)
                else:
                    met = abs(actual - target) <= target * tol
        checks[key] = {"target": target, "op": op, "actual": actual, "met": met,
                       "deviation_pct": delta * 100 if delta is not None else None, "tolerance_pct": tol * 100}
        sign = {"eq": "=", "le": "≤", "ge": "≥", "range": "区间中值"}.get(op, "=")
        deviation = f"{delta:+.2%}" if delta is not None else "无法计算"
        status = "无法判定" if met is None else ("达标" if met else "未达标")
        notes.append(f"{label}目标{sign}{target:g} {unit}，偏差{deviation}，容差{tol:.1%}，{status}。")
    return checks, "".join(notes)


def _result_status(model: str | None, performance: dict[str, Any], *, fwd: dict[str, Any] | None = None,
                   reasons: list[str], animation_ok: bool = True) -> dict[str, Any]:
    valid = all(nl_parser._finite_number(performance.get(key)) for key in ("thrust_n", "power_w"))
    if not model:
        reasons.append("本轮未生成有效的 VSP3 模型")
    if not animation_ok:
        reasons.append("动画生成失败")
    if fwd is None:
        valid = valid and performance.get("ok") is True
        if not valid:
            reasons.append("BEMT 预估无效")
        solver_ok = valid
    else:
        run = fwd.get("vspaero") or {}
        valid = valid and run.get("ok") is True and fwd.get("ok", True) is True
        periodic = (fwd.get("convergence") or {}).get("periodic_ok")
        solver_ok = valid and periodic is True
        if not valid:
            reasons.append("VSPAERO 求解失败或推力、功率数据无效")
        elif periodic is False:
            reasons.append("VSPAERO 未达到周期收敛")
        elif periodic is not True:
            reasons.append("VSPAERO 未判定周期收敛")
    return {"ok": bool(model and valid and animation_ok), "solver_ok": solver_ok,
            "degraded": bool(reasons), "degraded_reason": "；".join(reasons), "target_met": None}


def _build_forward_spec(
    flat: dict[str, Any],
    nl_res: dict[str, Any],
    *,
    custom_airfoil_key: str | None = None,
    n_cpu: int = 4,
    revs: int = 2,
    steps_per_rev: int = 20,
) -> dict[str, Any]:
    """根据解析字段 + BEMT 预估补全缺失项，构造合法 ForwardDesignRequest dict。"""
    # 若缺少直径/桨距/转速/叶数中的关键项且无明确正向值，用 BEMT 给合理工程初值
    d = flat.get("diameter_m")
    b = flat.get("blade_count")
    p = flat.get("pitch_m")
    rpm = flat.get("rpm")
    alt = float(flat.get("altitude_m") if flat.get("altitude_m") is not None else 500.0)
    vinf = float(flat.get("vinf_ms") if flat.get("vinf_ms") is not None else 0.0)
    ptype = str(flat.get("prop_type") or "electric").lower()
    if ptype not in ("electric", "fuel", "helicopter"):
        ptype = "electric"
    rcfg = str(flat.get("rotor_config") or "single").lower()
    if rcfg not in ("single", "coaxial"):
        rcfg = "single"
    coax_s = float(flat.get("coaxial_spacing_m") if flat.get("coaxial_spacing_m") is not None else 0.15)
    airfoil = custom_airfoil_key or str(flat.get("airfoil") or "auto")

    if d is None:
        d = 0.45 if ptype == "electric" else (0.55 if ptype == "fuel" else 0.90)
    d = float(d)
    if b is None:
        b = 3 if ptype == "electric" else 2
    b = int(round(float(b)))
    if rpm is None:
        # 按安全叶尖速度 ~120 m/s 估算合理转速
        tip_v = 110.0 if ptype == "electric" else 145.0
        rpm = tip_v * 60.0 / max(math.pi * d, 0.2)
    rpm = float(rpm)
    if p is None:
        if vinf > 3.0:
            n_rps = max(rpm / 60.0, 1.0)
            p = max(0.35 * d, 1.25 * vinf / n_rps)
        else:
            p = 0.55 * d if ptype != "helicopter" else 0.28 * d
    p = float(p)

    shape_raw = dict(flat.get("shape") or {})
    shape_valid = {k: v for k, v in shape_raw.items() if k in ShapeOptions.__dataclass_fields__}

    req = ForwardDesignRequest(
        prop_type=ptype,
        rotor_config=rcfg,
        coaxial_spacing_m=coax_s,
        airfoil=airfoil,
        diameter_m=d,
        blade_count=b,
        pitch_m=p,
        altitude_m=alt,
        rpm=rpm,
        name=f"prop_{ptype}_{int(round(d * 1000))}mm_{b}B",
        advanced=AdvancedOptions(
            vinf_ms=vinf,
            revs=revs,
            steps_per_rev=steps_per_rev,
            wake_iters=1,
            wake_nodes=16,
            n_cpu=n_cpu,
            tess_u=17,
            tess_w=25,
            render_movie=False,
            make_gif=False,
        ),
        shape=ShapeOptions(**shape_valid),
    )
    return req.model_dump()


def _mount_prop_onto_aircraft(
    aircraft_vsp3: Path,
    prop_vsp3: Path,
    output_dir: Path,
    *,
    pusher: bool = False,
    logger: Any = None,
) -> tuple[str | None, str]:
    """将已建好的螺旋桨 .vsp3 合并挂载到整机 .vsp3 的机头或机尾。"""
    try:
        from ..vsp_bridge import ensure_openvsp
        vsp = ensure_openvsp()
    except Exception as exc:
        return None, f"OpenVSP 不可用，跳过整机挂载: {exc}"

    ascii_tmp = cfg.ascii_temp_root("OpenVSP_R2_prop_runs") / f"mount_{uuid.uuid4().hex[:8]}"
    vsp_cleared = False
    try:
        ascii_tmp.mkdir(parents=True, exist_ok=True)
        ac_in = ascii_tmp / "aircraft.vsp3"
        pr_in = ascii_tmp / "prop.vsp3"
        shutil.copy2(aircraft_vsp3, ac_in)
        shutil.copy2(prop_vsp3, pr_in)

        with VSP_API_LOCK:
            vsp_cleared = True
            vsp.ClearVSPModel()
            vsp.ReadVSPFile(str(ac_in))
            vsp.Update()
            existing_ids = list(vsp.FindGeoms())
            has_aircraft = any(vsp.GetGeomTypeName(g) in ("Wing", "Fuselage", "Pod") for g in existing_ids)
            if not has_aircraft:
                return None, ""

            # 计算整机 X/Z 范围以定位机头/机尾挂载点（优先机身/吊舱，无机身如飞翼时取全机包络）
            bbox_ids = [g for g in existing_ids if vsp.GetGeomTypeName(g) in ("Fuselage", "Pod")] or existing_ids
            xs_min: list[float] = []
            xs_max: list[float] = []
            zs_mid: list[float] = []
            for gid in bbox_ids:
                try:
                    bmin = vsp.GetGeomBBoxMin(gid)
                    bmax = vsp.GetGeomBBoxMax(gid)
                    xs_min.append(float(bmin.x()))
                    xs_max.append(float(bmax.x()))
                    zs_mid.append(0.5 * (float(bmin.z()) + float(bmax.z())))
                except Exception:
                    continue
            x_min = min(xs_min) if xs_min else 0.0
            x_max = max(xs_max) if xs_max else 1.5
            z_fuse = (sum(zs_mid) / len(zs_mid)) if zs_mid else 0.0

            # 插入螺旋桨模型（OpenVSP InsertVSPFile 追加几何而不清空当前模型）
            vsp.InsertVSPFile(str(pr_in), "")
            vsp.Update()
            new_ids = [g for g in vsp.FindGeoms() if g not in existing_ids]
            mount_x = (x_max + 0.08) if pusher else (x_min - 0.08)
            for gid in new_ids:
                px = vsp.FindParm(gid, "X_Rel_Location", "XForm")
                pz = vsp.FindParm(gid, "Z_Rel_Location", "XForm")
                if px:
                    old_x = float(vsp.GetParmVal(px))
                    vsp.SetParmVal(px, old_x + mount_x)
                if pz:
                    old_z = float(vsp.GetParmVal(pz))
                    vsp.SetParmVal(pz, old_z + z_fuse)
                if pusher:
                    pry = vsp.FindParm(gid, "Y_Rel_Rotation", "XForm")
                    if pry:
                        old_ry = float(vsp.GetParmVal(pry))
                        vsp.SetParmVal(pry, old_ry + 180.0)
            vsp.Update()

            out_ascii = ascii_tmp / "aircraft_with_prop.vsp3"
            vsp.WriteVSPFile(str(out_ascii), vsp.SET_ALL)
        dst = output_dir / f"{aircraft_vsp3.stem}_with_prop.vsp3"
        shutil.copy2(out_ascii, dst)
        pos_label = "机尾推进位置" if pusher else "机头拉进位置"
        return str(dst), f"已将所设计螺旋桨自动挂载至参考整机 {aircraft_vsp3.name} 的{pos_label}，输出组合模型 {dst.name}。"
    except Exception as exc:
        if logger is not None:
            logger.warn(f"螺旋桨整机挂载失败: {exc}")
        return None, f"螺旋桨整机挂载跳过（独立螺旋桨 .vsp3 已正常生成）: {exc}"
    finally:
        if vsp_cleared:
            try:
                with VSP_API_LOCK:
                    vsp.ClearVSPModel()
            except Exception:
                pass
        shutil.rmtree(ascii_tmp, ignore_errors=True)


def run_propeller_design(config: Any, logger: Any, *, provider_chat: Any = None,
                         parent: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行完整螺旋桨 AI 设计 / 反推 / GA 优化，产出 .vsp3 / .stl / .bem / .docx / result.json。"""
    t0 = time.time()
    out_dir = Path(config.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    prompt = str(getattr(config, "prompt", "") or "")
    task_name = str(getattr(config, "task", "design") or "design").lower()
    force_ga = task_name == "ga"
    forward_params = dict(getattr(config, "forward_params", None) or {})
    has_forward = bool(forward_params) or (task_name == "forward")
    design_cfg = getattr(config, "design", None)
    vsp_cfg = getattr(config, "vsp", None)
    n_cpu_raw = None
    if isinstance(design_cfg, dict):
        n_cpu_raw = design_cfg.get("n_cpu")
    if not n_cpu_raw and isinstance(vsp_cfg, dict):
        n_cpu_raw = vsp_cfg.get("n_cpu") or vsp_cfg.get("ncpu")
    n_cpu = int(n_cpu_raw or 4)

    if task_name == "modify" and parent is None:
        raise ValueError("修改螺旋桨需要上一轮设计结果。")
    previous = _parent_spec(parent) if parent is not None else None
    if previous:
        prompt = prompt.partition("【上传技术文档解析内容】")[0].strip()
    if not forward_params:
        llm_config = None
        if provider_chat is not None:
            llm_config = {
                "model": config.model, "base_url": config.base_url,
                "api_key": getattr(config, "effective_api_key", ""),
            }
        nl_res = nl_parser.parse_propeller_nl(
            prompt, use_llm=provider_chat is not None, llm_config=llm_config,
            provider_chat=provider_chat, timeout=getattr(config, "timeout", 25.0),
            previous_design={k: v for k, v in previous.items() if k != "name"} if previous else None,
        )
        if nl_res.get("llm_error"):
            raise StudioLLMError(nl_res["llm_error"])

    warnings: list[str] = []
    reasons: list[str] = []
    # 若用户上传了自定义 .dat 翼型，自动注册为螺旋桨自定义翼型
    custom_af_key: str | None = None
    dat_att = None
    if not previous or re.search(r"上传|附件|\.dat(?![a-z0-9])", prompt, re.I):
        dat_att = _find_attachment_by_ext(config, (".dat", ".af"))
    if dat_att is not None:
        try:
            saved = prop_airfoils.register_custom_airfoil(
                name=dat_att.stem,
                content=dat_att.read_text(encoding="utf-8", errors="replace"),
                filename=dat_att.name,
            )
            custom_af_key = str(saved.get("key") or "") or None
            if custom_af_key:
                logger.status(f"已加载用户自定义桨叶翼型：{dat_att.name} -> {custom_af_key}")
            elif saved.get("error"):
                warnings.append(f"加载自定义翼型 {dat_att.name} 失败，改用默认翼型: {saved['error']}")
        except Exception as exc:
            warnings.append(f"加载自定义翼型 {dat_att.name} 失败，改用默认翼型: {exc}")

    # 1) 解析参数：正向设计面板结构化参数优先，否则自然语言解析
    if has_forward and forward_params:
        fp = forward_params
        if previous:
            fp = {**previous, **fp, "shape": {**previous["shape"], **(fp.get("shape") or {})},
                  "advanced": {**previous["advanced"], **(fp.get("advanced") or {})}}
        nl_res = {"intent": "forward", "constraints": {}, "assumptions": [], "conflicts": []}
        flat: dict[str, Any] = {
            "diameter_m": _safe_float(fp.get("diameter_m"), 0.508),
            "blade_count": _safe_int(fp.get("blade_count"), 4),
            "pitch_m": _safe_float(fp.get("pitch_m"), 0.3048),
            "rpm": _safe_float(fp.get("rpm"), 3500.0),
            "altitude_m": _safe_float(fp.get("altitude_m"), 500.0) if fp.get("altitude_m") is not None else 500.0,
            "vinf_ms": _safe_float(fp.get("vinf_ms", (fp.get("advanced") or {}).get("vinf_ms")), 0.0),
            "prop_type": str(fp.get("prop_type") or "electric").lower(),
            "rotor_config": str(fp.get("rotor_config") or "single").lower(),
            "coaxial_spacing_m": _safe_float(fp.get("coaxial_spacing_m"), 0.15),
            "airfoil": str(fp.get("airfoil") or "auto"),
            "shape": dict(fp.get("shape") or {}),
        }
        tt_v = _safe_float(fp.get("target_thrust_n"), 0.0) if fp.get("target_thrust_n") is not None else 0.0
        if tt_v > 0:
            flat["target_thrust_n"] = tt_v
        tp_v = _safe_float(fp.get("target_power_w"), 0.0) if fp.get("target_power_w") is not None else 0.0
        if tp_v > 0:
            flat["target_power_w"] = tp_v
        found = dict(flat)
        adv_in = dict(fp.get("advanced") or {})
        revs_cfg = max(1, _safe_int(adv_in.get("revs", fp.get("revs")), EVAL_ADVANCED["revs"]))
        steps_cfg = max(4, _safe_int(adv_in.get("steps_per_rev", fp.get("steps_per_rev")), 20))
        wake_iters_cfg = max(0, _safe_int(adv_in.get("wake_iters", fp.get("wake_iters")), 1))
        wake_nodes_cfg = max(8, _safe_int(adv_in.get("wake_nodes", fp.get("wake_nodes")), 16))
        tess_u_cfg = max(5, _safe_int(adv_in.get("tess_u", fp.get("tess_u")), 17))
        tess_w_cfg = max(5, _safe_int(adv_in.get("tess_w", fp.get("tess_w")), 25))
        n_cpu = max(1, _safe_int(adv_in.get("n_cpu", fp.get("n_cpu")), n_cpu))
        solver_opts_explicit = any(k in adv_in or k in fp for k in ("revs", "steps_per_rev", "tess_u", "tess_w"))
        prop_name = str(fp.get("name") or "").strip()
        quick_only = bool(fp.get("quick_model_only", False))
        anim_only = bool(fp.get("generate_animation_only", False))
        logger.status(
            f"已载入螺旋桨正向设计参数：D={flat['diameter_m']*1000:.1f} mm，{flat['blade_count']} 叶，"
            f"P={flat['pitch_m']*1000:.1f} mm，{flat['rpm']:.0f} rpm，V∞={flat['vinf_ms']:.1f} m/s，"
            f"桨型={flat['prop_type']}，构型={flat['rotor_config']}，翼型={custom_af_key or flat['airfoil']}"
        )
    else:
        flat, found = _ir_to_flat(nl_res)
        if previous:
            # 只叠加本轮显式增量，不用推导的转速、默认桨距等覆盖已求解的基线。
            if not found and not flat.get("shape") and not custom_af_key:
                raise ValueError("未识别到需要修改的螺旋桨参数，请明确字段与新值。")
            flat = {**previous, "vinf_ms": previous["advanced"]["vinf_ms"], **found,
                    "shape": {**previous["shape"], **flat.get("shape", {})}}
        warnings.extend(list(nl_res.get("assumptions") or []))
        for c in nl_res.get("conflicts") or []:
            warnings.append(str(c.get("message") or c))
        revs_cfg, steps_cfg = EVAL_ADVANCED["revs"], EVAL_ADVANCED["steps_per_rev"]
        wake_iters_cfg, wake_nodes_cfg = EVAL_ADVANCED["wake_iters"], EVAL_ADVANCED["wake_nodes"]
        tess_u_cfg, tess_w_cfg = EVAL_ADVANCED["tess_u"], EVAL_ADVANCED["tess_w"]
        solver_opts_explicit = False
        prop_name = ""
        quick_only = False
        anim_only = False

    # 纯 ASCII 计算工作目录（彻底避免 OpenVSP/VSPAERO 在中文路径下静默失败）
    ascii_work = cfg.ascii_temp_root("OpenVSP_R2_prop_runs") / f"run_{uuid.uuid4().hex[:8]}"

    inverse_res: dict[str, Any] | None = None
    ga_res: dict[str, Any] | None = None
    intent = str(nl_res.get("intent") or "forward").lower()
    has_target = (flat.get("target_thrust_n") is not None) or (flat.get("target_power_w") is not None)

    if previous and not (anim_only or quick_only):
        # 修改时只对指定参数复算，不能让反推或 GA 再次改变其余几何。
        run_mode = "forward"
    elif force_ga or (not has_forward and (intent == "optimize" or re.search(r"遗传算法|\bGA\b|气动优化|优化螺旋桨|最小功率|最大效率", prompt, re.IGNORECASE))):
        run_mode = "ga"
    elif anim_only:
        run_mode = "animation"
    elif quick_only:
        run_mode = "quick_model"
    elif (not has_forward and intent == "inverse") or has_target:
        run_mode = "inverse"
    else:
        run_mode = "forward"

    logger.plan(f"螺旋桨设计（模式={run_mode}）: 正在准备参数与 OpenVSP PROP 建模...")

    try:
        ascii_work.mkdir(parents=True, exist_ok=True)
        # 2) 按模式决定最终 spec
        spec = _build_forward_spec(
            flat, nl_res, custom_airfoil_key=custom_af_key,
            n_cpu=n_cpu, revs=revs_cfg, steps_per_rev=steps_cfg,
        )
        spec["advanced"]["wake_iters"] = wake_iters_cfg
        spec["advanced"]["wake_nodes"] = wake_nodes_cfg
        spec["advanced"]["tess_u"] = tess_u_cfg
        spec["advanced"]["tess_w"] = tess_w_cfg
        if prop_name:
            spec["name"] = prop_name
        if previous:
            spec["name"] = prop_name or previous["name"] or spec["name"]
            spec["advanced"] = {**previous["advanced"], "vinf_ms": spec["advanced"]["vinf_ms"]}
            if forward_params:
                overrides = {**forward_params, **(forward_params.get("advanced") or {})}
                for key in spec["advanced"]:
                    if key in overrides and key != "vinf_ms":
                        spec["advanced"][key] = overrides[key]
                spec["advanced"] = AdvancedOptions(**spec["advanced"]).model_dump()
        metadata = {
            "llm_fields": nl_res.get("llm_fields", []),
            "changes": _spec_changes(previous, spec) if previous else {},
        }

        if run_mode == "animation":
            from .prop_animation import render_propeller_animation

            final_work = ascii_work / "anim"
            final_work.mkdir(parents=True, exist_ok=True)
            built = openvsp_core.build_propeller(
                spec, str(final_work),
                log=lambda lv, msg: logger.status(f"[prop] {msg}"),
            )
            _extend_unique(warnings, built.get("warnings"))
            bemt_eval = bemt_presizer.evaluate_bemt(
                diameter_m=spec["diameter_m"],
                blade_count=spec["blade_count"],
                pitch_m=spec["pitch_m"],
                rpm=spec["rpm"],
                altitude_m=spec["altitude_m"],
                vinf_ms=float((spec.get("advanced") or {}).get("vinf_ms", 0.0)),
                prop_type=spec["prop_type"],
                rotor_config=spec["rotor_config"],
                coaxial_spacing_m=spec["coaxial_spacing_m"],
                shape=spec.get("shape"),
            )
            _extend_unique(warnings, bemt_eval.get("warnings"))
            vsp3_src = Path(built["vsp3"]) if built.get("vsp3") else (final_work / "model.vsp3")
            vsp3_dst = out_dir / "propeller_model.vsp3"
            model = _copy_model(vsp3_src, vsp3_dst)
            logger.plan("生成螺旋桨 3D 旋转与 BEMT 螺旋尾迹动画（GIF / 预览帧包 / 可选 MP4）...")
            anim = render_propeller_animation(
                spec, out_dir, bemt_eval=bemt_eval, fps=14, n_frames=36, logger=logger,
            )
            mp4_status = "已生成 MP4" if anim.get("has_mp4") else "未生成 MP4（未检测到可用 ffmpeg，已提供 GIF 与帧包）"
            summary = (
                f"螺旋桨 3D 旋转与尾迹动画生成完成（{anim.get('frames_count', 0)} 帧，耗时 {anim.get('elapsed_s', 0):.1f} s，{mp4_status}）："
                f"D={spec['diameter_m']*1000:.0f} mm，{spec['blade_count']} 叶，{spec['rpm']:.0f} rpm，"
                f"BEMT 预估 T={bemt_eval['thrust_n']:.1f} N / P={bemt_eval['power_w']:.0f} W；"
                f"点击“播放已生成动画”即可在内置窗口回放。"
            )
            status = _result_status(model, bemt_eval, reasons=reasons, animation_ok=bool(anim.get("ok")))
            if reasons:
                summary = status["degraded_reason"] + "。" + summary
            result = {
                **metadata, **status,
                "domain": "propeller",
                "mode": "animation",
                "quick_model_only": True,
                "report_path": None,
                "model_path": model,
                "animation_mp4_path": anim.get("mp4_path"),
                "animation_gif_path": anim.get("gif_path"),
                "animation_cover_path": anim.get("cover_path"),
                "animation_frames_dir": anim.get("frames_dir"),
                "has_mp4": bool(anim.get("has_mp4")),
                "summary": summary,
                "metrics": {
                    "propeller": {
                        "spec": spec,
                        "geometry": built.get("geometry") or {},
                        "bemt": bemt_eval,
                        "animation": anim,
                    },
                },
                "exports": {
                    "vsp3": model,
                    "animation_gif": anim.get("gif_path"),
                    "animation_mp4": anim.get("mp4_path"),
                    "animation_cover": anim.get("cover_path"),
                },
                "warnings": warnings,
                "elapsed_s": round(time.time() - t0, 2),
            }
            (out_dir / "result.json").write_text(
                json.dumps(_sanitize_json(result), ensure_ascii=False, indent=2, allow_nan=False),
                encoding="utf-8",
            )
            logger.status(summary)
            return result

        if run_mode == "quick_model":
            final_work = ascii_work / "quick"
            final_work.mkdir(parents=True, exist_ok=True)
            built = openvsp_core.build_propeller(
                spec, str(final_work),
                log=lambda lv, msg: logger.status(f"[prop] {msg}"),
            )
            _extend_unique(warnings, built.get("warnings"))
            bemt_eval = bemt_presizer.evaluate_bemt(
                diameter_m=spec["diameter_m"],
                blade_count=spec["blade_count"],
                pitch_m=spec["pitch_m"],
                rpm=spec["rpm"],
                altitude_m=spec["altitude_m"],
                vinf_ms=float((spec.get("advanced") or {}).get("vinf_ms", 0.0)),
                prop_type=spec["prop_type"],
                rotor_config=spec["rotor_config"],
                coaxial_spacing_m=spec["coaxial_spacing_m"],
                shape=spec.get("shape"),
            )
            _extend_unique(warnings, bemt_eval.get("warnings"))
            vsp3_src = Path(built["vsp3"]) if built.get("vsp3") else (final_work / "model.vsp3")
            vsp3_dst = out_dir / "propeller_model.vsp3"
            model = _copy_model(vsp3_src, vsp3_dst)
            mounted_path = None
            mount_note = ""
            case_vsp3 = _find_attachment_by_ext(config, (".vsp3",))
            if case_vsp3 is not None and model:
                is_pusher = (str(forward_params.get("mount_position") or "").lower() == "pusher") or bool(
                    re.search(r"推进|后置|机尾|pusher", prompt, re.IGNORECASE)
                )
                mounted_path, mount_note = _mount_prop_onto_aircraft(
                    case_vsp3, vsp3_dst, out_dir, pusher=is_pusher, logger=logger,
                )
                if mount_note:
                    logger.status(mount_note)
            primary_model = mounted_path or model
            summary = (
                f"螺旋桨正向快速建模完成（{spec['prop_type']} / {'共轴' if spec['rotor_config']=='coaxial' else '单桨'}）："
                f"D={spec['diameter_m']:.3f} m，{spec['blade_count']} 叶，P={spec['pitch_m']:.3f} m，{spec['rpm']:.0f} rpm；"
                f"BEMT 即时预估 T={bemt_eval['thrust_n']:.2f} N，P={bemt_eval['power_w']:.1f} W；可直接点击“导入OpenVSP”三维查看。"
            )
            status = _result_status(model, bemt_eval, reasons=reasons)
            if reasons:
                summary = status["degraded_reason"] + "。" + summary
            result = {
                **metadata, **status,
                "domain": "propeller",
                "mode": "forward",
                "quick_model_only": True,
                "report_path": None,
                "model_path": primary_model,
                "summary": summary,
                "metrics": {
                    "propeller": {
                        "spec": spec,
                        "geometry": built.get("geometry") or {},
                        "bemt": bemt_eval,
                    },
                },
                "exports": {"vsp3": model, "mounted_aircraft_vsp3": mounted_path},
                "warnings": warnings,
                "elapsed_s": round(time.time() - t0, 2),
            }
            (out_dir / "result.json").write_text(
                json.dumps(_sanitize_json(result), ensure_ascii=False, indent=2, allow_nan=False),
                encoding="utf-8",
            )
            logger.status(summary)
            return result

        if run_mode == "inverse":
            logger.status(
                f"启动目标反推设计：目标推力={flat.get('target_thrust_n', '—')} N，"
                f"目标/上限功率={flat.get('target_power_w', '—')} W（BEMT 热启动 + VSPAERO 闭环）..."
            )
            parsed_for_inv = dict(flat)
            parsed_for_inv["ir"] = nl_res
            # inverse_design._is_explicit 识别 "explicit" 标记（同时保留用户显式数值在 parsed_for_inv）
            parsed_for_inv["found"] = {k: "explicit" for k, v in found.items() if v is not None}
            # Match the final solve: a single startup revolution biases the pitch search.
            inv_opts = {key: spec["advanced"][key] for key in (
                "revs", "steps_per_rev", "wake_iters", "wake_nodes", "n_cpu", "tess_u", "tess_w",
            )}
            if custom_af_key:
                inv_opts["airfoil"] = custom_af_key
            inverse_res = run_inverse_design(
                parsed_for_inv, inv_opts,
                work_root=ascii_work / "inv", max_evals=5,
            )
            _extend_unique(warnings, inverse_res.get("warnings"))
            rec_design = inverse_res.get("recommended") or inverse_res.get("design")
            if not inverse_res.get("ok") or not isinstance(rec_design, dict) or not rec_design.get("diameter_m"):
                reasons.append("目标反推失败，已回退基准设计")
            else:
                _apply_candidate(spec, rec_design, nl_res, reasons)

        elif run_mode == "ga":
            # 若同时给定目标推力，先用 BEMT 预估一个合理基线
            if has_target:
                pre = bemt_presizer.presize_propeller(nl_res.get("constraints") or {})
                rec = pre.get("design") or pre.get("recommended") or {}
                for k in ("diameter_m", "blade_count", "pitch_m", "rpm"):
                    if rec.get(k) is not None and k not in found:
                        spec[k] = rec[k]
            ga_cfg = dict(getattr(config, "ga", None) or {})
            obj = "max_fom"
            if flat.get("target_thrust_n"):
                obj = "min_power_at_thrust"
            elif flat.get("target_power_w"):
                obj = "max_thrust_at_power"
            ga_opts = {
                "objective": obj,
                "target_thrust_n": flat.get("target_thrust_n"),
                "target_power_w": flat.get("target_power_w"),
                "population_size": min(8, max(4, _safe_int(ga_cfg.get("population", 5), 5))),
                "generations": min(4, max(2, _safe_int(ga_cfg.get("generations", 2), 2))),
                "max_evals": min(24, max(6, _safe_int(ga_cfg.get("max_evaluations", 10), 10))),
                "eval_revs": revs_cfg if solver_opts_explicit else 1,
                "eval_steps_per_rev": steps_cfg if solver_opts_explicit else 16,
                "n_cpu": n_cpu,
            }
            logger.status(
                f"启动螺旋桨遗传算法优化（目标={obj}，种群 {ga_opts['population_size']} × {ga_opts['generations']} 代，上限 {ga_opts['max_evals']} 次真实 VSPAERO 评估）..."
            )
            ga_res = genetic_optimizer.optimize_design(
                spec, ga_opts,
                work_root=ascii_work / "ga",
                log=lambda msg: logger.status(f"[prop-ga] {msg}"),
            )
            if isinstance(ga_res, dict):
                _extend_unique(warnings, ga_res.get("warnings"))
            best_d = (ga_res.get("best") or {}).get("design") if isinstance(ga_res, dict) else None
            if not ga_res or not ga_res.get("ok") or not isinstance(best_d, dict) or not best_d.get("diameter_m"):
                reasons.append("遗传算法优化失败，已回退基准设计")
            else:
                if ga_res.get("improved") is False:
                    reasons.append("遗传算法未取得相对基准的改进")
                _apply_candidate(spec, best_d, nl_res, reasons)

        # 3) 最终正向精算（OpenVSP PROP 建模 + VSPAERO 非定常求解）
        logger.status(
            f"执行最终 OpenVSP PROP 建模与 VSPAERO 非定常求解：D={spec['diameter_m']:.3f} m，"
            f"{spec['blade_count']} 叶，P={spec['pitch_m']:.3f} m，{spec['rpm']:.0f} rpm..."
        )
        final_work = ascii_work / "final"
        final_work.mkdir(parents=True, exist_ok=True)
        fwd = openvsp_core.full_forward(
            spec, final_work,
            log=lambda level, msg: logger.status(f"[prop/{level}] {msg}"),
        )
        _extend_unique(warnings, fwd.get("warnings"))

        # BEMT 含型阻对照估算
        bemt_eval = bemt_presizer.evaluate_bemt(
            diameter_m=spec["diameter_m"],
            blade_count=spec["blade_count"],
            pitch_m=spec["pitch_m"],
            rpm=spec["rpm"],
            altitude_m=spec["altitude_m"],
            vinf_ms=float((spec.get("advanced") or {}).get("vinf_ms", 0.0)),
            prop_type=spec["prop_type"],
            rotor_config=spec["rotor_config"],
            coaxial_spacing_m=spec["coaxial_spacing_m"],
            shape=spec.get("shape"),
        )
        _extend_unique(warnings, bemt_eval.get("warnings"))

        # 4) 回拷核心产物至用户输出目录并导出 STL
        paths_map = fwd.get("paths") or fwd.get("files") or {}
        vsp3_src = Path(paths_map["vsp3"]) if paths_map.get("vsp3") else (final_work / "model.vsp3")
        vsp3_dst = out_dir / "propeller_model.vsp3"
        model = _copy_model(vsp3_src, vsp3_dst)

        stl_dst = None
        try:
            vsp = openvsp_core._load_vsp()
            if vsp3_src.is_file():
                with VSP_API_LOCK:
                    try:
                        vsp.ClearVSPModel()
                        vsp.ReadVSPFile(str(vsp3_src))
                        vsp.Update()
                        stl_ascii = final_work / "propeller_model.stl"
                        vsp.ExportFile(str(stl_ascii), vsp.SET_ALL, vsp.EXPORT_STL)
                    finally:
                        vsp.ClearVSPModel()
                if stl_ascii.is_file():
                    stl_dst = out_dir / "propeller_model.stl"
                    shutil.copy2(stl_ascii, stl_dst)
        except Exception as exc:
            warnings.append(f"STL 导出跳过: {exc}")

        bem_dst = None
        for bem_cand in final_work.glob("*.bem"):
            bem_dst = out_dir / bem_cand.name
            shutil.copy2(bem_cand, bem_dst)
            break

        # 若用户附带了整机 .vsp3 案例，同时生成已挂载推进桨的组合模型
        mounted_path = None
        mount_note = ""
        case_vsp3 = _find_attachment_by_ext(config, (".vsp3",))
        if case_vsp3 is not None and model:
            is_pusher = (str(forward_params.get("mount_position") or "").lower() == "pusher") or bool(
                re.search(r"推进|后置|机尾|pusher", prompt, re.IGNORECASE)
            )
            mounted_path, mount_note = _mount_prop_onto_aircraft(
                case_vsp3, vsp3_dst, out_dir, pusher=is_pusher, logger=logger,
            )
            if mount_note:
                logger.status(mount_note)

        # 5) 3D 旋转与螺旋尾迹动画（优先基于真实 VSPAERO .lod 载荷）+ 绘图与 Word 报告
        anim_res: dict[str, Any] = {}
        try:
            from .prop_animation import render_propeller_animation

            logger.status("生成螺旋桨 3D 载荷着色与 BEMT 螺旋尾迹动画（GIF / 帧包 / 可选 MP4）...")
            anim_res = render_propeller_animation(
                spec, out_dir, work_dir=final_work,
                performance=fwd.get("performance") or {},
                bemt_eval=bemt_eval, fps=12, n_frames=36, logger=logger,
            )
            if anim_res and not anim_res.get("has_mp4"):
                warnings.append("未检测到可用 ffmpeg，已生成 GIF 与预览帧包，未输出 MP4 视频")
        except Exception as exc:
            warnings.append(f"旋转尾迹动画生成跳过: {exc}")

        figures = generate_propeller_figures(fwd, out_dir / "figures", ga_result=ga_res)
        if anim_res.get("cover_path"):
            figures["wake_cover"] = anim_res["cover_path"]
        primary_model = mounted_path or model
        exports = {
            "vsp3": model,
            "mounted_aircraft_vsp3": mounted_path,
            "stl": str(stl_dst) if stl_dst else None,
            "bem": str(bem_dst) if bem_dst else None,
            "distributions_png": figures.get("distributions"),
            "convergence_png": figures.get("convergence"),
            "animation_gif": anim_res.get("gif_path"),
            "animation_mp4": anim_res.get("mp4_path"),
            "animation_cover": anim_res.get("cover_path"),
        }
        perf = fwd.get("performance") or {}
        status = _result_status(model, perf, fwd=fwd, reasons=reasons)
        checks, target_note = _target_checks(flat, nl_res["constraints"], perf, status["solver_ok"], ga_res)
        if checks and status["solver_ok"]:
            status["target_met"] = all(item["met"] is True for item in checks.values())
        _extend_unique(warnings, reasons)
        if target_note and status["target_met"] is not True:
            warnings.append(target_note)
        report_path = out_dir / "propeller_design_report.docx"
        generate_propeller_report(
            report_path,
            {
                "mode": run_mode,
                "prompt": prompt,
                "spec": spec,
                "geometry": fwd.get("geometry") or {},
                "conditions": fwd.get("conditions") or {},
                "performance": fwd.get("performance") or {},
                "target_note": target_note,
                "solver_ok": status["solver_ok"],
                "bemt": bemt_eval,
                "inverse": inverse_res,
                "ga": ga_res,
                "figures": figures,
                "exports": exports,
                "mount_note": mount_note,
                "warnings": warnings,
            },
            title=getattr(config, "title", None) or "螺旋桨气动设计分析报告",
        )

        t_v = perf.get("thrust_n")
        p_v = perf.get("power_w")
        f_v = perf.get("fom")
        t_str = f"{float(t_v):.2f}" if nl_parser._finite_number(t_v) else "—"
        p_str = f"{float(p_v):.1f}" if nl_parser._finite_number(p_v) else "—"
        f_str = f"{float(f_v):.3f}" if nl_parser._finite_number(f_v) else "—"
        summary = (
            f"螺旋桨设计{'完成' if status['ok'] else '失败'}（{run_mode}，{spec['prop_type']} / {'共轴' if spec['rotor_config']=='coaxial' else '单桨'}）："
            f"D={spec['diameter_m']:.3f} m，{spec['blade_count']} 叶，P={spec['pitch_m']:.3f} m，{spec['rpm']:.0f} rpm；"
            f"VSPAERO 推力 T={t_str} N，功率 P={p_str} W，"
            f"FOM={f_str}（BEMT 含型阻预估 T={bemt_eval['thrust_n']:.2f} N / P={bemt_eval['power_w']:.1f} W）。"
        ) + target_note
        if reasons:
            summary = status["degraded_reason"] + "。" + summary
        result = {
            **metadata, **status,
            "target_checks": checks,
            "domain": "propeller",
            "mode": run_mode,
            "report_path": str(report_path),
            "model_path": primary_model,
            "animation_mp4_path": anim_res.get("mp4_path"),
            "animation_gif_path": anim_res.get("gif_path"),
            "animation_cover_path": anim_res.get("cover_path"),
            "animation_frames_dir": anim_res.get("frames_dir"),
            "has_mp4": bool(anim_res.get("has_mp4")),
            "summary": summary,
            "metrics": {
                "propeller": {
                    "spec": spec,
                    "geometry": fwd.get("geometry") or {},
                    "conditions": fwd.get("conditions") or {},
                    "performance": perf,
                    "bemt": bemt_eval,
                    "convergence": fwd.get("convergence") or {},
                    "inverse": inverse_res,
                    "ga": ga_res,
                    "animation": anim_res,
                },
            },
            "exports": exports,
            "warnings": warnings,
            "elapsed_s": round(time.time() - t0, 2),
        }
        (out_dir / "result.json").write_text(
            json.dumps(_sanitize_json(result), ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        logger.status(summary)
        return result
    finally:
        shutil.rmtree(ascii_work, ignore_errors=True)


__all__ = ["run_propeller_design"]
