# -*- coding: utf-8 -*-
"""翼型库与雷诺数/马赫数敏感自动选型。

数据来源优先级：
1. 环境变量 ``OPENVSP_AIRFOIL_LIBRARY`` 指向的 JSON；
2. ``%LOCALAPPDATA%/OpenVSP-R2/airfoils/profili_library.json``（本机授权 Profili 缓存）；
3. ``ai/data/profili_library.json``（开发者本机导入，打包时排除）；
4. 程序内置的公开翼型（NACA 4/5/6 系 + Clark Y + SD7062 + MH60，可离线使用）。
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .vsp_bridge import standard_atmosphere

_CACHE: dict[str, Any] | None = None
_CACHE_PATH: str | None = None

# 精确词边界模式（避免 "mh " 误中滑翔机高弯度 MH32、"e " 误中任意 e 结尾词、"rg" 误中 "large"）
_REFLEX_REGEX = re.compile(
    r"(?:\breflex\b|\btailless\b|\bhorten\b|\bzagi\d*\b|\bs5010\b|\bplank\b"
    r"|\bmh[\s-]?(?:45|60|61|62|64|78)\b|\bhs[\s-]?\d|\bpw[\s-]?\d"
    r"|\beh[\s-]?\d|\beppler[\s-]?e?(?:184|186|230)\b|\bfauvel\b)",
    re.IGNORECASE,
)
_PURPOSE_REGEX = {
    "flying_wing": _REFLEX_REGEX,
    "high_speed": re.compile(
        r"(?:\b64a|\b65a|6-series|6\s+series|\bnaca\s*6[345]|\bnaca\s*16|\blaminar\b"
        r"|\bnlf\b|\brg[\s-]?\d{2}\b|\bhn[\s-]?\d|\bmg[\s-]?\d|\bhd[\s-]?\d)",
        re.IGNORECASE,
    ),
    "low_re": re.compile(
        r"(?:\bag[\s-]?\d{2}\b|\bsd[\s-]?\d{4}\b|\bclark[\s-]?y\b|\bs1223\b"
        r"|\bgoe[\s-]?\d|\bsg[\s-]?604|\bdae[\s-]?\d|\beppler[\s-]?e?(?:387|374|423|332)\b|\bfx[\s-]?63)",
        re.IGNORECASE,
    ),
    "endurance": re.compile(
        r"(?:\bsd[\s-]?70\d{2}\b|\bag[\s-]?\d{2}\b|\bmh[\s-]?32\b|\bfx[\s-]?6[0123]"
        r"|\bnaca\s*6[45]|\bdae[\s-]?\d|\beppler|\blaminar\b|\bsg[\s-]?604)",
        re.IGNORECASE,
    ),
}


def _candidate_paths() -> list[Path]:
    paths: list[Path] = []
    env = os.environ.get("OPENVSP_AIRFOIL_LIBRARY")
    if env:
        paths.append(Path(env))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        paths.append(Path(local) / "OpenVSP-R2" / "airfoils" / "profili_library.json")
    paths.append(Path(__file__).resolve().parent.parent / "data" / "profili_library.json")
    return paths


def _cosine_x(n_pts: int = 41) -> list[float]:
    return [0.5 * (1.0 - math.cos(math.pi * i / (n_pts - 1))) for i in range(n_pts)]


def _naca_thickness(x: float, t: float) -> float:
    # 闭合后缘系数 -0.1036，余弦分布保证前缘曲率精度
    return 5.0 * t * (
        0.2969 * math.sqrt(max(x, 0.0))
        - 0.1260 * x
        - 0.3516 * x * x
        + 0.2843 * (x ** 3)
        - 0.1036 * (x ** 4)
    )


def _build_parametric_airfoil(
    name: str,
    thickness_pct: float,
    camber_pct: float,
    camber_pos_pct: float,
    *,
    reflex_pct: float = 0.0,
    source: str = "builtin-parametric",
) -> dict[str, Any]:
    t = max(0.04, min(thickness_pct / 100.0, 0.30))
    m = camber_pct / 100.0
    p = max(0.15, min(camber_pos_pct / 100.0, 0.65)) if abs(m) > 1e-6 else 0.4
    r = reflex_pct / 100.0
    upper: list[list[float]] = []
    lower: list[list[float]] = []
    for x in _cosine_x(45):
        yt = _naca_thickness(x, t)
        if abs(m) <= 1e-9:
            yc = 0.0
            dy = 0.0
        elif x < p:
            yc = m / (p * p) * (2.0 * p * x - x * x)
            dy = 2.0 * m / (p * p) * (p - x)
        else:
            yc = m / ((1.0 - p) ** 2) * ((1.0 - 2.0 * p) + 2.0 * p * x - x * x)
            dy = 2.0 * m / ((1.0 - p) ** 2) * (p - x)
        if abs(r) > 1e-9 and x > 0.5:
            # 后缘轻微反弯反射（飞翼配平）
            s = (x - 0.5) / 0.5
            yc += r * (s ** 2) * (1.0 - 0.5 * s)
            dy += r * (2.0 * s - 1.5 * s * s) / 0.5
        theta = math.atan(dy)
        xu = max(0.0, min(1.0, x - yt * math.sin(theta)))
        yu = yc + yt * math.cos(theta)
        xl = max(0.0, min(1.0, x + yt * math.sin(theta)))
        yl = yc - yt * math.cos(theta)
        upper.append([round(xu, 5), round(yu, 5)])
        lower.append([round(xl, 5), round(yl, 5)])
    return {
        "id": 0,
        "name": name,
        "thickness_pct": round(t * 100.0, 2),
        "camber_pct": round(camber_pct, 2),
        "camber_pos_pct": round(camber_pos_pct if abs(m) > 1e-6 else 0.0, 1),
        "reflex": abs(r) > 1e-9,
        "upper": upper,
        "lower": lower,
        "source": source,
    }


def _naca4(name: str) -> dict[str, Any] | None:
    digits = re.sub(r"\D", "", name)
    if len(digits) != 4:
        return None
    m = int(digits[0])
    p = int(digits[1]) * 10.0 if int(digits[1]) > 0 else 40.0
    t = int(digits[2:])
    if t <= 0 or t > 30:
        return None
    return _build_parametric_airfoil(f"NACA{digits}", float(t), float(m), p, source="builtin-naca4")


def _naca5_or_6(name: str) -> dict[str, Any] | None:
    digits = re.sub(r"\D", "", name)
    if len(digits) == 5:
        t = int(digits[-2:])
        if t <= 0 or t > 30:
            return None
        # NACA 64012 / 65012 对称层流翼型（第 3 位为 0）
        if digits[0] == "6" and digits[2] == "0":
            return _build_parametric_airfoil(f"NACA{digits}", float(t), 0.0, 0.0, source="builtin-naca6")
        # NACA 230xx 等 5 位翼型（标准中弧线近似：前移弯度位置 15%c，约 1.84% 弯度）
        cl_i = int(digits[0]) * 0.15
        camber_pct = round(cl_i * 6.1, 2)  # NACA23012 -> cl_i=0.3 -> ~1.83%
        camber_pos = max(10.0, min(int(digits[1:3]) / 2.0, 30.0))
        return _build_parametric_airfoil(f"NACA{digits}", float(t), camber_pct, camber_pos, source="builtin-naca5")
    if len(digits) == 6 and digits[0] == "6":
        t = int(digits[-2:])
        if t <= 0 or t > 30:
            return None
        cl_i = int(digits[3]) * 0.1
        return _build_parametric_airfoil(f"NACA{digits}", float(t), round(cl_i * 5.5, 2), 45.0, source="builtin-naca6")
    return None


def _builtin_library() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for name in ("NACA0009", "NACA0012", "NACA2412", "NACA4412", "NACA4415"):
        item = _naca4(name)
        if item:
            result.append(item)
    for name in ("NACA23012", "NACA64012", "NACA65012"):
        item = _naca5_or_6(name)
        if item:
            result.append(item)
    # 常用经典翼型参数近似（离线无 Profili 库时兜底可用）
    result.append(_build_parametric_airfoil("Clark Y", 11.7, 3.4, 42.0, source="builtin-classic"))
    result.append(_build_parametric_airfoil("SD7062", 14.0, 3.9, 38.8, source="builtin-classic"))
    result.append(_build_parametric_airfoil("MH 60", 10.1, 1.8, 30.0, reflex_pct=0.55, source="builtin-classic"))
    result.append(_build_parametric_airfoil("MH 45", 9.85, 1.6, 28.0, reflex_pct=0.45, source="builtin-classic"))
    result.append(_build_parametric_airfoil("S5010", 9.8, 2.2, 26.0, reflex_pct=0.50, source="builtin-classic"))
    return result


def load_library(force: bool = False) -> dict[str, Any]:
    global _CACHE, _CACHE_PATH
    if _CACHE is not None and not force:
        return _CACHE
    for path in _candidate_paths():
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("airfoils") if isinstance(data, dict) else data
            if not isinstance(items, list) or not items:
                continue
            clean = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                upper = item.get("upper") or []
                lower = item.get("lower") or []
                if len(upper) < 8 or len(lower) < 8:
                    continue
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                name_u = name.upper()
                is_reflex = any(
                    name_u.startswith(p)
                    for p in ("MH 45", "MH45", "MH 60", "MH60", "MH 61", "MH61", "MH 62", "MH62",
                              "MH 78", "MH78", "S5010", "S5020", "HS", "PW", "E184", "E186", "ZAGI", "EH")
                )
                clean.append({
                    "id": item.get("id"),
                    "name": name,
                    "thickness_pct": float(item.get("thickness_pct") or 0.0),
                    "camber_pct": float(item.get("camber_pct") or 0.0),
                    "camber_pos_pct": float(item.get("camber_pos_pct") or 0.0),
                    "reflex": is_reflex,
                    "upper": [[float(p[0]), float(p[1])] for p in upper if len(p) >= 2],
                    "lower": [[float(p[0]), float(p[1])] for p in lower if len(p) >= 2],
                    "source": "profili-local",
                })
            if clean:
                _CACHE = {"path": str(path), "items": clean,
                          "source": data.get("source") if isinstance(data, dict) else ""}
                _CACHE_PATH = str(path)
                return _CACHE
        except Exception:
            continue
    _CACHE = {"path": "", "items": _builtin_library(), "source": "builtin"}
    _CACHE_PATH = ""
    return _CACHE


def library_info() -> dict[str, Any]:
    lib = load_library()
    return {"path": lib["path"], "count": len(lib["items"]), "source": lib["source"]}


def find_airfoil(name: str) -> dict[str, Any] | None:
    query = str(name or "").strip().lower()
    if not query:
        return None
    items = load_library()["items"]
    for item in items:
        if item["name"].lower() == query:
            return item
    compact = re.sub(r"[\s_\-]+", "", query)
    for item in items:
        if re.sub(r"[\s_\-]+", "", item["name"].lower()) == compact:
            return item
        if item["name"].lower().startswith(query + " "):
            return item
    # 内置经典翼型回退（即使主库来自 Profili 但未含该别名）
    for item in _builtin_library():
        if item["name"].lower() == query or re.sub(r"[\s_\-]+", "", item["name"].lower()) == compact:
            return item
    if re.search(r"\d{4,6}", name or ""):
        return _naca4(name) or _naca5_or_6(name)
    return None


def estimate_conditions(spec: Any, geometry: dict[str, Any] | None = None) -> dict[str, float]:
    altitude = float(getattr(spec, "altitude_m", 0.0) or 0.0)
    velocity = float(getattr(spec, "speed_cruise_ms", 0.0) or 0.0)
    mac = 0.0
    if geometry:
        sizing = geometry.get("sizing") or {}
        wing = geometry.get("wing") or {}
        mac = float(sizing.get("mac_m") or wing.get("root_chord_m") or 0.0)
    atm = standard_atmosphere(altitude)
    rho = atm["density_kgm3"]
    mu = atm["viscosity_pas"]
    sound = atm["sound_speed_ms"]
    reynolds = rho * max(velocity, 0.1) * max(mac, 0.05) / max(mu, 1e-12)
    mach = velocity / max(sound, 1e-6)
    return {"density_kgm3": rho, "viscosity": mu, "sound_speed_ms": sound,
            "reynolds": reynolds, "mach": mach, "mac_m": mac,
            "velocity_ms": velocity, "altitude_m": altitude}


def classify_purpose(spec: Any, conditions: dict[str, float]) -> str:
    config = str(getattr(spec, "configuration", "") or "")
    if config == "flying_wing":
        return "flying_wing"
    if conditions["mach"] >= 0.38 or conditions["velocity_ms"] >= 90.0:
        return "high_speed"
    if conditions["reynolds"] < 180000.0:
        return "low_re"
    mission = (getattr(spec, "requirement_set", None) or {}).get("mission_profile") or {}
    if mission.get("objective_priority") == "endurance":
        return "endurance"
    if mission.get("objective_priority") == "speed":
        return "high_speed"
    ar = float(getattr(spec, "aspect_ratio", 0.0) or 0.0)
    if config in ("conventional", "vtail") and conditions["velocity_ms"] <= 45.0 and ar >= 10.0:
        return "endurance"
    return "general"


def _keyword_hit(name: str, purpose: str) -> bool:
    pat = _PURPOSE_REGEX.get(purpose)
    return bool(pat and pat.search(name))


def _score(item: dict[str, Any], purpose: str, conditions: dict[str, float]) -> tuple[float, str]:
    t = float(item["thickness_pct"])
    c = float(item["camber_pct"])
    reynolds = max(1e4, float(conditions.get("reynolds") or 250000.0))
    mach = max(0.0, float(conditions.get("mach") or 0.1))

    targets = {
        "flying_wing": (10.0, 1.8),
        "high_speed": (8.5, 1.2),
        "low_re": (11.5, 3.8),
        "endurance": (12.0, 3.3),
        "general": (11.5, 2.8),
    }
    target_t, target_c = targets.get(purpose, (11.5, 2.8))

    # 雷诺数与马赫数连续物理调制目标厚度与弯度
    re_log = math.log10(reynolds)
    if purpose != "flying_wing":
        if mach >= 0.30:
            # 高马赫连续压低厚度和弯度以推迟临界马赫数
            m_excess = min(mach - 0.30, 0.45)
            target_t = max(6.5, target_t - 7.5 * m_excess)
            target_c = max(0.6, target_c - 4.0 * m_excess)
        elif re_log < 5.2:  # Re < 1.6e5 低雷诺数需要更温和层流分离特性与适中弯度
            low_factor = min(5.2 - re_log, 0.8)
            target_t = max(8.5, target_t - 1.5 * low_factor)
            target_c = min(4.5, target_c + 1.0 * low_factor)
        elif re_log > 6.0:  # Re > 1e6 高雷诺数降低不必要弯度减少零升阻力
            hi_factor = min(re_log - 6.0, 1.0)
            target_c = max(1.2, target_c - 0.9 * hi_factor)

    score = 100.0 - 2.4 * abs(t - target_t) - 7.5 * abs(c - target_c)
    reasons = [
        f"t/c={t:.1f}% (目标{target_t:.1f}%@Re={reynolds:.0e},Ma={mach:.2f})",
        f"camber={c:.1f}% (目标{target_c:.1f}%)",
    ]

    # 马赫与雷诺数专项惩罚
    if mach >= 0.40:
        if t > 11.5:
            score -= (t - 11.5) * 6.0
            reasons.append("高马赫厚度偏大")
        if c > 2.5:
            score -= (c - 2.5) * 10.0
            reasons.append("高马赫弯度偏大")
    if reynolds < 150000.0:
        if t > 14.0:
            score -= (t - 14.0) * 4.0
            reasons.append("低 Re 过厚易层流分离")
        if t < 7.5:
            score -= 18.0
            reasons.append("低 Re 过薄")
    if reynolds >= 1.0e6 and _PURPOSE_REGEX["high_speed"].search(item["name"]):
        score += 10.0
        reasons.append("适合高 Re 层流低阻")
    if reynolds < 1.8e5 and _PURPOSE_REGEX["low_re"].search(item["name"]):
        score += 12.0
        reasons.append("适合低 Re 工况")

    if _keyword_hit(item["name"], purpose):
        score += 16.0
        reasons.append("系列匹配任务")

    if purpose == "flying_wing":
        if _REFLEX_REGEX.search(item["name"]) or item.get("reflex"):
            score += 32.0
            reasons.append("无尾/飞翼反射翼型系列")
        if c > 3.2:
            score -= 18.0
            reasons.append("弯度偏高，飞翼配平不利")
    elif purpose == "high_speed":
        if t > 13.0:
            score -= 28.0
        if c > 3.0:
            score -= 20.0
    elif purpose == "low_re":
        if t < 8.0:
            score -= 18.0
        if c < 1.5:
            score -= 12.0

    low_name = item["name"].lower()
    if "joukow" in low_name:
        score -= 25.0
        reasons.append("Joukowski 理论翼型工程性弱")
    if t > 18.0 or c > 8.0:
        score -= 20.0
    return score, "; ".join(reasons)


def shortlist(purpose: str = "", reynolds: float | None = None,
              mach: float | None = None, count: int = 10,
              thickness_min: float | None = None,
              thickness_max: float | None = None) -> dict[str, Any]:
    purpose = purpose or "general"
    if purpose not in _PURPOSE_REGEX and purpose != "general":
        purpose = "general"
    items = load_library()["items"]
    conditions = {
        "mach": float(mach) if mach is not None else 0.1,
        "reynolds": float(reynolds) if reynolds is not None else 250000.0,
    }
    scored = []
    for item in items:
        t = float(item["thickness_pct"])
        if thickness_min is not None and t < thickness_min:
            continue
        if thickness_max is not None and t > thickness_max:
            continue
        score, reason = _score(item, purpose, conditions)
        scored.append((score, item, reason))
    scored.sort(key=lambda row: row[0], reverse=True)
    result = []
    for score, item, reason in scored[:max(1, int(count))]:
        result.append({
            "name": item["name"],
            "thickness_pct": round(float(item["thickness_pct"]), 2),
            "camber_pct": round(float(item["camber_pct"]), 2),
            "camber_pos_pct": round(float(item["camber_pos_pct"]), 1),
            "score": round(score, 1),
            "reason": reason,
            "source": item.get("source", ""),
        })
    return {"ok": True, "purpose": purpose, "reynolds": reynolds, "mach": mach,
            "library": library_info(), "candidates": result}


def select_airfoil(spec: Any, geometry: dict[str, Any] | None = None,
                   logger: Any = None) -> dict[str, Any] | None:
    conditions = estimate_conditions(spec, geometry)
    purpose = classify_purpose(spec, conditions)
    result = shortlist(purpose=purpose, reynolds=conditions["reynolds"],
                       mach=conditions["mach"], count=8)
    candidates = result.get("candidates") or []
    if not candidates:
        return None
    if logger:
        logger.status(
            f"[airfoil] 自动选择: purpose={purpose}, Re={conditions['reynolds']:.0f}, "
            f"Ma={conditions['mach']:.3f}, 库={result['library']['count']} 个翼型"
            f"（来源: {result['library']['source'] or 'unknown'}）")
    chosen = dict(candidates[0])
    chosen.update({"purpose": purpose, "candidates": candidates,
                   "reynolds": round(conditions["reynolds"], 1),
                   "mach": round(conditions["mach"], 4),
                   "library_source": result["library"]["source"],
                   "library_path": result["library"]["path"]})
    if logger:
        logger.status(f"[airfoil] 选用 {chosen['name']}：{chosen['reason']}")
    return chosen


def write_selig_dat(name: str, out_dir: str | Path) -> str:
    item = find_airfoil(name)
    if item is None:
        raise ValueError(f"翼型库中找不到: {name!r}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", item["name"]).strip("_") or "airfoil"
    path = out / f"{safe}.dat"
    upper = list(item["upper"])
    lower = list(item["lower"])
    # 确保均为前缘→后缘顺序（仅按首尾 x 判断，避免排序造成前缘自交）
    if upper and upper[0][0] > upper[-1][0]:
        upper = list(reversed(upper))
    if lower and lower[0][0] > lower[-1][0]:
        lower = list(reversed(lower))
    header = re.sub(r"[^\x20-\x7E]+", " ", str(item["name"])).strip() or "airfoil"
    lines = [header]
    for x, y in reversed(upper):
        lines.append(f"{x:.6f} {y:.6f}")
    for idx, (x, y) in enumerate(lower):
        if idx == 0 and abs(x) < 1e-6:
            continue
        lines.append(f"{x:.6f} {y:.6f}")
    data = ("\n".join(lines) + "\n").encode("ascii", errors="replace")
    publish_cached_file(path, data)
    return str(path)


def publish_cached_file(path: str | Path, data: bytes, retries: int = 20) -> Path:
    """并发安全地把确定性内容写入共享缓存文件。

    多个后端进程（GUI 任务、GA、MCP）共享同一个 ASCII 临时目录。若目标已存在且内容一致，
    直接复用、不再覆盖——避免在别的进程正被 OpenVSP ReadFileAirfoil 读取时 os.replace
    触发 WinError 5 / 读到半截文件导致原生崩溃。内容不一致时原子替换并短暂重试。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    def _same() -> bool:
        try:
            return path.is_file() and path.read_bytes() == data
        except OSError:
            return False

    if _same():
        return path
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex[:6]}")
    try:
        tmp.write_bytes(data)
        last_exc: OSError | None = None
        for attempt in range(max(1, retries)):
            try:
                os.replace(tmp, path)
                return path
            except OSError as exc:  # PermissionError: 目标正被其他进程打开
                last_exc = exc
                if _same():
                    return path
                time.sleep(0.05 * (attempt + 1))
        if _same():
            return path
        raise last_exc if last_exc else OSError(f"无法写入缓存文件: {path}")
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


__all__ = ["load_library", "library_info", "find_airfoil", "shortlist",
           "select_airfoil", "estimate_conditions", "classify_purpose", "write_selig_dat"]
