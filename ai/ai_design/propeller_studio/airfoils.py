"""螺旋桨桨叶翼型库（内置常用翼型 + 解析/正规化/写入 OpenVSP）。

用户需求（T21/T23）
-------------------
正向设计「基本参数」与「自动设计」提供常用螺旋桨翼型下拉框（每个翼型带中文工况
简述 :data:`AIRFOIL_USAGE`），并按桨型给默认翼型：

* ``auto``（默认）：电动 → NACA 4412，油动 → Clark Y，直升机 → NACA 0012
* 17 个文件翼型：Clark Y / NACA 4412 / NACA 4415 / NACA 2412 / NACA 0012（解析生成）/
  RAF-6 / Eppler 193 / NACA 4418 / NACA 6412 / NACA 2415 / NACA 0015 / NACA 0018 /
  NACA 23012 / Eppler 195 / Eppler 387 / RAF-38 / S1223
* ``openvsp``：保持 OpenVSP 默认派生截面（NACA 16 系，不写文件翼型）

素材
----
``assets/airfoils/*.dat`` 是 UIUC 原始翼型文件，头部/点序不统一（Selig 与
Lednicer 两种格式混杂）。本模块统一解析为**闭合轮廓点列**，再重写为 OpenVSP
可读的 Selig 文本：

* 第 1 行翼型名（非数值行）
* 之后每行 ``x y``（x∈[0,1]），点序：**后缘上表面 → 前缘 → 后缘下表面**

NACA 0012 不依赖素材文件，用 4 位 NACA 解析式生成。

本模块不依赖 OpenVSP；由 :func:`app.openvsp_core.build_propeller` 调用
``materialize_dat`` 落地文件后，再用 ``ChangeXSecShape`` + ``ReadFileAirfoil``
写入 PROP 的桨叶截面（根部截面保持圆/椭圆）。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import config as cfg
from . import prop_profiles as profiles

# --------------------------------------------------------------------------- 契约常量
#: 19 个键：auto + 17 个文件翼型 + openvsp（顺序用于 UI 下拉框）。
AIRFOILS: tuple[str, ...] = (
    "auto",
    "clarky",
    "naca4412",
    "naca4415",
    "naca2412",
    "naca0012",
    "raf6",
    "e193",
    "naca4418",
    "naca6412",
    "naca2415",
    "naca0015",
    "naca0018",
    "naca23012",
    "e195",
    "e387",
    "raf38",
    "s1223",
    "openvsp",
)

AIRFOIL_LABELS: dict[str, str] = {
    "auto": "自动（按桨型推荐）",
    "clarky": "Clark Y",
    "naca4412": "NACA 4412",
    "naca4415": "NACA 4415",
    "naca2412": "NACA 2412",
    "naca0012": "NACA 0012",
    "raf6": "RAF-6",
    "e193": "Eppler 193",
    "naca4418": "NACA 4418",
    "naca6412": "NACA 6412",
    "naca2415": "NACA 2415",
    "naca0015": "NACA 0015",
    "naca0018": "NACA 0018",
    "naca23012": "NACA 23012",
    "e195": "Eppler 195",
    "e387": "Eppler 387",
    "raf38": "RAF-38",
    "s1223": "S1223",
    "openvsp": "内置默认（NACA 16 系）",
}

#: 每个翼型的工况简述（中文，≤22 字，用于 UI 下拉框后缀与报告）。
AIRFOIL_USAGE: dict[str, str] = {
    "auto": "按桨型推荐",
    "clarky": "经典油动桨/中速通用",
    "naca4412": "电动/通用低速桨",
    "naca4415": "厚翼大拉力油动桨",
    "naca2412": "通用中速桨",
    "naca0012": "直升机旋翼/尾桨（对称）",
    "raf6": "经典低速油动桨",
    "e193": "低雷诺数电动/滑翔桨",
    "naca4418": "重载大拉力油动桨（厚翼）",
    "naca6412": "低速重载高升力桨（高弯度）",
    "naca2415": "通用油动桨（中厚）",
    "naca0015": "直升机旋翼/尾桨（厚对称）",
    "naca0018": "大尺寸旋翼/大扭矩低速",
    "naca23012": "直升机/通用（升阻均衡）",
    "e195": "低 Re 电动/滑翔桨",
    "e387": "低 Re 无人机桨",
    "raf38": "经典高速油动桨",
    "s1223": "超低速高升力无人机桨",
    "openvsp": "旧默认派生截面",
}

DEFAULT_BY_PROP_TYPE: dict[str, str] = {
    "electric": "naca4412",
    "fuel": "clarky",
    "helicopter": "naca0012",
}

#: 需要从 ``assets/airfoils/`` 读取原始文件的翼型（NACA 0012 为解析式生成）。
_FILE_SOURCES: dict[str, str] = {
    "clarky": "clarky.dat",
    "naca4412": "naca4412.dat",
    "naca4415": "naca4415.dat",
    "naca2412": "naca2412.dat",
    "raf6": "raf6.dat",
    "e193": "e193.dat",
    "naca4418": "naca4418.dat",
    "naca6412": "naca6412.dat",
    "naca2415": "naca2415.dat",
    "naca0015": "naca0015.dat",
    "naca0018": "naca0018.dat",
    "naca23012": "naca23012.dat",
    "e195": "e195.dat",
    "e387": "e387.dat",
    "raf38": "raf38.dat",
    "s1223": "s1223.dat",
}

DEFAULT_AIRFOIL = "auto"

#: 自定义上传翼型的键前缀（``custom_`` + 内容 sha1 前 10 位）。
CUSTOM_PREFIX = "custom_"
#: 自定义上传翼型的固定工况说明。
CUSTOM_USAGE = "自定义上传翼型"
#: 自定义翼型元数据/数据文件名前缀（用于目录清理与安全校验）。
_CUSTOM_KEY_RE = re.compile(r"^custom_[0-9a-f]{6,40}$")

#: OpenVSP ``XS_FILE_AIRFOIL`` 形状码（写入后期望值）。
XS_FILE_AIRFOIL_CODE = 12

_NUM_PAIR_RE = re.compile(
    r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s+"
    r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*$"
)

#: 解析结果缓存：key → {"name","points":[(x,y)...],"point_count","format"}
_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.RLock()


# --------------------------------------------------------------------------- 归一化
def normalize_airfoil(value: Any) -> str:
    """把任意输入（None/空/中文标签/大小写/带空格/自定义键）归一化为可用的翼型键。

    * 已注册的自定义翼型键（``custom_*`` 且文件存在）原样保留；
    * 未知/空/不存在的自定义键回退 ``"auto"``（与旧调用兼容）。
    """
    if value is None:
        return DEFAULT_AIRFOIL
    try:
        raw = str(value).strip().lower()
    except Exception:  # noqa: BLE001
        return DEFAULT_AIRFOIL
    if not raw:
        return DEFAULT_AIRFOIL
    # ---- 自定义上传翼型（custom_ + sha1）优先，必须存在才保留
    if raw.startswith(CUSTOM_PREFIX):
        key = _canonical_custom_key(raw)
        return key if key else DEFAULT_AIRFOIL
    # 去掉常见前后缀/标点后比较（"NACA 4412" → "naca4412"，"Clark Y" → "clarky"）
    compact = re.sub(r"[\s_\-/()（）]+", "", raw)
    compact = re.sub(r"\.(dat|af|csv)$", "", compact)
    compact = re.sub(r"^[^a-z0-9\u4e00-\u9fff]+|[^a-z0-9\u4e00-\u9fff]+$", "", compact)
    alias = {
        "auto": "auto", "自动": "auto", "默认": "auto", "按桨型": "auto",
        "自动按桨型推荐": "auto", "default": "auto", "recommended": "auto",
        "clarky": "clarky", "clarkyairfoil": "clarky", "clarky2": "clarky",
        "naca4412": "naca4412", "4412": "naca4412",
        "naca4415": "naca4415", "4415": "naca4415",
        "naca2412": "naca2412", "2412": "naca2412",
        "naca0012": "naca0012", "0012": "naca0012", "naca12": "naca0012",
        "naca4418": "naca4418", "4418": "naca4418",
        "naca6412": "naca6412", "6412": "naca6412",
        "naca2415": "naca2415", "2415": "naca2415",
        "naca0015": "naca0015", "0015": "naca0015",
        "naca0018": "naca0018", "0018": "naca0018",
        "naca23012": "naca23012", "23012": "naca23012", "naca23012airfoil": "naca23012",
        "raf6": "raf6", "raf6airfoil": "raf6",
        "raf38": "raf38", "raf38airfoil": "raf38",
        "e193": "e193", "eppler193": "e193", "eppler": "e193",
        "e195": "e195", "eppler195": "e195",
        "e387": "e387", "eppler387": "e387",
        "s1223": "s1223", "s1223airfoil": "s1223",
        "openvsp": "openvsp", "openvspdefault": "openvsp",
        "naca16": "openvsp", "naca16series": "openvsp", "ovsp": "openvsp",
        "不做": "openvsp", "无": "openvsp",
    }
    if compact in alias:
        return alias[compact]
    if "openvsp" in compact or "naca16" in compact:
        return "openvsp"
    if compact.startswith("auto") or "自动" in compact or "默认" in compact:
        return "auto"
    if compact in AIRFOILS:
        return compact
    return DEFAULT_AIRFOIL


def default_airfoil(prop_type: Any) -> str:
    """返回该桨型的默认翼型键（electric→naca4412 / fuel→clarky / helicopter→naca0012）。"""
    return DEFAULT_BY_PROP_TYPE.get(profiles.normalize_prop_type(prop_type), "naca4412")


def resolve_airfoil(value: Any, prop_type: Any) -> dict[str, Any]:
    """解析翼型选择，返回 ``{key,label,display,usage,is_default,source,custom,...}``。

    * ``source``：``"file"``（需写文件翼型）| ``"openvsp"``（保持 OpenVSP 默认截面）
    * ``is_default``：请求为 auto/未知，或解析结果恰好是该桨型默认翼型时为 True
    * ``custom``：True 表示自定义上传翼型（display/label 为上传名）
    """
    ptype = profiles.normalize_prop_type(prop_type)
    default_key = default_airfoil(ptype)
    # ---- 自定义上传翼型
    custom_key = _canonical_custom_key(value)
    if custom_key:
        meta = _read_custom_meta(custom_key) or {}
        name = str(meta.get("name") or custom_key)
        return {
            "key": custom_key,
            "label": name,
            "display": name,
            "usage": CUSTOM_USAGE,
            "is_default": False,
            "source": "file",
            "requested": custom_key,
            "prop_type": ptype,
            "default_key": default_key,
            "custom": True,
            "points": int(meta.get("points") or _custom_point_count(custom_key) or 0),
        }
    requested = normalize_airfoil(value)
    if requested == "auto":
        key = default_key
        is_default = True
    else:
        key = requested
        is_default = key == default_key
    source = "openvsp" if key == "openvsp" else "file"
    label = AIRFOIL_LABELS.get(key, key)
    display = label
    return {
        "key": key,
        "label": label,
        "display": display,
        "usage": AIRFOIL_USAGE.get(key, ""),
        "is_default": bool(is_default),
        "source": source,
        "requested": requested,
        "prop_type": ptype,
        "default_key": default_key,
        "custom": False,
    }


def available_airfoils() -> list[dict[str, Any]]:
    """给 UI 的翼型列表：内置 19 项（格式不变）+ 末尾追加自定义上传翼型。

    自定义项：``{"value":key,"label":name,"usage":"自定义上传翼型",
    "source":"file","custom":True,"points":N}``。
    """
    items: list[dict[str, Any]] = [
        {
            "value": k,
            "label": AIRFOIL_LABELS[k],
            "usage": AIRFOIL_USAGE.get(k, ""),
            "source": "openvsp" if k == "openvsp" else ("file" if k != "auto" else "auto"),
        }
        for k in AIRFOILS
    ]
    for c in list_custom_airfoils():
        items.append({
            "value": c["key"],
            "label": c["name"],
            "usage": CUSTOM_USAGE,
            "source": "file",
            "custom": True,
            "points": int(c.get("points") or 0),
        })
    return items


# --------------------------------------------------------------------------- 解析
def _assets_airfoil_dir() -> Path:
    try:
        base = Path(cfg.ASSETS_DIR)
    except Exception:  # noqa: BLE001
        base = Path(__file__).resolve().parent.parent / "assets"
    for sub in ("prop_airfoils", "airfoils"):
        cand = base / sub
        if cand.is_dir():
            return cand
    return base / "prop_airfoils"


# ------------------------------------------------------------- 自定义上传翼型（T25）
def _custom_airfoils_dir() -> Path:
    """自定义翼型存储目录（运行时 ASCII 目录；懒加载 config，便于测试 monkeypatch）。"""
    d = getattr(cfg, "CUSTOM_AIRFOILS_DIR", None)
    if d is None:
        base = getattr(cfg, "RUNTIME_BASE", None)
        if base is None:
            base = Path(__file__).resolve().parent.parent / "config"
        d = Path(base) / "airfoils"
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _custom_dat_path(key: str) -> Path:
    return _custom_airfoils_dir() / f"{key}.dat"


def _custom_meta_path(key: str) -> Path:
    return _custom_airfoils_dir() / f"{key}.json"


def _custom_exists(key: str | None) -> bool:
    if not key:
        return False
    try:
        k = str(key).strip().lower()
    except Exception:  # noqa: BLE001
        return False
    k = re.sub(r"\.(dat|json)$", "", k)
    if _CUSTOM_KEY_RE.match(k) is None:
        return False
    return _custom_dat_path(k).is_file()


def _canonical_custom_key(value: Any) -> str | None:
    """若 value 是**已存在**的自定义翼型键，返回规范小写键，否则 None。"""
    if value is None:
        return None
    try:
        raw = str(value).strip().lower()
    except Exception:  # noqa: BLE001
        return None
    raw = re.sub(r"\.(dat|json|af|csv)$", "", raw)
    if not raw.startswith(CUSTOM_PREFIX):
        return None
    if _CUSTOM_KEY_RE.match(raw) is None:
        return None
    return raw if _custom_exists(raw) else None


def _read_custom_meta(key: str) -> dict[str, Any] | None:
    p = _custom_meta_path(key)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _now_iso() -> str:
    try:
        return str(cfg.utc_now_iso())
    except Exception:  # noqa: BLE001
        return datetime.now().astimezone().isoformat(timespec="seconds")


def _sanitize_display_name(name: Any, filename: str = "") -> str:
    """上传名清洗：去控制字符、压缩空白、限制 60 字（保留中文）。"""
    cand = str(name or "").strip()
    if not cand and filename:
        cand = Path(str(filename)).stem
    cand = re.sub(r"[\x00-\x1f\x7f]+", " ", cand)
    cand = re.sub(r"\s+", " ", cand).strip()
    if not cand:
        cand = "自定义翼型"
    return cand[:60]


def _ascii_name_line(display: str) -> str:
    """OpenVSP .dat 的首行名称必须是纯 ASCII；中文名退化为 'custom airfoil'。"""
    ascii_name = re.sub(r"[^\x20-\x7E]+", "", str(display)).strip()
    return ascii_name or "custom airfoil"


def _custom_key_for_points(points: Sequence[Sequence[float]]) -> str:
    """内容寻址：key = custom_ + sha1(正规化点列文本)[:10]（与上传名无关，天然幂等）。"""
    body = "\n".join(f"{float(x):.7f} {float(y):.7f}" for x, y in points)
    digest = hashlib.sha1(body.encode("ascii")).hexdigest()[:10]
    return CUSTOM_PREFIX + digest


def _custom_point_count(key: str) -> int:
    meta = _read_custom_meta(key)
    if meta:
        try:
            n = int(meta.get("points") or 0)
            if n > 0:
                return n
        except (TypeError, ValueError):
            pass
    try:
        dat = _custom_dat_path(key)
        if dat.is_file():
            return len(_parse_raw_text(dat.read_text(encoding="ascii", errors="replace"))["points"])
    except Exception:  # noqa: BLE001
        pass
    return 0


def is_custom_airfoil(key: Any) -> bool:
    """是否为自定义翼型键（``custom_`` + 6~40 位小写 hex；不校验文件是否存在）。"""
    if key is None:
        return False
    try:
        raw = str(key).strip().lower()
    except Exception:  # noqa: BLE001
        return False
    raw = re.sub(r"\.(dat|json)$", "", raw)
    return _CUSTOM_KEY_RE.match(raw) is not None


def register_custom_airfoil(
    name: str,
    content: Any,
    *,
    filename: str = "",
    owner_id: int | None = None,
) -> dict[str, Any]:
    """注册上传的自定义翼型（解析→校验→正规化落盘），**不抛异常**。

    支持 UIUC Selig / Lednicer 原始文本或纯 ``x y`` 行。成功返回::

        {"ok": True, "key": "custom_xxxxxxxxxx", "name": 上传名,
         "usage": "自定义上传翼型", "points": N, "created_at": ..., "existed": bool}

    * key = ``custom_`` + sha1(正规化点列)[:10]；重复内容/同名翼型返回已存在键（幂等）。
    * 失败返回 ``{"ok": False, "error": "..."}``（供 REST API 直接返回）。
    """
    # ---- 内容解码
    try:
        if isinstance(content, (bytes, bytearray)):
            text = bytes(content).decode("utf-8", errors="replace")
        else:
            text = str(content if content is not None else "")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"文件内容无法读取: {exc}"}
    if not text.strip():
        return {"ok": False, "error": "翼型文件内容为空"}
    # 仅校验数据行（跳过首行名称，避免翼型名含 'inf'/'nan' 误判）
    body_lines = text.splitlines()[1:] if len(text.splitlines()) > 1 else text.splitlines()
    if re.search(r"(?i)(?<![A-Za-z0-9_])(nan|inf(?:inity)?)(?![A-Za-z0-9_])", "\n".join(body_lines)):
        return {"ok": False, "error": "翼型文件包含非法数值（NaN/Inf）"}

    display_name = _sanitize_display_name(name, filename)
    try:
        parsed = _parse_raw_text(text, name_hint=_ascii_name_line(display_name), clip=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"翼型解析失败: {exc}"}
    points = list(parsed["points"])
    if len(points) < 10:
        return {"ok": False, "error": f"有效坐标点不足（{len(points)} < 10）"}
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    if any(not math.isfinite(v) for v in xs) or any(not math.isfinite(v) for v in ys):
        return {"ok": False, "error": "翼型坐标包含 NaN/Inf"}
    if min(xs) < -0.02 or max(xs) > 1.02:
        return {"ok": False, "error": f"x 坐标超出允许范围 [-0.02, 1.02]（实际 {min(xs):.4f}~{max(xs):.4f}）"}
    if max(ys) - min(ys) < 1e-4:
        return {"ok": False, "error": "翼型上下表面重合（厚度为 0）"}
    points = _clean_points(points)  # clip x 到 [0,1]、去重
    if len(points) < 10:
        return {"ok": False, "error": f"正规化后有效坐标点不足（{len(points)} < 10）"}

    # ---- content-addressed 重复直接幂等返回；同名但内容不同则按哈希单独注册避免错误复用
    key = _custom_key_for_points(points)
    dat_path = _custom_dat_path(key)
    meta_path = _custom_meta_path(key)
    if dat_path.is_file():
        meta = _read_custom_meta(key) or {}
        return {
            "ok": True, "key": key, "name": str(meta.get("name") or display_name),
            "usage": CUSTOM_USAGE, "points": int(meta.get("points") or len(points)),
            "created_at": str(meta.get("created_at") or ""), "existed": True,
        }
    name_collision_note = ""
    if any(existing["name"] == display_name and existing["key"] != key for existing in list_custom_airfoils()):
        display_name = f"{display_name[:54]}_{key[-4:]}"
        name_collision_note = "同名但坐标内容不同，已按内容哈希单独注册"

    created_at = _now_iso()
    ascii_name = _ascii_name_line(display_name)
    selig_text = "\n".join([ascii_name] + [f"{x:.7f} {y:.7f}" for x, y in points]) + "\n"
    meta_data = {
        "key": key,
        "name": display_name,
        "filename": str(filename or ""),
        "created_at": created_at,
        "points": len(points),
        "usage": CUSTOM_USAGE,
        "owner_id": int(owner_id) if owner_id is not None else None,
    }
    try:
        selig_text.encode("ascii")     # 保证 OpenVSP 可读（纯 ASCII）
        dat_path.write_text(selig_text, encoding="ascii", newline="\n")
        meta_path.write_text(json.dumps(meta_data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        try:
            dat_path.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
        except OSError:
            pass
        return {"ok": False, "error": f"翼型文件写入失败: {exc}"}
    with _CACHE_LOCK:
        _CACHE.pop(key, None)
    out = {
        "ok": True, "key": key, "name": display_name, "usage": CUSTOM_USAGE,
        "points": len(points), "created_at": created_at, "existed": False,
    }
    if name_collision_note:
        out["note"] = name_collision_note
    return out


def list_custom_airfoils() -> list[dict[str, Any]]:
    """列出已注册的自定义翼型（按创建时间排序）。"""
    out: list[dict[str, Any]] = []
    d = _custom_airfoils_dir()
    for meta_path in sorted(d.glob(f"{CUSTOM_PREFIX}*.json")):
        key = meta_path.stem
        if _CUSTOM_KEY_RE.match(key) is None:
            continue
        if not (d / f"{key}.dat").is_file():
            continue
        meta = _read_custom_meta(key) or {}
        try:
            points = int(meta.get("points") or 0)
        except (TypeError, ValueError):
            points = 0
        if points <= 0:
            points = _custom_point_count(key)
        out.append({
            "key": key,
            "name": str(meta.get("name") or key),
            "usage": CUSTOM_USAGE,
            "points": points,
            "created_at": str(meta.get("created_at") or ""),
            "filename": str(meta.get("filename") or ""),
            "owner_id": meta.get("owner_id"),
            "custom": True,
        })
    out.sort(key=lambda x: (str(x.get("created_at") or ""), x["key"]))
    return out


def get_custom_airfoil_owner(key: Any) -> int | None:
    """读取自定义翼型的创建者 owner_id（不存在或历史遗留返回 None）。"""
    k = _canonical_custom_key(key)
    if not k:
        return None
    meta = _read_custom_meta(k) or {}
    raw = meta.get("owner_id")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def delete_custom_airfoil(key: Any) -> bool:
    """删除自定义翼型（.dat + .json）；键非法/不存在返回 False，不抛异常。"""
    try:
        k = str(key).strip().lower()
    except Exception:  # noqa: BLE001
        return False
    k = re.sub(r"\.(dat|json)$", "", k)
    if _CUSTOM_KEY_RE.match(k) is None:
        return False
    d = _custom_airfoils_dir()
    removed = False
    for suffix in (".dat", ".json"):
        p = d / f"{k}{suffix}"
        try:
            if p.is_file():
                p.unlink()
                removed = True
        except OSError:
            pass
    if removed:
        with _CACHE_LOCK:
            _CACHE.pop(k, None)
    return removed


def _is_numeric_pair(line: str) -> tuple[float, float] | None:
    m = _NUM_PAIR_RE.match(line)
    if not m:
        return None
    try:
        return float(m.group(1)), float(m.group(2))
    except ValueError:
        return None


def _clean_points(points: Iterable[Sequence[float]], *, clip: bool = True) -> list[tuple[float, float]]:
    """去掉 NaN/重复点；``clip=True`` 时把 x 轻微越界裁剪到 [0,1]（注册校验用 clip=False）。"""
    out: list[tuple[float, float]] = []
    for p in points:
        try:
            x, y = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        if clip:
            x = min(1.0, max(0.0, x))
        if out and abs(out[-1][0] - x) < 1e-9 and abs(out[-1][1] - y) < 1e-9:
            continue
        out.append((x, y))
    return out


def _split_contour(points: list[tuple[float, float]]) -> tuple[list[tuple[float, float]],
                                                          list[tuple[float, float]]]:
    """把闭合轮廓拆成 (上表面 LE→TE, 下表面 LE→TE)。

    轮廓点序可能是 Selig（TE→上→LE→下→TE）、LE 起始的纯坐标轮廓或其它方向：
    先去重闭合端点，再旋转到**后缘 x 最大处为起点**（使前缘位于轮廓内部），
    最后以前缘切分两半并各自定向为 LE→TE；按平均 y 判断上/下表面。
    """
    if len(points) < 4:
        raise ValueError("翼型点数不足（<4）")
    pts = list(points)
    # 闭合轮廓（首尾同点，如纯 x y 文件的 LE→上→TE→下→LE）→ 去掉重复端点
    if len(pts) > 3:
        if abs(pts[0][0] - pts[-1][0]) < 1e-6 and abs(pts[0][1] - pts[-1][1]) < 1e-6:
            pts = pts[:-1]
    if len(pts) < 4:
        raise ValueError("翼型点数不足（<4）")
    # 旋转到后缘起点：若首末点均已位于后缘附近（含开后缘 Selig），保持原顺序不误旋转
    max_x = max(p[0] for p in pts)
    if not (pts[0][0] >= max_x - 0.02 and pts[-1][0] >= max_x - 0.02):
        te_idx = max(range(len(pts)), key=lambda i: pts[i][0])
        if te_idx:
            pts = pts[te_idx:] + pts[:te_idx]
    le_idx = min(range(len(pts)), key=lambda i: pts[i][0])
    half_a = pts[: le_idx + 1]          # TE → ... → LE
    half_b = pts[le_idx:]               # LE → ... → TE
    if len(half_a) < 2 or len(half_b) < 2:
        raise ValueError("翼型轮廓在前缘处无法切分")

    def _le_to_te(half: list[tuple[float, float]]) -> list[tuple[float, float]]:
        if half[0][0] > half[-1][0]:       # TE → LE
            return list(reversed(half))
        return list(half)

    a = _le_to_te(half_a)
    b = _le_to_te(half_b)
    mean_a = sum(p[1] for p in a) / len(a)
    mean_b = sum(p[1] for p in b) / len(b)
    upper, lower = (a, b) if mean_a >= mean_b else (b, a)
    return upper, lower


def _build_selig_points(upper_le_te: list[tuple[float, float]],
                        lower_le_te: list[tuple[float, float]],
                        *, clip: bool = True) -> list[tuple[float, float]]:
    """LE→TE 上下表面 → 标准 Selig 点序（TE 上 → LE → TE 下）。"""
    upper = list(upper_le_te)
    lower = list(lower_le_te)
    # 保证两半都覆盖到 TE（x≈1）：若缺失则补后缘点
    if abs(upper[-1][0] - 1.0) > 1e-3:
        upper.append((1.0, upper[-1][1]))
    if abs(lower[-1][0] - 1.0) > 1e-3:
        lower.append((1.0, lower[-1][1]))
    selig = list(reversed(upper)) + lower[1:]    # TE上…LE…TE下（LE 只保留一次）
    return _clean_points(selig, clip=clip)


def _parse_raw_text(text: str, name_hint: str = "", *, clip: bool = True) -> dict[str, Any]:
    """解析 Selig 或 Lednicer 文本 → {name, points(Selig 闭合轮廓), format, point_count}。

    ``clip=False`` 时保留原始 x（注册自定义翼型时用于范围校验），否则裁剪到 [0,1]。
    """
    lines = [ln.rstrip("\r\n") for ln in text.splitlines()]
    nonempty = [ln for ln in lines if ln.strip()]
    if not nonempty:
        raise ValueError("翼型文件为空")
    name = ""
    start = 0
    if _is_numeric_pair(nonempty[0]) is None:
        name = nonempty[0].strip().lstrip("#").strip()
        start = 1
    pairs: list[tuple[float, float]] = []
    for ln in nonempty[start:]:
        p = _is_numeric_pair(ln)
        if p is not None:
            pairs.append(p)
    if len(pairs) < 4:
        raise ValueError(f"翼型文件有效坐标点不足（{len(pairs)}）")

    # ---- Lednicer 检测：第一组数值为整数点数，且总点数 ≈ n_upper + n_lower
    fmt = "selig"
    upper: list[tuple[float, float]] | None = None
    lower: list[tuple[float, float]] | None = None
    if len(pairs) >= 4:
        n1, n2 = pairs[0]
        if (abs(n1 - round(n1)) < 1e-9 and abs(n2 - round(n2)) < 1e-9
                and 5 <= round(n1) <= 1000 and 5 <= round(n2) <= 1000
                and len(pairs) - 1 == round(n1) + round(n2)):
            iu = int(round(n1))
            il = int(round(n2))
            main = pairs[1:]
            raw_u, raw_l = list(main[:iu]), list(main[iu:iu + il])
            if len(raw_u) >= 2 and raw_u[0][0] > raw_u[-1][0]:
                raw_u = list(reversed(raw_u))
            if len(raw_l) >= 2 and raw_l[0][0] > raw_l[-1][0]:
                raw_l = list(reversed(raw_l))
            if raw_u and raw_l:
                mean_u = sum(p[1] for p in raw_u) / len(raw_u)
                mean_l = sum(p[1] for p in raw_l) / len(raw_l)
                upper, lower = (raw_u, raw_l) if mean_u >= mean_l else (raw_l, raw_u)
            else:
                upper, lower = raw_u, raw_l
            fmt = "lednicer"

    if upper is None or lower is None:
        upper, lower = _split_contour(_clean_points(pairs, clip=clip))

    selig = _build_selig_points(upper, lower, clip=clip)
    if len(selig) < 8:
        raise ValueError(f"正规化后翼型点数不足（{len(selig)}）")
    xs = [p[0] for p in selig]
    if abs(xs[0] - 1.0) > 0.02 or abs(xs[-1] - 1.0) > 0.02:
        raise ValueError("正规化失败：Selg 点序首末点应位于后缘（x≈1）")
    if min(xs) > 0.02:
        raise ValueError("正规化失败：缺少前缘点（x≈0）")
    return {
        "name": name or name_hint,
        "points": selig,
        "point_count": len(selig),
        "format": fmt,
    }


def _naca0012_points(n_half: int = 30) -> list[tuple[float, float]]:
    """4 位 NACA 解析式生成 NACA 0012（闭合后缘，余弦分布）。"""
    t = 0.12
    upper: list[tuple[float, float]] = []
    lower: list[tuple[float, float]] = []
    for i in range(n_half + 1):
        x = 0.5 * (1.0 - math.cos(math.pi * i / n_half))   # LE(0) → TE(1)
        yt = 5.0 * t * (0.2969 * math.sqrt(x) - 0.1260 * x - 0.3516 * x ** 2
                        + 0.2843 * x ** 3 - 0.1036 * x ** 4)
        upper.append((x, yt))
        lower.append((x, -yt))
    return _build_selig_points(upper, lower)


def load_airfoil(key: Any) -> dict[str, Any]:
    """解析并缓存指定翼型，返回 ``{key,name,label,points,point_count,format,source}``。

    * ``auto``/``openvsp`` 抛 ``ValueError``（需先 resolve 或无需文件）；
    * 自定义上传翼型（``custom_*``）：从运行时目录读取，``name`` 为 .dat 内 ASCII 名
      （供 OpenVSP 校验），``display_name`` 为上传名（中文可读）。
    """
    k = normalize_airfoil(key)
    if k == "auto":
        raise ValueError("airfoil='auto' 需先经 resolve_airfoil(airfoil, prop_type) 解析为具体翼型")
    if k == "openvsp":
        raise ValueError("airfoil='openvsp' 使用内置默认截面，无需文件")

    if not is_custom_airfoil(k):
        with _CACHE_LOCK:
            cached = _CACHE.get(k)
        if cached is not None:
            return dict(cached, points=list(cached["points"]))

    if is_custom_airfoil(k):
        # 自定义翼型不缓存：运行时目录可被删除/替换，每次读盘更安全（文件很小）
        dat_path = _custom_dat_path(k)
        if not dat_path.is_file():
            raise FileNotFoundError(f"自定义翼型不存在: {k}")
        parsed = _parse_raw_text(dat_path.read_text(encoding="ascii", errors="replace"), name_hint=k)
        meta = _read_custom_meta(k) or {}
        display_name = str(meta.get("name") or parsed.get("name") or k)
        info = {
            "key": k,
            "name": parsed.get("name") or k,          # .dat 内 ASCII 名（嵌入 vsp3 用）
            "display_name": display_name,
            "label": display_name,
            "usage": CUSTOM_USAGE,
            "points": parsed["points"],
            "point_count": parsed["point_count"],
            "format": parsed["format"],
            "source": "custom",
            "custom": True,
            "asset_path": str(dat_path),
        }
    elif k == "naca0012":
        points = _naca0012_points()
        info = {
            "key": k,
            "name": "NACA 0012",
            "label": AIRFOIL_LABELS[k],
            "usage": AIRFOIL_USAGE.get(k, ""),
            "points": points,
            "point_count": len(points),
            "format": "generated",
            "source": "generated",
        }
    else:
        fname = _FILE_SOURCES.get(k)
        if not fname:
            raise ValueError(f"未知翼型键: {k}")
        path = _assets_airfoil_dir() / fname
        if not path.is_file():
            raise FileNotFoundError(f"翼型素材缺失: {path}")
        text = path.read_text(encoding="utf-8", errors="replace")
        parsed = _parse_raw_text(text, name_hint=AIRFOIL_LABELS[k])
        info = {
            "key": k,
            "name": parsed["name"] or AIRFOIL_LABELS[k],
            "label": AIRFOIL_LABELS[k],
            "usage": AIRFOIL_USAGE.get(k, ""),
            "points": parsed["points"],
            "point_count": parsed["point_count"],
            "format": parsed["format"],
            "source": "file",
            "asset_path": str(path),
        }
    if is_custom_airfoil(k):
        return dict(info, points=list(info["points"]))   # 自定义翼型不缓存（运行时目录可变）
    with _CACHE_LOCK:
        _CACHE[k] = info
    return dict(info, points=list(info["points"]))


def dat_point_count(key: Any) -> int:
    """返回该翼型正规化后的点数；``openvsp`` 返回 0；``auto``/不存在的自定义抛 ValueError。"""
    k = normalize_airfoil(key)
    if k == "openvsp":
        return 0
    if is_custom_airfoil(k):
        n = _custom_point_count(k)
        if n > 0:
            return n
        raise ValueError(f"自定义翼型不存在: {key}")
    return int(load_airfoil(k)["point_count"])


# --------------------------------------------------------------------------- 落地
def format_selig_dat(info: dict[str, Any]) -> str:
    """把已解析翼型格式化成 OpenVSP 可读的 Selig 文本。

    实测（OpenVSP 3.51.3 / VSPAero 7.2.2）：``ReadFileAirfoil`` 对**空行/注释行**很挑剔，
    正规化输出必须是「第 1 行翼型名 + 紧接每行 ``x y``」，中间不能有空行或 ``#`` 注释
    （否则静默报 "Error reading airfoil file" 且保留默认截面点）。
    """
    name = str(info.get("name") or info.get("label") or info.get("key") or "airfoil")
    name = re.sub(r"[^\x20-\x7E]+", "", name).strip() or "airfoil"
    lines = [name]
    for x, y in info["points"]:
        lines.append(f"{float(x):.7f} {float(y):.7f}")
    return "\n".join(lines) + "\n"


def materialize_dat(key: Any, workdir: str | Path) -> Path | None:
    """把翼型写成 ``<workdir>/airfoils/<key>.dat``（ASCII Selig 正规化格式）。

    * ``openvsp`` → 返回 ``None``（不写文件，保持 OpenVSP 默认截面）
    * ``auto`` → 抛 ``ValueError``（需先 ``resolve_airfoil`` 得到具体键）
    * 内置文件/生成翼型 → 按内置数据重新正规化写出；
    * 自定义上传翼型（``custom_*``）→ 从运行时目录复制（已正规化，纯 ASCII）。
    """
    raw_key = ""
    try:
        raw_key = str(key).strip().lower()
    except Exception:  # noqa: BLE001
        raw_key = ""
    if raw_key.startswith(CUSTOM_PREFIX):
        kk = _canonical_custom_key(raw_key)
        if not kk:
            raise FileNotFoundError(f"自定义翼型不存在: {key}")
        out_dir = Path(workdir) / "airfoils"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{kk}.dat"
        text = _custom_dat_path(kk).read_text(encoding="ascii", errors="replace")
        text.encode("ascii")
        if not out.exists() or out.read_text(encoding="ascii", errors="replace") != text:
            out.write_text(text, encoding="ascii", newline="\n")
        return out
    k = normalize_airfoil(key)
    if k == "openvsp":
        return None
    if k == "auto":
        raise ValueError("materialize_dat('auto', ...) 需先经 resolve_airfoil 解析")
    info = load_airfoil(k)
    out_dir = Path(workdir) / "airfoils"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{k}.dat"
    text = format_selig_dat(info)
    # ASCII 校验：OpenVSP 对非 ASCII 路径/内容敏感
    text.encode("ascii")
    if not out.exists() or out.read_text(encoding="ascii", errors="replace") != text:
        out.write_text(text, encoding="ascii", newline="\n")
    return out


def parse_dat_file(path: str | Path) -> dict[str, Any]:
    """解析任意 Selig/Lednicer ``.dat``（测试/调试用），返回正规化信息。"""
    p = Path(path)
    return _parse_raw_text(p.read_text(encoding="utf-8", errors="replace"), name_hint=p.stem)


__all__ = [
    "AIRFOILS",
    "AIRFOIL_LABELS",
    "AIRFOIL_USAGE",
    "CUSTOM_PREFIX",
    "CUSTOM_USAGE",
    "DEFAULT_BY_PROP_TYPE",
    "DEFAULT_AIRFOIL",
    "XS_FILE_AIRFOIL_CODE",
    "normalize_airfoil",
    "default_airfoil",
    "resolve_airfoil",
    "available_airfoils",
    "load_airfoil",
    "dat_point_count",
    "format_selig_dat",
    "materialize_dat",
    "parse_dat_file",
    "is_custom_airfoil",
    "register_custom_airfoil",
    "list_custom_airfoils",
    "delete_custom_airfoil",
]
