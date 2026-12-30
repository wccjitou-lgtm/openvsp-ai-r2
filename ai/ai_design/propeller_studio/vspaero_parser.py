"""VSPAero 输出解析（.rotor.1 / .history / .vspaero / .groups 等）。

职责（契约 §5.2 / §6.2）
------------------------
* 解析 ``<base>.rotor.1``：时间历程表 + "Average over last full revolution" /
  "Time averaged results" 平均行 + 可选的每叶载荷表。
* 按累计方位角 ``Angle`` 自动分圈（**不硬编码每圈步数**），给出每圈平均。
* 用标准公式**独立复算** CT/CQ/CP/CT_H/CQ_H/CP_H/FOM 并与文件值交叉校验
  （T/(ρn²D⁴)、M/(ρn²D⁵)、P/(ρn³D⁵)、P=ΩM、CP=2πCQ、FOM=CT_H^1.5/(√2·CP_H)）。
* 提供 ``parse_results(base_path)``：返回 ``performance`` / ``convergence`` /
  ``geometry``（契约 §6.2 的 parse_results 返回值）。

纯文本解析，不依赖 OpenVSP API，可在任意进程/线程调用。
"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Iterable

# ------------------------------------------------------------------ 常量
# .rotor.1 时间历程列的固定顺序（第一列 Time + 21 个系数列）
ROTOR_COLUMNS = [
    "Time", "Diameter", "RPM", "Thrust", "Thrusto", "Thrusti",
    "Power", "Powero", "Poweri", "Moment", "Momento", "Momenti",
    "J", "CT", "CQ", "CP", "EtaP", "CT_H", "CQ_H", "CP_H", "FOM", "Angle",
]
# 平均行没有 Time 列（21 列）
ROTOR_AVG_COLUMNS = ROTOR_COLUMNS[1:]

# 允许的 base 后缀（用于把用户传入的各种路径归一化成 base）
_KNOWN_SUFFIXES = [
    ".rotor.1", ".rotor", ".adb.cases", ".adb", ".vspgeom", ".vspaero",
    ".vsp3", ".vkey", ".csf", ".history", ".polar", ".lod", ".groups",
    ".bem", ".log", ".txt", ".fem", ".group.0", ".group.1", ".job.log",
    ".vspaero.log", ".noise.adb", ".nam",
]

_AVG_MARKERS = (
    "Average over last full revolution",
    "Time averaged results",
    "Average Data",
)

_NUM_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eEdD][+-]?\d+)?$")


# ------------------------------------------------------------------ 基础工具
def normalize_base(path: str | os.PathLike) -> Path:
    """把 ``model`` / ``model.vsp3`` / ``model.rotor.1`` 等统一成不含扩展名的 base。"""
    p = Path(path)
    name = p.name
    lower = name.lower()
    # 从右往左尝试剥离已知后缀（处理 .adb.cases 这类双后缀）
    for suf in sorted(_KNOWN_SUFFIXES, key=len, reverse=True):
        if lower.endswith(suf) and len(name) > len(suf):
            return p.with_name(name[: -len(suf)])
    return p


def _to_float(tok: str) -> float | None:
    """宽松数值解析：支持 Fortran 的 ``1.0E+03``/``D`` 指数与 ``-nan(ind)``/``*****``。"""
    t = tok.strip().strip(",")
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        pass
    low = t.lower()
    if low in ("nan", "+nan", "-nan", "-nan(ind)", "nan(ind)", "qnan", "snan"):
        return float("nan")
    if low in ("inf", "+inf", "infinity", "+infinity"):
        return float("inf")
    if low in ("-inf", "-infinity"):
        return float("-inf")
    if not _NUM_RE.match(t.replace("D", "E").replace("d", "e")):
        return None
    try:
        return float(t.replace("D", "E").replace("d", "e"))
    except ValueError:
        return None


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _numeric_row(line: str) -> list[float] | None:
    toks = line.split()
    if len(toks) < 3:
        return None
    vals: list[float] = []
    for tok in toks:
        v = _to_float(tok)
        if v is None:
            return None
        vals.append(v)
    return vals


def _safe_float(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


# ------------------------------------------------------------------ .rotor.1
def parse_rotor_file(path: str | os.PathLike, *, revs_hint: int | None = None) -> dict[str, Any]:
    """解析 ``.rotor.1`` 文件。

    返回::

        {
          "path": str,
          "columns": [...],
          "history": [ {col: value, ...}, ... ],   # 每个时间步一行
          "average": {col: value, ...} | None,     # 最后一整圈/时间平均
          "average_source": "last_rev"|"time_avg"|"computed"|None,
          "per_rev": [ {"rev":1,"rows":N,"thrust_n":..,...}, ...],
          "steps_per_rev": int|None,
          "revs_detected": int|None,
          "blade_loads": {...} | None,             # 每叶载荷表（若存在）
        }
    """
    p = Path(path)
    text = _read_text(p)
    lines = text.splitlines()
    result: dict[str, Any] = {
        "path": str(p),
        "columns": list(ROTOR_COLUMNS),
        "history": [],
        "average": None,
        "average_source": None,
        "per_rev": [],
        "steps_per_rev": None,
        "revs_detected": None,
        "blade_loads": None,
    }

    # ---- 1) 定位列名行：首个同时包含 Time 与 Diameter/Thrust 的行
    header_idx = None
    for i, line in enumerate(lines):
        low = line.lower()
        if "time" in low and ("thrust" in low or "diameter" in low) and len(line.split()) >= 10:
            header_idx = i
            break
    if header_idx is None:
        return result

    # ---- 2) 时间历程行
    history: list[dict[str, float]] = []
    i = header_idx + 1
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            if history:      # 表格后的第一个空行 = 表格结束
                break
            continue
        low = line.lower()
        if any(m.lower() in low for m in _AVG_MARKERS) or "average loading" in low \
                or "time history of loading" in low:
            break
        vals = _numeric_row(line)
        if vals is None:
            if history:
                break
            i += 1
            continue
        if len(vals) >= 21:
            row = {col: vals[k] for k, col in enumerate(ROTOR_COLUMNS) if k < len(vals)}
            history.append(row)
        i += 1
    result["history"] = history

    # ---- 3) 平均行
    avg: dict[str, float] | None = None
    avg_source = None
    for j in range(i, len(lines)):
        low = lines[j].lower()
        marker = None
        if "average over last full revolution" in low:
            marker = "last_rev"
        elif "time averaged results" in low or "average data" in low:
            marker = "time_avg"
        if marker is None:
            continue
        # 向后找第一条纯数值行（21 列，无 Time）
        for k in range(j + 1, min(j + 6, len(lines))):
            vals = _numeric_row(lines[k])
            if vals and len(vals) >= 20:
                avg = {col: vals[n] for n, col in enumerate(ROTOR_AVG_COLUMNS) if n < len(vals)}
                avg_source = marker
                break
        if avg is not None:
            break

    # 没有显式平均行 → 用最后一圈自行平均
    per_rev = _per_rev_means(history)
    if avg is None:
        if per_rev:
            avg, avg_source = _average_rows(history, per_rev[-1]["_rows"]), "computed"
        elif history:
            avg, avg_source = _average_rows(history, history), "computed"
    result["average"] = avg
    result["average_source"] = avg_source
    # 文件里的 "Time averaged results" 是**全部时间步**平均（多圈时含起动瞬态）；
    # 末圈平均单独算出，供"最后一整圈"口径使用（契约要求）。
    result["average_last_rev"] = (
        _average_rows(history, per_rev[-1]["_rows"]) if per_rev else avg
    )

    # ---- 4) 分圈统计（用累计方位角分圈；无 Angle 时用步数推断）
    if per_rev:
        result["per_rev"] = _clean_per_rev(per_rev)
        result["steps_per_rev"] = per_rev[0]["steps_per_rev"]
        result["revs_detected"] = len(per_rev)
    else:
        # 完全无历史行时至少给 0 圈
        result["per_rev"] = []

    if revs_hint and result["revs_detected"] and result["revs_detected"] < revs_hint:
        result.setdefault("warnings", []).append(
            f"检测到 {result['revs_detected']} 圈，少于请求的 {revs_hint} 圈（求解可能提前结束）"
        )

    # ---- 5) 每叶载荷表（存在则给出摘要，供后续展向载荷图使用）
    result["blade_loads"] = _parse_blade_loads(lines, i)
    return result


def _average_rows(history: list[dict], rows: list[dict]) -> dict[str, float]:
    """对给定行集合逐列求均值（忽略 NaN）。"""
    out: dict[str, float] = {}
    for col in ROTOR_AVG_COLUMNS:
        vals = [r[col] for r in rows if col in r and math.isfinite(r[col])]
        if vals:
            out[col] = sum(vals) / len(vals)
    return out


def _per_rev_means(history: list[dict]) -> list[dict[str, Any]]:
    """按累计方位角 Angle 自动分圈并求均值。

    VSPAero 的 ``Angle`` 为累计方位角（deg），首行通常是 ``360/steps_per_rev``。
    因此第 ``k`` 圈 = ``ceil(Angle/360)``；分圈粒度 ``steps_per_rev`` 由相邻角差中位数推断，
    不硬编码 20 步/圈。
    """
    if not history:
        return []
    angles = [r.get("Angle") for r in history]
    angles_ok = all(a is not None and math.isfinite(a) for a in angles)
    rows = history
    steps_per_rev = None

    if angles_ok:
        diffs = [
            abs(angles[i + 1] - angles[i])
            for i in range(len(angles) - 1)
            if abs(angles[i + 1] - angles[i]) > 1e-9
        ]
        if diffs:
            diffs.sort()
            step_deg = diffs[len(diffs) // 2]
            if step_deg > 0:
                steps_per_rev = max(1, int(round(360.0 / step_deg)))
        # 分圈（取绝对方位角，兼容反转后桨 .rotor.2 的负 Angle）
        groups: dict[int, list[dict]] = {}
        for r in rows:
            a = abs(float(r["Angle"]))
            rev = max(1, int(math.ceil((a - 1e-9) / 360.0))) if a > 0 else 1
            groups.setdefault(rev, []).append(r)
        ordered = sorted(groups.items())
    else:
        # 无 Angle：用列数无法推断，按 Revolutions 未知 -> 全部作为第 1 圈
        ordered = [(1, rows)]

    if steps_per_rev is None:
        # 无 Angle 时用时间步数作为退路：全部行视为一圈
        steps_per_rev = len(ordered[0][1]) if ordered else None

    out: list[dict[str, Any]] = []
    for rev, rev_rows in ordered:
        if not rev_rows:
            continue
        mean = _average_rows(rows, rev_rows)
        mean["rev"] = rev
        mean["rows"] = len(rev_rows)
        mean["steps_per_rev"] = steps_per_rev
        mean["_rows"] = rev_rows
        out.append(mean)
    return out


def _clean_per_rev(per_rev: list[dict]) -> list[dict]:
    """把内部结构转成契约 §5.2 convergence.per_rev 的字段。"""
    cleaned = []
    for r in per_rev:
        clean = {
            "rev": r.get("rev"),
            "steps": r.get("rows"),
            "thrust_n": _safe_float(r.get("Thrust")),
            "power_w": _safe_float(r.get("Power")),
            "torque_nm": _safe_float(r.get("Moment")),
            "ct": _safe_float(r.get("CT")),
            "cp": _safe_float(r.get("CP")),
            "fom": _safe_float(r.get("FOM")),
        }
        # 保留原始列，便于后续画图
        clean["_raw"] = {k: v for k, v in r.items() if not k.startswith("_") and k not in clean}
        cleaned.append(clean)
    return cleaned


def _parse_blade_loads(lines: list[str], start: int) -> dict[str, Any] | None:
    """解析 ``Average loading for rotor blade`` / ``Time history of loading`` 段（可选）。

    只保留每叶平均载荷的展向表（供 report / 图表使用），时间历程表体量大且 MVP 不需要，
    只记录段数，避免内存浪费。
    """
    try:
        avg_blocks: list[dict[str, Any]] = []
        time_hist_blocks = 0
        i = start
        n = len(lines)
        while i < n:
            low = lines[i].lower()
            if "average loading for rotor blade" in low:
                # 找表头（包含 Station 的行）
                j = i + 1
                while j < n and "station" not in lines[j].lower():
                    j += 1
                if j >= n:
                    break
                header = lines[j].split()
                rows: list[dict[str, float]] = []
                k = j + 1
                while k < n:
                    if not lines[k].strip():
                        k += 1
                        continue
                    vals = _numeric_row(lines[k])
                    if vals is None or len(vals) < 8:
                        break
                    rows.append({h: vals[idx] for idx, h in enumerate(header) if idx < len(vals)})
                    k += 1
                avg_blocks.append({"columns": header, "rows": rows})
                i = k
                continue
            if "time history of loading" in low:
                time_hist_blocks += 1
            i += 1
        if not avg_blocks and not time_hist_blocks:
            return None
        return {
            "average_loading": avg_blocks,
            "time_history_blocks": time_hist_blocks,
        }
    except Exception:  # noqa: BLE001 - 载荷表是锦上添花，失败不影响性能结果
        return None


# ------------------------------------------------------------------ 配置类输出
def parse_vspaero_config(path: str | os.PathLike) -> dict[str, float]:
    """解析 ``.vspaero`` 卡（键 = 值，忽略注释）。"""
    p = Path(path)
    if not p.exists():
        return {}
    cfg: dict[str, float] = {}
    for line in _read_text(p).splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        v = _to_float(val.strip())
        if v is not None:
            cfg[key.strip()] = v
    return cfg


def parse_groups(path: str | os.PathLike) -> dict[str, Any]:
    """解析 ``.groups``（非定常旋转组定义），返回第一条转子组的字典。"""
    p = Path(path)
    if not p.exists():
        return {}
    lines = _read_text(p).splitlines()
    out: dict[str, Any] = {"n_groups": None, "groups": []}
    if lines:
        v = _to_float(lines[0].strip())
        if v is not None:
            out["n_groups"] = int(v)
    current: dict[str, Any] | None = None
    for line in lines[1:]:
        s = line.strip()
        if s.startswith("#") or not s:
            if current is not None:
                out["groups"].append(current)
                current = None
            continue
        if "=" in s:
            key, _, val = s.partition("=")
            key = key.strip()
            raw_val = val.strip()
            if current is None:
                current = {}
            if key in ("OVec", "RVec", "Velocity", "Acceleration"):
                toks = raw_val.split()
                nums = [_to_float(t) for t in toks]
                current[key] = [x for x in nums if x is not None]
            else:
                v = _to_float(raw_val)
                current[key] = v if v is not None else raw_val
            if key in ("GroupName", "NumberOfComponents"):
                current.setdefault("_name", raw_val)
        elif s.isdigit():
            # 组件 ID 行（跟在 NumberOfComponents 之后）
            if current is not None:
                current.setdefault("component_ids", []).append(int(s))
        elif current is not None:
            out["groups"].append(current)
            current = None
    if current is not None:
        out["groups"].append(current)
    return out


def parse_history_header(path: str | os.PathLike) -> dict[str, float]:
    """解析 ``.history`` 头部 ``# Name Value Units`` 段（Sref_/Cref_/Rho_/Vinf_ 等）。"""
    p = Path(path)
    if not p.exists():
        return {}
    out: dict[str, float] = {}
    for line in _read_text(p).splitlines()[:40]:
        toks = line.split()
        if len(toks) >= 2 and toks[0].endswith("_"):
            v = _to_float(toks[1])
            if v is not None:
                out[toks[0].rstrip("_")] = v
    return out


# ------------------------------------------------------------------ 公式复算
def compute_coefficients(
    *,
    thrust_n: float,
    power_w: float,
    torque_nm: float,
    rho: float,
    diameter_m: float,
    omega_rads: float,
    vinf_ms: float = 0.0,
) -> dict[str, float]:
    """由物理量独立复算所有无量纲系数（契约 §5.1/§5.2 的标准定义）。

    n = Ω/(2π) [rps]；A = πR²；R = D/2
    """
    D = max(float(diameter_m), 1e-9)
    R = D / 2.0
    om_abs = abs(float(omega_rads))
    n = om_abs / (2.0 * math.pi)
    A = math.pi * R * R
    omR = om_abs * R
    T = float(thrust_n)
    P = float(power_w)
    M = float(torque_nm)
    rho = max(float(rho), 1e-9)
    denom_t = rho * n * n * D ** 4
    denom_q = rho * n * n * D ** 5
    denom_p = rho * n ** 3 * D ** 5
    out: dict[str, float] = {
        "ct": T / denom_t if denom_t else 0.0,
        "cq": M / denom_q if denom_q else 0.0,
        "cp": P / denom_p if denom_p else 0.0,
        "ct_h": T / (rho * A * omR ** 2) if omR else 0.0,
        "cq_h": M / (rho * A * omR ** 2 * R) if omR else 0.0,
        "cp_h": P / (rho * A * omR ** 3) if omR else 0.0,
        "j": vinf_ms / (n * D) if n * D else 0.0,
    }
    out["eta_p"] = (out["j"] * out["ct"] / out["cp"]) if out["cp"] > 0 else 0.0
    # FOM 只对悬停有效，且 CT_H 必须为正、CP_H 必须为正（负号只可能来自未收敛瞬态）
    if out["cp_h"] > 0 and out["ct_h"] > 0:
        out["fom"] = out["ct_h"] ** 1.5 / (math.sqrt(2.0) * out["cp_h"])
    else:
        out["fom"] = 0.0
    return out


def _rel_err(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    try:
        if not (math.isfinite(a) and math.isfinite(b)) or b == 0:
            return None
        return (a - b) / abs(b)
    except Exception:  # noqa: BLE001
        return None


def _check(values: dict[str, Any], key: str, ref: float | None, checks: dict[str, Any]) -> None:
    err = _rel_err(_safe_float(values.get(key)), ref)
    if err is not None:
        checks[key] = round(err, 6)


# ------------------------------------------------------------------ 主入口
def parse_results(
    base_path: str | os.PathLike,
    *,
    conditions: dict[str, Any] | None = None,
    blade_count: int | None = None,
) -> dict[str, Any]:
    """解析一次 VSPAero 非定常计算的全部性能结果。

    参数
    ----
    base_path : ``runs/<id>/model`` 或不带扩展名的等价路径（也接受 ``.vsp3``/``.rotor.1``）。
    conditions : 可选，契约 §5.2 的 conditions（含 rho_kgm3/rpm/omega_rads/tip_speed_ms 等）。
    blade_count : 可选，缺省从 ``.vkey`` 的 part 数推断。

    返回::

        {"performance": {...}, "convergence": {...}, "geometry": {...}, "raw": {...}}
    """
    base = normalize_base(base_path)
    rotor_path = base.with_name(base.name + ".rotor.1")
    if not rotor_path.exists():
        # 兼容传入 model.rotor.1 的情况 + 旧命名
        alt = list(base.parent.glob(base.name + ".rotor*"))
        if alt:
            rotor_path = alt[0]
    if not rotor_path.exists():
        raise FileNotFoundError(f"未找到气动求解结果文件: {rotor_path}")

    rotor = parse_rotor_file(rotor_path)
    cfg = parse_vspaero_config(base.with_name(base.name + ".vspaero"))
    groups = parse_groups(base.with_name(base.name + ".groups"))
    hist = parse_history_header(base.with_name(base.name + ".history"))

    avg_file = rotor.get("average") or {}
    history = rotor.get("history") or []
    per_rev_raw = rotor.get("per_rev") or []
    # 平均口径：优先"最后一整圈"（契约语义）。VSPAero 7.2.2 显式时间步模式只写
    # "Time averaged results"（全部步平均），多圈时改用自行计算的末圈平均；
    # 旧版/自动步长模式若写了 "Average over last full revolution" 则直接采用。
    effective_source = rotor.get("average_source")
    if effective_source == "time_avg" and len(per_rev_raw) >= 2:
        avg = rotor.get("average_last_rev") or avg_file
        effective_source = "last_rev_computed"
    else:
        avg = avg_file

    # ---------------- 目标工况（优先用户传入 → 文件 → 默认）
    diameter_m = _safe_float((conditions or {}).get("diameter_m"))
    if diameter_m is None and groups.get("groups"):
        diameter_m = _safe_float((groups["groups"][0] or {}).get("RotorDiameter"))
    if diameter_m is None:
        diameter_m = _safe_float(avg.get("Diameter"))
    if diameter_m is None and history:
        diameter_m = _safe_float(history[-1].get("Diameter"))
    diameter_m = diameter_m or 0.0

    rpm = _safe_float(avg.get("RPM"))
    if rpm is None and history:
        rpm = _safe_float(history[-1].get("RPM"))
    omega = _safe_float((conditions or {}).get("omega_rads"))
    if not omega:
        grp = (groups.get("groups") or [{}])[0]
        omega = _safe_float(grp.get("Omega")) if grp else None
    if not omega and rpm:
        omega = rpm * 2.0 * math.pi / 60.0
    rpm = rpm or (omega * 60.0 / (2 * math.pi) if omega else 0.0)

    rho = _safe_float((conditions or {}).get("rho_kgm3"))
    if not rho:
        rho = _safe_float(cfg.get("Rho"))
    if not rho:
        rho = _safe_float(hist.get("Rho"))
    rho = rho or 1.225
    vinf = _safe_float((conditions or {}).get("vinf_ms"))
    if vinf is None:
        vinf = _safe_float(cfg.get("Vinf")) or 0.0

    if blade_count is None:
        grp_list = groups.get("groups") or []
        rotor_groups = [g for g in grp_list if isinstance(g, dict) and g.get("GeometryIsARotor") in (1, 1.0)]
        n_rotors_det = len(rotor_groups) or int(groups.get("n_groups") or 0) or 1
        blade_count = _detect_blade_count(base, rotor_count=n_rotors_det)
    # .bem（build_propeller 导出）可用于补齐叶数/弦长等几何量
    bem_sum: dict[str, Any] = {}
    bem_path = base.with_name(base.name + ".bem")
    if bem_path.exists():
        try:
            bem_sum = parse_bem_summary(bem_path)
        except Exception:  # noqa: BLE001
            bem_sum = {}
    if not blade_count:
        blade_count = bem_sum.get("num_blade")
    if not diameter_m:
        diameter_m = _safe_float(bem_sum.get("diameter_m")) or 0.0
    R = diameter_m / 2.0

    # ---------------- 性能（物理量用平均行）
    thrust_n = _safe_float(avg.get("Thrust"))
    power_w = _safe_float(avg.get("Power"))
    torque_nm = _safe_float(avg.get("Moment"))
    # J=0 悬停时平均行偶尔出现 -0.0 / 1e-19，统一清洗
    if torque_nm is not None and abs(torque_nm) < 1e-9:
        torque_nm = 0.0

    recalc = compute_coefficients(
        thrust_n=thrust_n or 0.0, power_w=power_w or 0.0, torque_nm=torque_nm or 0.0,
        rho=rho, diameter_m=diameter_m, omega_rads=omega or 0.0, vinf_ms=vinf,
    )

    # 表内值（可能缺列/NaN）
    table = {
        "ct": _safe_float(avg.get("CT")),
        "cq": _safe_float(avg.get("CQ")),
        "cp": _safe_float(avg.get("CP")),
        "eta_p": _safe_float(avg.get("EtaP")),
        "ct_h": _safe_float(avg.get("CT_H")),
        "cq_h": _safe_float(avg.get("CQ_H")),
        "cp_h": _safe_float(avg.get("CP_H")),
        "fom": _safe_float(avg.get("FOM")),
        "j": _safe_float(avg.get("J")),
    }
    checks: dict[str, Any] = {}
    for key in ("ct", "cq", "cp", "ct_h", "cq_h", "cp_h", "fom", "j"):
        _check(table, key, recalc.get(key), checks)
    # 额外关系式
    p_from_omega_m = (omega or 0.0) * (torque_nm or 0.0)
    checks["P_equals_omega_M"] = round(_rel_err(p_from_omega_m, power_w), 6) if _rel_err(p_from_omega_m, power_w) is not None else None
    cp_2pi_cq = 2.0 * math.pi * (table["cq"] if table["cq"] is not None else recalc["cq"])
    checks["CP_equals_2piCQ"] = round(_rel_err(table["cp"], cp_2pi_cq), 6) if _rel_err(table["cp"], cp_2pi_cq) is not None else None

    # 以文件表值为准（缺失时才用复算值），并统一采用复算值做二次校验
    perf: dict[str, Any] = {
        "thrust_n": thrust_n,
        "power_w": power_w,
        "torque_nm": torque_nm,
        "ct": table["ct"] if table["ct"] is not None else recalc["ct"],
        "cq": table["cq"] if table["cq"] is not None else recalc["cq"],
        "cp": table["cp"] if table["cp"] is not None else recalc["cp"],
        "eta_p": table["eta_p"] if table["eta_p"] is not None else recalc["eta_p"],
        "ct_h": table["ct_h"] if table["ct_h"] is not None else recalc["ct_h"],
        "cq_h": table["cq_h"] if table["cq_h"] is not None else recalc["cq_h"],
        "cp_h": table["cp_h"] if table["cp_h"] is not None else recalc["cp_h"],
        "fom": table["fom"] if table["fom"] is not None else recalc["fom"],
        "j": table["j"] if table["j"] is not None else recalc["j"],
        "disk_loading_pa": (thrust_n / (math.pi * R * R)) if (thrust_n is not None and R > 0) else None,
        "power_loading_nkw": (thrust_n / power_w * 1000.0) if (thrust_n and power_w and power_w > 0) else None,
        "bpf_hz": (blade_count * rpm / 60.0) if (blade_count and rpm) else None,
        "rpm": rpm,
        "omega_rads": omega,
        "diameter_m": diameter_m,
        "rho_kgm3": rho,
        "vinf_ms": vinf,
        "advance_ratio": recalc["j"],
        "verified": checks,
        "table_values": table,
        "recomputed": {k: round(v, 8) for k, v in recalc.items() if math.isfinite(v)},
    }

    # ---------------- 收敛（每圈平均）
    per_rev = rotor.get("per_rev") or []
    revs = rotor.get("revs_detected") or len(per_rev)
    steps_per_rev = rotor.get("steps_per_rev")
    last_delta_pct = None
    periodic_ok = None
    if len(per_rev) >= 2:
        a, b = per_rev[-2].get("thrust_n"), per_rev[-1].get("thrust_n")
        if a is not None and b is not None and abs(a) > 1e-9:
            last_delta_pct = round((b - a) / abs(a) * 100.0, 3)
            periodic_ok = abs(last_delta_pct) < 2.0
    if revs <= 1:
        note = "1 圈为 MVP 快速模式，未做周期收敛判定"
    elif periodic_ok is None:
        note = "圈数不足，无法判定周期收敛"
    elif periodic_ok:
        note = f"最后两圈推力差 {last_delta_pct}%（<2%），可认为接近周期收敛"
    else:
        note = f"最后两圈推力差 {last_delta_pct}%（≥2%），建议增加圈数（revs）"
    convergence = {
        "revs": revs,
        "steps_per_rev": steps_per_rev,
        "per_rev": [
            {k: v for k, v in r.items() if k in ("rev", "steps", "thrust_n", "power_w", "torque_nm", "ct", "cp", "fom")}
            for r in per_rev
        ],
        "last_rev_delta_pct": last_delta_pct,
        "periodic_ok": periodic_ok,
        "note": note,
        "average_source": effective_source,
        "time_averaged_note": (
            "文件平均行为全部时间步平均（含起动瞬态）"
            if effective_source == "last_rev_computed" else None
        ),
    }

    # ---------------- 几何摘要（解析 .bem / .vkey 可得的量）
    geometry: dict[str, Any] = {
        "diameter_m": diameter_m,
        "radius_m": R,
        "blade_count": blade_count,
        "rpm": rpm,
        "disk_area_m2": math.pi * R * R if R > 0 else None,
    }
    if bem_sum:
        geometry.update({k: v for k, v in bem_sum.items() if v is not None and k != "path"})
        geometry["bem_path"] = str(bem_path)
        # 别名（与 build_propeller 的 geometry 字段保持同名，便于调用方复用）
        if geometry.get("chord_75r_m") is None and geometry.get("chord_at_75r_m") is not None:
            geometry["chord_75r_m"] = geometry["chord_at_75r_m"]
        if geometry.get("solidity") is None and geometry.get("solidity_integral") is not None:
            geometry["solidity"] = geometry["solidity_integral"]
        # vsp3 内嵌的翼型原始名（如 "CLARK Y AIRFOIL"）单独记录；"airfoils" 显示名
        # 由 build_propeller 提供（如 ["Clark Y"]），此处不回填以免上层合并结果时
        # 用内部名覆盖显示名。
        names = _read_vsp3_airfoil_names(base)
        if names:
            geometry["airfoil_embedded_names"] = names

    return {
        "performance": perf,
        "convergence": convergence,
        "geometry": geometry,
        "raw": {
            "rotor_file": str(rotor_path),
            "average_source": effective_source,
            "file_average_source": rotor.get("average_source"),
            "time_averaged_values": avg_file if effective_source != rotor.get("average_source") else None,
            "history_steps": len(history),
            "vspaero_config": cfg,
            "groups": groups,
            "history_header": hist,
            "blade_loads": rotor.get("blade_loads"),
        },
    }


def _detect_blade_count(base: Path, *, rotor_count: int | None = None) -> int | None:
    """从 ``.vkey`` 的 part 数推断单桨叶片数（共轴多转子时按转子数平分）。"""
    p = base.with_name(base.name + ".vkey")
    if not p.exists():
        return None
    count = 0
    for line in _read_text(p).splitlines():
        toks = line.strip().split(",")
        if len(toks) >= 6 and toks[0].isdigit():
            count += 1
    if not count:
        return None
    if rotor_count and rotor_count > 1 and count % rotor_count == 0:
        return count // rotor_count
    return count


def _read_vsp3_airfoil_names(base: Path) -> list[str]:
    """从 ``model.vsp3`` XML 读取内嵌 ``FileAirfoil/AirfoilName``（若有）。"""
    p = base.with_name(base.name + ".vsp3")
    if not p.exists():
        return []
    names: list[str] = []
    for m in re.finditer(r"<AirfoilName>([^<]+)</AirfoilName>", _read_text(p)):
        name = m.group(1).strip()
        if name and name not in names:
            names.append(name)
    return names


# ------------------------------------------------------------------ BEM / 几何
def parse_bem_summary(path: str | os.PathLike) -> dict[str, Any]:
    """解析 BladeElement 导出的 ``.bem``（33 站剖面表 + 若干截面坐标）。

    格式（VSPAero 3.51.3 实测）::

        ...BEM Propeller...
        Num_Sections: 33
        Num_Blade: 4
        Diameter: 0.50800000
        Beta 3/4 (deg): 14.27
        Feather (deg): -5.73
        Center / Normal ...
        Radius/R, Chord/R, Twist (deg), Rake/R, Skew/R, Sweep, t/c, CLi, Axial, Tangential
        <每个站位一行 10 列>
        Section 0 X, Y
        ...
    """
    p = Path(path)
    text = _read_text(p)
    lines = text.splitlines()
    meta: dict[str, Any] = {"path": str(p)}
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        low = line.lower()
        if low.startswith("num_sections:"):
            v = _to_float(line.split(":", 1)[1])
            if v is not None and math.isfinite(v):
                meta["num_sections"] = int(v)
        elif low.startswith("num_blade:"):
            v = _to_float(line.split(":", 1)[1])
            if v is not None and math.isfinite(v):
                meta["num_blade"] = int(v)
        elif low.startswith("diameter:"):
            v = _to_float(line.split(":", 1)[1])
            if v is not None and math.isfinite(v):
                meta["diameter_m"] = v
        elif low.startswith("beta 3/4"):
            v = _to_float(line.split(":", 1)[1])
            if v is not None and math.isfinite(v):
                meta["beta34_deg"] = v
        elif low.startswith("feather"):
            v = _to_float(line.split(":", 1)[1])
            if v is not None and math.isfinite(v):
                meta["feather_deg"] = v
        elif low.startswith("pre_cone"):
            v = _to_float(line.split(":", 1)[1])
            if v is not None and math.isfinite(v):
                meta["precone_deg"] = v
        elif low.startswith("center:"):
            vals = [_to_float(x) for x in line.split(":", 1)[1].split(",")]
            if vals and all(v is not None and math.isfinite(v) for v in vals):
                meta["center"] = [float(v) for v in vals]
        elif low.startswith("normal:"):
            vals = [_to_float(x) for x in line.split(":", 1)[1].split(",")]
            if vals and all(v is not None and math.isfinite(v) for v in vals):
                meta["normal"] = [float(v) for v in vals]
        elif low.startswith("radius/r"):
            # 表头
            header = [h.strip() for h in line.split(",")]
            rows: list[dict[str, float]] = []
            j = i + 1
            while j < len(lines):
                if not lines[j].strip():
                    break
                toks = [t.strip() for t in lines[j].split(",")]
                vals = [_to_float(t) for t in toks]
                if not vals or any(v is None for v in vals) or len(vals) < len(header):
                    break
                rows.append({h: vals[k] for k, h in enumerate(header) if k < len(vals)})
                j += 1
            meta["sections"] = rows
            meta["columns"] = header
            i = j
            continue
        i += 1

    sections = meta.get("sections") or []
    D = meta.get("diameter_m")
    if sections and D:
        R = D / 2.0
        chords = [s.get("Chord/R", 0.0) * R for s in sections if s.get("Chord/R") is not None]
        feather = meta.get("feather_deg", 0.0)
        twists = [(s.get("Twist (deg)", 0.0) + feather) for s in sections if s.get("Twist (deg)") is not None]
        tc = [s.get("t/c", 0.0) for s in sections if s.get("t/c") is not None]
        # 实度（积分定义）：σ = B/π · ∫(c/R) d(r/R)
        rr = [s.get("Radius/R", 0.0) for s in sections]
        cr = [s.get("Chord/R", 0.0) for s in sections]
        integral = _trapz(cr, rr) if len(rr) >= 2 else 0.0
        B = meta.get("num_blade") or 0
        meta.update({
            "sections_count": len(sections),
            "chord_max_m": max(chords) if chords else None,
            "chord_mean_m": (sum(chords) / len(chords)) if chords else None,
            "chord_at_75r_m": _interp_at(rr, chords, 0.75) if chords else None,
            "twist_max_deg": max(twists) if twists else None,
            "twist_min_deg": min(twists) if twists else None,
            "twist_75r_deg": _interp_at(rr, twists, 0.75),
            "thickness_max": max(tc) if tc else None,
            "solidity_integral": (B / math.pi) * integral if B else None,
            "radius_frac_root": rr[0] if rr else None,
            "radius_frac_tip": rr[-1] if rr else None,
        })
    return meta


def _trapz(y: list[float], x: list[float]) -> float:
    total = 0.0
    for i in range(1, min(len(x), len(y))):
        total += 0.5 * (y[i] + y[i - 1]) * (x[i] - x[i - 1])
    return total


def _interp_at(xs: list[float], ys: list[float], target: float) -> float | None:
    pts = sorted(zip(xs, ys))
    if not pts:
        return None
    if target <= pts[0][0]:
        return pts[0][1]
    if target >= pts[-1][0]:
        return pts[-1][1]
    for k in range(1, len(pts)):
        x0, y0 = pts[k - 1]
        x1, y1 = pts[k]
        if x0 <= target <= x1:
            if x1 == x0:
                return y0
            return y0 + (y1 - y0) * (target - x0) / (x1 - x0)
    return None


if __name__ == "__main__":
    import json
    import sys as _sys

    if len(_sys.argv) > 1:
        print(json.dumps(parse_results(_sys.argv[1]), ensure_ascii=False, indent=2, default=str))
