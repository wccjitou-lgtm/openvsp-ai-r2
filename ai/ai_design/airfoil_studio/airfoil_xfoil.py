# -*- coding: utf-8 -*-
"""XFOIL 极线计算封装（精简版）。

* 纯 ASCII 临时目录（XFOIL 无法处理中文路径）：复制 xfoil.exe、写 Selig dat；
* pacc + aseq 批量扫描迎角 → 解析 alpha/CL/CD/CM；
* 异常值清洗后提取设计点/CLmax/LDmax/CDmin 指标；失败返回 ok=False + warnings。
"""
from __future__ import annotations

import copy
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np

from . import airfoil_core
from .airfoil_core import Airfoil

AI_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_XFOIL = (AI_ROOT / "vendor" / "xfoil" / "xfoil.exe"
                  if os.name == "nt" else Path("/usr/bin/xfoil"))
DEFAULT_XFOIL_EXE = Path(os.environ.get("XFOIL_EXE", _DEFAULT_XFOIL))
DEFAULT_TIMEOUT_S = 90.0
ALD_CAP = 400.0

_POLAR_CACHE: dict[tuple, dict[str, Any]] = {}
_POLAR_CACHE_LOCK = threading.RLock()
_MAX_CACHE = 256


def xfoil_path() -> Path:
    return Path(os.environ.get("XFOIL_EXE", str(DEFAULT_XFOIL_EXE)))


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
    return v if np.isfinite(v) else float(default)


def normalize_conditions(conditions: Any = None) -> dict[str, float]:
    """AirfoilConditions/dict → 标准化计算条件。"""
    raw = _as_dict(conditions)
    rey = max(1e3, min(1e8, _num(raw.get("reynolds"), 5e5)))
    mach = max(0.0, min(0.8, _num(raw.get("mach"), 0.0)))
    ncrit = max(1.0, min(14.0, _num(raw.get("ncrit"), 9.0)))
    a0 = max(-20.0, min(20.0, _num(raw.get("alpha_start"), -4.0)))
    a1 = max(a0 + 0.25, min(40.0, _num(raw.get("alpha_end"), 14.0)))
    step = max(0.25, min(5.0, _num(raw.get("alpha_step"), 1.0)))
    design_alpha = max(-10.0, min(30.0, _num(raw.get("design_alpha"), 4.0)))
    return {"reynolds": rey, "mach": mach, "ncrit": ncrit,
            "alpha_start": a0, "alpha_end": a1, "alpha_step": step,
            "design_alpha": design_alpha}


def _ascii_work_dir(prefix: str = "af_xfoil_") -> Path:
    from ..vsp_bridge import ascii_temp_root
    d = ascii_temp_root("OpenVSP_R2_xfoil")
    if str(d).isascii():
        return d
    raise RuntimeError("无法创建纯 ASCII XFOIL 工作目录")


def _copy_exe(work: Path) -> Path:
    exe = xfoil_path()
    if not exe.is_file():
        raise FileNotFoundError(f"未找到 xfoil.exe: {exe}")
    local = work / "xfoil.exe"
    try:
        if (not local.is_file()) or local.stat().st_size != exe.stat().st_size:
            shutil.copyfile(exe, local)
        # Linux 下 copyfile 不保留可执行位，必须显式 chmod
        local.chmod(local.stat().st_mode | 0o111)
    except OSError as exc:
        raise RuntimeError(f"复制 xfoil.exe 失败: {exc}") from exc
    return local


def _xfoil_command(local_exe: Path) -> list[str]:
    """Linux 的 XFOIL 需要 X display；无桌面时用 xvfb-run 包一层。"""
    if os.name != "nt":
        xvfb = shutil.which("xvfb-run")
        if xvfb:
            return [xvfb, "-a", str(local_exe)]
    return [str(local_exe)]


def run_xfoil_polar(af: Airfoil, conditions: Any = None,
                    timeout_s: float = DEFAULT_TIMEOUT_S,
                    work_dir: Path | None = None) -> dict[str, Any]:
    """真实执行 XFOIL 计算极线，返回原始数组（失败抛异常，由上层转 ok=False）。"""
    if not isinstance(af, Airfoil):
        raise TypeError("需要 Airfoil 对象")
    cond = normalize_conditions(conditions)
    own_dir = work_dir is None
    work = (_ascii_work_dir() / uuid.uuid4().hex[:10]) if own_dir else (Path(work_dir) / f"call_{uuid.uuid4().hex[:10]}")
    try:
        work.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"XFOIL 工作目录不可用: {exc}") from exc
    try:
        local_exe = _copy_exe(work)
        tag = uuid.uuid4().hex[:10]
        dat_name = f"af_{tag}.dat"
        pol_name = f"pol_{tag}.txt"
        dat_abs = work / dat_name
        pol_abs = work / pol_name
        af.resample(141).save(dat_abs)
        command_lines = []
        if os.name == "nt":
            # Windows 内置 XFOIL 的绘图初始化；Linux 无桌面时会因此崩溃
            command_lines.extend(["plop", "g", ""])
        command_lines.extend([
            f"load {dat_name}",
            "pane",
            "oper",
            f"visc {cond['reynolds']:.6g}",
            f"mach {cond['mach']:.6g}",
            "vpar",
            f"n {cond['ncrit']:.4g}",
            "",
            "iter 100",
            "pacc", pol_name, "",
            f"aseq {cond['alpha_start']:.3f} {cond['alpha_end']:.3f} "
            f"{cond['alpha_step']:.3f}",
            "pacc",
            "",
            "quit",
        ])
        cmds = "\n".join(command_lines)
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "errors": "replace",
            "encoding": "utf-8",
            "cwd": str(work),
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(_xfoil_command(local_exe), **popen_kwargs)
        try:
            stdout_txt, stderr_txt = proc.communicate(input=cmds, timeout=float(timeout_s))
        except subprocess.TimeoutExpired as exc:
            try:
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except OSError:
                pass
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            raise TimeoutError(f"XFOIL 计算超时（{timeout_s:.0f}s）") from exc
        out = (stdout_txt or "") + ("\n" + stderr_txt if stderr_txt else "")
        if not pol_abs.is_file() or pol_abs.stat().st_size == 0:
            tail = " ".join(out.strip().splitlines()[-3:])[-200:]
            raise RuntimeError(f"XFOIL 未生成极线文件（rc={proc.returncode}）{tail}")
        alpha, cl, cd, cm = _parse_polar(pol_abs)
        if len(alpha) < 2:
            raise RuntimeError("XFOIL 极线有效数据点不足")
        return {"ok": True, "alpha": alpha, "cl": cl, "cd": cd, "cm": cm,
                "returncode": proc.returncode, "message": "",
                "conditions": cond}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_xfoil_single_point(af: Airfoil, conditions: Any, alpha_deg: float,
                           timeout_s: float = DEFAULT_TIMEOUT_S,
                           work_dir: Path | None = None) -> dict[str, Any]:
    """补充计算单个指定迎角，避免设计迎角落在扫角范围外时用边界点冒充。"""
    if not isinstance(af, Airfoil):
        raise TypeError("需要 Airfoil 对象")
    cond = normalize_conditions(conditions)
    own_dir = work_dir is None
    work = (_ascii_work_dir() / uuid.uuid4().hex[:10]) if own_dir else (Path(work_dir) / f"pt_{uuid.uuid4().hex[:10]}")
    try:
        work.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"XFOIL 工作目录不可用: {exc}") from exc
    try:
        local_exe = _copy_exe(work)
        tag = uuid.uuid4().hex[:10]
        dat_name = f"af_{tag}.dat"
        pol_name = f"pol_{tag}.txt"
        af.resample(141).save(work / dat_name)
        command_lines = []
        if os.name == "nt":
            command_lines.extend(["plop", "g", ""])
        command_lines.extend([
            f"load {dat_name}",
            "pane",
            "oper",
            f"visc {cond['reynolds']:.6g}",
            f"mach {cond['mach']:.6g}",
            "vpar",
            f"n {cond['ncrit']:.4g}",
            "",
            "iter 120",
            "pacc", pol_name, "",
            f"alfa {float(alpha_deg):.3f}",
            "pacc",
            "",
            "quit",
        ])
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "errors": "replace",
            "encoding": "utf-8",
            "cwd": str(work),
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(_xfoil_command(local_exe), **popen_kwargs)
        try:
            proc.communicate(input="\n".join(command_lines), timeout=max(4.0, float(timeout_s)))
        except subprocess.TimeoutExpired as exc:
            try:
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except OSError:
                pass
            raise TimeoutError(f"XFOIL 单点补算超时（{timeout_s:.0f}s）") from exc
        pol_abs = work / pol_name
        if not pol_abs.is_file() or pol_abs.stat().st_size == 0:
            raise RuntimeError(f"XFOIL 未在设计迎角 α={float(alpha_deg):.2f}° 收敛")
        alpha, cl, cd, cm = _parse_polar(pol_abs)
        if len(alpha) < 1:
            raise RuntimeError(f"XFOIL 设计迎角 α={float(alpha_deg):.2f}° 无有效数据点")
        return {"ok": True, "alpha": alpha, "cl": cl, "cd": cd, "cm": cm}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _parse_polar(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    rows: list[list[float]] = []
    text = path.read_text(encoding="utf-8", errors="replace")
    for ln in text.splitlines():
        s = ln.strip()
        if not s or not re.match(r"^[-+]?\d", s):
            continue
        parts = s.split()
        if len(parts) < 5:
            continue
        try:
            vals = [float(v) for v in parts[:5]]
        except ValueError:
            continue
        rows.append(vals)
    if not rows:
        return (np.array([]), np.array([]), np.array([]), np.array([]))
    arr = np.asarray(rows, dtype=float)
    alpha = arr[:, 0]
    order = np.argsort(alpha)
    arr = arr[order]
    # 去重迎角
    keep = np.concatenate([[True], np.diff(arr[:, 0]) > 1e-9])
    arr = arr[keep]
    return arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 4]


def _sanitize_polar(alpha, cl, cd, cm, reynolds: float):
    alpha = np.asarray(alpha, float)
    cl = np.asarray(cl, float)
    cd = np.asarray(cd, float)
    cm = np.asarray(cm, float)
    keep = np.isfinite(alpha) & np.isfinite(cl) & np.isfinite(cd) & np.isfinite(cm)
    cd_floor = 0.85 * 1.328 / max(np.sqrt(max(reynolds, 1.0)), 1.0)
    keep &= (cd > cd_floor) & (cd < 0.5)
    keep &= (np.abs(cl) < 3.5) & (np.abs(cm) < 1.2)
    idx = np.where(keep)[0]
    if len(idx) >= 3:
        order = idx[np.argsort(alpha[idx])]
        a = alpha[order]
        c = cl[order]
        for k in range(1, len(order) - 1):
            span = a[k + 1] - a[k - 1]
            if abs(span) < 1e-9:
                continue
            w = (a[k] - a[k - 1]) / span
            interp = c[k - 1] * (1 - w) + c[k + 1] * w
            spike_tol = max(0.30, 0.12 * abs(span))
            if abs(c[k] - interp) > spike_tol:
                keep[order[k]] = False
    return alpha[keep], cl[keep], cd[keep], cm[keep], int(len(alpha) - keep.sum())


def metrics_from_polar(alpha, cl, cd, cm, conditions: dict[str, float],
                       *, already_sanitized: bool = False) -> dict[str, Any]:
    """极线 → 工程指标（设计点/CLmax/LDmax/CDmin）。"""
    cond = normalize_conditions(conditions)
    if already_sanitized:
        a = np.asarray(alpha, float)
        c_l = np.asarray(cl, float)
        c_d = np.asarray(cd, float)
        c_m = np.asarray(cm, float)
        removed = 0
    else:
        a, c_l, c_d, c_m, removed = _sanitize_polar(
            alpha, cl, cd, cm, cond["reynolds"])
    if len(a) < 3:
        return {"ok": False, "message": "极线有效点不足", "removed": removed}
    order = np.argsort(a)
    a, c_l, c_d, c_m = a[order], c_l[order], c_d[order], c_m[order]
    ld = np.clip(np.where(c_d > 1e-8, c_l / np.maximum(c_d, 1e-8), 0.0),
                 -ALD_CAP, ALD_CAP)
    design = float(cond["design_alpha"])
    a_min, a_max = float(a[0]), float(a[-1])
    in_range = (a_min - 1e-6) <= design <= (a_max + 1e-6)
    i_cl = int(np.argmax(c_l))
    j_ld = int(np.argmax(ld))
    metrics = {
        "cl_design": round(float(np.interp(design, a, c_l)), 6) if in_range else None,
        "cd_design": round(float(np.interp(design, a, c_d)), 6) if in_range else None,
        "cm_design": round(float(np.interp(design, a, c_m)), 6) if in_range else None,
        "ld_design": round(float(np.interp(design, a, ld)), 4) if in_range else None,
        "cl_max": round(float(c_l[i_cl]), 6),
        "alpha_clmax": round(float(a[i_cl]), 4),
        "ld_max": round(float(ld[j_ld]), 4),
        "alpha_ldmax": round(float(a[j_ld]), 4),
        "cd_min": round(float(np.min(c_d)), 6),
        "design_alpha_requested": round(design, 4),
        "design_alpha_effective": round(design, 4) if in_range else None,
        "design_point_available": bool(in_range),
    }
    return {"ok": True, "metrics": metrics, "removed": removed}


def analyze_airfoil(af: Airfoil, conditions: Any = None,
                    timeout_s: float = DEFAULT_TIMEOUT_S) -> dict[str, Any]:
    """计算翼型极线与指标；任何失败返回 ok=False + warnings（不抛异常）。"""
    t0 = time.perf_counter()
    warnings: list[str] = []
    # 兼容 AirfoilAnalyzeRequest.model_dump()：{name, coords, conditions}
    raw_af = _as_dict(af) if not isinstance(af, Airfoil) else {}
    if conditions is None and raw_af.get("conditions") is not None:
        conditions = raw_af.get("conditions")
    cond = normalize_conditions(conditions)
    empty_polar = {"alpha": [], "cl": [], "cd": [], "cm": [], "ld": []}
    if not isinstance(af, Airfoil):
        try:
            if isinstance(af, (list, tuple)):
                af = airfoil_core.from_coords(af)
            elif raw_af.get("coords"):
                af = airfoil_core.from_coords(raw_af.get("coords"),
                                              name=str(raw_af.get("name") or "airfoil"))
            elif raw_af.get("dat") or raw_af.get("text"):
                af = airfoil_core.parse_dat_text(
                    str(raw_af.get("dat") or raw_af.get("text")),
                    name=str(raw_af.get("name") or "airfoil"))
            else:
                raise TypeError("需要 Airfoil 对象")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "polar": empty_polar, "metrics": {},
                    "conditions": cond,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "warnings": [f"无效翼型: {exc}"], "message": "无效翼型"}
    key = (af.geometry_hash(), round(cond["reynolds"], 1), round(cond["mach"], 4),
           round(cond["ncrit"], 2), round(cond["alpha_start"], 2),
           round(cond["alpha_end"], 2), round(cond["alpha_step"], 3),
           round(cond["design_alpha"], 3))
    with _POLAR_CACHE_LOCK:
        cached = _POLAR_CACHE.get(key)
        cached_copy = copy.deepcopy(cached) if cached is not None else None
    if cached_copy is not None:
        cached_copy["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        cached_copy["cached"] = True
        return cached_copy
    attempts = [cond]
    # 一些高弯度/低雷诺数翼型在负迎角起始点不收敛，XFOIL 会整条 aseq 无输出。
    # 自动用较窄的正迎角范围重试，成功后把有效范围写入结果并提示。
    relaxed = dict(cond)
    relaxed["alpha_start"] = max(0.0, min(2.0, cond["alpha_start"]))
    relaxed["alpha_end"] = min(12.0, max(relaxed["alpha_start"] + 4.0, cond["alpha_end"]))
    relaxed["alpha_step"] = max(0.5, cond["alpha_step"])
    if relaxed != cond:
        attempts.append(relaxed)
    if cond["mach"] > 0:
        relaxed_zero_mach = dict(relaxed)
        relaxed_zero_mach["mach"] = 0.0
        attempts.append(relaxed_zero_mach)
    raw = None
    used_cond = cond
    attempt_errors: list[str] = []
    for idx, attempt_cond in enumerate(attempts):
        try:
            raw = run_xfoil_polar(af, attempt_cond, timeout_s=max(4.0, float(timeout_s)))
            used_cond = attempt_cond
            break
        except Exception as exc:  # noqa: BLE001
            attempt_errors.append(f"{type(exc).__name__}: {exc}")
    if raw is None:
        warnings.append("XFOIL 计算失败: " + "；".join(attempt_errors[-3:]))
        return {"ok": False, "polar": empty_polar, "metrics": {},
                "conditions": {k: round(float(v), 6) for k, v in cond.items()},
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "warnings": warnings, "message": "XFOIL 未收敛",
                "condition_attempts": [{k: round(float(v), 6) for k, v in c.items()} for c in attempts]}
    if used_cond is not cond and used_cond != cond:
        warnings.append(
            f"原始迎角范围 {cond['alpha_start']:.1f}°~{cond['alpha_end']:.1f}° 未收敛，"
            f"已自动使用 {used_cond['alpha_start']:.1f}°~{used_cond['alpha_end']:.1f}°、Mach {used_cond['mach']:.3g} 重算")
    try:
        alpha, cl, cd, cm = raw["alpha"], raw["cl"], raw["cd"], raw["cm"]
        alpha_c, cl_c, cd_c, cm_c, removed_cnt = _sanitize_polar(
            alpha, cl, cd, cm, used_cond["reynolds"])
        design_req = float(cond["design_alpha"])
        design_source = "sweep"
        if len(alpha_c) and not (float(np.min(alpha_c)) - 1e-6 <= design_req <= float(np.max(alpha_c)) + 1e-6):
            try:
                pt = run_xfoil_single_point(af, used_cond, design_req, timeout_s=min(15.0, max(6.0, float(timeout_s))))
                ap_m = np.concatenate([alpha_c, pt["alpha"]])
                cl_m = np.concatenate([cl_c, pt["cl"]])
                cd_m = np.concatenate([cd_c, pt["cd"]])
                cm_m = np.concatenate([cm_c, pt["cm"]])
                order_m = np.argsort(ap_m)
                ap_m, cl_m, cd_m, cm_m = ap_m[order_m], cl_m[order_m], cd_m[order_m], cm_m[order_m]
                uniq = np.concatenate([[True], np.diff(ap_m) > 1e-9])
                ap_c2, cl_c2, cd_c2, cm_c2, _ = _sanitize_polar(
                    ap_m[uniq], cl_m[uniq], cd_m[uniq], cm_m[uniq], used_cond["reynolds"])
                if len(ap_c2) and np.any(np.abs(ap_c2 - design_req) <= 1e-3):
                    alpha_c, cl_c, cd_c, cm_c = ap_c2, cl_c2, cd_c2, cm_c2
                    design_source = "supplemental_point"
                    warnings.append(f"设计迎角 {design_req:.2f}° 超出原扫角范围，已单独补算该点")
                else:
                    design_source = "missing"
                    warnings.append(f"设计迎角 {design_req:.2f}° 补算结果未通过合理性校验，设计点指标标记为缺失")
            except Exception as pt_exc:  # noqa: BLE001
                design_source = "missing"
                warnings.append(f"设计迎角 {design_req:.2f}° 超出扫角范围且补算失败（{pt_exc}），设计点指标标记为缺失")
        cond_for_metrics = dict(used_cond)
        cond_for_metrics["design_alpha"] = design_req
        m = metrics_from_polar(alpha_c, cl_c, cd_c, cm_c, cond_for_metrics, already_sanitized=True)
        if not m.get("ok"):
            raise RuntimeError(str(m.get("message") or "极线无有效点"))
        metrics = dict(m["metrics"])
        metrics["design_point_source"] = design_source if metrics.get("design_point_available") else "missing"
        total_removed = int(removed_cnt)
        if total_removed:
            warnings.append(f"已剔除 {total_removed} 个异常极线数据点")
        ld = np.clip(np.where(cd_c > 1e-8, cl_c / np.maximum(cd_c, 1e-8), 0.0),
                     -ALD_CAP, ALD_CAP)
        polar = {
            "alpha": [round(float(v), 4) for v in alpha_c],
            "cl": [round(float(v), 6) for v in cl_c],
            "cd": [round(float(v), 6) for v in cd_c],
            "cm": [round(float(v), 6) for v in cm_c],
            "ld": [round(float(v), 4) for v in ld],
        }
        result = {
            "ok": True, "polar": polar, "metrics": metrics,
            "conditions": {k: round(float(v), 6) for k, v in used_cond.items()},
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "warnings": warnings, "message": "",
            "xfoil": str(xfoil_path()),
        }
        with _POLAR_CACHE_LOCK:
            if len(_POLAR_CACHE) >= _MAX_CACHE:
                _POLAR_CACHE.pop(next(iter(_POLAR_CACHE)))
            _POLAR_CACHE[key] = copy.deepcopy(result)
        return result
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"XFOIL 计算失败: {type(exc).__name__}: {exc}")
        return {"ok": False, "polar": empty_polar, "metrics": {},
                "conditions": {k: round(float(v), 6) for k, v in cond.items()},
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "warnings": warnings, "message": str(exc)}


def status() -> dict[str, Any]:
    """XFOIL 可用性 / 路径 / 翼型库数量。"""
    exe = xfoil_path()
    lib = airfoil_core.library_dir()
    try:
        lib_count = len(list(lib.glob("*.dat"))) if lib.is_dir() else 0
    except OSError:
        lib_count = 0
    ok = exe.is_file()
    return {
        "ok": ok,
        "available": ok,
        "xfoil_path": str(exe),
        "xfoil_exists": exe.is_file(),
        "library_dir": str(lib),
        "library_count": lib_count,
        "message": "ok" if ok else f"未找到 xfoil.exe: {exe}",
    }


def available() -> dict[str, Any]:
    """`status()` 的别名（便于与其它模块的 available() 约定保持一致）。"""
    return status()


__all__ = [
    "DEFAULT_XFOIL_EXE",
    "DEFAULT_TIMEOUT_S",
    "xfoil_path",
    "status",
    "available",
    "normalize_conditions",
    "run_xfoil_polar",
    "metrics_from_polar",
    "analyze_airfoil",
]
