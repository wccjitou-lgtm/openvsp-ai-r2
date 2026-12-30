"""OpenVSP / VSPAero 核心计算模块（契约 §6.2）。

职责
----
* :func:`openvsp_available`  —— 检查内置 OpenVSP 是否可用
* :func:`build_propeller`    —— 用 OpenVSP Python API 建立螺旋桨 PROP 几何、
  导出 ``model.vsp3``、用 ``VSPAEROComputeGeometry`` 生成 ``.vspgeom/.vkey/.csf``、
  并用 ``BladeElement`` 分析导出 ``.bem``（33 站弦长/扭转/厚度 → 几何摘要）
* :func:`run_vspaero`        —— 写 ``.vspaero``/``.groups``，以子进程运行
  ``vspaero.exe -omp N -unsteady <base>``（非定常旋转叶模式，含进度/日志/超时）
* :func:`parse_results`      —— 解析 ``.rotor.1``（性能 + 收敛 + 公式复算）
* :func:`full_forward`       —— build + run + parse 全流程

关键工程事实（本环境实测，OpenVSP 3.51.3 / VSPAero 7.2.2）
---------------------------------------------------------
1. 运行路径必须是 **纯 ASCII**（含中文路径时 ``VSPAEROComputeGeometry`` 会静默
   失败、不产出 ``.vspgeom``）。路径统一由 :mod:`app.config` 解析。
2. 只给 DegenGeom.csv 不够：vspaero 7.2.2 需要 ``.vspgeom``。生成方式是
   ``SetAnalysisInputDefaults("VSPAEROComputeGeometry")`` +
   ``ThinGeomSet=SET_ALL``（薄面/中弧面板）+ ``GeomSet=SET_NONE``；
   厚面（SET_ALL）无 Kutta 尾缘会崩溃。
3. 模型长度单位必须是米：新建模型默认是英尺（``STEPSettings.LenUnit=4``），
   必须设为 2（``LEN_M``），否则 ``.vspaero`` 的 Vref/Rho 单位与几何不一致。
4. ``.vspaero`` 里参考马赫数的键名是 **Mref**（不是 Machref，7.2.2 会报
   "Mref must be defined"）。其余键见 :func:`_write_vspaero_config`。
5. 新建 PROP 的旋转轴沿 X；``RVec=(-1,0,0)`` + 正 Omega 得到 **正推力**（实测），
   ``RVec=(1,0,0)`` 得到负推力（等效反桨）。
6. ``WriteVSPFile`` 之后建议 ``ClearVSPModel()+ReadVSPFile()`` 再
   ``ExecAnalysis``（与 GUI 行为一致，避免无输出）。
7. ``.rotor.1`` 平均行标记在 7.2.2 中是 ``Time averaged results:``，旧版本/多圈
   自动步长模式是 ``Average over last full revolution:``；解析器两者都兼容。

线程安全
--------
OpenVSP Python API 是全局单例 + 非线程安全，所有 API 调用用模块级
``threading.RLock`` 串行化；VSPAero 求解在独立子进程中进行，可与其他任务并发。
"""
from __future__ import annotations

import math
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable

from . import air
from . import airfoils
from . import config as cfg
from . import prop_profiles as profiles
from . import shape_design
from . import vspaero_parser as parser

# ------------------------------------------------------------------ 类型别名
Progress = Callable[[str, float], None]
LogFn = Callable[[str, str], None]

# ------------------------------------------------------------------ 全局状态
try:
    from ..vsp_bridge import VSP_API_LOCK as _API_LOCK
except Exception:
    _API_LOCK = threading.RLock()          # OpenVSP Python API 全局锁
_VSP_MODULE: Any = None
_VSP_LOAD_ERROR: str | None = None

VSPAERO_AXIS_SIGN = -1.0               # RVec = (sign, 0, 0)；-1 得到正推力（实测）
MODEL_NAME = "model"
VSP3_NAME = MODEL_NAME + ".vsp3"

#: OpenVSP PCurve 类型（NUM_PCURV_TYPE=4）：0=LINEAR, 1=PCHIP, 2=CEDIT, 3=APPROX_CEDIT。
#: PCHIP 插值恰好穿过控制点，能保证 .bem 中 c/R、t/c、CLi 与桨型曲线一致。
PCURVE_LINEAR = 0
PCURVE_PCHIP = 1
PCURVE_CEDIT = 2

#: 旧版全局 advanced 默认值。UI 尚未按桨型同步 AF/CLi 时，收到这两个值视为
#: "未显式覆盖"，改用桨型的 af_default / cli_ref（详见 _resolve_design_targets）。
LEGACY_DEFAULT_AF = profiles.LEGACY_DEFAULT_AF
LEGACY_DEFAULT_CLI = profiles.LEGACY_DEFAULT_CLI

#: 弦长/厚度/CLi 曲线使用 PCHIP 型；扭转曲线默认即 PCHIP（3 点）。
_PROP_CURVE_KEYS = (
    ("Chord", "chord", "crd"),
    ("Twist", "twist", "tw"),
    ("Thick", "toc", "toc"),
    ("CLI", "cli", "cli"),
)

#: 推荐的高级默认值（实测 D=0.508m/4叶/1圈20步 ≈ 4s，2 圈 ≈ 7s，远低于 6min 门槛）。
#: 取舍依据（见 :func:`recommended_advanced`）：
#: * 自由尾迹的 ``WakeIters``/``NumWakeNodes`` 是耗时主因，16/1 与 32/2 的结果差 <2%；
#: * ``Tess_U/Tess_W`` 影响几何/展向载荷分辨率（13×17 与 17×25 推力差 ~6%）；
#: * 1 圈为快速模式但有起动瞬态（FOM 可能 >1），2~3 圈后趋于物理量级。
DEFAULT_ADVANCED: dict[str, Any] = {
    "af": 115.0,
    "cli": 0.54,
    "vinf_ms": 0.0,
    "revs": 1,
    "steps_per_rev": 20,
    "wake_iters": 1,
    "wake_nodes": 16,
    "n_cpu": 16,
    "tess_u": 17,
    "tess_w": 25,
    "fixed_wake": False,
    "from_steady_state": 1,
    "hover_ramp": 1,
    "timeout_s": 900,
}


def recommended_advanced(quality: bool = False) -> dict[str, Any]:
    """返回推荐的 advanced 参数（供 config/models 默认值 / AI 工具 / 文档引用）。

    实测基准（D=0.508m、4 叶、P/D=0.6、3500rpm、500m、1 圈 20 步、16 核；
    单位：solve 时间为 vspaero 子进程秒数）：

    ======================  =======  ========  =======  =======  =======  =========
    配置                     solve_s  T(N)      CT       CP       FOM      last_rev Δ
    ======================  =======  ========  =======  =======  =======  =========
    tess13×17 wake16/1 ×1圈   1.8     76.4     0.2888   0.1104   1.12     —
    tess17×25 wake16/1 ×2圈   5.5     73.6     0.2782   0.1168   1.00     −8.8%
    tess17×25 wake16/1 ×3圈   6.8     73.4     0.2773   0.1166   1.00     −0.30% ✅
    tess17×25 wake32/2 ×1圈  12.0     81.3     0.3073   0.1182   1.15     —
    tess25×33 wake64/3 ×1圈 114.1     69.2     0.2614   0.1132   0.94     —
    ======================  =======  ========  =======  =======  =======  =========

    * ``quality=False``（MVP 快速，与契约默认一致）：1 圈 20 步，tess 17×25，
      wake 16/1，n_cpu 16 → E2E 本机 ≈ 4s（D=0.508m/4叶）；1 圈含起动瞬态，
      推力偏高、FOM 可能 >1（结果层有自动 warning）。
    * ``quality=True``（报告/质量模式）：3 圈 20 步，同网格/wake，n_cpu 16
      → 本机 ≈ 7s，末两圈推力差 <0.5%（periodic_ok=True），FOM 回落到 ~1.0
      （VLM 无粘性型阻，物理桨 FOM 约 0.6~0.8，结果层应给出"含型阻估算"折算）。
    * 耗时主因是自由尾迹的 ``wake_nodes``/``wake_iters``：16/1 与 32/2 的结果差 <2%，
      但耗时 3.8s → 11.2s；64/3 达 114s，MVP 不建议。
    """
    out = dict(DEFAULT_ADVANCED)
    if quality:
        out.update({
            "revs": 3,
            "steps_per_rev": 20,
            "tess_u": 17,
            "tess_w": 25,
            "wake_nodes": 16,
            "wake_iters": 1,
            "n_cpu": min(16, _cpu_count(20)),
        })
    return out

# 求解器参数字（用于从 .vspaero 回读校验）
_TSTEP_RE = re.compile(r"TStep:\s*(\d+)\s*/\s*(\d+)")


# ================================================================== 工具函数
def _now() -> float:
    return time.time()


def _elapsed(t0: float) -> float:
    return round(time.time() - t0, 3)


def _report(progress: Progress | None, stage: str, fraction: float) -> None:
    if progress is None:
        return
    try:
        progress(stage, max(0.0, min(1.0, float(fraction))))
    except Exception:  # noqa: BLE001 - 进度回调异常不应中断计算；但取消类异常需上抛
        raise


def _log(log: LogFn | None, level: str, msg: str) -> None:
    if log is not None:
        try:
            log(level, msg)
        except Exception:  # noqa: BLE001
            pass


def _get(d: dict | None, key: str, default: Any = None) -> Any:
    if not isinstance(d, dict):
        return default
    v = d.get(key, default)
    return default if v is None else v


def _as_dict(obj: Any) -> dict:
    """把 Pydantic 模型 / dataclass / dict 统一成 dict（server 层可能直接传模型对象）。"""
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


def _fnum(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(x):
        return default
    return x


def _merge_advanced(spec: dict | None) -> dict[str, Any]:
    """合并契约 advanced 参数与实测推荐默认值。"""
    adv = dict(DEFAULT_ADVANCED)
    spec_d = _as_dict(spec)
    adv_in = _as_dict(spec_d.get("advanced"))
    if adv_in:
        adv.update({k: v for k, v in adv_in.items() if v is not None})
    return adv


def _cpu_count(default: int = 16) -> int:
    try:
        n = os.cpu_count() or default
    except Exception:  # noqa: BLE001
        n = default
    return max(1, min(int(n), 64))


def beta34_from_pitch(pitch_m: float, diameter_m: float) -> float:
    """3/4R 几何桨距 → 3/4R 桨距角（deg），契约 §5.1。

    ``beta34_deg = degrees(atan(pitch_m / (2*pi*0.75*R)))``；pitch=0 返回 0。
    """
    R = max(_fnum(diameter_m), 1e-9) / 2.0
    p = max(_fnum(pitch_m), 0.0)
    return math.degrees(math.atan(p / (2.0 * math.pi * 0.75 * R))) if p > 0 else 0.0


# ================================================================== OpenVSP 初始化
def _load_vsp() -> Any:
    """加载并缓存 OpenVSP Python 模块（线程安全）。"""
    global _VSP_MODULE, _VSP_LOAD_ERROR
    if _VSP_MODULE is not None:
        return _VSP_MODULE
    with _API_LOCK:
        if _VSP_MODULE is not None:
            return _VSP_MODULE
        mod = cfg.init_openvsp()
        if mod is None:
            _VSP_LOAD_ERROR = (
                "参数化建模内核不可用：未找到内置建模内核（或动态库加载失败）。"
                "请检查安装目录 vendor/ 下的建模内核是否完整。"
            )
            raise RuntimeError(_VSP_LOAD_ERROR)
        _VSP_MODULE = mod
        _VSP_LOAD_ERROR = None
        return mod


def openvsp_available() -> dict[str, Any]:
    """返回 OpenVSP 环境状态（契约 §6.2）::

        {"ok": bool, "root": str|None, "version": str|None,
         "vspaero": str|None, "vspaero_ok": bool, "vspaero_version": str|None, "error": str|None}
    """
    root = cfg.resolve_openvsp_root()
    out: dict[str, Any] = {
        "ok": False,
        "root": str(root) if root else None,
        "version": None,
        "vspaero": None,
        "vspaero_ok": False,
        "vspaero_version": None,
        "ascii_path": bool(root and str(root).isascii()),
        "error": None,
    }
    if root is None:
        out["error"] = "未找到建模内核安装目录（vendor 目录或 VSP_ROOT 环境变量）"
        return out
    paths = cfg.vsp_paths()
    out["vspaero"] = paths.get("vspaero")
    exe = Path(paths.get("vspaero", ""))
    out["vspaero_ok"] = exe.is_file()
    try:
        mod = _load_vsp()
        version_raw = mod.GetVSPVersion()
        out["version"] = (str(version_raw).replace("OpenVSP", "建模内核").strip()
                          if version_raw else None)
        out["ok"] = out["vspaero_ok"]
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)
        return out
    # 求解器版本（读 vspaero 横幅，失败不致命）
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.run([str(exe)], capture_output=True, text=True, errors="replace",
                              timeout=15, cwd=str(exe.parent), env=cfg.subprocess_env(),
                              creationflags=flags)
        for line in (proc.stdout or "").splitlines():
            if "VSPAERO v." in line:
                out["vspaero_version"] = line.strip().replace("VSPAERO", "气动求解器")
                break
    except Exception:  # noqa: BLE001
        pass
    if not out["ascii_path"]:
        out["error"] = f"建模内核运行路径包含非 ASCII 字符，气动求解可能失败: {root}"
    return out


def _set_model_unit_meters(vsp: Any) -> None:
    """把车辆长度单位设为米（关键：默认英尺会让 .vspaero 单位错位）。"""
    try:
        vc = vsp.FindContainer("Vehicle", 0)
        pid = vsp.FindParm(vc, "LenUnit", "STEPSettings")
        vsp.SetParmVal(pid, 2)  # 2 == LEN_M
        vsp.Update()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"设置模型长度单位（米）失败: {exc}") from exc


def _read_airfoil_names(vsp3_path: Path) -> list[str]:
    """从 vsp3 XML 读取内嵌翼型名（FileAirfoil/AirfoilName）。"""
    try:
        text = vsp3_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    names: list[str] = []
    for m in re.finditer(r"<AirfoilName>([^<]+)</AirfoilName>", text):
        name = m.group(1).strip()
        if name and name not in names:
            names.append(name)
    return names


#: XSec 形状代码 → 可读截面名（仅用于几何摘要展示）
_XSEC_SHAPE_LABELS = {
    "XS_POINT": "Points",
    "XS_CIRCLE": "Circle",
    "XS_ELLIPSE": "Ellipse",
    "XS_SUPER_ELLIPSE": "SuperEllipse",
    "XS_ROUNDED_RECTANGLE": "RoundedRectangle",
    "XS_GENERAL_FUSE": "GeneralFuse",
    "XS_FILE_FUSE": "FileFuse",
    "XS_FOUR_SERIES": "NACA 4-series",
    "XS_SIX_SERIES": "NACA 6-series",
    "XS_BICONVEX": "Biconvex",
    "XS_WEDGE": "Wedge",
    "XS_EDIT_CURVE": "EditCurve",
    "XS_FILE_AIRFOIL": "FileAirfoil",
    "XS_CST_AIRFOIL": "CST airfoil",
    "XS_VKT_AIRFOIL": "VKT airfoil",
    "XS_FOUR_DIGIT_MOD": "NACA 4-digit modified",
    "XS_FIVE_DIGIT": "NACA 5-digit",
    "XS_FIVE_DIGIT_MOD": "NACA 5-digit modified",
    "XS_ONE_SIX_SERIES": "NACA 16-series",
    "XS_AC25_773": "AC25.773",
}


def _detect_sections(vsp: Any, gid: str) -> list[str]:
    """检测 PROP 各 XSec 的截面类型名（默认 PROP 为椭圆截面，非翼型）。

    优先返回 vsp3 内嵌 FileAirfoil 的翼型名；否则把 XSec 形状代码映射成可读名。
    """
    labels: list[str] = []
    try:
        xsurf = vsp.GetXSecSurf(gid, 0)
        n = int(vsp.GetNumXSec(xsurf)) if hasattr(vsp, "GetNumXSec") else 0
        for i in range(n):
            xs = vsp.GetXSec(xsurf, i)
            code = int(vsp.GetXSecShape(xs))
            label = None
            for const_name, text in _XSEC_SHAPE_LABELS.items():
                try:
                    if int(getattr(vsp, const_name)) == code:
                        label = text
                        break
                except Exception:  # noqa: BLE001
                    continue
            if label is None:
                label = f"XSecType{code}"
            if label not in labels:
                labels.append(label)
    except Exception:  # noqa: BLE001
        return []
    return labels


def _find_geom_design_parms(vsp: Any, gid: str) -> dict[str, Any]:
    """读取 PROP 的 Design/Shape 关键参数（Diameter/NumBlade/Beta34/AF/CLi/Solidity/Tess）。"""
    out: dict[str, Any] = {}
    try:
        for pid in vsp.GetGeomParmIDs(gid):
            try:
                grp = vsp.GetParmGroupName(pid)
                name = vsp.GetParmName(pid)
            except Exception:  # noqa: BLE001
                continue
            if grp == "Design" and name in (
                "Diameter", "NumBlade", "Beta34", "AF", "CLi", "Solidity",
                "Chord", "Feather", "ReverseFlag", "PropMode",
            ):
                out[name] = float(vsp.GetParmVal(pid))
            elif grp == "Shape" and name in ("Tess_U", "Tess_W"):
                out[name] = float(vsp.GetParmVal(pid))
    except Exception:  # noqa: BLE001
        pass
    return out


# ------------------------------------------------------------- 共轴双桨（T48）
def _resolve_rotor_config(spec: dict | None) -> tuple[str, float, list[str]]:
    """解析 ``rotor_config`` / ``coaxial_spacing_m``（single 默认；间距 clamp 0.01~2.0m）。"""
    spec_d = _as_dict(spec)
    warnings: list[str] = []
    raw = str(_get(spec_d, "rotor_config") or "single").strip().lower()
    if raw in ("coaxial", "coax", "dual", "counter-rotating", "counterrotating", "双桨", "共轴"):
        rotor_config = "coaxial"
    elif raw in ("single", ""):
        rotor_config = "single"
    else:
        warnings.append(f"未知 rotor_config={raw!r}，按 single 处理")
        rotor_config = "single"
    spacing = _fnum(_get(spec_d, "coaxial_spacing_m"), 0.15)
    spacing_clamped = min(max(spacing, 0.01), 2.0)
    if abs(spacing_clamped - spacing) > 1e-9:
        warnings.append(f"coaxial_spacing_m={spacing:.4f}m 超出 0.01~2.0m，已调整为 {spacing_clamped:.3f}m")
    return rotor_config, spacing_clamped, warnings


def _read_vkey_components(vkey_path: Path) -> dict[str, Any]:
    """解析 ``.vkey`` 部件表 → 部件数 / 唯一组件（geom）列表（共轴应为 2 个组件）。"""
    try:
        lines = vkey_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    rows: list[dict[str, Any]] = []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = [x.strip() for x in s.split(",")]
        if len(parts) < 5:
            continue
        try:
            part_i = int(parts[0])
            geom_i = int(parts[1])
            surf_i = int(parts[2])
        except ValueError:
            continue
        rows.append({"part": part_i, "geom_index": geom_i, "surf_index": surf_i,
                     "name": parts[3], "gid": parts[4]})
    comps: list[dict[str, Any]] = []
    for r in rows:
        found = None
        for c in comps:
            if c["name"] == r["name"] and c["gid"] == r["gid"]:
                found = c
                break
        if found is None:
            found = {"name": r["name"], "gid": r["gid"], "geom_index": r["geom_index"], "parts": 0}
            comps.append(found)
        found["parts"] += 1
    return {"n_parts": len(rows), "components": comps, "n_components": len(comps)}


def _parse_groups_rotors(groups_path: Path) -> dict[str, Any]:
    """解析多 rotor ``.groups``：返回 rotor 数 + 每个 rotor 的 OVec/RVec/Omega/组件号。"""
    try:
        lines = groups_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"declared_count": 0, "rotor_count": 0, "rotors": []}
    declared = 0
    blocks: list[list[str]] = []
    cur: list[str] = []
    seen_first = False
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if s.startswith("#"):
            if cur:
                blocks.append(cur)
                cur = []
            continue
        if not seen_first:
            try:
                declared = int(float(s))
                seen_first = True
                continue
            except ValueError:
                seen_first = True
        cur.append(s)
    if cur:
        blocks.append(cur)
    rotors: list[dict[str, Any]] = []
    for block in blocks:
        d: dict[str, Any] = {}
        ids: list[int] = []
        for s in block:
            if "=" in s:
                k, _, v = s.partition("=")
                k = k.strip()
                v = v.strip()
                if k in ("OVec", "RVec", "Velocity", "Acceleration"):
                    try:
                        d[k] = [float(x) for x in v.split()]
                    except ValueError:
                        d[k] = []
                else:
                    try:
                        d[k] = float(v)
                    except ValueError:
                        d[k] = v
            else:
                try:
                    ids.append(int(float(s)))
                except ValueError:
                    pass
        if d:
            if ids:
                d["component_ids"] = ids
            rotors.append(d)
    return {"declared_count": int(declared), "rotor_count": len(rotors) or int(declared),
            "rotors": rotors}


def _rotor_avg_from_file(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """解析单个 ``.rotor.N``，返回（平均行, 原始解析结果）。口径与 parse_results 一致。"""
    rotor = parser.parse_rotor_file(path)
    avg_file = rotor.get("average") or {}
    per_rev = rotor.get("per_rev") or []
    if rotor.get("average_source") == "time_avg" and len(per_rev) >= 2:
        avg = rotor.get("average_last_rev") or avg_file
    else:
        avg = avg_file
    return avg, rotor


def _collect_rotor_components(vsp: Any, geoms: list, *, D: float, B: int,
                              beta34_deg: float, rotor_config: str,
                              spacing: float, warnings: list[str]) -> list[dict[str, Any]]:
    """汇总每个 rotor 组件信息（front/rear：名称、参数、X 偏移、旋转方向、ReverseFlag）。"""
    out: list[dict[str, Any]] = []
    for idx, g in enumerate(geoms):
        if idx >= 2:
            break
        name = ""
        try:
            name = str(vsp.GetGeomName(g))
        except Exception:  # noqa: BLE001
            pass
        parms: dict[str, Any] = {}
        try:
            parms = _find_geom_design_parms(vsp, g)
        except Exception:  # noqa: BLE001
            pass
        x_off = 0.0 if idx == 0 else float(spacing)
        try:
            x_off = float(vsp.GetParmVal(vsp.GetParm(g, "X_Rel_Location", "XForm")))
        except Exception:  # noqa: BLE001
            pass
        out.append({
            "rotor": "front" if idx == 0 else "rear",
            "index": idx,
            "name": name,
            "geom_id": str(g),
            "reverse_flag": round(float(parms.get("ReverseFlag", 0.0) or 0.0), 3),
            "diameter_m": round(float(parms.get("Diameter", D) or D), 6),
            "blade_count": int(round(float(parms.get("NumBlade", B) or B))),
            "beta34_deg": round(float(parms.get("Beta34", beta34_deg) or beta34_deg), 4),
            "x_offset_m": round(float(x_off), 6),
            "omega_sign": 1 if idx == 0 else -1,
        })
    if rotor_config == "coaxial":
        if len(out) < 2:
            warnings.append(f"共轴建模异常：只找到 {len(out)} 个 PROP 组件（应为 2）")
        else:
            rear = out[1]
            if abs(float(rear.get("reverse_flag") or 0.0) - 1.0) > 1e-6:
                warnings.append("后桨 ReverseFlag 未生效（≠1），对转方向可能不正确")
            if abs(float(rear.get("x_offset_m") or 0.0) - float(spacing)) > 1e-4:
                warnings.append(
                    f"后桨轴向位置 {rear['x_offset_m']:.4f}m 与共轴间距 {spacing:.4f}m 不一致")
    return out


def _augment_coaxial_results(result: dict[str, Any], base: Path) -> None:
    """把 ``.rotor.1/.rotor.N`` 汇总成总推力/功率/扭矩 + front/rear 分项（写回 performance）。

    单桨（rotor 数 ≤1）只补 ``rotor_count=1``，其余字段保持原样。
    """
    perf = result.setdefault("performance", {})
    groups_path = base.with_name(base.name + ".groups")
    ginfo = _parse_groups_rotors(groups_path)
    rotor_files = sorted(base.parent.glob(base.name + ".rotor.*"))
    n_rotors = int(ginfo.get("rotor_count") or 0) or len(rotor_files)
    if n_rotors <= 1:
        perf.setdefault("rotor_count", 1)
        return
    spacing = 0.0
    try:
        rotors_meta = ginfo.get("rotors") or []
        if len(rotors_meta) > 1:
            ovec = rotors_meta[1].get("OVec") or []
            if ovec:
                spacing = float(ovec[0])
    except Exception:  # noqa: BLE001
        spacing = 0.0
    D = _fnum(perf.get("diameter_m"), 0.0)
    rho = _fnum(perf.get("rho_kgm3"), 1.225)
    vinf = _fnum(perf.get("vinf_ms"), 0.0)
    omega = abs(_fnum(perf.get("omega_rads"), 0.0))
    if omega <= 0:
        omega = abs(_fnum(ginfo.get("rotors") and ginfo["rotors"][0].get("Omega"), 0.0))
    rotors: list[dict[str, Any]] = []
    missing: list[int] = []
    for idx in range(1, n_rotors + 1):
        path = base.with_name(f"{base.name}.rotor.{idx}")
        if not path.is_file() or path.stat().st_size <= 0:
            missing.append(idx)
            continue
        try:
            avg, _rotor_raw = _rotor_avg_from_file(path)
        except Exception:  # noqa: BLE001
            missing.append(idx)
            continue
        thrust = _fnum(avg.get("Thrust"), 0.0)
        power = _fnum(avg.get("Power"), 0.0)
        torque = _fnum(avg.get("Moment"), 0.0)
        coef = parser.compute_coefficients(
            thrust_n=thrust, power_w=power, torque_nm=torque,
            rho=rho, diameter_m=D, omega_rads=omega, vinf_ms=vinf)
        rotors.append({
            "rotor": idx,
            "file": path.name,
            "thrust_n": round(thrust, 4),
            "power_w": round(power, 4),
            "torque_nm": round(torque, 5),
            "ct": round(coef["ct"], 5),
            "cq": round(coef["cq"], 5),
            "cp": round(coef["cp"], 5),
            "ct_h": round(coef["ct_h"], 5),
            "cp_h": round(coef["cp_h"], 5),
            "fom": round(coef["fom"], 5),
        })
    if missing:
        perf["rotors_missing"] = missing
    if not rotors:
        return
    total_t = sum(r["thrust_n"] for r in rotors)
    total_p = sum(r["power_w"] for r in rotors)
    total_m = sum(r["torque_nm"] for r in rotors)
    total_coef = parser.compute_coefficients(
        thrust_n=total_t, power_w=total_p, torque_nm=total_m,
        rho=rho, diameter_m=D, omega_rads=omega, vinf_ms=vinf)
    rear = rotors[1] if len(rotors) > 1 else None
    disk_area = math.pi * (0.5 * D) ** 2
    disk_loading_pa = total_t / max(disk_area, 1e-9)
    power_loading_nkw = (total_t / (total_p / 1000.0)) if total_p > 1e-6 else None
    eta_p_coax = (total_t * vinf / total_p) if (vinf > 0.0 and total_p > 1e-6) else None
    perf.update({
        "rotor_count": n_rotors,
        "rotors": rotors,
        "front": rotors[0],
        "rear": rear,
        "coaxial_spacing_m": round(spacing, 6),
        "thrust_n": round(total_t, 4),
        "power_w": round(total_p, 4),
        "torque_nm": round(total_m, 5),
        "torque_abs_nm": round(sum(abs(r["torque_nm"]) for r in rotors), 5),
        "disk_loading_pa": round(disk_loading_pa, 3),
        "power_loading_nkw": round(power_loading_nkw, 3) if power_loading_nkw is not None else None,
        "eta_p": round(eta_p_coax, 5) if eta_p_coax is not None else None,
        "ct": round(total_coef["ct"], 5),
        "cq": round(total_coef["cq"], 5),
        "cp": round(total_coef["cp"], 5),
        "ct_h": round(total_coef["ct_h"], 5),
        "cp_h": round(total_coef["cp_h"], 5),
        "fom": round(total_coef["fom"], 5),
        "j": round(total_coef["j"], 5),
        "rear_negative_thrust": bool(rear and rear["thrust_n"] < 0),
        "rear_negative_power": bool(rear and rear["power_w"] < 0),
        "verified_scope": "rotor_1_only" if n_rotors > 1 else "full_rotor",
        "totals": {"thrust_n": round(total_t, 4), "power_w": round(total_p, 4),
                   "torque_nm": round(total_m, 5),
                   "ct": round(total_coef["ct"], 5), "cp": round(total_coef["cp"], 5),
                   "fom": round(total_coef["fom"], 5)},
    })
    finite_ok = all(math.isfinite(v) for v in (total_t, total_p, total_m))
    if not finite_ok:
        perf["nan_detected"] = True
    if rear is not None:
        if rear["thrust_n"] < 0:
            perf["rear_negative_thrust"] = True
        if rear["power_w"] < 0:
            perf["rear_negative_power"] = True


# ------------------------------------------------------------- 桨型曲线（T19）
def resolve_prop_type(spec: dict | None) -> str:
    """从 spec 读取桨型（顶层 ``prop_type`` 优先，兼容 ``advanced.prop_type``）。

    未知/缺省 → ``"electric"``（旧调用兼容）。
    """
    spec_d = _as_dict(spec)
    adv = _as_dict(spec_d.get("advanced"))
    raw = spec_d.get("prop_type")
    if raw is None:
        raw = adv.get("prop_type")
    return profiles.normalize_prop_type(raw)


def _resolve_design_targets(
    spec: dict, adv_raw: dict, profile: dict
) -> tuple[float, float, bool, bool]:
    """解析 AF / CLi 设计目标：显式覆盖优先，否则用桨型默认值。

    返回 ``(af, cli, af_explicit, cli_explicit)``。

    兼容策略：UI 的 advanced 里 af/cli 一直带旧版全局默认值（AF=115、CLi=0.54）。
    若把它们当成"用户显式输入"，桨型的 ``af_default``/``cli_ref`` 永远不会生效
    （对直升机桨叶 CLI 会被放大 4.5 倍）。因此把**恰好等于旧版全局默认值**的输入
    视为"未显式覆盖"；任何其它值都按显式覆盖处理。Lead 若把 models 默认改为
    ``None`` 或按桨型同步，则本兼容分支自然失效、行为不变。
    """

    def _pick(key: str, legacy: float, prof_default: float) -> tuple[float, bool]:
        for container in (spec, adv_raw):
            if not isinstance(container, dict) or key not in container:
                continue
            raw = container.get(key)
            if raw is None:
                continue
            val = _fnum(raw, float("nan"))
            if not math.isfinite(val):
                continue
            if abs(val - legacy) <= 1e-9:
                return float(prof_default), False
            return float(val), True
        return float(prof_default), False

    af, af_exp = _pick("af", LEGACY_DEFAULT_AF, float(profile["af_default"]))
    cli, cli_exp = _pick("cli", LEGACY_DEFAULT_CLI, float(profile["cli_ref"]))
    return af, cli, af_exp, cli_exp


def _dvec(vsp: Any, values: Any) -> Any:
    """Python 序列 → OpenVSP ``DoubleVector``（SetPCurve 入参）。"""
    vec = vsp.DoubleVector()
    for x in values:
        vec.push_back(float(x))
    return vec


def _applied_curves(
    prop_type: str, profile: dict, beta34_deg: float, cli_scale: float
) -> dict[str, list[tuple[float, float]]]:
    """计算要写入 OpenVSP 的四条桨型曲线（与 build_propeller 的写入内容一致）。"""
    r = [float(x) for x in profile["r_frac"]]
    chord = [float(x) for x in profile["chord_over_r"]]
    toc = [float(x) for x in profile["toc"]]
    cli = [float(x) * float(cli_scale) for x in profile["cli"]]
    twist = [(float(rr), float(vv)) for rr, vv in profiles.twist_curve(prop_type, beta34_deg)]
    return {
        "chord": list(zip(r, chord)),
        "twist": twist,
        "toc": list(zip(r, toc)),
        "cli": list(zip(r, cli)),
    }


def _apply_prop_curves(
    vsp: Any,
    gid: str,
    applied: dict[str, list[tuple[float, float]]],
    log: LogFn | None = None,
) -> str:
    """把桨型曲线写入 OpenVSP PROP 的 PCurve 参数族，返回使用的方法名。

    首选 ``SetPCurve`` + PCHIP（曲线恰好穿过控制点，BEM 验证一致）；若该 API 在
    其它 OpenVSP 版本不可用，则回退为 ``SetParmVal(r_i/crd_i/...)`` 逐点写入
    （先尝试把 ``CrvType`` 设为 PCHIP）。
    """
    try:
        vsp.SetPCurve(gid, vsp.PROP_CHORD, _dvec(vsp, [p[0] for p in applied["chord"]]),
                      _dvec(vsp, [p[1] for p in applied["chord"]]), PCURVE_PCHIP)
        vsp.SetPCurve(gid, vsp.PROP_TWIST, _dvec(vsp, [p[0] for p in applied["twist"]]),
                      _dvec(vsp, [p[1] for p in applied["twist"]]), PCURVE_PCHIP)
        vsp.SetPCurve(gid, vsp.PROP_THICK, _dvec(vsp, [p[0] for p in applied["toc"]]),
                      _dvec(vsp, [p[1] for p in applied["toc"]]), PCURVE_PCHIP)
        vsp.SetPCurve(gid, vsp.PROP_CLI, _dvec(vsp, [p[0] for p in applied["cli"]]),
                      _dvec(vsp, [p[1] for p in applied["cli"]]), PCURVE_PCHIP)
        return "pcurve_pchip"
    except Exception as exc:  # noqa: BLE001 - 老版本/接口差异时回退
        _log(log, "warn", f"[build] SetPCurve 不可用（{exc}），回退为逐点参数写入")
        for group, key, prefix in _PROP_CURVE_KEYS:
            try:
                vsp.SetParmVal(gid, "CrvType", group, PCURVE_PCHIP)
            except Exception:  # noqa: BLE001
                pass
            for i, (rr, vv) in enumerate(applied[key]):
                try:
                    vsp.SetParmVal(gid, f"r_{i}", group, rr)
                    vsp.SetParmVal(gid, f"{prefix}_{i}", group, vv)
                except Exception:  # noqa: BLE001
                    continue
        return "parm_fallback"


def _verify_prop_curves(
    vsp: Any, gid: str, applied: dict[str, list[tuple[float, float]]]
) -> dict[str, Any]:
    """回读 OpenVSP 中的曲线，与期望值逐点比对（PCHIP 应精确一致）。"""
    out: dict[str, Any] = {}
    for group, key in (("Chord", "chord"), ("Twist", "twist"), ("Thick", "toc"), ("CLI", "cli")):
        curve_id = getattr(vsp, f"PROP_{group.upper()}", None)
        if curve_id is None:
            out[group] = {"ok": False, "error": "PROP_* 常量缺失"}
            continue
        try:
            t = list(vsp.PCurveGetTVec(gid, curve_id))
            v = list(vsp.PCurveGetValVec(gid, curve_id))
            ctype = int(vsp.PCurveGetType(gid, curve_id))
            expect = applied[key]
            max_err = 0.0
            for i, (er, ev) in enumerate(expect):
                if i < len(t):
                    max_err = max(max_err, abs(float(t[i]) - er))
                if i < len(v):
                    max_err = max(max_err, abs(float(v[i]) - ev))
            out[group] = {
                "n_points": len(t),
                "curve_type": ctype,
                "max_abs_err": round(max_err, 6),
                "ok": max_err < 1e-3,
            }
        except Exception as exc:  # noqa: BLE001
            out[group] = {"ok": False, "error": str(exc)}
    return out


# ------------------------------------------------------------- 外形滑块（T28）
def _interp_curve(points: list[tuple[float, float]], x: float) -> float:
    """分段线性插值（用于 0.75R 弦长等派生量）。"""
    if not points:
        return 0.0
    pts = sorted(points)
    if x <= pts[0][0]:
        return float(pts[0][1])
    if x >= pts[-1][0]:
        return float(pts[-1][1])
    for i in range(1, len(pts)):
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        if x0 <= x <= x1:
            if x1 == x0:
                return float(y0)
            return float(y0) + (float(y1) - float(y0)) * (x - x0) / (x1 - x0)
    return float(pts[-1][1])


def _solidity_from_curve(chord_over_r: list[float], r_frac: list[float],
                         blade_count: int) -> float:
    """由 c/R 曲线数值积分估算实度（与 OpenVSP Design.Solidity 定义一致）。"""
    if not chord_over_r or len(chord_over_r) != len(r_frac):
        return 0.0
    integral = 0.0
    for i in range(1, len(r_frac)):
        integral += 0.5 * (chord_over_r[i] + chord_over_r[i - 1]) * (r_frac[i] - r_frac[i - 1])
    span = max(1e-9, float(r_frac[-1]) - float(r_frac[0]))
    return float(blade_count) * integral / (math.pi * span)


def _shape_curve_mapping() -> tuple[tuple[str, str, str, str], ...]:
    """滑块字段 → OpenVSP PCurve 组映射（单位已按 OpenVSP 3.51 实测校正）。

    实测（bbox/geometry 探针，见 T28 交付说明）：
    * ``Rake`` 曲线 = 沿旋转轴的位移，单位 **R 的倍数**；
    * ``Tangential`` 曲线 = 桨盘平面内（切向）位移，单位 **R 的倍数**；
    * ``Sweep`` 曲线 = 桨盘平面内**扫掠角**，单位 **deg**；
    * ``Skew``/``Axial`` 同族（Skew≈切向位移、Axial≈轴向位移，单位 R）。
    因此滑块映射为：rake(R)→Rake；sweep(R，平面内位移)→Tangential；
    skew(deg，角向侧掠)→Sweep（角度）。
    （任务文档把 Sweep/Skew 的单位写反了；本实现按 OpenVSP 真实语义映射，
    shape_curves 中仍保留滑块原名的逻辑曲线，另以 openvsp_curves 记录实际写入值。）
    """
    return (
        ("Rake", "PROP_RAKE", "rake_curve", "R"),
        ("Tangential", "PROP_TANGENTIAL", "sweep_curve", "R"),
        ("Sweep", "PROP_SWEEP", "skew_curve", "deg"),
    )


def _apply_shape_curves(
    vsp: Any, gid: str, shape_result: dict[str, Any], log: LogFn | None = None
) -> dict[str, Any]:
    """写入外形滑块的 Rake/Tangential/Sweep 曲线（2 点，r/R=0.2/1.0）。

    弦长/扭转/厚度已由 :func:`_apply_prop_curves` 用叠加后的曲线写入。
    """
    out: dict[str, Any] = {}
    for group, const_name, key, unit in _shape_curve_mapping():
        curve = list(shape_result.get(key) or [])
        curve_id = getattr(vsp, const_name, None)
        if curve_id is None or not curve:
            out[group] = {"ok": False, "error": "PROP_* 常量缺失或曲线为空"}
            continue
        try:
            vsp.SetPCurve(gid, curve_id,
                          _dvec(vsp, [p[0] for p in curve]),
                          _dvec(vsp, [p[1] for p in curve]), PCURVE_PCHIP)
            out[group] = {"ok": True, "unit": unit,
                          "values": [round(float(p[1]), 6) for p in curve]}
        except Exception as exc:  # noqa: BLE001
            out[group] = {"ok": False, "error": str(exc)}
            _log(log, "warn", f"[build] {group} 曲线写入失败: {exc}")
    return out


def _verify_shape_curves(
    vsp: Any, gid: str, shape_result: dict[str, Any]
) -> dict[str, Any]:
    """回读 Rake/Tangential/Sweep 曲线并校验。"""
    out: dict[str, Any] = {}
    for group, const_name, key, unit in _shape_curve_mapping():
        curve_id = getattr(vsp, const_name, None)
        expect = list(shape_result.get(key) or [])
        if curve_id is None or not expect:
            out[group] = {"ok": False}
            continue
        try:
            t = list(vsp.PCurveGetTVec(gid, curve_id))
            v = list(vsp.PCurveGetValVec(gid, curve_id))
            max_err = 0.0
            for i, (er, ev) in enumerate(expect):
                if i < len(t):
                    max_err = max(max_err, abs(float(t[i]) - er))
                if i < len(v):
                    max_err = max(max_err, abs(float(v[i]) - ev))
            out[group] = {"n_points": len(t), "max_abs_err": round(max_err, 6),
                          "unit": unit, "ok": max_err < 1e-3,
                          "values": [round(float(x), 6) for x in v]}
        except Exception as exc:  # noqa: BLE001
            out[group] = {"ok": False, "error": str(exc)}
    return out


def _bem_distributions(bem: dict, radius_m: float, feather_deg: float) -> dict[str, Any] | None:
    """把 BladeElement 剖面表整理成报告/图表用的展向分布。"""
    sections = bem.get("sections") or []
    if not sections:
        return None
    r_list: list[float] = []
    chord_over: list[float] = []
    twist_curve: list[float] = []
    twist_actual: list[float] = []
    toc: list[float] = []
    cli: list[float] = []
    for s in sections:
        rr = s.get("Radius/R")
        if rr is None:
            continue
        r_list.append(float(rr))
        chord_over.append(float(s.get("Chord/R", 0.0) or 0.0))
        tw = float(s.get("Twist (deg)", 0.0) or 0.0)
        twist_curve.append(tw)
        twist_actual.append(tw + float(feather_deg))
        toc.append(float(s.get("t/c", 0.0) or 0.0))
        cli.append(float(s.get("CLi", 0.0) or 0.0))
    if not r_list:
        return None
    R = float(radius_m) if radius_m else 0.0
    return {
        "r_over_R": r_list,
        "chord_over_r": chord_over,
        "chord_m": [c * R for c in chord_over],
        "twist_curve_deg": twist_curve,
        "twist_deg": twist_actual,
        "toc": toc,
        "cli": cli,
        "feather_deg": float(feather_deg),
        "source": "BladeElement .bem",
    }


# ------------------------------------------------------------- 翼型选择（T21）
def resolve_airfoil_choice(spec: dict | None, prop_type: str) -> dict[str, Any]:
    """从 spec 读取翼型选择（顶层 ``airfoil`` 优先，兼容 ``advanced.airfoil``），并解析。"""
    spec_d = _as_dict(spec)
    adv = _as_dict(spec_d.get("advanced"))
    raw = spec_d.get("airfoil")
    if raw is None:
        raw = adv.get("airfoil")
    if raw is None:
        raw = airfoils.DEFAULT_AIRFOIL
    return airfoils.resolve_airfoil(raw, prop_type)


def _pop_openvsp_errors(vsp: Any) -> list[str]:
    """取出并清空 OpenVSP 错误队列（用于检测 ReadFileAirfoil 这类"静默失败"）。"""
    out: list[str] = []
    try:
        em = vsp.ErrorMgrSingleton.getInstance()
        guard = 0
        while em.GetNumTotalErrors() > 0 and guard < 200:
            guard += 1
            err = em.PopLastError()
            try:
                code = int(err.GetErrorCode())
                msg = str(err.GetErrorString())
            except Exception:  # noqa: BLE001
                code, msg = 0, str(err)
            if code != 0 or msg:
                out.append(f"[{code}] {msg}")
    except Exception:  # noqa: BLE001
        pass
    return out


def _vec3d_vec(vsp: Any, pairs: Any) -> Any:
    """[(x,y), ...] → OpenVSP ``Vec3dVec``。"""
    vec = vsp.Vec3dVec()
    for x, y in pairs:
        vec.push_back(vsp.vec3d(float(x), float(y), 0.0))
    return vec


def _apply_blade_airfoils(
    vsp: Any,
    gid: str,
    resolved: dict[str, Any],
    workdir: str | os.PathLike,
    log: LogFn | None = None,
) -> dict[str, Any]:
    """把选定文件翼型写入 PROP 桨叶截面（根部第 0 个 XSec 保持圆/椭圆）。

    实现（OpenVSP 3.51.3 实测）：

    1. ``airfoils.materialize_dat`` 写正规化 Selig 文件到 ``<workdir>/airfoils/``；
    2. 对每个桨叶截面 ``i=1..N-1``：
       ``ChangeXSecShape(xsec_surf, i, XS_FILE_AIRFOIL)`` →
       ``xid = GetXSec(...)`` → ``ReadFileAirfoil(xid, dat)``；
    3. **校验**：``ReadFileAirfoil`` 对空行/注释行会"静默失败"（错误进 OpenVSP
       错误队列且保留默认截面点）。因此用错误队列检测，失败时回退
       ``SetAirfoilUpperPnts/SetAirfoilLowerPnts`` 直接写点；
    4. 全部转换后 ``Update()``，校验 ``GetXSecShape==12``。

    返回：``{ok, method, sections_converted, sections_total, point_count, name,
    dat_path, errors}``。
    """
    info: dict[str, Any] = {
        "ok": False,
        "method": "openvsp-default",
        "sections_converted": 0,
        "sections_total": 0,
        "point_count": 0,
        "name": None,
        "dat_path": None,
        "errors": [],
        "fallback_used": False,
    }
    if not resolved or resolved.get("source") != "file":
        info["ok"] = True
        return info
    key = str(resolved.get("key") or "")
    try:
        af_info = airfoils.load_airfoil(key)
        dat = airfoils.materialize_dat(key, Path(workdir))
        info.update(name=af_info.get("name"), point_count=int(af_info.get("point_count") or 0),
                    dat_path=str(dat) if dat else None)
    except Exception as exc:  # noqa: BLE001
        info["errors"].append(f"翼型文件准备失败: {exc}")
        return info

    pairs = list(af_info["points"])
    # 按 Selig 轮廓前缘折返点精确拆分为 LE->TE 上下表面（避免弯度翼型下表面 y>=0 被误归上表面）
    try:
        up_pts, lo_pts = airfoils._split_contour(pairs)
    except Exception:  # noqa: BLE001
        le_idx = min(range(len(pairs)), key=lambda idx: pairs[idx][0])
        up_pts = list(reversed(pairs[: le_idx + 1]))
        lo_pts = list(pairs[le_idx:])
    _pop_openvsp_errors(vsp)   # 清理历史错误
    try:
        xsec_surf = vsp.GetXSecSurf(gid, 0)
        n_xsec = int(vsp.GetNumXSec(xsec_surf))
    except Exception as exc:  # noqa: BLE001
        info["errors"].append(f"无法读取桨叶 XSec: {exc}")
        return info
    info["sections_total"] = max(0, n_xsec - 1)
    original_shapes: dict[int, int] = {}
    methods: set[str] = set()
    converted = 0
    for i in range(1, n_xsec):
        try:
            original_shapes[i] = int(vsp.GetXSecShape(vsp.GetXSec(xsec_surf, i)))
            vsp.ChangeXSecShape(xsec_surf, i, vsp.XS_FILE_AIRFOIL)
            xid = vsp.GetXSec(xsec_surf, i)
            _pop_openvsp_errors(vsp)  # 忽略 ChangeXSecShape 自身的提示
            vsp.ReadFileAirfoil(xid, str(dat))
            read_errors = _pop_openvsp_errors(vsp)
            shape = int(vsp.GetXSecShape(xid))
            if read_errors or shape != airfoils.XS_FILE_AIRFOIL_CODE:
                # 回退：绕过 .dat 文本格式，直接把解析好的点写入 XSec
                vsp.SetAirfoilUpperPnts(xid, _vec3d_vec(vsp, up_pts))
                vsp.SetAirfoilLowerPnts(xid, _vec3d_vec(vsp, lo_pts))
                fallback_errors = _pop_openvsp_errors(vsp)
                shape = int(vsp.GetXSecShape(xid))
                if fallback_errors:
                    raise RuntimeError(f"ReadFileAirfoil={read_errors}, "
                                       f"SetAirfoilPnts={fallback_errors}")
                methods.add("points")
                info["fallback_used"] = True
                _log(log, "warn", f"[build] XSec[{i}] ReadFileAirfoil 失败，"
                                  f"已改用点集写入翼型（{read_errors[:1]}）")
            else:
                methods.add("file")
            if shape != airfoils.XS_FILE_AIRFOIL_CODE:
                raise RuntimeError(f"XSec[{i}] 转换后 shape={shape} != "
                                   f"{airfoils.XS_FILE_AIRFOIL_CODE}")
            converted += 1
        except Exception as exc:  # noqa: BLE001
            info["errors"].append(f"XSec[{i}] 转换失败: {exc}")
            _log(log, "warn", f"[build] {info['errors'][-1]}")
    try:
        vsp.Update()
    except Exception as exc:  # noqa: BLE001
        info["errors"].append(f"Update 失败: {exc}")
    info["sections_converted"] = converted
    if methods == {"file"}:
        info["method"] = "file"
    elif methods == {"points"}:
        info["method"] = "points"
    elif methods:
        info["method"] = "mixed"
    if converted == 0:
        # 全部失败：尽量恢复为原来的截面形状（不影响后续建模）
        for i, shape in original_shapes.items():
            try:
                vsp.ChangeXSecShape(xsec_surf, i, shape)
            except Exception:  # noqa: BLE001
                pass
        try:
            vsp.Update()
        except Exception:  # noqa: BLE001
            pass
        info["errors"].append("所有桨叶截面转换失败，已回退内置默认截面")
        return info
    info["ok"] = not info["errors"]
    return info


# ================================================================== 建模
def build_propeller(
    spec: dict,
    workdir: str | os.PathLike,
    progress: Progress | None = None,
    log: LogFn | None = None,
) -> dict[str, Any]:
    """建立螺旋桨 OpenVSP 模型并生成 VSPAero 几何文件。

    参数
    ----
    spec : dict
        契约 §5.1 ForwardDesignRequest（``diameter_m`` / ``blade_count`` / ``pitch_m`` /
        ``altitude_m`` / ``rpm`` / ``name`` / ``prop_type`` / ``advanced``）。

        * ``prop_type``（可省，默认 ``"electric"``）：``electric``/``fuel``/``helicopter``，
          兼容 ``advanced.prop_type``、中文标签（"电动螺旋桨"等）与常见别名。
          决定写入 OpenVSP 的弦长/扭转/厚度/CLi 默认曲线（见 :mod:`app.prop_profiles`）。
        * ``advanced.af`` / ``advanced.cli``：显式覆盖桨型默认 AF/CLi；若仍等于旧版全局
          默认（115 / 0.54）则视为未覆盖（UI 兼容策略，见 :func:`_resolve_design_targets`）。
    workdir : 运行目录（**必须 ASCII**，由调用方保证，通常为 ``runs/<run_id>/``）。
    progress : ``progress(stage, fraction)``，stage 为 ``"build"``。
    log : ``log(level, msg)``。

    返回
    ----
    dict::

        {"vsp3": str, "base": str, "geometry": {...}, "warnings": [...]}

    ``geometry`` 字段（契约 §5.2 + T19 桨型 + T21 翼型扩展）：

    * 契约字段：diameter_m/radius_m/blade_count/pitch_m/beta34_deg/af/cli/solidity/
      chord_max_m/twist_max_deg/airfoils/mass_kg
    * 桨型字段：prop_type/prop_type_label/prop_type_notes/af_default/cli_ref/
      af_explicit/cli_explicit/cli_scale/solidity_estimate
    * 曲线字段：chord_curve_r（10 点 r/R）、chord_over_r（10 点 c/R）、chord_curve_m、
      chord_75_over_r（设计值）、chord_75_over_r_bem（BEM 实测）、twist_curve（3 点，
      写入 OpenVSP 的曲线值=beta34+偏置）、twist_curve_actual（+Feather 的实际安装角）、
      toc_curve、cli_curve、curve_application、curve_verification
    * 翼型字段（T21）：airfoil（键）/airfoil_label/airfoil_display/airfoil_default/
      airfoil_source/airfoil_sections（成功转换的桨叶截面数）/airfoil_point_count/
      airfoil_method（file|points|openvsp-default）/airfoil_embedded_names
    * 分布字段：distributions（BEM 逐站 r/chord/twist/toc/cli，供报告图表）

    ``spec`` 可额外含 ``airfoil``（T21，默认 ``"auto"``：按桨型推荐，见
    :mod:`app.airfoils`）；``"openvsp"`` 表示保持 OpenVSP 默认截面（NACA 16 系）。

    ``spec["shape"]``（T28，可省）：外形滑块参数（:class:`app.models.ShapeOptions`
    同名字段），在桨型默认曲线之上叠加弦长/扭转/厚度/Rake/Sweep/Skew/预锥；
    全默认值时几何与旧行为完全等价。``geometry`` 额外输出 ``shape``（归一化参数）、
    ``shape_curves``（实际写入的曲线数组）、``shape_applied`` / ``shape_changed``。
    """
    t0 = _now()
    spec = _as_dict(spec)
    workdir_p = Path(workdir)
    if not str(workdir_p).isascii():
        raise RuntimeError(f"运行目录包含非 ASCII 字符，几何网格生成会静默失败: {workdir_p}")
    workdir_p.mkdir(parents=True, exist_ok=True)
    base = workdir_p / MODEL_NAME
    vsp3_path = workdir_p / VSP3_NAME

    D = _fnum(_get(spec, "diameter_m"), 0.508)
    B = int(_fnum(_get(spec, "blade_count"), 4))
    pitch = _fnum(_get(spec, "pitch_m"), 0.0)
    rpm = _fnum(_get(spec, "rpm"), 3500.0)
    if D <= 0:
        raise ValueError(f"diameter_m 必须 > 0（收到 {D}）")
    if B < 2:
        raise ValueError(f"blade_count 必须 >= 2（收到 {B}）")
    R = D / 2.0
    beta34 = beta34_from_pitch(pitch, D)
    adv = _merge_advanced(spec)
    adv_raw = _as_dict(spec.get("advanced"))
    tess_u = max(5, int(_fnum(adv.get("tess_u"), 17)))
    tess_w = max(5, int(_fnum(adv.get("tess_w"), 25)))
    warnings: list[str] = []

    # ---- 构型（T48）：单桨 / 共轴双桨（前后对转）
    rotor_config, coaxial_spacing, rotor_warnings = _resolve_rotor_config(spec)
    warnings.extend(rotor_warnings)
    num_rotors = 2 if rotor_config == "coaxial" else 1
    if rotor_config == "coaxial":
        if coaxial_spacing < 0.02 * D:
            warnings.append(
                f"共轴间距 {coaxial_spacing:.3f}m 过小（<0.02D={0.02 * D:.4f}m），"
                f"前后桨干扰/几何干涉风险高")
        if coaxial_spacing > 1.5 * D:
            warnings.append(
                f"共轴间距 {coaxial_spacing:.3f}m 过大（>1.5D={1.5 * D:.4f}m），"
                f"后桨远离前桨尾流，间距对性能影响减弱")
        _log(log, "info", f"[build] 共轴双桨: 间距={coaxial_spacing:.4f}m, "
                          f"2 个 PROP（front 正转 / rear 对转 ReverseFlag=1）")

    # ---- 桨型默认曲线（T19）：electric / fuel / helicopter
    prop_type = resolve_prop_type(spec)
    profile = profiles.get_profile(prop_type)
    prop_type_label = profiles.PROP_TYPE_LABELS.get(prop_type, prop_type)
    af_req, cli_req, af_explicit, cli_explicit = _resolve_design_targets(spec, adv_raw, profile)
    cli_scale = (cli_req / float(profile["cli_ref"])) if profile.get("cli_ref") else 1.0
    applied_curves = _applied_curves(prop_type, profile, beta34, cli_scale)
    curve_method = "not_applied"
    curve_verify: dict[str, Any] = {}
    solidity_est = profiles.solidity_estimate(prop_type, B)
    chord_75_over_r = profiles.chord_over_r_at(prop_type, 0.75)
    if not (0.4 <= cli_scale <= 2.5):
        warnings.append(
            f"CLi 请求 {cli_req:.3f} 相对「{prop_type_label}」参考值 {profile['cli_ref']:.3f} "
            f"缩放 {cli_scale:.2f}×，超出常见范围（0.4~2.5），CLI 曲线可能不合理"
        )

    # ---- 外形滑块（T28）：在桨型默认曲线之上叠加 chord/twist/thickness + rake/sweep/skew/precone
    shape_input = _as_dict(spec.get("shape"))
    shape_result = shape_design.apply_shape(prop_type, shape_input)
    shape_changed = bool(shape_result["changed"])
    shape_curves_applied: dict[str, Any] = {}
    shape_curve_verify: dict[str, Any] = {}
    if shape_changed:
        applied_curves = {
            "chord": list(shape_result["chord_curve"]),
            "twist": [(r, beta34 + off) for r, off in shape_result["twist_curve"]],
            "toc": list(shape_result["toc_curve"]),
            "cli": applied_curves["cli"],
        }
        # 弦长/厚度随 shape 改变，实度与 0.75R 弦长需重算（默认时与原定义一致）
        solidity_est = _solidity_from_curve([c for _, c in applied_curves["chord"]],
                                            [r for r, _ in applied_curves["chord"]], B)
        chord_75_over_r = _interp_curve(list(applied_curves["chord"]), 0.75)

    # ---- 翼型选择（T21）：auto → 按桨型推荐；file 源需要写入桨叶 XSec
    airfoil_choice = resolve_airfoil_choice(spec, prop_type)
    airfoil_apply: dict[str, Any] = {}
    embedded_airfoil_names: list[str] = []
    airfoil_shape_check: dict[str, Any] = {}

    _log(log, "info", f"[build] 桨型={prop_type_label}({prop_type}) D={D:.4f}m({D/0.0254:.1f}in) "
                     f"B={B} pitch={pitch:.4f}m beta34={beta34:.2f}° rpm={rpm:.0f} "
                     f"tess={tess_u}x{tess_w}")
    _log(log, "info", f"[build] 翼型={airfoil_choice['display']}({airfoil_choice['key']}, "
                     f"source={airfoil_choice['source']}, "
                     f"{'桨型默认' if airfoil_choice['is_default'] else '用户选择'})")
    _log(log, "info", f"[build] 设计目标: AF={af_req:.1f}{'(显式)' if af_explicit else '(桨型默认)'} "
                     f"CLi={cli_req:.3f}{'(显式)' if cli_explicit else '(桨型默认)'} "
                     f"CLI曲线缩放={cli_scale:.3f} 实度估算={solidity_est:.4f}")
    _report(progress, "build", 0.02)

    bem_path = base.with_name(base.name + ".bem")
    geom_parms: dict[str, Any] = {}
    airfoil_names: list[str] = []
    section_types: list[str] = []
    rear_airfoil_apply: dict[str, Any] = {}
    rotor_components: list[dict[str, Any]] = []
    vkey_info: dict[str, Any] = {}
    rear_geom_built = False
    with _API_LOCK:
        vsp = _load_vsp()
        try:
            vsp.ClearVSPModel()
            _set_model_unit_meters(vsp)
            gid = vsp.AddGeom("PROP", "")
            if not gid:
                raise RuntimeError("AddGeom('PROP') 失败")
            vsp.SetGeomName(gid, "PropGeom")

            # ---- 设计参数（Beta34 是真正的驱动量；AF/CLi 在 OpenVSP 中是由
            #      chord/CLI 曲线派生的输出量，这里仍写入设计目标值，失败不影响几何）
            vsp.SetParmVal(gid, "Diameter", "Design", D)
            vsp.SetParmVal(gid, "NumBlade", "Design", B)
            vsp.SetParmVal(gid, "Beta34", "Design", beta34)
            vsp.SetParmVal(gid, "UseBeta34Flag", "Design", 1.0)
            for key, val in (("AF", af_req), ("CLi", cli_req)):
                try:
                    vsp.SetParmVal(gid, key, "Design", val)
                except Exception:  # noqa: BLE001
                    pass
            # ---- 外形滑块：预锥角（Design 参数；0° 时即默认几何）
            try:
                vsp.SetParmVal(gid, "Precone", "Design", float(shape_result["precone_deg"]))
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"Precone 设置失败: {exc}")
                _log(log, "warn", warnings[-1])
            # ---- 网格分辨率（速度/精度折中，见 DEFAULT_ADVANCED）
            vsp.SetParmVal(gid, "Tess_U", "Shape", tess_u)
            vsp.SetParmVal(gid, "Tess_W", "Shape", tess_w)
            # ---- 桨型默认曲线（弦长/扭转/厚度/CLi）：必须在 Design 参数之后、Update 之前
            curve_method = _apply_prop_curves(vsp, gid, applied_curves, log=log)
            _log(log, "info", f"[build] 已写入桨型曲线（{curve_method}）: "
                              f"弦长峰值 c/R={max(x[1] for x in applied_curves['chord']):.3f}, "
                              f"扭转={[(round(r, 2), round(t, 2)) for r, t in applied_curves['twist']]}")
            # ---- 外形滑块：Rake/Sweep/Skew 曲线（仅非默认时写入）
            if shape_changed:
                shape_curves_applied = _apply_shape_curves(vsp, gid, shape_result, log=log)
                _log(log, "info", f"[build] 外形滑块已应用: chord_root/mid/tip="
                                  f"{shape_result['shape']['chord_root']}/{shape_result['shape']['chord_mid']}/"
                                  f"{shape_result['shape']['chord_tip']}, "
                                  f"twist={shape_result['shape']['twist_root']:+.1f}/{shape_result['shape']['twist_tip']:+.1f}°, "
                                  f"rake={shape_result['shape']['rake_root']:+.3f}/{shape_result['shape']['rake_tip']:+.3f}R, "
                                  f"sweep={shape_result['shape']['sweep_root']:+.3f}/{shape_result['shape']['sweep_tip']:+.3f}R, "
                                  f"skew={shape_result['shape']['skew_root']:+.1f}/{shape_result['shape']['skew_tip']:+.1f}°, "
                                  f"precone={shape_result['shape']['precone_deg']:+.1f}°")
            vsp.Update()
            vsp.SetVSPAERORefWingID(gid)
            _report(progress, "build", 0.15)

            # ---- 翼型选择（T21）：替换桨叶截面（第 0 个根部截面保持圆/椭圆）
            if airfoil_choice["source"] == "file":
                airfoil_apply = _apply_blade_airfoils(vsp, gid, airfoil_choice, workdir_p, log=log)
                if airfoil_apply.get("ok"):
                    _log(log, "info", f"[build] 翼型已写入 {airfoil_apply['sections_converted']}/"
                                      f"{airfoil_apply['sections_total']} 个桨叶截面 "
                                      f"({airfoil_apply['method']}, '{airfoil_apply.get('name')}', "
                                      f"{airfoil_apply['point_count']} 点)")
                else:
                    warnings.append(
                        f"翼型 '{airfoil_choice['display']}' 写入失败，已回退内置默认截面: "
                        f"{'; '.join(airfoil_apply.get('errors') or [])[:300]}"
                    )
                    _log(log, "warn", warnings[-1])
            else:
                _log(log, "info", "[build] 翼型=内置默认截面（NACA 16 系），不做替换")

            # ---- 共轴双桨（T48）：同一模型追加 rear PROP（对转几何 + X 平移 spacing）
            rear_geom_built = False
            if rotor_config == "coaxial":
                _report(progress, "build", 0.22)
                gid_rear = vsp.AddGeom("PROP", "")
                if not gid_rear:
                    raise RuntimeError("AddGeom('PROP') 失败（rear rotor）")
                vsp.SetGeomName(gid_rear, "PropGeomRear")
                vsp.SetParmVal(gid_rear, "Diameter", "Design", D)
                vsp.SetParmVal(gid_rear, "NumBlade", "Design", B)
                vsp.SetParmVal(gid_rear, "Beta34", "Design", beta34)
                vsp.SetParmVal(gid_rear, "UseBeta34Flag", "Design", 1.0)
                # 对转：OpenVSP PROP 原生 ReverseFlag=1（实测：负 Beta34+反向 twist 会得到负推力；
                # ReverseFlag=1 + 后桨组 Omega=-ω 才稳定产生正推力且反扭矩）。
                vsp.SetParmVal(gid_rear, "ReverseFlag", "Design", 1.0)
                for key, val in (("AF", af_req), ("CLi", cli_req)):
                    try:
                        vsp.SetParmVal(gid_rear, key, "Design", val)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    vsp.SetParmVal(gid_rear, "Precone", "Design",
                                   float(shape_result["precone_deg"]))
                except Exception:  # noqa: BLE001
                    pass
                vsp.SetParmVal(gid_rear, "Tess_U", "Shape", tess_u)
                vsp.SetParmVal(gid_rear, "Tess_W", "Shape", tess_w)
                rear_curve_method = _apply_prop_curves(vsp, gid_rear, applied_curves, log=log)
                if shape_changed:
                    _apply_shape_curves(vsp, gid_rear, shape_result, log=log)
                try:
                    vsp.SetParmVal(gid_rear, "X_Rel_Location", "XForm", coaxial_spacing)
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"后桨轴向平移设置失败（间距={coaxial_spacing:.3f}m）: {exc}")
                vsp.Update()
                if airfoil_choice["source"] == "file":
                    rear_airfoil_apply = _apply_blade_airfoils(
                        vsp, gid_rear, airfoil_choice, workdir_p, log=log)
                    if rear_airfoil_apply.get("ok"):
                        _log(log, "info",
                             f"[build] 后桨翼型已写入 "
                             f"{rear_airfoil_apply['sections_converted']}/"
                             f"{rear_airfoil_apply['sections_total']} 截面")
                    else:
                        warnings.append(
                            "后桨翼型写入失败（将使用默认截面）: "
                            f"{'; '.join(rear_airfoil_apply.get('errors') or [])[:200]}")
                try:
                    rev_rb = float(vsp.GetParmVal(vsp.GetParm(gid_rear, "ReverseFlag", "Design")))
                    if abs(rev_rb - 1.0) > 1e-6:
                        warnings.append("后桨 ReverseFlag 写入后回读不为 1，对转方向可能不正确")
                except Exception:  # noqa: BLE001
                    pass
                rear_geom_built = True
                _log(log, "info", f"[build] 已追加后桨: name=PropGeomRear ReverseFlag=1 "
                                  f"X={coaxial_spacing:.4f}m 曲线={rear_curve_method}")
                _report(progress, "build", 0.28)

            # ---- 保存模型
            vsp.WriteVSPFile(str(vsp3_path))
            vsp.Update()
            if not vsp3_path.exists() or vsp3_path.stat().st_size < 1000:
                raise RuntimeError(f"WriteVSPFile 失败，未生成有效模型: {vsp3_path}")
            # 校验翼型是否真的嵌入 vsp3（FileAirfoil/AirfoilName）
            embedded_airfoil_names = _read_airfoil_names(vsp3_path)
            expected_name = str(airfoil_apply.get("name") or "").strip()
            if airfoil_choice["source"] == "file" and airfoil_apply.get("ok"):
                matched = any(n.strip() == expected_name for n in embedded_airfoil_names)
                if not matched:
                    warnings.append(
                        f"vsp3 中未找到期望翼型名 '{expected_name}'（实际: {embedded_airfoil_names}），"
                        f"桨叶截面可能未正确替换"
                    )
                    _log(log, "warn", warnings[-1])
                else:
                    _log(log, "info", f"[build] vsp3 翼型已嵌入: {embedded_airfoil_names}")
            _log(log, "info", f"[build] 已保存 {vsp3_path.name} ({vsp3_path.stat().st_size:,} B)")
            _report(progress, "build", 0.30)

            # ---- 重新打开（GUI 行为：避免刚写完的模型直接分析偶发无输出）
            vsp.ClearVSPModel()
            vsp.ReadVSPFile(str(vsp3_path))
            vsp.Update()
            geoms = list(vsp.FindGeoms() or [])
            if not geoms:
                raise RuntimeError("重新打开 vsp3 后未找到几何")
            gid = geoms[0]                     # front rotor（single 即唯一桨）
            geom_parms = _find_geom_design_parms(vsp, gid)
            section_types = _detect_sections(vsp, gid)
            rotor_components = _collect_rotor_components(
                vsp, geoms, D=D, B=B, beta34_deg=beta34,
                rotor_config=rotor_config, spacing=coaxial_spacing, warnings=warnings)
            if rotor_config == "coaxial" and len(geoms) < 2:
                raise RuntimeError(f"共轴模型重载后只找到 {len(geoms)} 个 PROP（应为 2）")
            # 翼型截面形状校验（文件翼型应为 XS_FILE_AIRFOIL=12；根部截面保持）
            try:
                xs_surf = vsp.GetXSecSurf(gid, 0)
                shapes = [int(vsp.GetXSecShape(vsp.GetXSec(xs_surf, i)))
                          for i in range(int(vsp.GetNumXSec(xs_surf)))]
                blade_shapes = shapes[1:]
                airfoil_shape_check = {
                    "all_shapes": shapes,
                    "blade_shapes": blade_shapes,
                    "expected": airfoils.XS_FILE_AIRFOIL_CODE
                    if airfoil_choice["source"] == "file" else None,
                    "ok": (all(s == airfoils.XS_FILE_AIRFOIL_CODE for s in blade_shapes)
                           if airfoil_choice["source"] == "file" else True),
                }
                if airfoil_choice["source"] == "file" and not airfoil_shape_check["ok"]:
                    warnings.append(f"重载后桨叶截面形状异常: {blade_shapes}")
                    _log(log, "warn", warnings[-1])
            except Exception as exc:  # noqa: BLE001
                _log(log, "warn", f"[build] 翼型截面校验失败: {exc}")
            curve_verify = _verify_prop_curves(vsp, gid, applied_curves)
            bad_curves = [k for k, v in curve_verify.items() if not v.get("ok")]
            if bad_curves:
                warnings.append(f"桨型曲线回读校验未通过: {bad_curves}（几何可能与设计分布有偏差）")
                _log(log, "warn", warnings[-1])
            else:
                _log(log, "info", "[build] 桨型曲线回读校验通过: "
                                  + ", ".join(f"{k}(n={v['n_points']},type={v['curve_type']})"
                                              for k, v in curve_verify.items()))
            # ---- 外形滑块曲线回读校验（Rake/Sweep/Skew + Precone）
            if shape_changed:
                shape_curve_verify = _verify_shape_curves(vsp, gid, shape_result)
                bad_shape_curves = [k for k, v in shape_curve_verify.items() if not v.get("ok")]
                if bad_shape_curves:
                    warnings.append(f"外形滑块曲线回读校验未通过: {bad_shape_curves}")
                    _log(log, "warn", warnings[-1])
                try:
                    precone_readback = float(
                        vsp.GetParmVal(vsp.GetParm(gid, "Precone", "Design")))
                except Exception:  # noqa: BLE001
                    precone_readback = None
                shape_curve_verify["Precone"] = {
                    "ok": (precone_readback is not None
                           and abs(precone_readback - float(shape_result["precone_deg"])) < 1e-3),
                    "value": precone_readback,
                    "expected": float(shape_result["precone_deg"]),
                }
                if not shape_curve_verify["Precone"]["ok"]:
                    warnings.append(f"Precone 回读不一致: {shape_curve_verify['Precone']}")
                _log(log, "info", "[build] 外形滑块曲线校验: "
                                  + ", ".join(f"{k}={v.get('values', v.get('value'))}"
                                              for k, v in shape_curve_verify.items()))

            # ---- VSPAEROComputeGeometry → .vspgeom/.vkey/.csf
            vsp.SetAnalysisInputDefaults("VSPAEROComputeGeometry")
            vsp.SetIntAnalysisInput("VSPAEROComputeGeometry", "GeomSet", [vsp.SET_NONE], 0)
            vsp.SetIntAnalysisInput("VSPAEROComputeGeometry", "ThinGeomSet", [vsp.SET_ALL], 0)
            vsp.ExecAnalysis("VSPAEROComputeGeometry")
            _report(progress, "build", 0.55)

            vspgeom = base.with_name(base.name + ".vspgeom")
            vkey = base.with_name(base.name + ".vkey")
            if not vspgeom.exists() or vspgeom.stat().st_size < 500:
                raise RuntimeError(
                    "几何网格生成未产出 .vspgeom（旧版会静默失败）。"
                    "常见原因：运行目录/建模内核路径含非 ASCII 字符，或网格设置不对。"
                )
            _log(log, "info", f"[build] 气动网格: vspgeom={vspgeom.stat().st_size:,}B, "
                              f"vkey={'OK' if vkey.exists() else 'MISSING'}")
            try:
                vkey_info = _read_vkey_components(vkey) if vkey.exists() else {}
            except Exception as exc:  # noqa: BLE001
                vkey_info = {}
                warnings.append(f".vkey 解析失败: {exc}")
            if rotor_config == "coaxial" and vkey_info:
                if int(vkey_info.get("n_components") or 0) != 2:
                    warnings.append(
                        f"共轴模型 vspgeom 组件数异常: {vkey_info.get('n_components')}（应为 2）")
                else:
                    _log(log, "info", f"[build] 共轴网格组件: "
                                      f"{[c.get('name') for c in vkey_info.get('components') or []]}")

            # ---- BladeElement 导出（33 站剖面 → 几何摘要）
            try:
                if bem_path.exists():
                    bem_path.unlink()
                vsp.SetAnalysisInputDefaults("BladeElement")
                vsp.SetIntAnalysisInput("BladeElement", "ExportBEMFlag", [1], 0)
                vsp.SetStringAnalysisInput("BladeElement", "BEMFileName", [str(bem_path)], 0)
                vsp.SetStringAnalysisInput("BladeElement", "PropID", [gid], 0)
                vsp.ExecAnalysis("BladeElement")
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"BladeElement 导出失败（几何摘要将用参数值兜底）: {exc}")
                _log(log, "warn", warnings[-1])
            _report(progress, "build", 0.9)
        finally:
            # 不保留全局模型状态，避免影响其它任务
            try:
                vsp.ClearVSPModel()
            except Exception:  # noqa: BLE001
                pass

    # ---------------- 翼型显示名（契约字段 airfoils）
    if airfoil_choice["source"] == "file" and airfoil_apply.get("sections_converted", 0) > 0:
        # 用户选定的文件翼型：显示名用标签（如 "Clark Y" / "NACA 4412"）
        airfoil_names = [airfoil_choice["display"]]
    else:
        airfoil_names = _read_airfoil_names(vsp3_path) or list(section_types)
    bem: dict[str, Any] = {}
    if bem_path.exists():
        try:
            bem = parser.parse_bem_summary(bem_path)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f".bem 解析失败: {exc}")
            _log(log, "warn", warnings[-1])

    # ---------------- 几何摘要（契约 §5.2）
    chord_075 = bem.get("chord_at_75r_m")
    if chord_075 is None and bem.get("sections"):
        # 用 0.75R 附近站位插值弦长
        secs = bem["sections"]
        rr = [s.get("Radius/R") for s in secs]
        ch = [s.get("Chord/R", 0.0) * R for s in secs]
        if all(v is not None for v in rr):
            chord_075 = parser._interp_at(rr, ch, 0.75)
    if chord_075 is None:
        chord_075 = R / 8.0

    solidity = geom_parms.get("Solidity")
    if solidity is None:
        solidity = bem.get("solidity_integral")
    chord_max_m = bem.get("chord_max_m")
    if chord_max_m is None:
        # 兜底：按实度/叶数粗估
        chord_max_m = (math.pi * (solidity or 0.0) / B) * R if B else None
    twist_max = bem.get("twist_max_deg")
    if twist_max is None:
        twist_max = beta34

    feather_deg = float(geom_parms.get("Feather", 0.0) or 0.0)
    distributions = _bem_distributions(bem, R, feather_deg)
    bem_chord_75_over_r = None
    if distributions:
        try:
            bem_chord_75_over_r = round(
                parser._interp_at(distributions["r_over_R"], distributions["chord_over_r"], 0.75), 5
            )
        except Exception:  # noqa: BLE001
            bem_chord_75_over_r = None
    # 注意：parse_bem_summary 的 twist_75r_deg 已把 Feather 计入（= 实际安装角）
    twist_75r_actual = (round(float(bem["twist_75r_deg"]), 3)
                        if bem.get("twist_75r_deg") is not None else None)

    geometry: dict[str, Any] = {
        # ---- 契约字段
        "diameter_m": round(D, 6),
        "radius_m": round(R, 6),
        "blade_count": B,
        "pitch_m": round(pitch, 6),
        "beta34_deg": round(beta34, 4),
        "af": round(float(af_req), 3),
        "cli": round(float(cli_req), 4),
        "solidity": round(float(solidity), 5) if solidity is not None else None,
        "solidity_blade_mean": round(float(solidity_est), 5),
        "solidity_disk": round(float(solidity_est) * 0.8, 5),
        "chord_max_m": round(float(chord_max_m), 6) if chord_max_m is not None else None,
        "twist_max_deg": round(float(twist_max), 3) if twist_max is not None else None,
        "airfoils": airfoil_names,
        "mass_kg": None,
        # ---- 构型（T48）：单桨 / 共轴双桨
        "rotor_config": rotor_config,
        "coaxial_spacing_m": round(coaxial_spacing, 6) if rotor_config == "coaxial" else None,
        "num_rotors": num_rotors,
        "rotor_components": list(rotor_components),
        "vspgeom_components": int(vkey_info.get("n_components") or 0) if vkey_info else 0,
        "rear_airfoil_sections": int(rear_airfoil_apply.get("sections_converted", 0) or 0),
        # ---- 桨型（T19）
        "prop_type": prop_type,
        "prop_type_label": prop_type_label,
        "prop_type_notes": profile.get("notes", ""),
        "af_default": round(float(profile["af_default"]), 3),
        "cli_ref": round(float(profile["cli_ref"]), 4),
        "af_explicit": bool(af_explicit),
        "cli_explicit": bool(cli_explicit),
        "cli_scale": round(float(cli_scale), 4),
        "solidity_estimate": round(float(solidity_est), 5),
        # 桨型曲线（设计值，写入 OpenVSP 的版本；外形滑块叠加后为实际写入值）
        "chord_curve_r": [float(x) for x in profile["r_frac"]],
        "chord_over_r": [float(c) for _, c in applied_curves["chord"]],
        "chord_curve_m": [round(float(c) * R, 6) for _, c in applied_curves["chord"]],
        "chord_75_over_r": round(float(chord_75_over_r), 5),
        "chord_75_over_r_bem": bem_chord_75_over_r,
        "twist_curve": [[float(r), round(float(t), 4)] for r, t in applied_curves["twist"]],
        "twist_curve_actual": [[float(r), round(float(t) + feather_deg, 4)]
                               for r, t in applied_curves["twist"]],
        "toc_curve": [[float(r), round(float(t), 4)] for r, t in applied_curves["toc"]],
        "cli_curve": [[float(r), round(float(t), 4)] for r, t in applied_curves["cli"]],
        "curve_application": curve_method,
        "curve_verification": curve_verify,
        "distributions": distributions,
        # ---- 外形滑块（T28）
        "shape": dict(shape_result["shape"]),
        "shape_changed": bool(shape_changed),
        "shape_applied": bool(shape_changed),
        "shape_curves": {
            "chord_over_r": [float(c) for _, c in applied_curves["chord"]],
            "chord_curve": [[float(r), round(float(c), 6)] for r, c in applied_curves["chord"]],
            "twist_curve": [[float(r), round(float(t), 4)] for r, t in applied_curves["twist"]],
            "twist_offset_curve": [[float(r), round(float(t) - beta34, 4)]
                                   for r, t in applied_curves["twist"]],
            "toc_curve": [[float(r), round(float(t), 4)] for r, t in applied_curves["toc"]],
            # 滑块逻辑曲线（契约单位：rake R / sweep R / skew deg）
            "rake_curve": [[float(r), float(v)] for r, v in shape_result["rake_curve"]],
            "sweep_curve": [[float(r), float(v)] for r, v in shape_result["sweep_curve"]],
            "skew_curve": [[float(r), float(v)] for r, v in shape_result["skew_curve"]],
            # 实际写入 OpenVSP 的曲线（单位按 OpenVSP 实测语义）
            "openvsp_curves": {
                group: {"unit": meta.get("unit"),
                        "values": list(meta.get("values") or [])}
                for group, meta in (shape_curves_applied or {}).items()
            },
            "precone_deg": round(float(shape_result["precone_deg"]), 4),
        },
        "shape_curve_application": (
            {k: bool(v.get("ok")) for k, v in shape_curves_applied.items()}
            if shape_changed else {}
        ),
        "shape_curve_verification": shape_curve_verify,
        "shape_solidity_estimate": round(float(solidity_est), 5),
        # ---- 翼型选择（T21/T23）
        "airfoil": airfoil_choice["key"],
        "airfoil_label": airfoil_choice["label"],
        "airfoil_display": airfoil_choice["display"],
        "airfoil_usage": airfoil_choice.get("usage", ""),
        "airfoil_default": bool(airfoil_choice["is_default"]),
        "airfoil_source": airfoil_choice["source"],
        "airfoil_sections": int(airfoil_apply.get("sections_converted", 0) or 0),
        "airfoil_sections_total": int(airfoil_apply.get("sections_total", 0) or 0),
        "airfoil_point_count": int(airfoil_apply.get("point_count", 0) or 0),
        "airfoil_method": (airfoil_apply.get("method") or "file")
        if airfoil_choice["source"] == "file" else "openvsp-default",
        "airfoil_embedded_names": list(embedded_airfoil_names),
        "airfoil_shape_check": airfoil_shape_check,
        "airfoil_dat": airfoil_apply.get("dat_path"),
        # ---- 附加字段（报告/图表/后续计算用）
        "section_types": list(section_types),
        "rpm": round(rpm, 3),
        "pitch_diameter_ratio": round(pitch / D, 5) if D else None,
        "disc_area_m2": round(math.pi * R * R, 6),
        "chord_75r_m": round(float(chord_075), 6),
        "solidity_openvsp": round(float(solidity), 5) if solidity is not None else None,
        "af_openvsp": round(float(geom_parms.get("AF", 0.0) or 0.0), 3),
        "cli_openvsp": round(float(geom_parms.get("CLi", 0.0) or 0.0), 4),
        "chord_cr_openvsp": round(float(geom_parms.get("Chord", 0.0) or 0.0), 5),
        "feather_deg": round(feather_deg, 3),
        "tess_u": tess_u,
        "tess_w": tess_w,
        "twist_min_deg": round(float(bem.get("twist_min_deg")), 3) if bem.get("twist_min_deg") is not None else None,
        "twist_75r_deg": round(float(bem.get("twist_75r_deg")), 3) if bem.get("twist_75r_deg") is not None else None,
        "twist_75r_actual_deg": twist_75r_actual,
        "num_sections": bem.get("sections_count"),
        "radius_frac_root": bem.get("radius_frac_root"),
        "radius_frac_tip": bem.get("radius_frac_tip"),
        "bem_path": str(bem_path) if bem_path.exists() else None,
        "vspgeom_bytes": vspgeom.stat().st_size if vspgeom.exists() else 0,
        "vkey_bytes": vkey.stat().st_size if vkey.exists() else 0,
        "model_length_unit": "m",
    }
    # AF/CLi 在 OpenVSP 中是派生输出量：geometry.af/cli 记录设计目标，
    # af_openvsp/cli_openvsp 记录曲线派生实际值（不再对 AF 差异发 warning，避免每次都刷屏）。
    _log(log, "info", f"[build] AF 设计值={af_req:.1f} → 内核派生={geometry['af_openvsp']:.1f}；"
                      f"CLi 设计值={cli_req:.3f} → 派生={geometry['cli_openvsp']:.3f}")
    if bem_chord_75_over_r is not None and chord_75_over_r > 0:
        dev = abs(bem_chord_75_over_r - chord_75_over_r) / chord_75_over_r
        if dev > 0.10:
            warnings.append(
                f"0.75R 弦长比 BEM 实测 {bem_chord_75_over_r:.4f} 与桨型设计值 "
                f"{chord_75_over_r:.4f} 偏差 {dev * 100:.1f}%（>10%，请检查曲线写入）"
            )

    _log(log, "info", f"[build] 完成 {_elapsed(t0)}s: 桨型={prop_type_label}, "
                      f"翼型={geometry['airfoil_display']}"
                      f"({geometry['airfoil_sections']} 截面, {geometry['airfoil_method']}), "
                      f"solidity={geometry['solidity']}, "
                      f"solidity_est={geometry['solidity_estimate']}, chord_max={geometry['chord_max_m']}, "
                      f"twist_max={geometry['twist_max_deg']}°, airfoils={airfoil_names}, "
                      f"rotor={rotor_config}({num_rotors})"
                      + (f", 共轴间距={coaxial_spacing:.4f}m"
                         if rotor_config == "coaxial" else ""))
    _report(progress, "build", 1.0)
    return {"vsp3": str(vsp3_path), "base": str(base), "geometry": geometry, "warnings": warnings}


# ================================================================== VSPAero 配置
def _resolve_run_params(base: Path, run_options: dict | None) -> dict[str, Any]:
    """从 run_options（可含 geometry/conditions）解析 VSPAero 运行参数。"""
    opts = dict(run_options or {})
    geom = _get(opts, "geometry", {}) or {}
    cond = _get(opts, "conditions", {}) or {}
    rotor_config = str(_get(opts, "rotor_config") or geom.get("rotor_config")
                       or "single").strip().lower()
    if rotor_config not in ("single", "coaxial"):
        rotor_config = "single"
    num_rotors = int(_fnum(_get(opts, "num_rotors") or geom.get("num_rotors"),
                           2 if rotor_config == "coaxial" else 1))
    num_rotors = max(1, min(4, num_rotors))
    coaxial_spacing = _fnum(_get(opts, "coaxial_spacing_m")
                            or geom.get("coaxial_spacing_m"), 0.15)

    D = _fnum(_get(opts, "diameter_m") or geom.get("diameter_m") or cond.get("diameter_m"), 0.0)
    rpm = _fnum(_get(opts, "rpm") or geom.get("rpm") or cond.get("rpm"), 0.0)
    if D <= 0:  # 兜底：从 model.vsp3 XML 读 Diameter
        D = _fnum(_read_prop_dims_from_vsp3(base).get("diameter_m"), 0.0)
    if rpm <= 0:  # 兜底：从已有 .groups 的 Omega 反推 rpm
        try:
            grp = parser.parse_groups(base.with_name(base.name + ".groups")).get("groups") or [{}]
            omega_prev = _fnum(grp[0].get("Omega"), 0.0)
            if omega_prev > 0:
                rpm = omega_prev * 60.0 / (2.0 * math.pi)
        except Exception:  # noqa: BLE001
            pass
    if D <= 0 or rpm <= 0:
        raise ValueError(
            f"气动求解需要 diameter_m>0 与 rpm>0（收到 D={D}, rpm={rpm}）；"
            "请通过 run_options 传入，或先用 build_propeller() 建模"
        )
    R = D / 2.0

    alt_raw = opts.get("altitude_m")
    if alt_raw is None:
        alt_raw = cond.get("altitude_m")
    altitude = _fnum(alt_raw, 0.0)
    atm = air.atmosphere(altitude)
    rho = _fnum(_get(opts, "rho") or cond.get("rho_kgm3"), atm["rho"])
    a = _fnum(_get(opts, "sound_speed_ms") or cond.get("sound_speed_ms"), atm["sound_speed_ms"])
    mu = _fnum(_get(opts, "mu") or cond.get("mu_pas"), atm["mu"])
    vinf_raw = opts.get("vinf_ms")
    if vinf_raw is None:
        vinf_raw = cond.get("vinf_ms")
    vinf = max(_fnum(vinf_raw, 0.0), 0.0)

    adv = dict(DEFAULT_ADVANCED)
    adv.update({k: v for k, v in _as_dict(_get(opts, "advanced", {})).items() if v is not None})
    for key in ("revs", "steps_per_rev", "wake_iters", "wake_nodes", "n_cpu", "timeout_s",
                "fixed_wake", "from_steady_state", "hover_ramp"):
        if key in opts and opts[key] is not None:
            adv[key] = opts[key]

    revs = max(1, int(_fnum(adv.get("revs"), 1)))
    spr = max(4, int(_fnum(adv.get("steps_per_rev"), 20)))
    wake_iters = max(0, int(_fnum(adv.get("wake_iters"), 2)))
    wake_nodes = max(8, int(_fnum(adv.get("wake_nodes"), 32)))
    n_cpu = max(1, min(64, int(_fnum(adv.get("n_cpu"), _cpu_count()))))
    timeout_s = max(60.0, _fnum(adv.get("timeout_s"), 900.0))
    fixed_wake = bool(adv.get("fixed_wake", False))
    # FromSteadyState=1：以定常解初始化非定常场，缩短起动瞬态；HoverRampFlag=1：
    # 悬停转速斜坡。1 圈快速模式仍会有起动瞬态（推力偏高、FOM 可能 >1），属已知现象。
    from_steady_state = int(_fnum(adv.get("from_steady_state"), 1))
    hover_ramp = int(_fnum(adv.get("hover_ramp"), 1))

    omega = rpm * 2.0 * math.pi / 60.0
    tip_speed = omega * R
    vref = max(tip_speed, 1.0)
    mref = vref / a if a > 0 else 0.0
    chord_075 = _fnum(_get(opts, "c_ref_m") or geom.get("chord_75r_m"), R / 8.0)
    v75 = math.hypot(0.75 * tip_speed, vinf)
    recref = rho * v75 * chord_075 / mu if mu > 0 else 0.0

    dt = 2.0 * math.pi / (omega * spr)      # 每步时间（s），等效 360/spr 度
    return {
        "diameter_m": D,
        "radius_m": R,
        "rpm": rpm,
        "omega_rads": omega,
        "tip_speed_ms": tip_speed,
        "rho_kgm3": rho,
        "sound_speed_ms": a,
        "mu_pas": mu,
        "vinf_ms": vinf,
        "altitude_m": altitude,
        "revs": revs,
        "steps_per_rev": spr,
        "dt_s": dt,
        "n_time_steps": revs * spr,
        "wake_iters": wake_iters,
        "wake_nodes": wake_nodes,
        "n_cpu": n_cpu,
        "timeout_s": timeout_s,
        "fixed_wake": fixed_wake,
        "from_steady_state": from_steady_state,
        "hover_ramp": hover_ramp,
        "Vref": vref,
        "Mref": mref,
        "ReCref": recref,
        "Sref": math.pi * R * R,
        "Cref": chord_075,
        "Bref": D,
        "rotor_config": rotor_config,
        "num_rotors": num_rotors,
        "coaxial_spacing_m": coaxial_spacing,
    }


def _write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding=encoding)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_prop_dims_from_vsp3(base: Path) -> dict[str, float]:
    """从 ``model.vsp3`` XML 兜底读取螺旋桨直径/叶数（run_vspaero 单独调用时用）。"""
    out: dict[str, float] = {}
    p = base.with_name(base.name + ".vsp3")
    if not p.exists():
        return out
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    m = re.search(r'<Diameter Value="([^"]+)"', text)
    if m:
        try:
            out["diameter_m"] = float(m.group(1))
        except ValueError:
            pass
    m = re.search(r'<NumBlade Value="([^"]+)"', text)
    if m:
        try:
            out["blade_count"] = float(m.group(1))
        except ValueError:
            pass
    return out


def _write_vspaero_config(base: Path, p: dict[str, Any]) -> Path:
    """写 ``<base>.vspaero``（VSPAero 7.2.2 键名，实测可用）。

    注意：参考马赫数键为 ``Mref``；``TimeStep`` 单位是秒（正数=显式步长），
    ``NumberOfTimeSteps`` 为正整数步数。
    """
    lines = [
        f"Sref = {p['Sref']:.10g}",
        f"Cref = {p['Cref']:.10g}",
        f"Bref = {p['Bref']:.10g}",
        "X_cg = 0.0",
        "Y_cg = 0.0",
        "Z_cg = 0.0",
        f"Mach = {p['vinf_ms'] / p['sound_speed_ms'] if p['sound_speed_ms'] else 0.0:.10g}",
        "AoA = 0.0",
        "Beta = 0.0",
        f"Vinf = {p['vinf_ms']:.10g}",
        f"Vref = {p['Vref']:.10g}",
        f"Mref = {p['Mref']:.10g}",
        f"Rho = {p['rho_kgm3']:.10g}",
        f"ReCref = {p['ReCref']:.10g}",
        "ClMax = -1.0",
        "MaxTurningAngle = -1.0",
        "Symmetry = NO",
        "FarDist = -1.0",
        f"NumWakeNodes = {p['wake_nodes']}",
        f"WakeIters = {p['wake_iters']}",
        "NumberOfControlGroups = 0",
        f"TimeStep = {p['dt_s']:.10g}",
        f"NumberOfTimeSteps = {p['n_time_steps']}",
        f"FromSteadyState = {int(p.get('from_steady_state', 1))}",
        f"HoverRampFlag = {int(p.get('hover_ramp', 1))}",
    ]
    if p.get("fixed_wake"):
        lines.append("FixedWakeFlag = 1")
    path = base.with_name(base.name + ".vspaero")
    _write_text_atomic(path, "\n".join(lines) + "\n")
    return path


def _write_groups(base: Path, p: dict[str, Any]) -> Path:
    """写 ``<base>.groups``（非定常旋转组，格式与 OpenVSP GUI 一致）。

    单桨：1 个 group（与旧版逐字符串一致）；
    共轴（T48）：2 个 group——front ``OVec=0, Omega=+ω``；rear
    ``OVec=(spacing,0,0), Omega=-ω``；两 rotor 的 ``RVec`` 同向，对转方向由
    后桨 PROP 的 ``ReverseFlag=1`` + ``Omega`` 负号共同决定（实测可产生正推力且反扭矩）。
    ``Omega = rpm·2π/60`` [rad/s]。
    """
    sign = VSPAERO_AXIS_SIGN
    num_rotors = max(1, min(4, int(p.get("num_rotors") or 1)))
    spacing = float(p.get("coaxial_spacing_m") or 0.15)
    omega = float(p["omega_rads"])
    lines: list[str] = [str(num_rotors)]
    for idx in range(num_rotors):
        if num_rotors == 1:
            name = "PropGeom"
        elif idx == 0:
            name = "RotorFront"
        elif idx == 1:
            name = "RotorRear"
        else:
            name = f"Rotor{idx + 1}"
        ovec = ("0.000000 0.000000 0.000000" if idx == 0
                else f"{spacing:.6f} 0.000000 0.000000")
        omega_i = omega if idx == 0 else -omega
        lines += [
            "#",
            f"GroupName = {name}",
            "NumberOfComponents = 1",
            str(idx + 1),
            "GeometryIsFixed = 0",
            "GeometryIsDynamic = 0",
            "GeometryIsARotor = 1",
            f"RotorDiameter = {p['diameter_m']:.6f}",
            f"OVec = {ovec}",
            f"RVec = {sign:.6f} 0.000000 0.000000",
            "Velocity = 0.000000 0.000000 0.000000",
            "Acceleration = 0.000000 0.000000 0.000000",
            f"Omega = {omega_i:.6f}",
            "Mass = 0.000000",
            "Ixx = 0.000000",
            "Iyy = 0.000000",
            "Izz = 0.000000",
            "Ixy = 0.000000",
            "Ixz = 0.000000",
            "Iyz = 0.000000",
            "",
        ]
    text = "\n".join(lines)
    path = base.with_name(base.name + ".groups")
    _write_text_atomic(path, text)
    return path


# ================================================================== 运行 VSPAero
def run_vspaero(
    base_path: str | os.PathLike,
    run_options: dict | None = None,
    progress: Progress | None = None,
    log: LogFn | None = None,
) -> dict[str, Any]:
    """运行 VSPAero 非定常旋转叶分析（``vspaero -omp N -unsteady <base>``）。

    参数
    ----
    base_path : 不含扩展名的 ``model`` 路径（也接受 ``model.vsp3`` 等）。
    run_options : 可含 ``geometry``（build_propeller 返回）、``conditions``、
        ``revs``/``steps_per_rev``/``wake_iters``/``wake_nodes``/``n_cpu``/
        ``timeout_s``/``fixed_wake``/``vinf_ms``/``altitude_m``/``rpm``/
        ``diameter_m`` 以及可选 ``is_cancelled``（callable，返回 True 则取消）。
    progress : ``progress("vspaero", fraction)``，fraction = 已完成时间步/总步数。
    log : 日志回调；vspaero stdout 同时写入 ``<base>.vspaero.log``。

    返回::

        {"ok": bool, "base": str, "returncode": int, "elapsed_s": float,
         "stdout_tail": str, "log_path": str, "files": {...},
         "revs": int, "steps_per_rev": int, "n_time_steps": int, "error": str|None}
    """
    t0 = _now()
    base = Path(parser.normalize_base(base_path)).resolve()
    workdir = base.parent
    opts = dict(run_options or {})

    vspaero_exe = Path(cfg.vsp_paths().get("vspaero", ""))
    if not vspaero_exe.is_file():
        raise RuntimeError(f"未找到气动求解组件: {vspaero_exe}")
    vspgeom = base.with_name(base.name + ".vspgeom")
    if not vspgeom.is_file():
        raise RuntimeError(f"缺少 {vspgeom.name}，请先调用 build_propeller() 生成气动网格")
    if not str(workdir).isascii():
        raise RuntimeError(f"运行目录含非 ASCII 字符，气动求解结果可能异常: {workdir}")

    p = _resolve_run_params(base, opts)
    # 清理陈旧的 .rotor.* 与 .lod 输出，避免遗留 .rotor.2 把单桨误识别为共轴
    for old_rot in workdir.glob(f"{base.name}.rotor.*"):
        try:
            old_rot.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        base.with_name(f"{base.name}.lod").unlink(missing_ok=True)
    except OSError:
        pass
    vspaero_path = _write_vspaero_config(base, p)
    groups_path = _write_groups(base, p)
    n_total = int(p["n_time_steps"])
    _log(log, "info", f"[求解器] 配置: revs={p['revs']} steps/rev={p['steps_per_rev']} "
                     f"dt={p['dt_s']:.6g}s 总步数={n_total} wake_nodes={p['wake_nodes']} "
                     f"wake_iters={p['wake_iters']} n_cpu={p['n_cpu']}")
    if int(p.get("num_rotors") or 1) > 1:
        _log(log, "info", f"[求解器] 共轴双桨: rotors={p['num_rotors']} "
                          f"间距={float(p.get('coaxial_spacing_m') or 0):.4f}m "
                          f"(front Ω=+{p['omega_rads']:.2f}, "
                          f"rear Ω=-{p['omega_rads']:.2f} rad/s)")
    _log(log, "info", f"[求解器] Vref={p['Vref']:.3f} m/s Mref={p['Mref']:.6f} "
                     f"ReCref={p['ReCref']:.3g} rho={p['rho_kgm3']:.4f}")
    _report(progress, "vspaero", 0.0)

    timeout_s = float(p["timeout_s"])
    is_cancelled = opts.get("is_cancelled")
    log_path = base.with_name(base.name + ".vspaero.log")
    cmd = [str(vspaero_exe), "-omp", str(p["n_cpu"]), "-unsteady", str(base)]
    tail: deque[str] = deque(maxlen=200)
    killed_reason: str | None = None
    returncode: int | None = None
    t_solve = _now()

    with open(log_path, "w", encoding="utf-8", errors="replace") as logf:
        logf.write("# " + subprocess.list2cmdline(cmd) + "\n")
        logf.flush()
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            proc = subprocess.Popen(
                cmd, cwd=str(workdir), env=cfg.subprocess_env(),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise RuntimeError(f"启动气动求解组件失败: {exc}") from exc

        line_q: queue.Queue[str | None] = queue.Queue()

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    line_q.put(ln)
            except Exception:  # noqa: BLE001
                pass
            finally:
                line_q.put(None)

        reader_t = threading.Thread(target=_reader, daemon=True)
        reader_t.start()
        try:
            eof = False
            while not eof:
                try:
                    line = line_q.get(timeout=0.5)
                except queue.Empty:
                    if _now() - t_solve > timeout_s:
                        killed_reason = f"超时（>{timeout_s:.0f}s）"
                    elif callable(is_cancelled) and is_cancelled():
                        killed_reason = "用户取消"
                    if killed_reason:
                        try:
                            proc.kill()
                        except Exception:  # noqa: BLE001
                            pass
                        break
                    if proc.poll() is not None and line_q.empty():
                        break
                    continue
                if line is None:
                    eof = True
                    break
                logf.write(line)
                tail.append(line.rstrip("\n"))
                m = _TSTEP_RE.search(line)
                if m:
                    done, total = int(m.group(1)), int(m.group(2))
                    total = max(total, 1)
                    _report(progress, "vspaero", min(1.0, done / total))
                if _now() - t_solve > timeout_s:
                    killed_reason = f"超时（>{timeout_s:.0f}s）"
                elif callable(is_cancelled) and is_cancelled():
                    killed_reason = "用户取消"
                if killed_reason:
                    try:
                        proc.kill()
                    except Exception:  # noqa: BLE001
                        pass
                    break
            logf.flush()
            try:
                returncode = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                returncode = proc.wait(timeout=30)
        finally:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:  # noqa: BLE001
                pass
            reader_t.join(timeout=2.0)

    elapsed = _elapsed(t_solve)
    out_files = {
        "rotor": str(base.with_name(base.name + ".rotor.1")),
        "adb": str(base.with_name(base.name + ".adb")),
        "adb_cases": str(base.with_name(base.name + ".adb.cases")),
        "history": str(base.with_name(base.name + ".history")),
        "lod": str(base.with_name(base.name + ".lod")),
        "log": str(log_path),
        "vspaero": str(vspaero_path),
        "groups": str(groups_path),
    }
    files_ok: dict[str, Any] = {}
    for key, path in out_files.items():
        fp = Path(path)
        files_ok[key] = {"path": path, "exists": fp.exists(), "bytes": fp.stat().st_size if fp.exists() else 0}
    n_expected_rotors = max(1, int(p.get("num_rotors") or 1))
    rotor_paths_expected = [base.with_name(f"{base.name}.rotor.{i}")
                            for i in range(1, n_expected_rotors + 1)]
    rotor_all_ok = all(pp.is_file() and pp.stat().st_size > 0 for pp in rotor_paths_expected)
    files_ok["rotors"] = {"paths": [str(pp) for pp in rotor_paths_expected],
                          "exists": bool(rotor_all_ok)}
    rotor_ok = bool(rotor_all_ok)
    adb_ok = files_ok["adb"]["exists"] and files_ok["adb_cases"]["exists"]

    err: str | None = None
    if killed_reason:
        err = f"气动求解器 {killed_reason}（elapsed={elapsed}s）"
    elif returncode not in (0, None):
        err = f"气动求解器退出码 {returncode}"
    elif not rotor_ok:
        if n_expected_rotors > 1:
            missing = [pp.name for pp in rotor_paths_expected if (not pp.is_file() or pp.stat().st_size <= 0)]
            err = (f"气动求解结束但未产生全部 {n_expected_rotors} 个 rotor 结果文件"
                   f"（缺少或为空: {', '.join(missing)}；可能未读到运动组或求解失败）")
        else:
            err = "气动求解结束但未产生 .rotor.1（可能未读到运动组文件或求解失败）"
    if err:
        _log(log, "error", f"[求解器] {err}")
    else:
        _log(log, "info", f"[求解器] 完成 {elapsed}s（{n_total} 步，{p['revs']} 圈）")
        _report(progress, "vspaero", 1.0)

    return {
        "ok": bool(err is None),
        "base": str(base),
        "returncode": returncode,
        "elapsed_s": elapsed,
        "stdout_tail": "\n".join(tail),
        "log_path": str(log_path),
        "files": files_ok,
        "adb_ok": bool(adb_ok),
        "revs": int(p["revs"]),
        "steps_per_rev": int(p["steps_per_rev"]),
        "n_time_steps": n_total,
        "num_rotors": int(p.get("num_rotors") or 1),
        "rotor_files": [str(pp) for pp in rotor_paths_expected],
        "killed_reason": killed_reason,
        "error": err,
        "params": {k: p[k] for k in ("rpm", "diameter_m", "rho_kgm3", "Vref", "Mref", "ReCref", "dt_s")},
    }


# ================================================================== 结果解析
def parse_results(
    base_path: str | os.PathLike,
    *,
    conditions: dict | None = None,
    blade_count: int | None = None,
    geometry: dict | None = None,
) -> dict[str, Any]:
    """解析 VSPAero 结果（契约 §6.2）：``{"performance","convergence","geometry","raw"}``。"""
    result = parser.parse_results(base_path, conditions=conditions, blade_count=blade_count)
    # 把 build_propeller 的几何摘要合并进最终 geometry（VSPAero 侧只覆盖物理量）
    if geometry:
        merged = dict(geometry)
        for k, v in (result.get("geometry") or {}).items():
            if v is not None and merged.get(k) is None:
                merged[k] = v
        result["geometry"] = merged
    # ---- 共轴双桨（T48）：汇总 .rotor.1/.rotor.N → 总 T/P/Q + front/rear 分项
    try:
        base_norm = parser.normalize_base(base_path)
        _augment_coaxial_results(result, base_norm)
        geo_out = result.setdefault("geometry", {})
        src_geo = geometry or {}
        for key in ("rotor_config", "coaxial_spacing_m", "num_rotors", "rotor_components"):
            if key in src_geo and key not in geo_out:
                geo_out[key] = src_geo[key]
        if "num_rotors" not in geo_out:
            geo_out["num_rotors"] = int(result.get("performance", {}).get("rotor_count") or 1)
        if "rotor_config" not in geo_out:
            geo_out["rotor_config"] = ("coaxial"
                                       if int(geo_out.get("num_rotors") or 1) > 1 else "single")
    except Exception as exc:  # noqa: BLE001
        result.setdefault("performance", {})[
            "coaxial_parse_error"] = f"{type(exc).__name__}: {exc}"
    return result


# ================================================================== 全流程
def full_forward(
    spec: dict,
    workdir: str | os.PathLike,
    progress: Progress | None = None,
    log: LogFn | None = None,
) -> dict[str, Any]:
    """正向设计全流程：建模 → VSPAero 非定常求解 → 结果解析。

    参数同 :func:`build_propeller`；``spec`` 可额外含 ``run_options``（覆盖高级参数）。

    返回（契约 §6.2）::

        {"geometry": {...}, "conditions": {...}, "performance": {...},
         "convergence": {...}, "paths": {...}, "timings": {...}, "warnings": [...]}
    """
    t0 = _now()
    warnings: list[str] = []
    spec = _as_dict(spec)
    workdir_p = Path(workdir)
    workdir_p.mkdir(parents=True, exist_ok=True)
    adv = _merge_advanced(spec)

    # ---------------- 1) 建模
    _report(progress, "build", 0.0)
    built = build_propeller(spec, str(workdir_p), progress=progress, log=log)
    geometry = dict(built["geometry"])
    warnings.extend(built.get("warnings") or [])
    t_build = _elapsed(t0)

    # ---------------- 2) 条件
    D = _fnum(geometry.get("diameter_m"), 0.508)
    B = int(_fnum(geometry.get("blade_count"), 4))
    rpm = _fnum(_get(spec, "rpm"), 3500.0)
    alt_spec = spec.get("altitude_m")
    conditions = air.derive_conditions(
        altitude_m=_fnum(alt_spec, 500.0) if alt_spec is not None else 500.0,
        rpm=rpm,
        diameter_m=D,
        vinf_ms=_fnum(adv.get("vinf_ms"), 0.0) if adv.get("vinf_ms") is not None else 0.0,
        chord_75r_m=_fnum(geometry.get("chord_75r_m"), None),
    )

    # ---------------- 3) 运行 VSPAero
    opts: dict[str, Any] = {
        "geometry": geometry,
        "conditions": conditions,
        "altitude_m": conditions["altitude_m"],
        "rpm": rpm,
        "diameter_m": D,
        "vinf_ms": conditions["vinf_ms"],
        "advanced": adv,
    }
    spec_opts = spec.get("run_options") if isinstance(spec, dict) else None
    if isinstance(spec_opts, dict):
        opts.update(spec_opts)
        opts["geometry"] = geometry
        opts["conditions"] = conditions
    _report(progress, "vspaero", 0.0)
    run_res = run_vspaero(built["base"], opts, progress=progress, log=log)
    t_vspaero = _elapsed(t0) - t_build
    if not run_res.get("ok"):
        raise RuntimeError(run_res.get("error") or "气动求解失败")
    if not run_res.get("adb_ok"):
        warnings.append("未生成 .adb/.adb.cases（三维动画可能不可用）")

    # ---------------- 4) 解析
    _report(progress, "parse", 0.0)
    parsed = parse_results(built["base"], conditions=conditions, blade_count=B, geometry=geometry)
    performance = parsed["performance"]
    convergence = parsed["convergence"]
    geometry = parsed["geometry"]
    t_parse = _elapsed(t0) - t_build - t_vspaero
    _report(progress, "parse", 1.0)

    # ---------------- 5) 合理性提示
    checks = performance.get("verified") or {}
    bad = {k: v for k, v in checks.items() if isinstance(v, (int, float)) and abs(v) > 5e-3}
    if bad:
        warnings.append(f"系数复算校验偏差 >0.5%: {bad}")
    t_n = performance.get("thrust_n")
    if t_n is not None and t_n <= 0:
        warnings.append(f"平均推力 T={t_n:.3f} N ≤ 0（1 圈瞬态或参数不合理，建议增大 revs 复核）")
    fom = performance.get("fom")
    if fom is not None and fom > 1.0:
        warnings.append(
            f"FOM={fom:.3f} > 1（VLM 无粘性型阻 + 单圈瞬态所致，属已知偏差；参考量级 0.6~0.85）"
        )
    if convergence.get("revs", 0) <= 1:
        warnings.append(convergence.get("note") or "1 圈快速模式，未做周期收敛判定")

    base = Path(built["base"])
    paths = {
        "vsp3": built["vsp3"],
        "base": str(base),
        "vspgeom": str(base.with_name(base.name + ".vspgeom")),
        "vkey": str(base.with_name(base.name + ".vkey")),
        "vspaero": str(base.with_name(base.name + ".vspaero")),
        "groups": str(base.with_name(base.name + ".groups")),
        "adb": str(base.with_name(base.name + ".adb")),
        "adb_cases": str(base.with_name(base.name + ".adb.cases")),
        "rotor": str(base.with_name(base.name + ".rotor.1")),
        "history": str(base.with_name(base.name + ".history")),
        "lod": str(base.with_name(base.name + ".lod")),
        "bem": geometry.get("bem_path"),
        "log": run_res.get("log_path"),
    }
    timings = {
        "build_s": round(t_build, 3),
        "vspaero_s": round(t_vspaero, 3),
        "parse_s": round(max(t_parse, 0.0), 3),
        "total_s": _elapsed(t0),
    }
    _log(log, "info", f"[done] T={performance.get('thrust_n')}N P={performance.get('power_w')}W "
                      f"CT={performance.get('ct')} CP={performance.get('cp')} FOM={performance.get('fom')} "
                      f"({timings['vspaero_s']}s solve)")
    return {
        "geometry": geometry,
        "conditions": conditions,
        "performance": performance,
        "convergence": convergence,
        "paths": paths,
        "timings": timings,
        "warnings": warnings,
        "vspaero": {
            "ok": run_res.get("ok"),
            "returncode": run_res.get("returncode"),
            "elapsed_s": run_res.get("elapsed_s"),
            "revs": run_res.get("revs"),
            "steps_per_rev": run_res.get("steps_per_rev"),
            "adb_ok": run_res.get("adb_ok"),
        },
    }


if __name__ == "__main__":  # 手工冒烟：python -m app.openvsp_core
    import json
    import sys

    cfg.setup_stdout()
    print(json.dumps(openvsp_available(), ensure_ascii=False, indent=2))
    if len(sys.argv) > 1 and sys.argv[1] == "--run":
        wd = Path(cfg.RUNS_DIR) / "smoke_manual"
        spec = {"diameter_m": 0.4, "blade_count": 3, "pitch_m": 0.2,
                "altitude_m": 500.0, "rpm": 4000.0, "name": "smoke"}
        res = full_forward(spec, wd, progress=lambda s, f: print(f"  [{s}] {f:.0%}"),
                           log=lambda lv, m: print(f"  {lv}: {m}"))
        print(json.dumps({k: res[k] for k in ("performance", "convergence", "timings", "warnings")},
                         ensure_ascii=False, indent=2, default=str))
